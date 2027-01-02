import asyncio
import json
import logging
import math
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.patches import FancyBboxPatch, Polygon, Wedge
import numpy as np

# ---------------------------------------------------------------------------
# Конфигурация
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
COLLECTIONS_FILE = BASE_DIR / "collections.json"
DATA_FILE = BASE_DIR / "data.json"
CHART_FILE = BASE_DIR / "fng_gauge.png"

TONCENTER_BASE = "https://toncenter.com/api/v3"
TONCENTER_API_KEY = os.getenv("TONCENTER_API_KEY", "").strip()

LOOKBACK_HOURS = int(os.getenv("LOOKBACK_HOURS", "4"))
MAX_HISTORY = 365

ls_log = logging.getLogger("ton_index.long_short")


def clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, float(v)))


def ton_headers() -> dict:
    return {"X-API-Key": TONCENTER_API_KEY} if TONCENTER_API_KEY else {}


def label_for_index(val: int) -> str:
    if val < 25:
        return "Экстремальный страх"
    if val < 45:
        return "Страх"
    if val < 56:
        return "Нейтрально"
    if val < 76:
        return "Жадность"
    return "Экстремальная жадность"


async def safe_get_json(
    session: aiohttp.ClientSession,
    url: str,
    params: dict | None = None,
    headers: dict | None = None,
    timeout: int = 15,
):
    try:
        async with session.get(
            url,
            params=params,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            if resp.status != 200:
                return None
            text = await resp.text()
            if not text or not text.strip():
                return None
            return json.loads(text)
    except Exception:
        return None


def load_json(path: Path, default):
    if not path.exists():
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path: Path, obj) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def calc_rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


# ---------------------------------------------------------------------------
# 1. Цена и Momentum (Bybit -> OKX -> CoinGecko + фолбэк по истории)
# ---------------------------------------------------------------------------
async def fetch_momentum_and_price(
    session: aiohttp.ClientSession,
    history: list[dict],
) -> tuple[float, float, dict]:
    closes: list[float] = []
    spot_price: float | None = None
    source = "none"

    for sym in ("GRAMUSDT", "TONUSDT"):
        bb_tick = await safe_get_json(
            session,
            "https://api.bybit.com/v5/market/tickers",
            params={"category": "spot", "symbol": sym},
        )
        try:
            items = bb_tick["result"]["list"]
            if items:
                spot_price = float(items[0]["lastPrice"])
                source = f"bybit_spot_{sym.lower()}"
                break
        except Exception:
            pass

    for sym in ("GRAMUSDT", "TONUSDT"):
        bb_kl = await safe_get_json(
            session,
            "https://api.bybit.com/v5/market/kline",
            params={"category": "spot", "symbol": sym, "interval": "D", "limit": 30},
        )
        try:
            rows = bb_kl["result"]["list"]
            if rows:
                rows = sorted(rows, key=lambda r: int(r[0]))
                closes = [float(r[4]) for r in rows]
                if spot_price is None:
                    spot_price = closes[-1]
                source = f"bybit_kline_{sym.lower()}"
                break
        except Exception:
            pass

    if not closes:
        for inst in ("GRAM-USDT", "TON-USDT"):
            okx_kl = await safe_get_json(
                session,
                "https://www.okx.com/api/v5/market/candles",
                params={"instId": inst, "bar": "1D", "limit": 30},
            )
            try:
                rows = okx_kl["data"]
                if rows:
                    rows = sorted(rows, key=lambda r: int(r[0]))
                    closes = [float(r[4]) for r in rows]
                    if spot_price is None:
                        spot_price = closes[-1]
                    source = f"okx_kline_{inst.lower()}"
                    break
            except Exception:
                pass

    if spot_price is None:
        for inst in ("GRAM-USDT", "TON-USDT"):
            okx_tick = await safe_get_json(
                session,
                "https://www.okx.com/api/v5/market/ticker",
                params={"instId": inst},
            )
            try:
                spot_price = float(okx_tick["data"][0]["last"])
                source = f"okx_spot_{inst.lower()}"
                break
            except Exception:
                pass

    if spot_price is None:
        cg = await safe_get_json(
            session,
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": "the-open-network", "vs_currencies": "usd"},
        )
        try:
            spot_price = float(cg["the-open-network"]["usd"])
            source = "coingecko"
        except Exception:
            pass

    if spot_price is None and history:
        spot_price = float(history[-1].get("price_usdt", 0.0))
    if spot_price is None:
        spot_price = 0.0

    rsi_val = calc_rsi(closes, 14) if closes else None
    if rsi_val is not None:
        return spot_price, clamp(rsi_val), {"ok": True, "source": source, "rsi": round(rsi_val, 2)}

    prev_price = float(history[-1].get("price_usdt", 0.0)) if history else 0.0
    if spot_price > 0 and prev_price > 0:
        pct = ((spot_price - prev_price) / prev_price) * 100.0
        est_score = clamp(50.0 + pct * 8.0)
        return spot_price, est_score, {"ok": False, "source": f"{source}_delta", "rsi": None}

    return spot_price, 50.0, {"ok": False, "source": source, "rsi": None}


