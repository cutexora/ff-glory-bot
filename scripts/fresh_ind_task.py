#!/usr/bin/env python3
"""Generate a fresh IND squad through an India proxy, join the guild, and queue it."""
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))

import db  # noqa: E402

REGION = "IND"
GUILD_ID = "3057315045"
OWNER_USER_ID = 2


async def main() -> int:
    gen_proxy = os.environ.get("GEN_PROXY") or os.environ.get("GLORY_PROXY") or ""
    if gen_proxy:
        os.environ["HTTP_PROXY"] = gen_proxy
        os.environ["HTTPS_PROXY"] = gen_proxy
        print("gen_proxy_set", True)
    print("login_proxy_set", bool(os.environ.get("GLORY_PROXY")))

    import gojox_gen  # noqa: E402
    import app  # noqa: E402
    import nggl_core as nggl  # noqa: E402

    accounts = await gojox_gen.generate_squad(REGION, count=4)
    print("generated", len(accounts))
    regions = [str(a.get("region") or "?") for a in accounts]
    print("regions", regions)
    if len(accounts) != 4 or any(r.upper() != REGION for r in regions):
        print("fresh_generation_region_mismatch")
        return 2

    task = db.create_squad_task(OWNER_USER_ID, REGION, GUILD_ID, "")
    task_id = task["id"]
    db.update_squad_task(
        task_id,
        status="running",
        accounts_json=json.dumps(accounts),
        log_message="[Fresh IND] 4 proxy-generated accounts saved; logging in and joining guild.",
    )
    print("task_created", task_id)

    ready = 0
    last_error = ""
    for idx, acc in enumerate(accounts, 1):
        uid = str(acc.get("uid") or "?")
        try:
            ad = await app.login(acc, force_fresh=True)
            clan_id = str(ad.get("clan_id") or 0)
            region = str(ad.get("region") or "?").upper()
            print(f"login {idx}/4 uid={uid} region={region} member={clan_id == GUILD_ID}")
            acc["jwt"] = ad.get("token", acc.get("jwt", ""))
            if region == REGION:
                acc["url"] = ad.get("server_url") or acc.get("url")
                acc["region"] = REGION
            else:
                print(f"region_mismatch {idx}/4 requested={REGION} got={region}")
            ready += 1
            if clan_id != GUILD_ID:
                ok = await nggl.join_clan(ad["token"], GUILD_ID)
                print(f"join {idx}/4 uid={uid} http_ok={ok}")
                if ok:
                    await asyncio.sleep(2.0)
                    ad2 = await app.login(acc, force_fresh=True)
                    clan2 = str(ad2.get("clan_id") or 0)
                    print(f"verify {idx}/4 uid={uid} member={clan2 == GUILD_ID}")
        except Exception as exc:
            last_error = type(exc).__name__
            print(f"login_failed {idx}/4 uid={uid} {last_error}")

    try:
        import sqlite3
        conn = sqlite3.connect(str(db.DB_PATH), timeout=30)
        conn.execute(
            "UPDATE squad_tasks SET status='cancelled', updated_at=CURRENT_TIMESTAMP "
            "WHERE user_id=? AND id<>? AND status NOT IN ('completed','failed','cancelled')",
            (OWNER_USER_ID, task_id),
        )
        conn.commit()
        conn.close()
    except Exception as exc:
        print("old_task_cancel_failed", type(exc).__name__)

    db.update_squad_task(
        task_id,
        accounts_json=json.dumps(accounts),
        log_message=(
            f"[Fresh IND] {ready}/4 logged in; guild {GUILD_ID}; "
            f"last_error={last_error or 'none'}"
        ),
    )
    print("fresh_done", ready, "/4", "task", task_id)
    try:
        await nggl.client.aclose()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
