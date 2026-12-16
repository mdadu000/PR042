"""Recompile an existing saved guideline and reference locally. Does not start workers."""
import argparse
import asyncio
import json
import sqlite3
import sys
import time
from pathlib import Path

from starlette.datastructures import UploadFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"backend"))
from app.batches import BatchService
from app.config import get_settings
from app.projects import PROJECT_SQL, prepare, sha


async def recover(args):
    start = time.perf_counter()
    cfg = get_settings()
    service = BatchService(cfg, None)
    with sqlite3.connect(cfg.database_path) as db:
        if args.backup:
            if args.backup.exists():
                raise ValueError("Select a new backup path.")
            with sqlite3.connect(args.backup) as backup:
                db.backup(backup)
        db.executescript(PROJECT_SQL)
        before = db.execute("SELECT count(*) FROM usage").fetchone()[0]
    guide=args.guideline.resolve()
    digest=sha(guide)
    if guide.parent!=(cfg.storage_dir/"guidelines"/"originals").resolve() or not guide.name.startswith(digest+"-"):
        raise ValueError("Select the checksum-prefixed preserved guideline original.")
    with args.reference.open("rb") as file:
        ref = UploadFile(file,filename=args.reference.name)
        p=await prepare(service,args.name,ref_file=ref,selected=args.specification,
                        stored={"guideline":{"name":guide.name[65:],"sha256":digest}})
    with sqlite3.connect(cfg.database_path) as db:
        after = db.execute("SELECT count(*) FROM usage").fetchone()[0]
    print(json.dumps({"version":p["version"],"project":p["name"],"status":p["status"],
        "columns":len(p["template"]["columns"]), "unresolved":[k for k,v in p["mappings"].items() if not v],
        "checkpoints":p["checkpoint_count"],"scoped":sum(c["applied"] for c in p["guide"]["checkpoints"]),
        "classifications":list(p["guide"]["classification"]),"placements":len(p["guide"]["placements"]),
        "new_usage_rows":after-before, "seconds":round(time.perf_counter()-start,2)},indent=2))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("guideline",type=Path)
    parser.add_argument("reference",type=Path)
    parser.add_argument("specification")
    parser.add_argument("name")
    parser.add_argument("--backup",type=Path)
    asyncio.run(recover(parser.parse_args()))
