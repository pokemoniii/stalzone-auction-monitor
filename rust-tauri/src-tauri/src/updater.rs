use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::models::{resolve_local_asset_path, AppError};

pub const APP_VERSION: &str = "2.5.2";
pub const GITHUB_REPO: &str = "pokemoniii/stalzone-auction-monitor";
pub const GITHUB_RELEASES_PAGE: &str =
    "https://github.com/pokemoniii/stalzone-auction-monitor/releases";
pub const EXPECTED_ASSET_NAME: &str = "STALZONE-Auction-Monitor.exe";

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ReleaseInfo {
    pub tag: String,
    pub version: String,
    pub name: String,
    pub body: String,
    pub html_url: String,
    pub published_at: String,
    pub asset_name: Option<String>,
    pub asset_url: Option<String>,
    pub asset_size: Option<u64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpdateCheckResult {
    pub current_version: String,
    pub latest: Option<ReleaseInfo>,
    pub has_update: bool,
    pub releases: Vec<ReleaseInfo>,
}

pub fn parse_version(raw: &str) -> Vec<u64> {
    let cleaned = raw.trim().trim_start_matches(['v', 'V']);
    let mut digits = String::new();
    for ch in cleaned.chars() {
        if ch.is_ascii_digit() || ch == '.' {
            digits.push(ch);
        } else {
            break;
        }
    }
    let parts: Vec<u64> = digits
        .split('.')
        .filter(|s| !s.is_empty())
        .filter_map(|s| s.parse::<u64>().ok())
        .collect();
    if parts.is_empty() {
        vec![0]
    } else {
        parts
    }
}

pub fn is_newer_version(latest: &str, current: &str) -> bool {
    let mut a = parse_version(latest);
    let mut b = parse_version(current);
    let n = a.len().max(b.len());
    a.resize(n, 0);
    b.resize(n, 0);
    a > b
}

pub fn select_windows_asset(assets: &[Value]) -> (Option<String>, Option<String>, Option<u64>) {
    let mut fallback: Option<(String, String, Option<u64>)> = None;
    for asset in assets {
        let Some(obj) = asset.as_object() else {
            continue;
        };
        let name = obj
            .get("name")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        let url = obj
            .get("browser_download_url")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        if name.is_empty() || url.is_empty() {
            continue;
        }
        let size = obj.get("size").and_then(Value::as_u64);
        if name.eq_ignore_ascii_case(EXPECTED_ASSET_NAME) {
            return (Some(name), Some(url), size);
        }
        if fallback.is_none() && name.to_lowercase().ends_with(".exe") {
            fallback = Some((name, url, size));
        }
    }
    match fallback {
        Some((n, u, s)) => (Some(n), Some(u), s),
        None => (None, None, None),
    }
}

pub fn parse_releases_payload(payload: &Value) -> Vec<ReleaseInfo> {
    let items: Vec<&Value> = match payload {
        Value::Array(arr) => arr.iter().collect(),
        Value::Object(_) => vec![payload],
        _ => Vec::new(),
    };
    let mut releases = Vec::new();
    for item in items {
        let Some(obj) = item.as_object() else {
            continue;
        };
        if obj.get("draft").and_then(Value::as_bool).unwrap_or(false)
            || obj
                .get("prerelease")
                .and_then(Value::as_bool)
                .unwrap_or(false)
        {
            continue;
        }
        let tag = obj
            .get("tag_name")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        if tag.is_empty() {
            continue;
        }
        let version = tag.trim_start_matches(['v', 'V']).to_string();
        let name = obj
            .get("name")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or(&tag)
            .to_string();
        let body = obj
            .get("body")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        let html_url = obj
            .get("html_url")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or(GITHUB_RELEASES_PAGE)
            .to_string();
        let published_at = obj
            .get("published_at")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        let assets = obj
            .get("assets")
            .and_then(Value::as_array)
            .map(Vec::as_slice)
            .unwrap_or(&[]);
        let (asset_name, asset_url, asset_size) = select_windows_asset(assets);

        releases.push(ReleaseInfo {
            tag,
            version,
            name,
            body,
            html_url,
            published_at,
            asset_name,
            asset_url,
            asset_size,
        });
    }

    releases.sort_by(|a, b| {
        let mut va = parse_version(&a.version);
        let mut vb = parse_version(&b.version);
        let n = va.len().max(vb.len()).max(4);
        va.resize(n, 0);
        vb.resize(n, 0);
        vb.cmp(&va)
    });
    releases
}

pub async fn check_for_updates(current_version: &str, repo: &str) -> Result<UpdateCheckResult, AppError> {
    let url = format!("https://api.github.com/repos/{repo}/releases?per_page=15");
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(10))
        .user_agent(format!("STALZONE-Auction-Monitor/{current_version}"))
        .build()?;
    let resp = client
        .get(&url)
        .header("Accept", "application/vnd.github+json")
        .send()
        .await
        .map_err(|e| AppError::Api(format!("Ошибка запроса к GitHub API: {e}")))?;

    let status = resp.status().as_u16();
    if status == 403 {
        return Err(AppError::ApiRateLimit(
            "Превышен лимит запросов к GitHub API (HTTP 403). Попробуйте позже.".to_string(),
        ));
    }
    if status == 404 {
        return Err(AppError::ApiNotFound(
            "Релизы не найдены на GitHub (HTTP 404).".to_string(),
        ));
    }
    if status != 200 {
        return Err(AppError::Api(format!("Ошибка GitHub API: HTTP {status}")));
    }

    let payload: Value = resp
        .json()
        .await
        .map_err(|e| AppError::Parse(format!("Некорректный JSON-ответ от GitHub API: {e}")))?;
    let releases = parse_releases_payload(&payload);
    let latest = releases.first().cloned();
    let has_update = latest
        .as_ref()
        .map(|l| is_newer_version(&l.version, current_version))
        .unwrap_or(false);

    Ok(UpdateCheckResult {
        current_version: current_version.to_string(),
        latest,
        has_update,
        releases,
    })
}

