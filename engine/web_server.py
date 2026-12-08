"""FastAPI Web Server for GOJO Squad OS.
Provides REST APIs for Auth, Client Panel, Coupon Engine, and Admin Command Center.
"""

import os
import sys
try:
    import psutil
except Exception:
    psutil = None
import json
import time
import asyncio
from pathlib import Path
from typing import Optional, List
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Header, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

try:
    import crypto_compat
    crypto_compat.ensure_crypto()
except Exception:
    pass

import db
import squad_runner

@asynccontextmanager
async def lifespan(app: FastAPI):
    print("🚀 [STARTUP] Initializing database and auto-resuming 24/7 squads...")
    db.init_db()
    if psutil:
        try:
            psutil.cpu_percent(interval=None)  # Seed CPU measurement
        except Exception:
            pass
    asyncio.create_task(squad_runner.resume_all_active_squads())
    yield
    print("🛑 [SHUTDOWN] Web server shutting down gracefully...")

app = FastAPI(title="GOJO SQUAD OS", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Serve static files
STATIC_DIR = ROOT.parent / "static"
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/sw.js")
def service_worker():
    return HTMLResponse("", media_type="application/javascript")


@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)


# Pydantic Request Models
class RegisterRequest(BaseModel):
    username: str
    password: str

class LoginRequest(BaseModel):
    username: str
    password: str

class LaunchSquadRequest(BaseModel):
    region: str
    guild_id: str
    guild_name: Optional[str] = ""

class UpdateGuildNameRequest(BaseModel):
    guild_name: str

class ConvertPointsRequest(BaseModel):
    points: int

class RedeemCouponRequest(BaseModel):
    code: str

class AdjustTokensRequest(BaseModel):
    delta: int

class SetTokensRequest(BaseModel):
    tokens: int

class ResetPasswordRequest(BaseModel):
    new_password: str

class BulkCouponRequest(BaseModel):
    count: int = 10
    points_each: int = 5
    prefix: str = "GOJO"


# ═══════════════ SECURITY & BRUTE-FORCE RATE LIMITER ═══════════════
FAILED_LOGIN_ATTEMPTS = {}  # ip -> {"count": int, "locked_until": float}
ADMIN_REQUEST_LOG = {}      # ip -> [timestamps]

def check_login_rate_limit(client_ip: str):
    now = time.time()
    # Auto-prune expired IP entries older than 30 minutes to prevent memory leaks
    expired = [ip for ip, d in list(FAILED_LOGIN_ATTEMPTS.items()) if d.get("locked_until", 0) < now and now - d.get("last_attempt", now) > 1800]
    for ip in expired:
        FAILED_LOGIN_ATTEMPTS.pop(ip, None)

    info = FAILED_LOGIN_ATTEMPTS.get(client_ip)
    if info:
        if info.get("locked_until", 0) > now:
            remaining = int(info["locked_until"] - now)
            raise HTTPException(
                status_code=429,
                detail=f"Security Alert: Too many failed login attempts! IP locked for {remaining} seconds."
            )
        elif now > info.get("locked_until", 0) and info.get("locked_until", 0) > 0:
            FAILED_LOGIN_ATTEMPTS.pop(client_ip, None)


def record_failed_login(client_ip: str):
    now = time.time()
    info = FAILED_LOGIN_ATTEMPTS.setdefault(client_ip, {"count": 0, "locked_until": 0, "last_attempt": now})
    info["count"] += 1
    info["last_attempt"] = now
    if info["count"] >= 5:
        info["locked_until"] = now + 900  # 15 min lockout
        print(f"🚨 [SECURITY ALERT] IP {client_ip} LOCKED for 15 minutes due to 5 failed attempts!")


def clear_failed_login(client_ip: str):
    FAILED_LOGIN_ATTEMPTS.pop(client_ip, None)


# Cryptographic Session Auth Dependency (Anti-Cracking / Anti-ID Manipulation)
def get_current_user(authorization: Optional[str] = Header(None)):
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing Authorization Header")
    token = authorization.replace("Bearer ", "").strip()
    if not token or len(token) < 16:
        raise HTTPException(status_code=401, detail="Invalid session token")

    # Strict cryptographic session token lookup (prevents ID brute force / integer manipulation)
    user = db.get_user_by_session_token(token)
    if user:
        return user

    raise HTTPException(status_code=401, detail="Invalid or expired session token. Please re-authenticate.")


