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

# ---------------------------------------------------------------------------
# Конфигурация
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
COLLECTIONS_FILE = BASE_DIR / "collections.json"
DATA_FILE = BASE_DIR / "data.json"
CHART_FILE = BASE_DIR / "fng_gauge.png"

TONCENTER_BASE = "https://toncenter.com/api/v3"
TONCENTER_API_KEY = os.getenv("TONCENTER_API_KEY", "").strip()

TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN", "").strip()
TG_CHAT_ID = os.getenv("TG_CHAT_ID", "").strip()

LOOKBACK_HOURS = int(os.getenv("LOOKBACK_HOURS", "4"))
MAX_HISTORY = 365

# Мягкий масштаб фандинга (в духе классического сглаженного индекса, а не ×1000)
FUNDING_SCALE = float(os.getenv("FUNDING_SCALE", "350.0"))
FUNDING_DEADBAND_PCT = float(os.getenv("FUNDING_DEADBAND_PCT", "0.01"))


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


def funding_rate_to_score(rate_pct: float) -> float:
    # Мёртвая зона вокруг ±0.01% (8ч), затем плавная шкала с лёгким штрафом за крайний перегрев
    if abs(rate_pct) <= FUNDING_DEADBAND_PCT:
        return 50.0
    shifted = rate_pct - FUNDING_DEADBAND_PCT if rate_pct > 0 else rate_pct + FUNDING_DEADBAND_PCT
    base = 50.0 + shifted * FUNDING_SCALE
    if base > 75.0:
        base -= (base - 75.0) * 0.5
    return clamp(base)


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
# 2. Фандинг GRAM / TON в пересчёте на 8 часов
# ---------------------------------------------------------------------------
FUNDING_MAX_AGE = 6 * 3600
FUNDING_BYBIT = "https://api.bybit.com/v5/market/tickers"
FUNDING_OKX = "https://www.okx.com/api/v5/public/funding-rate"
FUNDING_GATE_BASE = "https://api.gateio.ws/api/v4/futures/usdt/contracts"
FUNDING_EXTENDED = "https://api.starknet.extended.exchange/api/v1/info/markets"
funding_log = logging.getLogger("ton_index.funding")


