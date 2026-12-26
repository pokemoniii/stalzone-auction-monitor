use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use parking_lot::Mutex;
use reqwest::header::{HeaderMap, HeaderValue, ACCEPT, ACCEPT_ENCODING, AUTHORIZATION, DATE};
use serde_json::Value;
use tokio::sync::Notify;
use tokio_util::sync::CancellationToken;

use crate::models::AppError;

pub const DEMO_BASE_URL: &str = "https://dapi.stalzone.com";
pub const PROD_BASE_URL: &str = "https://eapi.stalzone.net";
pub const OAUTH_TOKEN_URL: &str = "https://exbo.net/oauth/token";

pub const DEMO_APP_TOKEN: &str = concat!(
    "eyJ0eXAiOiJKV1QiLCJhbGciOiJSUzI1NiJ9.",
    "eyJhdWQiOiIxIiwibmJmIjoxNjczNzk3ODM4LCJleHAiOjQ4MjczOTc4MzgsImlhdCI6MTY3Mzc5NzgzOCwianRpIjoi",
    "YXhwbzAzenJwZWxkMHY5dDgzdzc1N2x6ajl1MmdyeHVodXVlb2xsZ3M2dml1YjVva3NwZTJ3eGFrdjJ1eWZxaDU5ZDE2",
    "ZTNlN2FqdW16Z3gifQ.",
    "ZNSsvwAX72xT5BzLqqYABuH2FGbOlfiXMK5aYO1H5llG51ZjcPvOYBDRR4HUoPZVLFY8jyFUsEXNM7SYz8qL9ePmLj",
    "Jl6pib8FEtqVPmf9ldXvKkbaaaSp4KkJzsIEMY_Z5PejB2Vr-q-cL13KPgnLGUaSW-2X_sHPN7VZJNMjRgjw4mPiRZ",
    "Te4CEpQq0BEcPrG6OLtU5qlZ6mLDJBjN2xtK0DI6xgmYriw_5qW1mj1nqF_ewtUiQ1KTVhDgXnaNUdkGsggAGqyicTe",
    "i0td6DTKtnl3noD5VkipWn_CwSqb2Mhm16I9BPfX_d5ARzWrnrwPRUf6PA_7LipNU6KkkW0mhZfmwEPTm_sXPus0mHP",
    "ENoVZArdFT3L5sOYBcpqwvVIEtxRUTdcsKp-y-gSzao5muoyPVoCc2LEeHEWx0cIi9spsZ46SPRQpN4baVFp7y5rp5",
    "pjRsBKHQYUJ0lTmh1_vyfzOzbtNN2v6W_5w9JTLrN1U6fhmifvKHppFSEqD6DameL1TC59kpIdufRkEU9HE4O-ErEf1",
    "GuJFRx-Dew6XDvb_ExhvEqcw31yNvKzpVqLYJfLazqn6tUbVuAiPwpy6rP9tYO2taT1vj5TGn_vxwDu9zoLWe796tFM",
    "PS-kmbCglxB5C9L4EbpfWNbWxYjUkTvjT2Ml9OnrB0UbYo1jI"
);

#[derive(Debug, Clone, Copy)]
pub struct SpeedPreset {
    pub key: &'static str,
    pub label: &'static str,
    pub workers: usize,
    pub burst: usize,
    pub initial_rps: f64,
    pub max_rps: f64,
}

pub const SPEED_PRESETS: &[SpeedPreset] = &[
    SpeedPreset {
        key: "careful",
        label: "Осторожно",
        workers: 12,
        burst: 10,
        initial_rps: 2.8,
        max_rps: 4.0,
    },
    SpeedPreset {
        key: "fast",
        label: "Быстро",
        workers: 22,
        burst: 16,
        initial_rps: 5.5,
        max_rps: 6.45,
    },
    SpeedPreset {
        key: "auto_max",
        label: "Авто-макс",
        workers: 28,
        burst: 20,
        initial_rps: 6.55,
        max_rps: 6.66,
    },
];

pub fn get_speed_preset(speed: &str) -> SpeedPreset {
    SPEED_PRESETS
        .iter()
        .copied()
        .find(|p| p.key == speed)
        .unwrap_or(SPEED_PRESETS[2])
}

fn unix_now_sec() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

struct LimiterInner {
    min_rps: f64,
    max_rps: f64,
    target_rps: f64,
    burst: f64,
    tokens: f64,
    last_refill: Instant,
    cooldown_until: Option<Instant>,
    success_streak: u32,
    req_timestamps: VecDeque<Instant>,
    header_cap_rps: Option<f64>,
    first_req_ts: Option<Instant>,
    latest_reset_ms: Option<i64>,
    window_first_rem: Option<i64>,
    window_min_rem: Option<i64>,
    window_resp_count: u32,
    units_per_req: f64,
    last_remaining: Option<i64>,
    last_limit: Option<i64>,
}

pub struct AdaptiveRateLimiter {
    inner: Mutex<LimiterInner>,
    notify: Notify,
}

