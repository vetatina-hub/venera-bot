# -*- coding: utf-8 -*-
"""
kv_access.py — вход в «Квантовый Взлёт» по личному коду (07.12.2026)

Курс (зашифрованный index.html) при входе спрашивает бот:
    POST /kv/check  {"code": "KV-...", "dev": "<номер устройства>", "name": "Имя"}
Ответ: {"ok": true, "tier": "start"|"full", "label": "...", "keys": {"start": "...", "full": "..."}}
Ключи берутся из переменных Railway KV_KEY_START и KV_KEY_FULL (файл «КВ ключи доступа — НЕ ПУБЛИКОВАТЬ.txt»).
Тариф «Старт» получает только ключ Старта (модули 1–2 и первый урок «Мама»), «Весь курс» — оба ключа.
Один код — не больше KV_MAX_DEVICES устройств (по умолчанию 2: телефон и компьютер).

Команды только для Венеры (@vetatina):
    /kvstart Имя     — код на «Старт» (модули 1–2 + первый урок «Мама»)
    /kvcode Имя      — код на весь курс
    /kvup KV-XXXX    — перевести код со «Старта» на весь курс (после доплаты; курс откроется сам)
    /kvinfo KV-XXXX  — кто и на скольких устройствах открыл код
    /kvreset KV-XXXX — освободить устройства (ученица сменила телефон)
    /kvblock KV-XXXX — закрыть доступ;  /kvunblock KV-XXXX — открыть снова
Команды /kv, /kvfull, /kvpaid, /kvdel, /start50 — это учёт оплат (kv_track.py), здесь их нет.
"""

import os
import json
import time
import hashlib
import secrets
import logging

from aiohttp import web
from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

logger = logging.getLogger(__name__)

ADMIN_USERNAME = "vetatina"
MAX_DEVICES = int(os.environ.get("KV_MAX_DEVICES", "2") or 2)
ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
ORIGINS = {"https://vetatina-hub.github.io"}
FAIL_LIMIT = 15
LIMIT_NOTIFY_EVERY = 3600
LOOKALIKE = str.maketrans("АВЕКМНОРСТХУЗ", "ABEKMHOPCTXY3")
TIER_NAME = {"start": "Старт", "full": "весь курс"}

_get_conn = None
_notify = None
_bot = None
_fails = {}
_limit_told = {}


def _keys(tier):
    s = os.environ.get("KV_KEY_START", "").strip()
    f = os.environ.get("KV_KEY_FULL", "").strip()
    return {"start": s, "full": f if tier == "full" else ""}


def _norm(code: str) -> str:
    return (code or "").strip().upper().translate(LOOKALIKE).replace(" ", "")


def _key(code: str) -> str:
    return hashlib.sha256(_norm(code).encode()).hexdigest()


def _find(code: str):
    """Строка кода из базы (code_key, label, tier) или None."""
    if not code or len(code) > 40:
        return None
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT code_key, label, tier FROM kv_codes WHERE code_key = %s", (_key(code),))
            return cur.fetchone()


