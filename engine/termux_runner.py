"""Direct Termux / terminal runner — no web server, no browser, no webpage.

Real account generation + guild join + 4-bot BR matchmaking + Homer skill.
24-hour auto-stop built in. Run and answer 3 prompts; Ctrl+C stops the squad.
"""

import argparse
import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

_REQUIREMENT_MODULES = {
    "httpx": "httpx",
    "google-play-scraper": "google_play_scraper",
    "pycryptodome": "Crypto",
    "protobuf-decoder": "protobuf_decoder",
    "protobuf": "google.protobuf",
    "requests": "requests",
    "aiohttp": "aiohttp",
    "urllib3": "urllib3",
}


def _ensure_requirements():
    """Pehli baar Termux mein zaroori Python packages install kar do."""
    req = ROOT / "requirements.txt"
    if not req.exists():
        return
    missing = []
    for line in req.read_text(encoding="utf-8").splitlines():
        name = line.strip()
        if not name or name.startswith("#"):
            continue
        module = _REQUIREMENT_MODULES.get(name)
        if module and importlib.util.find_spec(module) is None:
            missing.append(name)
    if not missing:
        return
    print("Installing required packages: " + ", ".join(missing), flush=True)
    try:
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "-r", str(req)],
            cwd=str(ROOT),
            check=False,
        )
    except Exception as exc:
        print(f"Auto-install note: {exc}", flush=True)


_ensure_requirements()

try:
    import crypto_compat
    crypto_compat.ensure_crypto()
except Exception:
    pass

import db
import squad_runner


def _fmt(seconds):
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def _ask(prompt, default=""):
    try:
        value = input(prompt).strip()
    except EOFError:
        value = ""
    return value or default


def _local_user():
    """Web login ki zaroorat nahi — local TERMUX user use karo."""
    conn = db.get_db()
    try:
        row = conn.execute("SELECT id FROM users WHERE username = ?", ("TERMUX",)).fetchone()
    finally:
        conn.close()
    if row:
        return db.get_user_by_id(row["id"])
    user = db.create_user("TERMUX", os.urandom(24).hex(), role="client", initial_tokens=0)
    if not user:
        conn = db.get_db()
        try:
            row = conn.execute("SELECT id FROM users WHERE username = ?", ("TERMUX",)).fetchone()
        finally:
            conn.close()
        user = db.get_user_by_id(row["id"]) if row else None
    if not user:
        raise RuntimeError("Local TERMUX user create nahi ho paya")
    return user


def _stop_worker(task_id):
    info = squad_runner.TELEMETRY.get("running_tasks", {}).get(task_id) or {}
    proc = info.get("proc")
    if proc is not None:
        try:
            if proc.returncode is None:
                proc.terminate()
                time.sleep(0.3)
                if proc.returncode is None:
                    proc.kill()
        except Exception:
            pass


async def _stop_squad(task_id, runner):
    squad_runner.CANCELLED_TASKS.add(task_id)
    _stop_worker(task_id)
    try:
        await asyncio.wait_for(asyncio.shield(runner), timeout=10.0)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        runner.cancel()
        try:
            await runner
        except Exception:
            pass
    except Exception:
        pass
    task = db.get_squad_task(task_id)
    if task and task.get("status") not in ("completed", "failed"):
        db.update_squad_task(
            task_id,
            status="completed",
            log_message="Termux runner stopped by user (Ctrl+C). Squad band kar diya."
        )


def _console_emit(text):
    """Print one complete log line without clobbering the live status line."""
    if sys.stdout.isatty():
        sys.stdout.write("\r\033[2K" + text + "\n")
    else:
        sys.stdout.write(text + "\n")
    sys.stdout.flush()


