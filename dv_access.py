# -*- coding: utf-8 -*-
"""
dv_access.py — защита кодов «Денежного Взлёта» (вариант А, 05.12.2026)

Курс vetatina-hub.github.io/denezhny-vzlet.html при входе спрашивает бот:
    POST /dv/check  {"code": "DV-...", "dev": "<номер устройства>", "name": "Имя"}
Код подходит, если его выдал бот командой /dvcode или он есть в старом списке (dv_legacy.json).
Один код открывается не больше чем на DV_MAX_DEVICES устройствах (по умолчанию 2: телефон и компьютер).
Срок доступа считается с первого входа по коду на любом устройстве (очистка браузера его не сбрасывает).

Команды только для Венеры (@vetatina):
    /dvcode Имя       — новый код для купившей (бот присылает код, его пересылаете ученице)
    /dv DV-XXXX       — кто и на скольких устройствах открыл код
    /dvreset DV-XXXX  — освободить устройства (ученица сменила телефон)
    /dvblock DV-XXXX  — закрыть доступ по коду;  /dvunblock DV-XXXX — открыть снова
Переменные Railway (необязательно): DV_MAX_DEVICES=2, DV_LEGACY=0 — выключить старые коды.
"""

import os
import json
import time
import hashlib
import secrets
import logging
from datetime import datetime, timezone

from aiohttp import web
from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

logger = logging.getLogger(__name__)

ADMIN_USERNAME = "vetatina"
MAX_DEVICES = int(os.environ.get("DV_MAX_DEVICES", "2") or 2)
LEGACY_ON = os.environ.get("DV_LEGACY", "1") != "0"
ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # без 0/O и 1/I, чтобы не путали
ORIGINS = {"https://vetatina-hub.github.io"}
FAIL_LIMIT = 15          # неверных кодов с одного адреса за час
LIMIT_NOTIFY_EVERY = 3600

# Кириллица, похожая на латиницу: люди часто набирают код русскими буквами
LOOKALIKE = str.maketrans("АВЕКМНОРСТХУЗ", "ABEKMHOPCTXY3")

_get_conn = None
_notify = None
_bot = None
_runner = None
_fails = {}
_limit_told = {}


def _legacy():
    try:
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dv_legacy.json")
        return set(json.load(open(p, encoding="utf-8")).get("hashes", []))
    except Exception as e:
        logger.error(f"dv_legacy.json: {e}")
        return set()


LEGACY = _legacy()


# ---------------------------------------------------------------- отпечатки кодов
def js_hash(s: str) -> str:
    """Тот же отпечаток, что считает курс (функция hash в denezhny-vzlet.html)."""
    M = 0xFFFFFFFF
    h1, h2 = 0xDEADBEEF, 0x41C6CE57
    b = s.strip().upper().encode("utf-16-le")
    for i in range(0, len(b), 2):
        c = b[i] | (b[i + 1] << 8)
        h1 = ((h1 ^ c) * 2654435761) & M
        h2 = ((h2 ^ c) * 1597334677) & M
    h1 = (((h1 ^ (h1 >> 16)) * 2246822507) & M) ^ (((h2 ^ (h2 >> 13)) * 3266489909) & M)
    h2 = (((h2 ^ (h2 >> 16)) * 2246822507) & M) ^ (((h1 ^ (h1 >> 13)) * 3266489909) & M)
    n = 4294967296 * (2097151 & h2) + (h1 & M)
    d, out = "0123456789abcdefghijklmnopqrstuvwxyz", ""
    while True:
        n, r = divmod(n, 36)
        out = d[r] + out
        if n == 0:
            return out


def _norm(code: str) -> str:
    return (code or "").strip().upper().translate(LOOKALIKE).replace(" ", "")


def _new_key(code: str) -> str:
    return "N:" + hashlib.sha256(_norm(code).encode()).hexdigest()


def key_for(code: str):
    """Ключ кода в базе или None, если код не подходит."""
    if not code or len(code) > 40:
        return None
    k = _new_key(code)
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM dv_codes WHERE code_key = %s", (k,))
            if cur.fetchone():
                return k
    if LEGACY_ON:
        for variant in {code.strip().upper(), _norm(code)}:
            h = js_hash(variant)
            if h in LEGACY:
                return "L:" + h
    return None


