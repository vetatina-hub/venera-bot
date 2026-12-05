# -*- coding: utf-8 -*-
"""
kv_track.py — учёт оплат «Квантового Взлёта»: Старт 50 000, доплата, весь курс.

Команды (только @vetatina):
  /start50 @username [ДД.ММ] [имя]  — оплатила Старт (дата по умолчанию — сегодня)
  /kvfull  @username [ДД.ММ] [имя]  — оплатила весь курс сразу
  /kvpaid  @username                — внесла доплату после Старта
  /kv                               — список и вся цепочка: игра → бот → ДВ → Старт → доплата
  /kvdel   @username                — удалить ошибочную запись

Вместо @username можно написать имя или телефон (например: /start50 Айгерим_87071234567).
Тогда бот не сможет написать человеку сам, но напомнит Венере.

Доплата считается сама: Старт оплачен до 17.12.2026 включительно — 100 000 ₸,
после — 130 000 ₸ (решение Венеры 05.12).
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone, date

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import CommandHandler, MessageHandler, TypeHandler, ContextTypes, filters

logger = logging.getLogger(__name__)

ADMIN_USERNAME = "vetatina"
LINK_VENERA = "https://t.me/vetatina"
ASTANA = timezone(timedelta(hours=5))

EARLY_LAST_DAY = date(2026, 12, 17)   # Старт до этого дня включительно → доплата 100 000
DOP_EARLY = 100_000
DOP_LATE = 130_000
FULL_EARLY = 150_000
FULL_LATE = 180_000

# Когда напоминать (дни после оплаты Старта, если доплаты нет)
REMIND_PERSON_DAYS = (5, 12)          # человеку — мягко, дважды
REMIND_ADMIN_DAYS = (7, 14, 21)       # Венере — «оплатила Старт N дней назад, доплаты нет»

_get_conn = None
_notify_admin = None
_log_event = None
_pending_usernames = set()            # username без chat_id — запомним, когда человек напишет боту


# ============ БАЗА ============

def init_tables():
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS kv_payments (
                    id SERIAL PRIMARY KEY,
                    who TEXT NOT NULL,              -- username (без @, в нижнем регистре) или имя/телефон
                    is_username BOOLEAN DEFAULT TRUE,
                    chat_id BIGINT,
                    name TEXT,
                    plan TEXT NOT NULL,             -- 'start' или 'full'
                    paid_on DATE NOT NULL,          -- дата оплаты Старта или всего курса
                    amount INT NOT NULL,            -- сколько заплатила в этот день
                    dop_amount INT,                 -- сколько доплатить (для Старта)
                    dop_paid_on DATE,               -- когда доплатила
                    person_reminders INT DEFAULT 0, -- сколько напоминаний ушло человеку
                    admin_reminders INT DEFAULT 0,  -- сколько напоминаний ушло Венере
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
                )
            """)
            cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS kv_payments_who ON kv_payments (who)")
            conn.commit()
    _refresh_pending()
    logger.info("✅ Таблица kv_payments готова")


def _refresh_pending():
    global _pending_usernames
    try:
        with _get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT who FROM kv_payments WHERE is_username AND chat_id IS NULL")
                _pending_usernames = {r["who"] for r in cur.fetchall()}
    except Exception as e:
        logger.error(f"kv _refresh_pending: {e}")


def _chat_id_for(username: str):
    """Ищем chat_id: в курсе КВ (course_students) — там он есть, если человек уже заходил."""
    try:
        with _get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT chat_id FROM course_students WHERE LOWER(username) = %s AND chat_id IS NOT NULL LIMIT 1",
                    (username,)
                )
                row = cur.fetchone()
                return row["chat_id"] if row else None
    except Exception:
        return None


# ============ ПОМОЩНИКИ ============

def _is_admin(update: Update) -> bool:
    u = update.effective_user
    return bool(u and u.username and u.username.lower() == ADMIN_USERNAME)


