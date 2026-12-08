# Python - telegram_runner.py - Telegram control surface for the Glory engine.
"""Run the Glory squad engine and control it from Telegram.

The engine is intentionally run in-process: squad state is kept in SQLite and
the Telegram handlers can start, inspect, and stop the same asyncio tasks.
"""

import asyncio
import html
import json
import logging
import os
import re
import secrets
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
)

ROOT = Path(__file__).resolve().parent
ENGINE = ROOT / "engine"
sys.path.insert(0, str(ENGINE))
os.chdir(ENGINE)

import db  # noqa: E402
import squad_runner  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("glory-telegram")

DEFAULT_CONFIG = {"region": "IND", "guild_id": "", "guild_name": ""}
try:
    DEFAULT_CONFIG.update(json.loads((ROOT / "config.json").read_text(encoding="utf-8")))
except Exception:
    pass


def _env_ids(name="ADMIN_ID"):
    values = set()
    for part in re.split(r"[,\s]+", os.environ.get(name, "")):
        part = part.strip()
        if part.lstrip("-").isdigit():
            values.add(int(part))
    return values


ADMIN_IDS = _env_ids()
SEED_FILE = Path(os.environ.get("SEED_ACCOUNTS_FILE", str(ENGINE / "seed_accounts.json")))
RUN_MS = int(os.environ.get("RUN_MS", "0") or "0")
TASK_USER_ID = 0


def _ensure_task_user():
    """Create one local engine user for Telegram-launched squads."""
    if not ADMIN_IDS:
        return 0
    telegram_id = sorted(ADMIN_IDS)[0]
    username = f"tg_{telegram_id}"
    conn = db.get_db()
    try:
        row = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        if row:
            return int(row["id"])
    finally:
        conn.close()
    user = db.create_user(username, secrets.token_hex(24), role="admin", initial_tokens=99999)
    return int(user["id"]) if user else 0


def _esc(value):
    return html.escape(str(value or ""))


def _is_admin(update: Update):
    user = update.effective_user
    return bool(user and user.id in ADMIN_IDS)


async def _deny(update: Update):
    user = update.effective_user
    await update.effective_message.reply_text(
        "Admin only.\nYour Telegram ID: {}\nAdd it to the ADMIN_ID secret.".format(
            user.id if user else "unknown"
        )
    )


def _load_seed_groups():
    """Return a list of four-account seed squads from the JSON secret file."""
    try:
        raw = json.loads(SEED_FILE.read_text(encoding="utf-8"))
    except Exception as exc:
        log.warning("seed file unavailable: %s", exc)
        return []

    groups = []
    if isinstance(raw, dict) and isinstance(raw.get("groups"), list):
        groups = raw["groups"]
    elif isinstance(raw, list):
        if raw and all(isinstance(x, list) for x in raw):
            groups = raw
        elif raw and all(isinstance(x, dict) for x in raw):
            groups = [raw[i:i + 4] for i in range(0, len(raw), 4)]

    cleaned = []
    for group in groups:
        if not isinstance(group, list):
            continue
        accounts = []
        for item in group[:4]:
            if not isinstance(item, dict):
                continue
            uid = str(item.get("uid") or "").strip()
            password = item.get("password") or item.get("pass") or item.get("auth_password")
            if not uid or not password:
                continue
            accounts.append({
                "uid": uid,
                "password": str(password),
                "pass": str(password),
                "name": item.get("name") or item.get("nickname") or f"GOJO_{uid[-4:]}",
                "region": (item.get("region") or DEFAULT_CONFIG["region"]).upper(),
                "platform": int(item.get("platform") or 4),
                "slot": len(accounts) + 1,
                "is_leader": len(accounts) == 0,
            })
        if len(accounts) == 4:
            cleaned.append(accounts)
    return cleaned


def _active_uids():
    used = set()
    for task in db.get_all_active_squad_tasks():
        try:
            accounts = json.loads(task.get("accounts_json") or "[]")
        except Exception:
            accounts = []
        for account in accounts:
            if isinstance(account, dict) and account.get("uid"):
                used.add(str(account["uid"]))
    return used


def _free_seed_group():
    used = _active_uids()
    for group in _load_seed_groups():
        if not any(str(a["uid"]) in used for a in group):
            return group
    return None


