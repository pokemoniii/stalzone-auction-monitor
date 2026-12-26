#![windows_subsystem = "windows"]

use std::cell::RefCell;
use std::ffi::OsStr;
use std::fs::{self, File};
use std::io;
use std::os::windows::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::ptr::{null, null_mut};
use std::time::UNIX_EPOCH;

type Hwnd = *mut core::ffi::c_void;
type Hinstance = *mut core::ffi::c_void;
type Hdc = *mut core::ffi::c_void;
type Hbrush = *mut core::ffi::c_void;
type Hpen = *mut core::ffi::c_void;
type Hfont = *mut core::ffi::c_void;
type Hicon = *mut core::ffi::c_void;
type Hcursor = *mut core::ffi::c_void;
type Hmenu = *mut core::ffi::c_void;
type Hgdiobj = *mut core::ffi::c_void;
type Lresult = isize;
type Wparam = usize;
type Lparam = isize;

#[repr(C)]
#[derive(Clone, Copy, Default)]
struct Rect {
    left: i32,
    top: i32,
    right: i32,
    bottom: i32,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
struct Point {
    x: i32,
    y: i32,
}

#[repr(C)]
struct PaintStruct {
    hdc: Hdc,
    f_erase: i32,
    rc_paint: Rect,
    f_restore: i32,
    f_inc_update: i32,
    rgb_reserved: [u8; 32],
}

#[repr(C)]
struct Msg {
    hwnd: Hwnd,
    message: u32,
    w_param: Wparam,
    l_param: Lparam,
    time: u32,
    pt: Point,
}

type WndProc = unsafe extern "system" fn(Hwnd, u32, Wparam, Lparam) -> Lresult;

#[repr(C)]
struct WndClassExW {
    cb_size: u32,
    style: u32,
    lpfn_wnd_proc: WndProc,
    cb_cls_extra: i32,
    cb_wnd_extra: i32,
    h_instance: Hinstance,
    h_icon: Hicon,
    h_cursor: Hcursor,
    h_br_background: Hbrush,
    lpsz_menu_name: *const u16,
    lpsz_class_name: *const u16,
    h_icon_sm: Hicon,
}

#[repr(C)]
struct TrackMouseEvent {
    cb_size: u32,
    dw_flags: u32,
    hwnd_track: Hwnd,
    dw_hover_time: u32,
}

const WS_OVERLAPPED: u32 = 0x00000000;
const WS_CAPTION: u32 = 0x00C00000;
const WS_SYSMENU: u32 = 0x00080000;
const WS_MINIMIZEBOX: u32 = 0x00020000;
const WS_VISIBLE: u32 = 0x10000000;
const WS_EX_APPWINDOW: u32 = 0x00040000;

const CS_HREDRAW: u32 = 0x0002;
const CS_VREDRAW: u32 = 0x0001;

const WM_DESTROY: u32 = 0x0002;
const WM_PAINT: u32 = 0x000F;
const WM_ERASEBKGND: u32 = 0x0014;
const WM_KEYDOWN: u32 = 0x0100;
const WM_MOUSEMOVE: u32 = 0x0200;
const WM_LBUTTONDOWN: u32 = 0x0201;
const WM_LBUTTONUP: u32 = 0x0202;
const WM_MOUSELEAVE: u32 = 0x02A3;
const WM_SETCURSOR: u32 = 0x0020;

const VK_ESCAPE: usize = 0x1B;
const VK_1: usize = 0x31;
const VK_2: usize = 0x32;
const VK_NUMPAD1: usize = 0x61;
const VK_NUMPAD2: usize = 0x62;

const SM_CXSCREEN: i32 = 0;
const SM_CYSCREEN: i32 = 1;
const SW_SHOW: i32 = 5;
const SW_HIDE: i32 = 0;

const IDC_ARROW: *const u16 = 32512 as *const u16;
const IDC_HAND: *const u16 = 32649 as *const u16;
const IDI_APP: *const u16 = 1 as *const u16;

const TRANSPARENT: i32 = 1;
const PS_SOLID: i32 = 0;
const DT_LEFT: u32 = 0x0000;
const DT_CENTER: u32 = 0x0001;
const DT_VCENTER: u32 = 0x0004;
const DT_SINGLELINE: u32 = 0x0020;
const DT_NOPREFIX: u32 = 0x0800;

const FW_NORMAL: i32 = 400;
const FW_SEMIBOLD: i32 = 600;
const FW_BOLD: i32 = 700;
const DEFAULT_CHARSET: u32 = 1;
const CLEARTYPE_QUALITY: u32 = 5;

const TME_LEAVE: u32 = 0x00000002;
const MB_OK: u32 = 0x00000000;
const MB_ICONERROR: u32 = 0x00000010;
const WM_LAUNCH_DONE: u32 = 0x0401;

const DWMWA_USE_IMMERSIVE_DARK_MODE: u32 = 20;

#[link(name = "kernel32")]
extern "system" {
    fn GetModuleHandleW(lp_module_name: *const u16) -> Hinstance;
}

#[link(name = "user32")]
extern "system" {
    fn RegisterClassExW(lpwcx: *const WndClassExW) -> u16;
    fn CreateWindowExW(
        dw_ex_style: u32,
        lp_class_name: *const u16,
        lp_window_name: *const u16,
        dw_style: u32,
        x: i32,
        y: i32,
        n_width: i32,
        n_height: i32,
        h_wnd_parent: Hwnd,
        h_menu: Hmenu,
        h_instance: Hinstance,
        lp_param: *mut core::ffi::c_void,
    ) -> Hwnd;
    fn ShowWindow(h_wnd: Hwnd, n_cmd_show: i32) -> i32;
    fn UpdateWindow(h_wnd: Hwnd) -> i32;
    fn GetMessageW(lp_msg: *mut Msg, h_wnd: Hwnd, w_msg_filter_min: u32, w_msg_filter_max: u32) -> i32;
    fn TranslateMessage(lp_msg: *const Msg) -> i32;
    fn DispatchMessageW(lp_msg: *const Msg) -> Lresult;
    fn DefWindowProcW(h_wnd: Hwnd, msg: u32, w_param: Wparam, l_param: Lparam) -> Lresult;
    fn PostMessageW(h_wnd: Hwnd, msg: u32, w_param: Wparam, l_param: Lparam) -> i32;
    fn PostQuitMessage(n_exit_code: i32);
    fn DestroyWindow(h_wnd: Hwnd) -> i32;
    fn BeginPaint(h_wnd: Hwnd, lp_paint: *mut PaintStruct) -> Hdc;
    fn EndPaint(h_wnd: Hwnd, lp_paint: *const PaintStruct) -> i32;
    fn FillRect(h_dc: Hdc, lprc: *const Rect, hbr: Hbrush) -> i32;
    fn DrawTextW(hdc: Hdc, lpch_text: *const u16, cch_text: i32, lprc: *mut Rect, format: u32) -> i32;
    fn InvalidateRect(h_wnd: Hwnd, lp_rect: *const Rect, b_erase: i32) -> i32;
    fn GetClientRect(h_wnd: Hwnd, lp_rect: *mut Rect) -> i32;
    fn AdjustWindowRectEx(lp_rect: *mut Rect, dw_style: u32, b_menu: i32, dw_ex_style: u32) -> i32;
    fn GetSystemMetrics(n_index: i32) -> i32;
    fn LoadCursorW(h_instance: Hinstance, lp_cursor_name: *const u16) -> Hcursor;
    fn LoadIconW(h_instance: Hinstance, lp_icon_name: *const u16) -> Hicon;
    fn SetCursor(h_cursor: Hcursor) -> Hcursor;
    fn TrackMouseEvent(lp_event_track: *mut TrackMouseEvent) -> i32;
    fn MessageBoxW(h_wnd: Hwnd, lp_text: *const u16, lp_caption: *const u16, u_type: u32) -> i32;
}

#[link(name = "gdi32")]
extern "system" {
    fn CreateSolidBrush(color: u32) -> Hbrush;
    fn CreatePen(i_style: i32, c_width: i32, color: u32) -> Hpen;
    fn RoundRect(hdc: Hdc, left: i32, top: i32, right: i32, bottom: i32, width: i32, height: i32) -> i32;
    fn SelectObject(hdc: Hdc, h: Hgdiobj) -> Hgdiobj;
    fn DeleteObject(ho: Hgdiobj) -> i32;
    fn SetTextColor(hdc: Hdc, color: u32) -> u32;
    fn SetBkMode(hdc: Hdc, mode: i32) -> i32;
    fn CreateFontW(
        c_height: i32,
        c_width: i32,
        c_escapement: i32,
        c_orientation: i32,
        c_weight: i32,
        b_italic: u32,
        b_underline: u32,
        b_strike_out: u32,
        i_char_set: u32,
        i_out_precision: u32,
        i_clip_precision: u32,
        i_quality: u32,
        i_pitch_and_family: u32,
        psz_face_name: *const u16,
    ) -> Hfont;
}

#[link(name = "dwmapi")]
extern "system" {
    fn DwmSetWindowAttribute(
        hwnd: Hwnd,
        dw_attribute: u32,
        pv_attribute: *const core::ffi::c_void,
        cb_attribute: u32,
    ) -> i32;
}

const fn rgb(r: u8, g: u8, b: u8) -> u32 {
    (r as u32) | ((g as u32) << 8) | ((b as u32) << 16)
}

fn wide(s: &str) -> Vec<u16> {
    OsStr::new(s).encode_wide().chain(std::iter::once(0)).collect()
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Choice {
    Rust,
    Python,
}

struct UiState {
    hovered: Option<Choice>,
    pressed: Option<Choice>,
    tracking_mouse: bool,
    busy_text: Option<String>,
    chosen: Option<Choice>,
}

thread_local! {
    static STATE: RefCell<UiState> = RefCell::new(UiState {
        hovered: None,
        pressed: None,
        tracking_mouse: false,
        busy_text: None,
        chosen: None,
    });
}

const WIN_W: i32 = 460;
const WIN_H: i32 = 290;

const BTN_RUST: Rect = Rect { left: 28, top: 92, right: WIN_W - 28, bottom: 168 };
const BTN_PY: Rect = Rect { left: 28, top: 182, right: WIN_W - 28, bottom: 258 };

fn hit_test(x: i32, y: i32) -> Option<Choice> {
    if x >= BTN_RUST.left && x <= BTN_RUST.right && y >= BTN_RUST.top && y <= BTN_RUST.bottom {
        Some(Choice::Rust)
    } else if x >= BTN_PY.left && x <= BTN_PY.right && y >= BTN_PY.top && y <= BTN_PY.bottom {
        Some(Choice::Python)
    } else {
        None
    }
}

unsafe fn make_font(size: i32, weight: i32) -> Hfont {
    let face = wide("Segoe UI");
    CreateFontW(
        -size,
        0,
        0,
        0,
        weight,
        0,
        0,
        0,
        DEFAULT_CHARSET,
        0,
        0,
        CLEARTYPE_QUALITY,
        0,
        face.as_ptr(),
    )
}

unsafe fn draw_card(
    hdc: Hdc,
    rc: Rect,
    accent: u32,
    title: &str,
    subtitle: &str,
    badge: &str,
    hovered: bool,
    pressed: bool,
    f_title: Hfont,
    f_sub: Hfont,
    f_badge: Hfont,
) {
    let bg = if pressed {
        rgb(32, 40, 52)
    } else if hovered {
        rgb(38, 46, 59)
    } else {
        rgb(28, 34, 44)
    };
    let border = if hovered || pressed { accent } else { rgb(52, 62, 78) };

    let brush = CreateSolidBrush(bg);
    let pen = CreatePen(PS_SOLID, if hovered { 2 } else { 1 }, border);
    let old_b = SelectObject(hdc, brush);
    let old_p = SelectObject(hdc, pen);
    RoundRect(hdc, rc.left, rc.top, rc.right, rc.bottom, 12, 12);
    SelectObject(hdc, old_b);
    SelectObject(hdc, old_p);
    DeleteObject(brush);
    DeleteObject(pen);

    // Accent strip on the left
    let strip = Rect {
        left: rc.left + 12,
        top: rc.top + 16,
        right: rc.left + 16,
        bottom: rc.bottom - 16,
    };
    let strip_br = CreateSolidBrush(accent);
    FillRect(hdc, &strip, strip_br);
    DeleteObject(strip_br);

    // Title
    let old_f = SelectObject(hdc, f_title);
    SetTextColor(hdc, rgb(240, 244, 248));
    let mut r_title = Rect {
        left: rc.left + 28,
        top: rc.top + 14,
        right: rc.right - 90,
        bottom: rc.top + 40,
    };
    let wt = wide(title);
    DrawTextW(hdc, wt.as_ptr(), -1, &mut r_title, DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX);

    // Subtitle
    SelectObject(hdc, f_sub);
    SetTextColor(hdc, rgb(154, 166, 184));
    let mut r_sub = Rect {
        left: rc.left + 28,
        top: rc.top + 41,
        right: rc.right - 20,
        bottom: rc.bottom - 12,
    };
    let ws = wide(subtitle);
    DrawTextW(hdc, ws.as_ptr(), -1, &mut r_sub, DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX);

    // Badge
    SelectObject(hdc, f_badge);
    SetTextColor(hdc, accent);
    let mut r_badge = Rect {
        left: rc.right - 92,
        top: rc.top + 15,
        right: rc.right - 16,
        bottom: rc.top + 38,
    };
    let wb = wide(badge);
    DrawTextW(hdc, wb.as_ptr(), -1, &mut r_badge, DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX);

    SelectObject(hdc, old_f);
}

unsafe fn paint(hwnd: Hwnd) {
    let mut ps = PaintStruct {
        hdc: null_mut(),
        f_erase: 0,
        rc_paint: Rect::default(),
        f_restore: 0,
        f_inc_update: 0,
        rgb_reserved: [0; 32],
    };
    let hdc = BeginPaint(hwnd, &mut ps);
    let mut rc = Rect::default();
    GetClientRect(hwnd, &mut rc);

    let bg_brush = CreateSolidBrush(rgb(18, 22, 29));
    FillRect(hdc, &rc, bg_brush);
    DeleteObject(bg_brush);

    SetBkMode(hdc, TRANSPARENT);

    let f_header = make_font(20, FW_BOLD);
    let f_desc = make_font(13, FW_NORMAL);
    let f_card_title = make_font(16, FW_SEMIBOLD);
    let f_card_sub = make_font(13, FW_NORMAL);
    let f_badge = make_font(12, FW_BOLD);

    let old_f = SelectObject(hdc, f_header);
    SetTextColor(hdc, rgb(245, 247, 250));
    let mut r_hdr = Rect { left: 28, top: 22, right: WIN_W - 28, bottom: 50 };
    let wh = wide("STALZONE Auction Monitor");
    DrawTextW(hdc, wh.as_ptr(), -1, &mut r_hdr, DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX);

    let (hovered, pressed, busy_text) = STATE.with(|s| {
        let s = s.borrow();
        (s.hovered, s.pressed, s.busy_text.clone())
    });

    SelectObject(hdc, f_desc);
    SetTextColor(hdc, if busy_text.is_some() { rgb(235, 179, 52) } else { rgb(146, 158, 176) });
    let mut r_desc = Rect { left: 28, top: 52, right: WIN_W - 28, bottom: 76 };
    let wd = wide(busy_text.as_deref().unwrap_or("Выберите версию для запуска (клавиши 1 или 2)"));
    DrawTextW(hdc, wd.as_ptr(), -1, &mut r_desc, DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX);

    draw_card(
        hdc,
        BTN_RUST,
        rgb(235, 179, 52),
        "Rust + Tauri v2",
        "Быстрый нативный интерфейс (рекомендуется)",
        "[1] RUST",
        hovered == Some(Choice::Rust),
        pressed == Some(Choice::Rust),
        f_card_title,
        f_card_sub,
        f_badge,
    );

    draw_card(
        hdc,
        BTN_PY,
        rgb(96, 165, 250),
        "Python + PySide6",
        "Классическая версия интерфейса",
        "[2] PYTHON",
        hovered == Some(Choice::Python),
        pressed == Some(Choice::Python),
        f_card_title,
        f_card_sub,
        f_badge,
    );

    SelectObject(hdc, old_f);
    DeleteObject(f_header);
    DeleteObject(f_desc);
    DeleteObject(f_card_title);
    DeleteObject(f_card_sub);
    DeleteObject(f_badge);

    EndPaint(hwnd, &ps);
}

unsafe fn trigger_launch(hwnd: Hwnd, choice: Choice) {
    let already_busy = STATE.with(|s| s.borrow().busy_text.is_some());
    if already_busy {
        return;
    }

    let label = match choice {
        Choice::Rust => "Запуск Rust + Tauri v2 (подготовка файлов)...",
        Choice::Python => "Запуск Python + PySide6 (подготовка файлов)...",
    };
    STATE.with(|s| {
        let mut s = s.borrow_mut();
        s.busy_text = Some(label.to_string());
        s.chosen = Some(choice);
    });
    InvalidateRect(hwnd, null(), 0);
    UpdateWindow(hwnd);

    // Run extraction & process launch on a worker thread so Win32 stays responsive.
    let hwnd_raw = hwnd as usize;
    std::thread::spawn(move || {
        let res = extract_and_launch(choice);
        let boxed = Box::new(res);
        let ptr = Box::into_raw(boxed) as Lparam;
        PostMessageW(hwnd_raw as Hwnd, WM_LAUNCH_DONE, 0, ptr);
    });
}

unsafe extern "system" fn wnd_proc(hwnd: Hwnd, msg: u32, w_param: Wparam, l_param: Lparam) -> Lresult {
    match msg {
        WM_LAUNCH_DONE => {
            if l_param != 0 {
                let res = Box::from_raw(l_param as *mut Result<(), String>);
                match *res {
                    Ok(()) => {
                        ShowWindow(hwnd, SW_HIDE);
                        DestroyWindow(hwnd);
                    }
                    Err(e) => {
                        STATE.with(|s| {
                            let mut s = s.borrow_mut();
                            s.busy_text = None;
                            s.chosen = None;
                        });
                        InvalidateRect(hwnd, null(), 0);
                        let msg = wide(&format!("Не удалось запустить приложение:\n\n{}", e));
                        let cap = wide("STALZONE Auction Monitor — Ошибка");
                        MessageBoxW(hwnd, msg.as_ptr(), cap.as_ptr(), MB_OK | MB_ICONERROR);
                    }
                }
            }
            0
        }
        WM_ERASEBKGND => 1,
        WM_PAINT => {
            paint(hwnd);
            0
        }
        WM_MOUSEMOVE => {
            let x = (l_param & 0xFFFF) as i16 as i32;
            let y = ((l_param >> 16) & 0xFFFF) as i16 as i32;
            let hit = hit_test(x, y);
            let changed = STATE.with(|s| {
                let mut s = s.borrow_mut();
                if !s.tracking_mouse {
                    s.tracking_mouse = true;
                    let mut tme = TrackMouseEvent {
                        cb_size: core::mem::size_of::<TrackMouseEvent>() as u32,
                        dw_flags: TME_LEAVE,
                        hwnd_track: hwnd,
                        dw_hover_time: 0,
                    };
                    TrackMouseEvent(&mut tme);
                }
                if s.hovered != hit {
                    s.hovered = hit;
                    true
                } else {
                    false
                }
            });
            if changed {
                InvalidateRect(hwnd, null(), 0);
            }
            0
        }
        WM_MOUSELEAVE => {
            STATE.with(|s| {
                let mut s = s.borrow_mut();
                s.tracking_mouse = false;
                s.hovered = None;
                s.pressed = None;
            });
            InvalidateRect(hwnd, null(), 0);
            0
        }
        WM_SETCURSOR => {
            let is_hover = STATE.with(|s| s.borrow().hovered.is_some());
            if is_hover {
                SetCursor(LoadCursorW(null_mut(), IDC_HAND));
                return 1;
            }
            DefWindowProcW(hwnd, msg, w_param, l_param)
        }
        WM_LBUTTONDOWN => {
            let x = (l_param & 0xFFFF) as i16 as i32;
            let y = ((l_param >> 16) & 0xFFFF) as i16 as i32;
            let hit = hit_test(x, y);
            STATE.with(|s| s.borrow_mut().pressed = hit);
            InvalidateRect(hwnd, null(), 0);
            0
        }
        WM_LBUTTONUP => {
            let x = (l_param & 0xFFFF) as i16 as i32;
            let y = ((l_param >> 16) & 0xFFFF) as i16 as i32;
            let hit = hit_test(x, y);
            let was_pressed = STATE.with(|s| {
                let mut s = s.borrow_mut();
                let p = s.pressed;
                s.pressed = None;
                p
            });
            InvalidateRect(hwnd, null(), 0);
            if hit.is_some() && hit == was_pressed {
                trigger_launch(hwnd, hit.unwrap());
            }
            0
        }
        WM_KEYDOWN => {
            match w_param {
                VK_ESCAPE => {
                    DestroyWindow(hwnd);
                }
                VK_1 | VK_NUMPAD1 => {
                    trigger_launch(hwnd, Choice::Rust);
                }
                VK_2 | VK_NUMPAD2 => {
                    trigger_launch(hwnd, Choice::Python);
                }
                _ => {}
            }
            0
        }
        WM_DESTROY => {
            PostQuitMessage(0);
            0
        }
        _ => DefWindowProcW(hwnd, msg, w_param, l_param),
    }
}

fn runtime_root() -> Result<PathBuf, String> {
    let base = std::env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .or_else(|| std::env::current_exe().ok().and_then(|p| p.parent().map(|d| d.to_path_buf())))
        .ok_or_else(|| "Не удалось определить папку LOCALAPPDATA".to_string())?;
    let dir = base.join("STALZONE-Auction-Monitor").join("runtime");
    fs::create_dir_all(&dir).map_err(|e| format!("Ошибка создания папки {}: {}", dir.display(), e))?;
    Ok(dir)
}

fn exe_fingerprint(exe_path: &Path) -> Result<String, String> {
    let meta = fs::metadata(exe_path).map_err(|e| format!("metadata: {}", e))?;
    let mtime = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_secs())
        .unwrap_or(0);
    Ok(format!("{}:{}", meta.len(), mtime))
}

struct OffsetReader {
    inner: File,
    base: u64,
    len: u64,
    pos: u64,
}

impl OffsetReader {
    fn new(mut inner: File, base: u64, len: u64) -> io::Result<Self> {
        use io::Seek;
        inner.seek(io::SeekFrom::Start(base))?;
        Ok(Self { inner, base, len, pos: 0 })
    }
}

impl io::Read for OffsetReader {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let remaining = self.len.saturating_sub(self.pos);
        if remaining == 0 {
            return Ok(0);
        }
        let max_read = (buf.len() as u64).min(remaining) as usize;
        let n = self.inner.read(&mut buf[..max_read])?;
        self.pos += n as u64;
        Ok(n)
    }
}

