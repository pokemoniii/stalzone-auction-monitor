"""Thread-safe HTTP Keep-Alive client and token-bucket rate limiter for STALZONE API."""

from collections import deque
from email.utils import parsedate_to_datetime
import threading
import time
from urllib.parse import quote
import requests
from requests.adapters import HTTPAdapter


DEMO_BASE_URL = "https://dapi.stalzone.com"
PROD_BASE_URL = "https://eapi.stalzone.net"
OAUTH_TOKEN_URL = "https://exbo.net/oauth/token"

# Official public Demo App Access Token from https://eapi.stalzone.net/overview.html
DEMO_APP_TOKEN = (
    "eyJ0eXAiOiJKV1QiLCJhbGciOiJSUzI1NiJ9."
    "eyJhdWQiOiIxIiwibmJmIjoxNjczNzk3ODM4LCJleHAiOjQ4MjczOTc4MzgsImlhdCI6MTY3Mzc5NzgzOCwianRpIjoi"
    "YXhwbzAzenJwZWxkMHY5dDgzdzc1N2x6ajl1MmdyeHVodXVlb2xsZ3M2dml1YjVva3NwZTJ3eGFrdjJ1eWZxaDU5ZDE2"
    "ZTNlN2FqdW16Z3gifQ."
    "ZNSsvwAX72xT5BzLqqYABuH2FGbOlfiXMK5aYO1H5llG51ZjcPvOYBDRR4HUoPZVLFY8jyFUsEXNM7SYz8qL9ePmLj"
    "Jl6pib8FEtqVPmf9ldXvKkbaaaSp4KkJzsIEMY_Z5PejB2Vr-q-cL13KPgnLGUaSW-2X_sHPN7VZJNMjRgjw4mPiRZ"
    "Te4CEpQq0BEcPrG6OLtU5qlZ6mLDJBjN2xtK0DI6xgmYriw_5qW1mj1nqF_ewtUiQ1KTVhDgXnaNUdkGsggAGqyicTe"
    "i0td6DTKtnl3noD5VkipWn_CwSqb2Mhm16I9BPfX_d5ARzWrnrwPRUf6PA_7LipNU6KkkW0mhZfmwEPTm_sXPus0mHP"
    "ENoVZArdFT3L5sOYBcpqwvVIEtxRUTdcsKp-y-gSzao5muoyPVoCc2LEeHEWx0cIi9spsZ46SPRQpN4baVFp7y5rp5"
    "pjRsBKHQYUJ0lTmh1_vyfzOzbtNN2v6W_5w9JTLrN1U6fhmifvKHppFSEqD6DameL1TC59kpIdufRkEU9HE4O-ErEf1"
    "GuJFRx-Dew6XDvb_ExhvEqcw31yNvKzpVqLYJfLazqn6tUbVuAiPwpy6rP9tYO2taT1vj5TGn_vxwDu9zoLWe796tFM"
    "PS-kmbCglxB5C9L4EbpfWNbWxYjUkTvjT2Ml9OnrB0UbYo1jI"
)

SPEED_PRESETS = {
    "careful": {"label": "Осторожно", "workers": 10, "burst": 8, "initial_rps": 3.8, "max_rps": 4.8},
    "fast": {"label": "Быстро", "workers": 18, "burst": 16, "initial_rps": 6.0, "max_rps": 6.4},
    "auto_max": {"label": "Авто-макс", "workers": 24, "burst": 24, "initial_rps": 6.5, "max_rps": 6.65},
}


class ApiError(Exception):
    """Generic STALZONE API error."""


class ApiAuthError(ApiError):
    """Authentication / missing credentials error."""


class ApiNotFoundError(ApiError):
    """Resource (player / clan) not found (HTTP 404)."""


class ApiPrivateProfileError(ApiError):
    """Player profile is hidden by privacy settings."""


class ApiRateLimitError(ApiError):
    """API rate limit exceeded (HTTP 429)."""