# ---------------------------------------------------------------------------
# 2. Long / Short Ratio
# ---------------------------------------------------------------------------
def _parse_okx_ls(data) -> tuple[float, float] | None:
    if not isinstance(data, dict) or data.get("code") != "0":
        return None
    rows = data.get("data") or []
    if not rows:
        return None
    row = rows[0]
    ratio = None
    if isinstance(row, list) and len(row) >= 2:
        ratio = float(row[1])
    elif isinstance(row, dict):
        raw = row.get("longShortRatio") or row.get("ratio")
        if raw is not None:
            ratio = float(raw)
    if ratio is None or not math.isfinite(ratio) or ratio <= 0:
        return None
    long_pct = (ratio / (1.0 + ratio)) * 100.0
    return ratio, long_pct


def _parse_bybit_ls(data) -> tuple[float, float] | None:
    if not isinstance(data, dict) or data.get("retCode") != 0:
        return None
    items = (data.get("result") or {}).get("list") or []
    if not items:
        return None
    item = items[0]
    buy_r = float(item["buyRatio"])
    sell_r = float(item["sellRatio"])
    if not (math.isfinite(buy_r) and math.isfinite(sell_r)) or buy_r < 0 or sell_r <= 0:
        return None
    ratio = buy_r / sell_r
    total = buy_r + sell_r
    long_pct = (buy_r / total) * 100.0 if total > 0 else 50.0
    return ratio, long_pct


def _parse_gate_ls(data) -> tuple[float, float] | None:
    rows = data if isinstance(data, list) else (data.get("data") if isinstance(data, dict) else None)
    if not rows:
        return None
    last = rows[-1]
    if not isinstance(last, dict):
        return None
    if "long_short" in last and last["long_short"] is not None:
        ratio = float(last["long_short"])
        if math.isfinite(ratio) and ratio > 0:
            return ratio, (ratio / (1.0 + ratio)) * 100.0
    if "long" in last and "short" in last:
        l_val, s_val = float(last["long"]), float(last["short"])
        if math.isfinite(l_val) and math.isfinite(s_val) and l_val >= 0 and s_val > 0:
            return l_val / s_val, (l_val / (l_val + s_val)) * 100.0
    return None


