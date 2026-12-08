#!/usr/bin/env python3
"""Force a freshly generated task onto the India server, then join its guild."""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))

gen_proxy = os.environ.get("GEN_PROXY") or ""
if gen_proxy:
    os.environ["HTTP_PROXY"] = gen_proxy
    os.environ["HTTPS_PROXY"] = gen_proxy

import db  # noqa: E402

REGION = "IND"
GUILD_ID = "3057315045"


async def main() -> int:
    import gojox_gen  # noqa: E402
    import app  # noqa: E402
    import nggl_core as nggl  # noqa: E402

    gojox_gen.set_server_region(REGION)
    task = db.get_squad_task(13)
    if not task:
        print("task_13_missing")
        return 2
    accounts = json.loads(task.get("accounts_json") or "[]")
    print("task", task["id"], "accounts", len(accounts))
    fixed = 0
    for idx, acc in enumerate(accounts, 1):
        uid = str(acc.get("uid") or "?")
        try:
            url = str(acc.get("url") or "")
            if "client.ind.freefiremobile.com" not in url:
                ok = await asyncio.to_thread(
                    gojox_gen._choose_region_sync, REGION, acc.get("jwt", ""), int(time.time()))
                print(f"choose {idx}/{len(accounts)} uid={uid} ok={ok} old_url={url}")
            ad = await app.login(acc, force_fresh=True)
            region = str(ad.get("region") or "?").upper()
            srv = str(ad.get("server_url") or "")
            print(f"login {idx}/{len(accounts)} uid={uid} region={region} url={srv}")
            if region == REGION and "client.ind.freefiremobile.com" in srv:
                acc["region"] = REGION
                acc["url"] = srv
                acc["jwt"] = ad.get("token", acc.get("jwt", ""))
                fixed += 1
                if str(ad.get("clan_id") or 0) != GUILD_ID:
                    ok = await nggl.join_clan(ad["token"], GUILD_ID)
                    print(f"join {idx}/{len(accounts)} uid={uid} http_ok={ok}")
        except Exception as exc:
            print(f"failed {idx}/{len(accounts)} uid={uid} {type(exc).__name__}")
    db.update_squad_task(
        13,
        accounts_json=json.dumps(accounts),
        log_message=f"[Fresh IND] region fix {fixed}/{len(accounts)} on IND server; guild {GUILD_ID}",
    )
    print("fixed", fixed, "/", len(accounts))
    try:
        await nggl.client.aclose()
    except Exception:
        pass
    return 0 if fixed else 3


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
