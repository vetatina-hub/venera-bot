# ======================================================================
# ЦЕПОЧКА ПОСЛЕ ИГРЫ «СВОЁ МЕСТО» → ДЕНЕЖНЫЙ ВЗЛЁТ
#
# Вход: ссылка из игры t.me/venera_tatina_bot?start=g_<код игры>
# Сообщения — из файла «БОТ — цепочка после игры (Денежный Взлёт)».
# Сообщение 4 (личная история Венеры) пока не отправляется: ждёт её текста.
# Кто нажал «Я оплатила» — цепочка сразу останавливается.
# Номера сообщений в таблице scheduled_messages: 101–108 (старые 1–3 не трогаем).
# ======================================================================

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import CallbackQueryHandler, ContextTypes

logger = logging.getLogger(__name__)

DVP = "9 900"
KASPI = "https://pay.kaspi.kz/pay/pyquwzeb"
WA = "77781436982"  # WhatsApp Business Венеры
LINK_GROUP = "https://t.me/+2v5c8znsaONjY2Fi"
LINK_GAME = "https://vetatina-hub.github.io/svoyo-mesto.html"
OTZYV1 = "https://vetatina-hub.github.io/otzyv1.jpg"

FIRST = 101
LAST = 108
ASTANA = timezone(timedelta(hours=5))

# через сколько часов после входа в бот (≈ конец игры) уходит сообщение
PLAN = {102: 3, 103: 20, 105: 30, 106: 50, 107: 74, 108: 98}

BUY = lambda label: InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data="gc_buy")]])

TEXTS = {
    101: (
        "Ты сегодня увидела то, что многие не замечают годами.\n\n"
        "Где ты стоишь. Почему деньги идут мимо. Что ты несёшь не своё.\n\n"
        "Твоя расшифровка сохранена: вернуться к ней можно по той же ссылке на игру.\n\n"
        "А первый шаг уже ждёт: «Денежный Взлёт». 23 урока, около 3 часов работы, "
        "можно пройти с телефона за 1–3 вечера. И подарок — медитация «Разговор с деньгами», "
        "если начнёшь в течение 24 часов.",
        f"💰 Забрать Денежный Взлёт · {DVP} тг",
    ),
    102: (
        "Деньги чаще всего уходят не на большие покупки.\n\n"
        "Они утекают по 2–3 тысячи. Доставка. «Маме надо». «Ну это же мелочь». "
        "Срочное, которое каждый раз новое.\n\n"
        "За месяц из таких мелочей складывается сумма, о которой ты даже не догадываешься.\n\n"
        "В первых уроках «Денежного Взлёта» ты увидишь все свои утечки в одной картине: "
        "сколько приходит, куда уходит, сколько должна. Для многих это первый раз, когда в деньгах "
        "становится спокойно: наконец понятно, куда всё девалось.\n\n"
        "Только честно: ты знаешь, сколько ушло мимо тебя в этом месяце?",
        f"Начать с первого урока · {DVP} тг",
    ),
    103: (
        "⏳ Через 4 часа подарок сгорит.\n\n"
        "🎁 Медитация «Разговор с деньгами». После неё в жизни с деньгами начинают налаживаться "
        "процессы, которые годами стояли на месте.\n\n"
        "Вот что написала ученица:\n"
        "«Уже на следующий день мне начали возвращать долги, на которые я даже не рассчитывала. "
        "Пять человек вернули около 7 000 долларов».\n\n"
        "Подарок даётся только тем, кто начинает «Денежный Взлёт» в первые 24 часа после игры.",
        "🎁 Забрать курс и подарок",
    ),
    105: (
        "«У меня долги. Мне сейчас не до курсов».\n\n"
        "Если ты сейчас так думаешь — прочитай до конца.\n\n"
        "Именно с долгами этот курс и работает. Первый урок — честный список всего, что ты должна: "
        "банки, рассрочки, карты, люди. Второй — как спокойно договориться с банком или с человеком, "
        "которому должна. Потом — план, как закрывать.\n\n"
        "Когда долги на бумаге, а не в голове, они перестают душить. Появляется план.\n\n"
        f"{DVP} тг обычно меньше одного платежа по кредиту.",
        f"Начать со списка долгов · {DVP} тг",
    ),
    106: (
        "Что будет, если в январе всё пойдёт так же, как в ноябре?\n\n"
        "Те же деньги, которые приходят и уходят. То же «потом разберусь». "
        "Тот же год, только с новой цифрой.\n\n"
        "«Потом» — самое дорогое слово в деньгах. Оно растягивается на годы.\n\n"
        "До Нового года ещё есть время навести порядок: курс проходится за 1–3 вечера, с телефона. "
        "В январь можно войти с ясной картиной и первыми отложенными деньгами.\n\n"
        "Не начинай новый год, пока не сделала это.",
        f"Войти в январь с порядком в деньгах · {DVP} тг",
    ),
    107: (
        "Как ученица за один день вернула 7 000 долларов, которые уже не ждала.\n\n"
        "Она прошла «Денежный Взлёт» и медитацию «Разговор с деньгами». Наконец поняла свои ошибки "
        "и то, как действовать дальше. А на следующий день ей начали возвращать долги: "
        "пять человек — около 7 000 долларов, один сразу 5 000.\n\n"
        "«Я чувствую: внутри что-то сдвинулось», — пишет она.\n\n"
        "Она начинала с того же места, что и ты. Это 23 шага, которые она сделала. "
        "Ты можешь сделать их тоже.",
        f"Сделать первый шаг · {DVP} тг",
    ),
    108: (
        "Может быть, сейчас не время для курса. Это нормально.\n\n"
        "Главное — не уходи обратно в тишину, где всё повторяется.\n\n"
        "Приходи в бесплатную группу «Пространство Трансформации». Там я показываю, как люди "
        "возвращаются на своё место, отвечаю на вопросы, и там первыми узнают о новом потоке "
        "«Квантового Взлёта» и о свободных местах на разборы.",
        None,
    ),
}

