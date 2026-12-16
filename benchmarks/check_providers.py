"""Opt-in, bounded candidate checks. Only the bundled synthetic fixture can be sent."""
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.config import Settings
from app.provider import NVIDIAProvider, ProviderError
from app.ai_engine import AIEngine
from app.schemas import ExtractionSpec

FIXTURES = ROOT / "backend/tests/fixtures"
EXPECTED = json.loads((FIXTURES/"synthetic_multilingual_expected.json").read_text(encoding="utf8"))["records"]
IMAGE = (FIXTURES/"synthetic_multilingual.png").read_bytes()
SPEC = ExtractionSpec(fields=[{"name": k, "required": True} for k in EXPECTED[0]],
                      rules=["Transcribe each record in order. Keep accents, leading zeros and dates exactly as printed."],
                      multiple_records_per_image=True)
PAYLOAD = dict(SPEC.model_dump(mode="json"), json_schema=SPEC.json_schema())
GUIDE = "Extract the one required string field called name. Preserve spelling and accents."

async def main(filters):
    settings = Settings(max_retries=0, request_timeout_seconds=45, max_completion_tokens=1800)
    engine = AIEngine(settings, NVIDIAProvider(settings))
    report = ROOT/"storage"/"provider-checks.jsonl"
    report.parent.mkdir(exist_ok=True)
    async def check(key, task, request):
        row = {"model": key, "task": task, "at": int(time.time())}
        start = time.monotonic()
        try:
            result = await request
            row.update(http=200, usage={k:v for k,v in (result.get("usage") or {}).items()
                       if k in ("prompt_tokens","completion_tokens","total_tokens")}, finish=result.get("finish_reason"))
            if task == "text":
                row["valid"] = bool(result["text"].strip())
            elif task == "parse":
                row["valid"] = bool(result["text"].strip())
            elif task == "schema":
                row["valid"] = [field.name for field in ExtractionSpec.model_validate_json(result["text"]).fields] == ["name"]
            else:
                records = json.loads(result["text"])["records"]
                for item in records:
                    SPEC.validator().model_validate(item)
                row["valid"] = len(records)==len(EXPECTED) and row["finish"] in (None,"stop","STOP")
                row["exact"] = sum(got.get(k)==v for got,want in zip(records, EXPECTED) for k,v in want.items())
        except ProviderError as exc:
            row.update(valid=False,http=exc.status_code,error=str(exc),quota=exc.quota_exhausted)
        except Exception as exc:
            row.update(valid=False,error=type(exc).__name__)
        row["seconds"] = round(time.monotonic()-start,3)
        with report.open("a",encoding="utf8") as stream:
            stream.write(json.dumps(row)+"\n")
        print(json.dumps(row), flush=True)
        return row

    async def run(entry):
        if not entry["enabled"] or not entry["credential_configured"]:
            return
        for m in entry["models"]:
            key = entry["provider"]+":"+m["id"]
            if filters and key not in filters: continue
            if entry["provider"]=="nvidia-parse":
                await check(key,"parse",engine.parse_image(IMAGE,"image/png"))
                continue
            text = await check(key,"text",engine.test_connection(key))
            if text.get("http") in (401,402,429) or text.get("quota"): break
            if text.get("http") in (403,404): continue
            if text.get("http") is None and not text["valid"]: break
            if m["capability"]=="vision":
                vision = await check(key,"vision",engine.extract_spec(key,IMAGE,"image/png",PAYLOAD))
                if vision.get("quota") or vision.get("http") in (401,402,429): break
            if m["capability"]=="text" or entry["provider"]=="gemini":
                schema = await check(key,"schema",engine.interpret_guidelines(key,GUIDE))
                if schema.get("quota") or schema.get("http") in (401,402,429): break

    try:
        for entry in engine.model_catalog():
            await run(entry)
    finally:
        await engine.close()

if __name__=="__main__":
    if sys.argv[1:2]!=["--live"]: raise SystemExit("Pass --live to authorize billable synthetic API checks.")
    asyncio.run(main(set(sys.argv[2:])))
