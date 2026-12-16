"""Project-only request accounting and provider-level circuit breakers."""
import asyncio
import json
import random
import time

from .provider import ProviderError, single_attempt


class BudgetReached(ProviderError):
    pass


async def reserve(service, doc, model):
    async with service._db() as db:
        await db.execute("BEGIN IMMEDIATE")
        batch = doc["batch_id"]
        status, budget, used = (await db.execute_fetchall(
            "SELECT status,budget,(SELECT count(*) FROM requests WHERE batch_id=?) "
            "FROM batches JOIN project_batches ON id=batch_id WHERE id=?", (batch,batch)))[0]
        if status in ("paused","cancelled") or used >= budget:
            raise BudgetReached("Batch paused or request budget reached. Increase the cap before resuming.", attempts=0)
        provider = model.split(":")[0]
        cooldown = await db.execute_fetchall("SELECT until FROM cooldowns WHERE provider=?", (provider,))
        if cooldown and cooldown[0][0] > time.time():
            return None
        row = await db.execute("INSERT INTO requests(batch_id,document_id,model,state) VALUES(?,?,?,'started')",
                               (batch,doc["id"],model))
        await db.commit()
        return row.lastrowid


async def invoke(service, doc, request_id, model, image, mime, spec):
    token = single_attempt.set(True)
    response, error = {}, None
    try:
        response = await service.provider.extract_spec(model,image,mime,spec)
        return response
    except ProviderError as exc:
        error = exc
        raise
    except Exception:
        error = ProviderError("Provider returned an unreadable response.")
        raise error from None
    finally:
        single_attempt.reset(token)
        provider = model.split(":")[0]
        usage = response.get("usage") or {}
        async with service._db() as db:
            await db.execute("UPDATE requests SET state=?,http=?,prompt_tokens=?,completion_tokens=? WHERE id=?",
                ("failed" if error else "returned" if response else "interrupted",
                 error.status_code if error else 200 if response else None,
                 usage.get("prompt_tokens"), usage.get("completion_tokens"),request_id))
            if error and error.status_code not in (400,422):
                rows = await db.execute_fetchall("SELECT strikes,until FROM cooldowns WHERE provider=?", (provider,))
                strikes = min(8, (rows[0][0] if rows else 0)+1)
                delay = max(error.retry_after, 2**strikes + random.random())
                if error.status_code in (401,402,403,404) or error.quota_exhausted:
                    delay = max(delay, 60)
                await db.execute("INSERT OR REPLACE INTO cooldowns VALUES(?,?,?)", (provider,max(time.time()+delay,rows[0][1] if rows else 0),strikes))
            elif response:
                await db.execute("DELETE FROM cooldowns WHERE provider=? AND until<=?",(provider,time.time()))
            await db.commit()


async def routed(service, doc, image, mime, spec, validate, fields):
    models = json.loads(doc["models"])
    last = None
    readable = None
    for attempt in range(service.settings.max_retries+1):
        for model in models:
            if model not in service.provider.verified_models():
                continue
            try:
                req = await reserve(service, doc, model)
                if req is None:
                    continue
                result = await invoke(service,doc,req,model,image,mime,spec)
                await service._record_usage(result)
            except BudgetReached:
                if readable:
                    return readable
                raise
            except ProviderError as exc:
                last = exc
                continue
            try:
                records = validate(result)
                if readable and readable[1] is not None:
                    original = readable[1]
                    if len(original)!=len(records):
                        return readable
                    for row, other in zip(original,records):
                        if any(value is not None and other.get(k) != value for k,value in row.items() if not k.startswith("_")):
                            row["_unresolved_reason"]="Providers disagree. Verify against the image."
                            return readable
                response = (result,records,model)
                if not any(row.get("_unresolved_reason") or service._required_missing(fields,row) for row in records):
                    return response
                if readable is None or readable[1] is None:
                    readable = response
            except (TypeError,ValueError,KeyError):
                readable = readable or (result,None,model)
        if readable:
            return readable
        if attempt == service.settings.max_retries or not last or last.quota_exhausted or last.status_code in (400,401,402,403,404,422):
            break
        if last.retry_after > 15:
            break
        await asyncio.sleep(max(last.retry_after, 2**(attempt+1)+1))
    raise last or ProviderError("All authorized vision providers are cooling down or unavailable.", attempts=0)
