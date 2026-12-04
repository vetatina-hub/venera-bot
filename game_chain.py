# ======================================================================
# ЦЕПОЧКА ПОСЛЕ ИГРЫ «СВОЁ МЕСТО» → ДЕНЕЖНЫЙ ВЗЛЁТ   (версия 03.12.2026)
#
# Вход: ссылка из игры t.me/venera_tatina_bot?start=g_<код игры>
#   1) бот сразу присылает ПОЛНУЮ расшифровку по коду (данные — game_data.json);
#   2) запоминает время входа (= конец игры) и ставит 8 сообщений цепочки.
# Тексты и время сообщений — в texts.json (Штаб правит без программирования).
# /paid <id или @username> — только для Венеры (@vetatina): человек отмечается
#   как оплативший, и ему больше не приходят сообщения про Денежный Взлёт.
# Проверка с ускорением — ТОЛЬКО для тестировщиков, остальные получают цепочку в обычном темпе:
#   переменная Railway CHAIN_TEST_USERS=vetatina (через запятую, без @) и/или CHAIN_TEST_IDS=<chat id>.
#   Для них 1 минута = 1 час (CHAIN_TIME_SCALE, по умолчанию 60), без ночного переноса.
#   После проверки переменные удалить.
# Номера в таблице scheduled_messages: 101–108 (старые 1–3 не трогаем).
# ======================================================================

import asyncio
import base64
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

logger = logging.getLogger(__name__)

HERE = os.path.dirname(os.path.abspath(__file__))
ADMIN_USERNAME = "vetatina"
WA = "77781436982"  # WhatsApp Business Венеры
FIRST = 101
LAST = 108
ASTANA = timezone(timedelta(hours=5))
CHAIN_DAYS = 5  # сколько дней длится цепочка (после — повторный вход из игры запускает её заново)

try:
    TEST_SCALE = max(1.0, float(os.environ.get("CHAIN_TIME_SCALE", "60") or 60))
except ValueError:
    TEST_SCALE = 60.0
TEST_USERS = {u.strip().lstrip("@").lower() for u in os.environ.get("CHAIN_TEST_USERS", "").split(",") if u.strip()}
TEST_IDS = {int(x) for x in re.findall(r"-?\d+", os.environ.get("CHAIN_TEST_IDS", ""))}


def scale_for(chat_id=None, username=None) -> float:
    """Ускорение только для тестировщиков; у всех остальных — настоящее время (1)."""
    if (chat_id in TEST_IDS) or (username and username.lower() in TEST_USERS):
        return TEST_SCALE
    return 1.0


