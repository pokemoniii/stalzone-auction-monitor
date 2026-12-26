//! Pure-Rust screenshot loot recognizer: native `.npz` / `.npy` icon-index matcher
//! (zero OpenCV / zero native DLLs) + optional Vision LLM API (`gemini` / `openai`).

use std::collections::{HashMap, HashSet};
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use std::time::Duration;

use base64::engine::general_purpose::STANDARD as BASE64_STANDARD;
use base64::Engine as _;
use image::imageops::FilterType;
use image::{DynamicImage, RgbaImage};
use rayon::prelude::*;
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use zip::write::SimpleFileOptions;
use zip::{CompressionMethod, ZipArchive, ZipWriter};

use crate::loot_catalog::{
    is_open_world_loot, LootCatalog, LootItemInfo, CORE_LOOT_CATEGORIES, DB_BASE_URLS,
};
use crate::models::{resolve_local_asset_path, AppError};

pub const PATCH_SIZE: usize = 48;
pub const PATCH_PIXELS: usize = PATCH_SIZE * PATCH_SIZE;
pub const PATCH_RGB_LEN: usize = PATCH_PIXELS * 3;
pub const INDEX_VERSION: i32 = 3;
pub const SLOT_BG_BGR: [u8; 3] = [29, 27, 25];

const STACKABLE_CATS: &[&str] = &["misc", "supply", "bullet", "grenade", "other", "trash", "barter"];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DetectedLootSlot {
    pub cell_rect: (i32, i32, i32, i32),
    pub item_id: String,
    pub confidence: f64,
    #[serde(default)]
    pub candidates: Vec<(String, f64)>,
    #[serde(default)]
    pub qlt: i32,
    #[serde(default)]
    pub ptn: i32,
    #[serde(default = "default_one")]
    pub amount: i32,
    #[serde(default)]
    pub amount_uncertain: bool,
    #[serde(default = "default_span")]
    pub grid_span: (i32, i32),
    #[serde(default)]
    pub is_unrecognized: bool,
}

fn default_one() -> i32 {
    1
}

fn default_span() -> (i32, i32) {
    (1, 1)
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct GridMeta {
    pub pitch: i32,
    pub pitch_x: f64,
    pub pitch_y: f64,
    pub cells_total: usize,
    pub occupied: usize,
    pub spans: Vec<(i32, i32)>,
    #[serde(default)]
    pub single: bool,
    #[serde(default)]
    pub empty_index: bool,
}

/// Simple packed BGR8 image (H × W × 3 bytes, channel order B, G, R matching OpenCV).
#[derive(Debug, Clone)]
pub struct BgrImage {
    pub width: usize,
    pub height: usize,
    pub data: Vec<u8>,
}

impl BgrImage {
    pub fn new(width: usize, height: usize, fill: [u8; 3]) -> Self {
        let mut data = Vec::with_capacity(width * height * 3);
        for _ in 0..(width * height) {
            data.extend_from_slice(&fill);
        }
        Self {
            width,
            height,
            data,
        }
    }

    pub fn from_raw(width: usize, height: usize, data: Vec<u8>) -> Self {
        debug_assert_eq!(data.len(), width * height * 3);
        Self {
            width,
            height,
            data,
        }
    }

    pub fn from_dynamic_image(img: &DynamicImage) -> Self {
        let rgba = img.to_rgba8();
        let w = rgba.width() as usize;
        let h = rgba.height() as usize;
        let mut data = Vec::with_capacity(w * h * 3);
        for px in rgba.pixels() {
            let [r, g, b, _a] = px.0;
            data.push(b);
            data.push(g);
            data.push(r);
        }
        Self {
            width: w,
            height: h,
            data,
        }
    }

    pub fn from_encoded_bytes(bytes: &[u8]) -> Result<Self, AppError> {
        let dyn_img = image::load_from_memory(bytes)
            .map_err(|e| AppError::Parse(format!("Ошибка декодирования изображения: {e}")))?;
        Ok(Self::from_dynamic_image(&dyn_img))
    }

    #[inline]
    pub fn get_bgr(&self, x: usize, y: usize) -> [u8; 3] {
        let idx = (y * self.width + x) * 3;
        [self.data[idx], self.data[idx + 1], self.data[idx + 2]]
    }

    #[inline]
    pub fn set_bgr(&mut self, x: usize, y: usize, bgr: [u8; 3]) {
        let idx = (y * self.width + x) * 3;
        self.data[idx] = bgr[0];
        self.data[idx + 1] = bgr[1];
        self.data[idx + 2] = bgr[2];
    }

    pub fn crop(&self, x: usize, y: usize, w: usize, h: usize) -> Self {
        let x1 = (x + w).min(self.width);
        let y1 = (y + h).min(self.height);
        let x0 = x.min(x1);
        let y0 = y.min(y1);
        let cw = x1 - x0;
        let ch = y1 - y0;
        let mut out = Vec::with_capacity(cw * ch * 3);
        for row in y0..y1 {
            let start = (row * self.width + x0) * 3;
            let end = start + cw * 3;
            out.extend_from_slice(&self.data[start..end]);
        }
        Self {
            width: cw,
            height: ch,
            data: out,
        }
    }

    pub fn resize(&self, new_w: usize, new_h: usize, filter: FilterType) -> Self {
        let nw = new_w.max(1);
        let nh = new_h.max(1);
        if nw == self.width && nh == self.height {
            return self.clone();
        }
        // Convert to RgbaImage for imageops::resize (keeps fast SIMD/triangle filter)
        let mut rgba = RgbaImage::new(self.width as u32, self.height as u32);
        for (i, px) in rgba.pixels_mut().enumerate() {
            let b = self.data[i * 3];
            let g = self.data[i * 3 + 1];
            let r = self.data[i * 3 + 2];
            px.0 = [r, g, b, 255];
        }
        let resized = image::imageops::resize(&rgba, nw as u32, nh as u32, filter);
        let mut out = Vec::with_capacity(nw * nh * 3);
        for px in resized.pixels() {
            let [r, g, b, _a] = px.0;
            out.push(b);
            out.push(g);
            out.push(r);
        }
        Self {
            width: nw,
            height: nh,
            data: out,
        }
    }

    pub fn resize_48(&self) -> [u8; PATCH_RGB_LEN] {
        let r = self.resize(PATCH_SIZE, PATCH_SIZE, FilterType::Triangle);
        let mut arr = [0u8; PATCH_RGB_LEN];
        arr.copy_from_slice(&r.data);
        arr
    }
}

// =============================================================================
// Pure-Rust Image Processing Primitives (replacing OpenCV)
// =============================================================================

/// Convert BGR u8 slice to grayscale f32 (`0.114*B + 0.587*G + 0.299*R`).
pub fn bgr_to_gray_f32(bgr: &[u8]) -> Vec<f32> {
    let n = bgr.len() / 3;
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        let b = bgr[i * 3] as f32;
        let g = bgr[i * 3 + 1] as f32;
        let r = bgr[i * 3 + 2] as f32;
        out.push(0.114 * b + 0.587 * g + 0.299 * r);
    }
    out
}

/// 3×3 Sobel gradient `(gx, gy)` with replicate border padding.
pub fn sobel_3x3_xy(gray: &[f32], w: usize, h: usize) -> (Vec<f32>, Vec<f32>) {
    let mut gx = vec![0.0f32; w * h];
    let mut gy = vec![0.0f32; w * h];
    if w == 0 || h == 0 {
        return (gx, gy);
    }
    let at = |x: isize, y: isize| -> f32 {
        let cx = x.clamp(0, (w as isize) - 1) as usize;
        let cy = y.clamp(0, (h as isize) - 1) as usize;
        gray[cy * w + cx]
    };
    for y in 0..h {
        let yi = y as isize;
        for x in 0..w {
            let xi = x as isize;
            let tl = at(xi - 1, yi - 1);
            let tc = at(xi, yi - 1);
            let tr = at(xi + 1, yi - 1);
            let ml = at(xi - 1, yi);
            let mr = at(xi + 1, yi);
            let bl = at(xi - 1, yi + 1);
            let bc = at(xi, yi + 1);
            let br = at(xi + 1, yi + 1);

            let idx = y * w + x;
            gx[idx] = -tl + tr - 2.0 * ml + 2.0 * mr - bl + br;
            gy[idx] = -tl - 2.0 * tc - tr + bl + 2.0 * bc + br;
        }
    }
    (gx, gy)
}

/// 3×3 Sobel gradient magnitude `sqrt(gx^2 + gy^2)` with replicate border padding.
pub fn sobel_3x3_mag(gray: &[f32], w: usize, h: usize) -> Vec<f32> {
    let (gx, gy) = sobel_3x3_xy(gray, w, h);
    gx.iter()
        .zip(gy.iter())
        .map(|(&a, &b)| (a * a + b * b).sqrt())
        .collect()
}

/// Convert single BGR pixel to OpenCV-scale HSV: `H: 0..179, S: 0..255, V: 0..255`.
#[inline]
pub fn bgr_to_hsv_pixel(b: u8, g: u8, r: u8) -> (u8, u8, u8) {
    let bf = b as f32 / 255.0;
    let gf = g as f32 / 255.0;
    let rf = r as f32 / 255.0;
    let max_c = rf.max(gf).max(bf);
    let min_c = rf.min(gf).min(bf);
    let delta = max_c - min_c;

    let v = max_c;
    let s = if max_c > 1e-6 { delta / max_c } else { 0.0 };
    let h_deg = if delta <= 1e-6 {
        0.0
    } else if (max_c - rf).abs() < 1e-6 {
        let mut h = 60.0 * ((gf - bf) / delta);
        if h < 0.0 {
            h += 360.0;
        }
        h
    } else if (max_c - gf).abs() < 1e-6 {
        60.0 * ((bf - rf) / delta + 2.0)
    } else {
        60.0 * ((rf - gf) / delta + 4.0)
    };

    let h_cv = ((h_deg * 0.5).round() as i32).rem_euclid(180) as u8;
    let s_cv = (s * 255.0).round().clamp(0.0, 255.0) as u8;
    let v_cv = (v * 255.0).round().clamp(0.0, 255.0) as u8;
    (h_cv, s_cv, v_cv)
}

/// Convert single BGR pixel to OpenCV-scale CIE L*a*b* (`L*255/100`, `a+128`, `b+128`).
#[inline]
pub fn bgr_to_lab_pixel(b: u8, g: u8, r: u8) -> [f32; 3] {
    let to_lin = |c: u8| -> f32 {
        let v = c as f32 / 255.0;
        if v <= 0.04045 {
            v / 12.92
        } else {
            ((v + 0.055) / 1.055).powf(2.4)
        }
    };
    let rl = to_lin(r);
    let gl = to_lin(g);
    let bl = to_lin(b);

    // sRGB -> XYZ (D65)
    let x = rl * 0.4124564 + gl * 0.3575761 + bl * 0.1804375;
    let y = rl * 0.2126729 + gl * 0.7151522 + bl * 0.0721750;
    let z = rl * 0.0193339 + gl * 0.1191920 + bl * 0.9503041;

    // Normalize by D65 white point
    let f = |t: f32| -> f32 {
        if t > 0.008856 {
            t.cbrt()
        } else {
            7.787 * t + 16.0 / 116.0
        }
    };
    let fx = f(x / 0.950456);
    let fy = f(y);
    let fz = f(z / 1.088754);

    let l = (116.0 * fy - 16.0).clamp(0.0, 100.0);
    let a = 500.0 * (fx - fy);
    let bb = 200.0 * (fy - fz);

    [
        (l * 2.55).clamp(0.0, 255.0),
        (a + 128.0).clamp(0.0, 255.0),
        (bb + 128.0).clamp(0.0, 255.0),
    ]
}

fn bgr_48_to_lab(bgr: &[u8; PATCH_RGB_LEN]) -> [[f32; 3]; PATCH_PIXELS] {
    let mut out = [[0.0f32; 3]; PATCH_PIXELS];
    for i in 0..PATCH_PIXELS {
        out[i] = bgr_to_lab_pixel(bgr[i * 3], bgr[i * 3 + 1], bgr[i * 3 + 2]);
    }
    out
}

/// 3×3 binary max dilation on a `48×48` mask.
pub fn dilate_3x3_48(mask: &[bool; PATCH_PIXELS]) -> [bool; PATCH_PIXELS] {
    let mut out = [false; PATCH_PIXELS];
    for y in 0..PATCH_SIZE {
        let y0 = y.saturating_sub(1);
        let y1 = (y + 1).min(PATCH_SIZE - 1);
        for x in 0..PATCH_SIZE {
            let x0 = x.saturating_sub(1);
            let x1 = (x + 1).min(PATCH_SIZE - 1);
            let mut hit = false;
            'outer: for ny in y0..=y1 {
                for nx in x0..=x1 {
                    if mask[ny * PATCH_SIZE + nx] {
                        hit = true;
                        break 'outer;
                    }
                }
            }
            out[y * PATCH_SIZE + x] = hit;
        }
    }
    out
}

/// Shift a `48×48` BGR patch and binary mask by `(dx, dy)` pixels with constant fill.
#[allow(dead_code)]
fn shift_patch_48(
    bgr: &[u8; PATCH_RGB_LEN],
    mask: &[u8; PATCH_PIXELS],
    dx: i32,
    dy: i32,
) -> ([u8; PATCH_RGB_LEN], [u8; PATCH_PIXELS]) {
    let mut out_bgr = [0u8; PATCH_RGB_LEN];
    let mut out_m = [0u8; PATCH_PIXELS];
    let sz = PATCH_SIZE as i32;
    for y in 0..sz {
        let sy = y - dy;
        for x in 0..sz {
            let sx = x - dx;
            let di = (y * sz + x) as usize;
            if sx >= 0 && sx < sz && sy >= 0 && sy < sz {
                let si = (sy * sz + sx) as usize;
                out_bgr[di * 3] = bgr[si * 3];
                out_bgr[di * 3 + 1] = bgr[si * 3 + 1];
                out_bgr[di * 3 + 2] = bgr[si * 3 + 2];
                out_m[di] = mask[si];
            } else {
                out_bgr[di * 3] = SLOT_BG_BGR[0];
                out_bgr[di * 3 + 1] = SLOT_BG_BGR[1];
                out_bgr[di * 3 + 2] = SLOT_BG_BGR[2];
                out_m[di] = 0;
            }
        }
    }
    (out_bgr, out_m)
}

// =============================================================================
// Native NumPy `.npy` / `.npz` Reader & Writer
// =============================================================================

#[derive(Debug, Clone)]
struct NpyHeader {
    descr: String,
    shape: Vec<usize>,
    data_offset: usize,
}

