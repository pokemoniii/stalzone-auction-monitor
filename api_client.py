"""Thread-safe HTTP Keep-Alive client and token-bucket rate limiter for STALZONE API."""

from collections import deque
from email.utils import parsedate_to_datetime
import json
import queue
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
    "careful": {"label": "Осторожно", "workers": 12, "burst": 10, "initial_rps": 2.8, "max_rps": 4.0},
    "fast": {"label": "Быстро", "workers": 22, "burst": 16, "initial_rps": 5.5, "max_rps": 6.45},
    "auto_max": {"label": "Авто-макс", "workers": 28, "burst": 20, "initial_rps": 6.55, "max_rps": 6.66},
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
        self._cond = threading.Condition(self._lock)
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
        self._window_first_rem: int | None = None
        self._window_min_rem: int | None = None
        self._window_resp_count: int = 0
        self._units_per_req: float = 1.0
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
            self._window_first_rem = None
            self._window_min_rem = None
            self._window_resp_count = 0
            self._cond.notify_all()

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
                        # Grant 1 immediate probe token on cooldown expiry without accumulating burst
                        if self.tokens < 1.0:
                            self.tokens = 1.0
                            self._last_refill = now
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

                max_wait = 0.25 if now < self._cooldown_until else 0.12
                wait_sec = max(0.004, min(wait_sec, max_wait))
                if stop_event is None:
                    self._cond.wait(wait_sec)
                    continue

            if stop_event.wait(wait_sec):
                return

    def on_success(self) -> None:
        with self._lock:
            self._success_streak += 1
            if self._success_streak >= 4:
                self._success_streak = 0
                if self.target_rps < self.max_rps:
                    self.target_rps = min(self.max_rps, self.target_rps * 1.22)

    def on_rate_limit(self, retry_after: float | None = None) -> None:
        with self._lock:
            now = time.monotonic()
            already_cooling = now < self._cooldown_until
            self._success_streak = 0
            self.tokens = 0.0
            if not already_cooling:
                self.target_rps = max(self.min_rps, self.target_rps * 0.5)
            delay = max(0.05, min(65.0, float(retry_after))) if retry_after else 1.5
            self._cooldown_until = max(self._cooldown_until, now + delay)

    def on_headers(
        self,
        remaining: int | None,
        reset_ms: int | None,
        limit: int | None = None,
        server_time: float | None = None,
    ) -> None:
        with self._lock:
            window_reset = False
            if reset_ms is not None:
                if self._latest_reset_ms is not None and reset_ms < self._latest_reset_ms - 1000:
                    return
                if self._latest_reset_ms is None or reset_ms > self._latest_reset_ms + 1000:
                    if self._latest_reset_ms is not None:
                        window_reset = True
                    self._latest_reset_ms = reset_ms
                    self._header_cap_rps = None
                    self._cooldown_until = 0.0
                    self._window_first_rem = None
                    self._window_min_rem = None
                    self._window_resp_count = 0

            prev_rem = self.last_remaining
            if remaining is not None:
                if reset_ms is not None and not window_reset and prev_rem is not None:
                    self.last_remaining = min(prev_rem, remaining)
                else:
                    self.last_remaining = remaining
            if limit is not None:
                self.last_limit = limit

            if reset_ms is None and prev_rem is not None and remaining is not None and remaining > prev_rem + 20:
                window_reset = True
                self._header_cap_rps = None
                self._cooldown_until = 0.0
                self._window_first_rem = None
                self._window_min_rem = None
                self._window_resp_count = 0

            if remaining is not None:
                if self._window_first_rem is None:
                    self._window_first_rem = remaining
                    self._window_min_rem = remaining
                    self._window_resp_count = 1
                else:
                    self._window_resp_count += 1
                    if remaining > self._window_first_rem:
                        self._window_first_rem = remaining
                    if self._window_min_rem is None or remaining < self._window_min_rem:
                        self._window_min_rem = remaining
                    if self._window_resp_count >= 3 and self._window_min_rem is not None:
                        consumed = self._window_first_rem - self._window_min_rem
                        if consumed > 0:
                            est_cost = consumed / float(self._window_resp_count - 1)
                            if 1.7 <= est_cost <= 2.3:
                                self._units_per_req = 2.0
                            elif est_cost >= 1.4:
                                self._units_per_req = min(4.0, round(est_cost, 1))
                            else:
                                self._units_per_req = 1.0

            if window_reset:
                if self.target_rps < self.max_rps:
                    self.target_rps = min(self.max_rps, (self.target_rps + self.max_rps) * 0.5)
                self.tokens = min(self.burst, max(self.tokens, min(4.0, self.target_rps)))
                self._last_refill = time.monotonic()
                self._cond.notify_all()

            time_to_reset: float | None = None
            if reset_ms is not None:
                now_ref = server_time if server_time is not None else time.time()
                dt = (reset_ms / 1000.0) - now_ref
                if 0.0 < dt <= 120.0:
                    time_to_reset = dt

            if remaining is not None:
                cost = max(1.0, self._units_per_req)
                stop_rem = max(10, int(round(6.0 * cost)))
                if remaining <= stop_rem:
                    delay = max(0.4, min(65.0, time_to_reset)) if time_to_reset is not None else 1.8
                    self._cooldown_until = max(self._cooldown_until, time.monotonic() + delay)
                    self.tokens = 0.0
                elif time_to_reset is not None and time_to_reset > 0.5:
                    eff_limit = limit or self.last_limit or 400
                    reserve_units = min(10, max(5, int(eff_limit * 0.025))) * cost
                    safe_rem_reqs = max(1.0, float(remaining - reserve_units) / cost)
                    sustainable_rps = safe_rem_reqs / time_to_reset
                    low_quota = remaining <= max(28, int(eff_limit * 0.25))
                    if low_quota or sustainable_rps < (self.target_rps * 0.92):
                        self._header_cap_rps = max(self.min_rps, min(self.max_rps, sustainable_rps))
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