# ---------------------------------------------------------------- тексты
def _load_json(name):
    try:
        with open(os.path.join(HERE, name), encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.error(f"❌ {name} не прочитан: {e}")
        return None


T = _load_json("texts.json")
CHAIN = {100 + m["n"]: m for m in (T or {}).get("chain", [])}
TR = (T or {}).get("transcript", {})


def _tr(key, default=""):
    return TR.get(key, default)


# ---------------------------------------------------------------- данные игры
def _dx(b64, key):
    raw = base64.b64decode(b64)
    k = key.encode()
    return json.loads(bytes(c ^ k[i % len(k)] for i, c in enumerate(raw)).decode("utf-8"))


G = _load_json("game_data.json") or {}
try:
    PLACE = _dx(G["PLACE"], G["key"])
    D = _dx(G["D"], G["key"])
except Exception as e:
    logger.error(f"❌ game_data.json: {e}")
    PLACE, D = {}, {}
AREAS = G.get("AREAS", [])
NOUN = G.get("NOUN", {})
TURNF = G.get("TURNF", {})
SOFT = G.get("SOFT", "")
PERP = set(G.get("PERP", []))
BY_CODE = {d["c"]: (sid, d) for sid, d in D.items()}
# у этих сигналов человек известен и без буквы m/p (старый формат кода)
ONLY = {"wob": "mm", "side_mm": "mm", "sad": "mm", "pity": "pp", "away_pp": "pp"}


def _fill(s, k, post=""):
    s = s.replace("{post}", post)
    return re.sub(r"\{(\w+)\}", lambda m: NOUN.get(k, {}).get(m.group(1), m.group(0)), s)


def _parse_token(tok):
    """'dnm' → (id, entry, 'mm', ''), 'slms' → (..., 'mm', 'сидит'), 'pf' → (..., None, '')."""
    if tok in BY_CODE:
        return (*BY_CODE[tok], None, "")
    if len(tok) > 1 and tok[-1] in "mp" and tok[:-1] in BY_CODE:
        return (*BY_CODE[tok[:-1]], "mm" if tok[-1] == "m" else "pp", "")
    if len(tok) > 2 and tok[-2] in "mp" and tok[-1] in "sl" and tok[:-2] in BY_CODE:
        return (*BY_CODE[tok[:-2]], "mm" if tok[-2] == "m" else "pp", "сидит" if tok[-1] == "s" else "лежит")
    return None


def decode_game_code(code: str) -> dict:
    """Код игры: a<сфера>_m<место>_<сигнал>[m|p][s|l]_... → что можно восстановить. Никогда не падает."""
    res = {"area": None, "place": None, "signals": [], "lost": 0}
    parts = [p for p in re.sub(r"[^A-Za-z0-9_-]", "", code or "").split("_") if p]
    for p in parts:
        if re.fullmatch(r"a-?\d+", p):
            i = int(p[1:])
            if 0 <= i < len(AREAS):
                res["area"] = AREAS[i]
        elif re.fullmatch(r"m[ockn]", p) and res["place"] is None and not res["signals"]:
            res["place"] = p[1]
        else:
            got = _parse_token(p)
            if not got:
                res["lost"] += 1
                continue
            sid, d, who, post = got
            if sid in PERP:
                who = who or ONLY.get(sid)
                if not who:  # старый код: неизвестно, мама это или папа — не гадаем
                    res["lost"] += 1
                    continue
            else:
                who = "mm"  # так же, как в игре: общий сигнал заполняется формами «мама»
            if sid == "sitlie" and not post:
                post = "сидит или лежит"
            f = lambda s: _fill(s, who, post)
            res["signals"].append({
                "t": f(d.get("t", "")),
                "x": f(d.get("x", "")) + (" " + SOFT if d.get("s") else ""),
                "i": f(d["i"]) if d.get("i") else None,
                "l": [f(x) for x in d.get("l", [])],
            })
    return res


def transcript_messages(code: str) -> list:
    """Готовые сообщения расшифровки (каждое короче лимита Telegram)."""
    r = decode_game_code(code)
    if not r["signals"] and not r["place"]:
        return [_tr("broken") + "\n\n" + _tr("game_url")]
    msgs = []
    head = [_tr("title")]
    if r["area"]:
        head.append(_tr("area") + r["area"])
    pl = PLACE.get(r["place"]) if r["place"] else None
    if pl:
        body = f"{pl.get('t', '')}. {pl.get('w', '')}".strip()
        why = pl.get("c", "") if r["place"] == "n" else TURNF.get(r["place"], "")
        head.append(f"\n{_tr('place_title')}: «{pl.get('n', '')}»\n{body}" + (f"\n\n{why}" if why else ""))
    msgs.append("\n".join(head))
    if r["signals"]:
        msgs.append(f"{_tr('signals_title')} — {len(r['signals'])}")
    for s in r["signals"]:
        txt = f"🔹 {s['t']}\n\n{s['x']}"
        if s["i"]:
            txt += f"\n\n{_tr('inner')}{s['i']}"
        if s["l"]:
            txt += f"\n\n{_tr('life_title')}\n" + "\n".join("• " + x for x in s["l"])
        msgs.append(txt[:4000])
    tail = []
    if r["lost"]:
        tail.append(_tr("lost").replace("{n}", str(r["lost"])))
    tail.append(_tr("outro"))
    msgs.append("\n\n".join(x for x in tail if x))
    # склеиваем короткие сообщения, чтобы не засыпать чат
    out = []
    for m in msgs:
        if out and len(out[-1]) + len(m) + 2 < 3500:
            out[-1] += "\n\n" + m
        else:
            out.append(m)
    return out


# ---------------------------------------------------------------- время
def _quiet(dt):
    q = (T or {}).get("quiet_hours", {})
    h = dt.astimezone(ASTANA).hour
    a, b = int(q.get("from", 23)), int(q.get("to", 9))
    return h >= a or h < b


def _night_shift(dt: datetime, scale: float = 1.0) -> datetime:
    """Не будим людей: если время попало на тихие часы по Астане, переносим на move_to."""
    if scale != 1 or not _quiet(dt):
        return dt
    q = (T or {}).get("quiet_hours", {})
    hh, mm = (q.get("move_to", "09:30").split(":") + ["0"])[:2]
    local = dt.astimezone(ASTANA)
    day = local.date() + (timedelta(days=1) if local.hour >= int(q.get("from", 23)) else timedelta(0))
    return datetime(day.year, day.month, day.day, int(hh), int(mm), tzinfo=ASTANA).astimezone(timezone.utc)


def plan_times(start: datetime, scale: float = 1.0) -> dict:
    """{101: время, ...}: по порядку, ночью не будим (кроме сообщений с send_at_night)."""
    out, prev = {}, None
    for day in sorted(CHAIN):
        m = CHAIN[day]
        t = start + timedelta(minutes=float(m.get("after_minutes", 0)) / scale)
        if not m.get("send_at_night"):
            t = _night_shift(t, scale)
        gap = timedelta(minutes=60 / scale)  # между сообщениями не меньше часа
        if prev and t < prev + gap:
            t = prev + gap
        out[day] = prev = t
    return out


# ---------------------------------------------------------------- база
def init_tables(get_conn):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS game_players (
                    chat_id BIGINT PRIMARY KEY,
                    code TEXT,
                    started_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                    paid_at TIMESTAMP WITH TIME ZONE
                )
            """)
            cur.execute("ALTER TABLE game_players ADD COLUMN IF NOT EXISTS username TEXT")
            conn.commit()
    if not T:
        logger.error("❌ texts.json не прочитан — цепочка после игры не отправляется")
    if TEST_USERS or TEST_IDS:
        logger.warning(f"⚠️ Тестовый режим цепочки (x{TEST_SCALE}) для: {sorted(TEST_USERS)} {sorted(TEST_IDS)}")


def _player(get_conn, chat_id):
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT code, started_at, paid_at FROM game_players WHERE chat_id = %s", (chat_id,))
                return cur.fetchone()
    except Exception as e:
        logger.error(f"game_chain _player: {e}")
        return None


def _mark_paid(get_conn, chat_id):
    """Отмечает оплату и снимает неотправленные сообщения цепочки. Возвращает, сколько снято."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO game_players (chat_id, paid_at) VALUES (%s, NOW()) "
                "ON CONFLICT (chat_id) DO UPDATE SET paid_at = NOW()",
                (chat_id,),
            )
            cur.execute(
                "DELETE FROM scheduled_messages WHERE chat_id = %s AND sent = FALSE AND day BETWEEN %s AND %s",
                (chat_id, FIRST, LAST),
            )
            n = cur.rowcount
            conn.commit()
    return n