def _fmt_uptime(task):
    raw = task.get("created_at")
    if not raw:
        return "00:00:00"
    try:
        started = datetime.strptime(str(raw), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except Exception:
        return "00:00:00"
    seconds = max(0, int(time.time() - started))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _task_summary(task, detailed=False):
    tid = task.get("id")
    live = squad_runner.TELEMETRY.get("running_tasks", {}).get(tid, {})
    status = task.get("status") or "?"
    guild = task.get("guild_name") or f"Guild #{task.get('guild_id', '?')}"
    glory = int(task.get("glory_gained") or 0)
    round_no = live.get("round", "-")
    line = (
        f"<b>#{tid}</b> <code>{_esc(status)}</code>\n"
        f"  Guild: {_esc(guild)} (<code>{_esc(task.get('guild_id'))}</code>)\n"
        f"  Region: {_esc(task.get('region'))} | Glory: <b>+{glory}</b> | Round: {_esc(round_no)}\n"
        f"  Uptime: {_esc(_fmt_uptime(task))} | Accounts: {len(json.loads(task.get('accounts_json') or '[]'))}"
    )
    if detailed:
        line += f"\n  Last: <code>{_esc((task.get('log_message') or '')[-500:])}</code>"
    return line


def _status_text():
    tasks = db.get_all_active_squad_tasks()
    total_glory = sum(int(t.get("glory_gained") or 0) for t in tasks)
    total_bots = sum(len(json.loads(t.get("accounts_json") or "[]")) for t in tasks)
    lines = [
        "<b>GLORY CONTROL</b>",
        f"Active squads: <b>{len(tasks)}</b>",
        f"Active bots: <b>{total_bots}</b>",
        f"Glory this session: <b>+{total_glory}</b>",
        "",
    ]
    if tasks:
        lines.extend(_task_summary(t) for t in tasks[:10])
    else:
        lines.append("No active squads.")
    return "\n\n".join(lines)


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "Glory Control is online.\n\n"
        "/status - live squads and glory\n"
        "/launch - start a seeded squad\n"
        "/stop &lt;id&gt; - stop and delete one squad\n"
        "/stopall - stop and delete every active squad\n"
        "/logs &lt;id&gt; - recent match logs\n"
        "/seed - seed squad availability\n"
        "/id - your Telegram ID\n"
        "/help - all commands"
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "<b>Commands</b>\n"
        "/status - live squads and glory\n"
        "/squads - compact squad list\n"
        "/launch [region] [guild_id] [guild_name] - start a seeded 4-bot squad\n"
        "/stop &lt;id&gt; - stop and delete a squad\n"
        "/stopall - stop all active squads\n"
        "/logs &lt;id&gt; - last logs for a squad\n"
        "/glory - total active glory\n"
        "/seed - seed squad availability\n"
        "/config - current default region and guild\n"
        "/id - your Telegram ID\n"
        "/ping - bot latency\n\n"
        "Only the ADMIN_ID account can run control commands."
    )


async def id_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    chat = update.effective_chat
    await update.effective_message.reply_text(
        f"User ID: <code>{user.id if user else '?'}</code>\n"
        f"Chat ID: <code>{chat.id if chat else '?'}</code>",
        parse_mode="HTML",
    )


async def ping_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    start = time.monotonic()
    msg = await update.effective_message.reply_text("Pinging...")
    ms = int((time.monotonic() - start) * 1000)
    await msg.edit_text(f"Pong. {ms} ms")


async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return await _deny(update)
    await update.effective_message.reply_text(_status_text(), parse_mode="HTML")


async def squads_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return await _deny(update)
    tasks = db.get_all_active_squad_tasks()
    if not tasks:
        return await update.effective_message.reply_text("No active squads.")
    text = "\n\n".join(_task_summary(t) for t in tasks[:20])
    await update.effective_message.reply_text(text, parse_mode="HTML")


async def glory_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return await _deny(update)
    tasks = db.get_all_active_squad_tasks()
    total = sum(int(t.get("glory_gained") or 0) for t in tasks)
    await update.effective_message.reply_text(
        f"Active glory: <b>+{total}</b>\nActive squads: <b>{len(tasks)}</b>",
        parse_mode="HTML",
    )


async def seed_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return await _deny(update)
    groups = _load_seed_groups()
    used = _active_uids()
    free = [g for g in groups if not any(str(a["uid"]) in used for a in g)]
    await update.effective_message.reply_text(
        f"Seed squads: <b>{len(groups)}</b>\nFree now: <b>{len(free)}</b>",
        parse_mode="HTML",
    )


async def config_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return await _deny(update)
    await update.effective_message.reply_text(
        f"Default region: <code>{_esc(DEFAULT_CONFIG.get('region'))}</code>\n"
        f"Default guild: <code>{_esc(DEFAULT_CONFIG.get('guild_id'))}</code>\n"
        f"Guild name: <code>{_esc(DEFAULT_CONFIG.get('guild_name'))}</code>",
        parse_mode="HTML",
    )


