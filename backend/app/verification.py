"""Explicit single-request capability checks. No request or response body is logged."""
import json
import time
from pathlib import Path

from .provider import ProviderError
from .routing import Standby, reservation
from .schemas import ExtractionSpec

FIXTURES = Path(__file__).resolve().parents[1]/"tests"/"fixtures"


def configured(engine):
    return {p["provider"]+":"+m["id"]:m["capability"]
            for p in engine.model_catalog() if p["enabled"] and p["credential_configured"]
            for m in p["models"]}


async def probe(service, key, vision_only=False):
    engine = service.provider
    task = configured(engine).get(key)
    if not task or (vision_only and task!="vision"):
        raise ProviderError("Select an enabled candidate for this capability.",status_code=422)
    expected = json.loads((FIXTURES/"synthetic_multilingual_expected.json").read_text(encoding="utf8"))["records"]
    image = (FIXTURES/"synthetic_multilingual.png").read_bytes()
    spec = ExtractionSpec(fields=[{"name":f} for f in expected[0]],multiple_records_per_image=True,
                          rules=["Copy each record exactly, in reading order. Preserve accents and punctuation."])
    schema = {**spec.model_dump(),"json_schema":spec.json_schema()}
    if task=="vision":
        engine.validate_vision(key)
        send = lambda model: engine.extract_spec(model,image,"image/png",schema)
    elif task=="text":
        raise ProviderError("Text-only guideline reasoning was removed. Only vision extraction is supported.", status_code=422)
    else:
        task = "parse"
        send = lambda _: engine.parse_image(image,"image/png")

    def evaluate(response):
        raw = response["text"]
        if str(response.get("finish_reason")).lower() in ("length","max_tokens"):
            return "invalid",0
        if task=="vision":
            result = json.loads(raw)
            rows = result["records"]
            if set(result)!={"records"} or not isinstance(rows,list):
                return "invalid",0
            validator = spec.validator()
            for row in rows:
                validator.model_validate(row,strict=True)
            matched = sum(a.get(k)==v for a,b in zip(rows,expected) for k,v in b.items())
            ok = matched==12 and len(rows)==3
            return ("ok" if ok else "unresolved"),matched
        if task=="text":
            fields = ExtractionSpec.model_validate_json(raw).fields
            valid = len(fields)==1 and fields[0].name.lower()=="surname"
        else:
            valid = isinstance(raw,str) and any(row["registration_number"] in raw for row in expected)
        return ("ok" if valid else "invalid"),None

    start = time.perf_counter()
    try:
        response,matched,_,state = await service.router.call([key],reservation(service.settings,image,schema),
                                                            {},send,evaluate,kind="probe")
    except Standby as exc:
        raise ProviderError(str(exc),status_code=429,attempts=0) from None
    await service._record_usage(response)
    valid = state=="ok"
    item = dict(model=key,task=task,valid=valid,http=200,latency_ms=round((time.perf_counter()-start)*1000))
    if task=="vision":
        item.update(matched=matched or 0,fields=12)
    with (service.settings.storage_dir/"provider-checks.jsonl").open("a",encoding="utf8") as stream:
        stream.write(json.dumps(item)+"\n")
    engine.checks[key,task]=item
    engine.model_checks[key] = task+(" passed" if valid else " failed synthetic validation")
    if valid and task=="vision":
        await service._wake_batches(manual=True)
    return item
