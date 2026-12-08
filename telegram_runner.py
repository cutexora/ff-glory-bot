#!/usr/bin/env python3
# Python - telegram_runner.py - Telegram command surface for the Glory engine.

"""Run the Glory squad engine and control it from Telegram.

Telegram identity is the only login. Each Telegram user gets a local engine user
keyed by Telegram ID. Squads generate fresh Garena accounts through the engine
instead of loading seed accounts.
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

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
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

SERVERS = [
    ("IND", "🇮🇳 India"),
    ("BR", "🇧🇷 Brazil"),
    ("US", "🇺🇸 North America"),
    ("ID", "🇮🇩 Indonesia"),
    ("TH", "🇹🇭 Thailand"),
    ("ME", "🇸🇦 Middle East"),
    ("EUROPE", "🇪🇺 Europe"),
    ("VN", "🇻🇳 Vietnam"),
    ("BD", "🇧🇩 Bangladesh"),
    ("PK", "🇵🇰 Pakistan"),
]
SERVER_CODES = {code for code, _ in SERVERS}

RUN_MS = int(os.environ.get("RUN_MS", "0") or "0")
PENDING_LAUNCH = {}


def _env_ids(name="ADMIN_ID"):
    values = set()
    for part in re.split(r"[,\s]+", os.environ.get(name, "")):
        part = part.strip()
        if part.lstrip("-").isdigit():
            values.add(int(part))
    return values


ADMIN_IDS = _env_ids()


def _is_admin(update: Update):
    user = update.effective_user
    return bool(user and user.id in ADMIN_IDS)


def _esc(value):
    return html.escape(str(value or ""))


def _parse_accounts(task):
    try:
        accounts = json.loads(task.get("accounts_json") or "[]")
        return accounts if isinstance(accounts, list) else []
    except Exception:
        return []


def _find_user(username):
    conn = db.get_db()
    try:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _ensure_user(update: Update):
    tg_user = update.effective_user
    if not tg_user:
        return None
    username = f"tg_{tg_user.id}"
    user = _find_user(username)
    if not user:
        user = db.create_user(
            username,
            secrets.token_hex(24),
            role="admin" if _is_admin(update) else "client",
            initial_tokens=0,
        )
        user = dict(user) if user else None
    elif _is_admin(update) and user.get("role") != "admin":
        conn = db.get_db()
        try:
            conn.execute("UPDATE users SET role = 'admin' WHERE id = ?", (user["id"],))
            conn.commit()
        finally:
            conn.close()
        user["role"] = "admin"
    return db.get_user_by_id(user["id"]) if user else None


def _credit_text(update: Update, user):
    if _is_admin(update) or (user and user.get("role") == "admin" and _is_admin(update)):
        return "♾️Unlimited"
    return str(int((user or {}).get("tokens") or 0))


def _visible_tasks(update: Update):
    if _is_admin(update):
        return db.get_all_active_squad_tasks()
    user = _ensure_user(update)
    if not user:
        return []
    return [
        task
        for task in db.get_user_squad_tasks(user["id"])
        if task.get("status") not in ("completed", "failed", "deleted", "cancelled")
    ]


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
        f"  Uptime: {_esc(_fmt_uptime(task))} | Accounts: {len(_parse_accounts(task))}"
    )
    if detailed:
        line += f"\n  Last: <code>{_esc((task.get('log_message') or '')[-500:])}</code>"
    return line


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


def _status_text(update: Update):
    tasks = _visible_tasks(update)
    total_glory = sum(int(t.get("glory_gained") or 0) for t in tasks)
    total_bots = sum(len(_parse_accounts(t)) for t in tasks)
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


async def _deny_admin(update: Update):
    user = update.effective_user
    await update.effective_message.reply_text(
        "Admin only.\nYour Telegram ID: {}\nAdd it to the ADMIN_ID secret.".format(
            user.id if user else "unknown"
        )
    )


def _welcome_text(update: Update, user):
    tg_user = update.effective_user
    name = tg_user.full_name or tg_user.first_name or "User"
    credit = _credit_text(update, user)
    return (
        "✅ 𝐖𝐄𝐋𝐂𝐎𝐌𝐄 𝐆𝐔𝐈𝐋𝐃 𝐆𝐋𝐎𝐑𝐘\n"
        "❋━━━━━━━━━━━━━━━━━━❊\n\n"
        f"👤 𝐍𝐚𝐦𝐞 : {_esc(name)}\n"
        f"🆔 𝐔𝐬𝐞𝐫 𝐈𝐃 : <code>{tg_user.id}</code>\n"
        f"💳 𝐂𝐫𝐞𝐝𝐢𝐭 : <b>{credit}</b>\n"
        "🆘 𝐇𝐞𝐥𝐩 : /help\n\n"
        "━━━━━━━━━━━━━━━━━━❊"
    )


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    PENDING_LAUNCH.pop(update.effective_user.id, None)
    user = _ensure_user(update)
    await update.effective_message.reply_text(_welcome_text(update, user), parse_mode="HTML")


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = _ensure_user(update)
    credit = _credit_text(update, user)
    await update.effective_message.reply_text(
        "<b>Commands</b>\n"
        "/start - welcome and credit\n"
        "/launch - pick server, guild ID, optional guild name\n"
        "/launch ind 3057315045 - quick launch\n"
        "/status - active squads and glory\n"
        "/squads - compact squad list\n"
        "/glory - active glory\n"
        "/logs &lt;id&gt; - last logs for your squad\n"
        "/stop &lt;id&gt; - stop one squad\n"
        "/stopall - stop your active squads\n"
        "/id - your Telegram ID\n"
        "/ping - bot latency\n\n"
        f"Your credit: <b>{credit}</b>",
        parse_mode="HTML",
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
    _ensure_user(update)
    await update.effective_message.reply_text(_status_text(update), parse_mode="HTML")


async def squads_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    _ensure_user(update)
    tasks = _visible_tasks(update)
    if not tasks:
        return await update.effective_message.reply_text("No active squads.")
    text = "\n\n".join(_task_summary(t) for t in tasks[:20])
    await update.effective_message.reply_text(text, parse_mode="HTML")


async def glory_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    _ensure_user(update)
    tasks = _visible_tasks(update)
    total = sum(int(t.get("glory_gained") or 0) for t in tasks)
    await update.effective_message.reply_text(
        f"Active glory: <b>+{total}</b>\nActive squads: <b>{len(tasks)}</b>",
        parse_mode="HTML",
    )


async def config_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return await _deny_admin(update)
    await update.effective_message.reply_text(
        f"Default region: <code>{_esc(DEFAULT_CONFIG.get('region'))}</code>\n"
        f"Default guild: <code>{_esc(DEFAULT_CONFIG.get('guild_id'))}</code>\n"
        f"Guild name: <code>{_esc(DEFAULT_CONFIG.get('guild_name'))}</code>",
        parse_mode="HTML",
    )


def _server_keyboard():
    buttons = [
        [InlineKeyboardButton(label, callback_data=f"srv:{code}")]
        for code, label in SERVERS
    ]
    return InlineKeyboardMarkup(buttons)


async def _ask_server(update: Update):
    await update.effective_message.reply_text(
        "<b>Server select karo</b>\nFresh 4-bot squad ke liye server choose karo.",
        parse_mode="HTML",
        reply_markup=_server_keyboard(),
    )


async def server_selected(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.data or not query.data.startswith("srv:"):
        return
    await query.answer()
    region = query.data.split(":", 1)[1].upper()
    if region not in SERVER_CODES:
        return
    PENDING_LAUNCH[query.from_user.id] = {"region": region, "step": "guild_id"}
    text = f"Server: <b>{_esc(region)}</b>\nGuild ID bhejo (sirf numbers)."
    try:
        await query.edit_message_text(text, parse_mode="HTML")
    except Exception:
        await query.message.reply_text(text, parse_mode="HTML")


async def _launch_squad(update: Update, region, guild_id, guild_name, context):
    user = _ensure_user(update)
    if not user:
        return await update.effective_message.reply_text("User setup failed.")
    if not _is_admin(update) and int(user.get("tokens") or 0) < 1:
        return await update.effective_message.reply_text(
            "Credit 0 hai. Squad launch ke liye kam se kam 1 credit chahiye.",
            parse_mode="HTML",
        )
    try:
        task = db.create_squad_task(user["id"], region, guild_id, guild_name or "")
    except Exception as exc:
        return await update.effective_message.reply_text(f"Launch failed: {exc}")

    if not _is_admin(update):
        db.update_user_tokens(user["id"], -1)

    db.update_squad_task(
        task["id"],
        status="generating",
        log_message="Fresh Garena account generation starting...",
    )
    asyncio.create_task(squad_runner.execute_squad_pipeline(task["id"]))

    msg = await update.effective_message.reply_text(
        f"Squad <b>#{task['id']}</b> starting.\n"
        f"Server: <code>{_esc(region)}</code>\n"
        f"Guild: {_esc(guild_name or task['guild_name'])} (<code>{_esc(guild_id)}</code>)\n"
        "Fresh account generation → guild join → matchmaking/Homer",
        parse_mode="HTML",
    )
    asyncio.create_task(_watch_launch_progress(context.bot, msg.chat_id, msg.message_id, task["id"]))


async def _watch_launch_progress(bot, chat_id, message_id, task_id):
    last_text = ""
    for _ in range(120):
        await asyncio.sleep(3)
        task = db.get_squad_task(task_id)
        if not task:
            return
        status = str(task.get("status") or "pending")
        accounts = _parse_accounts(task)
        count = len(accounts)
        if status in ("pending", "generating"):
            stage = "1. Fresh account generation"
        elif status == "joining":
            stage = "2. Guild join"
        elif status in ("matching", "running"):
            stage = "3. Matchmaking / Homer"
        elif status == "failed":
            stage = "Failed"
        elif status == "completed":
            stage = "Completed"
        else:
            stage = status.upper()
        text = (
            f"<b>Squad #{task_id}</b>\n"
            f"{_esc(stage)}\n"
            f"Accounts: <b>{count}/4</b>\n"
            f"Status: <code>{_esc(status)}</code>\n"
            f"Glory: <b>+{int(task.get('glory_gained') or 0)}</b>"
        )
        if text != last_text:
            last_text = text
            try:
                await bot.edit_message_text(
                    text,
                    chat_id=chat_id,
                    message_id=message_id,
                    parse_mode="HTML",
                )
            except Exception:
                pass
        if status in ("running", "failed", "completed"):
            break


async def launch_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = _ensure_user(update)
    if not user:
        return await update.effective_message.reply_text("User setup failed.")

    args = list(context.args or [])
    if not args:
        PENDING_LAUNCH[update.effective_user.id] = {"step": "server"}
        return await _ask_server(update)

    region = args[0].upper()
    if region not in SERVER_CODES:
        return await update.effective_message.reply_text(
            f"Invalid server. Use one of: {', '.join(sorted(SERVER_CODES))}"
        )
    if len(args) < 2:
        PENDING_LAUNCH[update.effective_user.id] = {"region": region, "step": "guild_id"}
        return await update.effective_message.reply_text(
            f"Server: <b>{_esc(region)}</b>\nGuild ID bhejo (sirf numbers).",
            parse_mode="HTML",
        )
    guild_id = args[1].strip()
    if not re.fullmatch(r"\d+", guild_id):
        return await update.effective_message.reply_text(
            "Guild ID numeric hona chahiye.\nExample: /launch ind 3057315045"
        )
    guild_name = " ".join(args[2:]).strip()
    if guild_name == "0":
        guild_name = ""
    PENDING_LAUNCH.pop(update.effective_user.id, None)
    await _launch_squad(update, region, guild_id, guild_name, context)


async def launch_text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    state = PENDING_LAUNCH.get(user.id)
    if not state:
        return
    text = (update.effective_message.text or "").strip()
    if not text:
        return

    if state.get("step") == "guild_id":
        if not re.fullmatch(r"\d+", text):
            return await update.effective_message.reply_text(
                "Guild ID numeric hona chahiye. Dobara bhejo."
            )
        state["guild_id"] = text
        state["step"] = "guild_name"
        return await update.effective_message.reply_text(
            "Guild Name bhejo (optional).\nSkip karne ke liye <b>0</b> bhejo.",
            parse_mode="HTML",
        )

    if state.get("step") == "guild_name":
        guild_name = "" if text == "0" else text
        region = state.get("region")
        guild_id = state.get("guild_id")
        PENDING_LAUNCH.pop(user.id, None)
        if not region or not guild_id:
            return await update.effective_message.reply_text("Launch state expired. /launch dobara bhejo.")
        return await _launch_squad(update, region, guild_id, guild_name, context)


def _owned_task(update: Update, task_id):
    task = db.get_squad_task(task_id)
    if not task:
        return None, "Squad not found."
    if _is_admin(update):
        return task, None
    user = _ensure_user(update)
    if not user or task.get("user_id") != user["id"]:
        return None, "Ye squad tumhara nahi hai."
    return task, None


async def stop_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args or not context.args[0].isdigit():
        return await update.effective_message.reply_text("Usage: /stop <task_id>")
    task, error = _owned_task(update, int(context.args[0]))
    if error:
        return await update.effective_message.reply_text(error)
    await squad_runner.delete_squad(task["id"])
    await update.effective_message.reply_text(f"Squad #{task['id']} stopped and deleted.")


async def stopall_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tasks = _visible_tasks(update)
    for task in tasks:
        try:
            await squad_runner.delete_squad(task["id"])
        except Exception as exc:
            log.warning("stopall %s: %s", task.get("id"), exc)
    await update.effective_message.reply_text(f"Stopped {len(tasks)} active squad(s).")


async def logs_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args or not context.args[0].isdigit():
        return await update.effective_message.reply_text("Usage: /logs <task_id>")
    task, error = _owned_task(update, int(context.args[0]))
    if error:
        return await update.effective_message.reply_text(error)
    live = squad_runner.LIVE_LOGS.get(task["id"], [])
    lines = list(live[-12:]) or [task.get("log_message") or "No logs yet."]
    text = "\n".join(_esc(line) for line in lines)
    await update.effective_message.reply_text(
        f"<b>Squad #{task['id']}</b>\n<pre>{text[-3500:]}</pre>",
        parse_mode="HTML",
    )


async def post_init(app: Application):
    db.init_db()
    PENDING_LAUNCH.clear()
    asyncio.create_task(squad_runner.resume_all_active_squads())
    if RUN_MS > 0:
        async def stopper():
            await asyncio.sleep(RUN_MS / 1000)
            log.info("RUN_MS reached; stopping Telegram runner.")
            await app.stop()

        asyncio.create_task(stopper())


def main():
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not token:
        log.error("BOT_TOKEN is missing.")
        return 1
    if not ADMIN_IDS:
        log.warning("ADMIN_ID is empty; admin-only commands will be denied.")

    app = Application.builder().token(token).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("id", id_cmd))
    app.add_handler(CommandHandler("ping", ping_cmd))
    app.add_handler(CommandHandler("status", status_cmd))
    app.add_handler(CommandHandler("squads", squads_cmd))
    app.add_handler(CommandHandler("glory", glory_cmd))
    app.add_handler(CommandHandler("config", config_cmd))
    app.add_handler(CommandHandler("launch", launch_cmd))
    app.add_handler(CommandHandler("stop", stop_cmd))
    app.add_handler(CommandHandler("stopall", stopall_cmd))
    app.add_handler(CommandHandler("logs", logs_cmd))
    app.add_handler(CallbackQueryHandler(server_selected, pattern=r"^srv:"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, launch_text_handler))
    log.info("Starting Telegram polling.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
