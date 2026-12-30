import asyncio
import json
import os
import aiohttp
from aiogram import Bot, Dispatcher
from aiogram.filters import Command
from aiogram.types import Message

BOT_TOKEN = os.environ["BOT_TOKEN"]
RAW_DATA_URL = os.environ["RAW_DATA_URL"]
RAW_CHART_URL = os.environ["RAW_CHART_URL"]

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


@dp.message(Command("index"))
async def cmd_index(message: Message) -> None:
    async with aiohttp.ClientSession() as s:
        async with s.get(RAW_DATA_URL, timeout=15) as r:
            history = json.loads(await r.text())
    last = history[-1]
    parts = last["parts"]
    gm = last.get("gifts_onchain", {})

    market_lines = ""
    if last.get("global_fng") is not None and last.get("spread") is not None:
        market_lines += (
            f"• Crypto F&amp;G: {last['global_fng']}/100 ({last.get('global_label', '')})\n"
            f"• Спред (GiftIndex − рынок): <b>{last['spread']:+d}</b>\n"
        )
    if last.get("btc_price", 0) > 0:
        market_lines += (
            f"• BTC: ${last['btc_price']:,.0f} ({last.get('btc_24h_pct', 0):+.2f}% за 24ч)\n"
        )

    await message.answer(
        f"<b>GiftIndex: {last['index']}/100</b> — {last['label']}\n"
        f"💎 <b>Курс GRAM:</b> ${last['price_usdt']:.4f}\n\n"
        f"{market_lines}\n"
        f"• Цена / RSI: {parts['momentum']}\n"
        f"• Фандинг: {parts['funding']} ({last['funding_pct']:+.4f}%)\n"
        f"• TVL: {parts['tvl']}\n"
        f"• Ончейн-подарки: {parts['gifts_onchain']} "
        f"(тр. {gm.get('transfers_4h', 0)}, сейлы {gm.get('sales_snap', 0)})",
        parse_mode="HTML",
    )


@dp.message(Command("chart"))
async def cmd_chart(message: Message) -> None:
    await message.answer_photo(RAW_CHART_URL, caption="История GiftIndex, Crypto F&G и курс GRAM")


async def main() -> None:
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