class AdaptiveRateLimiter:
    """Thread-safe token-bucket pacer with header-aware cooldown and 429 backoff."""

    def __init__(
        self,
        initial_rps: float = 6.3,
        max_rps: float = 6.6,
        min_rps: float = 1.0,
        burst: int = 40,
    ) -> None:
        self._lock = threading.Lock()
        self.min_rps = min_rps
        self.max_rps = max(min_rps, max_rps)
        self.target_rps = min(self.max_rps, max(min_rps, initial_rps))
        self.burst = max(1.0, float(burst))
        self.tokens = self.burst
        self._last_refill = time.monotonic()
        self._cooldown_until = 0.0
        self._success_streak = 0
        self._req_timestamps: deque[float] = deque()
        self._header_cap_rps: float | None = None
        self._first_req_ts: float | None = None
        self._latest_reset_ms: int | None = None
        self.last_remaining: int | None = None
        self.last_limit: int | None = None

    def set_limits(self, initial_rps: float, max_rps: float, burst: int = 40) -> None:
        with self._lock:
            self.max_rps = max(self.min_rps, max_rps)
            self.target_rps = min(self.max_rps, max(self.min_rps, initial_rps))
            self.burst = max(1.0, float(burst))
            self.tokens = min(self.tokens, self.burst)
            self._header_cap_rps = None
            self._latest_reset_ms = None

    def acquire(self, stop_event: threading.Event | None = None) -> None:
        while True:
            if stop_event is not None and stop_event.is_set():
                return
            with self._lock:
                now = time.monotonic()
                if now < self._cooldown_until:
                    self._last_refill = now
                    wait_sec = self._cooldown_until - now
                else:
                    if self._cooldown_until > 0.0:
                        self._cooldown_until = 0.0
                        self._header_cap_rps = None
                    eff_rps = (
                        self.target_rps
                        if self._header_cap_rps is None
                        else min(self.target_rps, self._header_cap_rps)
                    )
                    eff_burst = (
                        self.burst
                        if self._header_cap_rps is None
                        else min(self.burst, max(1.0, eff_rps))
                    )
                    elapsed = max(0.0, now - self._last_refill)
                    self._last_refill = now
                    self.tokens = min(eff_burst, self.tokens + elapsed * eff_rps)
                    if self.tokens >= 1.0:
                        self.tokens -= 1.0
                        self._req_timestamps.append(now)
                        if self._first_req_ts is None:
                            self._first_req_ts = now
                        cutoff = now - 5.0
                        while self._req_timestamps and self._req_timestamps[0] < cutoff:
                            self._req_timestamps.popleft()
                        return
                    wait_sec = (1.0 - self.tokens) / eff_rps

            wait_sec = max(0.008, min(wait_sec, 0.4))
            if stop_event is not None:
                if stop_event.wait(wait_sec):
                    return
            else:
                time.sleep(wait_sec)

    def on_success(self) -> None:
        with self._lock:
            self._success_streak += 1
            if self._success_streak >= 4:
                self._success_streak = 0
                self.target_rps = min(self.max_rps, self.target_rps * 1.18)

    def on_rate_limit(self, retry_after: float | None = None) -> None:
        with self._lock:
            now = time.monotonic()
            already_cooling = now < self._cooldown_until
            self._success_streak = 0
            self.tokens = 0.0
            if not already_cooling:
                self.target_rps = max(self.min_rps, self.target_rps * 0.5)
            delay = max(1.0, min(65.0, float(retry_after))) if retry_after else 1.5
            self._cooldown_until = max(self._cooldown_until, now + delay)

    def on_headers(
        self,
        remaining: int | None,
        reset_ms: int | None,
        limit: int | None = None,
        server_time: float | None = None,
    ) -> None:
        with self._lock:
            if reset_ms is not None:
                if self._latest_reset_ms is not None and reset_ms < self._latest_reset_ms - 1000:
                    return
                if self._latest_reset_ms is None or reset_ms > self._latest_reset_ms + 1000:
                    self._latest_reset_ms = reset_ms
                    self._header_cap_rps = None
                    self._cooldown_until = 0.0

            prev_rem = self.last_remaining
            if remaining is not None:
                self.last_remaining = remaining
            if limit is not None:
                self.last_limit = limit

            if prev_rem is not None and remaining is not None and remaining > prev_rem + 20:
                self._header_cap_rps = None
                self._cooldown_until = 0.0

            time_to_reset: float | None = None
            if reset_ms is not None:
                now_ref = server_time if server_time is not None else time.time()
                dt = (reset_ms / 1000.0) - now_ref
                if 0.0 < dt <= 120.0:
                    time_to_reset = dt

            if remaining is not None:
                if remaining <= 10:
                    delay = max(0.5, min(65.0, time_to_reset)) if time_to_reset is not None else 2.0
                    self._cooldown_until = max(self._cooldown_until, time.monotonic() + delay)
                    self.tokens = 0.0
                elif time_to_reset is not None and time_to_reset > 0.5:
                    eff_limit = limit or self.last_limit or 400
                    if remaining <= max(30, int(eff_limit * 0.20)):
                        safe_rem = max(1.0, float(remaining - 6))
                        self._header_cap_rps = max(self.min_rps, min(self.max_rps, safe_rem / time_to_reset))
                    else:
                        self._header_cap_rps = None

    @property
    def cooldown_remaining(self) -> float:
        with self._lock:
            return max(0.0, self._cooldown_until - time.monotonic())

    @property
    def current_rps(self) -> float:
        with self._lock:
            now = time.monotonic()
            cutoff = now - 5.0
            while self._req_timestamps and self._req_timestamps[0] < cutoff:
                self._req_timestamps.popleft()
            if not self._req_timestamps:
                self._first_req_ts = None
                return 0.0
            first_ts = self._first_req_ts if self._first_req_ts is not None else self._req_timestamps[0]
            denom = min(5.0, max(1.0, now - first_ts))
            return len(self._req_timestamps) / denom


