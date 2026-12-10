# -*- coding: utf-8 -*-
"""
dohod_ai.py — подбор идей дохода для мини-курса «Новый доход за 7 дней» (11.12.2026)

Мини-курс (vetatina-hub.github.io/dohod.html) присылает ответы человека:
    POST /dohod/ideas  {"k": "<ключ из ссылки>", "dev": "<номер устройства>",
                        "a": {"city", "skills", "work", "like", "hours", "want"}}
Сервер передаёт их нейросети (Claude) с запросом из урока 13 «Денежного Взлёта» и возвращает:
    {"ok": true, "ideas": [{"title", "why", "price", "days": [7 шагов]} × 3]}
Если что-то не так — {"ok": false, "reason": ...}, и мини-курс показывает идеи из своих шаблонов.

Переменные Railway:
    ANTHROPIC_API_KEY  — ключ нейросети (вставляет Венера сама). Без него функция выключена.
    DOHOD_KEYS         — ключи ссылок через запятую (по умолчанию nd7x4q, как в ChatPlace)
    DOHOD_PER_DEVICE   — сколько подборов на один телефон (по умолчанию 2)
    DOHOD_DAILY_MAX    — сколько подборов всего в сутки (по умолчанию 300) — защита кошелька
"""
import os
import json
import time
import logging

from aiohttp import web

logger = logging.getLogger(__name__)

MODEL = "claude-opus-5-5"
ORIGINS = {"https://vetatina-hub.github.io"}
KEYS = {k.strip() for k in os.environ.get("DOHOD_KEYS", "nd7x4q").split(",") if k.strip()}
PER_DEVICE = int(os.environ.get("DOHOD_PER_DEVICE", "2") or 2)
PER_IP_DAY = 6
DAILY_MAX = int(os.environ.get("DOHOD_DAILY_MAX", "300") or 300)

_client = None
_by_dev = {}      # dev -> сколько подборов
_by_ip = {}       # ip -> [время, ...]
_day = {"d": "", "n": 0}
_get_conn = None
EVENTS = ("open", "ai", "tpl", "buy", "locked")
ADMIN_USERNAME = "vetatina"

SYSTEM = """Ты помощник по поиску дохода в мини-курсе Венеры Татиной «Новый доход за 7 дней».
Человек живёт в Казахстане (если не указал другое). Это может быть женщина или мужчина.
Помоги найти реальные источники денег, которые подходят именно ему.

Правила:
- Сначала мысленно переберите 7 идей именно под этого человека, затем выберите 3 лучшие для старта: быстрые, без больших вложений, с опорой на то, что человек уже умеет и где работал.
- Идеи должны быть реальными и понятными: что делать и кому это нужно. Без сетевого маркетинга, ставок, кредитов, крипты и «пассивного дохода».
- Учитывай город, сколько часов в день человек может уделять и сколько хочет зарабатывать.
- Цену указывай в тенге, реалистично для его города: сколько можно брать за одну работу или заказ.
- По каждой идее — первые шаги на 7 дней: по одному конкретному действию на день, которое можно сделать с телефона и из дома. День 1 — самый простой шаг.
- Пиши просто, на «вы», без сложных слов и без английских слов.
- Если ответы человека пустые или несерьёзные, всё равно дай 3 простые идеи для любого человека."""

