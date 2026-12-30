import asyncio
import json
import os
from datetime import datetime, timezone
import aiohttp
import matplotlib.pyplot as plt

COLLECTIONS_FILE = "collections.json"
DATA_FILE = "data.json"
CHART_FILE = "fng_gauge.png"

TONCENTER_BASE = "https://toncenter.com/api/v3"
TONCENTER_API_KEY = os.getenv("TONCENTER_API_KEY", "")
TG_BOT_TOKEN = os.getenv("BOT_TOKEN", "")
TG_CHANNEL_ID = os.getenv("CHANNEL_ID", "")


def clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def calc_rsi(closes: list[float], period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    gains, losses = [], []
    for i in range(1, period + 1):
        diff = closes[-i] - closes[-i - 1]
        if diff >= 0:
            gains.append(diff)
        else:
            losses.append(abs(diff))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def get_label(val: int) -> str:
    if val < 25:
        return "Экстремальный страх"
    if val < 45:
        return "Страх"
    if val <= 55:
        return "Нейтрально"
    if val < 75:
        return "Жадность"
    return "Экстремальная жадность"


def ton_headers() -> dict[str, str]:
    h = {"Accept": "application/json"}
    if TONCENTER_API_KEY:
        h["X-API-Key"] = TONCENTER_API_KEY
    return h


async def fetch_bybit_momentum(session: aiohttp.ClientSession) -> tuple[float, float]:
    url = "https://api.bybit.com/v5/market/kline?category=spot&symbol=TONUSDT&interval=D&limit=30"
    async with session.get(url, timeout=15) as r:
        data = await r.json()
    klines = data.get("result", {}).get("list", [])
    closes = [float(k[4]) for k in reversed(klines)]
    price = closes[-1] if closes else 0.0
    return clamp(calc_rsi(closes, 14)), price


async def fetch_bybit_funding(session: aiohttp.ClientSession) -> tuple[float, float]:
    url = "https://api.bybit.com/v5/market/tickers?category=linear&symbol=TONUSDT"
    async with session.get(url, timeout=15) as r:
        data = await r.json()
    items = data.get("result", {}).get("list", [])
    if not items:
        return 50.0, 0.0
    funding = float(items[0].get("fundingRate", 0.0))
    return clamp(50.0 + (funding / 0.0005) * 50.0), funding * 100


async def fetch_defillama_tvl(session: aiohttp.ClientSession) -> tuple[float, float]:
    url = "https://api.llama.fi/v2/historicalChainTvl/Ton"
    async with session.get(url, timeout=15) as r:
        data = await r.json()
    if not data or len(data) < 8:
        return 50.0, 0.0
    tvl_now = float(data[-1]["tvl"])
    tvl_7d = float(data[-8]["tvl"])
    pct_7d = ((tvl_now - tvl_7d) / tvl_7d * 100.0) if tvl_7d > 0 else 0.0
    return clamp(50.0 + (pct_7d / 15.0) * 50.0), tvl_now


async def fetch_gifts_onchain(
    session: aiohttp.ClientSession,
    collections: list[str],
    history: list[dict],
    since_utime: int,
) -> tuple[float, dict]:
    if not collections:
        return 50.0, {
            "status": "no_collections",
            "transfers_4h": 0,
            "sales_snap": 0,
            "active": 0,
            "total": 0,
        }

    total_transfers = 0
    total_sales = 0
    active_collections = 0

    for addr in collections:
        tr_count = 0
        sl_count = 0
        params_tr = {
            "collection_address": addr,
            "start_utime": since_utime,
            "limit": 256,
            "sort": "desc",
        }
        async with session.get(
            f"{TONCENTER_BASE}/nft/transfers",
            params=params_tr,
            headers=ton_headers(),
            timeout=20,
        ) as r:
            if r.status == 200:
                tr_count = len((await r.json()).get("nft_transfers", []))

        params_sl = {"collection_address": addr, "limit": 100}
        async with session.get(
            f"{TONCENTER_BASE}/nft/sales",
            params=params_sl,
            headers=ton_headers(),
            timeout=20,
        ) as r:
            if r.status == 200:
                raw_sl = await r.json()
                sl_count = len(raw_sl.get("sales", raw_sl.get("nft_sales", [])))

        total_transfers += tr_count
        total_sales += sl_count
        if tr_count > 0 or sl_count > 0:
            active_collections += 1

        if not TONCENTER_API_KEY:
            await asyncio.sleep(1.1)

    prev_tr = [
        h.get("gifts_onchain", {}).get("transfers_4h", 0)
        for h in history[-12:]
        if h.get("gifts_onchain", {}).get("transfers_4h", 0) > 0
    ]
    baseline = (sum(prev_tr) / len(prev_tr)) if prev_tr else max(total_transfers, 1)

    tr_score = clamp(50.0 * (total_transfers / baseline))
    sl_score = clamp(min(100.0, total_sales * 2.0))
    br_score = clamp((active_collections / len(collections)) * 100.0)
    score = clamp(0.45 * tr_score + 0.30 * sl_score + 0.25 * br_score)

    return score, {
        "status": "ok",
        "transfers_4h": total_transfers,
        "sales_snap": total_sales,
        "active": active_collections,
        "total": len(collections),
    }


def render_chart(history: list[dict], current_val: int, label: str, price: float) -> None:
    fig, ax = plt.subplots(figsize=(8, 4.2), facecolor="#0e1117")
    ax.set_facecolor("#0e1117")

    vals = [h["index"] for h in history[-30:]]
    labels = [h["ts"][5:10] for h in history[-30:]]

    color = "#ef4444" if current_val < 45 else ("#eab308" if current_val <= 55 else "#22c55e")
    ax.plot(range(len(vals)), vals, color=color, linewidth=2.5, marker="o", markersize=4)
    ax.fill_between(range(len(vals)), vals, 0, color=color, alpha=0.15)
    ax.set_ylim(0, 100)
    ax.axhline(50, color="#64748b", linestyle="--", linewidth=1)
    step = max(1, len(labels) // 6)
    ax.set_xticks(range(0, len(labels), step))
    ax.set_xticklabels(labels[::step], color="#94a3b8")
    ax.tick_params(axis="y", colors="#94a3b8")
    ax.set_title(
        f"GiftIndex: {current_val}/100 ({label}) | GRAM: ${price:.4f}",
        color="white",
        fontsize=12,
        pad=12,
    )
    ax.grid(color="#1e293b", linewidth=0.6)
    for spine in ax.spines.values():
        spine.set_color("#1e293b")

    plt.tight_layout()
    plt.savefig(CHART_FILE, dpi=150)
    plt.close()


async def send_to_channel(text: str) -> None:
    if not TG_BOT_TOKEN or not TG_CHANNEL_ID:
        return
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendPhoto"
    form = aiohttp.FormData()
    form.add_field("chat_id", TG_CHANNEL_ID)
    form.add_field("caption", text)
    form.add_field("parse_mode", "HTML")
    with open(CHART_FILE, "rb") as f:
        form.add_field("photo", f, filename=CHART_FILE, content_type="image/png")
        async with aiohttp.ClientSession() as s:
            await s.post(url, data=form)


async def main() -> None:
    collections = []
    if os.path.exists(COLLECTIONS_FILE):
        with open(COLLECTIONS_FILE, "r", encoding="utf-8") as f:
            collections = [
                x.strip()
                for x in json.load(f)
                if isinstance(x, str) and x.strip() and not x.strip().startswith("EQ...")
            ]

    history = []
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            history = json.load(f)

    now_dt = datetime.now(timezone.utc)
    since_utime = int(now_dt.timestamp()) - 4 * 3600

    async with aiohttp.ClientSession() as session:
        mom_score, price = await fetch_bybit_momentum(session)
        fund_score, fund_pct = await fetch_bybit_funding(session)
        tvl_score, tvl_usd = await fetch_defillama_tvl(session)
        gifts_score, gifts_meta = await fetch_gifts_onchain(session, collections, history, since_utime)

    total = int(
        clamp(
            round(0.30 * mom_score + 0.25 * fund_score + 0.20 * tvl_score + 0.25 * gifts_score)
        )
    )
    label = get_label(total)

    snap = {
        "ts": now_dt.isoformat(),
        "index": total,
        "label": label,
        "price_usdt": round(price, 4),
        "funding_pct": round(fund_pct, 4),
        "tvl_usd": round(tvl_usd, 0),
        "gifts_onchain": gifts_meta,
        "parts": {
            "momentum": round(mom_score, 1),
            "funding": round(fund_score, 1),
            "tvl": round(tvl_score, 1),
            "gifts_onchain": round(gifts_score, 1),
        },
    }
    history.append(snap)
    history = history[-365:]
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)

    render_chart(history, total, label, price)

    caption = (
        f"<b>GiftIndex: {total}/100</b> ({label})\n"
        f"💎 <b>Курс GRAM:</b> ${price:.4f}\n\n"
        f"• Цена / RSI: {round(mom_score)}/100\n"
        f"• Фандинг: {round(fund_score)}/100 ({fund_pct:+.4f}%)\n"
        f"• TVL (7д): {round(tvl_score)}/100 (${tvl_usd/1e6:.1f}M)\n"
        f"• Ончейн-подарки: {round(gifts_score)}/100 "
        f"(тр. {gifts_meta['transfers_4h']}, сейлы {gifts_meta['sales_snap']}, "
        f"{gifts_meta['active']}/{gifts_meta['total']})"
    )
    await send_to_channel(caption)


if __name__ == "__main__":
    asyncio.run(main())