async def fetch_long_short_ratio(
    session: aiohttp.ClientSession,
) -> tuple[float | None, float | None, float | None, dict]:
    candidates = [
        (
            "okx",
            "https://www.okx.com/api/v5/rubik/stat/contracts/long-short-account-ratio",
            {"ccy": "GRAM", "period": "1H"},
            _parse_okx_ls,
        ),
        (
            "bybit",
            "https://api.bybit.com/v5/market/account-ratio",
            {"category": "linear", "symbol": "GRAMUSDT", "period": "1h", "limit": 1},
            _parse_bybit_ls,
        ),
        (
            "gate",
            "https://api.gateio.ws/api/v4/futures/usdt/contract_stats",
            {"contract": "GRAM_USDT", "limit": 1},
            _parse_gate_ls,
        ),
    ]

    proxy_url = os.getenv("LONG_SHORT_PROXY_URL", "").strip()
    if proxy_url:
        def _parse_proxy(data):
            if not isinstance(data, dict) or data.get("ok") is not True:
                return None
            ratio = float(data["ratio"])
            if not math.isfinite(ratio) or ratio <= 0:
                return None
            long_pct = float(data.get("long_pct", (ratio / (1.0 + ratio)) * 100.0))
            return ratio, long_pct
        candidates.append(("proxy", proxy_url, None, _parse_proxy))

    async def probe(name: str, url: str, params: dict | None, parser):
        status = None
        try:
            async with session.get(
                url,
                params=params,
                headers={"Accept": "application/json"},
                timeout=aiohttp.ClientTimeout(total=7),
            ) as resp:
                status = resp.status
                if status != 200:
                    ls_log.warning("long_short source=%s http_status=%s", name, status)
                    return None
                payload = await resp.json()
                parsed = parser(payload)
                if parsed is None:
                    ls_log.warning("long_short source=%s empty_or_invalid", name)
                    return None
                ratio, long_pct = parsed
                return {
                    "source": name,
                    "http_status": status,
                    "ratio": round(ratio, 4),
                    "long_pct": round(long_pct, 2),
                }
        except Exception as exc:
            ls_log.warning("long_short source=%s status=%s err=%s", name, status, type(exc).__name__)
            return None

    results = await asyncio.gather(*(probe(*c) for c in candidates))
    valid = [r for r in results if r is not None]

    if not valid:
        return None, None, None, {
            "ok": False,
            "count": 0,
            "sources": [],
        }

    avg_long_pct = clamp(sum(r["long_pct"] for r in valid) / len(valid), 0.1, 99.9)
    avg_ratio = avg_long_pct / (100.0 - avg_long_pct)
    score = clamp(avg_long_pct)

    ls_log.info(
        "long_short avg count=%d sources=%s ratio=%.4f long_pct=%.2f score=%.1f",
        len(valid),
        [r["source"] for r in valid],
        avg_ratio,
        avg_long_pct,
        score,
    )

    return avg_ratio, avg_long_pct, score, {
        "ok": True,
        "count": len(valid),
        "sources": [r["source"] for r in valid],
        "details": valid,
    }


# ---------------------------------------------------------------------------
# 3. TVL (DefiLlama)
# ---------------------------------------------------------------------------
async def fetch_tvl(session: aiohttp.ClientSession) -> tuple[float, float]:
    data = await safe_get_json(session, "https://api.llama.fi/v2/historicalChainTvl/TON")
    if not isinstance(data, list) or len(data) < 2:
        return 0.0, 50.0
    curr = float(data[-1].get("tvl", 0.0))
    idx_7d = max(0, len(data) - 8)
    prev = float(data[idx_7d].get("tvl", curr)) or 1.0
    pct_7d = ((curr - prev) / prev) * 100.0
    score = clamp(50.0 + pct_7d * 2.5)
    return curr, score


# ---------------------------------------------------------------------------
# 4. Глобальный рынок (Alternative.me F&G + BTC)
# ---------------------------------------------------------------------------
async def fetch_market_context(session: aiohttp.ClientSession) -> tuple[int | None, str, float, float, float]:
    global_fng: int | None = None
    global_label = "N/A"
    fng_data = await safe_get_json(session, "https://api.alternative.me/fng/?limit=1")
    try:
        item = fng_data["data"][0]
        global_fng = int(item["value"])
        global_label = str(item.get("value_classification", ""))
    except Exception:
        pass

    btc_price, btc_24h = 0.0, 0.0
    cg = await safe_get_json(
        session,
        "https://api.coingecko.com/api/v3/simple/price",
        params={"ids": "bitcoin", "vs_currencies": "usd", "include_24hr_change": "true"},
    )
    try:
        btc_price = float(cg["bitcoin"]["usd"])
        btc_24h = float(cg["bitcoin"].get("usd_24h_change", 0.0))
    except Exception:
        pass

    if global_fng is not None:
        market_score = clamp(global_fng)
    else:
        market_score = clamp(50.0 + btc_24h * 4.0)

    return global_fng, global_label, btc_price, btc_24h, market_score