SCHEMA = {
    "type": "object",
    "properties": {
        "ideas": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Название идеи, 2–6 слов"},
                    "why": {"type": "string", "description": "Почему подходит именно этому человеку, одно короткое предложение"},
                    "price": {"type": "string", "description": "Сколько брать, например «от 5 000 ₸ за заказ»"},
                    "days": {
                        "type": "array",
                        "items": {"type": "string", "description": "Одно конкретное действие на день, до 15 слов"},
                    },
                },
                "required": ["title", "why", "price", "days"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["ideas"],
    "additionalProperties": False,
}

FIELDS = [("city", "Город", 40), ("skills", "Что я умею делать", 300), ("work", "Где работал(а) раньше и кем", 200),
          ("like", "Что мне нравится делать", 200), ("hours", "Сколько времени в день могу уделять", 30),
          ("want", "Сколько хочу дополнительно зарабатывать в месяц", 30)]


def _get_client():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.AsyncAnthropic(timeout=90.0, max_retries=1)
    return _client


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


def _user_text(a: dict) -> str:
    lines = ["Обо мне:"]
    for k, name, n in FIELDS:
        v = str(a.get(k) or "").strip()[:n] or "—"
        lines.append(f"{name}: {v}")
    lines.append("")
    lines.append("Подбери 3 лучшие идеи дохода для меня и план на 7 дней по каждой.")
    return "\n".join(lines)


def _clean(data) -> list:
    out = []
    for it in (data or {}).get("ideas", [])[:3]:
        days = [str(x).strip()[:220] for x in (it.get("days") or []) if str(x).strip()][:7]
        if not it.get("title") or len(days) < 5:
            continue
        days += [""] * (7 - len(days))
        out.append({"title": str(it["title"]).strip()[:120], "why": str(it.get("why", "")).strip()[:300],
                    "price": str(it.get("price", "")).strip()[:80], "days": days})
    return out


async def _ask(a: dict):
    import anthropic
    client = _get_client()
    req = dict(
        model=MODEL,
        max_tokens=8000,
        system=SYSTEM,
        messages=[{"role": "user", "content": _user_text(a)}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
    )
    try:  # при отказе модели сервер сам переспросит запасную модель
        resp = await client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **req)
    except (anthropic.BadRequestError, TypeError) as e:
        logger.warning(f"dohod fallback off: {e}")
        resp = await client.messages.create(**req)
    if resp.stop_reason == "refusal":
        return None, "refusal"
    texts = [b.text for b in resp.content if getattr(b, "type", "") == "text"]
    if not texts:
        return None, "empty"
    try:
        return _clean(json.loads(texts[-1])), ""
    except (json.JSONDecodeError, AttributeError, TypeError) as e:
        logger.error(f"dohod json: {e}")
        return None, "badjson"


async def ideas(request):
    def reply(data, status=200):
        return _cors(request, web.json_response(data, status=status))

    if not os.environ.get("ANTHROPIC_API_KEY"):
        return reply({"ok": False, "reason": "off"})
    try:
        body = await request.json()
    except Exception:
        return reply({"ok": False, "reason": "bad"}, 400)
    if str(body.get("k", "")) not in KEYS:
        return reply({"ok": False, "reason": "key"}, 403)
    dev = str(body.get("dev", ""))[:64]
    a = body.get("a") if isinstance(body.get("a"), dict) else {}
    if not dev:
        return reply({"ok": False, "reason": "bad"}, 400)

    today = time.strftime("%Y-%m-%d")
    if _day["d"] != today:
        _day.update(d=today, n=0)
    if _day["n"] >= DAILY_MAX:
        return reply({"ok": False, "reason": "daily"})
    if _by_dev.get(dev, 0) >= PER_DEVICE:
        return reply({"ok": False, "reason": "limit"})
    ip, now = _ip(request), time.time()
    lst = [t for t in _by_ip.get(ip, []) if now - t < 86400]
    if len(lst) >= PER_IP_DAY:
        return reply({"ok": False, "reason": "limit"})

    _day["n"] += 1
    _by_dev[dev] = _by_dev.get(dev, 0) + 1
    _by_ip[ip] = lst + [now]
    try:
        res, why = await _ask(a)
    except Exception as e:
        import anthropic
        if isinstance(e, anthropic.RateLimitError):
            why = "busy"
        elif isinstance(e, anthropic.AuthenticationError):
            why = "auth"
        elif isinstance(e, anthropic.APIStatusError):
            why = f"api{e.status_code}"
        elif isinstance(e, anthropic.APIConnectionError):
            why = "conn"
        else:
            why = "error"
        logger.error(f"dohod ask: {type(e).__name__}: {e}")
        res = None
    if not res:
        _by_dev[dev] = max(0, _by_dev.get(dev, 1) - 1)   # неудачная попытка не считается
        return reply({"ok": False, "reason": why or "empty"})
    logger.info(f"dohod: подбор №{_day['n']} за сегодня, идей {len(res)}")
    return reply({"ok": True, "ideas": res, "left": max(0, PER_DEVICE - _by_dev[dev])})


async def options(request):
    return _cors(request, web.Response(status=204))


def add_routes(app, get_conn=None):
    """Вызывается из dv_access.start_server: тот же веб-сервер, адреса /dohod/ideas и /dohod/ev."""
    global _get_conn
    if get_conn:
        _get_conn = get_conn
    try:
        _init_tables()
    except Exception as e:
        logger.error(f"dohod tables: {e}")
    app.router.add_post("/dohod/ideas", ideas)
    app.router.add_route("OPTIONS", "/dohod/ideas", options)
    app.router.add_post("/dohod/ev", event)
    app.router.add_route("OPTIONS", "/dohod/ev", options)
    logger.info(f"✅ Мини-курс «Новый доход»: /dohod/ideas (нейросеть {'включена' if os.environ.get('ANTHROPIC_API_KEY') else 'выключена — нет ключа'})")


# ---------------------------------------------------------------- счётчик: кто открыл, кто получил идеи, кто нажал «Хочу весь курс»
def _init_tables():
    if not _get_conn:
        return
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS dohod_ev (
                    dev TEXT NOT NULL,
                    ev TEXT NOT NULL,
                    at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                    PRIMARY KEY (dev, ev)
                )
            """)
            conn.commit()


def _log(dev: str, ev: str):
    """Каждое событие считается один раз на телефон."""
    if not _get_conn or not dev or ev not in EVENTS:
        return
    try:
        with _get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("INSERT INTO dohod_ev (dev, ev) VALUES (%s, %s) ON CONFLICT DO NOTHING", (dev[:64], ev))
                conn.commit()
    except Exception as e:
        logger.error(f"dohod log: {e}")


async def event(request):
    try:
        body = await request.json()
    except Exception:
        return _cors(request, web.json_response({"ok": False}, status=400))
    _log(str(body.get("dev", "")), str(body.get("e", "")))
    return _cors(request, web.json_response({"ok": True}))


def _counts(where: str = ""):
    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT ev, COUNT(*) FROM dohod_ev {where} GROUP BY ev")
            return dict(cur.fetchall())


async def cmd_dohod(update, context):
    u = update.effective_user
    if not (u and u.username and u.username.lower() == ADMIN_USERNAME):
        return
    try:
        rows = [("Всего", _counts()), ("За 7 дней", _counts("WHERE at > NOW() - INTERVAL '7 days'")),
                ("Сегодня", _counts("WHERE at::date = NOW()::date"))]
    except Exception as e:
        await update.message.reply_text(f"Не получилось посчитать: {e}")
        return
    lines = ["🎁 Мини-курс «Новый доход за 7 дней»", ""]
    for name, c in rows:
        opened = c.get("open", 0)
        ideas = c.get("ai", 0) + c.get("tpl", 0)
        buy = c.get("buy", 0)
        conv = f" ({round(buy * 100 / opened)}% от открывших)" if opened else ""
        lines += [f"<b>{name}</b>",
                  f"👀 Открыли по ссылке: {opened}",
                  f"💡 Получили идеи: {ideas} (нейросеть {c.get('ai', 0)}, шаблоны {c.get('tpl', 0)})",
                  f"💚 Нажали «Хочу весь курс»: {buy}{conv}",
                  f"🔒 Открыли без ключа: {c.get('locked', 0)}", ""]
    lines.append("Нейросеть: " + ("включена ✅" if os.environ.get("ANTHROPIC_API_KEY") else "выключена, работают шаблоны"))
    lines.append(f"Подборов нейросетью сегодня: {_day['n'] if _day['d'] == time.strftime('%Y-%m-%d') else 0} из {DAILY_MAX}")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


def register(app, get_conn):
    """Вызывается из bot.py: команда /dohod для Венеры."""
    global _get_conn
    _get_conn = get_conn
    from telegram.ext import CommandHandler
    app.add_handler(CommandHandler("dohod", cmd_dohod))