"""Read-only, sanitized machine, quota and per-model counters."""
import math
import time


async def performance(service, batch_id=None):
    router = service.router
    router.control.sample()
    now = time.time()
    async with service._db() as db:
        snapshot = await router.capacity.snapshot(db,now)
        latest = {r["model"]:r for r in await db.execute_fetchall("""
            SELECT model,state,http FROM requests WHERE id IN (
                SELECT MAX(id) FROM requests WHERE kind='probe' GROUP BY model)""")}
        records = await db.execute_fetchall("""
            SELECT model,count(*) requests,sum(state IN ('ok','returned')) successes,
                   sum(state IN ('invalid','failed','interrupted')) failures,sum(state='unresolved') unresolved,
                   round(avg(latency_ms)) latency_ms, sum(at>?) rpm, sum(coalesce(total_tokens,0)) tokens,
                   sum(total_tokens IS NULL) unreported
            FROM requests WHERE kind='project' AND (? IS NULL OR batch_id=?) GROUP BY model""",
            (now-60,batch_id,batch_id))
        pages = (await db.execute_fetchall("""
            SELECT count(*) FILTER (WHERE status='complete' AND completed_at>datetime('now','-60 seconds')),
            count(*) FILTER (WHERE status='queued' AND (attempts>0 OR batch_id IN (SELECT batch_id FROM routing_wait)))
            FROM documents WHERE (? IS NULL OR batch_id=?)""",(batch_id,batch_id)))[0]
    stats = {r["model"]:dict(r) for r in records}
    windows,blocked = snapshot
    models,quotas = [],{}
    engine = service.provider
    verified = set(engine.verified_models())
    for entry in engine.model_catalog():
        enabled = entry["enabled"] and entry["credential_configured"]
        for m in entry["models"]:
            key = entry["provider"]+":"+m["id"]
            task = "parse" if m["capability"]=="document parser" else m["capability"]
            ok = key in verified if task=="vision" else engine.checks.get((key,task),{}).get("valid")
            state = "available" if ok else "verification required"
            seconds,reason = None,""
            if not enabled:
                state = "disabled"
                reason = "Provider disabled or credential missing"
            else:
                until,why,_ = router.capacity.check(snapshot,key,1)
                if until:
                    state = "cooldown" if math.isfinite(until) else "disabled"
                    seconds = max(1,math.ceil(until-now)) if math.isfinite(until) else None
                    reason = why
            check = m["check_status"]
            if key in latest and latest[key]["state"]=="failed":
                code = latest[key]["http"]
                check = f"Last check returned HTTP {code}" if code else "Last check timed out or failed to connect"
            models.append(dict(**stats.get(key,{"model":key}),capability=task,state=state,
                               reason=reason,seconds=seconds,active=router.active[key],check=check,
                               field_accuracy=service.settings.model_field_accuracy.get(key)))
            if enabled:
                for scope in router.capacity.scopes(key):
                    limits = router.capacity.limits(scope)
                    if limits and scope not in quotas:
                        w = windows[scope]
                        quotas[scope] = {name:[getattr(w,name),getattr(limits,name)] for name in ("rpm","tpm","rpd","tpd")}
    return dict(models=models,quotas=quotas,workers=len(service.workers),in_flight=sum(router.active.values()),
                limit=router.control.slots(),target=service.settings.target_quota_utilization,
                machine=router.control.machine,completed_minute=pages[0],waiting_retry=pages[1])