# ---------------------------------------------------------------------------
# 5. Ончейн-подарки (TON Center v3)
# ---------------------------------------------------------------------------
async def fetch_gifts_onchain_fast(
    session: aiohttp.ClientSession,
    collections: list[str],
    history: list[dict],
    since_utime: int,
    concurrency: int = 4,
) -> tuple[float, dict]:
    if not collections:
        return 50.0, {
            "status": "no_collections",
            "transfers_4h": 0,
            "sales_snap": 0,
            "active": 0,
            "total": 0,
        }

    sem = asyncio.Semaphore(concurrency if TONCENTER_API_KEY else 1)

    async def check_one(addr: str) -> tuple[int, int]:
        async with sem:
            tr_data = await safe_get_json(
                session,
                f"{TONCENTER_BASE}/nft/transfers",
                params={
                    "collection_address": addr,
                    "start_utime": since_utime,
                    "limit": 256,
                    "sort": "desc",
                },
                headers=ton_headers(),
            )
            tr_count = len(tr_data.get("nft_transfers", [])) if isinstance(tr_data, dict) else 0

            sl_data = await safe_get_json(
                session,
                f"{TONCENTER_BASE}/nft/sales",
                params={"collection_address": addr, "limit": 100},
                headers=ton_headers(),
            )
            sl_count = (
                len(sl_data.get("sales", sl_data.get("nft_sales", [])))
                if isinstance(sl_data, dict)
                else 0
            )

            if not TONCENTER_API_KEY:
                await asyncio.sleep(1.1)
            return tr_count, sl_count

    results = await asyncio.gather(*(check_one(addr) for addr in collections))
    total_transfers = sum(t for t, _ in results)
    total_sales = sum(s for _, s in results)
    active_collections = sum(1 for t, s in results if t > 0 or s > 0)

    prev_tr = [
        h.get("gifts_onchain", {}).get("transfers_4h", 0)
        for h in history[-12:]
        if h.get("gifts_onchain", {}).get("transfers_4h", 0) > 0
    ]
    baseline = (sum(prev_tr) / len(prev_tr)) if prev_tr else max(total_transfers, 1)

    tr_score = clamp(50.0 * (total_transfers / baseline))
    br_score = clamp((active_collections / len(collections)) * 100.0)
    if total_sales > 0:
        sl_score = clamp(min(100.0, total_sales * 2.0))
        score = clamp(0.45 * tr_score + 0.30 * sl_score + 0.25 * br_score)
    else:
        score = clamp(0.65 * tr_score + 0.35 * br_score)

    return score, {
        "status": "ok",
        "transfers_4h": total_transfers,
        "sales_snap": total_sales,
        "active": active_collections,
        "total": len(collections),
    }


# ---------------------------------------------------------------------------
# 6. Отрисовка неоновой инфографики (fng_gauge.png)
# ---------------------------------------------------------------------------
def _draw_ton_diamond(ax, cx: float, cy: float, size: float = 10.0, color: str = "#00d8ff") -> None:
    """Рисует векторный бриллиант вместо эмодзи (работает без спецшрифтов в Linux)."""
    pts = [
        (cx - size * 0.55, cy + size * 0.45),
        (cx + size * 0.55, cy + size * 0.45),
        (cx + size * 0.90, cy + size * 0.05),
        (cx, cy - size * 0.85),
        (cx - size * 0.90, cy + size * 0.05),
    ]
    ax.add_patch(Polygon(pts, closed=True, facecolor="none", edgecolor=color, linewidth=1.8, zorder=10))
    ax.plot(
        [cx - size * 0.90, cx + size * 0.90],
        [cy + size * 0.05, cy + size * 0.05],
        color=color,
        linewidth=1.2,
        alpha=0.85,
        zorder=10,
    )
    ax.plot(
        [cx, cx],
        [cy + size * 0.45, cy - size * 0.85],
        color=color,
        linewidth=1.2,
        alpha=0.85,
        zorder=10,
    )