def _today() -> date:
    return datetime.now(ASTANA).date()


def _parse_date(s: str):
    """ДД.ММ или ДД.ММ.ГГГГ → date. Без года — 2026 (декабрь) или 2027 (январь и дальше)."""
    parts = s.strip().split(".")
    try:
        if len(parts) == 2:
            d, m = int(parts[0]), int(parts[1])
            y = 2026 if m == 12 else 2027
        elif len(parts) == 3:
            d, m, y = int(parts[0]), int(parts[1]), int(parts[2])
            if y < 100:
                y += 2000
        else:
            return None
        return date(y, m, d)
    except ValueError:
        return None


def _money(n) -> str:
    return f"{n:,}".replace(",", " ") + " ₸"


def _label(r) -> str:
    base = f"@{r['who']}" if r["is_username"] else r["who"]
    return f"{r['name']} ({base})" if r.get("name") else base


def _parse_args(args):
    """→ (who, is_username, paid_on, name) или None"""
    if not args:
        return None
    raw = args[0]
    is_username = raw.startswith("@")
    who = raw.lstrip("@").lower() if is_username else raw
    paid_on, rest = _today(), args[1:]
    if rest:
        d = _parse_date(rest[0])
        if d:
            paid_on, rest = d, rest[1:]
    name = " ".join(rest).strip() or None
    return who, is_username, paid_on, name


# ============ КОМАНДЫ ============

HELP = (
    "Учёт оплат Квантового Взлёта:\n\n"
    "/start50 @username — оплатила Старт 50 000 (сегодня)\n"
    "/start50 @username 10.12 Айгерим — с датой оплаты и именем\n"
    "/kvfull @username — оплатила весь курс сразу\n"
    "/kvpaid @username — внесла доплату после Старта\n"
    "/kv — список и вся цепочка\n"
    "/kvdel @username — удалить ошибочную запись\n\n"
    "Если у человека нет username, пишите имя или телефон без пробелов: "
    "/start50 Айгерим_87071234567. Тогда напоминания придут только вам."
)


