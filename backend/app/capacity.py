"""Local ceilings for overlapping provider, account and model windows."""
from collections import defaultdict
from dataclasses import dataclass
import time

import psutil

from .config import Quota


def account(key):
    provider = key.partition(":")[0]
    return "nvidia" if provider == "nvidia-parse" else provider


@dataclass
class Window:
    rpm: int = 0
    tpm: int = 0
    rpd: int = 0
    tpd: int = 0
    active: int = 0
    minute: float = float("inf")
    day: float = float("inf")

    def add(self, row):
        self.rpm += row["rpm"]
        self.tpm += row["tpm"]
        self.rpd += row["rpd"]
        self.tpd += row["tpd"]
        self.active += row["active"]
        self.minute = min(self.minute, row["minute"] or float("inf"))
        self.day = min(self.day, row["day"])


class Capacity:
    def __init__(self, cfg):
        self.cfg = cfg

    def scopes(self, model):
        provider = account(model)
        groups = self.cfg.quota_groups
        return tuple(dict.fromkeys([provider, model, *groups.get(provider, []), *groups.get(model, [])]))

    def limits(self, scope):
        cfg = self.cfg
        if scope in cfg.quota_limits:
            limit = cfg.quota_limits[scope].model_copy()
        elif ":" in scope:
            return None  # Inherits all account limits, never an independent allowance.
        else:
            limit = Quota(rpm=cfg.requests_per_minute, concurrency=cfg.max_concurrency)
        limit.rpm = min(limit.rpm, cfg.requests_per_minute, getattr(cfg, scope+"_requests_per_minute", limit.rpm))
        limit.concurrency = min(limit.concurrency, getattr(cfg, scope+"_max_concurrency", limit.concurrency))
        return limit

    async def snapshot(self, db, now):
        rows = await db.execute_fetchall("""
            SELECT model, COUNT(*) rpd, SUM(tokens) tpd, SUM(state='started') active, MIN(at) day,
                   SUM(at>?) rpm, SUM(CASE WHEN at>? THEN tokens ELSE 0 END) tpm,
                   MIN(CASE WHEN at>? THEN at END) minute
            FROM (SELECT model,state,at,COALESCE(total_tokens,reserved_tokens) tokens
                  FROM requests WHERE at>?) GROUP BY model""", (now-60,now-60,now-60,now-86400))
        windows = defaultdict(Window)
        for row in rows:
            for scope in self.scopes(row["model"]):
                windows[scope].add(row)
        blocked = {r[0]: (r[1], r[2] or "Provider cooldown") for r in await db.execute_fetchall(
            "SELECT provider,until,reason FROM cooldowns WHERE until>?", (now,))}
        return windows, blocked

    def check(self, snapshot, model, estimate, mode="maximum", probe=False):
        windows, blocked = snapshot
        target = self.cfg.target_quota_utilization
        if mode == "balanced":
            target *= .75
        headroom = 1.
        busy = False
        for scope in self.scopes(model):
            if scope in blocked:
                until, why = blocked[scope]
                if not (probe and why.startswith("Disabled")):
                    return until, why, 0
            limits = self.limits(scope)
            if not limits:
                continue
            w = windows[scope]
            busy |= w.active >= limits.concurrency
            for name, expiry in (("rpd", w.day+86400), ("tpd", w.day+86400),
                                 ("rpm", w.minute+60), ("tpm", w.minute+60)):
                cap = max(1, int(getattr(limits, name)*target))
                used = getattr(w, name)
                needed = 1 if name.startswith("r") else estimate
                if needed > cap:
                    return float("inf"), "Token reservation exceeds configured "+name.upper(), 0
                if used + needed > cap:
                    # A response may release most of a worst-case token reservation.
                    # Wait for its notification before checkpointing a whole batch.
                    if name.startswith("t") and w.active:
                        return 0, "Busy", 0
                    return expiry, f"{scope} {name.upper()} window full", 0
                headroom = min(headroom, (cap-used)/cap)
        if busy:
            return 0, "Busy", 0
        return None, "", headroom


class Controller:
    """Add a slot after a healthy window. Cut demand quickly on pressure or instability."""
    def __init__(self, cfg):
        self.cfg = cfg
        self.limit = min(cfg.initial_concurrency, self.maximum)
        self.successes = 0
        self.previous_net = None
        self.machine = {}
        self.last_sample = 0

    @property
    def maximum(self):
        return min(self.cfg.worker_concurrency,self.cfg.max_concurrency)

    def sample(self):
        now = time.monotonic()
        if now-self.last_sample < 2:
            return
        net = psutil.net_io_counters()
        errors = net.errin+net.errout+net.dropin+net.dropout if net else 0
        traffic = net.bytes_sent+net.bytes_recv if net else 0
        previous, size = self.previous_net or (errors,traffic)
        self.previous_net = errors, traffic
        cpu = psutil.cpu_percent()
        ram = psutil.virtual_memory().percent
        disk = psutil.disk_usage(str(self.cfg.storage_dir)).free / 1024**3
        pressure = cpu >= 90 or ram >= 88 or disk < self.cfg.min_free_disk_gb or errors-previous > 5
        self.machine = dict(cpu=cpu, ram=ram, free_gb=round(disk,1), net_errors=max(0,errors-previous),
                            network_kbps=round(max(0,traffic-size)/max(1,now-self.last_sample)/1024),
                            pressure=pressure)
        self.last_sample = now
        if pressure:
            self.feedback(False)

    def feedback(self, ok, seconds=0, baseline=0):
        if not self.cfg.adaptive_concurrency:
            self.limit = self.maximum
            return
        if not ok or seconds > max(.75*self.cfg.request_timeout_seconds, 2*baseline) or (
            baseline and seconds > max(3, 2.5*baseline)):
            self.limit = max(1, self.limit//2)
            self.successes = 0
        elif not self.machine.get("pressure"):
            self.successes += 1
            if self.successes >= self.limit:
                self.limit = min(self.maximum, self.limit+1)
                self.successes = 0

    def slots(self, mode="maximum"):
        limit = min(self.maximum, self.limit) if self.cfg.adaptive_concurrency else self.maximum
        return max(1, limit//2) if mode == "balanced" else limit
