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

    if not history:
        await message.answer("Данные пока не собраны.")
        return

    last = history[-1]
    parts = last.get("parts", {})
    gm = last.get("gifts_onchain", {})

    lines = [
        f"<b>GiftIndex: {last['index']}/100</b> — {last['label']}",
        f"💎 <b>Курс GRAM:</b> ${last.get('price_usdt', 0.0):.4f}",
        "",
    ]

    if last.get("btc_price", 0) > 0:
        lines.append(
            f"• BTC: ${last['btc_price']:,.0f} ({last.get('btc_24h_pct', 0):+.2f}% за 24ч)"
        )
    if last.get("global_fng") is not None:
        lines.append(f"• Рынок (F&amp;G): {last['global_fng']}/100")

    lines.extend(
        [
            f"• Цена / RSI: {parts.get('momentum', 50.0)}/100",
            f"• Фандинг: {parts.get('funding', 50.0)}/100 ({last.get('funding_pct', 0.0):+.4f}%)",
            f"• TVL: {parts.get('tvl', 50.0)}/100",
            (
                f"• Ончейн-подарки: {parts.get('gifts_onchain', 50.0)}/100 "
                f"(тр. {gm.get('transfers_4h', 0)}, сейлы {gm.get('sales_snap', 0)}, "
                f"{gm.get('active', 0)}/{gm.get('total', 0)})"
            ),
        ]
    )

    await message.answer("\n".join(lines), parse_mode="HTML")


@dp.message(Command("chart"))
async def cmd_chart(message: Message) -> None:
    await message.answer_photo(RAW_CHART_URL, caption="История GiftIndex и курс GRAM")


async def main() -> None:
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
