"""Shared, single-process dispatch. SQLite reservations survive a restart."""
import asyncio
import json
import math
import random
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass

from .capacity import Capacity, Controller, account
from .provider import ProviderError, single_attempt
from .schemas import UnexpectedField


def _comparable(value):
    if isinstance(value, str):
        import unicodedata
        text = unicodedata.normalize("NFKD", value.replace("\u2019", "'"))
        text = "".join(ch for ch in text if not unicodedata.combining(ch))
        return re.sub(r"[^a-z0-9]+", "", text.casefold())
    return value


def _values_differ(left, right) -> bool:
    left_key, right_key = _comparable(left), _comparable(right)
    if left_key in (None, "") and right_key in (None, ""):
        return False
    if isinstance(left, str) or isinstance(right, str):
        return left_key != right_key
    return left != right


class BudgetReached(ProviderError):
    pass


class Standby(ProviderError):
    def __init__(self, until, reason, failures=None):
        self.until = until
        self.failures = list(failures or [])
        super().__init__(reason, attempts=0)


class AllProvidersUnavailable(ProviderError):
    """No configured provider can serve this document within MAX_QUOTA_WAIT_SECONDS."""

    def __init__(self, failures, until=None):
        self.failures = list(failures or [])
        self.until = until
        rows = "; ".join(f"{f['provider']}: {f['reason']}" for f in self.failures) or "no eligible provider"
        super().__init__("all_providers_unavailable (" + rows + ")", attempts=0)


def failure_reason(error):
    """Short machine-readable reason for the per-document failure list."""
    if error is None:
        return "invalid_output"
    code = getattr(error, "status_code", None)
    if code == 200:
        return "invalid_output"
    if code == 402:
        return "billing"
    if getattr(error, "quota_exhausted", False):
        return "quota_exhausted"
    if code == 429:
        return "rate_limited"
    if code in (401, 403):
        return "auth_error"
    if code in (400, 404, 422):
        return "request_error"
    if code is not None and code >= 500:
        return "server_error"
    if code is None:
        return "timeout_or_connection"
    return "provider_error"


@dataclass
class History:
    latency: float = 0
    success: float = 1
    valid: float = 1
    assigned: int = 0

    def update(self, state, elapsed):
        if state in ("ok", "invalid", "unresolved"):
            self.latency = .75*self.latency+.25*elapsed if self.latency else elapsed
            self.valid = .8*self.valid + .2*(state != "invalid")
        self.success = .8*self.success + .2*(state == "ok")


async def migrate(db):
    for table, columns in {
        "requests": {"at":"REAL", "reserved_tokens":"INTEGER DEFAULT 0", "total_tokens":"INTEGER",
                     "latency_ms":"INTEGER", "kind":"TEXT DEFAULT 'project'"},
        "cooldowns": {"reason":"TEXT"},
    }.items():
        names = {row[1] for row in await db.execute_fetchall(f"PRAGMA table_info({table})")}
        for name, kind in columns.items():
            if name not in names:
                await db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    await db.execute("UPDATE requests SET at=strftime('%s',created_at),total_tokens=prompt_tokens+completion_tokens WHERE at IS NULL")
    await db.executescript("""
        CREATE INDEX IF NOT EXISTS request_window ON requests(at);
        CREATE INDEX IF NOT EXISTS request_document ON requests(document_id);
        CREATE TABLE IF NOT EXISTS routing_wait(batch_id TEXT PRIMARY KEY, until REAL, reason TEXT);
        CREATE TABLE IF NOT EXISTS quota_events(id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id TEXT, provider TEXT, model TEXT, kind TEXT, detail_json TEXT, at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS quota_events_batch ON quota_events(batch_id, at);
    """)