pub fn format_releases_changelog(releases: &[ReleaseInfo]) -> String {
    releases
        .iter()
        .map(|rel| {
            let date_str = if rel.published_at.len() >= 10 {
                &rel.published_at[..10]
            } else {
                "—"
            };
            let title = if rel.name.is_empty() {
                &rel.tag
            } else {
                &rel.name
            };
            let body = if rel.body.is_empty() {
                "Описание изменений отсутствует."
            } else {
                &rel.body
            };
            format!("=== {title} ({date_str}) ===\n{body}")
        })
        .collect::<Vec<_>>()
        .join("\n\n")
}

pub fn load_local_changelog() -> String {
    if let Some(path) = resolve_local_asset_path("CHANGELOG.md") {
        if let Ok(text) = fs::read_to_string(path) {
            let trimmed = text.trim();
            if !trimmed.is_empty() {
                return trimmed.to_string();
            }
        }
    }
    format!("# Changelog\n\nТекущая версия: v{APP_VERSION}")
}

const ALLOWED_UPDATE_HOSTS: &[&str] = &[
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
];

pub fn validate_update_url(raw_url: &str) -> Result<reqwest::Url, AppError> {
    let parsed = reqwest::Url::parse(raw_url.trim())
        .map_err(|e| AppError::Other(format!("Некорректный URL обновления: {e}")))?;
    if parsed.scheme() != "https" {
        return Err(AppError::Other(
            "Обновление разрешено скачивать только по HTTPS.".to_string(),
        ));
    }
    let host = parsed
        .host_str()
        .unwrap_or("")
        .to_ascii_lowercase();
    if !ALLOWED_UPDATE_HOSTS.contains(&host.as_str()) {
        return Err(AppError::Other(format!(
            "Неразрешённый домен обновления: {host}"
        )));
    }
    if host == "github.com" {
        let expected_prefix = format!("/{}/", GITHUB_REPO.to_ascii_lowercase());
        if !parsed.path().to_ascii_lowercase().starts_with(&expected_prefix) {
            return Err(AppError::Other(
                "URL обновления не принадлежит официальному репозиторию.".to_string(),
            ));
        }
    }
    Ok(parsed)
}