def _funding_check(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _funding_number(value) -> float:
    _funding_check(
        isinstance(value, (str, int, float)) and not isinstance(value, bool),
        "expected a numeric value",
    )
    value = float(value)
    _funding_check(math.isfinite(value), "non-finite value")
    return value


def _funding_recent(timestamp: float, now: float) -> None:
    _funding_check(
        now - FUNDING_MAX_AGE <= timestamp <= now + 60,
        "quote timestamp is stale or in the future",
    )


def _funding_pct(rate, hours, settles_at: float, now: float) -> float:
    hours = _funding_number(hours)
    _funding_check(0 < hours <= 24, "invalid funding interval")
    _funding_check(
        now - 3600 <= settles_at <= now + hours * 3600 + 3600,
        "settlement timestamp is stale or inconsistent with the interval",
    )
    return _funding_number(_funding_number(rate) * 100 * (8 / hours))


def _make_bybit_parser(expected_symbol: str):
    def _parse(data, now):
        _funding_check(data.get("retCode") == 0, "Bybit API error")
        items = data.get("result", {}).get("list") or []
        _funding_check(bool(items), "Bybit empty list")
        quote = items[0]
        _funding_check(quote.get("symbol") == expected_symbol, "wrong Bybit contract")
        _funding_recent(_funding_number(data["time"]) / 1000, now)
        return _funding_pct(
            quote["fundingRate"],
            quote["fundingIntervalHour"],
            _funding_number(quote["nextFundingTime"]) / 1000,
            now,
        )
    return _parse


def _make_okx_parser(expected_inst: str):
    def _parse(data, now):
        _funding_check(data.get("code") == "0", "OKX API error")
        items = data.get("data") or []
        _funding_check(bool(items), "OKX empty list")
        quote = items[0]
        _funding_check(
            quote.get("instId") == expected_inst and quote.get("instType") == "SWAP",
            "wrong OKX contract",
        )
        _funding_recent(_funding_number(quote["ts"]) / 1000, now)
        settlement = _funding_number(quote["fundingTime"])
        if quote.get("prevFundingTime") not in (None, ""):
            period_ms = settlement - _funding_number(quote["prevFundingTime"])
        else:
            period_ms = _funding_number(quote["nextFundingTime"]) - settlement
        return _funding_pct(quote["fundingRate"], period_ms / 3_600_000, settlement / 1000, now)
    return _parse


def _make_gate_parser(expected_name: str):
    def _parse(quote, now):
        _funding_check(
            quote.get("name") == expected_name
            and quote.get("status") == "trading"
            and quote.get("in_delisting") is False,
            "Gate contract is not active",
        )
        return _funding_pct(
            quote["funding_rate"],
            _funding_number(quote["funding_interval"]) / 3600,
            _funding_number(quote["funding_next_apply"]),
            now,
        )
    return _parse


def _make_extended_parser(expected_market: str):
    def _parse(data, now):
        _funding_check(data.get("status") == "OK", "Extended API error")
        items = data.get("data") or []
        _funding_check(bool(items), "Extended empty list")
        market = items[0]
        _funding_check(
            market.get("name") == expected_market
            and market.get("type") == "PERPETUAL"
            and market.get("status") == "ACTIVE"
            and market.get("active") is True,
            "Extended contract is not active",
        )
        quote = market["marketStats"]
        return _funding_pct(
            quote["fundingRate"],
            1,
            _funding_number(quote["nextFundingRate"]) / 1000,
            now,
        )
    return _parse


def _proxy_funding(data, now):
    _funding_check(
        data.get("ok") is True
        and data.get("source") in ("gate", "bybit", "okx", "extended")
        and data.get("interval") == "8h",
        "proxy response does not match funding schema",
    )
    fetched = _funding_number(data["fetched_at"])
    valid_until = _funding_number(data["valid_until"])
    _funding_recent(fetched, now)
    _funding_check(now < valid_until <= fetched + 600, "proxy quote has expired")
    return _funding_number(data["rate_pct"])


def _funding_candidates():
    return (
        ("bybit_gram", FUNDING_BYBIT, {"category": "linear", "symbol": "GRAMUSDT"}, _make_bybit_parser("GRAMUSDT")),
        ("bybit_ton", FUNDING_BYBIT, {"category": "linear", "symbol": "TONUSDT"}, _make_bybit_parser("TONUSDT")),
        ("okx_gram", FUNDING_OKX, {"instId": "GRAM-USDT-SWAP"}, _make_okx_parser("GRAM-USDT-SWAP")),
        ("okx_ton", FUNDING_OKX, {"instId": "TON-USDT-SWAP"}, _make_okx_parser("TON-USDT-SWAP")),
        ("gate_gram", f"{FUNDING_GATE_BASE}/GRAM_USDT", None, _make_gate_parser("GRAM_USDT")),
        ("gate_ton", f"{FUNDING_GATE_BASE}/TON_USDT", None, _make_gate_parser("TON_USDT")),
        ("extended_gram", FUNDING_EXTENDED, {"market": "GRAM-USD"}, _make_extended_parser("GRAM-USD")),
        ("extended_ton", FUNDING_EXTENDED, {"market": "TON-USD"}, _make_extended_parser("TON-USD")),
    )


def _funding_excerpt(text: str) -> str:
    return " ".join("".join(c if c.isprintable() else " " for c in text[:320]).split())[:220]


async def _try_funding(session, name, url, params, parser):
    status = None
    body = ""
    try:
        async with session.get(
            url,
            params=params,
            headers={"Accept": "application/json"},
            timeout=aiohttp.ClientTimeout(total=7),
            allow_redirects=False,
        ) as resp:
            status = resp.status
            if status != 200:
                body = (await resp.content.read(320)).decode("utf-8", "replace")
                raise ValueError("unexpected HTTP status")
            body = await resp.text(errors="replace")
            rate_pct = parser(json.loads(body), time.time())
    except (aiohttp.ClientError, TimeoutError) as exc:
        funding_log.warning(
            "funding source=%s http_status=%s error=%s body=%r",
            name, status, type(exc).__name__, _funding_excerpt(body),
        )
        return None, status
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError) as exc:
        funding_log.warning(
            "funding source=%s http_status=%s error=%s body=%r",
            name, status, _funding_excerpt(str(exc)), _funding_excerpt(body),
        )
        return None, status
    funding_log.info("funding source=%s http_status=%s interval=8h rate_pct=%+.8f", name, status, rate_pct)
    return rate_pct, status


