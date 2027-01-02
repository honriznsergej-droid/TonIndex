import asyncio
import os
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, types
from aiogram.types import InlineQueryResultPhoto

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
                    return None
                data = await resp.json(content_type=None)
                if isinstance(data, list) and data:
                    return data[-1]
        except Exception:
            return None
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
    snap = await fetch_latest_snap()
    if not snap:
        await inline_query.answer([], cache_time=5, is_personal=True)
        return

    caption = build_caption(snap)
    ts_tag = str(snap.get("ts", "")).replace(":", "").replace("+", "")
    photo_url = f"{GITHUB_RAW_BASE}/fng_gauge.png?t={ts_tag}"

    result = InlineQueryResultPhoto(
        id=f"ton_index_{ts_tag or 'latest'}",
        photo_url=photo_url,
        thumbnail_url=photo_url,
        title=f"Ton Index: {snap.get('index', 0)}/100 ({snap.get('label', '')})",
        description=f"GRAM: ${float(snap.get('price_usdt', 0.0) or 0.0):.4f} — нажми, чтобы отправить",
        caption=caption,
        parse_mode="HTML",
    )

    await inline_query.answer([result], cache_time=10, is_personal=True)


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
    return runner


async def main():
    runner = await start_health_server()
    try:
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