pub async fn download_release_asset<F>(
    url: &str,
    dest_path: &Path,
    expected_size: Option<u64>,
    mut on_progress: F,
) -> Result<PathBuf, AppError>
where
    F: FnMut(u64, u64),
{
    validate_update_url(url)?;
    if let Some(parent) = dest_path.parent() {
        fs::create_dir_all(parent)?;
    }
    let part_path = dest_path.with_file_name(format!(
        "{}.part",
        dest_path
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("update.exe")
    ));

    let client = reqwest::Client::builder()
        .connect_timeout(Duration::from_secs(15))
        .timeout(Duration::from_secs(600))
        .user_agent(format!("STALZONE-Auction-Monitor/{APP_VERSION}"))
        .build()?;
    let mut resp = client.get(url).send().await?;
    validate_update_url(resp.url().as_str())?;
    if !resp.status().is_success() {
        return Err(AppError::Api(format!(
            "Ошибка скачивания файла: HTTP {}",
            resp.status().as_u16()
        )));
    }

    let total = resp
        .content_length()
        .or(expected_size)
        .unwrap_or(0);
    let mut downloaded: u64 = 0;
    let mut first_bytes = Vec::with_capacity(2);
    let mut file = tokio::fs::File::create(&part_path).await?;
    let mut last_emit = std::time::Instant::now() - Duration::from_secs(1);

    let res: Result<(), AppError> = async {
        use tokio::io::AsyncWriteExt;
        while let Some(chunk) = resp.chunk().await? {
            if chunk.is_empty() {
                continue;
            }
            if first_bytes.len() < 2 {
                let take = (2 - first_bytes.len()).min(chunk.len());
                first_bytes.extend_from_slice(&chunk[..take]);
            }
            file.write_all(&chunk).await?;
            downloaded += chunk.len() as u64;
            if last_emit.elapsed() >= Duration::from_millis(80) || (total > 0 && downloaded >= total) {
                on_progress(downloaded, total);
                last_emit = std::time::Instant::now();
            }
        }
        file.flush().await?;
        Ok(())
    }
    .await;

    if let Err(err) = res {
        drop(file);
        let _ = fs::remove_file(&part_path);
        return Err(err);
    }
    drop(file);
    on_progress(downloaded, total);

    if downloaded == 0 {
        let _ = fs::remove_file(&part_path);
        return Err(AppError::Other("Скачанный файл пуст.".to_string()));
    }
    if let Some(exp) = expected_size {
        if exp > 0 && downloaded != exp {
            let _ = fs::remove_file(&part_path);
            return Err(AppError::Other(format!(
                "Размер файла не совпадает: получено {downloaded} Б, ожидалось {exp} Б."
            )));
        }
    }
    let is_exe = dest_path
        .extension()
        .and_then(|s| s.to_str())
        .map(|s| s.eq_ignore_ascii_case("exe"))
        .unwrap_or(false);
    if is_exe && first_bytes.as_slice() != b"MZ" {
        let _ = fs::remove_file(&part_path);
        return Err(AppError::Other(
            "Скачанный файл не является корректным Windows .exe.".to_string(),
        ));
    }

    let _ = fs::remove_file(dest_path);
    fs::rename(&part_path, dest_path)?;
    Ok(dest_path.to_path_buf())
}

pub fn cleanup_stale_update_files(current_exe: Option<&Path>) -> Vec<PathBuf> {
    let mut targets = Vec::new();
    if let Some(p) = current_exe {
        targets.push(p.to_path_buf());
    } else {
        if let Ok(p) = std::env::current_exe() {
            targets.push(p);
        }
        if let Some(lp) = std::env::var_os("STALZONE_LAUNCHER_EXE").map(PathBuf::from) {
            if lp.is_file() && !targets.contains(&lp) {
                targets.push(lp);
            }
        }
    }
    let mut removed = Vec::new();
    for cur in targets {
        let stem = cur.file_stem().and_then(|s| s.to_str()).unwrap_or("app");
        let name = cur.file_name().and_then(|s| s.to_str()).unwrap_or("app.exe");
        let candidates = [
            cur.with_file_name(format!("{stem}.update.exe")),
            cur.with_file_name(format!("{stem}.update.exe.part")),
            cur.with_file_name(format!(".{name}.old")),
            cur.with_file_name(format!(".{name}.new")),
        ];
        for cand in candidates {
            if cand.exists() && fs::remove_file(&cand).is_ok() {
                removed.push(cand);
            }
        }
    }
    // Clean old temp staging dirs (>10 min old, different PID)
    let my_dir_name = format!("stalzone_update_{}", std::process::id());
    if let Ok(rd) = fs::read_dir(std::env::temp_dir()) {
        let now = std::time::SystemTime::now();
        for entry in rd.flatten() {
            let name = entry.file_name();
            let s = name.to_string_lossy();
            if s.starts_with("stalzone_update_") && s != my_dir_name {
                let stale = entry
                    .metadata()
                    .ok()
                    .and_then(|m| m.modified().ok())
                    .and_then(|t| now.duration_since(t).ok())
                    .map(|d| d >= Duration::from_secs(600))
                    .unwrap_or(false);
                if stale && fs::remove_dir_all(entry.path()).is_ok() {
                    removed.push(entry.path());
                }
            }
        }
    }
    removed
}