impl AdaptiveRateLimiter {
    pub fn new(initial_rps: f64, max_rps: f64, min_rps: f64, burst: usize) -> Self {
        let eff_max = max_rps.max(min_rps);
        let eff_target = initial_rps.clamp(min_rps, eff_max);
        let eff_burst = (burst.max(1)) as f64;
        Self {
            inner: Mutex::new(LimiterInner {
                min_rps,
                max_rps: eff_max,
                target_rps: eff_target,
                burst: eff_burst,
                tokens: eff_burst,
                last_refill: Instant::now(),
                cooldown_until: None,
                success_streak: 0,
                req_timestamps: VecDeque::new(),
                header_cap_rps: None,
                first_req_ts: None,
                latest_reset_ms: None,
                window_first_rem: None,
                window_min_rem: None,
                window_resp_count: 0,
                units_per_req: 1.0,
                last_remaining: None,
                last_limit: None,
            }),
            notify: Notify::new(),
        }
    }

    pub fn set_limits(&self, initial_rps: f64, max_rps: f64, burst: usize) {
        let mut s = self.inner.lock();
        s.max_rps = max_rps.max(s.min_rps);
        s.target_rps = initial_rps.clamp(s.min_rps, s.max_rps);
        s.burst = (burst.max(1)) as f64;
        s.tokens = s.tokens.min(s.burst);
        s.header_cap_rps = None;
        s.latest_reset_ms = None;
        s.window_first_rem = None;
        s.window_min_rem = None;
        s.window_resp_count = 0;
        drop(s);
        self.notify.notify_waiters();
    }

    pub async fn acquire(&self, cancel: Option<&CancellationToken>) {
        loop {
            if let Some(tok) = cancel {
                if tok.is_cancelled() {
                    return;
                }
            }

            let wait_dur = {
                let mut s = self.inner.lock();
                let now = Instant::now();
                let cooling = s.cooldown_until.filter(|&until| now < until);
                if let Some(until) = cooling {
                    s.last_refill = now;
                    until.duration_since(now)
                } else {
                    if s.cooldown_until.is_some() {
                        s.cooldown_until = None;
                        s.header_cap_rps = None;
                        // Grant 1 immediate probe token on cooldown expiry without burst accumulation.
                        if s.tokens < 1.0 {
                            s.tokens = 1.0;
                            s.last_refill = now;
                        }
                    }
                    let eff_rps = match s.header_cap_rps {
                        Some(cap) => s.target_rps.min(cap),
                        None => s.target_rps,
                    };
                    let eff_burst = match s.header_cap_rps {
                        Some(_) => s.burst.min(eff_rps.max(1.0)),
                        None => s.burst,
                    };
                    let elapsed = now.saturating_duration_since(s.last_refill).as_secs_f64();
                    s.last_refill = now;
                    s.tokens = (s.tokens + elapsed * eff_rps).min(eff_burst);
                    if s.tokens >= 1.0 {
                        s.tokens -= 1.0;
                        s.req_timestamps.push_back(now);
                        if s.first_req_ts.is_none() {
                            s.first_req_ts = Some(now);
                        }
                        while let Some(&front) = s.req_timestamps.front() {
                            if now.saturating_duration_since(front) > Duration::from_secs(5) {
                                s.req_timestamps.pop_front();
                            } else {
                                break;
                            }
                        }
                        return;
                    }
                    Duration::from_secs_f64(((1.0 - s.tokens) / eff_rps).clamp(0.012, 0.12))
                }
            };

            let clamped = wait_dur.clamp(Duration::from_millis(12), Duration::from_millis(120));
            if let Some(tok) = cancel {
                tokio::select! {
                    _ = tok.cancelled() => return,
                    _ = self.notify.notified() => {}
                    _ = tokio::time::sleep(clamped) => {}
                }
            } else {
                tokio::select! {
                    _ = self.notify.notified() => {}
                    _ = tokio::time::sleep(clamped) => {}
                }
            }
        }
    }

    pub fn on_success(&self) {
        let mut s = self.inner.lock();
        s.success_streak += 1;
        if s.success_streak >= 4 {
            s.success_streak = 0;
            if s.target_rps < s.max_rps {
                s.target_rps = (s.target_rps * 1.22).min(s.max_rps);
            }
        }
    }

    pub fn on_rate_limit(&self, retry_after: Option<f64>) {
        let mut s = self.inner.lock();
        let now = Instant::now();
        let already_cooling = s.cooldown_until.map(|u| now < u).unwrap_or(false);
        s.success_streak = 0;
        s.tokens = 0.0;
        if !already_cooling {
            s.target_rps = (s.target_rps * 0.5).max(s.min_rps);
        }
        let delay = retry_after
            .map(|r| r.clamp(0.05, 65.0))
            .unwrap_or(1.5);
        let target = now + Duration::from_secs_f64(delay);
        s.cooldown_until = Some(match s.cooldown_until {
            Some(existing) if existing > target => existing,
            _ => target,
        });
    }