def require_admin(request: Request, user: dict = Depends(get_current_user)):
    if user.get("role") != "admin":
        client_ip = request.client.host if request.client else "unknown"
        print(f"🚨 [SECURITY] Unauthorized Admin attempt blocked for User #{user.get('id')} from IP {client_ip}")
        raise HTTPException(status_code=403, detail="Forbidden: Master Admin privileges required")
    return user


# --- 1. AUTH ROUTES ---
@app.post("/api/auth/register")
def register(req: RegisterRequest, request: Request):
    client_ip = request.client.host if request.client else "unknown"
    check_login_rate_limit(client_ip)
    if len(req.username.strip()) < 3 or len(req.password.strip()) < 4:
        raise HTTPException(status_code=400, detail="Username min 3 chars, password min 4 chars")
    user = db.create_user(req.username, req.password, role="client", initial_tokens=0)
    if not user:
        raise HTTPException(status_code=400, detail="Username already exists")
    token = user.get("session_token") or str(user["id"])
    return {"status": "ok", "user": user, "token": token}


@app.post("/api/auth/login")
def login(req: LoginRequest, request: Request):
    client_ip = request.client.host if request.client else "unknown"
    check_login_rate_limit(client_ip)
    result = db.authenticate_user(req.username, req.password)
    if isinstance(result, dict) and result.get("error") == "not_found":
        return JSONResponse(status_code=404, content={"status":"error","code":"ACCOUNT_NOT_FOUND","detail":"Account not found"})
    if not result or (isinstance(result, dict) and result.get("error") == "invalid_password"):
        record_failed_login(client_ip)
        raise HTTPException(status_code=401, detail="Invalid username or password")
    user = result
    clear_failed_login(client_ip)
    token = user.get("session_token") or str(user["id"])
    return {"status": "ok", "user": user, "token": token}


@app.get("/api/auth/me")
def get_me(user: dict = Depends(get_current_user)):
    return {"status": "ok", "user": user}


# --- 2. CLIENT PANEL ROUTES ---
@app.get("/api/client/status")
def client_status(user: dict = Depends(get_current_user)):
    tasks = db.get_user_squad_tasks(user["id"])
    fresh_user = db.get_user_by_id(user["id"])
    enriched_tasks = []
    for t in tasks:
        td = dict(t)
        tid = td["id"]
        live_info = squad_runner.TELEMETRY["running_tasks"].get(tid, {})
        td["telemetry"] = {
            "round": live_info.get("round", 1),
            "ping_ms": live_info.get("ping_ms", 36),
            "packets": live_info.get("round", 1) * 380,
            "homer_skill": "Armed (Skill 5506 / Char 102000037)",
            "movement": "Combat Circling / Zone Patrol",
            "uptime_seconds": int(time.time() - live_info.get("started_at", time.time())) if live_info else 0,
            "auto_stop_at": live_info.get("deadline_at"),
            "remaining_seconds": max(0, int(live_info.get("deadline_at", time.time()) - time.time())) if live_info else 0
        }
        enriched_tasks.append(td)
    return {
        "status": "ok",
        "tokens": fresh_user["tokens"],
        "tasks": enriched_tasks
    }


@app.post("/api/client/launch-squad")
async def launch_squad(req: LaunchSquadRequest, user: dict = Depends(get_current_user)):
    fresh_user = db.get_user_by_id(user["id"])
    if fresh_user["tokens"] < 1:
        raise HTTPException(status_code=400, detail="Insufficient points! You need at least 1 token per squad.")

    # Create task FIRST (prevents token loss if validation/DB fails)
    try:
        task = db.create_squad_task(user["id"], req.region, req.guild_id, req.guild_name or "")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to create squad task: {str(e)}")

    # Deduct 1 point transactionally
    db.update_user_tokens(user["id"], -1)

    # Spawn background task
    asyncio.create_task(squad_runner.execute_squad_pipeline(task["id"]))

    return {
        "status": "ok",
        "message": "Squad verified & launched successfully! 1 token deducted.",
        "task": task
    }


