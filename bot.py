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
    await message.answer(
        f"<b>TON Fear &amp; Greed: {last['index']}/100</b> — {last['label']}\n"
        f"• Цена / RSI: {parts['momentum']} (${last['price_usdt']})\n"
        f"• Фандинг: {parts['funding']} ({last['funding_pct']:+.4f}%)\n"
        f"• TVL: {parts['tvl']}\n"
        f"• Ончейн-подарки: {parts['gifts_onchain']} "
        f"(тр. {gm.get('transfers_4h', 0)}, сейлы {gm.get('sales_snap', 0)})",
        parse_mode="HTML",
    )


@dp.message(Command("chart"))
async def cmd_chart(message: Message) -> None:
    await message.answer_photo(RAW_CHART_URL, caption="История TON Fear & Greed (+ ончейн-подарки)")


async def main() -> None:
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())