    pub fn on_headers(
        &self,
        remaining: Option<i64>,
        reset_ms: Option<i64>,
        limit: Option<i64>,
        server_time: Option<f64>,
    ) {
        let mut wake = false;
        {
            let mut s = self.inner.lock();
            let mut window_reset = false;
            if let Some(rst) = reset_ms {
                if let Some(latest) = s.latest_reset_ms {
                    if rst < latest - 1000 {
                        return;
                    }
                    if rst > latest + 1000 {
                        window_reset = true;
                        s.latest_reset_ms = Some(rst);
                        s.header_cap_rps = None;
                        s.cooldown_until = None;
                        s.window_first_rem = None;
                        s.window_min_rem = None;
                        s.window_resp_count = 0;
                    }
                } else {
                    s.latest_reset_ms = Some(rst);
                    s.header_cap_rps = None;
                    s.cooldown_until = None;
                    s.window_first_rem = None;
                    s.window_min_rem = None;
                    s.window_resp_count = 0;
                }
            }

            let prev_rem = s.last_remaining;
            if let Some(cur) = remaining {
                if reset_ms.is_some() && !window_reset {
                    // Within the same reset window, responses may arrive out of order across workers:
                    // keep the monotonic minimum instead of letting an older higher count reset cooldown.
                    s.last_remaining = Some(match prev_rem {
                        Some(p) => p.min(cur),
                        None => cur,
                    });
                } else {
                    s.last_remaining = Some(cur);
                }
            }
            if limit.is_some() {
                s.last_limit = limit;
            }

            if reset_ms.is_none() {
                if let (Some(prev), Some(cur)) = (prev_rem, remaining) {
                    if cur > prev + 20 {
                        window_reset = true;
                        s.header_cap_rps = None;
                        s.cooldown_until = None;
                        s.window_first_rem = None;
                        s.window_min_rem = None;
                        s.window_resp_count = 0;
                    }
                }
            }

            if let Some(rem) = remaining {
                match s.window_first_rem {
                    None => {
                        s.window_first_rem = Some(rem);
                        s.window_min_rem = Some(rem);
                        s.window_resp_count = 1;
                    }
                    Some(first) => {
                        s.window_resp_count += 1;
                        let new_first = first.max(rem);
                        let new_min = s.window_min_rem.unwrap_or(rem).min(rem);
                        s.window_first_rem = Some(new_first);
                        s.window_min_rem = Some(new_min);
                        if s.window_resp_count >= 3 {
                            let consumed = new_first - new_min;
                            if consumed > 0 {
                                let est = consumed as f64 / (s.window_resp_count - 1) as f64;
                                s.units_per_req = if (1.7..=2.3).contains(&est) {
                                    2.0
                                } else if est >= 1.4 {
                                    (est * 10.0).round() / 10.0
                                } else {
                                    1.0
                                }.min(4.0);
                            }
                        }
                    }
                }
            }

            if window_reset {
                if s.target_rps < s.max_rps {
                    s.target_rps = ((s.target_rps + s.max_rps) * 0.5).min(s.max_rps);
                }
                s.tokens = s.tokens.max(s.target_rps.min(4.0)).min(s.burst);
                s.last_refill = Instant::now();
                wake = true;
            }

            let time_to_reset = reset_ms.and_then(|rst| {
                let now_ref = server_time.unwrap_or_else(unix_now_sec);
                let dt = (rst as f64 / 1000.0) - now_ref;
                if dt > 0.0 && dt <= 120.0 {
                    Some(dt)
                } else {
                    None
                }
            });

            if let Some(rem) = remaining {
                let cost = s.units_per_req.max(1.0);
                let stop_rem = ((6.0 * cost).round() as i64).max(10);
                if rem <= stop_rem {
                    let delay = time_to_reset
                        .map(|dt| dt.clamp(0.4, 65.0))
                        .unwrap_or(1.8);
                    let until = Instant::now() + Duration::from_secs_f64(delay);
                    s.cooldown_until = Some(match s.cooldown_until {
                        Some(existing) if existing > until => existing,
                        _ => until,
                    });
                    s.tokens = 0.0;
                } else if let Some(dt) = time_to_reset {
                    if dt > 0.5 {
                        let eff_limit = limit.or(s.last_limit).unwrap_or(400);
                        let reserve = (((eff_limit as f64 * 0.025) as i64).clamp(5, 10)) as f64 * cost;
                        let safe_rem = ((rem as f64 - reserve) / cost).max(1.0);
                        let sustainable_rps = safe_rem / dt;
                        let low_quota = rem <= ((eff_limit as f64 * 0.25) as i64).max(28);
                        if low_quota || sustainable_rps < s.target_rps * 0.92 {
                            s.header_cap_rps = Some(sustainable_rps.clamp(s.min_rps, s.max_rps));
                        } else {
                            s.header_cap_rps = None;
                        }
                    }
                }
            }
        }
        if wake {
            self.notify.notify_waiters();
        }
    }

    pub fn cooldown_remaining(&self) -> f64 {
        let s = self.inner.lock();
        match s.cooldown_until {
            Some(until) => until.saturating_duration_since(Instant::now()).as_secs_f64(),
            None => 0.0,
        }
    }

