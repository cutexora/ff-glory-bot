#!/usr/bin/env python3
"""One-off: send guild join requests for accounts already stored in active tasks."""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))

import db  # noqa: E402


async def main() -> int:
    import app  # noqa: E402
    import nggl_core as nggl  # noqa: E402

    tasks = db.get_all_active_squad_tasks()
    print(f"active_tasks={len(tasks)}")
    for task in tasks:
        task_id = task.get("id")
        guild_id = str(task.get("guild_id") or "").strip()
        accounts = json.loads(task.get("accounts_json") or "[]")
        if not guild_id or not accounts:
            print(f"task={task_id} skip guild={guild_id!r} accounts={len(accounts)}")
            continue
        print(f"task={task_id} guild={guild_id} accounts={len(accounts)}")
        for idx, acc in enumerate(accounts, 1):
            uid = str(acc.get("uid") or "?")
            try:
                ad = await app.login(acc, force_fresh=True)
                clan_id = str(ad.get("clan_id") or 0)
                region = str(ad.get("region") or "?").upper()
                if clan_id == guild_id:
                    print(f"  {idx}/{len(accounts)} uid={uid} region={region} member=yes")
                    continue
                ok = await nggl.join_clan(ad["token"], guild_id)
                print(f"  {idx}/{len(accounts)} uid={uid} region={region} member=no join_http_ok={ok}")
                if ok:
                    await asyncio.sleep(2.0)
                    ad2 = await app.login(acc, force_fresh=True)
                    clan2 = str(ad2.get("clan_id") or 0)
                    print(f"    verify uid={uid} clan_id={clan2} member={'yes' if clan2 == guild_id else 'pending'}")
            except Exception as exc:
                print(f"  {idx}/{len(accounts)} uid={uid} failed={type(exc).__name__}")
    try:
        await nggl.client.aclose()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