def render_chart(history: list[dict], current_val: int, label: str, price: float) -> None:
    plt.style.use("dark_background")

    fig = plt.figure(figsize=(12, 6.4), facecolor="#060b16")
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 1200)
    ax.set_ylim(0, 640)
    ax.axis("off")
    ax.set_facecolor("#060b16")

    def draw_card(x, y, w, h, edge="#1d6fa5", fill="#091529", lw=1.5):
        patch = FancyBboxPatch(
            (x, y),
            w,
            h,
            boxstyle="round,pad=0,rounding_size=18",
            linewidth=lw,
            edgecolor=edge,
            facecolor=fill,
            alpha=1.0,
            zorder=1,
        )
        ax.add_patch(patch)

    # 1. Шапка
    draw_card(24, 566, 1152, 52, edge="#1d6fa5", fill="#091324")
    _draw_ton_diamond(ax, 50, 592, size=10.5, color="#00e5ff")
    ax.text(68, 592, "TON INDEX", color="#00e5ff", fontsize=15, fontweight="bold", va="center", zorder=5)
    ax.text(
        212,
        592,
        "•  Индекс страха и жадности блокчейна TON",
        color="#7dd3fc",
        fontsize=11.0,
        va="center",
        zorder=5,
    )

    ts_str = ""
    if history:
        ts_str = str(history[-1].get("ts", ""))[:16].replace("T", " ") + " UTC"
    ax.text(
        1154,
        592,
        "@AtlantCrypto24" + (f"  |  {ts_str}" if ts_str else ""),
        color="#94a3b8",
        fontsize=11,
        va="center",
        ha="right",
        zorder=5,
    )

    # 2. Левый блок: неоновый спидометр
    draw_card(24, 244, 430, 304, edge="#1d6fa5", fill="#081426")

    cx, cy = 239, 342
    r_outer, r_inner = 138, 104

    segments = [
        (180, 144, "#172554"),
        (144, 108, "#1d4ed8"),
        (108, 72,  "#0284c7"),
        (72,  36,  "#00d8ff"),
        (36,  0,   "#a5f3fc"),
    ]
    for a1, a2, col in segments:
        wedge = Wedge(
            (cx, cy),
            r_outer,
            a2,
            a1,
            width=r_outer - r_inner,
            facecolor=col,
            edgecolor="#060b16",
            linewidth=3.2,
            alpha=0.98,
            zorder=3,
        )
        ax.add_patch(wedge)

    # Кольцевой указатель на дуге (не перекрывает число в центре)
    val = clamp(current_val, 0, 100)
    angle_deg = 180.0 - (val / 100.0) * 180.0
    angle_rad = np.deg2rad(angle_deg)
    x1 = cx + (r_inner - 6) * np.cos(angle_rad)
    y1 = cy + (r_inner - 6) * np.sin(angle_rad)
    x2 = cx + (r_outer + 8) * np.cos(angle_rad)
    y2 = cy + (r_outer + 8) * np.sin(angle_rad)

    ax.plot([x1, x2], [y1, y2], color="#00f0ff", linewidth=10, alpha=0.35, solid_capstyle="round", zorder=5)
    ax.plot([x1, x2], [y1, y2], color="#ffffff", linewidth=4.2, solid_capstyle="round", zorder=6)
    ax.scatter([x2], [y2], s=55, color="#00f0ff", edgecolors="#ffffff", linewidth=1.5, zorder=7)

    # Число в чистом центре спидометра
    ax.text(
        cx,
        cy + 40,
        f"{int(round(val))}",
        color="#ffffff",
        fontsize=46,
        fontweight="bold",
        ha="center",
        va="center",
        zorder=8,
    )
    ax.text(cx, cy + 2, "/ 100", color="#7dd3fc", fontsize=13.5, ha="center", va="center", zorder=8)
    ax.text(
        cx,
        276,
        label.upper(),
        color="#00e5ff",
        fontsize=14.5,
        fontweight="bold",
        ha="center",
        va="center",
        zorder=8,
    )

    # 3. Правый блок: 5 метрик + курсы
    draw_card(474, 244, 702, 304, edge="#1d6fa5", fill="#081426")

    last = history[-1] if history else {}
    parts = last.get("parts") or {}
    btc = float(last.get("btc_price", 0.0) or 0.0)
    btc_pct = float(last.get("btc_24h_pct", 0.0) or 0.0)
    tvl_m = float(last.get("tvl_usd", 0.0) or 0.0) / 1e6
    gifts = last.get("gifts_onchain") or {}

    _draw_ton_diamond(ax, 504, 520, size=9.5, color="#00e5ff")
    ax.text(
        522,
        520,
        f"GRAM: ${price:.4f}",
        color="#00e5ff",
        fontsize=14.5,
        fontweight="bold",
        va="center",
        zorder=5,
    )
    if btc > 0:
        sign = "+" if btc_pct >= 0 else ""
        ax.text(
            1152,
            520,
            f"BTC: ${btc:,.0f} ({sign}{btc_pct:.2f}%)",
            color="#bae6fd",
            fontsize=12.5,
            ha="right",
            va="center",
            zorder=5,
        )

    metrics = [
        ("Общий рынок (F&G)", parts.get("market", 50), ""),
        ("Цена / RSI (14д)", parts.get("momentum", 50), ""),
        ("Лонг/Шорт", parts.get("long_short", 50), ""),
        ("TVL (7д)", parts.get("tvl", 50), f"${tvl_m:.1f}M"),
        ("Ончейн-подарки", parts.get("gifts_onchain", 50), f"тр. {gifts.get('transfers_4h', 0)}"),
    ]

    y_top = 470
    row_gap = 46
    for idx, (m_label, m_val, extra) in enumerate(metrics):
        y = y_top - idx * row_gap
        v = clamp(float(m_val if m_val is not None else 50), 0, 100)
        suffix = f" ({extra})" if extra else ""
        ax.text(498, y, m_label, color="#cbd5e1", fontsize=12, va="center", zorder=5)
        ax.text(
            1152,
            y,
            f"{round(v)}/100{suffix}",
            color="#7dd3fc",
            fontsize=11.5,
            va="center",
            ha="right",
            zorder=5,
        )

        bar_x, bar_w, bar_h = 695, 240, 10
        ax.add_patch(
            FancyBboxPatch(
                (bar_x, y - bar_h / 2),
                bar_w,
                bar_h,
                boxstyle="round,pad=0,rounding_size=5",
                linewidth=0,
                facecolor="#112642",
                zorder=3,
            )
        )
        fill_w = max(8.0, bar_w * (v / 100.0))
        bar_col = "#00e5ff" if v >= 45 else "#2563eb"
        ax.add_patch(
            FancyBboxPatch(
                (bar_x, y - bar_h / 2),
                fill_w,
                bar_h,
                boxstyle="round,pad=0,rounding_size=5",
                linewidth=0,
                facecolor=bar_col,
                zorder=4,
            )
        )

    # 4. Нижний блок: график истории
    draw_card(24, 24, 1152, 200, edge="#1d6fa5", fill="#081426")
    chart_ax = fig.add_axes([0.065, 0.08, 0.89, 0.22], zorder=5)
    chart_ax.set_facecolor("#081426")

    if history:
        dates = [datetime.fromisoformat(h["ts"].replace("Z", "+00:00")) for h in history[-60:]]
        values = [int(h["index"]) for h in history[-60:]]
        chart_ax.plot(dates, values, color="#00f0ff", linewidth=2.6, zorder=4)
        chart_ax.plot(dates, values, color="#38bdf8", linewidth=7.0, alpha=0.22, zorder=3)
        chart_ax.fill_between(dates, values, 0, color="#00d8ff", alpha=0.14, zorder=2)
        chart_ax.axhline(50, color="#38bdf8", linestyle="--", linewidth=1.0, alpha=0.45, zorder=1)
        chart_ax.scatter(
            [dates[-1]],
            [values[-1]],
            color="#ffffff",
            edgecolors="#00f0ff",
            linewidth=2.4,
            s=48,
            zorder=5,
        )
        chart_ax.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d %H:%M"))
        chart_ax.tick_params(axis="x", colors="#7dd3fc", labelsize=8.5)

    chart_ax.set_ylim(0, 100)
    chart_ax.set_yticks([0, 50, 100])
    chart_ax.tick_params(axis="y", colors="#7dd3fc", labelsize=8.5)
    chart_ax.grid(color="#153252", linewidth=0.7, alpha=0.65)
    for spine in ("top", "right"):
        chart_ax.spines[spine].set_visible(False)
    for spine in ("bottom", "left"):
        chart_ax.spines[spine].set_color("#1e4976")

    plt.savefig(CHART_FILE, dpi=150, facecolor="#060b16")
    plt.close(fig)