def init_tables():
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS kv_codes (
                    code_key TEXT PRIMARY KEY,
                    label TEXT,
                    tier TEXT NOT NULL DEFAULT 'full',
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS kv_devices (
                    code_key TEXT NOT NULL,
                    device TEXT NOT NULL,
                    name TEXT,
                    first_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                    last_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                    PRIMARY KEY (code_key, device)
                )
            """)
            cur.execute("CREATE TABLE IF NOT EXISTS kv_blocked (code_key TEXT PRIMARY KEY)")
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
            logger.error(f"kv notify: {e}")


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
    if not os.environ.get("KV_KEY_START"):
        logger.error("kv check: нет переменной KV_KEY_START")
        return reply({"ok": False, "reason": "server"}, 500)

    try:
        row = _find(code)
        if not row:
            _fails.setdefault(ip, []).append(time.time())
            return reply({"ok": False, "reason": "bad"})
        k, tier = row["code_key"], row["tier"]
        with _get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM kv_blocked WHERE code_key = %s", (k,))
                if cur.fetchone():
                    return reply({"ok": False, "reason": "blocked"})
                cur.execute("SELECT device FROM kv_devices WHERE code_key = %s ORDER BY first_at", (k,))
                devices = [r["device"] for r in cur.fetchall()]
                if dev in devices:
                    cur.execute("UPDATE kv_devices SET last_at = NOW() WHERE code_key = %s AND device = %s", (k, dev))
                    conn.commit()
                elif len(devices) < MAX_DEVICES:
                    cur.execute("INSERT INTO kv_devices (code_key, device, name) VALUES (%s, %s, %s)", (k, dev, name))
                    conn.commit()
                    await _tell(f"✨ Вход в «Квантовый Взлёт» ({TIER_NAME.get(tier, tier)}): {name or 'без имени'}, "
                                f"код {_norm(code)}, устройство {len(devices) + 1} из {MAX_DEVICES}")
                else:
                    now = time.time()
                    if now - _limit_told.get(k, 0) > LIMIT_NOTIFY_EVERY:
                        _limit_told[k] = now
                        await _tell(f"⚠️ Код КВ {_norm(code)} пытаются открыть на ещё одном устройстве (уже {len(devices)}). "
                                    f"Имя при входе: {name or '—'}. Если ученица сменила телефон: /kvreset {_norm(code)}")
                    return reply({"ok": False, "reason": "limit"})
        return reply({"ok": True, "tier": tier, "label": row["label"] or "", "keys": _keys(tier)})
    except Exception as e:
        logger.error(f"kv check: {e}")
        return reply({"ok": False, "reason": "server"}, 500)


async def options(request):
    return _cors(request, web.Response(status=204))


def add_routes(app, get_conn, notify_admin, bot):
    """Вызывается из dv_access.start_server: тот же веб-сервер, свой адрес /kv/check."""
    global _get_conn, _notify, _bot
    _get_conn, _notify, _bot = get_conn, notify_admin, bot
    init_tables()
    app.router.add_post("/kv/check", check)
    app.router.add_route("OPTIONS", "/kv/check", options)
    logger.info("✅ Вход в «Квантовый Взлёт» по кодам: /kv/check")


# ---------------------------------------------------------------- команды Венеры
def _is_admin(update: Update) -> bool:
    u = update.effective_user
    return bool(u and u.username and u.username.lower() == ADMIN_USERNAME)


async def _new(update, context, tier):
    if not _is_admin(update):
        return
    label = " ".join(context.args).strip()[:60] if context.args else ""
    code = "KV-" + "".join(secrets.choice(ALPHABET) for _ in range(8))
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO kv_codes (code_key, label, tier) VALUES (%s, %s, %s)", (_key(code), label, tier))
            conn.commit()
    what = "«Старт» (модули 1–2 и первый урок «Мама»)" if tier == "start" else "весь курс"
    await update.message.reply_text(
        f"✅ Код на {what}{(' для ' + label) if label else ''}:\n\n{code}\n\n"
        f"Перешлите его ученице вместе со ссылкой на курс.\n"
        f"Код откроется на {MAX_DEVICES} устройствах (телефон и компьютер)."
        + (f"\nПосле доплаты: /kvup {code} — курс откроется у неё сам." if tier == "start" else ""))


async def cmd_kvstart(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _new(update, context, "start")


async def cmd_kvcode(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _new(update, context, "full")


async def _code_arg(update, context, cmd):
    if not _is_admin(update):
        return None, None
    if not context.args:
        await update.message.reply_text(f"Напишите код после команды, например: /{cmd} KV-ABCD2345")
        return None, None
    code = context.args[0]
    row = _find(code)
    if not row:
        await update.message.reply_text(f"Код {_norm(code)} не найден.")
        return None, None
    return code, row


async def cmd_kvup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code, row = await _code_arg(update, context, "kvup")
    if not row:
        return
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE kv_codes SET tier = 'full' WHERE code_key = %s", (row["code_key"],))
            conn.commit()
    await update.message.reply_text(f"✅ Код {_norm(code)} теперь открывает весь курс. "
                                    "У ученицы курс обновится, когда она откроет его в следующий раз.")


async def cmd_kvinfo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code, row = await _code_arg(update, context, "kvinfo")
    if not row:
        return
    k = row["code_key"]
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT name, first_at, last_at FROM kv_devices WHERE code_key = %s ORDER BY first_at", (k,))
            rows = cur.fetchall()
            cur.execute("SELECT 1 FROM kv_blocked WHERE code_key = %s", (k,))
            blocked = bool(cur.fetchone())
    lines = [f"Код {_norm(code)}{(' · ' + row['label']) if row['label'] else ''} · {TIER_NAME.get(row['tier'], row['tier'])}"
             f"{' · ⛔ закрыт' if blocked else ''}"]
    if not rows:
        lines.append("Ещё ни разу не открывали.")
    for i, r in enumerate(rows, 1):
        lines.append(f"{i}. {r['name'] or 'без имени'} · первый вход {r['first_at']:%d.%m %H:%M} · последний {r['last_at']:%d.%m %H:%M} (UTC)")
    await update.message.reply_text("\n".join(lines))


async def cmd_kvreset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code, row = await _code_arg(update, context, "kvreset")
    if not row:
        return
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM kv_devices WHERE code_key = %s", (row["code_key"],))
            n = cur.rowcount
            conn.commit()
    await update.message.reply_text(f"✅ Код {_norm(code)}: освобождено устройств: {n}. Ученица может войти заново.")


async def cmd_kvblock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code, row = await _code_arg(update, context, "kvblock")
    if not row:
        return
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO kv_blocked (code_key) VALUES (%s) ON CONFLICT DO NOTHING", (row["code_key"],))
            conn.commit()
    await update.message.reply_text(f"⛔ Код {_norm(code)} закрыт: курс у ученицы закроется при следующем открытии. "
                                    f"Открыть снова: /kvunblock {_norm(code)}")


async def cmd_kvunblock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code, row = await _code_arg(update, context, "kvunblock")
    if not row:
        return
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM kv_blocked WHERE code_key = %s", (row["code_key"],))
            conn.commit()
    await update.message.reply_text(f"✅ Код {_norm(code)} снова открыт.")


def register(app, get_conn):
    global _get_conn
    _get_conn = get_conn
    for name, fn in (("kvstart", cmd_kvstart), ("kvcode", cmd_kvcode), ("kvup", cmd_kvup), ("kvinfo", cmd_kvinfo),
                     ("kvreset", cmd_kvreset), ("kvblock", cmd_kvblock), ("kvunblock", cmd_kvunblock)):
        app.add_handler(CommandHandler(name, fn))