async def _monitor(task_id, runner):
    last_log = None
    last_status_text = None
    last_status_time = 0.0
    while True:
        task = db.get_squad_task(task_id) or {}
        info = squad_runner.TELEMETRY.get("running_tasks", {}).get(task_id) or {}

        # Lossless live worker logs: har line turant console pe
        try:
            for entry in squad_runner.pop_live_logs(task_id):
                _console_emit(f"[{time.strftime('%H:%M:%S')}] {entry}")
        except Exception:
            pass

        log = task.get("log_message") or ""
        if log and log != last_log:
            # raw worker lines already streamed above; skip duplicate
            if not log.startswith("[24/7 R#"):
                _console_emit(f"[{time.strftime('%H:%M:%S')}] {log}")
            last_log = log

        deadline = info.get("deadline_at")
        if not deadline:
            started = squad_runner._task_started_at(task)
            deadline = started + squad_runner.SQUAD_AUTO_STOP_SECONDS
        remaining = max(0, int(deadline - time.time()))
        status = str(task.get("status") or "starting").upper()
        status_text = (
            f"[TERMUX] {status} | Round {info.get('round', 0)} | "
            f"Glory +{task.get('glory_gained', 0) or 0} | Auto-stop {_fmt(remaining)}"
        )
        now = time.time()
        if sys.stdout.isatty():
            sys.stdout.write("\r\033[2K" + status_text)
            sys.stdout.flush()
        elif status_text != last_status_text and (now - last_status_time) >= 5.0:
            _console_emit(status_text)
            last_status_time = now
        last_status_text = status_text

        if runner.done():
            try:
                for entry in squad_runner.pop_live_logs(task_id):
                    _console_emit(f"[{time.strftime('%H:%M:%S')}] {entry}")
            except Exception:
                pass
            print()
            return
        await asyncio.sleep(0.25)


async def _run(task_id):
    runner = asyncio.create_task(squad_runner.execute_squad_pipeline(task_id))
    try:
        await _monitor(task_id, runner)
    finally:
        if not runner.done():
            print("\nStopping squad safely...")
            await _stop_squad(task_id, runner)
        else:
            try:
                await runner
            except Exception:
                pass

    task = db.get_squad_task(task_id) or {}
    print("\n" + "=" * 62)
    print(f"  Final status : {task.get('status', 'unknown')}")
    print(f"  Total glory  : +{task.get('glory_gained', 0) or 0}")
    print(f"  Last log     : {task.get('log_message', '')}")
    print("=" * 62)