fn parse_npy_header(bytes: &[u8]) -> Result<NpyHeader, AppError> {
    if bytes.len() < 10 || &bytes[0..6] != b"\x93NUMPY" {
        return Err(AppError::Parse("Некорректный заголовок .npy (magic)".to_string()));
    }
    let major = bytes[6];
    let (hdr_len, hdr_start) = if major == 1 {
        let l = u16::from_le_bytes([bytes[8], bytes[9]]) as usize;
        (l, 10)
    } else if major == 2 {
        if bytes.len() < 12 {
            return Err(AppError::Parse("Усечённый заголовок .npy v2".to_string()));
        }
        let l = u32::from_le_bytes([bytes[8], bytes[9], bytes[10], bytes[11]]) as usize;
        (l, 12)
    } else {
        return Err(AppError::Parse(format!("Неподдерживаемая версия .npy: {major}")));
    };

    let hdr_end = hdr_start + hdr_len;
    if bytes.len() < hdr_end {
        return Err(AppError::Parse("Усечённый словарь заголовка .npy".to_string()));
    }
    let hdr_str = std::str::from_utf8(&bytes[hdr_start..hdr_end])
        .map_err(|e| AppError::Parse(format!("Некорректный UTF-8 в заголовке .npy: {e}")))?;

    static DESCR_RE: OnceLock<Regex> = OnceLock::new();
    static SHAPE_RE: OnceLock<Regex> = OnceLock::new();
    let descr_re = DESCR_RE.get_or_init(|| Regex::new(r#"'descr'\s*:\s*'([^']+)'"#).unwrap());
    let shape_re = SHAPE_RE.get_or_init(|| Regex::new(r#"'shape'\s*:\s*\(([^)]*)\)"#).unwrap());

    let descr = descr_re
        .captures(hdr_str)
        .map(|c| c[1].to_string())
        .ok_or_else(|| AppError::Parse("В заголовке .npy отсутствует descr".to_string()))?;

    let shape_raw = shape_re
        .captures(hdr_str)
        .map(|c| c[1].to_string())
        .ok_or_else(|| AppError::Parse("В заголовке .npy отсутствует shape".to_string()))?;

    let mut shape = Vec::new();
    for part in shape_raw.split(',') {
        let trimmed = part.trim();
        if !trimmed.is_empty() {
            let dim = trimmed
                .parse::<usize>()
                .map_err(|e| AppError::Parse(format!("Ошибка shape в .npy: {e}")))?;
            shape.push(dim);
        }
    }

    Ok(NpyHeader {
        descr,
        shape,
        data_offset: hdr_end,
    })
}

fn build_npy_bytes(descr: &str, shape: &[usize], payload: &[u8]) -> Vec<u8> {
    let shape_str = if shape.len() == 1 {
        format!("({},)", shape[0])
    } else {
        let inner = shape
            .iter()
            .map(|d| d.to_string())
            .collect::<Vec<_>>()
            .join(", ");
        format!("({inner})")
    };
    let mut dict = format!("{{'descr': '{descr}', 'fortran_order': False, 'shape': {shape_str}, }}");
    // Total header size (10 + dict.len() + 1) padded to multiple of 64 bytes
    let prefix = 10usize;
    let total = prefix + dict.len() + 1;
    let pad = (64 - (total % 64)) % 64;
    for _ in 0..pad {
        dict.push(' ');
    }
    dict.push('\n');

    let mut out = Vec::with_capacity(prefix + dict.len() + payload.len());
    out.extend_from_slice(b"\x93NUMPY");
    out.push(1);
    out.push(0);
    out.extend_from_slice(&(dict.len() as u16).to_le_bytes());
    out.extend_from_slice(dict.as_bytes());
    out.extend_from_slice(payload);
    out
}

fn read_npy_i32_vec(bytes: &[u8]) -> Result<(Vec<usize>, Vec<i32>), AppError> {
    let hdr = parse_npy_header(bytes)?;
    let data = &bytes[hdr.data_offset..];
    let n = hdr.shape.iter().product::<usize>().max(1);
    if hdr.descr != "<i4" && hdr.descr != "=i4" && hdr.descr != "i4" {
        return Err(AppError::Parse(format!("Ожидался <i4, получено {}", hdr.descr)));
    }
    if data.len() < n * 4 {
        return Err(AppError::Parse("Недостаточно байт для массива i32".to_string()));
    }
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        let b = [data[i * 4], data[i * 4 + 1], data[i * 4 + 2], data[i * 4 + 3]];
        out.push(i32::from_le_bytes(b));
    }
    Ok((hdr.shape, out))
}

fn read_npy_u8_vec(bytes: &[u8]) -> Result<(Vec<usize>, Vec<u8>), AppError> {
    let hdr = parse_npy_header(bytes)?;
    if hdr.descr != "|u1" && hdr.descr != "u1" && hdr.descr != "<u1" {
        return Err(AppError::Parse(format!("Ожидался |u1, получено {}", hdr.descr)));
    }
    let n: usize = hdr.shape.iter().product();
    let data = &bytes[hdr.data_offset..];
    if data.len() < n {
        return Err(AppError::Parse("Недостаточно байт для массива u8".to_string()));
    }
    Ok((hdr.shape, data[..n].to_vec()))
}

fn read_npy_utf32_strings(bytes: &[u8]) -> Result<(Vec<usize>, Vec<String>), AppError> {
    let hdr = parse_npy_header(bytes)?;
    let Some(width_str) = hdr.descr.strip_prefix("<U") else {
        return Err(AppError::Parse(format!(
            "Ожидался <U<W>, получено {}",
            hdr.descr
        )));
    };
    let width = width_str
        .parse::<usize>()
        .map_err(|e| AppError::Parse(format!("Некорректная ширина <U: {e}")))?;
    let n: usize = hdr.shape.iter().product();
    let stride = width * 4;
    let data = &bytes[hdr.data_offset..];
    if data.len() < n * stride {
        return Err(AppError::Parse("Недостаточно байт для массива <U".to_string()));
    }

    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        let base = i * stride;
        let mut s = String::with_capacity(width);
        for c in 0..width {
            let off = base + c * 4;
            let cp = u32::from_le_bytes([data[off], data[off + 1], data[off + 2], data[off + 3]]);
            if cp == 0 {
                break;
            }
            if let Some(ch) = char::from_u32(cp) {
                s.push(ch);
            }
        }
        out.push(s);
    }
    Ok((hdr.shape, out))
}

fn encode_npy_utf32_strings(strings: &[String]) -> Vec<u8> {
    let max_chars = strings
        .iter()
        .map(|s| s.chars().count())
        .max()
        .unwrap_or(1)
        .max(1);
    let mut payload = Vec::with_capacity(strings.len() * max_chars * 4);
    for s in strings {
        let mut written = 0usize;
        for ch in s.chars().take(max_chars) {
            payload.extend_from_slice(&(ch as u32).to_le_bytes());
            written += 1;
        }
        for _ in written..max_chars {
            payload.extend_from_slice(&0u32.to_le_bytes());
        }
    }
    build_npy_bytes(&format!("<U{max_chars}"), &[strings.len()], &payload)
}

fn pack_bits_msb(bits: &[u8]) -> Vec<u8> {
    let n_bytes = (bits.len() + 7) / 8;
    let mut packed = vec![0u8; n_bytes];
    for (i, &b) in bits.iter().enumerate() {
        if b != 0 {
            packed[i / 8] |= 1u8 << (7 - (i % 8));
        }
    }
    packed
}

fn unpack_bits_msb(packed: &[u8], total_bits: usize) -> Vec<u8> {
    let mut out = Vec::with_capacity(total_bits);
    for i in 0..total_bits {
        let byte_idx = i / 8;
        if byte_idx >= packed.len() {
            out.push(0);
        } else {
            let bit = (packed[byte_idx] >> (7 - (i % 8))) & 1;
            out.push(bit);
        }
    }
    out
}

fn make_ui_mask(span: (i32, i32)) -> [bool; PATCH_PIXELS] {
    let mut m = [true; PATCH_PIXELS];
    let set_rect = |mask: &mut [bool; PATCH_PIXELS], x0: usize, y0: usize, x1: usize, y1: usize| {
        for y in y0..y1.min(PATCH_SIZE) {
            for x in x0..x1.min(PATCH_SIZE) {
                mask[y * PATCH_SIZE + x] = false;
            }
        }
    };
    if span.0 >= 2 && span.1 >= 2 {
        set_rect(&mut m, 0, 0, PATCH_SIZE, 15);
        set_rect(&mut m, 0, 38, 24, PATCH_SIZE);
    } else if span == (1, 2) {
        set_rect(&mut m, 0, 0, 11, PATCH_SIZE);
        set_rect(&mut m, 37, 0, PATCH_SIZE, PATCH_SIZE);
        set_rect(&mut m, 26, 0, PATCH_SIZE, 10);
        set_rect(&mut m, 0, 38, 32, PATCH_SIZE);
    } else {
        set_rect(&mut m, 26, 0, PATCH_SIZE, 12);
        set_rect(&mut m, 0, 35, 34, PATCH_SIZE);
        set_rect(&mut m, 0, 0, 13, 13);
    }
    set_rect(&mut m, 0, 0, PATCH_SIZE, 2);
    set_rect(&mut m, 0, PATCH_SIZE - 2, PATCH_SIZE, PATCH_SIZE);
    set_rect(&mut m, 0, 0, 2, PATCH_SIZE);
    set_rect(&mut m, PATCH_SIZE - 2, 0, PATCH_SIZE, PATCH_SIZE);
    m
}

fn compute_bgr_grad_vecs(
    bgr: &[u8; PATCH_RGB_LEN],
    mask: &[bool; PATCH_PIXELS],
) -> (Vec<f32>, Vec<f32>) {
    let mut fg_sum = 0.0f32;
    let mut fg_cnt = 0usize;
    for i in 0..PATCH_PIXELS {
        if mask[i] {
            fg_sum += bgr[i * 3] as f32 + bgr[i * 3 + 1] as f32 + bgr[i * 3 + 2] as f32;
            fg_cnt += 3;
        }
    }
    let mean_b = if fg_cnt > 0 { fg_sum / fg_cnt as f32 } else { 0.0 };
    let mut comp = vec![0.0f32; PATCH_RGB_LEN];
    let mut norm_sq = 0.0f32;
    for i in 0..PATCH_PIXELS {
        if mask[i] {
            let v0 = bgr[i * 3] as f32 - mean_b;
            let v1 = bgr[i * 3 + 1] as f32 - mean_b;
            let v2 = bgr[i * 3 + 2] as f32 - mean_b;
            comp[i * 3] = v0;
            comp[i * 3 + 1] = v1;
            comp[i * 3 + 2] = v2;
            norm_sq += v0 * v0 + v1 * v1 + v2 * v2;
        }
    }
    let norm = norm_sq.sqrt();
    if norm > 1e-5 {
        let inv = 1.0 / norm;
        for v in &mut comp {
            *v *= inv;
        }
    }

    let gray = bgr_to_gray_f32(bgr);
    let gm = sobel_3x3_mag(&gray, PATCH_SIZE, PATCH_SIZE);
    let mut g_sum = 0.0f32;
    let mut g_cnt = 0usize;
    for i in 0..PATCH_PIXELS {
        if mask[i] {
            g_sum += gm[i];
            g_cnt += 1;
        }
    }
    let mean_g = if g_cnt > 0 { g_sum / g_cnt as f32 } else { 0.0 };
    let mut grad = vec![0.0f32; PATCH_PIXELS];
    let mut gnorm_sq = 0.0f32;
    for i in 0..PATCH_PIXELS {
        if mask[i] {
            let gv = gm[i] - mean_g;
            grad[i] = gv;
            gnorm_sq += gv * gv;
        }
    }
    let gnorm = gnorm_sq.sqrt();
    if gnorm > 1e-5 {
        let inv = 1.0 / gnorm;
        for gv in &mut grad {
            *gv *= inv;
        }
    }

    (comp, grad)
}

fn build_vecs_from_raw(raw_comps: &[[u8; PATCH_RGB_LEN]]) -> (Vec<Vec<f32>>, Vec<Vec<f32>>) {
    let ui_base = make_ui_mask((1, 1));
    let pairs: Vec<(Vec<f32>, Vec<f32>)> = raw_comps
        .par_iter()
        .map(|patch| compute_bgr_grad_vecs(patch, &ui_base))
        .collect();
    let mut comps = Vec::with_capacity(pairs.len());
    let mut grads = Vec::with_capacity(pairs.len());
    for (c, g) in pairs {
        comps.push(c);
        grads.push(g);
    }
    (comps, grads)
}

// =============================================================================
// LootIconIndex
// =============================================================================

pub struct LootIconIndex {
    pub item_ids: Vec<String>,
    pub source_stems: Vec<String>,
    pub raw_comps: Vec<[u8; PATCH_RGB_LEN]>,
    pub masks: Vec<[u8; PATCH_PIXELS]>,
    comp_vecs: Vec<Vec<f32>>,
    grad_vecs: Vec<Vec<f32>>,
    id_to_idx: HashMap<String, usize>,
}

impl LootIconIndex {
    pub fn empty() -> Self {
        Self {
            item_ids: Vec::new(),
            source_stems: Vec::new(),
            raw_comps: Vec::new(),
            masks: Vec::new(),
            comp_vecs: Vec::new(),
            grad_vecs: Vec::new(),
            id_to_idx: HashMap::new(),
        }
    }

    pub fn from_raw(
        item_ids: Vec<String>,
        source_stems: Vec<String>,
        raw_comps: Vec<[u8; PATCH_RGB_LEN]>,
        masks: Vec<[u8; PATCH_PIXELS]>,
    ) -> Self {
        let (comp_vecs, grad_vecs) = build_vecs_from_raw(&raw_comps);
        let id_to_idx = item_ids
            .iter()
            .enumerate()
            .map(|(i, id)| (id.clone(), i))
            .collect();
        Self {
            item_ids,
            source_stems,
            raw_comps,
            masks,
            comp_vecs,
            grad_vecs,
            id_to_idx,
        }
    }

    pub fn size(&self) -> usize {
        self.item_ids.len()
    }

    pub fn contains_id(&self, item_id: &str) -> bool {
        self.id_to_idx.contains_key(item_id)
    }

    fn read_zip_entry(zip: &mut ZipArchive<File>, name: &str) -> Result<Vec<u8>, AppError> {
        let mut entry = zip
            .by_name(name)
            .map_err(|e| AppError::Parse(format!("В .npz не найден {name}: {e}")))?;
        let mut buf = Vec::with_capacity(entry.size() as usize);
        entry
            .read_to_end(&mut buf)
            .map_err(|e| AppError::Io(format!("Ошибка чтения {name} из .npz: {e}")))?;
        Ok(buf)
    }

    /// Load a v2/v3 NumPy `.npz` icon index natively in pure Rust.
    pub fn load_npz(
        path: &Path,
        catalog: Option<&LootCatalog>,
        expected_stems: Option<&[String]>,
    ) -> Result<Self, AppError> {
        let file = File::open(path)?;
        let mut zip = ZipArchive::new(file)
            .map_err(|e| AppError::Parse(format!("Ошибка открытия .npz архива: {e}")))?;

        let ver = if let Ok(v_bytes) = Self::read_zip_entry(&mut zip, "version.npy") {
            let (_, vals) = read_npy_i32_vec(&v_bytes)?;
            vals.first().copied().unwrap_or(1)
        } else {
            1
        };
        if ver != 2 && ver != INDEX_VERSION {
            return Err(AppError::Parse(format!(
                "Неподдерживаемая версия индекса .npz: {ver}"
            )));
        }

        let ids_bytes = Self::read_zip_entry(&mut zip, "item_ids.npy")?;
        let (_, cached_ids) = read_npy_utf32_strings(&ids_bytes)?;
        if cached_ids.is_empty() {
            return Err(AppError::Parse("Пустой item_ids в .npz".to_string()));
        }

        let cached_stems = if let Ok(s_bytes) = Self::read_zip_entry(&mut zip, "source_stems.npy") {
            let (_, stems) = read_npy_utf32_strings(&s_bytes)?;
            stems
        } else {
            cached_ids.clone()
        };

        if let Some(exp) = expected_stems {
            if cached_stems != exp {
                return Err(AppError::Parse(
                    "Список source_stems в .npz не совпадает с иконками на диске".to_string(),
                ));
            }
        }

        let raw_bytes = Self::read_zip_entry(&mut zip, "raw_comps.npy")?;
        let (raw_shape, raw_flat) = read_npy_u8_vec(&raw_bytes)?;
        let n = cached_ids.len();
        if raw_shape.len() != 4
            || raw_shape[0] != n
            || raw_shape[1] != PATCH_SIZE
            || raw_shape[2] != PATCH_SIZE
            || raw_shape[3] != 3
        {
            return Err(AppError::Parse(format!(
                "Некорректная форма raw_comps: {raw_shape:?}, ожидалось ({n}, {PATCH_SIZE}, {PATCH_SIZE}, 3)"
            )));
        }

        let total_bits = n * PATCH_PIXELS;
        let masks_flat = if let Ok(mp_bytes) = Self::read_zip_entry(&mut zip, "masks_packed.npy") {
            let (_, packed) = read_npy_u8_vec(&mp_bytes)?;
            unpack_bits_msb(&packed, total_bits)
        } else {
            let m_bytes = Self::read_zip_entry(&mut zip, "masks.npy")?;
            let (_, m) = read_npy_u8_vec(&m_bytes)?;
            if m.len() < total_bits {
                return Err(AppError::Parse("Недостаточно данных в masks.npy".to_string()));
            }
            m[..total_bits].to_vec()
        };

        let mut kept_ids = Vec::with_capacity(n);
        let mut kept_stems = Vec::with_capacity(n);
        let mut kept_raw = Vec::with_capacity(n);
        let mut kept_masks = Vec::with_capacity(n);

        for i in 0..n {
            if let Some(cat) = catalog {
                if !cat.by_id.is_empty() && !cat.by_id.contains_key(&cached_ids[i]) {
                    continue;
                }
            }
            kept_ids.push(cached_ids[i].clone());
            kept_stems.push(
                cached_stems
                    .get(i)
                    .cloned()
                    .unwrap_or_else(|| cached_ids[i].clone()),
            );
            let mut rc = [0u8; PATCH_RGB_LEN];
            rc.copy_from_slice(&raw_flat[i * PATCH_RGB_LEN..(i + 1) * PATCH_RGB_LEN]);
            kept_raw.push(rc);
            let mut mk = [0u8; PATCH_PIXELS];
            mk.copy_from_slice(&masks_flat[i * PATCH_PIXELS..(i + 1) * PATCH_PIXELS]);
            kept_masks.push(mk);
        }

        if kept_ids.is_empty() {
            return Err(AppError::Parse(
                "Ни одна иконка из .npz не совпала с каталогом".to_string(),
            ));
        }

        Ok(Self::from_raw(kept_ids, kept_stems, kept_raw, kept_masks))
    }

    /// Save this index in Python-compatible v3 `.npz` format atomically.
    pub fn save_npz(&self, path: &Path) -> Result<(), AppError> {
        if let Some(parent) = path.parent() {
            if !parent.as_os_str().is_empty() {
                fs::create_dir_all(parent)?;
            }
        }
        let pid = std::process::id();
        let tmp = path.with_file_name(format!(
            "{}.{pid}.tmp.npz",
            path.file_name()
                .and_then(|s| s.to_str())
                .unwrap_or("loot_icon_index.npz")
        ));

        let file = File::create(&tmp)?;
        let mut zip = ZipWriter::new(file);
        let opts = SimpleFileOptions::default().compression_method(CompressionMethod::Deflated);

        let n = self.item_ids.len();
        let ver_npy = build_npy_bytes("<i4", &[1], &INDEX_VERSION.to_le_bytes());
        zip.start_file("version.npy", opts)
            .map_err(|e| AppError::Io(e.to_string()))?;
        zip.write_all(&ver_npy)?;

        let ids_npy = encode_npy_utf32_strings(&self.item_ids);
        zip.start_file("item_ids.npy", opts)
            .map_err(|e| AppError::Io(e.to_string()))?;
        zip.write_all(&ids_npy)?;

        let stems_ref = if self.source_stems.len() == n {
            &self.source_stems
        } else {
            &self.item_ids
        };
        let stems_npy = encode_npy_utf32_strings(stems_ref);
        zip.start_file("source_stems.npy", opts)
            .map_err(|e| AppError::Io(e.to_string()))?;
        zip.write_all(&stems_npy)?;

        let mut raw_flat = Vec::with_capacity(n * PATCH_RGB_LEN);
        for rc in &self.raw_comps {
            raw_flat.extend_from_slice(rc);
        }
        let raw_npy = build_npy_bytes("|u1", &[n, PATCH_SIZE, PATCH_SIZE, 3], &raw_flat);
        zip.start_file("raw_comps.npy", opts)
            .map_err(|e| AppError::Io(e.to_string()))?;
        zip.write_all(&raw_npy)?;

        let mut masks_bits = Vec::with_capacity(n * PATCH_PIXELS);
        for m in &self.masks {
            masks_bits.extend_from_slice(m);
        }
        let packed = pack_bits_msb(&masks_bits);
        let masks_npy = build_npy_bytes("|u1", &[packed.len()], &packed);
        zip.start_file("masks_packed.npy", opts)
            .map_err(|e| AppError::Io(e.to_string()))?;
        zip.write_all(&masks_npy)?;

        zip.finish().map_err(|e| AppError::Io(e.to_string()))?;

        #[cfg(windows)]
        {
            if path.exists() {
                let _ = fs::remove_file(path);
            }
        }
        fs::rename(&tmp, path)?;
        Ok(())
    }

    fn count_npz_items(path: &Path, catalog: Option<&LootCatalog>) -> usize {
        let Ok(file) = File::open(path) else {
            return 0;
        };
        let Ok(mut zip) = ZipArchive::new(file) else {
            return 0;
        };
        let Ok(ids_bytes) = Self::read_zip_entry(&mut zip, "item_ids.npy") else {
            return 0;
        };
        let Ok((_, ids)) = read_npy_utf32_strings(&ids_bytes) else {
            return 0;
        };
        match catalog {
            Some(cat) if !cat.by_id.is_empty() => {
                ids.iter().filter(|id| cat.by_id.contains_key(*id)).count()
            }
            _ => ids.len(),
        }
    }

    pub fn build_or_load(
        icons_dir: &Path,
        index_path: &Path,
        catalog: &LootCatalog,
        force_rebuild: bool,
        bundled_index_path: Option<&Path>,
    ) -> Self {
        let bundled_buf: Option<PathBuf> = bundled_index_path
            .map(Path::to_path_buf)
            .or_else(|| resolve_local_asset_path("assets/loot_bundle/loot_icon_index.npz"));

        let mut valid_files: Vec<PathBuf> = Vec::new();
        if icons_dir.is_dir() {
            if let Ok(rd) = fs::read_dir(icons_dir) {
                for entry in rd.flatten() {
                    let p = entry.path();
                    if p.extension().and_then(|s| s.to_str()) == Some("png") {
                        let stem = p
                            .file_stem()
                            .and_then(|s| s.to_str())
                            .unwrap_or("")
                            .to_string();
                        if !stem.is_empty()
                            && (catalog.by_id.is_empty() || catalog.by_id.contains_key(&stem))
                        {
                            valid_files.push(p);
                        }
                    }
                }
            }
        }
        valid_files.sort();
        let valid_stems: Vec<String> = valid_files
            .iter()
            .filter_map(|p| p.file_stem().and_then(|s| s.to_str()).map(String::from))
            .collect();

        if !force_rebuild {
            if !valid_stems.is_empty() {
                // Check bundled count BEFORE loading disk_idx so we never double-load NPZ files.
                if let Some(ref bp) = bundled_buf {
                    if bp.is_file() && Self::count_npz_items(bp, Some(catalog)) > valid_stems.len()
                    {
                        if let Ok(b_idx) = Self::load_npz(bp, Some(catalog), None) {
                            if b_idx.size() > valid_stems.len() {
                                return b_idx;
                            }
                        }
                    }
                }
                if index_path.is_file() {
                    if let Ok(idx) = Self::load_npz(index_path, Some(catalog), Some(&valid_stems)) {
                        return idx;
                    }
                }
            } else {
                if index_path.is_file() {
                    if let Ok(idx) = Self::load_npz(index_path, Some(catalog), None) {
                        return idx;
                    }
                }
                if let Some(ref bp) = bundled_buf {
                    if bp.is_file() {
                        if let Ok(idx) = Self::load_npz(bp, Some(catalog), None) {
                            return idx;
                        }
                    }
                }
                return Self::empty();
            }
        }

        let built: Vec<(String, [u8; PATCH_RGB_LEN], [u8; PATCH_PIXELS])> = valid_files
            .par_iter()
            .filter_map(|p| {
                let stem = p.file_stem()?.to_str()?.to_string();
                let img = image::open(p).ok()?.to_rgba8();
                let iw = img.width() as usize;
                let ih = img.height() as usize;
                if iw == 0 || ih == 0 {
                    return None;
                }
                let pad = 2usize;
                let sc = ((PATCH_SIZE - 2 * pad) as f32 / iw as f32)
                    .min((PATCH_SIZE - 2 * pad) as f32 / ih as f32);
                let nw = ((iw as f32 * sc).round() as u32).max(1);
                let nh = ((ih as f32 * sc).round() as u32).max(1);
                let resized = image::imageops::resize(&img, nw, nh, FilterType::Triangle);

                let mut comp = [0u8; PATCH_RGB_LEN];
                for i in 0..PATCH_PIXELS {
                    comp[i * 3] = SLOT_BG_BGR[0];
                    comp[i * 3 + 1] = SLOT_BG_BGR[1];
                    comp[i * 3 + 2] = SLOT_BG_BGR[2];
                }
                let mut mask = [0u8; PATCH_PIXELS];
                let ox = (PATCH_SIZE - nw as usize) / 2;
                let oy = (PATCH_SIZE - nh as usize) / 2;

                for y in 0..(nh as usize) {
                    for x in 0..(nw as usize) {
                        let [r, g, b, a_u8] = resized.get_pixel(x as u32, y as u32).0;
                        let a = a_u8 as f32 / 255.0;
                        let di = (oy + y) * PATCH_SIZE + (ox + x);
                        comp[di * 3] =
                            (b as f32 * a + SLOT_BG_BGR[0] as f32 * (1.0 - a)).clamp(0.0, 255.0) as u8;
                        comp[di * 3 + 1] =
                            (g as f32 * a + SLOT_BG_BGR[1] as f32 * (1.0 - a)).clamp(0.0, 255.0) as u8;
                        comp[di * 3 + 2] =
                            (r as f32 * a + SLOT_BG_BGR[2] as f32 * (1.0 - a)).clamp(0.0, 255.0) as u8;
                        mask[di] = if a_u8 > 90 { 1 } else { 0 };
                    }
                }
                Some((stem, comp, mask))
            })
            .collect();

        if built.is_empty() {
            if let Some(ref bp) = bundled_buf {
                if bp.is_file() {
                    if let Ok(idx) = Self::load_npz(bp, Some(catalog), None) {
                        return idx;
                    }
                }
            }
            return Self::empty();
        }

        let mut item_ids = Vec::with_capacity(built.len());
        let mut raw_comps = Vec::with_capacity(built.len());
        let mut masks = Vec::with_capacity(built.len());
        for (id, c, m) in built {
            item_ids.push(id);
            raw_comps.push(c);
            masks.push(m);
        }
        let idx = Self::from_raw(item_ids, valid_stems, raw_comps, masks);
        let _ = idx.save_npz(index_path);
        idx
    }

    /// Download missing open-world icon PNGs into `icons_dir`. Returns `(downloaded, total_target)`.
    pub async fn download_missing_icons<F>(
        catalog: &LootCatalog,
        icons_dir: &Path,
        categories: Option<&[&str]>,
        mut progress_cb: Option<F>,
    ) -> (usize, usize)
    where
        F: FnMut(usize, usize, usize),
    {
        let _ = fs::create_dir_all(icons_dir);
        let cats = categories.unwrap_or(CORE_LOOT_CATEGORIES);
        let use_open_world = cats == CORE_LOOT_CATEGORIES;
        let cat_set: HashSet<&str> = cats.iter().copied().collect();

        let targets: Vec<LootItemInfo> = catalog
            .items
            .iter()
            .filter(|it| {
                !it.icon_path.is_empty()
                    && (cat_set.is_empty() || cat_set.contains(it.category.as_str()))
                    && (!use_open_world || is_open_world_loot(it))
                    && !icons_dir.join(format!("{}.png", it.item_id)).is_file()
            })
            .cloned()
            .collect();

        let total = targets.len();
        if total == 0 {
            return (0, 0);
        }

        let client = reqwest::Client::builder()
            .timeout(Duration::from_secs(6))
            .pool_max_idle_per_host(16)
            .build();
        let Ok(client) = client else {
            return (0, total);
        };

        let sem = std::sync::Arc::new(tokio::sync::Semaphore::new(12));
        let mut handles = Vec::with_capacity(total);
        let out_dir = icons_dir.to_path_buf();

        for it in targets {
            let cli = client.clone();
            let permit_sem = sem.clone();
            let dir = out_dir.clone();
            handles.push(tokio::spawn(async move {
                let _permit = permit_sem.acquire().await.ok();
                let out_path = dir.join(format!("{}.png", it.item_id));
                if let Some(local) = resolve_local_asset_path(&it.icon_path) {
                    let tmp = out_path.with_extension("tmp");
                    if fs::copy(&local, &tmp).is_ok() {
                        #[cfg(windows)]
                        if out_path.exists() {
                            let _ = fs::remove_file(&out_path);
                        }
                        if fs::rename(&tmp, &out_path).is_ok() {
                            return true;
                        }
                    }
                    return false;
                }

                let urls: Vec<String> = if it.icon_path.starts_with("http://")
                    || it.icon_path.starts_with("https://")
                {
                    vec![
                        it.icon_path.clone(),
                        format!(
                            "https://cdn3.stalzone.wiki/exbo_item_parser/other/{}.png",
                            it.item_id
                        ),
                    ]
                } else {
                    let rel = if it.icon_path.starts_with('/') {
                        it.icon_path.clone()
                    } else {
                        format!("/{}", it.icon_path)
                    };
                    DB_BASE_URLS.iter().map(|b| format!("{b}{rel}")).collect()
                };

                for url in urls {
                    if let Ok(resp) = cli.get(&url).send().await {
                        if resp.status().is_success() {
                            if let Ok(bytes) = resp.bytes().await {
                                if bytes.starts_with(b"\x89PNG\r\n\x1a\n") {
                                    let tmp = out_path.with_extension("tmp");
                                    if fs::write(&tmp, &bytes).is_ok() {
                                        #[cfg(windows)]
                                        if out_path.exists() {
                                            let _ = fs::remove_file(&out_path);
                                        }
                                        if fs::rename(&tmp, &out_path).is_ok() {
                                            return true;
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
                false
            }));
        }

        let mut done = 0usize;
        let mut downloaded = 0usize;
        for h in handles {
            let ok = h.await.unwrap_or(false);
            done += 1;
            if ok {
                downloaded += 1;
            }
            if let Some(ref mut cb) = progress_cb {
                cb(done, total, downloaded);
            }
        }
        (downloaded, total)
    }

    /// Coarse-to-fine patch matching returning `(item_id, score, mask_48)` sorted best-first.
    pub fn match_patch(
        &self,
        patch_bgr: &BgrImage,
        span: (i32, i32),
        top_k: usize,
    ) -> Vec<(String, f64, [u8; PATCH_PIXELS])> {
        self.match_patch_internal(patch_bgr, span, top_k, true)
    }

    fn match_patch_internal(
        &self,
        patch_bgr: &BgrImage,
        span: (i32, i32),
        top_k: usize,
        parallel_inner: bool,
    ) -> Vec<(String, f64, [u8; PATCH_PIXELS])> {
        if self.size() == 0 {
            return Vec::new();
        }

        let pw = patch_bgr.width;
        let ph = patch_bgr.height;
        let mut q_ui = make_ui_mask(span);

        let (q_res, q_crop) = if span.0 != span.1 {
            let mut canv = BgrImage::new(PATCH_SIZE, PATCH_SIZE, SLOT_BG_BGR);
            let sc = ((PATCH_SIZE - 2) as f32 / pw.max(1) as f32)
                .min((PATCH_SIZE - 2) as f32 / ph.max(1) as f32);
            let nw = ((pw as f32 * sc).round() as usize).max(1);
            let nh = ((ph as f32 * sc).round() as usize).max(1);
            let ox = (PATCH_SIZE - nw) / 2;
            let oy = (PATCH_SIZE - nh) / 2;
            let small = patch_bgr.resize(nw, nh, FilterType::Triangle);
            for y in 0..nh {
                for x in 0..nw {
                    canv.set_bgr(ox + x, oy + y, small.get_bgr(x, y));
                }
            }
            let mut arr = [0u8; PATCH_RGB_LEN];
            arr.copy_from_slice(&canv.data);
            (arr, None)
        } else {
            let res = patch_bgr.resize_48();
            let crop = if pw >= 16 && ph >= 16 {
                let cx0 = (pw / 16).max(1);
                let cy0 = (ph / 16).max(1);
                let inner = patch_bgr.crop(cx0, cy0, pw - 2 * cx0, ph - 2 * cy0);
                if inner.width > 0 && inner.height > 0 {
                    Some(inner.resize_48())
                } else {
                    None
                }
            } else {
                None
            };
            (res, crop)
        };

        // Suppress outer border, bottom rarity bar, and bright white UI text
        for y in 0..PATCH_SIZE {
            for x in 0..PATCH_SIZE {
                if y < 3 || y >= PATCH_SIZE - 5 || x < 3 || x >= PATCH_SIZE - 3 {
                    q_ui[y * PATCH_SIZE + x] = false;
                }
            }
        }
        let mut eff_m = q_ui;
        let mut eff_count = 0usize;
        for y in 0..PATCH_SIZE {
            let in_white_zone = y < 15 || y >= 35;
            for x in 0..PATCH_SIZE {
                let i = y * PATCH_SIZE + x;
                if eff_m[i] && in_white_zone {
                    let (_h, s, v) =
                        bgr_to_hsv_pixel(q_res[i * 3], q_res[i * 3 + 1], q_res[i * 3 + 2]);
                    if v > 165 && s < 45 {
                        eff_m[i] = false;
                    }
                }
                if eff_m[i] {
                    eff_count += 1;
                }
            }
        }
        if eff_count < 64 {
            eff_m = q_ui;
        }

        let (qv, qgm) = compute_bgr_grad_vecs(&q_res, &eff_m);

        // Coarse score across all icons (parallel with rayon only when outer loop is sequential)
        let score_coarse = |idx: usize| -> (usize, f32) {
            let cv = &self.comp_vecs[idx];
            let gv = &self.grad_vecs[idx];
            let mut dot_c = 0.0f32;
            for (a, b) in cv.iter().zip(qv.iter()) {
                dot_c += a * b;
            }
            let mut dot_g = 0.0f32;
            for (a, b) in gv.iter().zip(qgm.iter()) {
                dot_g += a * b;
            }
            (idx, 0.25 * dot_c + 0.75 * dot_g)
        };
        let mut coarse: Vec<(usize, f32)> = if parallel_inner {
            (0..self.size()).into_par_iter().map(score_coarse).collect()
        } else {
            (0..self.size()).map(score_coarse).collect()
        };

        let top_n = 40.min(coarse.len());
        if coarse.len() > top_n {
            coarse.select_nth_unstable_by(top_n - 1, |a, b| b.1.total_cmp(&a.1));
            coarse.truncate(top_n);
        }
        coarse.sort_unstable_by(|a, b| b.1.total_cmp(&a.1));

        // Precompute query LAB + gradient magnitude
        let q_lab = bgr_48_to_lab(&q_res);
        let q_gm = sobel_3x3_mag(&bgr_to_gray_f32(&q_res), PATCH_SIZE, PATCH_SIZE);
        let q_crop_data = q_crop.as_ref().map(|c| {
            let lab = bgr_48_to_lab(c);
            let gm = sobel_3x3_mag(&bgr_to_gray_f32(c), PATCH_SIZE, PATCH_SIZE);
            (c, gm, lab)
        });

        let score_pair = |qf: &[u8; PATCH_RGB_LEN],
                          qg: &[f32],
                          ql: &[[f32; 3]; PATCH_PIXELS],
                          tf: &[u8; PATCH_RGB_LEN],
                          tg: &[f32],
                          tl: &[[f32; 3]; PATCH_PIXELS],
                          shifted_m: &[u8; PATCH_PIXELS]|
         -> f32 {
            let mut fg_m = [false; PATCH_PIXELS];
            let mut fg_cnt = 0usize;
            for i in 0..PATCH_PIXELS {
                if eff_m[i] && shifted_m[i] > 0 {
                    fg_m[i] = true;
                    fg_cnt += 1;
                }
            }
            if fg_cnt >= 48 {
                let zncc_fg = zncc_rgb(qf, tf, &fg_m, fg_cnt);
                let g_zncc_fg = zncc_scalar(qg, tg, &fg_m, fg_cnt);

                // LAB similarity (mean-centered L, raw a/b)
                let mut ql_mean = 0.0f32;
                let mut tl_mean = 0.0f32;
                for i in 0..PATCH_PIXELS {
                    if fg_m[i] {
                        ql_mean += ql[i][0];
                        tl_mean += tl[i][0];
                    }
                }
                ql_mean /= fg_cnt as f32;
                tl_mean /= fg_cnt as f32;
                let mut w_sum = 0.0f32;
                for i in 0..PATCH_PIXELS {
                    if fg_m[i] {
                        let dl = ((ql[i][0] - ql_mean) - (tl[i][0] - tl_mean)).abs();
                        let da = (ql[i][1] - tl[i][1]).abs();
                        let db = (ql[i][2] - tl[i][2]).abs();
                        w_sum += 0.35 * dl + 1.45 * da + 1.45 * db;
                    }
                }
                let lab_sim = (1.0 - (w_sum / fg_cnt as f32) / 45.0).max(0.0);

                let mut bin_m = [false; PATCH_PIXELS];
                for i in 0..PATCH_PIXELS {
                    bin_m[i] = shifted_m[i] > 0;
                }
                let dilated = dilate_3x3_48(&bin_m);
                let mut dil_m = [false; PATCH_PIXELS];
                let mut dil_cnt = 0usize;
                for i in 0..PATCH_PIXELS {
                    if dilated[i] && eff_m[i] {
                        dil_m[i] = true;
                        dil_cnt += 1;
                    }
                }
                let dil_g_zncc = if dil_cnt >= 48 {
                    zncc_scalar(qg, tg, &dil_m, dil_cnt)
                } else {
                    g_zncc_fg
                };

                0.36 * zncc_fg.max(0.0)
                    + 0.30 * g_zncc_fg.max(0.0)
                    + 0.12 * dil_g_zncc.max(0.0)
                    + 0.22 * lab_sim
            } else {
                let mut cnt = 0usize;
                let mut w_sum = 0.0f32;
                for i in 0..PATCH_PIXELS {
                    if eff_m[i] {
                        let dl = (ql[i][0] - tl[i][0]).abs();
                        let da = (ql[i][1] - tl[i][1]).abs();
                        let db = (ql[i][2] - tl[i][2]).abs();
                        w_sum += 0.5 * dl + 1.4 * da + 1.4 * db;
                        cnt += 1;
                    }
                }
                let lab_sim = if cnt > 0 {
                    (1.0 - (w_sum / cnt as f32) / 45.0).max(0.0)
                } else {
                    0.0
                };
                let zncc = zncc_rgb(qf, tf, &eff_m, cnt);
                let g_zncc = zncc_scalar(qg, tg, &eff_m, cnt);
                0.42 * zncc.max(0.0) + 0.28 * g_zncc.max(0.0) + 0.30 * lab_sim
            }
        };

        // Stage 1: unshifted score across top_n candidates, keeping precomputed Sobel/Lab for Stage 2.
        let score_s1 = |&(idx, _): &(usize, f32)| -> (usize, f32, Vec<f32>, Box<[[f32; 3]; PATCH_PIXELS]>) {
            let t_bgr = &self.raw_comps[idx];
            let full_m = &self.masks[idx];
            let tg = sobel_3x3_mag(&bgr_to_gray_f32(t_bgr), PATCH_SIZE, PATCH_SIZE);
            let tl = Box::new(bgr_48_to_lab(t_bgr));
            let mut s = score_pair(&q_res, &q_gm, &q_lab, t_bgr, &tg, &tl, full_m);
            if let Some((qc, ref qcg, ref qcl)) = q_crop_data {
                let s_crop = score_pair(qc, qcg, qcl, t_bgr, &tg, &tl, full_m);
                if s_crop > s {
                    s = s_crop;
                }
            }
            (idx, s, tg, tl)
        };
        let mut stage1: Vec<(usize, f32, Vec<f32>, Box<[[f32; 3]; PATCH_PIXELS]>)> = if parallel_inner {
            coarse.par_iter().map(score_s1).collect()
        } else {
            coarse.iter().map(score_s1).collect()
        };

        stage1.sort_unstable_by(|a, b| b.1.total_cmp(&a.1));
        let refine_count = 10.min(stage1.len());

        // Precompute shifted query arrays once (8 shifts) instead of running Sobel+Lab 80× on templates!
        let mut shifted_queries: Vec<([u8; PATCH_RGB_LEN], Vec<f32>, Box<[[f32; 3]; PATCH_PIXELS]>)> =
            Vec::with_capacity(8);
        for &dx in &[-2i32, 0, 2] {
            for &dy in &[-2i32, 0, 2] {
                if dx == 0 && dy == 0 {
                    continue;
                }
                let mut sq_bgr = [0u8; PATCH_RGB_LEN];
                let mut sq_gm = vec![0.0f32; PATCH_PIXELS];
                let mut sq_lab = Box::new([[0.0f32; 3]; PATCH_PIXELS]);
                for y in 0..PATCH_SIZE {
                    let sy = y as i32 - dy;
                    if !(0..PATCH_SIZE as i32).contains(&sy) {
                        continue;
                    }
                    let syu = sy as usize;
                    for x in 0..PATCH_SIZE {
                        let sx = x as i32 - dx;
                        if !(0..PATCH_SIZE as i32).contains(&sx) {
                            continue;
                        }
                        let src = syu * PATCH_SIZE + sx as usize;
                        let dst = y * PATCH_SIZE + x;
                        sq_bgr[dst * 3] = q_res[src * 3];
                        sq_bgr[dst * 3 + 1] = q_res[src * 3 + 1];
                        sq_bgr[dst * 3 + 2] = q_res[src * 3 + 2];
                        sq_gm[dst] = q_gm[src];
                        sq_lab[dst] = q_lab[src];
                    }
                }
                shifted_queries.push((sq_bgr, sq_gm, sq_lab));
            }
        }

        // Stage 2: 3×3 shift neighborhood on top candidates reusing precomputed template Sobel & Lab
        let score_s2 = |(rank, (idx, mut best_s, tg, tl)): (usize, (usize, f32, Vec<f32>, Box<[[f32; 3]; PATCH_PIXELS]>))| -> (String, f64, [u8; PATCH_PIXELS]) {
            let t_bgr = &self.raw_comps[idx];
            let full_m = &self.masks[idx];
            if rank < refine_count {
                for (sq_bgr, sq_gm, sq_lab) in &shifted_queries {
                    let s = score_pair(sq_bgr, sq_gm, sq_lab, t_bgr, &tg, &tl, full_m);
                    if s > best_s {
                        best_s = s;
                    }
                }
            }
            (
                self.item_ids[idx].clone(),
                (best_s as f64).min(1.0),
                *full_m,
            )
        };
        let mut scored: Vec<(String, f64, [u8; PATCH_PIXELS])> = if parallel_inner {
            stage1.into_par_iter().enumerate().map(score_s2).collect()
        } else {
            stage1.into_iter().enumerate().map(score_s2).collect()
        };

        scored.sort_unstable_by(|a, b| b.1.total_cmp(&a.1));
        scored.truncate(top_k);
        scored
    }
}

fn zncc_rgb(
    a: &[u8; PATCH_RGB_LEN],
    b: &[u8; PATCH_RGB_LEN],
    mask: &[bool; PATCH_PIXELS],
    cnt: usize,
) -> f32 {
    if cnt == 0 {
        return 0.0;
    }
    let n = (cnt * 3) as f32;
    let mut sum_a = 0.0f32;
    let mut sum_b = 0.0f32;
    for i in 0..PATCH_PIXELS {
        if mask[i] {
            sum_a += a[i * 3] as f32 + a[i * 3 + 1] as f32 + a[i * 3 + 2] as f32;
            sum_b += b[i * 3] as f32 + b[i * 3 + 1] as f32 + b[i * 3 + 2] as f32;
        }
    }
    let ma = sum_a / n;
    let mb = sum_b / n;
    let mut dot = 0.0f32;
    let mut na = 0.0f32;
    let mut nb = 0.0f32;
    for i in 0..PATCH_PIXELS {
        if mask[i] {
            for c in 0..3 {
                let da = a[i * 3 + c] as f32 - ma;
                let db = b[i * 3 + c] as f32 - mb;
                dot += da * db;
                na += da * da;
                nb += db * db;
            }
        }
    }
    let den = na.sqrt() * nb.sqrt();
    if den > 1e-10 {
        dot / den
    } else {
        0.0
    }
}

fn zncc_scalar(a: &[f32], b: &[f32], mask: &[bool; PATCH_PIXELS], cnt: usize) -> f32 {
    if cnt == 0 {
        return 0.0;
    }
    let n = cnt as f32;
    let mut sum_a = 0.0f32;
    let mut sum_b = 0.0f32;
    for i in 0..PATCH_PIXELS {
        if mask[i] {
            sum_a += a[i];
            sum_b += b[i];
        }
    }
    let ma = sum_a / n;
    let mb = sum_b / n;
    let mut dot = 0.0f32;
    let mut na = 0.0f32;
    let mut nb = 0.0f32;
    for i in 0..PATCH_PIXELS {
        if mask[i] {
            let da = a[i] - ma;
            let db = b[i] - mb;
            dot += da * db;
            na += da * da;
            nb += db * db;
        }
    }
    let den = na.sqrt() * nb.sqrt();
    if den > 1e-10 {
        dot / den
    } else {
        0.0
    }
}

// =============================================================================
// Inventory Grid Detection
// =============================================================================

fn percentile_f32(vals: &[f32], pct: f32) -> f32 {
    if vals.is_empty() {
        return 0.0;
    }
    let mut sorted = vals.to_vec();
    sorted.sort_unstable_by(|a, b| a.total_cmp(b));
    let idx = ((pct / 100.0) * (sorted.len() - 1) as f32).clamp(0.0, (sorted.len() - 1) as f32);
    let lo = idx.floor() as usize;
    let hi = idx.ceil() as usize;
    if lo == hi {
        sorted[lo]
    } else {
        let t = idx - lo as f32;
        sorted[lo] * (1.0 - t) + sorted[hi] * t
    }
}

fn find_axis_grid(
    sig: &[f32],
    length: usize,
    p_min: usize,
    p_max: usize,
    candidate_pitches: Option<&[usize]>,
) -> (f32, f32, f32) {
    let mut best = (
        -1e9_f32,
        64usize.min(p_min.max(length / 2)) as f32,
        0.0_f32,
    );

    let top_p: Vec<usize> = if let Some(cands) = candidate_pitches {
        cands
            .iter()
            .copied()
            .filter(|&p| p >= p_min && p < length)
            .collect()
    } else {
        let upper = p_max.min(length / 2 + 1).max(p_min + 1);
        let mut ac: Vec<(f32, usize)> = (p_min..upper)
            .map(|p| {
                let mut sum = 0.0f32;
                let cnt = length.saturating_sub(p);
                for i in 0..cnt {
                    sum += sig[i] * sig[i + p];
                }
                let mean = if cnt > 0 { sum / cnt as f32 } else { 0.0 };
                (mean, p)
            })
            .collect();
        ac.sort_unstable_by(|a, b| b.0.total_cmp(&a.0));
        ac.into_iter().take(10).map(|(_, p)| p).collect()
    };

    // Always test subharmonics (p0/2, p0/3) so fundamental period beats 2x/3x harmonics
    let mut expanded = Vec::new();
    let mut seen_p = HashSet::new();
    for p0 in top_p {
        for div in [1usize, 2, 3] {
            let q = ((p0 as f32) / (div as f32)).round() as usize;
            if q >= p_min && q < length && seen_p.insert(q) {
                expanded.push(q);
            }
        }
    }

    // 3-tap max pool
    let mut sig_max = sig.to_vec();
    if length > 1 {
        for i in 1..length {
            sig_max[i] = sig_max[i].max(sig[i - 1]);
        }
        for i in 0..(length - 1) {
            sig_max[i] = sig_max[i].max(sig[i + 1]);
        }
    }

    for p0 in expanded {
        for step in 0..=16 {
            let dp = -2.0 + (step as f32) * 0.25;
            let pf = p0 as f32 + dp;
            if pf < p_min as f32 || (length as f32 / pf) < 2.0 {
                continue;
            }
            let max_ox = pf.ceil() as usize;
            for ox in 0..max_ox {
                let oxf = ox as f32;
                let k_max = ((length as f32 - oxf) / pf).max(0.0) as usize;
                let mut on_sum = 0.0f32;
                let mut on_cnt = 0usize;
                let mut mid2_sum = 0.0f32;
                let mut mid2_cnt = 0usize;
                let mut mid3_sum = 0.0f32;
                let mut mid3_cnt = 0usize;

                for k in 0..=k_max {
                    let xf = oxf + (k as f32) * pf;
                    let xi = xf.round() as isize;
                    if xi >= 0 && (xi as usize) < length {
                        on_sum += sig_max[xi as usize];
                        on_cnt += 1;
                    }
                    if k < k_max {
                        let m2 = (xf + 0.5 * pf).round() as isize;
                        if m2 >= 0 && (m2 as usize) < length {
                            mid2_sum += sig_max[m2 as usize];
                            mid2_cnt += 1;
                        }
                        for frac in [1.0f32 / 3.0, 2.0 / 3.0] {
                            let m3 = (xf + frac * pf).round() as isize;
                            if m3 >= 0 && (m3 as usize) < length {
                                mid3_sum += sig_max[m3 as usize];
                                mid3_cnt += 1;
                            }
                        }
                    }
                }
                if on_cnt < 2 {
                    continue;
                }
                let on_sc = on_sum / on_cnt as f32;
                let mid2_sc = if mid2_cnt > 0 {
                    mid2_sum / mid2_cnt as f32
                } else {
                    0.0
                };
                let mid3_sc = if mid3_cnt > 0 {
                    mid3_sum / mid3_cnt as f32
                } else {
                    0.0
                };
                let sc = on_sc - 0.85 * mid2_sc.max(mid3_sc);
                if sc > best.0 {
                    best = (sc, pf, oxf);
                }
            }
        }
    }
    best
}

fn build_axis_lines(ox: f32, pitch: f32, length: usize) -> Vec<usize> {
    let k_end = ((length as f32 - ox) / pitch).max(0.0) as usize + 2;
    let mut lines: Vec<usize> = (0..k_end)
        .map(|k| (ox + k as f32 * pitch).round() as isize)
        .filter(|&v| v >= 0 && (v as usize) < length)
        .map(|v| v as usize)
        .collect();
    if lines.is_empty() {
        return vec![0, length.saturating_sub(1)];
    }
    if lines[0] as f32 > pitch * 0.7 {
        lines.insert(0, 0);
    }
    if (length.saturating_sub(1) - *lines.last().unwrap()) as f32 > pitch * 0.7 {
        lines.push(length - 1);
    }
    lines
}

/// Detect occupied inventory cell rectangles `(x, y, w, h)` and multi-cell spans.
pub fn detect_inventory_grid(
    img: &BgrImage,
    roi: Option<(u32, u32, u32, u32)>,
    manual_cell_size: Option<i32>,
) -> (Vec<(i32, i32, i32, i32)>, GridMeta) {
    let img_w = img.width;
    let img_h = img.height;
    let (x0, y0, crop) = if let Some((rx, ry, rw, rh)) = roi {
        let sx = (rx as usize).min(img_w.saturating_sub(1));
        let sy = (ry as usize).min(img_h.saturating_sub(1));
        let cw = (rw as usize).max(1).min(img_w - sx);
        let ch = (rh as usize).max(1).min(img_h - sy);
        (sx, sy, img.crop(sx, sy, cw, ch))
    } else {
        (0, 0, img.clone())
    };

    let cw = crop.width;
    let ch = crop.height;
    if ch < 20 || cw < 20 {
        return (Vec::new(), GridMeta::default());
    }

    // Single-slot shortcut for tightly cropped single item icons
    let aspect = cw as f64 / ch.max(1) as f64;
    if cw.max(ch) <= 180 && (0.65..=1.55).contains(&aspect) && manual_cell_size.is_none() {
        return (
            vec![(x0 as i32, y0 as i32, cw as i32, ch as i32)],
            GridMeta {
                pitch: cw.min(ch) as i32,
                pitch_x: cw as f64,
                pitch_y: ch as f64,
                cells_total: 1,
                occupied: 1,
                spans: vec![(1, 1)],
                single: true,
                empty_index: false,
            },
        );
    }

    let gray = bgr_to_gray_f32(&crop.data);
    let (gx_raw, gy_raw) = sobel_3x3_xy(&gray, cw, ch);
    let mut vx = vec![0.0f32; cw];
    let mut hy = vec![0.0f32; ch];
    for y in 0..ch {
        let mut row_sum = 0.0f32;
        for x in 0..cw {
            let idx = y * cw + x;
            vx[x] += gx_raw[idx].abs();
            row_sum += gy_raw[idx].abs();
        }
        hy[y] = row_sum / cw as f32;
    }
    for v in &mut vx {
        *v /= ch as f32;
    }

    let dark_thr = (percentile_f32(&gray, 12.0) + 6.0).clamp(20.0, 42.0);
    let mut dark_x = vec![0.0f32; cw];
    let mut dark_y = vec![0.0f32; ch];
    for y in 0..ch {
        let mut r_cnt = 0.0f32;
        for x in 0..cw {
            if gray[y * cw + x] < dark_thr {
                dark_x[x] += 1.0;
                r_cnt += 1.0;
            }
        }
        dark_y[y] = r_cnt / cw as f32;
    }
    for d in &mut dark_x {
        *d /= ch as f32;
    }
    let dx_max = dark_x.iter().copied().fold(0.0f32, f32::max);
    let dy_max = dark_y.iter().copied().fold(0.0f32, f32::max);
    let use_dark_gap = dx_max >= 0.25 && dy_max >= 0.25;

    let (px, ox, py, oy) = if let Some(mcs) = manual_cell_size.filter(|&v| (24..=160).contains(&v))
    {
        let p = mcs as usize;
        let best_ox = (0..p.min(cw))
            .max_by(|&a, &b| {
                let ma: f32 = (a..cw).step_by(p).map(|x| vx[x]).sum();
                let mb: f32 = (b..cw).step_by(p).map(|x| vx[x]).sum();
                ma.total_cmp(&mb)
            })
            .unwrap_or(0) as f32;
        let best_oy = (0..p.min(ch))
            .max_by(|&a, &b| {
                let ma: f32 = (a..ch).step_by(p).map(|y| hy[y]).sum();
                let mb: f32 = (b..ch).step_by(p).map(|y| hy[y]).sum();
                ma.total_cmp(&mb)
            })
            .unwrap_or(0) as f32;
        (p as f32, best_ox, p as f32, best_oy)
    } else if use_dark_gap {
        let vx_max = vx.iter().copied().fold(0.0f32, f32::max).max(1e-6);
        let hy_max = hy.iter().copied().fold(0.0f32, f32::max).max(1e-6);
        let sig_x: Vec<f32> = dark_x
            .iter()
            .zip(vx.iter())
            .map(|(&d, &v)| d / dx_max.max(1e-6) + 0.35 * (v / vx_max))
            .collect();
        let sig_y: Vec<f32> = dark_y
            .iter()
            .zip(hy.iter())
            .map(|(&d, &h)| d / dy_max.max(1e-6) + 0.35 * (h / hy_max))
            .collect();

        let p_min = if cw.min(ch) >= 160 { 28 } else { 20 };
        let upper_j = 160usize.min(cw.min(ch) / 2 + 1).max(p_min + 1);
        let mut ac_joint: Vec<(f32, usize)> = (p_min..upper_j)
            .map(|p| {
                let sx_ac = if p < cw {
                    let cnt = cw - p;
                    (0..cnt).map(|i| sig_x[i] * sig_x[i + p]).sum::<f32>() / cnt as f32
                } else {
                    0.0
                };
                let sy_ac = if p < ch {
                    let cnt = ch - p;
                    (0..cnt).map(|i| sig_y[i] * sig_y[i + p]).sum::<f32>() / cnt as f32
                } else {
                    0.0
                };
                (sx_ac + sy_ac, p)
            })
            .collect();
        ac_joint.sort_unstable_by(|a, b| b.0.total_cmp(&a.0));
        let joint_pitches: Vec<usize> = ac_joint.iter().take(8).map(|(_, p)| *p).collect();

        let (_, mut px, mut ox) = find_axis_grid(&sig_x, cw, p_min, 160, Some(&joint_pitches));
        let (_, mut py, mut oy) = find_axis_grid(&sig_y, ch, p_min, 160, Some(&joint_pitches));
        if (px - py).abs() > (4.0f32).max(0.08 * px.min(py)) {
            let best_jp = joint_pitches.first().map(|&p| [p]);
            let (sx_sc, px_j, ox_j) =
                find_axis_grid(&sig_x, cw, p_min, 160, best_jp.as_ref().map(|a| &a[..]));
            let (sy_sc, py_j, oy_j) =
                find_axis_grid(&sig_y, ch, p_min, 160, best_jp.as_ref().map(|a| &a[..]));
            if sx_sc + sy_sc > 0.0 {
                px = px_j;
                ox = ox_j;
                py = py_j;
                oy = oy_j;
            }
        }
        (px, ox, py, oy)
    } else {
        let p_min = if cw.min(ch) >= 90 { 30 } else { 20 };
        let p_max = 140usize.min(cw.min(ch) / 2).max(p_min);
        let mut best_p = 24usize.max(64usize.min(cw.min(ch) / 2));
        let mut best_score = -1.0f32;
        for p in p_min..=p_max {
            let sx = if p < cw {
                let cnt = cw - p;
                (0..cnt).map(|i| vx[i] * vx[i + p]).sum::<f32>() / cnt as f32
            } else {
                0.0
            };
            let sy = if p < ch {
                let cnt = ch - p;
                (0..cnt).map(|i| hy[i] * hy[i + p]).sum::<f32>() / cnt as f32
            } else {
                0.0
            };
            if sx + sy > best_score {
                best_score = sx + sy;
                best_p = p;
            }
        }
        let best_ox = (0..best_p.min(cw))
            .max_by(|&a, &b| {
                let ma: f32 = (a..cw).step_by(best_p).map(|x| vx[x]).sum();
                let mb: f32 = (b..cw).step_by(best_p).map(|x| vx[x]).sum();
                ma.total_cmp(&mb)
            })
            .unwrap_or(0) as f32;
        let best_oy = (0..best_p.min(ch))
            .max_by(|&a, &b| {
                let ma: f32 = (a..ch).step_by(best_p).map(|y| hy[y]).sum();
                let mb: f32 = (b..ch).step_by(best_p).map(|y| hy[y]).sum();
                ma.total_cmp(&mb)
            })
            .unwrap_or(0) as f32;
        (best_p as f32, best_ox, best_p as f32, best_oy)
    };

    let xs = build_axis_lines(ox, px, cw);
    let ys = build_axis_lines(oy, py, ch);
    let cols = xs.len().saturating_sub(1);
    let rows = ys.len().saturating_sub(1);
    if cols == 0 || rows == 0 {
        return (
            Vec::new(),
            GridMeta {
                pitch: px.round() as i32,
                pitch_x: px as f64,
                pitch_y: py as f64,
                ..Default::default()
            },
        );
    }

    // Union-Find for multi-cell spans
    let mut parent: Vec<usize> = (0..(rows * cols)).collect();
    let find = |par: &mut Vec<usize>, mut x: usize| -> usize {
        while par[x] != x {
            let p = par[x];
            par[x] = par[p];
            x = par[x];
        }
        x
    };
    let union = |par: &mut Vec<usize>, a: usize, b: usize| {
        let ra = find(par, a);
        let rb = find(par, b);
        if ra != rb {
            par[rb] = ra;
        }
    };

    if use_dark_gap {
        let gap_thr = dark_thr + 2.0;
        for r in 0..rows {
            let y1 = ys[r] + 8;
            let y2 = ys[r + 1].saturating_sub(8);
            if y2 <= y1 {
                continue;
            }
            for c in 0..(cols - 1) {
                let xb = xs[c + 1];
                let sx0 = xb.saturating_sub(2);
                let sx1 = (xb + 3).min(cw);
                let mut dark_rows = 0usize;
                for y in y1..y2 {
                    let mut min_v = 255.0f32;
                    for x in sx0..sx1 {
                        min_v = min_v.min(gray[y * cw + x]);
                    }
                    if min_v < gap_thr {
                        dark_rows += 1;
                    }
                }
                if (dark_rows as f32 / (y2 - y1) as f32) < 0.28 {
                    union(&mut parent, r * cols + c, r * cols + c + 1);
                }
            }
        }
        for r in 0..(rows - 1) {
            let yb = ys[r + 1];
            let sy0 = yb.saturating_sub(2);
            let sy1 = (yb + 3).min(ch);
            for c in 0..cols {
                let x1 = xs[c] + 8;
                let x2 = xs[c + 1].saturating_sub(8);
                if x2 <= x1 {
                    continue;
                }
                let mut dark_cols = 0usize;
                for x in x1..x2 {
                    let mut min_v = 255.0f32;
                    for y in sy0..sy1 {
                        min_v = min_v.min(gray[y * cw + x]);
                    }
                    if min_v < gap_thr {
                        dark_cols += 1;
                    }
                }
                if (dark_cols as f32 / (x2 - x1) as f32) < 0.28 {
                    union(&mut parent, r * cols + c, (r + 1) * cols + c);
                }
            }
        }
    }

    let mut groups: HashMap<usize, Vec<(usize, usize)>> = HashMap::new();
    for r in 0..rows {
        for c in 0..cols {
            let root = find(&mut parent, r * cols + c);
            groups.entry(root).or_default().push((c, r));
        }
    }
    let mut sorted_groups: Vec<Vec<(usize, usize)>> = groups.into_values().collect();
    sorted_groups.sort_by_key(|g| {
        let min_r = g.iter().map(|p| p.1).min().unwrap_or(0);
        let min_c = g.iter().map(|p| p.0).min().unwrap_or(0);
        (min_r, min_c)
    });

    let full_screen_mode = roi.is_none() && img_w >= 900 && img_h >= 600;
    let grad_mag: Vec<f32> = gx_raw
        .iter()
        .zip(gy_raw.iter())
        .map(|(&a, &b)| (a * a + b * b).sqrt())
        .collect();

    let mut occupied_rects = Vec::new();
    let mut occupied_spans = Vec::new();

    for members in sorted_groups {
        let c0 = members.iter().map(|m| m.0).min().unwrap_or(0);
        let c1 = members.iter().map(|m| m.0).max().unwrap_or(0);
        let r0 = members.iter().map(|m| m.1).min().unwrap_or(0);
        let r1 = members.iter().map(|m| m.1).max().unwrap_or(0);
        let sw = c1 - c0 + 1;
        let sh = r1 - r0 + 1;

        let sub_cells: Vec<(usize, usize, usize, usize)> =
            if members.len() != sw * sh || sw > 4 || sh > 3 {
                let mut m_sorted = members;
                m_sorted.sort_by_key(|p| (p.1, p.0));
                m_sorted.into_iter().map(|(mc, mr)| (mc, mr, 1, 1)).collect()
            } else {
                vec![(c0, r0, sw, sh)]
            };

        for (sc_c, sc_r, w_span, h_span) in sub_cells {
            let cx0 = xs[sc_c];
            let cx1 = xs[sc_c + w_span];
            let cy0 = ys[sc_r];
            let cy1 = ys[sc_r + h_span];
            let cell_w = cx1 - cx0;
            let cell_h = cy1 - cy0;
            if cell_w < (px * 0.80) as usize || cell_h < (py * 0.80) as usize {
                continue;
            }
            let pad = (cell_w.min(cell_h) as f32 * 0.14) as usize;
            let pad = pad.max(3);
            if cell_w <= 2 * pad || cell_h <= 2 * pad {
                continue;
            }

            // Inner std (across BGR) and mean gradient magnitude
            let mut sum = 0.0f64;
            let mut sum_sq = 0.0f64;
            let mut cnt = 0usize;
            let mut g_sum = 0.0f64;
            let mut g_cnt = 0usize;
            for y in (cy0 + pad)..(cy1 - pad) {
                for x in (cx0 + pad)..(cx1 - pad) {
                    let bgr = crop.get_bgr(x, y);
                    for c in 0..3 {
                        let v = bgr[c] as f64;
                        sum += v;
                        sum_sq += v * v;
                        cnt += 1;
                    }
                    g_sum += grad_mag[y * cw + x] as f64;
                    g_cnt += 1;
                }
            }
            if cnt == 0 {
                continue;
            }
            let mean = sum / cnt as f64;
            let var = (sum_sq / cnt as f64 - mean * mean).max(0.0);
            let std_dev = var.sqrt();
            let g_mean = g_sum / g_cnt.max(1) as f64;
            if std_dev < 11.0 && g_mean < 6.5 {
                continue;
            }

            if full_screen_mode {
                let strips = [
                    (cx0, cy0, cx1, (cy0 + 2).min(cy1)),
                    (cx0, cy1.saturating_sub(2).max(cy0), cx1, cy1),
                    (cx0, cy0, (cx0 + 2).min(cx1), cy1),
                    (cx1.saturating_sub(2).max(cx0), cy0, cx1, cy1),
                ];
                let mut rim_means = Vec::with_capacity(4);
                let mut dark_edges = 0usize;
                for (sx0, sy0, sx1, sy1) in strips {
                    let mut rsum = 0.0f32;
                    let mut rdark = 0usize;
                    let mut rcnt = 0usize;
                    for y in sy0..sy1 {
                        for x in sx0..sx1 {
                            let gv = gray[y * cw + x];
                            rsum += gv;
                            if gv < dark_thr + 18.0 {
                                rdark += 1;
                            }
                            rcnt += 1;
                        }
                    }
                    if rcnt > 0 {
                        rim_means.push(rsum / rcnt as f32);
                        if rdark as f32 / rcnt as f32 >= 0.45 {
                            dark_edges += 1;
                        }
                    }
                }
                let rim_mean = if !rim_means.is_empty() {
                    rim_means.iter().sum::<f32>() / rim_means.len() as f32
                } else {
                    0.0
                };
                if rim_mean > 115.0 || dark_edges < 2 {
                    continue;
                }
            }

            occupied_rects.push((
                (x0 + cx0) as i32,
                (y0 + cy0) as i32,
                cell_w as i32,
                cell_h as i32,
            ));
            occupied_spans.push((w_span as i32, h_span as i32));
        }
    }

    let meta = GridMeta {
        pitch: ((px + py) * 0.5).round() as i32,
        pitch_x: ((px as f64) * 100.0).round() / 100.0,
        pitch_y: ((py as f64) * 100.0).round() / 100.0,
        cells_total: rows * cols,
        occupied: occupied_rects.len(),
        spans: occupied_spans,
        single: false,
        empty_index: false,
    };
    (occupied_rects, meta)
}

// =============================================================================
// Rarity HSV Detection
// =============================================================================

pub fn hue_to_qlt(hue: f32) -> i32 {
    if hue <= 12.0 || hue >= 166.0 {
        4 // Red (Исключительный)
    } else if hue <= 34.0 {
        5 // Gold/Yellow (Легендарный)
    } else if hue <= 85.0 {
        1 // Green (Необычный)
    } else if hue <= 130.0 {
        2 // Blue (Особый)
    } else if hue <= 165.0 {
        3 // Purple/Pink (Редкий)
    } else {
        0
    }
}

fn median_f32(vals: &mut [f32]) -> f32 {
    if vals.is_empty() {
        return 0.0;
    }
    vals.sort_unstable_by(|a, b| a.total_cmp(b));
    let mid = vals.len() / 2;
    if vals.len() % 2 == 1 {
        vals[mid]
    } else {
        0.5 * (vals[mid - 1] + vals[mid])
    }
}

/// Classify STALCRAFT rarity `qlt` (0..5) from bottom rarity bar or outer glow.
pub fn detect_cell_rarity(cell: &BgrImage, alpha_mask_48: Option<&[u8; PATCH_PIXELS]>) -> i32 {
    let cw = cell.width;
    let ch = cell.height;
    if ch >= 12 && cw >= 12 {
        let y0 = ch.saturating_sub(7);
        let y1 = ch - 1;
        let x0 = 4usize;
        let x1 = cw.saturating_sub(4).max(5).min(cw);
        let total = (y1 - y0) * (x1 - x0);
        let mut hues = Vec::new();
        for y in y0..y1 {
            for x in x0..x1 {
                let [b, g, r] = cell.get_bgr(x, y);
                let (h, s, v) = bgr_to_hsv_pixel(b, g, r);
                if s >= 65 && v >= 60 {
                    hues.push(h as f32);
                }
            }
        }
        if hues.len() >= 4.max(total / 4) {
            return hue_to_qlt(median_f32(&mut hues));
        }
    }

    let sz = cell.resize_48();
    let mut bg_mask = [false; PATCH_PIXELS];
    if let Some(am) = alpha_mask_48 {
        for i in 0..PATCH_PIXELS {
            bg_mask[i] = am[i] == 0;
        }
    }
    for y in 0..PATCH_SIZE {
        for x in 0..PATCH_SIZE {
            if y < 4 || y >= PATCH_SIZE - 4 || x < 4 || x >= PATCH_SIZE - 4 {
                bg_mask[y * PATCH_SIZE + x] = true;
            }
        }
    }
    for y in 0..12 {
        for x in 26..PATCH_SIZE {
            bg_mask[y * PATCH_SIZE + x] = false;
        }
    }
    for y in 35..PATCH_SIZE {
        for x in 0..34 {
            bg_mask[y * PATCH_SIZE + x] = false;
        }
    }

    let mut total_pts = 0usize;
    let mut colored_hues = Vec::new();
    for i in 0..PATCH_PIXELS {
        if bg_mask[i] {
            total_pts += 1;
            let (h, s, v) = bgr_to_hsv_pixel(sz[i * 3], sz[i * 3 + 1], sz[i * 3 + 2]);
            if s >= 45 && v >= 35 {
                colored_hues.push(h as f32);
            }
        }
    }
    if total_pts < 10 || colored_hues.len() < 6.max((total_pts as f32 * 0.08) as usize) {
        return 0;
    }
    hue_to_qlt(median_f32(&mut colored_hues))
}

// =============================================================================
// Embedded Bitmap Digit Templates & Pure-Rust Quantity OCR
// =============================================================================

const GLYPH_0: [&str; 7] = [
    ".###.", "#...#", "#..##", "#.#.#", "##..#", "#...#", ".###.",
];
const GLYPH_1: [&str; 7] = [
    "..#..", ".##..", "..#..", "..#..", "..#..", "..#..", ".###.",
];
const GLYPH_2: [&str; 7] = [
    ".###.", "#...#", "....#", "..##.", ".#...", "#....", "#####",
];
const GLYPH_3: [&str; 7] = [
    ".###.", "#...#", "....#", ".###.", "....#", "#...#", ".###.",
];
const GLYPH_4: [&str; 7] = [
    "...#.", "..##.", ".#.#.", "#..#.", "#####", "...#.", "...#.",
];
const GLYPH_5: [&str; 7] = [
    "#####", "#....", "####.", "....#", "....#", "#...#", ".###.",
];
const GLYPH_6: [&str; 7] = [
    ".###.", "#....", "####.", "#...#", "#...#", "#...#", ".###.",
];
const GLYPH_7: [&str; 7] = [
    "#####", "....#", "...#.", "..#..", ".#...", ".#...", ".#...",
];
const GLYPH_8: [&str; 7] = [
    ".###.", "#...#", "#...#", ".###.", "#...#", "#...#", ".###.",
];
const GLYPH_9: [&str; 7] = [
    ".###.", "#...#", "#...#", ".####", "....#", "...#.", ".##..",
];
const GLYPH_X: [&str; 7] = [
    ".....", ".....", "#...#", ".#.#.", "..#..", ".#.#.", "#...#",
];

const OUT_W: usize = 20;
const OUT_H: usize = 24;

fn fit_glyph(bin: &[u8], w: usize, h: usize) -> Vec<f32> {
    let scale = ((OUT_W - 2) as f32 / w.max(1) as f32).min((OUT_H - 2) as f32 / h.max(1) as f32);
    let nw = ((w as f32 * scale).round() as usize).max(1).min(OUT_W);
    let nh = ((h as f32 * scale).round() as usize).max(1).min(OUT_H);
    let mut canvas = vec![0.0f32; OUT_W * OUT_H];
    let ox = (OUT_W - nw) / 2;
    let oy = (OUT_H - nh) / 2;

    for y in 0..nh {
        let sy = ((y as f32 + 0.5) * h as f32 / nh as f32 - 0.5).clamp(0.0, (h - 1) as f32);
        let y0 = sy.floor() as usize;
        let y1 = (y0 + 1).min(h - 1);
        let wy = sy - y0 as f32;
        for x in 0..nw {
            let sx = ((x as f32 + 0.5) * w as f32 / nw as f32 - 0.5).clamp(0.0, (w - 1) as f32);
            let x0 = sx.floor() as usize;
            let x1 = (x0 + 1).min(w - 1);
            let wx = sx - x0 as f32;
            let v00 = bin[y0 * w + x0] as f32;
            let v01 = bin[y0 * w + x1] as f32;
            let v10 = bin[y1 * w + x0] as f32;
            let v11 = bin[y1 * w + x1] as f32;
            let v = (v00 * (1.0 - wx) + v01 * wx) * (1.0 - wy)
                + (v10 * (1.0 - wx) + v11 * wx) * wy;
            canvas[(oy + y) * OUT_W + (ox + x)] = v;
        }
    }

    let mean = canvas.iter().sum::<f32>() / canvas.len() as f32;
    let mut norm_sq = 0.0f32;
    for v in &mut canvas {
        *v -= mean;
        norm_sq += *v * *v;
    }
    let norm = norm_sq.sqrt();
    if norm > 1e-5 {
        let inv = 1.0 / norm;
        for v in &mut canvas {
            *v *= inv;
        }
    }
    canvas
}

fn digit_templates() -> &'static Vec<(char, Vec<f32>)> {
    static TEMPLATES: OnceLock<Vec<(char, Vec<f32>)>> = OnceLock::new();
    TEMPLATES.get_or_init(|| {
        let defs: [(char, &[&str; 7]); 11] = [
            ('0', &GLYPH_0),
            ('1', &GLYPH_1),
            ('2', &GLYPH_2),
            ('3', &GLYPH_3),
            ('4', &GLYPH_4),
            ('5', &GLYPH_5),
            ('6', &GLYPH_6),
            ('7', &GLYPH_7),
            ('8', &GLYPH_8),
            ('9', &GLYPH_9),
            ('x', &GLYPH_X),
        ];
        defs.iter()
            .map(|&(ch, rows)| {
                let first_r = rows.iter().position(|r| r.contains('#')).unwrap_or(0);
                let last_r = rows.iter().rposition(|r| r.contains('#')).unwrap_or(rows.len() - 1);
                let sub = &rows[first_r..=last_r];
                let mut bin = Vec::with_capacity(5 * sub.len());
                for r in sub {
                    for b in r.bytes() {
                        bin.push(if b == b'#' { 255 } else { 0 });
                    }
                }
                (ch, fit_glyph(&bin, 5, sub.len()))
            })
            .collect()
    })
}

fn connected_components_boxes(mask: &[u8], w: usize, h: usize) -> Vec<(usize, usize, usize, usize)> {
    let mut visited = vec![false; w * h];
    let mut boxes = Vec::new();
    let mut stack = Vec::new();

    for sy in 0..h {
        for sx in 0..w {
            let sidx = sy * w + sx;
            if mask[sidx] == 0 || visited[sidx] {
                continue;
            }
            visited[sidx] = true;
            stack.push((sx, sy));
            let mut min_x = sx;
            let mut max_x = sx;
            let mut min_y = sy;
            let mut max_y = sy;
            let mut area = 0usize;

            while let Some((cx, cy)) = stack.pop() {
                area += 1;
                min_x = min_x.min(cx);
                max_x = max_x.max(cx);
                min_y = min_y.min(cy);
                max_y = max_y.max(cy);

                let y0 = cy.saturating_sub(1);
                let y1 = (cy + 1).min(h - 1);
                let x0 = cx.saturating_sub(1);
                let x1 = (cx + 1).min(w - 1);
                for ny in y0..=y1 {
                    for nx in x0..=x1 {
                        let nidx = ny * w + nx;
                        if mask[nidx] != 0 && !visited[nidx] {
                            visited[nidx] = true;
                            stack.push((nx, ny));
                        }
                    }
                }
            }

            let bw = max_x - min_x + 1;
            let bh = max_y - min_y + 1;
            if bh < (h as f32 * 0.25) as usize || bh > (h as f32 * 0.88) as usize {
                continue;
            }
            if bw < 3 || bw > (w as f32 * 0.45) as usize {
                continue;
            }
            if area < 15 {
                continue;
            }
            let ratio = bw as f32 / bh.max(1) as f32;
            if !(0.14..=1.25).contains(&ratio) {
                continue;
            }
            boxes.push((min_x, min_y, bw, bh));
        }
    }
    boxes
}

fn read_digits_in_roi(roi_bgr: &BgrImage, expect_trailing_x: bool) -> (i32, bool, bool) {
    if roi_bgr.height < 8 || roi_bgr.width < 8 {
        return (1, false, false);
    }
    let roi = roi_bgr.resize(roi_bgr.width * 3, roi_bgr.height * 3, FilterType::CatmullRom);
    let rw = roi.width;
    let rh = roi.height;

    let extract = |v_min: u8, s_max: u8| -> (Vec<u8>, Vec<(usize, usize, usize, usize)>) {
        let mut mask = vec![0u8; rw * rh];
        for y in 0..rh {
            for x in 0..rw {
                let [b, g, r] = roi.get_bgr(x, y);
                let (_h, s, v) = bgr_to_hsv_pixel(b, g, r);
                if v >= v_min && s <= s_max {
                    mask[y * rw + x] = 255;
                }
            }
        }
        let boxes = connected_components_boxes(&mask, rw, rh);
        (mask, boxes)
    };

    let (mut mask, mut boxes) = extract(155, 70);
    if boxes.is_empty() {
        let res = extract(200, 45);
        mask = res.0;
        boxes = res.1;
    }
    if boxes.is_empty() {
        return (1, false, false);
    }

    boxes.sort_by_key(|b| b.0);
    let ref_b = *boxes.last().unwrap();
    let ref_cy = ref_b.1 as f32 + ref_b.3 as f32 * 0.5;
    let tol = (12.0f32).max(ref_b.3 as f32 * 0.6);
    let aligned: Vec<(usize, usize, usize, usize)> = boxes
        .into_iter()
        .filter(|b| ((b.1 as f32 + b.3 as f32 * 0.5) - ref_cy).abs() <= tol)
        .collect();
    if aligned.is_empty() || (expect_trailing_x && aligned.len() < 2) {
        return (1, false, false);
    }

    let tmpls = digit_templates();
    let mut chars = String::with_capacity(aligned.len());
    let mut min_score = 1.0f32;

    for (idx_b, &(bx, by, bw, bh)) in aligned.iter().enumerate() {
        let mut g = Vec::with_capacity(bw * bh);
        for y in by..(by + bh) {
            for x in bx..(bx + bw) {
                g.push(mask[y * rw + x]);
            }
        }
        let gn = fit_glyph(&g, bw, bh);

        if expect_trailing_x && idx_b == aligned.len() - 1 && aligned.len() >= 2 {
            let mut best_x = -1.0f32;
            let mut best_d = -1.0f32;
            for (ch, tv) in tmpls {
                let s: f32 = gn.iter().zip(tv.iter()).map(|(a, b)| a * b).sum();
                if *ch == 'x' {
                    best_x = best_x.max(s);
                } else {
                    best_d = best_d.max(s);
                }
            }
            if best_x < 0.45 || best_d > best_x + 0.08 {
                return (1, false, false);
            }
            chars.push('x');
            continue;
        }

        let mut best_c = '0';
        let mut best_s = -1.0f32;
        for (ch, tv) in tmpls {
            if *ch == 'x' {
                continue;
            }
            let s: f32 = gn.iter().zip(tv.iter()).map(|(a, b)| a * b).sum();
            if s > best_s {
                best_s = s;
                best_c = *ch;
            }
        }
        if best_s < 0.38 {
            return (1, false, false);
        }
        chars.push(best_c);
        min_score = min_score.min(best_s);
    }

    let dig: String = chars.chars().filter(|c| c.is_ascii_digit()).collect();
    if dig.is_empty() {
        return (1, false, false);
    }
    let val = dig.parse::<i32>().unwrap_or(0);
    if val <= 0 || val > 99999 {
        return (1, true, true);
    }
    (val, min_score < 0.48, true)
}

/// Read stack count from top-right (real STALCRAFT `34x`, `7x`) or bottom-right (fallback).
pub fn detect_cell_quantity(cell: &BgrImage) -> (i32, bool) {
    let h = cell.height;
    let w = cell.width;

    // 1. Top-right corner
    let top_h = 32usize.min(20usize.max((h as f32 * 0.28) as usize)).min(h);
    let left_x = ((w as f32 * 0.45) as usize).max(w.saturating_sub(64));
    if top_h > 2 && w > left_x + 2 {
        let tr = cell.crop(left_x, 2, w - 2 - left_x, top_h - 2);
        let (val, unc, found) = read_digits_in_roi(&tr, true);
        if found {
            return (val, unc);
        }
    }

    // 2. Fallback: bottom-right corner
    let by0 = (h as f32 * 0.56) as usize;
    let by1 = (h as f32 * 0.97) as usize;
    let bx0 = (w as f32 * 0.30) as usize;
    let bx1 = (w as f32 * 0.97) as usize;
    if by1 > by0 && bx1 > bx0 {
        let br = cell.crop(bx0, by0, bx1 - bx0, by1 - by0);
        let (val, unc, found) = read_digits_in_roi(&br, false);
        if found {
            return (val, unc);
        }
    }

    (1, false)
}

// =============================================================================
// Full Local Recognition Pipeline
// =============================================================================

pub fn recognize_screenshot_local(
    img: &BgrImage,
    icon_index: &LootIconIndex,
    catalog: &LootCatalog,
    roi: Option<(u32, u32, u32, u32)>,
    min_confidence: f64,
    manual_cell_size: Option<i32>,
) -> (Vec<DetectedLootSlot>, GridMeta) {
    if icon_index.size() == 0 {
        return (
            Vec::new(),
            GridMeta {
                empty_index: true,
                ..Default::default()
            },
        );
    }

    let (rects, grid_meta) = detect_inventory_grid(img, roi, manual_cell_size);
    let parallel_outer = rects.len() >= 4;
    let process_cell = |(i, &rect): (usize, &(i32, i32, i32, i32))| -> Option<DetectedLootSlot> {
            let span = grid_meta.spans.get(i).copied().unwrap_or((1, 1));
            let (x, y, w, h) = rect;
            if w <= 0 || h <= 0 {
                return None;
            }
            let patch = img.crop(x.max(0) as usize, y.max(0) as usize, w as usize, h as usize);
            if patch.width == 0 || patch.height == 0 {
                return None;
            }

            let matches = icon_index.match_patch_internal(&patch, span, 5, !parallel_outer);
            if matches.is_empty() {
                return None;
            }
            let (best_id, best_score, best_mask) = matches[0].clone();
            let cands: Vec<(String, f64)> = matches.into_iter().map(|(id, sc, _)| (id, sc)).collect();

            let best_name = catalog
                .by_id
                .get(&best_id)
                .map(|it| it.name_ru.as_str())
                .unwrap_or(&best_id);
            let mut second_score = 0.0f64;
            for (cid, csc) in cands.iter().skip(1) {
                let cname = catalog
                    .by_id
                    .get(cid)
                    .map(|it| it.name_ru.as_str())
                    .unwrap_or(cid.as_str());
                if cname != best_name {
                    second_score = *csc;
                    break;
                }
            }

            let accepted = best_score >= min_confidence
                || (best_score >= (0.48f64).max(min_confidence - 0.08)
                    && (best_score - second_score) >= 0.08);
            if !accepted {
                let (amount, amt_unc) = detect_cell_quantity(&patch);
                return Some(DetectedLootSlot {
                    cell_rect: rect,
                    item_id: String::new(),
                    confidence: best_score,
                    candidates: cands,
                    qlt: 0,
                    ptn: 0,
                    amount,
                    amount_uncertain: amt_unc,
                    grid_span: span,
                    is_unrecognized: true,
                });
            }

            let item = catalog.by_id.get(&best_id);
            let qlt = if item.map(|it| it.category == "artefact").unwrap_or(false) {
                detect_cell_rarity(&patch, Some(&best_mask))
            } else {
                0
            };
            let (amount, amt_unc) = match item {
                None => detect_cell_quantity(&patch),
                Some(it) if STACKABLE_CATS.contains(&it.category.as_str()) => {
                    detect_cell_quantity(&patch)
                }
                Some(_) => (1, false),
            };

            Some(DetectedLootSlot {
                cell_rect: rect,
                item_id: best_id,
                confidence: best_score,
                candidates: cands,
                qlt,
                ptn: 0,
                amount,
                amount_uncertain: amt_unc,
                grid_span: span,
                is_unrecognized: false,
            })
    };
    let slots: Vec<DetectedLootSlot> = if parallel_outer {
        rects.par_iter().enumerate().filter_map(process_cell).collect()
    } else {
        rects.iter().enumerate().filter_map(process_cell).collect()
    };

    (slots, grid_meta)
}

// =============================================================================
// Optional Vision LLM API (Gemini / OpenAI-compatible)
// =============================================================================

fn rarity_name_to_qlt(raw: &str) -> i32 {
    match raw.trim().to_lowercase().trim_end_matches('.') {
        "обычный" | "обычн" | "common" => 0,
        "необычный" | "необычн" | "uncommon" => 1,
        "особый" | "special" => 2,
        "редкий" | "редк" | "rare" => 3,
        "исключительный" | "искл" | "exclusive" => 4,
        "легендарный" | "лег" | "legendary" => 5,
        _ => 0,
    }
}

fn extract_json_array(text: &str) -> Result<Vec<Value>, AppError> {
    static FENCE_RE: OnceLock<Regex> = OnceLock::new();
    let re = FENCE_RE.get_or_init(|| Regex::new(r"(?is)```(?:json)?\s*(.*?)```").unwrap());
    let mut raw = text.trim();
    let captured;
    if let Some(m) = re.captures(raw) {
        captured = m[1].trim().to_string();
        raw = &captured;
    }
    if let (Some(start), Some(end)) = (raw.find('['), raw.rfind(']')) {
        if end > start {
            raw = &raw[start..=end];
        }
    }
    let parsed: Value = serde_json::from_str(raw)
        .map_err(|e| AppError::Parse(format!("Vision API вернул нераспознаваемый JSON: {e}")))?;
    match parsed {
        Value::Array(arr) => Ok(arr.into_iter().filter(Value::is_object).collect()),
        _ => Ok(Vec::new()),
    }
}

/// Recognize loot items from raw screenshot bytes using Gemini or OpenAI-compatible Vision API.
pub async fn recognize_screenshot_vision(
    img_bytes: &[u8],
    catalog: &LootCatalog,
    provider: &str,
    api_key: &str,
    model: &str,
    base_url: &str,
) -> Result<Vec<DetectedLootSlot>, AppError> {
    let key = api_key.trim();
    if key.is_empty() {
        return Err(AppError::ApiAuth(
            "Не задан API-ключ для Vision API в настройках оценки лута.".to_string(),
        ));
    }

    let mime_type = if img_bytes.starts_with(b"\xff\xd8\xff") {
        "image/jpeg"
    } else if img_bytes.len() >= 12 && &img_bytes[..4] == b"RIFF" && &img_bytes[8..12] == b"WEBP" {
        "image/webp"
    } else {
        "image/png"
    };

    let b64 = BASE64_STANDARD.encode(img_bytes);
    let prompt = "Ты распознаёшь предметы на скриншоте инвентаря игры STALCRAFT: X. \
Верни ТОЛЬКО JSON-массив объектов без пояснений: \
[{\"name\": \"Точное русское название предмета\", \"quantity\": 1, \"rarity\": \"Обычный\", \"upgrade\": 0}]. \
Для артефактов укажи rarity (Обычный/Необычный/Особый/Редкий/Исключительный/Легендарный) по цвету рамки/фона \
и upgrade (+0..+15) если видно. Для остальных предметов rarity=\"Обычный\".";

    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(45))
        .build()
        .map_err(|e| AppError::Api(e.to_string()))?;

    let text_out = if provider == "gemini" {
        let mdl = if model.trim().is_empty() {
            "gemini-2.5-flash"
        } else {
            model.trim()
        };
        let url =
            format!("https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent");
        let resp = client
            .post(&url)
            .header("x-goog-api-key", key)
            .json(&json!({
                "contents": [{
                    "parts": [
                        { "text": prompt },
                        { "inline_data": { "mime_type": mime_type, "data": b64 } }
                    ]
                }],
                "generationConfig": { "temperature": 0.1 }
            }))
            .send()
            .await
            .map_err(|e| AppError::Api(format!("Сетевая ошибка Gemini Vision API: {e}")))?;

        let status = resp.status().as_u16();
        if status != 200 {
            let body = resp.text().await.unwrap_or_default();
            let snippet: String = body.chars().take(200).collect();
            return Err(AppError::Api(format!(
                "Gemini Vision API ошибка ({status}): {snippet}"
            )));
        }
        let payload: Value = resp
            .json()
            .await
            .map_err(|e| AppError::Parse(format!("Некорректный JSON от Gemini Vision API: {e}")))?;
        let text = payload
            .get("candidates")
            .and_then(Value::as_array)
            .and_then(|c| c.first())
            .and_then(|c| c.get("content"))
            .and_then(|c| c.get("parts"))
            .and_then(Value::as_array)
            .and_then(|p| p.first())
            .and_then(|p| p.get("text"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        if text.is_empty() {
            return Err(AppError::Api(
                "Gemini Vision API вернул пустой ответ.".to_string(),
            ));
        }
        text
    } else {
        let base = base_url.trim().trim_end_matches('/');
        let ep = if base.is_empty() {
            "https://api.openai.com/v1/chat/completions".to_string()
        } else {
            format!("{base}/chat/completions")
        };
        let mdl = if model.trim().is_empty() {
            "gpt-4o-mini"
        } else {
            model.trim()
        };
        let data_url = format!("data:{mime_type};base64,{b64}");
        let resp = client
            .post(&ep)
            .bearer_auth(key)
            .json(&json!({
                "model": mdl,
                "temperature": 0.1,
                "messages": [{
                    "role": "user",
                    "content": [
                        { "type": "text", "text": prompt },
                        { "type": "image_url", "image_url": { "url": data_url } }
                    ]
                }]
            }))
            .send()
            .await
            .map_err(|e| AppError::Api(format!("Сетевая ошибка Vision API: {e}")))?;

        let status = resp.status().as_u16();
        if status != 200 {
            let body = resp.text().await.unwrap_or_default();
            let snippet: String = body.chars().take(200).collect();
            return Err(AppError::Api(format!(
                "Vision API ошибка ({status}): {snippet}"
            )));
        }
        let payload: Value = resp
            .json()
            .await
            .map_err(|e| AppError::Parse(format!("Некорректный JSON от Vision API: {e}")))?;
        payload
            .get("choices")
            .and_then(Value::as_array)
            .and_then(|c| c.first())
            .and_then(|c| c.get("message"))
            .and_then(|m| m.get("content"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string()
    };

    let rows = extract_json_array(&text_out)?;
    let mut slots = Vec::new();
    for row in rows {
        let name = row
            .get("name")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim();
        if name.is_empty() {
            continue;
        }
        let (Some(item), score) = catalog.match_by_name(name) else {
            continue;
        };
        let qty = row
            .get("quantity")
            .and_then(|v| v.as_i64().or_else(|| v.as_f64().map(|f| f as i64)))
            .unwrap_or(1)
            .max(1) as i32;
        let qlt = if item.category == "artefact" {
            row.get("rarity")
                .and_then(Value::as_str)
                .map(rarity_name_to_qlt)
                .unwrap_or(0)
        } else {
            0
        };
        let ptn = row
            .get("upgrade")
            .and_then(|v| v.as_i64().or_else(|| v.as_f64().map(|f| f as i64)))
            .unwrap_or(0)
            .clamp(0, 15) as i32;

        slots.push(DetectedLootSlot {
            cell_rect: (0, 0, 0, 0),
            item_id: item.item_id.clone(),
            confidence: score,
            candidates: vec![(item.item_id, score)],
            qlt,
            ptn,
            amount: qty,
            amount_uncertain: false,
            grid_span: (1, 1),
            is_unrecognized: false,
        });
    }
    Ok(slots)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::models::resolve_base_dir;

    #[test]
    fn test_npz_roundtrip_and_real_index_if_present() {
        let mut raw = [0u8; PATCH_RGB_LEN];
        for i in 0..PATCH_PIXELS {
            raw[i * 3] = (i % 256) as u8;
            raw[i * 3 + 1] = ((i * 3) % 256) as u8;
            raw[i * 3 + 2] = ((i * 7) % 256) as u8;
        }
        let mut mask = [0u8; PATCH_PIXELS];
        for i in 100..2000 {
            mask[i] = 1;
        }
        let idx = LootIconIndex::from_raw(
            vec!["abc1".to_string(), "xyz2".to_string()],
            vec!["abc1".to_string(), "xyz2".to_string()],
            vec![raw, raw],
            vec![mask, mask],
        );

        let dir = std::env::temp_dir().join(format!("stalzone_npz_rt_{}", std::process::id()));
        let path = dir.join("test_idx.npz");
        idx.save_npz(&path).unwrap();

        let loaded = LootIconIndex::load_npz(&path, None, None).unwrap();
        assert_eq!(loaded.size(), 2);
        assert_eq!(loaded.item_ids, vec!["abc1", "xyz2"]);
        assert_eq!(loaded.raw_comps[0], raw);
        assert_eq!(loaded.masks[0], mask);
        let _ = fs::remove_dir_all(&dir);

        // Verify loading the real data/loot_icon_index.npz if available
        let real_npz = resolve_base_dir().join("data").join("loot_icon_index.npz");
        if real_npz.is_file() {
            let real_idx = LootIconIndex::load_npz(&real_npz, None, None).unwrap();
            assert_eq!(real_idx.size(), 2790, "expected 2790 icons in real npz");
            assert_eq!(real_idx.raw_comps.len(), 2790);
            assert_eq!(real_idx.masks.len(), 2790);
        }
    }

    #[test]
    fn test_synthetic_grid_detection_8x7() {
        let pitch = 56usize;
        let cols = 8usize;
        let rows = 7usize;
        let w = cols * pitch + 20;
        let h = rows * pitch + 20;
        let mut img = BgrImage::new(w, h, [18, 18, 18]);

        // Fill slots with dark-gray interior, leaving 3px dark gap borders
        for r in 0..rows {
            for c in 0..cols {
                let x0 = 10 + c * pitch + 2;
                let y0 = 10 + r * pitch + 2;
                let x1 = 10 + (c + 1) * pitch - 2;
                let y1 = 10 + (r + 1) * pitch - 2;
                for y in y0..y1 {
                    for x in x0..x1 {
                        img.set_bgr(x, y, [38, 38, 38]);
                    }
                }
                // Place a bright synthetic icon in first 4 cells
                if r == 0 && c < 4 {
                    for y in (y0 + 10)..(y1 - 10) {
                        for x in (x0 + 10)..(x1 - 10) {
                            img.set_bgr(x, y, [40, 180, 220]);
                        }
                    }
                }
            }
        }

        let (rects, meta) = detect_inventory_grid(&img, None, None);
        assert!(
            (meta.pitch - pitch as i32).abs() <= 4,
            "unexpected pitch: {} (expected ~{})",
            meta.pitch,
            pitch
        );
        assert_eq!(rects.len(), 4, "expected 4 occupied cells, got {}", rects.len());
    }

    #[test]
    fn test_patch_matching_accuracy() {
        let mut patch_a = [29u8; PATCH_RGB_LEN];
        let mut patch_b = [29u8; PATCH_RGB_LEN];
        let mut mask = [0u8; PATCH_PIXELS];

        for y in 12..34 {
            for x in 12..34 {
                let i = y * PATCH_SIZE + x;
                mask[i] = 1;
                // Distinct patterns & colors
                patch_a[i * 3] = 20;
                patch_a[i * 3 + 1] = 200;
                patch_a[i * 3 + 2] = 40;

                if (x + y) % 4 < 2 {
                    patch_b[i * 3] = 220;
                    patch_b[i * 3 + 1] = 30;
                    patch_b[i * 3 + 2] = 200;
                } else {
                    patch_b[i * 3] = 40;
                    patch_b[i * 3 + 1] = 10;
                    patch_b[i * 3 + 2] = 30;
                }
            }
        }

        let idx = LootIconIndex::from_raw(
            vec!["green_box".into(), "striped_magenta".into()],
            vec!["green_box".into(), "striped_magenta".into()],
            vec![patch_a, patch_b],
            vec![mask, mask],
        );

        let query_a = BgrImage::from_raw(PATCH_SIZE, PATCH_SIZE, patch_a.to_vec());
        let m_a = idx.match_patch(&query_a, (1, 1), 2);
        assert_eq!(m_a[0].0, "green_box");
        assert!(m_a[0].1 > 0.85, "expected high score, got {}", m_a[0].1);

        let query_b = BgrImage::from_raw(PATCH_SIZE, PATCH_SIZE, patch_b.to_vec());
        let m_b = idx.match_patch(&query_b, (1, 1), 2);
        assert_eq!(m_b[0].0, "striped_magenta");
        assert!(m_b[0].1 > 0.85, "expected high score, got {}", m_b[0].1);
    }

    #[test]
    fn test_rarity_hsv_detection() {
        let make_bar_cell = |bgr: [u8; 3]| -> BgrImage {
            let mut img = BgrImage::new(64, 64, [29, 27, 25]);
            for y in 58..63 {
                for x in 6..58 {
                    img.set_bgr(x, y, bgr);
                }
            }
            img
        };
        assert_eq!(detect_cell_rarity(&make_bar_cell([60, 220, 60]), None), 1); // Green
        assert_eq!(detect_cell_rarity(&make_bar_cell([230, 120, 40]), None), 2); // Blue
        assert_eq!(detect_cell_rarity(&make_bar_cell([220, 60, 180]), None), 3); // Purple
        assert_eq!(detect_cell_rarity(&make_bar_cell([50, 50, 230]), None), 4); // Red
        assert_eq!(detect_cell_rarity(&make_bar_cell([40, 210, 240]), None), 5); // Gold
        assert_eq!(detect_cell_rarity(&make_bar_cell([29, 27, 25]), None), 0); // Default
    }

    #[test]
    fn test_digit_quantity_ocr_top_right_and_bottom_right() {
        let draw_glyph = |img: &mut BgrImage, x0: usize, y0: usize, glyph: &[&str; 7], scale: usize| {
            for (r, row) in glyph.iter().enumerate() {
                for (c, b) in row.bytes().enumerate() {
                    if b == b'#' {
                        for dy in 0..scale {
                            for dx in 0..scale {
                                img.set_bgr(
                                    x0 + c * scale + dx,
                                    y0 + r * scale + dy,
                                    [255, 255, 255],
                                );
                            }
                        }
                    }
                }
            }
        };

        // Top-right "34x"
        let mut cell_tr = BgrImage::new(80, 80, [29, 27, 25]);
        draw_glyph(&mut cell_tr, 44, 6, &GLYPH_3, 2);
        draw_glyph(&mut cell_tr, 56, 6, &GLYPH_4, 2);
        draw_glyph(&mut cell_tr, 68, 6, &GLYPH_X, 2);
        let (qty, _unc) = detect_cell_quantity(&cell_tr);
        assert_eq!(qty, 34);

        // Empty cell -> 1
        let empty = BgrImage::new(64, 64, [29, 27, 25]);
        assert_eq!(detect_cell_quantity(&empty), (1, false));
    }

    #[test]
    fn test_extract_json_array_fenced() {
        let raw = "Вот результат:\n```json\n[{\"name\": \"Аммиак\", \"quantity\": 5}]\n```";
        let arr = extract_json_array(raw).unwrap();
        assert_eq!(arr.len(), 1);
        assert_eq!(arr[0]["name"], "Аммиак");
    }
}