async def launch_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return await _deny(update)
    if not TASK_USER_ID:
        return await update.effective_message.reply_text("ADMIN_ID is not configured.")

    args = list(context.args or [])
    region = (args[0].upper() if len(args) >= 1 else DEFAULT_CONFIG.get("region", "IND"))
    guild_id = str(args[1] if len(args) >= 2 else DEFAULT_CONFIG.get("guild_id", ""))
    guild_name = " ".join(args[2:]) if len(args) >= 3 else DEFAULT_CONFIG.get("guild_name", "")

    if not re.fullmatch(r"\d+", guild_id or ""):
        return await update.effective_message.reply_text(
            "Guild ID must be numeric.\nUsage: /launch [region] [guild_id] [guild_name]"
        )

    group = _free_seed_group()
    if group is None:
        return await update.effective_message.reply_text(
            "No free seed squad available. Use /seed to inspect, or stop an old squad first."
        )

    task = db.create_squad_task(TASK_USER_ID, region, guild_id, guild_name)
    task_id = task["id"]
    db.update_squad_task(
        task_id,
        status="matching",
        accounts_json=json.dumps(group),
        log_message="Telegram: seeded 4-bot squad loaded. Starting match loop...",
    )
    asyncio.create_task(squad_runner.execute_squad_pipeline(task_id))

    uids = ", ".join(f"<code>{_esc(a['uid'])}</code>" for a in group)
    await update.effective_message.reply_text(
        f"Squad <b>#{task_id}</b> launched.\n"
        f"Region: <code>{_esc(region)}</code>\n"
        f"Guild: {_esc(guild_name or guild_id)} (<code>{_esc(guild_id)}</code>)\n"
        f"Seed UIDs: {uids}",
        parse_mode="HTML",
    )


async def stop_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return await _deny(update)
    if not context.args or not context.args[0].isdigit():
        return await update.effective_message.reply_text("Usage: /stop <task_id>")
    task_id = int(context.args[0])
    await squad_runner.delete_squad(task_id)
    await update.effective_message.reply_text(f"Squad #{task_id} stopped and deleted.")


async def stopall_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return await _deny(update)
    tasks = db.get_all_active_squad_tasks()
    for task in tasks:
        try:
            await squad_runner.delete_squad(task["id"])
        except Exception as exc:
            log.warning("stopall %s: %s", task.get("id"), exc)
    await update.effective_message.reply_text(f"Stopped {len(tasks)} active squad(s).")


async def logs_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return await _deny(update)
    if not context.args or not context.args[0].isdigit():
        return await update.effective_message.reply_text("Usage: /logs <task_id>")
    task_id = int(context.args[0])
    task = db.get_squad_task(task_id)
    if not task:
        return await update.effective_message.reply_text(f"Squad #{task_id} not found.")
    live = squad_runner.LIVE_LOGS.get(task_id, [])
    lines = list(live[-12:]) or [task.get("log_message") or "No logs yet."]
    text = "\n".join(_esc(line) for line in lines)
    await update.effective_message.reply_text(
        f"<b>Squad #{task_id}</b>\n<pre>{text[-3500:]}</pre>",
        parse_mode="HTML",
    )


async def post_init(app: Application):
    global TASK_USER_ID
    db.init_db()
    TASK_USER_ID = _ensure_task_user()
    asyncio.create_task(squad_runner.resume_all_active_squads())
    if RUN_MS > 0:
        async def stopper():
            await asyncio.sleep(RUN_MS / 1000)
            log.info("RUN_MS reached; stopping Telegram runner.")
            await app.stop()

        app.create_task(stopper())


def main():
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not token:
        log.error("BOT_TOKEN is missing.")
        return 1
    if not ADMIN_IDS:
        log.warning("ADMIN_ID is empty; control commands will be denied.")

    app = Application.builder().token(token).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("id", id_cmd))
    app.add_handler(CommandHandler("ping", ping_cmd))
    app.add_handler(CommandHandler("status", status_cmd))
    app.add_handler(CommandHandler("squads", squads_cmd))
    app.add_handler(CommandHandler("glory", glory_cmd))
    app.add_handler(CommandHandler("seed", seed_cmd))
    app.add_handler(CommandHandler("config", config_cmd))
    app.add_handler(CommandHandler("launch", launch_cmd))
    app.add_handler(CommandHandler("stop", stop_cmd))
    app.add_handler(CommandHandler("stopall", stopall_cmd))
    app.add_handler(CommandHandler("logs", logs_cmd))
    log.info("Starting Telegram polling.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