    pub fn current_rps(&self) -> f64 {
        let mut s = self.inner.lock();
        let now = Instant::now();
        while let Some(&front) = s.req_timestamps.front() {
            if now.saturating_duration_since(front) > Duration::from_secs(5) {
                s.req_timestamps.pop_front();
            } else {
                break;
            }
        }
        if s.req_timestamps.is_empty() {
            s.first_req_ts = None;
            return 0.0;
        }
        let first_ts = s.first_req_ts.unwrap_or(s.req_timestamps[0]);
        let denom = now.saturating_duration_since(first_ts).as_secs_f64().clamp(1.0, 5.0);
        s.req_timestamps.len() as f64 / denom
    }

    pub fn target_rps(&self) -> f64 {
        self.inner.lock().target_rps
    }

    pub fn header_cap_rps(&self) -> Option<f64> {
        self.inner.lock().header_cap_rps
    }
}

#[derive(Debug, Clone)]
struct AuthState {
    mode: String,
    client_id: String,
    client_secret: String,
    manual_bearer: String,
    cached_token: String,
    token_expires_at: f64,
}

#[derive(Clone)]
enum InflightOutcome {
    Ready(Result<Value, AppError>),
    Retry,
}

struct InflightSlot {
    notify: Notify,
    result: Mutex<Option<InflightOutcome>>,
}

struct InflightLeaderGuard<'a> {
    inflight: &'a Mutex<HashMap<String, Arc<InflightSlot>>>,
    key: String,
    slot: Arc<InflightSlot>,
    completed: bool,
}

impl<'a> InflightLeaderGuard<'a> {
    fn finish(mut self, outcome: InflightOutcome) {
        self.completed = true;
        *self.slot.result.lock() = Some(outcome);
        self.inflight.lock().remove(&self.key);
        self.slot.notify.notify_waiters();
    }
}

impl Drop for InflightLeaderGuard<'_> {
    fn drop(&mut self) {
        if !self.completed {
            *self.slot.result.lock() = Some(InflightOutcome::Retry);
            self.inflight.lock().remove(&self.key);
            self.slot.notify.notify_waiters();
        }
    }
}

struct ClockState {
    offset_sec: f64,
    last_mono: Option<Instant>,
}

#[derive(Debug, Clone)]
pub struct TestConnectionResult {
    pub ok: bool,
    pub message: String,
}

pub struct StalzoneApiClient {
    http: reqwest::Client,
    auth: Mutex<AuthState>,
    oauth_refresh_lock: tokio::sync::Mutex<()>,
    pub limiter: AdaptiveRateLimiter,
    inflight: Mutex<HashMap<String, Arc<InflightSlot>>>,
    coalesced_requests: AtomicU64,
    clock: Mutex<ClockState>,
    recent_404: Mutex<HashMap<String, Instant>>,
}

impl StalzoneApiClient {
    pub fn new(
        mode: &str,
        client_id: &str,
        client_secret: &str,
        bearer_token: &str,
        speed: &str,
    ) -> Self {
        let mut default_headers = HeaderMap::new();
        default_headers.insert(ACCEPT, HeaderValue::from_static("application/json"));
        default_headers.insert(ACCEPT_ENCODING, HeaderValue::from_static("gzip, deflate"));

        let http = reqwest::Client::builder()
            .pool_max_idle_per_host(48)
            .connect_timeout(Duration::from_secs(5))
            .default_headers(default_headers)
            .build()
            .expect("failed to build reqwest client");

        let preset = get_speed_preset(speed);
        Self {
            http,
            auth: Mutex::new(AuthState {
                mode: mode.to_string(),
                client_id: client_id.trim().to_string(),
                client_secret: client_secret.trim().to_string(),
                manual_bearer: bearer_token.trim().to_string(),
                cached_token: String::new(),
                token_expires_at: 0.0,
            }),
            oauth_refresh_lock: tokio::sync::Mutex::new(()),
            limiter: AdaptiveRateLimiter::new(preset.initial_rps, preset.max_rps, 1.0, preset.burst),
            inflight: Mutex::new(HashMap::new()),
            coalesced_requests: AtomicU64::new(0),
            clock: Mutex::new(ClockState {
                offset_sec: 0.0,
                last_mono: None,
            }),
            recent_404: Mutex::new(HashMap::new()),
        }
    }

    pub fn http_client(&self) -> &reqwest::Client {
        &self.http
    }

    pub fn mode(&self) -> String {
        self.auth.lock().mode.clone()
    }