# ---------------------------------------------------------------------------
# Точка входа
# ---------------------------------------------------------------------------
async def main() -> None:
    history: list[dict] = load_json(DATA_FILE, [])
    if not isinstance(history, list):
        history = []

    raw_collections = load_json(COLLECTIONS_FILE, [])
    collections = [
        str(x).strip()
        for x in raw_collections
        if isinstance(x, str) and str(x).strip().startswith(("EQ", "UQ"))
    ] if isinstance(raw_collections, list) else []

    since_utime = int(time.time()) - LOOKBACK_HOURS * 3600

    async with aiohttp.ClientSession(headers={"User-Agent": "TonIndex/1.0"}) as session:
        price, mom_score, mom_meta = await fetch_momentum_and_price(session, history)
        ls_ratio, long_pct, ls_score_raw, ls_meta = await fetch_long_short_ratio(session)
        tvl_usd, tvl_score = await fetch_tvl(session)
        global_fng, global_label, btc_price, btc_24h, market_score = await fetch_market_context(session)
        gifts_score, gifts_meta = await fetch_gifts_onchain_fast(
            session, collections, history, since_utime
        )

        market_pull = 0.0
        if global_fng is not None and global_fng < 25:
            market_pull = ((25 - global_fng) / 25.0) * 6.0

        mom_adj = clamp(mom_score - market_pull)
        tvl_adj = clamp(tvl_score - market_pull * 0.5)
        gifts_adj = clamp(gifts_score - market_pull * 0.5)

        if ls_score_raw is not None:
            ls_adj = clamp(ls_score_raw - market_pull)
            total = int(
                clamp(
                    round(
                        0.20 * mom_adj
                        + 0.12 * ls_adj
                        + 0.12 * tvl_adj
                        + 0.20 * gifts_adj
                        + 0.36 * market_score
                    )
                )
            )
        else:
            total = int(
                clamp(
                    round(
                        0.20 * mom_adj
                        + 0.12 * tvl_adj
                        + 0.25 * gifts_adj
                        + 0.43 * market_score
                    )
                )
            )

        label = label_for_index(total)

        snap = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "index": total,
            "label": label,
            "price_usdt": round(price, 6),
            "long_short_ratio": round(ls_ratio, 4) if ls_ratio is not None else None,
            "long_pct": round(long_pct, 2) if long_pct is not None else None,
            "tvl_usd": round(tvl_usd, 2),
            "global_fng": global_fng,
            "global_label": global_label,
            "btc_price": round(btc_price, 2),
            "btc_24h_pct": round(btc_24h, 2),
            "sources": {
                "momentum": mom_meta,
                "long_short": ls_meta,
            },
            "gifts_onchain": gifts_meta,
            "parts": {
                "momentum": round(mom_score, 1),
                "long_short": round(ls_score_raw, 1) if ls_score_raw is not None else None,
                "tvl": round(tvl_score, 1),
                "gifts_onchain": round(gifts_score, 1),
                "market": round(market_score, 1),
            },
        }

        history.append(snap)
        history = history[-MAX_HISTORY:]
        save_json(DATA_FILE, history)

        render_chart(history, total, label, price)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    asyncio.run(main())