PAY_TEXT = (
    "💰 «Денежный Взлёт» — 23 урока, около 3 часов, с телефона.\n\n"
    "Оплата через Kaspi — 3 шага:\n"
    "1. Нажми «Открыть Kaspi».\n"
    f"2. Введи сумму: {DVP} тг.\n"
    "3. Вернись сюда и нажми «✅ Я оплатила», потом пришли чек в WhatsApp — я открою доступ."
)


def _night_shift(dt: datetime) -> datetime:
    """Не будим людей: если время попало на 23:00–09:00 по Астане, переносим на 9:30."""
    local = dt.astimezone(ASTANA)
    if local.hour >= 23 or local.hour < 9:
        day = local.date() + (timedelta(days=1) if local.hour >= 23 else timedelta(0))
        local = datetime(day.year, day.month, day.day, 9, 30, tzinfo=ASTANA)
    return local.astimezone(timezone.utc)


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
            conn.commit()


def _get_code(get_conn, chat_id):
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT code, paid_at FROM game_players WHERE chat_id = %s", (chat_id,))
                return cur.fetchone()
    except Exception as e:
        logger.error(f"game_chain _get_code: {e}")
        return None


async def start_from_game(update: Update, context: ContextTypes.DEFAULT_TYPE, code: str, deps):
    """Человек пришёл из игры: сохраняем код, шлём 1-е сообщение, планируем остальные."""
    get_conn, notify_admin, who, log_event = deps
    chat_id = update.effective_chat.id
    row = _get_code(get_conn, chat_id)
    already_paid = bool(row and row.get("paid_at"))
    now = datetime.now(timezone.utc)
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO game_players (chat_id, code) VALUES (%s, %s) "
                    "ON CONFLICT (chat_id) DO UPDATE SET code = EXCLUDED.code",
                    (chat_id, code),
                )
                cur.execute(
                    "DELETE FROM scheduled_messages WHERE chat_id = %s AND sent = FALSE AND day BETWEEN %s AND %s",
                    (chat_id, FIRST, LAST),
                )
                if not already_paid:
                    for day, hours in PLAN.items():
                        cur.execute(
                            "INSERT INTO scheduled_messages (chat_id, day, send_at) VALUES (%s, %s, %s)",
                            (chat_id, day, _night_shift(now + timedelta(hours=hours))),
                        )
                conn.commit()
    except Exception as e:
        logger.error(f"game_chain start: {e}")

    log_event(chat_id, "game_start")
    if already_paid:
        await update.message.reply_text(
            "С возвращением 💛 Ты уже в «Денежном Взлёте». Если нужен доступ — напиши мне в WhatsApp.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💬 WhatsApp Венеры", url=f"https://wa.me/{WA}")]]),
        )
        return
    text, label = TEXTS[101]
    await update.message.reply_text(text, reply_markup=BUY(label))
    await notify_admin(context.bot, f"🎮 Пришёл из игры «Своё место» в бот\nКод: {code}\n" + who(update.effective_user))