# ---------------------------------------------------------------- клавиатуры
def _kb(m):
    if m.get("url"):
        return InlineKeyboardMarkup(_with_diag([[InlineKeyboardButton(m.get("button", "Открыть"), url=m["url"])]], m))
    rows = [[InlineKeyboardButton(m.get("button", "Оплатить"), url=T.get("kaspi_url"))]]
    if not m.get("no_paid_button"):
        rows.append([InlineKeyboardButton(T.get("paid_button", "Я оплатила"), url=T.get("paid_url"))])
    return InlineKeyboardMarkup(_with_diag(rows, m))


def _diag_row():
    d = (T or {}).get("diagnostic") or {}
    if d.get("button") and d.get("url"):
        return [InlineKeyboardButton(d["button"], url=d["url"])]
    return None


def _with_diag(rows, m):
    """Кнопка «Записаться на диагностику», если у сообщения стоит "diag": true."""
    r = _diag_row() if m.get("diag") else None
    return rows + [r] if r else rows


# ---------------------------------------------------------------- вход из игры
async def start_from_game(update: Update, context: ContextTypes.DEFAULT_TYPE, code: str, deps):
    """Человек пришёл из игры: полная расшифровка сразу, цепочка — от времени входа."""
    get_conn, notify_admin, who, log_event = deps
    user = update.effective_user
    chat_id = update.effective_chat.id
    row = _player(get_conn, chat_id)
    paid = bool(row and row.get("paid_at"))
    now = datetime.now(timezone.utc)
    started = row.get("started_at") if row else None
    scale = scale_for(chat_id, user.username if user else None)
    chain_running = bool(started and not paid and now - started < timedelta(days=CHAIN_DAYS) / scale)
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                uname = (user.username or "").lower() if user else ""
                if chain_running:  # повторный вход во время цепочки: обновляем код, цепочку не перезапускаем
                    cur.execute("UPDATE game_players SET code = %s, username = %s WHERE chat_id = %s",
                                (code, uname, chat_id))
                else:
                    cur.execute(
                        "INSERT INTO game_players (chat_id, code, username, started_at) VALUES (%s, %s, %s, %s) "
                        "ON CONFLICT (chat_id) DO UPDATE SET code = EXCLUDED.code, username = EXCLUDED.username"
                        + ("" if paid else ", started_at = EXCLUDED.started_at"),
                        (chat_id, code, uname, now),
                    )
                    if not paid and CHAIN:
                        cur.execute(
                            "DELETE FROM scheduled_messages WHERE chat_id = %s AND sent = FALSE AND day BETWEEN %s AND %s",
                            (chat_id, FIRST, LAST),
                        )
                        for day, t in plan_times(now, scale).items():
                            cur.execute(
                                "INSERT INTO scheduled_messages (chat_id, day, send_at) VALUES (%s, %s, %s)",
                                (chat_id, day, t),
                            )
                conn.commit()
    except Exception as e:
        logger.error(f"game_chain start: {e}")

    log_event(chat_id, "game_start")
    for part in transcript_messages(code):
        await update.message.reply_text(part)
        await asyncio.sleep(0.4)
    if paid:
        await update.message.reply_text(
            (T or {}).get("already_paid", "Ты уже в «Денежном Взлёте» 💛"),
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💬 WhatsApp Венеры", url=f"https://wa.me/{WA}")]]),
        )
        return
    d = (T or {}).get("diagnostic") or {}
    if d.get("after_transcript") and _diag_row():
        await asyncio.sleep(1)
        await update.message.reply_text(d["after_transcript"], reply_markup=InlineKeyboardMarkup([_diag_row()]))
    note = "" if T else "\n⚠️ texts.json не прочитан — цепочка не идёт, проверь файл."
    await notify_admin(context.bot, f"🎮 Пришёл из игры «Своё место» в бот\nКод: {code}\n" + who(user) + note)