class Router:
    def __init__(self, service):
        self.service = service
        self.cfg = service.settings
        self.control = Controller(self.cfg)
        self.capacity = Capacity(self.cfg)
        self.history = defaultdict(History)
        self.active = Counter()
        self.penalty = defaultdict(float)
        self.changed = asyncio.Condition()

    async def restore(self, db):
        self.control.limit = min(self.control.maximum, self.cfg.initial_concurrency)
        for (model,task),check in getattr(self.service.provider,"checks",{}).items():
            if task=="vision" and check.get("valid") and check.get("latency_ms"):
                self.history[model].latency = check["latency_ms"]/1000
        for model,state,ms in reversed(await db.execute_fetchall(
            "SELECT model,state,latency_ms FROM requests WHERE kind IN ('project','benchmark') AND latency_ms IS NOT NULL ORDER BY id DESC LIMIT 500")):
            self.history[model].assigned += 1
            self.history[model].update(state,ms/1000)

    def configured_providers(self):
        if hasattr(self.service.provider, "configured_providers"):
            return list(self.service.provider.configured_providers())
        verified = self.service.provider.verified_models() if hasattr(self.service.provider, "verified_models") else []
        return list(dict.fromkeys(m.split(":", 1)[0] for m in verified))

    def eligible_models(self):
        """Models from configured providers only. Never includes an unconfigured key."""
        verified = self.service.provider.verified_models() if hasattr(self.service.provider, "verified_models") else []
        configured = set(self.configured_providers())
        return [m for m in verified if m.split(":", 1)[0] in configured]

    def priority_rank(self, model):
        order = [p.strip().lower() for p in (self.cfg.provider_priority or "").split(",") if p.strip()]
        provider = model.split(":", 1)[0]
        return order.index(provider) if provider in order else 99

    def provider_cap(self):
        """Per-provider in-flight cap; 0 splits MAX_CONCURRENCY across configured providers."""
        if self.cfg.provider_max_concurrency:
            return self.cfg.provider_max_concurrency
        configured = max(1, len(self.configured_providers()))
        return max(1, int(self.cfg.max_concurrency) // configured)

    def provider_inflight(self, provider):
        return sum(n for key, n in self.active.items() if key.split(":", 1)[0] == provider)

    def score(self, model, options, headroom, difficult):
        h = self.history[model]
        busy = self.active[model]
        provider = model.split(":", 1)[0]
        provider_busy = max(0, self.provider_inflight(provider) - busy)
        if not options.get("automatic",True):
            return -h.assigned
        accuracy = self.cfg.model_field_accuracy.get(model, .75)
        strong = options.get("mode") == "accuracy" or difficult
        specialist = options.get("type") in self.cfg.model_specializations.get(model, [])
        quality = accuracy**(5 if strong else 2)*h.success*h.valid*(1.4 if specialist else 1)
        known = [v.latency for v in self.history.values() if v.latency]
        mean = sum(known)/len(known) if known else 1
        speed = (mean/max(.001, h.latency or mean))**(.2 if strong else .65)
        # Explore unused lanes, then let fast healthy lanes refill independently.
        exploration = 2 if h.assigned == 0 and not strong else 1
        # Busyness penalty: in-flight calls on the model and on its provider.
        busy_factor = (1+busy)**1.5 * (1+0.5*provider_busy)
        # A model/provider that just returned 429 or failed is heavily penalised.
        last_failure = max(self.penalty.get(model, 0.0), self.penalty.get(provider, 0.0))
        recent = time.time() - last_failure < 60 if last_failure else False
        penalty = 0.05 if recent else 1.0
        return exploration*quality*speed*(.75+.25*headroom)/busy_factor*penalty

    async def reserve(self, models, estimate, options, doc=None, kind="project", difficult=False):
        mode = options.get("mode","maximum")
        bid = doc["batch_id"] if doc else None
        async with self.changed:
            while True:
                self.control.sample()
                if sum(self.active.values()) < self.control.slots(mode):
                    async with self.service._db() as db:
                        await db.execute("BEGIN IMMEDIATE")
                        if doc:
                            status,budget,used = (await db.execute_fetchall(
                                "SELECT status,budget,(SELECT count(*) FROM requests WHERE batch_id=?) "
                                "FROM batches JOIN project_batches ON id=batch_id WHERE id=?", (bid,bid)))[0]
                            if status in ("paused","cancelled") or used >= budget:
                                raise BudgetReached("Batch paused or request budget reached. Increase the cap before resuming.", attempts=0)
                            if status == "paused_quota":
                                raise Standby(0, "Batch paused after a provider quota limit.")
                            if status == "waiting":
                                raise Standby(0, "Waiting for an eligible model.")
                        now = time.time()
                        snapshot = await self.capacity.snapshot(db,now)
                        choices, waiting = {}, []
                        cap = self.provider_cap()
                        for key in models:
                            provider = key.split(":", 1)[0]
                            if cap and self.provider_inflight(provider) >= cap:
                                waiting.append((0, f"{provider} concurrency cap reached", key))
                                continue
                            until,reason,room = self.capacity.check(snapshot,key,estimate,mode,kind=="probe")
                            if until is None:
                                choices[key] = self.score(key,options,room,difficult)
                            else:
                                waiting.append((until,reason,key))
                        if choices:
                            # Adaptive score first; PROVIDER_PRIORITY breaks ties.
                            model = max(choices,key=lambda k: (choices[k], -self.priority_rank(k)))
                            row = await db.execute(
                                "INSERT INTO requests(batch_id,document_id,model,state,at,reserved_tokens,kind) "
                                "VALUES(?,?,?,'started',?,?,?)", (bid,doc["id"] if doc else None,model,now,estimate,kind))
                            await db.commit()
                            self.active[model] += 1
                            if doc:
                                self.history[model].assigned += 1
                            return row.lastrowid,model
                        until,reason = min(((u, r) for u, r, _ in waiting),
                                           default=(float("inf"), "No approved model has a valid vision check."))
                        if doc and kind == "project":
                            windows = [(u, r, k) for u, r, k in waiting if "window full" in r and math.isfinite(u)]
                            if windows:
                                u, r, k = min(windows)
                                await db.execute("INSERT INTO quota_events(batch_id,provider,model,kind,detail_json,at) VALUES(?,?,?,?,?,?)",
                                                 (bid, account(k), k, "local_window",
                                                  json.dumps({"until": u, "reason": r}), time.time()))
                                await db.commit()
                        if until:
                            raise Standby(until,reason)
                await self.changed.wait()

    async def trip(self, db, model, error, batch_id=None):
        code = error.status_code
        daily = error.quota_exhausted or code == 402
        scopes = [model]
        if daily or code in (429,401):
            scopes = [account(model)]
            if code != 401:
                scopes += list(self.capacity.scopes(model)[2:])
        until = 0
        for scope in scopes:
            rows = await db.execute_fetchall("SELECT strikes,until,reason FROM cooldowns WHERE provider=?", (scope,))
            strikes = min(10, (rows[0][0] if rows else 0)+1)
            delay = max(error.retry_after, 2**strikes+random.random())
            kind = "billing" if code == 402 else ("quota_exhausted" if daily else "rate_limited")
            reason = f"{scope} HTTP {code} {kind}" if code else f"{scope} timeout or connection error"
            if code in (401,403):
                reason = f"{scope} HTTP {code} auth_error - check credential and model permissions"
                if strikes >= 2:
                    delay,reason = float("inf"), "Disabled - "+reason+". Verify again after fixing access."
            elif daily:
                delay = max(delay,86400)
                reason = f"{scope} daily quota or credits exhausted ({kind})"
            elif code in (400,404,422):
                delay = max(delay,300)
            elif code == 200:
                reason = f"{scope} invalid or truncated structured output"
            elif code in (408, 504):
                reason = f"{scope} HTTP {code} timeout"
            until = time.time()+delay
            if rows and rows[0][1] > until:
                until, reason = rows[0][1], rows[0][2]
            await db.execute("INSERT OR REPLACE INTO cooldowns(provider,until,strikes,reason) VALUES(?,?,?,?)",
                             (scope,until,strikes,reason))
        if daily or code == 429:
            detail = {"http": code, "retry_after": getattr(error, "retry_after", 0),
                      "until": until if math.isfinite(until) else None, "reason": reason,
                      "provider": account(model), "model": model}
            await db.execute("INSERT INTO quota_events(batch_id,provider,model,kind,detail_json,at) VALUES(?,?,?,?,?,?)",
                             (batch_id, account(model), model, kind, json.dumps(detail), time.time()))

    async def finish(self, request, model, elapsed, state, response, error, kind):
        usage = response.get("usage") or {}
        prompt,completion = usage.get("prompt_tokens"),usage.get("completion_tokens")
        total = usage.get("total_tokens")
        if total is None and prompt is not None and completion is not None:
            total = prompt+completion
        async with self.changed:
            try:
                async with self.service._db() as db:
                    await db.execute("UPDATE requests SET state=?,http=?,prompt_tokens=?,completion_tokens=?,"
                                     "total_tokens=?,latency_ms=? WHERE id=?",
                                     (state,error.status_code if error else 200 if response else None,
                                      prompt,completion,total,round(1000*elapsed),request))
                    if kind=="project" and usage:
                        await db.execute("INSERT INTO usage(model,prompt_tokens,completion_tokens,provider,latency_ms) VALUES(?,?,?,?,?)",
                                         (model.partition(":")[2],prompt,completion,account(model),round(1000*elapsed)))
                    if error or state == "invalid":
                        self.penalty[model] = time.time()
                        self.penalty[account(model)] = time.time()
                        row = await db.execute_fetchall("SELECT batch_id FROM requests WHERE id=?", (request,))
                        await self.trip(db,model,error or ProviderError("Invalid structure",status_code=200), row[0][0] if row else None)
                    elif response:
                        await db.execute("DELETE FROM cooldowns WHERE provider IN (?,?) AND (until<=? OR (? AND reason LIKE 'Disabled%'))",
                                         (model,account(model),time.time(),kind=="probe" and state=="ok"))
                    await db.commit()
                h = self.history[model]
                self.control.feedback(state in ("ok","unresolved"),elapsed,h.latency)
                if kind=="project":
                    h.update(state,elapsed)
            finally:
                self.active[model] -= 1
                self.changed.notify_all()

    async def call(self, models, estimate, options, send, evaluate, doc=None, kind="project", difficult=False):
        request,model = await self.reserve(models,estimate,options,doc,kind,difficult)
        token = single_attempt.set(True)
        started = time.perf_counter()
        state, response, error = "interrupted", {}, None
        try:
            try:
                async with asyncio.timeout(self.cfg.request_timeout_seconds):
                    response = await send(model)
            except ProviderError as exc:
                state, error = "failed", exc
                raise
            except Exception:
                state, error = "failed", ProviderError("Request timed out or the provider connection failed.")
                raise error from None
            try:
                state, value = evaluate(response)
            except (TypeError, ValueError, KeyError, AttributeError):
                state, value = "invalid", None
            return response,value,model,state
        finally:
            single_attempt.reset(token)
            await self.finish(request,model,time.perf_counter()-started,state,response,error,kind)

    async def auxiliary(self, key, send, estimate):
        try:
            result,_,_,_ = await self.call([key],estimate,{},send,lambda r: ("ok",None),kind="auxiliary")
            return result
        except Standby as exc:
            raise ProviderError(str(exc), status_code=429, attempts=0) from None


def reservation(cfg, image, spec):
    # No provider-independent token counter exists. Reserve full output plus a
    # conservative prompt/image allowance and reconcile with reported totals.
    prompt = len(json.dumps([spec.get("rules"),spec.get("json_schema")],ensure_ascii=False).encode())
    return cfg.max_completion_tokens + max(4096,len(image)//512) + math.ceil(prompt/2) + 512


async def routed(service, doc, image, mime, spec, validate, fields, options=None):
    cfg = service.settings
    options = options or {}
    fallback = options.get("fallback",cfg.enable_fallback_model)
    pool = [m for m in json.loads(doc["models"]) if m in service.provider.verified_models()]
    remaining = list(pool)
    estimate = reservation(cfg,image,spec)
    readable = last = None
    attempted = []
    failures = []
    max_attempts = max(1, min(cfg.max_failover_attempts, len(pool) or 1))

    def evaluate(response):
        try:
            records = validate(response)
        except UnexpectedField:
            # Fields outside the approved specification are rejected, never stored.
            return "unresolved", [{"_unresolved_reason": "unexpected_field"}]
        issue = any(r.get("_unresolved_reason") or service._required_missing(fields,r) for r in records)
        return ("unresolved" if issue else "ok"),records

    async def send(model):
        attempted.append(model)
        return await service.provider.extract_spec(model,image,mime,spec)

    difficult = len(fields) >= 40 or len(image) > 4*1024**2
    while remaining:
        try:
            result,records,model,state = await service.router.call(
                remaining,estimate,options,send,evaluate,doc,difficult=difficult or bool(attempted))
        except (BudgetReached, Standby) as exc:
            if readable:
                return readable
            if isinstance(exc, Standby) and not attempted:
                until = exc.until
                if until is None or not math.isfinite(until) or until - time.time() > cfg.max_quota_wait_seconds:
                    raise AllProvidersUnavailable(failures, until) from None
                raise
            if isinstance(exc, BudgetReached) or not attempted:
                raise
            break
        except ProviderError as exc:
            last = exc
            failed = attempted[-1] if attempted else "unknown"
            failures.append({"provider": account(failed), "model": failed, "reason": failure_reason(exc)})
        else:
            if records is not None and readable and readable[1] is not None:
                original = readable[1]
                if len(original)!=len(records) or any(
                    value is not None and _values_differ(value, other.get(k))
                    for row,other in zip(original,records)
                    for k,value in row.items() if not k.startswith("_")):
                    for row in original:
                        row["_unresolved_reason"]="Providers disagree. Verify against the image."
                    return readable
            if state=="ok":
                return result,records,model
            if not readable or readable[1] is None:
                readable = result,records,model
            elif state == "invalid":
                failures.append({"provider": account(model), "model": model, "reason": "invalid_output"})
        remaining.remove(attempted[-1])
        if not fallback or len(attempted) >= max_attempts:
            break
    if readable:
        return readable
    if last and last.status_code in (400,404,422):
        raise last
    # Check all approved lanes again. One may have recovered during fallback.
    async with service._db() as db:
        snapshot = await service.router.capacity.snapshot(db,time.time())
    waits = [service.router.capacity.check(snapshot,m,estimate,options.get("mode","maximum"))[:2] for m in pool]
    until,why = min(((u if u is not None else 0,r) for u,r in waits),default=(float("inf"),"Verify an approved vision model."))
    if not until and not fallback and last:
        raise last
    now = time.time()
    if until and (not math.isfinite(until) or until - now > cfg.max_quota_wait_seconds):
        raise AllProvidersUnavailable(failures, until if math.isfinite(until) else None)
    raise Standby(until or now+1, why or "Retrying unsuccessful requests", failures=failures)