def main():
    parser = argparse.ArgumentParser(
        description="GOJO SQUAD OS — direct Termux runner (no webpage)"
    )
    parser.add_argument("--region", help="Server region, e.g. IND, BD, ID")
    parser.add_argument("--guild", "--guild-id", dest="guild_id", help="Target guild ID (numbers)")
    parser.add_argument("--name", default="", help="Guild display name (optional)")
    parser.add_argument("--hours", type=float, default=None, help="Auto-stop in hours (0 = unlimited). Saved to config.json.")
    parser.add_argument("--config", default=str(ROOT / "config.json"), help="Path to config.json (default: next to script)")
    args = parser.parse_args()

    config_path = Path(args.config)

    def _env_lookup(*names):
        wanted = {n.strip().lower().replace(" ", "_").replace("-", "_") for n in names}
        for key, val in os.environ.items():
            norm = key.strip().lower().replace(" ", "_").replace("-", "_")
            if norm in wanted and str(val).strip():
                return str(val).strip()
        return ""

    def _parse_auto_stop(value, default=24.0):
        raw = str(value).strip().lower()
        if not raw:
            return default
        if raw in ("unlimited", "inf", "infinite", "none", "off", "no", "disabled"):
            return 0.0
        for unit in ("hours", "hour", "hrs", "hr", "h"):
            if raw.endswith(unit):
                raw = raw[: -len(unit)].strip()
                break
        try:
            return abs(float(raw))
        except ValueError:
            print(f"  Invalid auto_stop value '{value}', using 24 hours.")
            return default

    def _load_config(path):
        try:
            if path.is_file():
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    return data
        except Exception as exc:
            print(f"  config.json read error: {exc}")
        return {}

    def _save_config(path, data):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, ensure_ascii=False)
                fh.write("\n")
            os.replace(tmp, path)
            print(f"  Config saved -> {path}")
        except Exception as exc:
            print(f"  config.json write error: {exc}")

    cfg = _load_config(config_path)
    config_dirty = False

    env_auto_stop = _env_lookup("auto_stop", "autostop", "auto stop", "auto-stop", "hours")
    env_guild = _env_lookup("guild_id", "guild id", "guildid", "guild", "clan_id")
    env_region = _env_lookup("region", "server_region", "server")

    # ---- auto_stop: CLI > config.json > env > prompt ----
    if args.hours is not None:
        hours = float(args.hours)
        cfg["auto_stop"] = "unlimited" if hours == 0 else f"{hours:g}h"
        config_dirty = True
    elif cfg.get("auto_stop"):
        hours = _parse_auto_stop(cfg.get("auto_stop"))
    elif env_auto_stop:
        hours = _parse_auto_stop(env_auto_stop)
        cfg["auto_stop"] = env_auto_stop
        config_dirty = True
    else:
        hours = None

    if hours is None:
        print("\n  Auto-stop time choose karo:")
        print("    1) 6 hours")
        print("    2) 12 hours")
        print("    3) 24 hours  [default]")
        print("    4) 48 hours")
        print("    5) Unlimited (no auto-stop)")
        if sys.stdin.isatty():
            choice = input("  Select [3]: ").strip().lower()
        else:
            choice = ""
        mapping = {
            "1": 6.0, "6": 6.0, "6h": 6.0,
            "2": 12.0, "12": 12.0, "12h": 12.0,
            "3": 24.0, "24": 24.0, "24h": 24.0,
            "4": 48.0, "48": 48.0, "48h": 48.0,
            "5": 0.0, "u": 0.0, "unlimited": 0.0, "none": 0.0,
        }
        if not choice:
            hours = 24.0
        elif choice in mapping:
            hours = mapping[choice]
        else:
            hours = _parse_auto_stop(choice)
        cfg["auto_stop"] = "unlimited" if hours == 0 else f"{hours:g}h"
        config_dirty = True

    if hours < 0:
        parser.error("auto_stop must be 0 (unlimited) or greater")

    # ---- region: CLI > config.json > env > prompt ----
    if args.region:
        region = args.region.strip().upper()
        if cfg.get("region") != region:
            cfg["region"] = region
            config_dirty = True
    elif cfg.get("region"):
        region = str(cfg["region"]).strip().upper()
    elif env_region:
        region = env_region.strip().upper()
        cfg["region"] = region
        config_dirty = True
    else:
        region = _ask("Region [IND]: ", "IND").strip().upper()
        cfg["region"] = region
        config_dirty = True

    # ---- guild_id: CLI > config.json > env > prompt ----
    if args.guild_id:
        guild_id = args.guild_id.strip()
        if cfg.get("guild_id") != guild_id:
            cfg["guild_id"] = guild_id
            config_dirty = True
    elif cfg.get("guild_id"):
        guild_id = str(cfg["guild_id"]).strip()
    elif env_guild:
        guild_id = env_guild.strip()
        cfg["guild_id"] = guild_id
        config_dirty = True
    else:
        guild_id = _ask("Guild ID (numbers only): ").strip()

    while not guild_id.isdigit():
        if not sys.stdin.isatty():
            raise SystemExit(f"Guild ID required. Set 'guild_id' in {config_path} (or use --guild 123456)")
        guild_id = _ask("Guild ID (numbers only): ").strip()
    if cfg.get("guild_id") != guild_id:
        cfg["guild_id"] = guild_id
        config_dirty = True

    # ---- guild_name: config.json > CLI > prompt(optional) ----
    guild_name = str(cfg.get("guild_name") or "").strip() or args.name
    if not guild_name and sys.stdin.isatty():
        guild_name = _ask("Guild name (optional): ").strip()
        if guild_name:
            cfg["guild_name"] = guild_name
            config_dirty = True

    if config_dirty:
        cfg.setdefault("region", region)
        cfg.setdefault("guild_id", guild_id)
        cfg.setdefault("auto_stop", cfg.get("auto_stop") or ("unlimited" if hours == 0 else f"{hours:g}h"))
        if guild_name:
            cfg.setdefault("guild_name", guild_name)
        _save_config(config_path, cfg)

    db.init_db()
    if hours == 0:
        squad_runner.SQUAD_AUTO_STOP_SECONDS = 10 * 365 * 24 * 60 * 60
        auto_stop_label = "Unlimited"
    else:
        squad_runner.SQUAD_AUTO_STOP_SECONDS = int(hours * 3600)
        auto_stop_label = _fmt(squad_runner.SQUAD_AUTO_STOP_SECONDS)

    print("\n" + "=" * 62)
    print("  GOJO SQUAD OS — TERMUX DIRECT (NO WEBPAGE)")
    print(f"  Real 4-bot squad | Homer skill | Auto-stop {auto_stop_label}")
    print(f"  Config : {config_path}")
    print("=" * 62)

    user = _local_user()
    task = db.create_squad_task(user["id"], region, guild_id, guild_name or "")
    task_id = task["id"]

    print(f"\n  Region : {region}")
    print(f"  Guild  : {guild_name or ('Guild #' + guild_id)} ({guild_id})")
    print(f"  Limit  : {auto_stop_label} (auto-stop)")
    print("  Stop   : Ctrl+C\n")

    try:
        asyncio.run(_run(task_id))
    except KeyboardInterrupt:
        print("\nStopped by user.")


if __name__ == "__main__":
    main()
