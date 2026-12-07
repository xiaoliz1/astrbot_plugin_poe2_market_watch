"""Adaptive rate limiter for Path of Exile 2 official Trade2 API.

GGG's Trade2 endpoints enforce multi-window IP and account rate limits
(e.g., ``5:10:60,15:60:300,30:300:1800,600:21600:3600``). Exceeding any
window triggers a long penalty ban. This limiter tracks every policy
window reported by response headers and paces requests safely beneath
the thresholds so dozens of monitored accounts can be polled continuously
without triggering 429 bans.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Mapping

LOGGER = logging.getLogger("astrbot_plugin_poe2_market_watch.rate_limiter")


@dataclass
class RateRule:
    """Single GGG rate-limit window: ``max_hits:period_seconds:penalty_seconds``."""

    max_hits: int
    period: float
    penalty: float
    current_hits: int = 0
    active_penalty: float = 0.0
    updated_at: float = 0.0


@dataclass
class BucketPolicy:
    """Tracks rules for one policy (e.g. ``ip`` or ``account``) on a bucket."""

    rules: list[RateRule] = field(default_factory=list)
    timestamps: list[float] = field(default_factory=list)
    blocked_until: float = 0.0

    def prune(self, now: float) -> None:
        if not self.rules:
            self.timestamps.clear()
            return
        max_period = max(rule.period for rule in self.rules)
        cutoff = now - max_period - 2.0
        if self.timestamps and self.timestamps[0] < cutoff:
            self.timestamps = [ts for ts in self.timestamps if ts >= cutoff]


# Conservative defaults before the first server header arrives.
DEFAULT_BUCKET_RULES: dict[str, list[tuple[int, float, float]]] = {
    "search": [
        (5, 10.0, 60.0),
        (15, 60.0, 300.0),
        (30, 300.0, 1800.0),
        (600, 21600.0, 3600.0),
    ],
    "fetch": [
        (12, 4.0, 10.0),
        (16, 12.0, 300.0),
        (50, 300.0, 300.0),
        (1000, 21600.0, 1800.0),
    ],
    "live": [
        (2, 10.0, 60.0),
        (10, 60.0, 300.0),
    ],
}

# Minimum spacing between consecutive requests on the same bucket.
MIN_BUCKET_SPACING: dict[str, float] = {
    "search": 2.2,
    "fetch": 0.7,
    "live": 3.0,
}


def parse_rate_limit_header(raw: str | None) -> list[tuple[int, float, float]]:
    """Parse GGG ``X-Rate-Limit-*`` header such as ``5:10:60,15:60:300``."""
    if not raw:
        return []
    parsed: list[tuple[int, float, float]] = []
    for part in str(raw).split(","):
        segments = [seg.strip() for seg in part.strip().split(":")]
        if len(segments) != 3:
            continue
        try:
            hits = int(segments[0])
            period = float(segments[1])
            penalty = float(segments[2])
        except ValueError:
            continue
        if hits > 0 and period > 0:
            parsed.append((hits, period, max(0.0, penalty)))
    return parsed


class TradeRateLimiter:
    """Async multi-bucket, multi-policy rate limiter honoring GGG headers."""

    def __init__(self, safety_margin_seconds: float = 1.2) -> None:
        self._safety_margin = max(0.2, float(safety_margin_seconds))
        self._locks: dict[str, asyncio.Lock] = {}
        self._policies: dict[str, dict[str, BucketPolicy]] = {}
        self._last_request_at: dict[str, float] = {}

    def _get_lock(self, bucket: str) -> asyncio.Lock:
        lock = self._locks.get(bucket)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[bucket] = lock
        return lock

    def _get_bucket_policies(self, bucket: str) -> dict[str, BucketPolicy]:
        policies = self._policies.get(bucket)
        if policies is None:
            default_rules = [
                RateRule(max_hits=h, period=p, penalty=pen)
                for h, p, pen in DEFAULT_BUCKET_RULES.get(bucket, [(4, 10.0, 60.0)])
            ]
            policies = {"ip": BucketPolicy(rules=default_rules)}
            self._policies[bucket] = policies
        return policies

    @staticmethod
    def _effective_limit(rule: RateRule) -> int:
        """Reserve headroom so we never hit the exact penalty boundary."""
        if rule.max_hits >= 100:
            return max(1, rule.max_hits - 5)
        if rule.max_hits >= 20:
            return max(1, rule.max_hits - 2)
        if rule.max_hits >= 3:
            return rule.max_hits - 1
        return 1

    def compute_wait_seconds(self, bucket: str, now: float | None = None) -> float:
        """Compute how long we must wait before issuing a request in ``bucket``."""
        now = time.monotonic() if now is None else now
        wait = 0.0

        min_spacing = MIN_BUCKET_SPACING.get(bucket, 1.0)
        last_at = self._last_request_at.get(bucket, 0.0)
        if last_at > 0:
            spacing_wait = (last_at + min_spacing) - now
            if spacing_wait > wait:
                wait = spacing_wait

        for policy in self._get_bucket_policies(bucket).values():
            policy.prune(now)
            if policy.blocked_until > now:
                wait = max(wait, policy.blocked_until - now)

            for rule in policy.rules:
                limit = self._effective_limit(rule)
                window_start = now - rule.period
                in_window = [ts for ts in policy.timestamps if ts > window_start]
                local_count = len(in_window)

                # Trust server-reported hit count if it is recent and higher.
                server_count = 0
                if rule.updated_at > window_start:
                    server_count = rule.current_hits
                effective_count = max(local_count, server_count)

                if effective_count >= limit:
                    if in_window:
                        oldest = in_window[0]
                        release_at = oldest + rule.period + self._safety_margin
                    else:
                        # Server reported high usage from outside our local window.
                        release_at = rule.updated_at + min(rule.period, 15.0) + self._safety_margin
                    wait = max(wait, release_at - now)

        return max(0.0, wait)

    async def acquire(self, bucket: str) -> float:
        """Wait until a request slot is safely available and record the hit."""
        lock = self._get_lock(bucket)
        total_waited = 0.0
        async with lock:
            while True:
                now = time.monotonic()
                wait = self.compute_wait_seconds(bucket, now)
                if wait <= 0.01:
                    stamp = time.monotonic()
                    self._last_request_at[bucket] = stamp
                    for policy in self._get_bucket_policies(bucket).values():
                        policy.timestamps.append(stamp)
                        policy.prune(stamp)
                    return total_waited
                if wait >= 5.0:
                    LOGGER.debug(
                        "限流保护：%s 通道等待 %.1f 秒后再发起请求",
                        bucket,
                        wait,
                    )
                await asyncio.sleep(wait)
                total_waited += wait

    def update_from_headers(
        self,
        bucket: str,
        headers: Mapping[str, str],
        status_code: int = 200,
        now: float | None = None,
    ) -> float:
        """Update rate-limit rules and state from an HTTP response.

        Returns any explicit backoff/retry delay in seconds (0 if none).
        """
        now = time.monotonic() if now is None else now
        lower_headers = {str(k).lower(): str(v) for k, v in headers.items()}
        policies = self._get_bucket_policies(bucket)
        backoff = 0.0

        # Identify which policies GGG reported (e.g., "ip,account" or direct headers).
        rule_names_raw = lower_headers.get("x-rate-limit-rules", "")
        rule_names = [
            name.strip().lower()
            for name in rule_names_raw.split(",")
            if name.strip()
        ]
        for candidate in ("ip", "account", "client"):
            if f"x-rate-limit-{candidate}" in lower_headers and candidate not in rule_names:
                rule_names.append(candidate)

        for name in rule_names:
            limit_specs = parse_rate_limit_header(
                lower_headers.get(f"x-rate-limit-{name}")
            )
            state_specs = parse_rate_limit_header(
                lower_headers.get(f"x-rate-limit-{name}-state")
            )
            if not limit_specs:
                continue

            policy = policies.setdefault(name, BucketPolicy())
            new_rules: list[RateRule] = []
            for idx, (max_hits, period, penalty) in enumerate(limit_specs):
                current_hits = 0
                active_penalty = 0.0
                if idx < len(state_specs):
                    current_hits = state_specs[idx][0]
                    active_penalty = state_specs[idx][2]
                new_rules.append(
                    RateRule(
                        max_hits=max_hits,
                        period=period,
                        penalty=penalty,
                        current_hits=current_hits,
                        active_penalty=active_penalty,
                        updated_at=now,
                    )
                )
                if active_penalty > 0:
                    policy.blocked_until = max(
                        policy.blocked_until,
                        now + active_penalty + self._safety_margin,
                    )
                    backoff = max(backoff, active_penalty + self._safety_margin)
            policy.rules = new_rules

        retry_after = lower_headers.get("retry-after")
        if retry_after:
            try:
                retry_seconds = float(retry_after.strip())
            except ValueError:
                retry_seconds = 0.0
            if retry_seconds > 0:
                delay = retry_seconds + self._safety_margin
                backoff = max(backoff, delay)
                for policy in policies.values():
                    policy.blocked_until = max(policy.blocked_until, now + delay)

        if status_code == 429 and backoff <= 0:
            default_429_delay = 60.0
            backoff = default_429_delay
            for policy in policies.values():
                policy.blocked_until = max(policy.blocked_until, now + default_429_delay)

        return backoff

    def status_summary(self, bucket: str = "search") -> str:
        """Return a concise Simplified Chinese summary of current rate-limit health."""
        now = time.monotonic()
        policies = self._get_bucket_policies(bucket)
        parts: list[str] = []
        for name, policy in policies.items():
            policy.prune(now)
            if policy.blocked_until > now:
                remaining = int(policy.blocked_until - now)
                parts.append(f"{name.upper()} 冷却中（剩余 {remaining}s）")
                continue
            if not policy.rules:
                continue
            # Show the 60s or 300s rule if present, else the tightest multi-second rule.
            chosen = next(
                (r for r in policy.rules if 250 <= r.period <= 360),
                policy.rules[-1],
            )
            window_start = now - chosen.period
            local_used = sum(1 for ts in policy.timestamps if ts > window_start)
            used = max(
                local_used,
                chosen.current_hits if chosen.updated_at > window_start else 0,
            )
            parts.append(
                f"{name.upper()} {used}/{self._effective_limit(chosen)}（{int(chosen.period)}s窗口）"
            )
        return "；".join(parts) if parts else "正常"