pub fn apply_windows_exe_update(new_exe: &Path) -> Result<(), AppError> {
    let cur = std::env::var_os("STALZONE_LAUNCHER_EXE")
        .map(PathBuf::from)
        .filter(|p| p.is_file())
        .unwrap_or(std::env::current_exe()?);
    let fname = cur
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("app.exe");
    let backup = cur.with_file_name(format!(".{fname}.old"));
    let staged = cur.with_file_name(format!(".{fname}.new"));

    // Stage complete copy in destination directory first so cross-drive copy failures never touch `cur`.
    let _ = fs::remove_file(&staged);
    fs::copy(new_exe, &staged)?;

    let _ = fs::remove_file(&backup);
    if let Err(err) = fs::rename(&cur, &backup) {
        let _ = fs::remove_file(&staged);
        return Err(err.into());
    }

    let mut swap_err = None;
    for delay_ms in [0u64, 150, 300, 600] {
        if delay_ms > 0 {
            std::thread::sleep(Duration::from_millis(delay_ms));
        }
        match fs::rename(&staged, &cur) {
            Ok(()) => {
                swap_err = None;
                break;
            }
            Err(e) => swap_err = Some(e),
        }
    }
    if let Some(err) = swap_err {
        let _ = fs::remove_file(&cur);
        for delay_ms in [0u64, 150, 300] {
            if delay_ms > 0 {
                std::thread::sleep(Duration::from_millis(delay_ms));
            }
            if fs::rename(&backup, &cur).is_ok() {
                break;
            }
        }
        let _ = fs::remove_file(&staged);
        return Err(err.into());
    }
    let _ = std::process::Command::new(&cur).spawn();
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_and_compare_versions() {
        assert_eq!(parse_version("v2.4.1"), vec![2, 4, 1]);
        assert_eq!(parse_version("1.2.3-beta"), vec![1, 2, 3]);
        assert_eq!(parse_version("invalid"), vec![0]);

        assert!(is_newer_version("2.4.10", "v2.4.1"));
        assert!(!is_newer_version("1.2", "1.2.0"));
        assert!(!is_newer_version("2.4.0", "2.4.1"));
    }

    #[test]
    fn test_select_windows_asset_prefers_expected_name() {
        let assets = vec![
            serde_json::json!({
                "name": "other-installer.exe",
                "browser_download_url": "https://example.com/other.exe",
                "size": 100
            }),
            serde_json::json!({
                "name": "STALZONE-Auction-Monitor.exe",
                "browser_download_url": "https://example.com/app.exe",
                "size": 200
            }),
        ];
        let (name, url, size) = select_windows_asset(&assets);
        assert_eq!(name.as_deref(), Some("STALZONE-Auction-Monitor.exe"));
        assert_eq!(url.as_deref(), Some("https://example.com/app.exe"));
        assert_eq!(size, Some(200));
    }

    #[test]
    fn test_parse_releases_filters_draft_prerelease_and_sorts() {
        let payload = serde_json::json!([
            { "tag_name": "v2.0.0", "draft": true, "prerelease": false, "assets": [] },
            { "tag_name": "v3.0.0-rc1", "draft": false, "prerelease": true, "assets": [] },
            { "tag_name": "v2.4.1", "name": "Release 2.4.1", "draft": false, "prerelease": false, "assets": [] },
            { "tag_name": "v2.10.0", "name": "Release 2.10.0", "draft": false, "prerelease": false, "assets": [] }
        ]);
        let rels = parse_releases_payload(&payload);
        assert_eq!(rels.len(), 2);
        assert_eq!(rels[0].version, "2.10.0");
        assert_eq!(rels[1].version, "2.4.1");
    }
}
