import asyncio
import logging
import os
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, types
from aiogram.types import (
    InlineQueryResultArticle,
    InlineQueryResultPhoto,
    InputTextMessageContent,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("ton_inline_bot")

TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN", "").strip()
GITHUB_RAW_BASE = os.getenv(
    "GITHUB_RAW_BASE",
    "https://raw.githubusercontent.com/honriznsergej-droid/TonIndex/main",
).rstrip("/")
PORT = int(os.getenv("PORT", "10000"))

if not TG_BOT_TOKEN:
    raise RuntimeError("TG_BOT_TOKEN is not set")

bot = Bot(token=TG_BOT_TOKEN)
dp = Dispatcher()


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


def build_caption(snap: dict) -> str:
    total = snap.get("index", 0)
    label = snap.get("label", "")
    price = float(snap.get("price_usdt", 0.0) or 0.0)
    btc = float(snap.get("btc_price", 0.0) or 0.0)
    btc_pct = float(snap.get("btc_24h_pct", 0.0) or 0.0)
    global_fng = snap.get("global_fng")
    global_label = snap.get("global_label", "")
    tvl_usd = float(snap.get("tvl_usd", 0.0) or 0.0)
    parts = snap.get("parts") or {}
    gifts = snap.get("gifts_onchain") or {}
    ls_meta = (snap.get("sources") or {}).get("long_short") or {}
    long_pct = snap.get("long_pct")
    extremes = snap.get("price_extremes") or {}

    dd_ath = extremes.get("drawdown_from_ath_pct")
    above_atl = extremes.get("above_atl_pct")
    extremes_note = ""
    if dd_ath is not None and above_atl is not None:
        extremes_note = f" ({dd_ath:+.1f}% от ATH, {above_atl:+.1f}% от ATL)"
    elif dd_ath is not None:
        extremes_note = f" ({dd_ath:+.1f}% от ATH)"

    btc_line = f"₿ <b>BTC:</b> ${btc:,.0f} ({btc_pct:+.2f}%)\n" if btc > 0 else ""
    market_line = (
        f"• Общий рынок (F&G): {global_fng}/100 ({global_label})\n"
        if global_fng is not None
        else ""
    )
    if long_pct is not None and parts.get("long_short") is not None:
        short_pct = 100.0 - float(long_pct)
        cnt = ls_meta.get("count", 0)
        ls_line = (
            f"• Лонг/Шорт: {float(long_pct):.0f}% / {short_pct:.0f}% "
            f"({round(parts['long_short'])}/100, бирж: {cnt})\n"
        )
    else:
        ls_line = "• Лонг/Шорт: н/д\n"

    return (
        f"<b>Ton Index: {total}/100</b> ({label})\n"
        f"💎 <b>Курс GRAM:</b> ${price:.4f}{extremes_note}\n\n"
        f"{btc_line}"
        f"{market_line}"
        f"• Цена / RSI: {round(parts.get('momentum', 50))}/100\n"
        f"{ls_line}"
        f"• TVL (7д): {round(parts.get('tvl', 50))}/100 (${tvl_usd/1e6:.1f}M)\n"
        f"• Ончейн-подарки: {round(parts.get('gifts_onchain', 50))}/100 "
        f"(тр. {gifts.get('transfers_4h', 0)}, {gifts.get('active', 0)}/{gifts.get('total', 0)})"
    )


@dp.inline_query()
async def handle_inline(inline_query: types.InlineQuery):
    log.info("inline_query id=%s from=%s query=%r", inline_query.id, inline_query.from_user.id, inline_query.query)
    snap = await fetch_latest_snap()
    if not snap:
        await inline_query.answer([], cache_time=5, is_personal=True)
        return

    caption = build_caption(snap)
    ts_raw = str(snap.get("ts", "latest"))
    ts_tag = "".join(ch for ch in ts_raw if ch.isalnum())[-16:] or "latest"
    photo_url = f"{GITHUB_RAW_BASE}/fng_gauge.png"
    price_val = float(snap.get("price_usdt", 0.0) or 0.0)
    index_val = snap.get("index", 0)
    label_val = snap.get("label", "")

    photo_result = InlineQueryResultPhoto(
        id=f"ton_idx_img_{ts_tag}",
        photo_url=photo_url,
        thumbnail_url=photo_url,
        title=f"Ton Index: {index_val}/100 ({label_val})",
        description=f"GRAM: ${price_val:.4f} — нажми, чтобы отправить с графиком",
        caption=caption,
        parse_mode="HTML",
    )

    article_result = InlineQueryResultArticle(
        id=f"ton_idx_txt_{ts_tag}",
        title=f"Ton Index (текст): {index_val}/100 ({label_val})",
        description="Фолбэк без превью картинки",
        thumbnail_url=photo_url,
        input_message_content=InputTextMessageContent(
            message_text=f"{caption}\n\n📊 {photo_url}",
            parse_mode="HTML",
        ),
    )

    try:
        await inline_query.answer([photo_result, article_result], cache_time=5, is_personal=True)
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