# ---------------------------------------------------------------- база
def init_tables():
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS dv_codes (
                    code_key TEXT PRIMARY KEY,
                    label TEXT,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS dv_devices (
                    code_key TEXT NOT NULL,
                    device TEXT NOT NULL,
                    name TEXT,
                    first_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                    last_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                    PRIMARY KEY (code_key, device)
                )
            """)
            cur.execute("CREATE TABLE IF NOT EXISTS dv_blocked (code_key TEXT PRIMARY KEY)")
            conn.commit()


# ---------------------------------------------------------------- проверка из курса
def _cors(request, resp):
    origin = request.headers.get("Origin", "")
    if origin in ORIGINS or origin.startswith("http://localhost") or origin.startswith("http://127.0.0.1"):
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return resp


def _ip(request) -> str:
    fwd = request.headers.get("X-Forwarded-For", "")
    return fwd.split(",")[0].strip() if fwd else (request.remote or "?")


def _too_many(ip: str) -> bool:
    now = time.time()
    lst = [t for t in _fails.get(ip, []) if now - t < 3600]
    _fails[ip] = lst
    return len(lst) >= FAIL_LIMIT


async def _tell(text: str):
    if _notify and _bot:
        try:
            await _notify(_bot, text)
        except Exception as e:
            logger.error(f"dv notify: {e}")


async def check(request):
    def reply(data, status=200):
        return _cors(request, web.json_response(data, status=status))

    try:
        data = json.loads(await request.text())
    except Exception:
        return reply({"ok": False, "reason": "bad"}, 400)
    code = str(data.get("code") or "")[:40]
    dev = str(data.get("dev") or "")[:80]
    name = str(data.get("name") or "")[:60].strip()
    if len(dev) < 8:
        return reply({"ok": False, "reason": "bad"}, 400)
    ip = _ip(request)
    if _too_many(ip):
        return reply({"ok": False, "reason": "rate"}, 429)

    try:
        k = key_for(code)
        if not k:
            _fails.setdefault(ip, []).append(time.time())
            return reply({"ok": False, "reason": "bad"})
        with _get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM dv_blocked WHERE code_key = %s", (k,))
                if cur.fetchone():
                    return reply({"ok": False, "reason": "blocked"})
                cur.execute("SELECT device, first_at FROM dv_devices WHERE code_key = %s ORDER BY first_at", (k,))
                rows = cur.fetchall()
                devices = [r["device"] for r in rows]
                if dev in devices:
                    cur.execute("UPDATE dv_devices SET last_at = NOW() WHERE code_key = %s AND device = %s", (k, dev))
                    conn.commit()
                elif len(devices) < MAX_DEVICES:
                    cur.execute("INSERT INTO dv_devices (code_key, device, name) VALUES (%s, %s, %s)", (k, dev, name))
                    conn.commit()
                    n = len(devices) + 1
                    await _tell(f"💰 Вход в «Денежный Взлёт»: {name or 'без имени'}, код {_norm(code)}, устройство {n} из {MAX_DEVICES}")
                    cur.execute("SELECT MIN(first_at) AS f FROM dv_devices WHERE code_key = %s", (k,))
                    rows = [{"first_at": cur.fetchone()["f"]}]
                else:
                    now = time.time()
                    if now - _limit_told.get(k, 0) > LIMIT_NOTIFY_EVERY:
                        _limit_told[k] = now
                        await _tell(f"⚠️ Код {_norm(code)} пытаются открыть на ещё одном устройстве (уже {len(devices)}). "
                                    f"Имя при входе: {name or '—'}. Если ученица сменила телефон: /dvreset {_norm(code)}")
                    return reply({"ok": False, "reason": "limit"})
        first = rows[0]["first_at"] if rows else datetime.now(timezone.utc)
        return reply({"ok": True, "since": int(first.timestamp() * 1000)})
    except Exception as e:
        logger.error(f"dv check: {e}")
        return reply({"ok": False, "reason": "server"}, 500)


async def options(request):
    return _cors(request, web.Response(status=204))


async def health(request):
    return web.Response(text="ok")


async def start_server(bot, get_conn, notify_admin):
    """Запускает маленький веб-сервер рядом с ботом (порт PORT от Railway)."""
    global _get_conn, _notify, _bot, _runner
    _get_conn, _notify, _bot = get_conn, notify_admin, bot
    init_tables()
    app = web.Application(client_max_size=4096)
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    app.router.add_post("/dv/check", check)
    app.router.add_route("OPTIONS", "/dv/check", options)
    try:  # вход в «Квантовый Взлёт» — тот же сервер, адрес /kv/check
        import kv_access
        kv_access.add_routes(app, get_conn, notify_admin, bot)
    except Exception as e:
        logger.error(f"kv_access: {e}")
    try:  # мини-курс «Новый доход за 7 дней»: подбор идей нейросетью, адрес /dohod/ideas
        import dohod_ai
        dohod_ai.add_routes(app, get_conn)
    except Exception as e:
        logger.error(f"dohod_ai: {e}")
    _runner = web.AppRunner(app)
    await _runner.setup()
    port = int(os.environ.get("PORT", "8080"))
    await web.TCPSite(_runner, "0.0.0.0", port).start()
    logger.info(f"✅ Проверка кодов ДВ слушает порт {port} (старые коды: {'да' if LEGACY_ON else 'нет'}, {len(LEGACY)})")


# ---------------------------------------------------------------- команды Венеры
def _is_admin(update: Update) -> bool:
    u = update.effective_user
    return bool(u and u.username and u.username.lower() == ADMIN_USERNAME)


async def cmd_dvcode(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return
    label = " ".join(context.args).strip()[:60] if context.args else ""
    code = "DV-" + "".join(secrets.choice(ALPHABET) for _ in range(8))
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO dv_codes (code_key, label) VALUES (%s, %s)", (_new_key(code), label))
            conn.commit()
    await update.message.reply_text(
        f"✅ Новый код{(' для ' + label) if label else ''}:\n\n{code}\n\n"
        f"Перешлите его ученице вместе со ссылкой: https://vetatina-hub.github.io/denezhny-vzlet.html\n"
        f"Код откроется на {MAX_DEVICES} устройствах (телефон и компьютер).")


async def _code_arg(update, context):
    if not _is_admin(update):
        return None, None
    if not context.args:
        await update.message.reply_text("Напишите код после команды, например: /dv DV-ABCD2345")
        return None, None
    code = context.args[0]
    k = key_for(code)
    if not k:
        await update.message.reply_text(f"Код {_norm(code)} не найден.")
        return None, None
    return code, k


async def cmd_dv(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code, k = await _code_arg(update, context)
    if not k:
        return
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT name, first_at, last_at FROM dv_devices WHERE code_key = %s ORDER BY first_at", (k,))
            rows = cur.fetchall()
            cur.execute("SELECT 1 FROM dv_blocked WHERE code_key = %s", (k,))
            blocked = bool(cur.fetchone())
            cur.execute("SELECT label FROM dv_codes WHERE code_key = %s", (k,))
            lab = cur.fetchone()
    lines = [f"Код {_norm(code)}{(' · ' + lab['label']) if lab and lab['label'] else ''}"
             f"{' · старый' if k.startswith('L:') else ''}{' · ⛔ закрыт' if blocked else ''}"]
    if not rows:
        lines.append("Ещё ни разу не открывали.")
    for i, r in enumerate(rows, 1):
        lines.append(f"{i}. {r['name'] or 'без имени'} · первый вход {r['first_at']:%d.%m %H:%M} · последний {r['last_at']:%d.%m %H:%M} (UTC)")
    await update.message.reply_text("\n".join(lines))


async def cmd_dvreset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code, k = await _code_arg(update, context)
    if not k:
        return
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM dv_devices WHERE code_key = %s", (k,))
            n = cur.rowcount
            conn.commit()
    await update.message.reply_text(f"✅ Код {_norm(code)}: освобождено устройств: {n}. Ученица может войти заново. "
                                    "Срок доступа начнётся с нового входа.")


async def cmd_dvblock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code, k = await _code_arg(update, context)
    if not k:
        return
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO dv_blocked (code_key) VALUES (%s) ON CONFLICT DO NOTHING", (k,))
            conn.commit()
    await update.message.reply_text(f"⛔ Код {_norm(code)} закрыт. Открыть снова: /dvunblock {_norm(code)}")


async def cmd_dvunblock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code, k = await _code_arg(update, context)
    if not k:
        return
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM dv_blocked WHERE code_key = %s", (k,))
            conn.commit()
    await update.message.reply_text(f"✅ Код {_norm(code)} снова открыт.")


def register(app, get_conn):
    global _get_conn
    _get_conn = get_conn
    app.add_handler(CommandHandler("dvcode", cmd_dvcode))
    app.add_handler(CommandHandler("dv", cmd_dv))
    app.add_handler(CommandHandler("dvreset", cmd_dvreset))
    app.add_handler(CommandHandler("dvblock", cmd_dvblock))
    app.add_handler(CommandHandler("dvunblock", cmd_dvunblock))
