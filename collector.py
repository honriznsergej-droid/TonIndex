import asyncio
import logging
import os
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, types
from aiogram.types import (
    InlineQueryResultArticle,
    InputTextMessageContent,
    LinkPreviewOptions,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("ton_inline_bot")

TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN", "").strip()
RAW_GITHUB_RAW_BASE = os.getenv(
    "GITHUB_RAW_BASE",
    "https://raw.githubusercontent.com/honriznsergej-droid/TonIndex/main",
).strip()

if RAW_GITHUB_RAW_BASE.startswith("GITHUB_RAW_BASE="):
    RAW_GITHUB_RAW_BASE = RAW_GITHUB_RAW_BASE.split("=", 1)[1].strip()

GITHUB_RAW_BASE = RAW_GITHUB_RAW_BASE.rstrip("/")
PORT = int(os.getenv("PORT", "10000"))

if not TG_BOT_TOKEN:
    raise RuntimeError("TG_BOT_TOKEN is not set")

bot = Bot(token=TG_BOT_TOKEN)
dp = Dispatcher()


def mood_label(score: float | int | None, *, capitalize: bool = False) -> str:
    if score is None:
        return "Н/Д" if capitalize else "н/д"
    val = float(score)
    if val < 25:
        text = "сильный страх"
    elif val < 45:
        text = "страх"
    elif val < 56:
        text = "нейтрально"
    elif val < 76:
        text = "жадность"
    else:
        text = "сильная жадность"
    return text.capitalize() if capitalize else text


def explain_market(score: float | int | None, global_label: str) -> str:
    val = float(score if score is not None else 50)
    note = f" ({global_label})" if global_label else ""
    if val < 25:
        return f"крипто-рынок под сильным давлением{note} — инвесторы массово уходят в кэш и ждут отката."
    if val < 45:
        return f"настроения осторожные{note} — покупатели не спешат заходить на объём."
    if val < 56:
        return f"рынок в балансе{note} — явного перевеса быков или медведей нет."
    if val < 76:
        return f"аппетит к риску растёт{note} — участники охотнее берут альткоины."
    return f"рынок сильно перегрет{note} — растёт риск резких фиксаций."


def explain_momentum(score: float | int | None) -> str:
    val = float(score if score is not None else 50)
    if val < 25:
        return "цена GRAM/TON сильно просела за 14 дней, глубокая перепроданность (возможен отскок)."
    if val < 45:
        return "давление продавцов за 14 дней, покупатели пока защищают уровни без разворота."
    if val < 56:
        return "движение ровное, цена стабильна за 14 дней без явного тренда."
    if val < 76:
        return "здоровый восходящий импульс за 14 дней, покупатели ведут рынок вверх."
    return "сильный перегрев по цене за 14 дней (RSI > 70) — повышается риск локального отката."


def explain_long_short(long_pct: float | None, score: float | int | None, count: int) -> str:
    if long_pct is None:
        return "данных по плечам пока нет."
    short_pct = 100.0 - float(long_pct)
    src_note = f"по {count} бирж." if count else "по биржам"
    if short_pct >= 60:
        return f"в деривативах перевес шортов ({short_pct:.0f}%, {src_note}) — толпа ждёт падения, но при росте возможен сквиз."
    if long_pct >= 60:
        return f"перевес лонгов ({long_pct:.0f}%, {src_note}) — плечи загружены в рост, выше риск каскада ликвидаций."
    return f"позиции лонгистов и шортистов примерно уравновешены ({src_note})."


def explain_tvl(score: float | int | None, tvl_usd: float) -> str:
    val = float(score if score is not None else 50)
    tvl_m = tvl_usd / 1e6
    if val < 25:
        return f"ликвидность в DeFi-протоколах заметно просела (${tvl_m:.1f}M) — идёт активный отток капитала."
    if val < 45:
        return f"ликвидность в DeFi-протоколах за неделю просела (${tvl_m:.1f}M) — капитал частично выводится."
    if val < 56:
        return f"объём заблокированных средств держится ровно (${tvl_m:.1f}M) — без резкого оттока."
    if val < 76:
        return f"ликвидность в сети растёт (${tvl_m:.1f}M) — пользователи возвращают средства в DeFi."
    return f"резкий приток ликвидности в DeFi (${tvl_m:.1f}M) — капитал активно заходит в экосистему."


def explain_gifts(score: float | int | None, transfers: int, active: int, total: int) -> str:
    val = float(score if score is not None else 50)
    act_note = f"{active}/{total} коллекций" if total else "коллекции"
    if val < 25:
        return f"активность сильно просела ({transfers} переводов, {act_note}) — коллекционеры взяли паузу."
    if val < 45:
        return f"обороты ниже среднего ({transfers} переводов, {act_note}) — вторичка без импульса."
    if val < 56:
        return f"обороты умеренные ({transfers} переводов, {act_note}) — рынок без всплесков."
    if val < 76:
        return f"спрос на подарки выше среднего ({transfers} переводов, {act_note}) — вторичка поддерживает экосистему."
    return f"аномально высокая активность — {transfers} переводов и живые торги в {act_note}, комьюнити явно не спит."


async def fetch_latest_snap() -> dict | None:
    url = f"{GITHUB_RAW_BASE}/data.json"
    async with aiohttp.ClientSession() as session:
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status != 200:
                    log.warning("data.json http_status=%s url=%s", resp.status, url)
                    return None
                data = await resp.json(content_type=None)
                if isinstance(data, list) and data:
                    return data[-1]
                log.warning("data.json unexpected_format type=%s", type(data).__name__)
        except Exception as exc:
            log.warning("data.json fetch_err=%s", exc)
    return None


def format_ls_line(snap: dict, parts: dict) -> tuple[str, float | None, int]:
    long_pct = snap.get("long_pct")
    ls_score = parts.get("long_short")
    ls_meta = (snap.get("sources") or {}).get("long_short") or {}
    cnt = int(ls_meta.get("count", 0) or 0)
    if long_pct is not None and ls_score is not None:
        lp = float(long_pct)
        sp = 100.0 - lp
        tag = mood_label(ls_score)
        return (
            f"- Лонг/Шорт: {lp:.0f}% / {sp:.0f}% ({round(ls_score)}/100, бирж: {cnt}) — {tag}",
            lp,
            cnt,
        )
    return "- Лонг/Шорт: н/д", None, cnt


def build_short_caption(snap: dict) -> str:
    total = int(snap.get("index", 0) or 0)
    label = mood_label(total, capitalize=True)
    price = float(snap.get("price_usdt", 0.0) or 0.0)
    btc = float(snap.get("btc_price", 0.0) or 0.0)
    btc_pct = float(snap.get("btc_24h_pct", 0.0) or 0.0)
    global_fng = snap.get("global_fng")
    global_label = snap.get("global_label", "")
    tvl_usd = float(snap.get("tvl_usd", 0.0) or 0.0)
    parts = snap.get("parts") or {}
    gifts = snap.get("gifts_onchain") or {}

    mom = parts.get("momentum", 50)
    tvl = parts.get("tvl", 50)
    gft = parts.get("gifts_onchain", 50)
    transfers = int(gifts.get("transfers_4h", 0) or 0)
    active = int(gifts.get("active", 0) or 0)
    total_col = int(gifts.get("total", 0) or 0)

    btc_line = f"BTC: ${btc:,.0f} ({btc_pct:+.2f}%)\n" if btc > 0 else ""
    market_line = (
        f"- Общий рынок (F&G): {global_fng}/100 ({global_label}) — {mood_label(global_fng)}\n"
        if global_fng is not None
        else ""
    )
    ls_line, _, _ = format_ls_line(snap, parts)

    return (
        f"<b>Ton Index</b>, Индекс страха и жадности в экосистеме Ton: <b>{total}/100 ({label})</b>\n"
        f"💎 <b>Курс GRAM:</b> ${price:.4f}\n\n"
        f"{btc_line}"
        f"{market_line}"
        f"- Цена / RSI (14д): {round(mom)}/100 — {mood_label(mom)}\n"
        f"{ls_line}\n"
        f"- TVL (7д): {round(tvl)}/100 (${tvl_usd/1e6:.1f}M) — {mood_label(tvl)}\n"
        f"- Ончейн-подарки: {round(gft)}/100 (тр. {transfers}, {active}/{total_col}) — {mood_label(gft)}\n\n"
        f"Создано: @AtlantCrypto24"
    )


def build_detailed_caption(snap: dict) -> str:
    total = int(snap.get("index", 0) or 0)
    label = mood_label(total, capitalize=True)
    price = float(snap.get("price_usdt", 0.0) or 0.0)
    btc = float(snap.get("btc_price", 0.0) or 0.0)
    btc_pct = float(snap.get("btc_24h_pct", 0.0) or 0.0)
    global_fng = snap.get("global_fng")
    global_label = snap.get("global_label", "")
    tvl_usd = float(snap.get("tvl_usd", 0.0) or 0.0)
    parts = snap.get("parts") or {}
    gifts = snap.get("gifts_onchain") or {}

    mom = parts.get("momentum", 50)
    tvl = parts.get("tvl", 50)
    gft = parts.get("gifts_onchain", 50)
    ls_score = parts.get("long_short")
    transfers = int(gifts.get("transfers_4h", 0) or 0)
    active = int(gifts.get("active", 0) or 0)
    total_col = int(gifts.get("total", 0) or 0)

    _, long_pct, cnt = format_ls_line(snap, parts)
    btc_line = f"BTC: ${btc:,.0f} ({btc_pct:+.2f}%)\n\n" if btc > 0 else "\n"

    market_block = (
        f"1. <b>Общий рынок (F&G): {global_fng}/100</b> — {mood_label(global_fng)}\n"
        f"   {explain_market(global_fng, global_label)}\n"
        if global_fng is not None
        else ""
    )

    ls_val_str = f"{round(ls_score)}/100" if ls_score is not None else "н/д"

    return (
        f"<b>Ton Index (разбор)</b>: <b>{total}/100 ({label})</b>\n"
        f"💎 <b>GRAM:</b> ${price:.4f}\n"
        f"{btc_line}"
        f"{market_block}"
        f"2. <b>Цена / RSI (14д): {round(mom)}/100</b> — {mood_label(mom)}\n"
        f"   {explain_momentum(mom)}\n"
        f"3. <b>Лонг/Шорт: {ls_val_str}</b> — {mood_label(ls_score)}\n"
        f"   {explain_long_short(long_pct, ls_score, cnt)}\n"
        f"4. <b>TVL (7д): {round(tvl)}/100 (${tvl_usd/1e6:.1f}M)</b> — {mood_label(tvl)}\n"
        f"   {explain_tvl(tvl, tvl_usd)}\n"
        f"5. <b>Ончейн-подарки: {round(gft)}/100</b> — {mood_label(gft)}\n"
        f"   {explain_gifts(gft, transfers, active, total_col)}\n\n"
        f"Создано: @AtlantCrypto24"
    )


@dp.inline_query()
async def handle_inline(inline_query: types.InlineQuery):
    log.info(
        "inline_query id=%s from=%s query=%r",
        inline_query.id,
        inline_query.from_user.id,
        inline_query.query,
    )
    snap = await fetch_latest_snap()
    if not snap:
        await inline_query.answer([], cache_time=5, is_personal=True)
        return

    ts_raw = str(snap.get("ts", "latest"))
    ts_tag = "".join(ch for ch in ts_raw if ch.isalnum())[-16:] or "latest"
    photo_url = f"{GITHUB_RAW_BASE}/fng_gauge.png?v={ts_tag}"
    price_val = float(snap.get("price_usdt", 0.0) or 0.0)
    index_val = int(snap.get("index", 0) or 0)
    label_val = mood_label(index_val, capitalize=True)

    preview_opts = LinkPreviewOptions(
        is_disabled=False,
        url=photo_url,
        prefer_large_media=True,
        show_above_text=True,
    )

    short_result = InlineQueryResultArticle(
        id=f"ton_idx_short_{ts_tag}",
        title=f"Короткий: Ton Index {index_val}/100 ({label_val})",
        description=f"GRAM: ${price_val:.4f} • 5 метрик + ярлыки настроений",
        thumbnail_url=photo_url,
        input_message_content=InputTextMessageContent(
            message_text=build_short_caption(snap),
            parse_mode="HTML",
            link_preview_options=preview_opts,
        ),
    )

    detailed_result = InlineQueryResultArticle(
        id=f"ton_idx_full_{ts_tag}",
        title=f"Расширенный: Ton Index {index_val}/100 ({label_val})",
        description="Разбор всех 5 показателей простым языком",
        thumbnail_url=photo_url,
        input_message_content=InputTextMessageContent(
            message_text=build_detailed_caption(snap),
            parse_mode="HTML",
            link_preview_options=preview_opts,
        ),
    )

    try:
        await inline_query.answer([short_result, detailed_result], cache_time=5, is_personal=True)
        log.info("inline_answered id=%s ts=%s", inline_query.id, ts_tag)
    except Exception as exc:
        log.exception("inline_answer_err id=%s: %s", inline_query.id, exc)


async def start_health_server() -> web.AppRunner:
    async def health(request: web.Request) -> web.Response:
        return web.Response(text="ok")

    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/healthz", health)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    log.info("health_server listening on 0.0.0.0:%s", PORT)
    return runner


async def main():
    runner = await start_health_server()
    try:
        log.info("starting polling github_raw_base=%s", GITHUB_RAW_BASE)
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