class StalzoneApiClient:
    """Thread-safe STALZONE API client with Keep-Alive connection pooling."""

    def __init__(
        self,
        mode: str = "demo",
        client_id: str = "",
        client_secret: str = "",
        bearer_token: str = "",
        speed: str = "auto_max",
    ) -> None:
        self._auth_lock = threading.Lock()
        self.mode = mode
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()
        self.manual_bearer = bearer_token.strip()
        self._cached_token = ""
        self._token_expires_at = 0.0

        preset = SPEED_PRESETS.get(speed, SPEED_PRESETS["auto_max"])
        self.limiter = AdaptiveRateLimiter(
            initial_rps=preset["initial_rps"],
            max_rps=preset["max_rps"],
            burst=preset["burst"],
        )

        self._custom_session: requests.Session | None = None
        self._thread_local = threading.local()
        self._sessions_lock = threading.Lock()
        self._all_sessions: list[requests.Session] = []

    def _get_session(self) -> requests.Session:
        if self._custom_session is not None:
            return self._custom_session
        sess = getattr(self._thread_local, "session", None)
        if sess is None:
            sess = requests.Session()
            adapter = HTTPAdapter(pool_connections=8, pool_maxsize=16)
            sess.mount("https://", adapter)
            sess.mount("http://", adapter)
            self._thread_local.session = sess
            with self._sessions_lock:
                self._all_sessions.append(sess)
        return sess

    @property
    def session(self) -> requests.Session:
        return self._get_session()

    @session.setter
    def session(self, value: requests.Session) -> None:
        self._custom_session = value

    def close(self) -> None:
        with self._sessions_lock:
            sessions = list(self._all_sessions)
            self._all_sessions.clear()
        for sess in sessions:
            try:
                sess.close()
            except Exception:
                pass
        if self._custom_session is not None:
            try:
                self._custom_session.close()
            except Exception:
                pass

    @property
    def base_url(self) -> str:
        return DEMO_BASE_URL if self.mode == "demo" else PROD_BASE_URL

    def configure(
        self,
        mode: str,
        client_id: str = "",
        client_secret: str = "",
        bearer_token: str = "",
        speed: str = "auto_max",
    ) -> None:
        with self._auth_lock:
            changed = (
                mode != self.mode
                or client_id.strip() != self.client_id
                or client_secret.strip() != self.client_secret
                or bearer_token.strip() != self.manual_bearer
            )
            self.mode = mode
            self.client_id = client_id.strip()
            self.client_secret = client_secret.strip()
            self.manual_bearer = bearer_token.strip()
            if changed:
                self._cached_token = ""
                self._token_expires_at = 0.0

        preset = SPEED_PRESETS.get(speed, SPEED_PRESETS["auto_max"])
        self.limiter.set_limits(preset["initial_rps"], preset["max_rps"], preset["burst"])

    def _get_token(self) -> str:
        with self._auth_lock:
            if self.mode == "demo":
                return DEMO_APP_TOKEN
            if self.manual_bearer:
                return self.manual_bearer
            now = time.time()
            if self._cached_token and now < self._token_expires_at:
                return self._cached_token
            if not self.client_id or not self.client_secret:
                raise ApiAuthError(
                    "Не заданы Client ID / Client Secret (или Bearer Token) для Prod API."
                )

            try:
                resp = self._get_session().post(
                    OAUTH_TOKEN_URL,
                    data={
                        "grant_type": "client_credentials",
                        "client_id": self.client_id,
                        "client_secret": self.client_secret,
                        "scope": "",
                    },
                    timeout=12,
                )
                if resp.status_code in (400, 401, 403):
                    raise ApiAuthError(f"Ошибка авторизации OAuth ({resp.status_code}): {resp.text[:200]}")
                resp.raise_for_status()
                payload = resp.json()
            except ApiAuthError:
                raise
            except requests.RequestException as exc:
                raise ApiError(f"Сетевая ошибка OAuth: {exc}") from exc
            except ValueError as exc:
                raise ApiError(f"Некорректный ответ OAuth: {exc}") from exc
            token = payload.get("access_token", "")
            if not token:
                raise ApiAuthError("Сервер OAuth не вернул access_token.")
            expires_in = int(payload.get("expires_in", 3600))
            self._cached_token = token
            self._token_expires_at = now + max(60, expires_in - 60)
            return token

    def _request_json(
        self,
        path: str,
        params: dict | None = None,
        stop_event: threading.Event | None = None,
        timeout: float | tuple[float, float] = (4.0, 8.0),
        *,
        raise_on_404: bool = False,
        not_found_msg: str = "Ресурс не найден (404).",
        check_private_403: bool = False,
    ) -> dict:
        for attempt in range(3):
            if stop_event is not None and stop_event.is_set():
                return {}
            self.limiter.acquire(stop_event=stop_event)
            if stop_event is not None and stop_event.is_set():
                return {}

            try:
                token = self._get_token()
                url = f"{self.base_url}{path}"
                resp = self._get_session().get(
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                    params=params,
                    timeout=timeout,
                )
            except ApiAuthError:
                raise
            except (requests.RequestException, ApiError) as exc:
                if stop_event is not None and stop_event.is_set():
                    return {}
                if attempt < 2:
                    delay = 0.35 * (attempt + 1)
                    if stop_event is not None:
                        if stop_event.wait(delay):
                            return {}
                    else:
                        time.sleep(delay)
                    continue
                if isinstance(exc, ApiError):
                    raise
                raise ApiError(f"Сетевая ошибка API: {exc}") from exc

            rem_hdr = resp.headers.get("X-RateLimit-Remaining")
            lim_hdr = resp.headers.get("X-RateLimit-Limit")
            rst_hdr = resp.headers.get("X-RateLimit-Reset")
            date_hdr = resp.headers.get("Date")
            try:
                rem_val = int(rem_hdr) if rem_hdr is not None else None
            except ValueError:
                rem_val = None
            try:
                lim_val = int(lim_hdr) if lim_hdr is not None else None
            except ValueError:
                lim_val = None
            try:
                rst_val = int(rst_hdr) if rst_hdr is not None else None
            except ValueError:
                rst_val = None
            server_ts: float | None = None
            if date_hdr:
                try:
                    server_ts = parsedate_to_datetime(date_hdr).timestamp()
                except Exception:
                    server_ts = None
            self.limiter.on_headers(rem_val, rst_val, lim_val, server_time=server_ts)

            if resp.status_code == 200:
                try:
                    data = resp.json()
                except ValueError as exc:
                    if attempt < 2:
                        delay = 0.35 * (attempt + 1)
                        if stop_event is not None:
                            if stop_event.wait(delay):
                                return {}
                        else:
                            time.sleep(delay)
                        continue
                    raise ApiError(f"Некорректный JSON от API: {exc}") from exc
                self.limiter.on_success()
                return data

            if resp.status_code == 429:
                ra = resp.headers.get("Retry-After")
                try:
                    ra_val = float(ra) if ra else None
                except ValueError:
                    ra_val = None
                self.limiter.on_rate_limit(ra_val)
                if attempt < 2:
                    continue
                raise ApiRateLimitError("Превышен лимит запросов API (429 Too Many Requests).")

            if resp.status_code in (401, 403):
                body_low = (resp.text or "").lower()
                if (
                    resp.status_code == 403
                    and check_private_403
                    and any(tok in body_low for tok in ("private", "hidden", "privacy", "скрыт", "приват"))
                ):
                    self.limiter.on_success()
                    raise ApiPrivateProfileError("Профиль игрока скрыт настройками приватности.")
                with self._auth_lock:
                    if self._cached_token == token:
                        self._cached_token = ""
                        self._token_expires_at = 0.0
                    can_retry = attempt == 0 and self.mode == "prod" and not self.manual_bearer
                if can_retry:
                    continue
                if self.mode == "demo" and check_private_403:
                    raise ApiAuthError(
                        f"Нет доступа к профилю в Demo-режиме ({resp.status_code}). "
                        "Переключитесь на Prod API и укажите Client ID / Client Secret в ⚙ API."
                    )
                raise ApiAuthError(f"Ошибка доступа API ({resp.status_code}). Проверьте ключи.")

            if resp.status_code == 404:
                self.limiter.on_success()
                if raise_on_404:
                    raise ApiNotFoundError(not_found_msg)
                return {}

            if resp.status_code >= 500 and attempt < 2:
                delay = 0.5 * (attempt + 1)
                if stop_event is not None:
                    if stop_event.wait(delay):
                        return {}
                else:
                    time.sleep(delay)
                continue

            raise ApiError(f"HTTP {resp.status_code}: {resp.text[:180]}")

        return {}

    def get_lots(
        self,
        region: str,
        item_id: str,
        limit: int = 200,
        offset: int = 0,
        stop_event: threading.Event | None = None,
    ) -> dict:
        reg = region.strip().lower()
        params = {"limit": limit, "sort": "buyout_price", "order": "asc", "additional": "true"}
        if offset > 0:
            params["offset"] = offset
        return self._request_json(
            f"/{reg}/auction/{item_id}/lots",
            params=params,
            stop_event=stop_event,
        )

    def get_history(
        self,
        region: str,
        item_id: str,
        limit: int = 200,
        offset: int = 0,
        stop_event: threading.Event | None = None,
    ) -> dict:
        reg = region.strip().lower()
        params: dict = {"limit": limit, "additional": "true"}
        if offset > 0:
            params["offset"] = offset
        timeout: tuple[float, float] = (4.0, 18.0) if offset >= 20000 else (4.0, 8.0)
        return self._request_json(
            f"/{reg}/auction/{item_id}/history",
            params=params,
            stop_event=stop_event,
            timeout=timeout,
        )

    def get_character_profile(
        self,
        region: str,
        character: str,
        stop_event: threading.Event | None = None,
    ) -> dict:
        char_name = character.strip()
        if not char_name:
            raise ApiError("Укажите никнейм игрока.")
        reg = region.strip().lower() or "ru"
        encoded = quote(char_name, safe="")
        return self._request_json(
            f"/{reg}/character/by-name/{encoded}/profile",
            stop_event=stop_event,
            raise_on_404=True,
            not_found_msg=f"Игрок «{char_name}» не найден в регионе {reg.upper()}.",
            check_private_403=True,
        )

    def get_clan_info(
        self,
        region: str,
        clan_id: str,
        stop_event: threading.Event | None = None,
    ) -> dict:
        cid = clan_id.strip()
        if not cid:
            raise ApiError("Не указан идентификатор клана.")
        reg = region.strip().lower() or "ru"
        encoded = quote(cid, safe="")
        return self._request_json(
            f"/{reg}/clan/{encoded}/info",
            stop_event=stop_event,
            raise_on_404=True,
            not_found_msg=f"Клан «{cid}» не найден в регионе {reg.upper()}.",
        )

    def get_clan_members(
        self,
        region: str,
        clan_id: str,
        stop_event: threading.Event | None = None,
    ) -> list | dict:
        cid = clan_id.strip()
        if not cid:
            raise ApiError("Не указан идентификатор клана.")
        reg = region.strip().lower() or "ru"
        encoded = quote(cid, safe="")
        return self._request_json(
            f"/{reg}/clan/{encoded}/members",
            stop_event=stop_event,
            raise_on_404=True,
            not_found_msg=f"Состав клана «{cid}» не найден в регионе {reg.upper()}.",
        )

    def test_connection(self, region: str = "ru") -> tuple[bool, str]:
        try:
            data = self.get_lots(region, "40vn", limit=2)
            total = data.get("total", len(data.get("lots", [])))
            mode_label = "Demo API" if self.mode == "demo" else "Prod API"
            return True, f"{mode_label} ({region.upper()}): OK, тестовый запрос вернул {total} лотов."
        except Exception as exc:
            return False, str(exc)