async def cmd_start50(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _record(update, context, "start")


async def cmd_kvfull(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _record(update, context, "full")


async def _record(update: Update, context: ContextTypes.DEFAULT_TYPE, plan: str):
    if not _is_admin(update):
        return
    parsed = _parse_args(context.args)
    if not parsed:
        await update.message.reply_text(HELP)
        return
    who, is_username, paid_on, name = parsed
    if paid_on > _today():
        await update.message.reply_text(
            f"Дата {paid_on.strftime('%d.%m.%Y')} ещё не наступила. Проверьте дату в чеке Kaspi и напишите ещё раз.")
        return
    early = paid_on <= EARLY_LAST_DAY
    if plan == "start":
        amount, dop = 50_000, (DOP_EARLY if early else DOP_LATE)
    else:
        amount, dop = (FULL_EARLY if early else FULL_LATE), None
    chat_id = _chat_id_for(who) if is_username else None
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO kv_payments (who, is_username, chat_id, name, plan, paid_on, amount, dop_amount)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (who) DO UPDATE SET
                    plan = EXCLUDED.plan, paid_on = EXCLUDED.paid_on, amount = EXCLUDED.amount,
                    dop_amount = EXCLUDED.dop_amount, dop_paid_on = NULL,
                    name = COALESCE(EXCLUDED.name, kv_payments.name),
                    chat_id = COALESCE(kv_payments.chat_id, EXCLUDED.chat_id),
                    person_reminders = 0, admin_reminders = 0
                RETURNING chat_id
            """, (who, is_username, chat_id, name, plan, paid_on, amount, dop))
            chat_id = cur.fetchone()["chat_id"]
            conn.commit()
    _refresh_pending()
    if chat_id and _log_event:
        _log_event(chat_id, "kv_start" if plan == "start" else "kv_full")
    label = _label({"who": who, "is_username": is_username, "name": name})
    if plan == "start":
        txt = (f"✅ Записала: {label} оплатила Старт 50 000 ₸ — {paid_on.strftime('%d.%m.%Y')}.\n"
               f"Доплата за весь курс: {_money(dop)}"
               + (" (Старт до 17 декабря включительно — эта сумма остаётся и после)." if early else ".")
               + "\n\nЕсли доплаты не будет, я напомню ей мягко через 5 и 12 дней, а вам — через 7, 14 и 21 день."
               + ("" if is_username else "\nУ неё нет username — ей сама не напишу, напомню только вам."))
    else:
        txt = (f"✅ Записала: {label} оплатила весь курс {_money(amount)} — "
               f"{paid_on.strftime('%d.%m.%Y')}.")
    if is_username and not chat_id:
        txt += ("\n\nОна ещё не писала боту, поэтому я пока не могу ей написать. "
                "Как только она откроет бота (/kurs), я её запомню.")
    txt += "\n\nДоступ к урокам в боте даёт отдельная команда /add @username."
    await update.message.reply_text(txt)


async def cmd_kvpaid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return
    if not context.args:
        await update.message.reply_text("Как отметить доплату:\n/kvpaid @username\n\nНапример: /kvpaid @anna_k")
        return
    raw = context.args[0]
    who = raw.lstrip("@").lower() if raw.startswith("@") else raw
    d = _parse_date(context.args[1]) if len(context.args) > 1 else None
    paid = d or _today()
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM kv_payments WHERE who = %s", (who,))
            r = cur.fetchone()
            if not r:
                await update.message.reply_text(f"{raw} нет в списке. Сначала: /start50 {raw}\nСписок: /kv")
                return
            if r["plan"] != "start":
                await update.message.reply_text(f"{_label(r)} уже оплатила весь курс сразу — доплата не нужна.")
                return
            cur.execute("UPDATE kv_payments SET dop_paid_on = %s WHERE id = %s", (paid, r["id"]))
            conn.commit()
    if r["chat_id"] and _log_event:
        _log_event(r["chat_id"], "kv_dop")
    await update.message.reply_text(
        f"🎉 Записала: {_label(r)} доплатила {_money(r['dop_amount'])} — {paid.strftime('%d.%m.%Y')}.\n"
        f"Всего за курс: {_money(r['amount'] + r['dop_amount'])}. Напоминаний больше не будет."
    )


async def cmd_kvdel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return
    if not context.args:
        await update.message.reply_text("Удалить ошибочную запись: /kvdel @username")
        return
    raw = context.args[0]
    who = raw.lstrip("@").lower() if raw.startswith("@") else raw
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM kv_payments WHERE who = %s", (who,))
            n = cur.rowcount
            conn.commit()
    _refresh_pending()
    await update.message.reply_text("🗑 Удалила." if n else f"{raw} нет в списке.")


SOURCE_NAMES = {"reels": "рилсы", "ads": "реклама", "dengi": "тест про деньги", "organic": "без ссылки"}


async def cmd_kv(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return
    today = _today()
    try:
        with _get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT k.*, s.source,
                           EXISTS (SELECT 1 FROM events e WHERE e.chat_id = k.chat_id AND e.kind = 'game_start') AS from_game,
                           EXISTS (SELECT 1 FROM events e WHERE e.chat_id = k.chat_id AND e.kind = 'game_paid') AS bought_dv
                    FROM kv_payments k LEFT JOIN user_sources s ON s.chat_id = k.chat_id
                    ORDER BY k.paid_on, k.id
                """)
                rows = cur.fetchall()
                cur.execute("""
                    SELECT kind, COUNT(DISTINCT chat_id) AS n FROM events
                    WHERE kind IN ('game_start','start','test_done','want_money','game_buy_click','game_paid')
                    GROUP BY kind
                """)
                ev = {r["kind"]: r["n"] for r in cur.fetchall()}
                try:
                    cur.execute("SELECT COUNT(*) AS n FROM dv_codes")
                    dv_codes = cur.fetchone()["n"]
                except Exception:
                    conn.rollback()
                    dv_codes = None
    except Exception as e:
        logger.error(f"kv list: {e}")
        await update.message.reply_text("Не получилось собрать список. Посмотрите логи в Railway.")
        return

    waiting = [r for r in rows if r["plan"] == "start" and not r["dop_paid_on"]]
    dop_done = [r for r in rows if r["plan"] == "start" and r["dop_paid_on"]]
    full = [r for r in rows if r["plan"] == "full"]

    def origin(r):
        bits = []
        if r.get("from_game"):
            bits.append("игра")
        if r.get("bought_dv"):
            bits.append("купила ДВ")
        if r.get("source") and r["source"] != "organic":
            bits.append(SOURCE_NAMES.get(r["source"], r["source"]))
        return (" · " + ", ".join(bits)) if bits else ""

    lines = ["🚀 Квантовый Взлёт — оплаты\n"]
    lines.append(f"⏳ Старт без доплаты: {len(waiting)}")
    for r in waiting:
        days = (today - r["paid_on"]).days
        lines.append(f"• {_label(r)} — Старт {r['paid_on'].strftime('%d.%m')}, {days} дн. назад, "
                     f"доплата {_money(r['dop_amount'])}{origin(r)}")
    lines.append(f"\n✅ Старт + доплата: {len(dop_done)}")
    for r in dop_done:
        lines.append(f"• {_label(r)} — доплатила {r['dop_paid_on'].strftime('%d.%m')}{origin(r)}")
    lines.append(f"\n💎 Весь курс сразу: {len(full)}")
    for r in full:
        lines.append(f"• {_label(r)} — {_money(r['amount'])}, {r['paid_on'].strftime('%d.%m')}{origin(r)}")

    money_in = sum(r["amount"] for r in rows) + sum(r["dop_amount"] or 0 for r in dop_done)
    money_wait = sum(r["dop_amount"] or 0 for r in waiting)
    lines.append(f"\n💰 Получено: {_money(money_in)} · ждём доплат: {_money(money_wait)}")

    lines.append("\n🔗 Вся цепочка (люди, за всё время):")
    lines.append(f"Пришли из игры «Своё место»: {ev.get('game_start', 0)}")
    lines.append(f"Открыли бота: {ev.get('start', 0)} · прошли тест: {ev.get('test_done', 0)}")
    lines.append(f"Хотят Денежный Взлёт: {ev.get('want_money', 0) + ev.get('game_buy_click', 0)}")
    dv_line = f"Купили ДВ (отмечено в боте): {ev.get('game_paid', 0)}"
    if dv_codes is not None:
        dv_line += f" · новых кодов ДВ выдано: {dv_codes}"
    lines.append(dv_line)
    lines.append(f"Взяли Старт: {len(waiting) + len(dop_done)} · доплатили: {len(dop_done)} · весь курс сразу: {len(full)}")
    lines.append("\nКоманды: /start50 · /kvpaid · /kvfull · /kvdel")
    await update.message.reply_text("\n".join(lines))


# ============ ЗАПОМИНАЕМ chat_id, КОГДА ЧЕЛОВЕК ПИШЕТ БОТУ ============

async def _catch_chat_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not u or not u.username or not update.effective_chat:
        return
    uname = u.username.lower()
    if uname not in _pending_usernames:
        return
    try:
        with _get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE kv_payments SET chat_id = %s WHERE who = %s AND chat_id IS NULL",
                            (update.effective_chat.id, uname))
                conn.commit()
        _pending_usernames.discard(uname)
        logger.info(f"kv: запомнила chat_id для @{uname}")
    except Exception as e:
        logger.error(f"kv _catch_chat_id: {e}")