impl io::Seek for OffsetReader {
    fn seek(&mut self, pos: io::SeekFrom) -> io::Result<u64> {
        let target: i64 = match pos {
            io::SeekFrom::Start(n) => n as i64,
            io::SeekFrom::End(off) => self.len as i64 + off,
            io::SeekFrom::Current(off) => self.pos as i64 + off,
        };
        if target < 0 {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "seek before start"));
        }
        let clamped = target as u64;
        self.inner.seek(io::SeekFrom::Start(self.base + clamped))?;
        self.pos = clamped;
        Ok(self.pos)
    }
}

fn find_appended_zip_offset(file: &mut File) -> Result<(u64, u64), String> {
    use io::{Read, Seek};
    let file_len = file
        .seek(io::SeekFrom::End(0))
        .map_err(|e| format!("seek end: {}", e))?;
    if file_len < 22 {
        return Err("Файл слишком мал для ZIP-архива".to_string());
    }
    let tail_len = file_len.min(65_557) as usize;
    let tail_start = file_len - tail_len as u64;
    file.seek(io::SeekFrom::Start(tail_start))
        .map_err(|e| format!("seek tail: {}", e))?;
    let mut tail = vec![0u8; tail_len];
    file.read_exact(&mut tail)
        .map_err(|e| format!("read tail: {}", e))?;

    // Scan backwards for End Of Central Directory (EOCD) signature PK\x05\x06
    for idx in (0..=tail_len - 22).rev() {
        if tail[idx..idx + 4] == [0x50, 0x4b, 0x05, 0x06] {
            let comment_len = u16::from_le_bytes([tail[idx + 20], tail[idx + 21]]) as usize;
            if idx + 22 + comment_len == tail_len {
                let cd_size = u32::from_le_bytes([
                    tail[idx + 12],
                    tail[idx + 13],
                    tail[idx + 14],
                    tail[idx + 15],
                ]) as u64;
                let cd_offset = u32::from_le_bytes([
                    tail[idx + 16],
                    tail[idx + 17],
                    tail[idx + 18],
                    tail[idx + 19],
                ]) as u64;
                let eocd_pos = tail_start + idx as u64;
                if let Some(base) = eocd_pos.checked_sub(cd_size).and_then(|v| v.checked_sub(cd_offset)) {
                    // Verify local file header signature PK\x03\x04 (or empty archive) at `base`
                    let mut sig = [0u8; 4];
                    if file.seek(io::SeekFrom::Start(base)).is_ok() && file.read_exact(&mut sig).is_ok() {
                        if sig == [0x50, 0x4b, 0x03, 0x04] || sig == [0x50, 0x4b, 0x05, 0x06] {
                            return Ok((base, file_len - base));
                        }
                    }
                }
            }
        }
    }
    Err("EOCD-заголовок ZIP-пакета не найден".to_string())
}