# ---------------------------------------------------------------- отправка по расписанию
_GET_CONN = None


async def send_chain_message(bot, chat_id: int, day: int):
    m = CHAIN.get(day)
    if not m or not T:
        return
    if _GET_CONN:
        row = _player(_GET_CONN, chat_id)
        if row and row.get("paid_at"):
            return
    silent = _quiet(datetime.now(timezone.utc))
    try:
        if m.get("photo"):
            try:
                await bot.send_photo(chat_id=chat_id, photo=m["photo"], disable_notification=True)
                await asyncio.sleep(1)
            except Exception as e:
                logger.warning(f"фото {m['photo']}: {e}")
        await bot.send_message(chat_id=chat_id, text=m["text"], reply_markup=_kb(m), disable_notification=silent)
        logger.info(f"✅ Цепочка игры {day} → {chat_id}")
    except Exception as e:
        logger.error(f"❌ Цепочка игры {day} для {chat_id}: {e}")


# ---------------------------------------------------------------- команды и кнопки
def _is_admin(update: Update) -> bool:
    u = update.effective_user
    return bool(u and u.username and u.username.lower() == ADMIN_USERNAME)


def make_handlers(deps):
    global _GET_CONN
    get_conn, notify_admin, who, log_event = deps
    _GET_CONN = get_conn

    async def paid_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        """/paid <id или @username> — только Венера. Человеку ничего не отправляется."""
        if not _is_admin(update):
            return
        if not context.args:
            await update.message.reply_text("Напиши так: /paid 123456789 или /paid @username")
            return
        arg = context.args[0].strip()
        targets = []
        try:
            if re.fullmatch(r"-?\d+", arg):
                targets = [int(arg)]
            else:
                with get_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT chat_id FROM game_players WHERE username = %s", (arg.lstrip("@").lower(),))
                        targets = [r["chat_id"] for r in cur.fetchall()]
            if not targets:
                await update.message.reply_text(
                    f"Не нашла {arg} среди тех, кто пришёл из игры. Проверь @username или пришли id из уведомления.")
                return
            for t in targets:
                n = _mark_paid(get_conn, t)
                log_event(t, "game_paid_admin")
                await update.message.reply_text(
                    f"✅ Готово: {arg} (id {t}) отмечена как оплатившая. Снято сообщений цепочки: {n}. "
                    "Больше сообщений про Денежный Взлёт ей не придёт.")
        except Exception as e:
            logger.error(f"/paid: {e}")
            await update.message.reply_text(f"Не получилось: {e}")

    # Кнопки старой версии цепочки (уже отправленные сообщения) продолжают работать
    async def on_buy(update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        await query.answer()
        log_event(query.message.chat_id, "game_buy_click")
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("💳 Открыть Kaspi · 9 900 тг", url=(T or {}).get("kaspi_url", "https://pay.kaspi.kz/pay/pyquwzeb"))],
            [InlineKeyboardButton("✅ Я оплатила", callback_data="gc_paid")],
        ])
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text="💰 «Денежный Взлёт» — 23 урока, около 3 часов, с телефона.\n\nОплата через Kaspi: нажми «Открыть Kaspi», "
                 "введи сумму 9 900 тг, потом нажми «✅ Я оплатила» и пришли чек в WhatsApp — я открою доступ.",
            reply_markup=kb)

    async def on_paid(update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        await query.answer()
        chat_id = query.message.chat_id
        code = ((_player(get_conn, chat_id) or {}).get("code")) or "—"
        try:
            _mark_paid(get_conn, chat_id)
        except Exception as e:
            logger.error(f"game_chain paid: {e}")
        log_event(chat_id, "game_paid")
        wa_text = f"Я оплатила: Денежный Взлёт — 9 900 тг. Мой код игры: {code}. Пришлите, пожалуйста, доступ."
        await context.bot.send_message(
            chat_id=chat_id,
            text="Ты сделала это 💛\n\nНажми кнопку ниже, прикрепи чек об оплате в WhatsApp — и я открою тебе доступ к «Денежному Взлёту».",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(
                "📩 Отправить чек в WhatsApp", url=f"https://wa.me/{WA}?text={quote(wa_text)}")]]),
        )
        await notify_admin(context.bot, f"💰 Нажала «Я оплатила» Денежный Взлёт\nКод: {code}\n" + who(query.from_user) + "\nПроверь чек в WhatsApp.")

    async def testreset_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        """/testreset — только Венера: стирает СВОЮ отметку игры/оплаты, чтобы пройти тест заново."""
        if not _is_admin(update):
            return
        chat_id = update.effective_chat.id
        try:
            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM scheduled_messages WHERE chat_id = %s AND sent = FALSE AND day BETWEEN %s AND %s",
                                (chat_id, FIRST, LAST))
                    cur.execute("DELETE FROM game_players WHERE chat_id = %s", (chat_id,))
                    conn.commit()
            await update.message.reply_text("🧪 Твоя тестовая запись стёрта. Можно снова пройти игру и нажать кнопку Telegram.")
        except Exception as e:
            await update.message.reply_text(f"Не получилось: {e}")

    return [
        CommandHandler("paid", paid_cmd),
        CommandHandler("testreset", testreset_cmd),
        CallbackQueryHandler(on_buy, pattern="^gc_buy$"),
        CallbackQueryHandler(on_paid, pattern="^gc_paid$"),
    ]
