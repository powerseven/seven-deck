"""登录限流（decisions/0084）。

按 `规范化用户名 + 客户端 IP` 的双窗口令牌桶：5 次/分钟、15 次/小时。
每次**失败**消耗一个令牌，成功登录清空该键。判定顺序是「先查桶、再验密码」，
被限流时不跑 PBKDF2，避免把登录接口变成哈希 DoS 放大器。

进程内实现：当前部署是单 uvicorn 进程；重启清零。多 worker 需要外部存储，
本期明确不做（见 decisions/0084）。
"""

from __future__ import annotations

import threading
import time


class LoginLimiter:
    """双窗口令牌桶。时钟可注入，测试不用真等一分钟。"""

    def __init__(
        self,
        short_capacity: int = 5,
        short_period: float = 60.0,
        long_capacity: int = 15,
        long_period: float = 3600.0,
        clock=time.monotonic,
    ) -> None:
        self.short_capacity = short_capacity
        self.short_period = short_period
        self.long_capacity = long_capacity
        self.long_period = long_period
        self._clock = clock
        self._lock = threading.Lock()
        # key -> [short_tokens, short_last, long_tokens, long_last]
        self._buckets: dict[str, list[float]] = {}
        self._last_prune = 0.0

    def _new_bucket(self, now: float) -> list[float]:
        return [float(self.short_capacity), now, float(self.long_capacity), now]

    def _refill(self, bucket: list[float], now: float) -> None:
        elapsed = max(0.0, now - bucket[1])
        bucket[0] = min(
            float(self.short_capacity),
            bucket[0] + elapsed * (self.short_capacity / self.short_period),
        )
        bucket[1] = now
        elapsed = max(0.0, now - bucket[3])
        bucket[2] = min(
            float(self.long_capacity),
            bucket[2] + elapsed * (self.long_capacity / self.long_period),
        )
        bucket[3] = now

    def _prune(self, now: float) -> None:
        # 超过一个长窗口没动过的键可以丢掉；别让爆破者用无限用户名撑爆内存。
        if now - self._last_prune < self.long_period:
            return
        self._last_prune = now
        stale = [k for k, b in self._buckets.items() if now - b[3] > self.long_period]
        for key in stale:
            self._buckets.pop(key, None)

    def check(self, key: str) -> tuple[bool, int]:
        """返回 (是否放行, 建议 Retry-After 秒)。不消耗令牌。"""
        with self._lock:
            now = self._clock()
            self._prune(now)
            bucket = self._buckets.get(key)
            if bucket is None:
                return True, 0
            self._refill(bucket, now)
            if bucket[0] >= 1.0 and bucket[2] >= 1.0:
                return True, 0
            waits: list[float] = []
            if bucket[0] < 1.0:
                waits.append((1.0 - bucket[0]) * self.short_period / self.short_capacity)
            if bucket[2] < 1.0:
                waits.append((1.0 - bucket[2]) * self.long_period / self.long_capacity)
            return False, max(1, int(max(waits or [1.0]) + 0.999))

    def consume(self, key: str) -> None:
        with self._lock:
            now = self._clock()
            bucket = self._buckets.setdefault(key, self._new_bucket(now))
            self._refill(bucket, now)
            bucket[0] = max(0.0, bucket[0] - 1.0)
            bucket[2] = max(0.0, bucket[2] - 1.0)

    def reset(self, key: str) -> None:
        with self._lock:
            self._buckets.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._buckets.clear()
            self._last_prune = 0.0


def normalize_name(name: str) -> str:
    return (name or "").strip().casefold()[:64]


def login_key(name: str, ip: str) -> str:
    """键 = 规范化用户名 + 客户端 IP；空用户名也计数，防 `""` 绕过。"""
    return f"{normalize_name(name)}\x00{ip or 'unknown'}"


#: 进程内单例。密码错误时 consume，成功时 reset。
limiter = LoginLimiter()
