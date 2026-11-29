"""联网传输底座：限流、重试、UA（零第三方依赖，fetch 可注入测试回放）。

4A 实测（评估报告 §3.25，已归档 work/archive/Agent交接.md）：MusicBrainz
1 req/s 下 503 频发，sleep 3s 重试 1-2 次即过；UA 沿用 spike 声明。
测试用假 fetch 不打真网。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

DEFAULT_UA = "MusicOrganizerPhase4ASpike/0.1 (local read-only evaluation)"
RETRY_SLEEP = 3.0          # HANDOFF 指定：busy 时 sleep 3s
RATE_INTERVAL = 1.1        # 全程限流 ≥1 req/s（含余量）


class TransportError(Exception):
    """重试耗尽仍失败（持续 5xx / 网络错误 / 非 JSON 响应）。"""


class OnlineDisabled(Exception):
    """网关被禁用或处于一键离线模式：不发任何请求。"""


class RateLimiter:
    """两次请求之间强制最小间隔（秒）；时钟与睡眠可注入。"""

    def __init__(self, min_interval: float = RATE_INTERVAL) -> None:
        self.min_interval = min_interval
        self.clock = time.monotonic
        self.sleep = time.sleep
        self._last = 0.0

    def wait(self) -> None:
        remain = self.min_interval - (self.clock() - self._last)
        if remain > 0:
            self.sleep(remain)
        self._last = self.clock()


class Transport:
    """JSON HTTP 传输：限流 + 5xx/网络错误重试；4xx 立即失败不重试。"""

    def __init__(self, *, ua: str = DEFAULT_UA, proxy: str = "",
                 limiter: RateLimiter | None = None, retry: int = 4,
                 retry_sleep: float = RETRY_SLEEP, sleep=time.sleep,
                 fetch=None, timeout: float = 30.0) -> None:
        self.ua = ua
        self.proxy = (proxy or "").strip()
        self.limiter = limiter or RateLimiter()
        self.retry = retry
        self.retry_sleep = retry_sleep
        self.sleep = sleep
        self.timeout = timeout
        self._fetch = fetch or self._urllib_fetch
        self._opener = None
        if self.proxy:
            handler = urllib.request.ProxyHandler({"http": self.proxy, "https": self.proxy})
            self._opener = urllib.request.build_opener(handler)

    def _urllib_fetch(self, method: str, url: str, body: bytes | None,
                      headers: dict) -> tuple[int, bytes]:
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        opener = self._opener or urllib.request.build_opener()
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            # HTTPError 也是完整响应：交上层按状态码统一决策（5xx 重试、4xx 立即失败）
            return exc.code, exc.read()

    def request_json(self, method: str, url: str, body: dict | None = None,
                     headers: dict | None = None):
        payload = None
        send = {"User-Agent": self.ua, "Accept": "application/json"}
        if headers:
            send.update(headers)
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            send.setdefault("Content-Type", "application/json")
        for attempt in range(self.retry + 1):
            self.limiter.wait()
            try:
                status, raw = self._fetch(method, url, payload, send)
            except Exception as exc:  # noqa: BLE001 - 网络抖动按 5xx 语义重试
                if attempt < self.retry:
                    self.sleep(self.retry_sleep)
                    continue
                raise TransportError(f"{url}：{exc}") from exc
            if status in (500, 502, 503, 504):
                if attempt < self.retry:
                    self.sleep(self.retry_sleep)
                    continue
                raise TransportError(f"{url}：HTTP {status}")
            if status != 200:
                raise TransportError(f"{url}：HTTP {status}")
            try:
                return json.loads(raw.decode("utf-8"))
            except ValueError as exc:
                raise TransportError(f"{url}：响应不是 JSON") from exc
        raise TransportError(f"{url}：重试耗尽")  # pragma: no cover - 循环内必 raise