@app.patch("/api/client/task/{task_id}/guild-name")
def update_task_guild_name(task_id: int, req: UpdateGuildNameRequest, user: dict = Depends(get_current_user)):
    task = db.get_squad_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if task["user_id"] != user["id"] and user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Unauthorized")
    updated = db.update_squad_guild_name(task_id, req.guild_name)
    if task_id in squad_runner.TELEMETRY["running_tasks"]:
        squad_runner.TELEMETRY["running_tasks"][task_id]["guild_name"] = req.guild_name
    return {"status": "ok", "task": updated}


@app.get("/api/client/task/{task_id}")
def get_task_details(task_id: int, user: dict = Depends(get_current_user)):
    task = db.get_squad_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if task["user_id"] != user["id"] and user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Unauthorized")
    return {"status": "ok", "task": task}


@app.delete("/api/client/task/{task_id}")
async def delete_task_route(task_id: int, user: dict = Depends(get_current_user)):
    task = db.get_squad_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if task["user_id"] != user["id"] and user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Unauthorized")
    await squad_runner.delete_squad(task_id)
    return {"status": "ok", "message": f"Squad #{task_id} and its 4 accounts deleted successfully."}


@app.post("/api/client/clear-failed")
def clear_failed_tasks(user: dict = Depends(get_current_user)):
    db.delete_failed_squad_tasks(user["id"])
    return {"status": "ok", "message": "Failed tasks cleared"}


@app.get("/api/client/history")
def get_task_history(user: dict = Depends(get_current_user)):
    history = db.get_user_task_history(user["id"])
    return {"status": "ok", "history": history}


@app.post("/api/client/convert-points")
def convert_points_to_coupon(req: ConvertPointsRequest, user: dict = Depends(get_current_user)):
    if req.points <= 0:
        raise HTTPException(status_code=400, detail="Points must be greater than 0")
    fresh_user = db.get_user_by_id(user["id"])
    if fresh_user["tokens"] < req.points:
        raise HTTPException(status_code=400, detail="Insufficient token balance")

    # Deduct points from user
    db.update_user_tokens(user["id"], -req.points)
    # Create coupon
    coupon = db.create_coupon(req.points, created_by_id=user["id"], prefix="GOJO")

    return {
        "status": "ok",
        "message": f"Successfully converted {req.points} tokens into a coupon voucher!",
        "coupon": coupon
    }


@app.post("/api/client/redeem-coupon")
def redeem_coupon(req: RedeemCouponRequest, user: dict = Depends(get_current_user)):
    points, message = db.redeem_coupon_code(req.code, user["id"])
    if not points:
        raise HTTPException(status_code=400, detail=message)
    fresh_user = db.get_user_by_id(user["id"])
    return {
        "status": "ok",
        "message": f"Success! {points} token points added to your wallet.",
        "points_added": points,
        "new_balance": fresh_user["tokens"]
    }


# --- 3. ADMIN PANEL ROUTES ---
@app.get("/api/admin/users")
def admin_get_users(admin: dict = Depends(require_admin)):
    users = db.get_all_users()
    return {"status": "ok", "users": users}


@app.post("/api/admin/user/{user_id}/tokens")
def admin_adjust_tokens(user_id: int, req: AdjustTokensRequest, admin: dict = Depends(require_admin)):
    target_user = db.get_user_by_id(user_id)
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")
    updated = db.update_user_tokens(user_id, req.delta)
    return {"status": "ok", "user": updated}


@app.post("/api/admin/user/{user_id}/set-tokens")
def admin_set_tokens(user_id: int, req: SetTokensRequest, admin: dict = Depends(require_admin)):
    target_user = db.get_user_by_id(user_id)
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")
    updated = db.set_user_tokens(user_id, req.tokens)
    return {"status": "ok", "user": updated}


@app.post("/api/admin/user/{user_id}/reset-password")
def admin_reset_password(user_id: int, req: ResetPasswordRequest, admin: dict = Depends(require_admin)):
    if len(req.new_password.strip()) < 4:
        raise HTTPException(status_code=400, detail="Password must be at least 4 chars")
    db.reset_user_password(user_id, req.new_password)
    return {"status": "ok", "message": f"Password reset successfully for user ID {user_id}"}


@app.post("/api/admin/reset-all-tokens")
def admin_reset_all_tokens(admin: dict = Depends(require_admin)):
    db.reset_all_non_admin_tokens_to_zero()
    return {"status": "ok", "message": "All non-admin users reset to 0 tokens"}