fn open_appended_zip(path: &Path) -> Result<zip::ZipArchive<OffsetReader>, String> {
    let mut file = File::open(path).map_err(|e| format!("open self: {}", e))?;
    let (base, len) = find_appended_zip_offset(&mut file)?;
    let reader = OffsetReader::new(file, base, len)
        .map_err(|e| format!("offset reader: {}", e))?;
    zip::ZipArchive::new(reader)
        .map_err(|e| format!("Не найден встроенный пакет приложений внутри .exe ({})", e))
}

fn extract_entry<R: io::Read + io::Seek>(archive: &mut zip::ZipArchive<R>, name: &str, dest: &Path) -> Result<(), String> {
    let mut entry = archive
        .by_name(name)
        .map_err(|e| format!("Внутри пакета не найден файл '{}': {}", name, e))?;
    if let Some(parent) = dest.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("mkdir {}: {}", parent.display(), e))?;
    }
    let tmp = dest.with_extension("tmp_extract");
    {
        let mut out = File::create(&tmp).map_err(|e| format!("create {}: {}", tmp.display(), e))?;
        io::copy(&mut entry, &mut out).map_err(|e| format!("extract {}: {}", name, e))?;
    }
    if dest.exists() {
        let _ = fs::remove_file(dest);
    }
    fs::rename(&tmp, dest).map_err(|e| format!("rename {}: {}", dest.display(), e))?;
    Ok(())
}

