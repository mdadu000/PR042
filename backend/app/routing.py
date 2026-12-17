"""Shared, single-process dispatch. SQLite reservations survive a restart."""
import asyncio
import json
import math
import random
import time
from collections import Counter, defaultdict
from dataclasses import dataclass

from .capacity import Capacity, Controller, account
from .provider import ProviderError, single_attempt


class BudgetReached(ProviderError):
    pass


class Standby(ProviderError):
    def __init__(self, until, reason):
        self.until = until
        super().__init__(reason, attempts=0)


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
    """)


class Router:
    def __init__(self, service):
        self.service = service
        self.cfg = service.settings
        self.control = Controller(self.cfg)
        self.capacity = Capacity(self.cfg)
        self.history = defaultdict(History)
        self.active = Counter()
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

    def score(self, model, options, headroom, difficult):
        h = self.history[model]
        busy = self.active[model]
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
        return exploration*quality*speed*(.75+.25*headroom)/(1+busy)**1.5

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
                            if status == "waiting":
                                raise Standby(0, "Waiting for an eligible model.")
                        now = time.time()
                        snapshot = await self.capacity.snapshot(db,now)
                        choices, waiting = {}, []
                        for key in models:
                            until,reason,room = self.capacity.check(snapshot,key,estimate,mode,kind=="probe")
                            if until is None:
                                choices[key] = self.score(key,options,room,difficult)
                            else:
                                waiting.append((until,reason))
                        if choices:
                            model = max(choices,key=choices.get)
                            row = await db.execute(
                                "INSERT INTO requests(batch_id,document_id,model,state,at,reserved_tokens,kind) "
                                "VALUES(?,?,?,'started',?,?,?)", (bid,doc["id"] if doc else None,model,now,estimate,kind))
                            await db.commit()
                            self.active[model] += 1
                            if doc:
                                self.history[model].assigned += 1
                            return row.lastrowid,model
                        until,reason = min(waiting,default=(float("inf"),"No approved model has a valid vision check."))
                        if until:
                            raise Standby(until,reason)
                await self.changed.wait()

    async def trip(self, db, model, error):
        code = error.status_code
        daily = error.quota_exhausted or code == 402
        scopes = [model]
        if daily or code in (429,401):
            scopes = [account(model)]
            if code != 401:
                scopes += list(self.capacity.scopes(model)[2:])
        for scope in scopes:
            rows = await db.execute_fetchall("SELECT strikes,until,reason FROM cooldowns WHERE provider=?", (scope,))
            strikes = min(10, (rows[0][0] if rows else 0)+1)
            delay = max(error.retry_after, 2**strikes+random.random())
            reason = f"{scope} HTTP {code}" if code else f"{scope} timeout or connection error"
            if code in (401,403):
                reason += " - check credential and model permissions"
                if strikes >= 2:
                    delay,reason = float("inf"), "Disabled - "+reason+". Verify again after fixing access."
            elif daily:
                delay = max(delay,86400)
                reason = f"{scope} daily quota or credits exhausted"
            elif code in (400,404,422):
                delay = max(delay,300)
            elif code == 200:
                reason = f"{scope} invalid or truncated structured output"
            until = time.time()+delay
            if rows and rows[0][1] > until:
                until, reason = rows[0][1], rows[0][2]
            await db.execute("INSERT OR REPLACE INTO cooldowns(provider,until,strikes,reason) VALUES(?,?,?,?)",
                             (scope,until,strikes,reason))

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
                        await self.trip(db,model,error or ProviderError("Invalid structure",status_code=200))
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

    def evaluate(response):
        records = validate(response)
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
            if isinstance(exc, BudgetReached) or not attempted:
                raise
            break
        except ProviderError as exc:
            last = exc
        else:
            if records is not None and readable and readable[1] is not None:
                original = readable[1]
                if len(original)!=len(records) or any(
                    value is not None and other.get(k) != value
                    for row,other in zip(original,records) for k,value in row.items() if not k.startswith("_")):
                    for row in original:
                        row["_unresolved_reason"]="Providers disagree. Verify against the image."
                    return readable
            if state=="ok":
                return result,records,model
            if not readable or readable[1] is None:
                readable = result,records,model
        remaining.remove(attempted[-1])
        if not fallback or len(attempted) >= max(2,cfg.max_retries+1):
            break
    if readable:
        return readable
    if last and last.status_code in (400,404,422):
        raise last
    # Check all approved lanes again. One may have recovered during fallback.
    async with service._db() as db:
        snapshot = await service.router.capacity.snapshot(db,time.time())
    waits = [service.router.capacity.check(snapshot,m,estimate,options.get("mode","maximum"))[:2] for m in pool]
    until,why = min(((u or 0,r) for u,r in waits),default=(float("inf"),"Verify an approved vision model."))
    if not until and not fallback and last:
        raise last
    raise Standby(until or time.time()+1, why or "Retrying unsuccessful requests")