@app.delete("/api/admin/user/{user_id}")
async def admin_delete_user(user_id: int, admin: dict = Depends(require_admin)):
    if user_id == admin["id"]:
        raise HTTPException(status_code=400, detail="Cannot delete your own admin account")
    user_tasks = db.get_user_squad_tasks(user_id)
    for t in user_tasks:
        try:
            await squad_runner.delete_squad(t["id"])
        except Exception:
            pass
    db.delete_user(user_id)
    return {"status": "ok", "message": f"User ID {user_id} and associated squads deleted successfully"}


@app.get("/api/admin/coupons")
def admin_get_coupons(admin: dict = Depends(require_admin)):
    coupons = db.get_all_coupons()
    return {"status": "ok", "coupons": coupons}


@app.post("/api/admin/coupons/bulk-generate")
def admin_bulk_coupons(req: BulkCouponRequest, admin: dict = Depends(require_admin)):
    created = db.bulk_create_coupons(req.count, req.points_each, req.prefix, created_by_id=admin["id"])
    return {"status": "ok", "count": len(created), "coupons": created}


@app.get("/api/admin/telemetry")
def admin_telemetry(admin: dict = Depends(require_admin)):
    active_tasks = db.get_all_active_squad_tasks()
    mem = psutil.virtual_memory() if psutil else type('M', (), {'percent': 0, 'used': 0, 'total': 0})()

    # Calculate active boosted guilds with details
    guild_stats = {}
    for t in active_tasks:
        gid = t["guild_id"]
        gname = t.get("guild_name") or f"Guild #{gid}"
        if gid not in guild_stats:
            guild_stats[gid] = {
                "guild_id": gid,
                "guild_name": gname,
                "region": t["region"],
                "squads_count": 0,
                "glory_gained": 0
            }
        guild_stats[gid]["squads_count"] += 1
        guild_stats[gid]["glory_gained"] += (t.get("glory_gained") or 0)

    enriched_active_tasks = []
    for t in active_tasks:
        td = dict(t)
        tid = td["id"]
        live_info = squad_runner.TELEMETRY["running_tasks"].get(tid, {})
        td["telemetry"] = {
            "round": live_info.get("round", 1),
            "ping_ms": live_info.get("ping_ms", 36),
            "packets": live_info.get("round", 1) * 380,
            "homer_skill": "Armed (Skill 5506 / Char 102000037)",
            "movement": "Combat Circling / Zone Patrol",
            "uptime_seconds": int(time.time() - live_info.get("started_at", time.time())) if live_info else 0,
            "auto_stop_at": live_info.get("deadline_at"),
            "remaining_seconds": max(0, int(live_info.get("deadline_at", time.time()) - time.time())) if live_info else 0
        }
        enriched_active_tasks.append(td)

    return {
        "status": "ok",
        "active_bots": squad_runner.TELEMETRY["active_bots"],
        "active_squads": squad_runner.TELEMETRY["active_squads"],
        "guilds_boosted": list(guild_stats.values()),
        "total_glory_farmed": squad_runner.TELEMETRY["total_glory_farmed"],
        "system_ram_mb": {
            "used": round(mem.used / (1024 * 1024), 1),
            "total": round(mem.total / (1024 * 1024), 1),
            "percent": mem.percent
        },
        "system_cpu_percent": psutil.cpu_percent(interval=None) if psutil else 0,
        "active_tasks": enriched_active_tasks
    }


# --- 4. ROOT / FRONTEND ROUTE ---
@app.get("/", response_class=HTMLResponse)
def index_page():
    index_path = STATIC_DIR / "index.html"
    if index_path.exists():
        html = index_path.read_text(encoding="utf-8", errors="ignore")
        return HTMLResponse(html, headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache", "Expires": "0"})
    return HTMLResponse("<h1>Guild Glory - Static index.html not found</h1>")


if __name__ == "__main__":
    import uvicorn

    PORT = int(os.environ.get("PORT", 8000))
    print("\n" + "=" * 60)
    print("  🚀 GOJO SQUAD OS WEB SERVER STARTING")
    print(f"  🌐 Dashboard: http://localhost:{PORT}")
    print("  👑 Master Admin: admin123")
    print("=" * 60 + "\n")
    uvicorn.run(app, host="0.0.0.0", port=PORT, reload=False)