fn extract_prefix<R: io::Read + io::Seek>(archive: &mut zip::ZipArchive<R>, prefix: &str, dest_root: &Path) -> Result<(), String> {
    let entries: Vec<(String, PathBuf)> = (0..archive.len())
        .filter_map(|i| {
            let f = archive.by_index(i).ok()?;
            let name = f.name().to_string();
            if !name.starts_with(prefix) || name.ends_with('/') {
                return None;
            }
            // Prevent ZIP-slip path traversal using zip crate's enclosed_name().
            let enclosed = f.enclosed_name()?.to_path_buf();
            Some((name, enclosed))
        })
        .collect();

    for (name, rel) in entries {
        let dest = dest_root.join(rel);
        extract_entry(archive, &name, &dest)?;
    }
    Ok(())
}

fn extract_and_launch(choice: Choice) -> Result<(), String> {
    let self_exe = std::env::current_exe().map_err(|e| format!("current_exe: {}", e))?;
    let runtime = runtime_root()?;
    let fp = exe_fingerprint(&self_exe)?;

    let (bin_name, stamp_name, need_assets) = match choice {
        Choice::Rust => ("stalzone-rust.exe", ".stamp_rust", true),
        Choice::Python => ("stalzone-python.exe", ".stamp_python", false),
    };

    let target_exe = runtime.join(bin_name);
    let stamp_path = runtime.join(stamp_name);
    let cached_ok = target_exe.is_file()
        && fs::read_to_string(&stamp_path).map(|s| s.trim() == fp).unwrap_or(false)
        && (!need_assets
            || (runtime.join("assets").is_dir() && runtime.join("WebView2Loader.dll").is_file()));

    if !cached_ok {
        let mut archive = open_appended_zip(&self_exe)?;

        extract_entry(&mut archive, bin_name, &target_exe)?;

        if need_assets {
            let assets_stamp = runtime.join(".stamp_assets");
            let assets_ok = runtime.join("assets").is_dir()
                && fs::read_to_string(&assets_stamp).map(|s| s.trim() == fp).unwrap_or(false);
            if !assets_ok {
                extract_prefix(&mut archive, "assets/", &runtime)?;
                let _ = fs::write(&assets_stamp, &fp);
            }
            // Extract any bundled DLLs if present
            let dll_names: Vec<String> = (0..archive.len())
                .filter_map(|i| archive.by_index(i).ok().map(|f| f.name().to_string()))
                .filter(|n| !n.contains('/') && n.to_ascii_lowercase().ends_with(".dll"))
                .collect();
            for dll in dll_names {
                extract_entry(&mut archive, &dll, &runtime.join(&dll))?;
            }
        }

        let _ = fs::write(&stamp_path, &fp);
    }

    let _ = fs::create_dir_all(runtime.join("data"));

    Command::new(&target_exe)
        .current_dir(&runtime)
        .env("STALZONE_BASE_DIR", &runtime)
        .env("STALZONE_LAUNCHER_EXE", &self_exe)
        .spawn()
        .map_err(|e| format!("spawn {}: {}", target_exe.display(), e))?;

    Ok(())
}