class _InflightRequest:
    """Single-flight synchronization slot for coalescing simultaneous identical GET calls."""

    __slots__ = ("done", "result", "ok")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.result: dict | list | None = None
        self.ok = False


class StalzoneApiClient:
    """Thread-safe STALZONE API client with LIFO Keep-Alive session pool & in-flight dedup."""

    _SESSION_POOL_MAX = 64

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
        self._session_pool: queue.LifoQueue[requests.Session] = queue.LifoQueue(maxsize=self._SESSION_POOL_MAX)
        self._sessions_lock = threading.Lock()
        self._all_sessions: list[requests.Session] = []
        self._closed = False
        self._inflight_lock = threading.Lock()
        self._inflight: dict[tuple, _InflightRequest] = {}
        self.coalesced_requests: int = 0
        self._auth_hdr_token: str = ""
        self._auth_hdr_dict: dict[str, str] = {}
        self._clock_lock = threading.Lock()
        self._clock_offset_sec: float = 0.0
        self._clock_offset_mono: float = 0.0
        self._recent_404_lock = threading.Lock()
        self._recent_404: dict[tuple[str, str, str], float] = {}

    def _create_session(self) -> requests.Session:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=4, pool_maxsize=4)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        sess.headers.update(
            {
                "Accept": "application/json",
                "Accept-Encoding": "gzip, deflate",
                "Connection": "keep-alive",
            }
        )
        with self._sessions_lock:
            self._all_sessions.append(sess)
        return sess

    def _checkout_session(self) -> tuple[requests.Session, bool]:
        """Return (session, should_return_to_pool)."""
        if self._custom_session is not None:
            return self._custom_session, False
        try:
            return self._session_pool.get_nowait(), True
        except queue.Empty:
            return self._create_session(), True

    def _checkin_session(self, sess: requests.Session, pooled: bool) -> None:
        if not pooled:
            return
        if self._closed:
            try:
                sess.close()
            except Exception:
                pass
            return
        try:
            self._session_pool.put_nowait(sess)
        except queue.Full:
            with self._sessions_lock:
                try:
                    self._all_sessions.remove(sess)
                except ValueError:
                    pass
            try:
                sess.close()
            except Exception:
                pass

    def _get_session(self) -> requests.Session:
        if self._custom_session is not None:
            return self._custom_session
        try:
            sess = self._session_pool.get_nowait()
            # Keep it reusable by putting it right back for direct callers
            try:
                self._session_pool.put_nowait(sess)
            except queue.Full:
                pass
            return sess
        except queue.Empty:
            sess = self._create_session()
            try:
                self._session_pool.put_nowait(sess)
            except queue.Full:
                pass
            return sess

    @property
    def session(self) -> requests.Session:
        return self._get_session()

    @session.setter
    def session(self, value: requests.Session) -> None:
        self._custom_session = value

    def close(self) -> None:
        self._closed = True
        while True:
            try:
                self._session_pool.get_nowait()
            except queue.Empty:
                break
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

            sess, pooled = self._checkout_session()
            try:
                resp = sess.post(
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
            finally:
                self._checkin_session(sess, pooled)
            token = payload.get("access_token", "")
            if not token:
                raise ApiAuthError("Сервер OAuth не вернул access_token.")
            expires_in = int(payload.get("expires_in", 3600))
            self._cached_token = token
            self._token_expires_at = now + max(60, expires_in - 60)
            return token

    @staticmethod
    def _decode_json(resp: object) -> dict:
        content = getattr(resp, "content", None)
        if isinstance(content, (bytes, bytearray)) and content:
            return json.loads(content)
        return resp.json()  # type: ignore[attr-defined]

    def _request_json(
        self,
        path: str,
        params: dict | None = None,
        stop_event: threading.Event | None = None,
        timeout: float | tuple[float, float] = (5.0, 18.0),
        *,
        raise_on_404: bool = False,
        not_found_msg: str = "Ресурс не найден (404).",
        check_private_403: bool = False,
        dedup: bool = False,
        mark_404: bool = False,
        expect_dict: bool = True,
    ) -> dict:
        dedup_key: tuple | None = None
        slot: _InflightRequest | None = None
        is_leader = False
        if dedup:
            param_sig = tuple(sorted((str(k), str(v)) for k, v in params.items())) if params else ()
            dedup_key = (self.mode, path, param_sig)
            with self._inflight_lock:
                existing = self._inflight.get(dedup_key)
                if existing is None:
                    slot = _InflightRequest()
                    self._inflight[dedup_key] = slot
                    is_leader = True
                else:
                    slot = existing

            if not is_leader and slot is not None:
                while not slot.done.wait(0.05):
                    if stop_event is not None and stop_event.is_set():
                        return {}
                if slot.ok and slot.result is not None:
                    with self._inflight_lock:
                        self.coalesced_requests += 1
                    return dict(slot.result) if isinstance(slot.result, dict) else slot.result
                # Leader failed or was cancelled; fall through without dedup slot
                dedup_key = None
                slot = None

        try:
            result = self._execute_request_json(
                path,
                params=params,
                stop_event=stop_event,
                timeout=timeout,
                raise_on_404=raise_on_404,
                not_found_msg=not_found_msg,
                check_private_403=check_private_403,
                mark_404=mark_404,
                expect_dict=expect_dict,
            )
            if is_leader and slot is not None and not (stop_event is not None and stop_event.is_set()):
                slot.result = result
                slot.ok = True
            return result
        finally:
            if is_leader and slot is not None and dedup_key is not None:
                with self._inflight_lock:
                    if self._inflight.get(dedup_key) is slot:
                        del self._inflight[dedup_key]
                slot.done.set()

    def _execute_request_json(
        self,
        path: str,
        params: dict | None = None,
        stop_event: threading.Event | None = None,
        timeout: float | tuple[float, float] = (5.0, 18.0),
        *,
        raise_on_404: bool = False,
        not_found_msg: str = "Ресурс не найден (404).",
        check_private_403: bool = False,
        mark_404: bool = False,
        expect_dict: bool = True,
    ) -> dict:
        for attempt in range(3):
            if stop_event is not None and stop_event.is_set():
                return {}
            self.limiter.acquire(stop_event=stop_event)
            if stop_event is not None and stop_event.is_set():
                return {}

            sess, pooled = self._checkout_session()
            try:
                token = self._get_token()
                with self._auth_lock:
                    if token != self._auth_hdr_token:
                        self._auth_hdr_dict = {"Authorization": f"Bearer {token}"}
                        self._auth_hdr_token = token
                    req_headers = self._auth_hdr_dict
                url = f"{self.base_url}{path}"
                resp = sess.get(
                    url,
                    headers=req_headers,
                    params=params,
                    timeout=timeout,
                )
            except ApiAuthError:
                raise
            except (requests.RequestException, ApiError) as exc:
                if stop_event is not None and stop_event.is_set():
                    return {}
                if attempt < 2:
                    delay = 0.25 * (attempt + 1)
                    if stop_event is not None:
                        if stop_event.wait(delay):
                            return {}
                    else:
                        time.sleep(delay)
                    continue
                if isinstance(exc, ApiError):
                    raise
                raise ApiError(f"Сетевая ошибка API: {exc}") from exc
            finally:
                self._checkin_session(sess, pooled)

            hdrs = resp.headers
            rem_hdr = hdrs.get("X-RateLimit-Remaining")
            lim_hdr = hdrs.get("X-RateLimit-Limit")
            rst_hdr = hdrs.get("X-RateLimit-Reset")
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
            if rst_val is not None and rem_val is not None:
                now_mono = time.monotonic()
                eff_lim = lim_val or self.limiter.last_limit or 400
                with self._clock_lock:
                    last_offset_mono = self._clock_offset_mono
                    last_offset_sec = self._clock_offset_sec
                need_date = (
                    last_offset_mono == 0.0
                    or (now_mono - last_offset_mono) >= 15.0
                    or rem_val <= max(35, int(eff_lim * 0.25))
                )
                if need_date:
                    date_hdr = hdrs.get("Date")
                    if date_hdr:
                        try:
                            parsed_srv = parsedate_to_datetime(date_hdr).timestamp()
                            new_offset = parsed_srv - time.time()
                            with self._clock_lock:
                                self._clock_offset_sec = new_offset
                                self._clock_offset_mono = now_mono
                                last_offset_sec = new_offset
                                last_offset_mono = now_mono
                            server_ts = parsed_srv
                        except Exception:
                            server_ts = None
                if server_ts is None and last_offset_mono > 0.0:
                    server_ts = time.time() + last_offset_sec
            if rem_val is not None or rst_val is not None or lim_val is not None:
                self.limiter.on_headers(rem_val, rst_val, lim_val, server_time=server_ts)

            if resp.status_code == 200:
                try:
                    data = self._decode_json(resp)
                except ValueError as exc:
                    if attempt < 2:
                        delay = 0.25 * (attempt + 1)
                        if stop_event is not None:
                            if stop_event.wait(delay):
                                return {}
                        else:
                            time.sleep(delay)
                        continue
                    raise ApiError(f"Некорректный JSON от API: {exc}") from exc
                if expect_dict and not isinstance(data, dict):
                    raise ApiError(f"Некорректный формат ответа API (ожидался dict, получено {type(data).__name__}).")
                self.limiter.on_success()
                return data

            if resp.status_code == 429:
                ra = hdrs.get("Retry-After")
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
                if resp.status_code == 401:
                    with self._auth_lock:
                        if self._cached_token == token:
                            self._cached_token = ""
                            self._token_expires_at = 0.0
                        can_retry = attempt == 0 and self.mode == "prod" and not self.manual_bearer
                else:
                    can_retry = False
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
                if mark_404:
                    now_m = time.monotonic()
                    with self._recent_404_lock:
                        self._recent_404[(self.mode, path, "")] = now_m
                        if len(self._recent_404) > 512:
                            cutoff = now_m - 30.0
                            self._recent_404 = {k: v for k, v in self._recent_404.items() if v >= cutoff}
                return {}

            if resp.status_code >= 500 and attempt < 2:
                delay = 0.4 * (attempt + 1)
                if stop_event is not None:
                    if stop_event.wait(delay):
                        return {}
                else:
                    time.sleep(delay)
                continue

            raise ApiError(f"HTTP {resp.status_code}: {resp.text[:180]}")

        return {}

    def was_recent_404(self, region: str, item_id: str, max_age_sec: float = 15.0) -> bool:
        """Return True if a get_lots() call for this item returned HTTP 404 very recently."""
        reg = region.strip().lower()
        key = (self.mode, f"/{reg}/auction/{item_id}/lots", "")
        with self._recent_404_lock:
            ts = self._recent_404.get(key)
        if ts is None:
            return False
        return (time.monotonic() - ts) <= max_age_sec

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
            dedup=True,
            mark_404=True,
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
        timeout: tuple[float, float] = (5.0, 25.0) if offset >= 20000 else (5.0, 18.0)
        return self._request_json(
            f"/{reg}/auction/{item_id}/history",
            params=params,
            stop_event=stop_event,
            timeout=timeout,
            dedup=True,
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
            expect_dict=False,
        )

    def test_connection(self, region: str = "ru") -> tuple[bool, str]:
        try:
            data = self.get_lots(region, "40vn", limit=2)
            total = data.get("total", len(data.get("lots", [])))
            mode_label = "Demo API" if self.mode == "demo" else "Prod API"
            return True, f"{mode_label} ({region.upper()}): OK, тестовый запрос вернул {total} лотов."
        except Exception as exc:
            return False, str(exc)
