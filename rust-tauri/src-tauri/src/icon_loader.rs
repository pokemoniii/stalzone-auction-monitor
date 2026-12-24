use std::collections::HashMap;
use std::fs;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, Instant};

use parking_lot::Mutex;
use tokio::sync::Semaphore;

use crate::catalog::ItemCatalog;
use crate::models::resolve_local_asset_path;
use crate::updater::APP_VERSION;

pub const ICON_BASE_URLS: &[&str] = &[
    "https://raw.githubusercontent.com/EXBO-Studio/stalcraft-database/main/ru",
    "https://raw.githubusercontent.com/EXBO-Studio/stalcraft-database/main/global",
    "https://raw.githubusercontent.com/EXBO-Studio/stalzone-database/main/ru",
];

const NEGATIVE_CACHE_TTL: Duration = Duration::from_secs(600);

pub struct IconLoader {
    catalog: Arc<ItemCatalog>,
    icons_dir: PathBuf,
    extra_icon_paths: Mutex<HashMap<String, String>>,
    negative: Mutex<HashMap<String, Instant>>,
    download_sem: Semaphore,
    http: reqwest::Client,
}

impl IconLoader {
    pub fn new(catalog: Arc<ItemCatalog>, icons_dir: PathBuf) -> Self {
        let http = reqwest::Client::builder()
            .timeout(Duration::from_secs(6))
            .user_agent(format!("STALZONE-Auction-Monitor/{APP_VERSION}"))
            .build()
            .expect("failed to build icon http client");
        Self {
            catalog,
            icons_dir,
            extra_icon_paths: Mutex::new(HashMap::new()),
            negative: Mutex::new(HashMap::new()),
            download_sem: Semaphore::new(6),
            http,
        }
    }

    pub fn register_icon_paths(&self, mapping: HashMap<String, String>) {
        let mut extra = self.extra_icon_paths.lock();
        for (id, path) in mapping {
            if !id.is_empty() && !path.is_empty() {
                extra.insert(id, path);
            }
        }
    }

    pub fn local_icon_path(&self, item_id: &str) -> PathBuf {
        self.icons_dir.join(format!("{item_id}.png"))
    }

    pub fn icon_url(item_id: &str) -> String {
        format!("stalzone-icon://localhost/{item_id}.png")
    }

    fn lookup_remote_path(&self, item_id: &str) -> Option<String> {
        if let Some(item) = self.catalog.get(item_id) {
            if !item.icon_path.is_empty() {
                return Some(item.icon_path);
            }
        }
        self.extra_icon_paths.lock().get(item_id).cloned()
    }

    fn is_negatively_cached(&self, item_id: &str) -> bool {
        let neg = self.negative.lock();
        neg.get(item_id)
            .map(|ts| ts.elapsed() < NEGATIVE_CACHE_TTL)
            .unwrap_or(false)
    }

    fn mark_negative(&self, item_id: &str) {
        self.negative
            .lock()
            .insert(item_id.to_string(), Instant::now());
    }

    pub fn resolve_icon_bytes_sync(&self, item_id: &str) -> Option<Vec<u8>> {
        if item_id.is_empty() {
            return None;
        }
        let local = self.local_icon_path(item_id);
        if local.is_file() {
            if let Ok(bytes) = fs::read(&local) {
                if !bytes.is_empty() {
                    return Some(bytes);
                }
            }
        }
        if let Some(icon_path) = self.lookup_remote_path(item_id) {
            if let Some(asset) = resolve_local_asset_path(&icon_path) {
                if let Ok(bytes) = fs::read(&asset) {
                    if !bytes.is_empty() {
                        let _ = self.save_icon_bytes(item_id, &bytes);
                        return Some(bytes);
                    }
                }
            }
        }
        None
    }

    pub async fn resolve_icon_bytes(&self, item_id: &str) -> Option<Vec<u8>> {
        if let Some(bytes) = self.resolve_icon_bytes_sync(item_id) {
            return Some(bytes);
        }
        if self.is_negatively_cached(item_id) {
            return None;
        }
        let icon_path = self.lookup_remote_path(item_id)?;
        let urls: Vec<String> =
            if icon_path.starts_with("http://") || icon_path.starts_with("https://") {
                vec![
                    icon_path,
                    format!("https://cdn3.stalzone.wiki/exbo_item_parser/other/{item_id}.png"),
                ]
            } else {
                let rel = if icon_path.starts_with('/') {
                    icon_path
                } else {
                    format!("/{icon_path}")
                };
                ICON_BASE_URLS
                    .iter()
                    .map(|base| format!("{base}{rel}"))
                    .collect()
            };

        let _permit = self.download_sem.acquire().await.ok()?;
        for url in urls {
            if let Ok(resp) = self.http.get(&url).send().await {
                if resp.status().is_success() {
                    if let Ok(bytes) = resp.bytes().await {
                        if !bytes.is_empty() {
                            let vec = bytes.to_vec();
                            let _ = self.save_icon_bytes(item_id, &vec);
                            return Some(vec);
                        }
                    }
                }
            }
        }
        self.mark_negative(item_id);
        None
    }

    fn save_icon_bytes(&self, item_id: &str, bytes: &[u8]) -> std::io::Result<()> {
        fs::create_dir_all(&self.icons_dir)?;
        let target = self.local_icon_path(item_id);
        let tmp = self
            .icons_dir
            .join(format!("{item_id}.{}.tmp", std::process::id()));
        fs::write(&tmp, bytes)?;
        let _ = fs::rename(&tmp, &target);
        Ok(())
    }
}