fn main() {
    // Support direct CLI flags too: --rust / --python
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.iter().any(|a| a.eq_ignore_ascii_case("--rust")) {
        if let Err(e) = extract_and_launch(Choice::Rust) {
            unsafe {
                let msg = wide(&format!("Не удалось запустить Rust-версию:\n\n{}", e));
                let cap = wide("STALZONE Auction Monitor — Ошибка");
                MessageBoxW(null_mut(), msg.as_ptr(), cap.as_ptr(), MB_OK | MB_ICONERROR);
            }
        }
        return;
    }
    if args.iter().any(|a| a.eq_ignore_ascii_case("--python")) {
        if let Err(e) = extract_and_launch(Choice::Python) {
            unsafe {
                let msg = wide(&format!("Не удалось запустить Python-версию:\n\n{}", e));
                let cap = wide("STALZONE Auction Monitor — Ошибка");
                MessageBoxW(null_mut(), msg.as_ptr(), cap.as_ptr(), MB_OK | MB_ICONERROR);
            }
        }
        return;
    }

    unsafe {
        // Leave default Windows DPI virtualization active so fixed 460x290 coordinates scale cleanly on 150-200% displays.
        let h_instance = GetModuleHandleW(null());
        let class_name = wide("STALZONELauncherWnd");
        let h_icon = LoadIconW(h_instance, IDI_APP);

        let wc = WndClassExW {
            cb_size: core::mem::size_of::<WndClassExW>() as u32,
            style: CS_HREDRAW | CS_VREDRAW,
            lpfn_wnd_proc: wnd_proc,
            cb_cls_extra: 0,
            cb_wnd_extra: 0,
            h_instance,
            h_icon,
            h_cursor: LoadCursorW(null_mut(), IDC_ARROW),
            h_br_background: null_mut(),
            lpsz_menu_name: null(),
            lpsz_class_name: class_name.as_ptr(),
            h_icon_sm: h_icon,
        };
        RegisterClassExW(&wc);

        let style = WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX | WS_VISIBLE;
        let ex_style = WS_EX_APPWINDOW;
        let mut rc = Rect { left: 0, top: 0, right: WIN_W, bottom: WIN_H };
        AdjustWindowRectEx(&mut rc, style, 0, ex_style);
        let w = rc.right - rc.left;
        let h = rc.bottom - rc.top;
        let sx = GetSystemMetrics(SM_CXSCREEN);
        let sy = GetSystemMetrics(SM_CYSCREEN);
        let x = (sx - w) / 2;
        let y = (sy - h) / 2;

        let title = wide("STALZONE Auction Monitor");
        let hwnd = CreateWindowExW(
            ex_style,
            class_name.as_ptr(),
            title.as_ptr(),
            style,
            x,
            y,
            w,
            h,
            null_mut(),
            null_mut(),
            h_instance,
            null_mut(),
        );
        if hwnd.is_null() {
            return;
        }

        // Enable dark titlebar on Windows 10/11
        let dark: i32 = 1;
        let _ = DwmSetWindowAttribute(
            hwnd,
            DWMWA_USE_IMMERSIVE_DARK_MODE,
            &dark as *const i32 as *const core::ffi::c_void,
            core::mem::size_of::<i32>() as u32,
        );

        ShowWindow(hwnd, SW_SHOW);
        UpdateWindow(hwnd);

        let mut msg: Msg = core::mem::zeroed();
        while GetMessageW(&mut msg, null_mut(), 0, 0) > 0 {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_open_appended_zip_on_packed_exe_if_present() {
        let exe = Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .join("STALZONE-Auction-Monitor.exe");
        if exe.is_file() {
            let mut archive = open_appended_zip(&exe).expect("must open appended ZIP in SFX EXE");
            assert!(archive.by_name("stalzone-rust.exe").is_ok());
            assert!(archive.by_name("WebView2Loader.dll").is_ok());
            assert!(archive.by_name("stalzone-python.exe").is_ok());
        }
    }
}