async def send_chain_message(bot, chat_id: int, day: int):
    text, label = TEXTS.get(day, (None, None))
    if not text:
        return
    try:
        if day == 107:
            try:
                await bot.send_photo(chat_id=chat_id, photo=OTZYV1)
                await asyncio.sleep(1)
            except Exception as e:
                logger.warning(f"otzyv1: {e}")
        if day == 108:
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("🌸 Войти в Пространство Трансформации", url=LINK_GROUP)]])
        else:
            kb = BUY(label)
        await bot.send_message(chat_id=chat_id, text=text, reply_markup=kb)
        logger.info(f"✅ Цепочка игры {day} → {chat_id}")
    except Exception as e:
        logger.error(f"❌ Цепочка игры {day} для {chat_id}: {e}")


def make_handlers(deps):
    get_conn, notify_admin, who, log_event = deps

    async def on_buy(update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        await query.answer()
        log_event(query.message.chat_id, "game_buy_click")
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"💳 Открыть Kaspi · {DVP} тг", url=KASPI)],
            [InlineKeyboardButton("✅ Я оплатила", callback_data="gc_paid")],
        ])
        await context.bot.send_message(chat_id=query.message.chat_id, text=PAY_TEXT, reply_markup=kb)

    async def on_paid(update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        await query.answer()
        chat_id = query.message.chat_id
        row = _get_code(get_conn, chat_id)
        code = (row or {}).get("code") or "—"
        try:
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
                    conn.commit()
        except Exception as e:
            logger.error(f"game_chain paid: {e}")
        log_event(chat_id, "game_paid")
        wa_text = f"Я оплатила: Денежный Взлёт — {DVP} тг. Мой код игры: {code}. Пришлите, пожалуйста, доступ."
        kb = InlineKeyboardMarkup([[InlineKeyboardButton(
            "📩 Отправить чек в WhatsApp", url=f"https://wa.me/{WA}?text={quote(wa_text)}")]])
        await context.bot.send_message(
            chat_id=chat_id,
            text="Ты сделала это 💛\n\nНажми кнопку ниже, прикрепи чек об оплате в WhatsApp — и я открою тебе доступ к «Денежному Взлёту».",
            reply_markup=kb,
        )
        await notify_admin(context.bot, f"💰 Нажала «Я оплатила» Денежный Взлёт\nКод: {code}\n" + who(query.from_user) + "\nПроверь чек в WhatsApp.")

    return [
        CallbackQueryHandler(on_buy, pattern="^gc_buy$"),
        CallbackQueryHandler(on_paid, pattern="^gc_paid$"),
    ]