# ============ НАПОМИНАНИЯ ============

def person_text(n: int, r) -> str:
    dop = _money(r["dop_amount"])
    if n == 0:
        return ("Как тебе Старт Квантового Взлёта? 🌿\n\n"
                "Если чувствуешь, что хочешь идти дальше, остальной курс открывается после доплаты "
                f"{dop}. Напиши Венере, она всё подскажет 👇")
    early = r["paid_on"] <= EARLY_LAST_DAY
    return ("Мягко напоминаю 🌸\n\n"
            f"Твоя доплата за весь Квантовый Взлёт — {dop}."
            + (" Эта сумма закреплена за тобой, потому что ты взяла Старт до 17 декабря." if early else "")
            + "\n\nХочешь продолжить — напиши Венере 👇")


async def kv_loop(bot):
    logger.info("✅ Напоминания о доплате КВ запущены")
    await asyncio.sleep(30)
    while True:
        try:
            today = _today()
            with _get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT * FROM kv_payments WHERE plan = 'start' AND dop_paid_on IS NULL")
                    rows = cur.fetchall()
                for r in rows:
                    days = (today - r["paid_on"]).days
                    # Если отстали (например, оплату отметили задним числом), шлём только
                    # последнее положенное напоминание, а не все подряд.
                    p_due = sum(1 for d in REMIND_PERSON_DAYS if days >= d)
                    a_due = sum(1 for d in REMIND_ADMIN_DAYS if days >= d)
                    # человеку
                    pn = r["person_reminders"]
                    if r["chat_id"] and p_due > pn:
                        try:
                            await bot.send_message(
                                r["chat_id"], person_text(p_due - 1, r),
                                reply_markup=InlineKeyboardMarkup(
                                    [[InlineKeyboardButton("💫 Написать Венере", url=LINK_VENERA)]])
                            )
                            logger.info(f"kv: напоминание {pn + 1} → {r['chat_id']}")
                        except Exception as e:
                            logger.error(f"kv напоминание человеку {r['chat_id']}: {e}")
                        with conn.cursor() as cur:
                            cur.execute("UPDATE kv_payments SET person_reminders = %s WHERE id = %s",
                                        (p_due, r["id"]))
                        conn.commit()
                    # Венере
                    an = r["admin_reminders"]
                    if a_due > an:
                        if _notify_admin:
                            await _notify_admin(
                                bot,
                                f"⏳ {_label(r)} оплатила Старт {days} дн. назад "
                                f"({r['paid_on'].strftime('%d.%m')}), доплаты {_money(r['dop_amount'])} пока нет.\n"
                                f"Доплатила — отметьте: /kvpaid "
                                + (f"@{r['who']}" if r["is_username"] else r["who"])
                                + "\nВесь список: /kv"
                            )
                        with conn.cursor() as cur:
                            cur.execute("UPDATE kv_payments SET admin_reminders = %s WHERE id = %s",
                                        (a_due, r["id"]))
                        conn.commit()
        except Exception as e:
            logger.error(f"kv_loop: {e}")
        await asyncio.sleep(3600)


# ============ ПОДКЛЮЧЕНИЕ ============

def register(app, get_conn, notify_admin=None, log_event=None):
    global _get_conn, _notify_admin, _log_event
    _get_conn, _notify_admin, _log_event = get_conn, notify_admin, log_event
    init_tables()
    app.add_handler(TypeHandler(Update, _catch_chat_id), group=-3)
    app.add_handler(CommandHandler("start50", cmd_start50))
    app.add_handler(CommandHandler("kvfull", cmd_kvfull))
    app.add_handler(CommandHandler("kvpaid", cmd_kvpaid))
    app.add_handler(CommandHandler("kvdel", cmd_kvdel))
    app.add_handler(CommandHandler("kv", cmd_kv))
    logger.info("✅ Учёт оплат КВ подключён")