async def fetch_funding(session: aiohttp.ClientSession) -> tuple[float | None, float | None, dict]:
    candidates = list(_funding_candidates())
    proxy_url = os.getenv("FUNDING_PROXY_URL", "").strip()
    if proxy_url:
        candidates.append(("funding_proxy", proxy_url, None, _proxy_funding))

    last_name, last_status = "none", None
    for name, url, params, parser in candidates:
        last_name = name
        rate_pct, status = await _try_funding(session, name, url, params, parser)
        last_status = status
        if rate_pct is not None:
            return rate_pct, funding_rate_to_score(rate_pct), {
                "ok": True,
                "source": name,
                "interval": "8h",
                "http_status": status,
            }
    return None, None, {
        "ok": False,
        "source": last_name if candidates else "none",
        "interval": None,
        "http_status": last_status,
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
# 6. Отрисовка графика fng_gauge.png
# ---------------------------------------------------------------------------
def render_chart(history: list[dict], current_val: int, label: str, price: float) -> None:
    plt.style.use("dark_background")
    fig, ax = plt.subplots(figsize=(10, 4.8), facecolor="#0d1117")
    ax.set_facecolor("#0d1117")

    dates = [datetime.fromisoformat(h["ts"].replace("Z", "+00:00")) for h in history[-60:]]
    values = [int(h["index"]) for h in history[-60:]]

    line_color = "#ff4d4f" if current_val < 45 else ("#fadb14" if current_val < 56 else "#52c41a")
    ax.plot(dates, values, color=line_color, linewidth=2.4, marker="o", markersize=4)
    ax.fill_between(dates, values, 0, color=line_color, alpha=0.14)
    ax.axhline(50, color="#6e7681", linestyle=":", linewidth=1.2)

    ax.set_ylim(0, 100)
    ax.grid(color="#21262d", linewidth=0.8)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d %H:%M"))
    fig.autofmt_xdate(rotation=25)

    ax.set_title(
        f"Ton Index: {current_val}/100 ({label}) | GRAM: ${price:.4f}",
        color="white",
        fontsize=12,
        pad=12,
    )
    plt.tight_layout()
    plt.savefig(CHART_FILE, dpi=140, facecolor="#0d1117")
    plt.close(fig)


async def send_telegram_photo(session: aiohttp.ClientSession, caption: str) -> None:
    if not TG_BOT_TOKEN or not TG_CHAT_ID or not CHART_FILE.exists():
        return
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendPhoto"
    form = aiohttp.FormData()
    form.add_field("chat_id", TG_CHAT_ID)
    form.add_field("caption", caption)
    form.add_field("parse_mode", "HTML")
    with open(CHART_FILE, "rb") as f:
        form.add_field("photo", f, filename="fng_gauge.png", content_type="image/png")
        try:
            async with session.post(url, data=form, timeout=aiohttp.ClientTimeout(total=30)):
                pass
        except Exception:
            pass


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
        fund_pct_raw, fund_score_raw, fund_meta = await fetch_funding(session)
        tvl_usd, tvl_score = await fetch_tvl(session)
        global_fng, global_label, btc_price, btc_24h, market_score = await fetch_market_context(session)
        gifts_score, gifts_meta = await fetch_gifts_onchain_fast(
            session, collections, history, since_utime
        )

        # Мягкий макро-сдвиг при экстремальном страхе
        market_pull = 0.0
        if global_fng is not None and global_fng < 25:
            market_pull = ((25 - global_fng) / 25.0) * 6.0

        mom_adj = clamp(mom_score - market_pull)
        tvl_adj = clamp(tvl_score - market_pull * 0.5)
        gifts_adj = clamp(gifts_score - market_pull * 0.5)

        if fund_score_raw is not None:
            fund_adj = clamp(fund_score_raw - market_pull)
            total = int(
                clamp(
                    round(
                        0.20 * mom_adj
                        + 0.08 * fund_adj
                        + 0.12 * tvl_adj
                        + 0.20 * gifts_adj
                        + 0.40 * market_score
                    )
                )
            )
        else:
            # Перераспределяем 0.08 фандинга: +0.05 в рынок, +0.03 в подарки
            total = int(
                clamp(
                    round(
                        0.20 * mom_adj
                        + 0.12 * tvl_adj
                        + 0.23 * gifts_adj
                        + 0.45 * market_score
                    )
                )
            )

        label = label_for_index(total)

        snap = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "index": total,
            "label": label,
            "price_usdt": round(price, 6),
            "funding_pct": round(fund_pct_raw, 5) if fund_pct_raw is not None else None,
            "tvl_usd": round(tvl_usd, 2),
            "global_fng": global_fng,
            "global_label": global_label,
            "btc_price": round(btc_price, 2),
            "btc_24h_pct": round(btc_24h, 2),
            "sources": {
                "momentum": mom_meta,
                "funding": fund_meta,
            },
            "gifts_onchain": gifts_meta,
            "parts": {
                "momentum": round(mom_score, 1),
                "funding": round(fund_score_raw, 1) if fund_score_raw is not None else None,
                "tvl": round(tvl_score, 1),
                "gifts_onchain": round(gifts_score, 1),
                "market": round(market_score, 1),
            },
        }

        history.append(snap)
        history = history[-MAX_HISTORY:]
        save_json(DATA_FILE, history)

        render_chart(history, total, label, price)

        btc_line = f"₿ <b>BTC:</b> ${btc_price:,.0f} ({btc_24h:+.2f}%)\n" if btc_price > 0 else ""
        market_line = (
            f"• Общий рынок (F&G): {global_fng}/100 ({global_label})\n"
            if global_fng is not None
            else ""
        )
        if fund_score_raw is not None and fund_pct_raw is not None:
            fund_line = f"• Фандинг: {round(fund_score_raw)}/100 ({fund_pct_raw:+.4f}%)\n"
        else:
            fund_line = "• Фандинг: н/д (вес перераспределён)\n"

        caption = (
            f"<b>Ton Index: {total}/100</b> ({label})\n"
            f"💎 <b>Курс GRAM:</b> ${price:.4f}\n\n"
            f"{btc_line}"
            f"{market_line}"
            f"• Цена / RSI: {round(mom_score)}/100\n"
            f"{fund_line}"
            f"• TVL (7д): {round(tvl_score)}/100 (${tvl_usd/1e6:.1f}M)\n"
            f"• Ончейн-подарки: {round(gifts_score)}/100 "
            f"(тр. {gifts_meta['transfers_4h']}, сейлы {gifts_meta['sales_snap']}, "
            f"{gifts_meta['active']}/{gifts_meta['total']})"
        )

        await send_telegram_photo(session, caption)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    asyncio.run(main())