    pub fn base_url(&self) -> &'static str {
        if self.auth.lock().mode == "demo" {
            DEMO_BASE_URL
        } else {
            PROD_BASE_URL
        }
    }

    pub fn coalesced_count(&self) -> u64 {
        self.coalesced_requests.load(Ordering::Relaxed)
    }

    pub fn configure(
        &self,
        mode: &str,
        client_id: &str,
        client_secret: &str,
        bearer_token: &str,
        speed: &str,
    ) {
        {
            let mut a = self.auth.lock();
            let cid = client_id.trim();
            let sec = client_secret.trim();
            let br = bearer_token.trim();
            let changed = a.mode != mode
                || a.client_id != cid
                || a.client_secret != sec
                || a.manual_bearer != br;
            a.mode = mode.to_string();
            a.client_id = cid.to_string();
            a.client_secret = sec.to_string();
            a.manual_bearer = br.to_string();
            if changed {
                a.cached_token.clear();
                a.token_expires_at = 0.0;
            }
        }
        let preset = get_speed_preset(speed);
        self.limiter
            .set_limits(preset.initial_rps, preset.max_rps, preset.burst);
    }

    async fn get_token(&self) -> Result<(String, String), AppError> {
        {
            let a = self.auth.lock();
            if a.mode == "demo" {
                return Ok((DEMO_APP_TOKEN.to_string(), "demo".to_string()));
            }
            if !a.manual_bearer.is_empty() {
                return Ok((a.manual_bearer.clone(), a.mode.clone()));
            }
            let now = unix_now_sec();
            if !a.cached_token.is_empty() && now < a.token_expires_at {
                return Ok((a.cached_token.clone(), a.mode.clone()));
            }
        }

        // Serialize OAuth refreshes so 28 concurrent workers don't stampede exbo.net/oauth/token.
        let _refresh_guard = self.oauth_refresh_lock.lock().await;
        let (mode, cid, sec) = {
            let a = self.auth.lock();
            if a.mode == "demo" {
                return Ok((DEMO_APP_TOKEN.to_string(), "demo".to_string()));
            }
            if !a.manual_bearer.is_empty() {
                return Ok((a.manual_bearer.clone(), a.mode.clone()));
            }
            let now = unix_now_sec();
            if !a.cached_token.is_empty() && now < a.token_expires_at {
                return Ok((a.cached_token.clone(), a.mode.clone()));
            }
            if a.client_id.is_empty() || a.client_secret.is_empty() {
                return Err(AppError::ApiAuth(
                    "Не заданы Client ID / Client Secret (или Bearer Token) для Prod API."
                        .to_string(),
                ));
            }
            (a.mode.clone(), a.client_id.clone(), a.client_secret.clone())
        };

        let resp = self
            .http
            .post(OAUTH_TOKEN_URL)
            .timeout(Duration::from_secs(12))
            .form(&[
                ("grant_type", "client_credentials"),
                ("client_id", cid.as_str()),
                ("client_secret", sec.as_str()),
                ("scope", ""),
            ])
            .send()
            .await
            .map_err(|e| AppError::Api(format!("Сетевая ошибка OAuth: {e}")))?;

        let status = resp.status().as_u16();
        if matches!(status, 400 | 401 | 403) {
            let text = resp.text().await.unwrap_or_default();
            let snippet: String = text.chars().take(200).collect();
            return Err(AppError::ApiAuth(format!(
                "Ошибка авторизации OAuth ({status}): {snippet}"
            )));
        }
        if !resp.status().is_success() {
            return Err(AppError::Api(format!("Ошибка OAuth: HTTP {status}")));
        }
        let payload: Value = resp
            .json()
            .await
            .map_err(|e| AppError::Api(format!("Некорректный ответ OAuth: {e}")))?;
        let token = payload
            .get("access_token")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        if token.is_empty() {
            return Err(AppError::ApiAuth(
                "Сервер OAuth не вернул access_token.".to_string(),
            ));
        }
        let expires_in = payload
            .get("expires_in")
            .and_then(Value::as_i64)
            .unwrap_or(3600)
            .max(60);

        {
            let mut a = self.auth.lock();
            a.cached_token = token.clone();
            a.token_expires_at = unix_now_sec() + (expires_in - 60).max(60) as f64;
        }
        Ok((token, mode))
    }

    #[allow(clippy::too_many_arguments)]
    async fn request_json(
        &self,
        path: &str,
        params: &[(String, String)],
        cancel: Option<&CancellationToken>,
        timeout: Duration,
        raise_on_404: bool,
        not_found_msg: &str,
        check_private_403: bool,
        dedup: bool,
        mark_404: bool,
        expect_dict: bool,
    ) -> Result<Value, AppError> {
        loop {
            let mut leader_guard: Option<InflightLeaderGuard<'_>> = None;

            if dedup {
                let mut sorted = params.to_vec();
                sorted.sort();
                let sig = sorted
                    .iter()
                    .map(|(k, v)| format!("{k}={v}"))
                    .collect::<Vec<_>>()
                    .join("&");
                let key = format!("{}:{path}?{sig}", self.mode());

                let existing = {
                    let mut map = self.inflight.lock();
                    if let Some(slot) = map.get(&key) {
                        Some(slot.clone())
                    } else {
                        let slot = Arc::new(InflightSlot {
                            notify: Notify::new(),
                            result: Mutex::new(None),
                        });
                        map.insert(key.clone(), slot.clone());
                        leader_guard = Some(InflightLeaderGuard {
                            inflight: &self.inflight,
                            key,
                            slot,
                            completed: false,
                        });
                        None
                    }
                };

                if let Some(slot) = existing {
                    loop {
                        let maybe_res = slot.result.lock().clone();
                        if let Some(outcome) = maybe_res {
                            match outcome {
                                InflightOutcome::Ready(res) => {
                                    self.coalesced_requests.fetch_add(1, Ordering::Relaxed);
                                    return res;
                                }
                                InflightOutcome::Retry => {
                                    break;
                                }
                            }
                        }
                        if let Some(tok) = cancel {
                            tokio::select! {
                                _ = tok.cancelled() => return Ok(Value::Object(Default::default())),
                                _ = slot.notify.notified() => {}
                                _ = tokio::time::sleep(Duration::from_millis(50)) => {}
                            }
                        } else {
                            tokio::select! {
                                _ = slot.notify.notified() => {}
                                _ = tokio::time::sleep(Duration::from_millis(50)) => {}
                            }
                        }
                    }
                    if cancel.map(|t| t.is_cancelled()).unwrap_or(false) {
                        return Ok(Value::Object(Default::default()));
                    }
                    continue;
                }
            }

            let res = self
                .execute_request_json(
                    path,
                    params,
                    cancel,
                    timeout,
                    raise_on_404,
                    not_found_msg,
                    check_private_403,
                    mark_404,
                    expect_dict,
                )
                .await;

            let was_cancelled = cancel.map(|t| t.is_cancelled()).unwrap_or(false);
            if let Some(guard) = leader_guard {
                if was_cancelled {
                    guard.finish(InflightOutcome::Retry);
                } else {
                    guard.finish(InflightOutcome::Ready(res.clone()));
                }
            }
            return res;
        }
    }

    #[allow(clippy::too_many_arguments)]
    async fn execute_request_json(
        &self,
        path: &str,
        params: &[(String, String)],
        cancel: Option<&CancellationToken>,
        timeout: Duration,
        raise_on_404: bool,
        not_found_msg: &str,
        check_private_403: bool,
        mark_404: bool,
        expect_dict: bool,
    ) -> Result<Value, AppError> {
        for attempt in 0..3 {
            if let Some(tok) = cancel {
                if tok.is_cancelled() {
                    return Ok(Value::Object(Default::default()));
                }
            }

            self.limiter.acquire(cancel).await;
            if let Some(tok) = cancel {
                if tok.is_cancelled() {
                    return Ok(Value::Object(Default::default()));
                }
            }

            let (token, mode) = self.get_token().await?;
            let base = if mode == "demo" {
                DEMO_BASE_URL
            } else {
                PROD_BASE_URL
            };
            let url = format!("{base}{path}");

            let req = self
                .http
                .get(&url)
                .header(AUTHORIZATION, format!("Bearer {token}"))
                .query(params)
                .timeout(timeout);

            let resp = match req.send().await {
                Ok(r) => r,
                Err(err) => {
                    if cancel.map(|t| t.is_cancelled()).unwrap_or(false) {
                        return Ok(Value::Object(Default::default()));
                    }
                    if attempt < 2 {
                        let delay = Duration::from_millis(250 * (attempt as u64 + 1));
                        if let Some(tok) = cancel {
                            tokio::select! {
                                _ = tok.cancelled() => return Ok(Value::Object(Default::default())),
                                _ = tokio::time::sleep(delay) => {}
                            }
                        } else {
                            tokio::time::sleep(delay).await;
                        }
                        continue;
                    }
                    return Err(AppError::Api(format!("Сетевая ошибка API: {err}")));
                }
            };

            self.process_rate_headers(resp.headers());
            let status = resp.status().as_u16();

            if status == 200 {
                let data: Value = match resp.json().await {
                    Ok(v) => v,
                    Err(err) => {
                        if attempt < 2 {
                            tokio::time::sleep(Duration::from_millis(250 * (attempt as u64 + 1)))
                                .await;
                            continue;
                        }
                        return Err(AppError::Api(format!("Некорректный JSON от API: {err}")));
                    }
                };
                if expect_dict && !data.is_object() {
                    return Err(AppError::Api(
                        "Некорректный формат ответа API (ожидался JSON объект).".to_string(),
                    ));
                }
                self.limiter.on_success();
                return Ok(data);
            }

            if status == 429 {
                let ra = resp
                    .headers()
                    .get("retry-after")
                    .and_then(|v| v.to_str().ok())
                    .and_then(|s| s.parse::<f64>().ok());
                self.limiter.on_rate_limit(ra);
                if attempt < 2 {
                    continue;
                }
                return Err(AppError::ApiRateLimit(
                    "Превышен лимит запросов API (429 Too Many Requests).".to_string(),
                ));
            }

            if status == 401 || status == 403 {
                let text = resp.text().await.unwrap_or_default();
                let low = text.to_lowercase();
                if status == 403
                    && check_private_403
                    && ["private", "hidden", "privacy", "скрыт", "приват"]
                        .iter()
                        .any(|tok| low.contains(tok))
                {
                    self.limiter.on_success();
                    return Err(AppError::ApiPrivateProfile(
                        "Профиль игрока скрыт настройками приватности.".to_string(),
                    ));
                }

                let can_retry = if status == 401 {
                    let mut a = self.auth.lock();
                    if a.cached_token == token {
                        a.cached_token.clear();
                        a.token_expires_at = 0.0;
                    }
                    attempt == 0 && a.mode == "prod" && a.manual_bearer.is_empty()
                } else {
                    false
                };
                if can_retry {
                    continue;
                }
                if mode == "demo" && check_private_403 {
                    return Err(AppError::ApiAuth(format!(
                        "Нет доступа к профилю в Demo-режиме ({status}). Переключитесь на Prod API и укажите Client ID / Client Secret в ⚙ API."
                    )));
                }
                return Err(AppError::ApiAuth(format!(
                    "Ошибка доступа API ({status}). Проверьте ключи."
                )));
            }

            if status == 404 {
                self.limiter.on_success();
                if raise_on_404 {
                    return Err(AppError::ApiNotFound(not_found_msg.to_string()));
                }
                if mark_404 {
                    let now = Instant::now();
                    let mut map = self.recent_404.lock();
                    map.insert(format!("{mode}:{path}"), now);
                    if map.len() > 512 {
                        map.retain(|_, ts| now.saturating_duration_since(*ts) <= Duration::from_secs(30));
                    }
                }
                return Ok(Value::Object(Default::default()));
            }

            if status >= 500 && attempt < 2 {
                let delay = Duration::from_millis(400 * (attempt as u64 + 1));
                if let Some(tok) = cancel {
                    tokio::select! {
                        _ = tok.cancelled() => return Ok(Value::Object(Default::default())),
                        _ = tokio::time::sleep(delay) => {}
                    }
                } else {
                    tokio::time::sleep(delay).await;
                }
                continue;
            }

            let text = resp.text().await.unwrap_or_default();
            let snippet: String = text.chars().take(180).collect();
            return Err(AppError::Api(format!("HTTP {status}: {snippet}")));
        }

        Ok(Value::Object(Default::default()))
    }

    fn process_rate_headers(&self, hdrs: &HeaderMap) {
        let parse_i64 = |name: &str| -> Option<i64> {
            hdrs.get(name)
                .and_then(|v| v.to_str().ok())
                .and_then(|s| s.trim().parse::<i64>().ok())
        };
        let rem = parse_i64("x-ratelimit-remaining");
        let lim = parse_i64("x-ratelimit-limit");
        let rst = parse_i64("x-ratelimit-reset");
        if rem.is_none() && lim.is_none() && rst.is_none() {
            return;
        }

        let mut server_ts: Option<f64> = None;
        if let (Some(_), Some(rem_val)) = (rst, rem) {
            let now_mono = Instant::now();
            let eff_lim = lim.unwrap_or(400);
            let (last_mono, last_offset) = {
                let c = self.clock.lock();
                (c.last_mono, c.offset_sec)
            };
            let need_date = last_mono
                .map(|m| now_mono.saturating_duration_since(m) >= Duration::from_secs(15))
                .unwrap_or(true)
                || rem_val <= ((eff_lim as f64 * 0.25) as i64).max(35);
            if need_date {
                if let Some(date_str) = hdrs.get(DATE).and_then(|v| v.to_str().ok()) {
                    if let Ok(dt) = chrono::DateTime::parse_from_rfc2822(date_str) {
                        let srv = dt.timestamp() as f64;
                        let offset = srv - unix_now_sec();
                        let mut c = self.clock.lock();
                        c.offset_sec = offset;
                        c.last_mono = Some(now_mono);
                        server_ts = Some(srv);
                    }
                }
            }
            if server_ts.is_none() && last_mono.is_some() {
                server_ts = Some(unix_now_sec() + last_offset);
            }
        }
        self.limiter.on_headers(rem, rst, lim, server_ts);
    }

    pub fn was_recent_404(&self, region: &str, item_id: &str, max_age_sec: f64) -> bool {
        let reg = region.trim().to_lowercase();
        let key = format!("{}:/{reg}/auction/{item_id}/lots", self.mode());
        let map = self.recent_404.lock();
        map.get(&key)
            .map(|ts| ts.elapsed().as_secs_f64() <= max_age_sec)
            .unwrap_or(false)
    }

    pub async fn get_lots(
        &self,
        region: &str,
        item_id: &str,
        limit: usize,
        offset: usize,
        cancel: Option<&CancellationToken>,
    ) -> Result<Value, AppError> {
        let reg = region.trim().to_lowercase();
        let mut params = vec![
            ("limit".to_string(), limit.to_string()),
            ("sort".to_string(), "buyout_price".to_string()),
            ("order".to_string(), "asc".to_string()),
            ("additional".to_string(), "true".to_string()),
        ];
        if offset > 0 {
            params.push(("offset".to_string(), offset.to_string()));
        }
        self.request_json(
            &format!("/{reg}/auction/{item_id}/lots"),
            &params,
            cancel,
            Duration::from_secs(18),
            false,
            "",
            false,
            true,
            true,
            true,
        )
        .await
    }

    pub async fn get_history(
        &self,
        region: &str,
        item_id: &str,
        limit: usize,
        offset: usize,
        cancel: Option<&CancellationToken>,
    ) -> Result<Value, AppError> {
        let reg = region.trim().to_lowercase();
        let mut params = vec![
            ("limit".to_string(), limit.to_string()),
            ("additional".to_string(), "true".to_string()),
        ];
        if offset > 0 {
            params.push(("offset".to_string(), offset.to_string()));
        }
        let timeout = if offset >= 20000 {
            Duration::from_secs(25)
        } else {
            Duration::from_secs(18)
        };
        self.request_json(
            &format!("/{reg}/auction/{item_id}/history"),
            &params,
            cancel,
            timeout,
            false,
            "",
            false,
            true,
            false,
            true,
        )
        .await
    }

    pub async fn get_character_profile(
        &self,
        region: &str,
        character: &str,
        cancel: Option<&CancellationToken>,
    ) -> Result<Value, AppError> {
        let name = character.trim();
        if name.is_empty() {
            return Err(AppError::Api("Укажите никнейм игрока.".to_string()));
        }
        let reg = if region.trim().is_empty() {
            "ru".to_string()
        } else {
            region.trim().to_lowercase()
        };
        let encoded = urlencoding::encode(name);
        self.request_json(
            &format!("/{reg}/character/by-name/{encoded}/profile"),
            &[],
            cancel,
            Duration::from_secs(18),
            true,
            &format!("Игрок «{name}» не найден в регионе {}.", reg.to_uppercase()),
            true,
            false,
            false,
            true,
        )
        .await
    }

    pub async fn get_clan_info(
        &self,
        region: &str,
        clan_id: &str,
        cancel: Option<&CancellationToken>,
    ) -> Result<Value, AppError> {
        let cid = clan_id.trim();
        if cid.is_empty() {
            return Err(AppError::Api("Не указан идентификатор клана.".to_string()));
        }
        let reg = if region.trim().is_empty() {
            "ru".to_string()
        } else {
            region.trim().to_lowercase()
        };
        let encoded = urlencoding::encode(cid);
        self.request_json(
            &format!("/{reg}/clan/{encoded}/info"),
            &[],
            cancel,
            Duration::from_secs(18),
            true,
            &format!("Клан «{cid}» не найден в регионе {}.", reg.to_uppercase()),
            false,
            false,
            false,
            true,
        )
        .await
    }

    pub async fn get_clan_members(
        &self,
        region: &str,
        clan_id: &str,
        cancel: Option<&CancellationToken>,
    ) -> Result<Value, AppError> {
        let cid = clan_id.trim();
        if cid.is_empty() {
            return Err(AppError::Api("Не указан идентификатор клана.".to_string()));
        }
        let reg = if region.trim().is_empty() {
            "ru".to_string()
        } else {
            region.trim().to_lowercase()
        };
        let encoded = urlencoding::encode(cid);
        self.request_json(
            &format!("/{reg}/clan/{encoded}/members"),
            &[],
            cancel,
            Duration::from_secs(18),
            true,
            &format!("Состав клана «{cid}» не найден в регионе {}.", reg.to_uppercase()),
            false,
            false,
            false,
            false,
        )
        .await
    }

    pub async fn test_connection(&self, region: &str) -> TestConnectionResult {
        match self.get_lots(region, "40vn", 2, 0, None).await {
            Ok(data) => {
                let total = data
                    .get("total")
                    .and_then(Value::as_i64)
                    .unwrap_or_else(|| {
                        data.get("lots")
                            .and_then(Value::as_array)
                            .map(|a| a.len() as i64)
                            .unwrap_or(0)
                    });
                let mode_label = if self.mode() == "demo" {
                    "Demo API"
                } else {
                    "Prod API"
                };
                TestConnectionResult {
                    ok: true,
                    message: format!(
                        "{mode_label} ({}): OK, тестовый запрос вернул {total} лотов.",
                        region.trim().to_uppercase()
                    ),
                }
            }
            Err(err) => TestConnectionResult {
                ok: false,
                message: err.to_string(),
            },
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn test_rate_limiter_429_halves_rps_and_success_ramps() {
        let lim = AdaptiveRateLimiter::new(6.0, 6.6, 1.0, 2);
        lim.on_rate_limit(Some(0.05));
        assert!((lim.target_rps() - 3.0).abs() < 1e-6);
        assert!(lim.cooldown_remaining() > 0.0);

        for _ in 0..4 {
            lim.on_success();
        }
        assert!((lim.target_rps() - 3.66).abs() < 1e-3);
    }

    #[tokio::test]
    async fn test_rate_limiter_header_cap() {
        let lim = AdaptiveRateLimiter::new(6.5, 6.66, 1.0, 10);
        let now = unix_now_sec();
        let reset_ms = ((now + 20.0) * 1000.0) as i64;
        lim.on_headers(Some(40), Some(reset_ms), Some(400), Some(now));
        let cap = lim.header_cap_rps().expect("expected header cap");
        assert!(cap < 3.0 && cap >= 1.0, "unexpected cap: {cap}");
    }

    #[tokio::test]
    async fn test_rate_limiter_probe_token_after_cooldown() {
        let lim = AdaptiveRateLimiter::new(2.0, 4.0, 1.0, 4);
        lim.on_rate_limit(Some(0.05));
        tokio::time::sleep(Duration::from_millis(65)).await;
        let t0 = Instant::now();
        lim.acquire(None).await;
        assert!(t0.elapsed() < Duration::from_millis(50));
    }
}
