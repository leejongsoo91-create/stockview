"""
backtest_us_strategies.py — 작업 지시서 47: 미국 주식 5전략 과거 시험 (5년 일봉)

실행:
  .venv/bin/python scripts/backtest_us_strategies.py              # 수집 + 분석 전체
  .venv/bin/python scripts/backtest_us_strategies.py --fetch-only # 자료 수집만
  .venv/bin/python scripts/backtest_us_strategies.py --analyze-only # 저장된 자료로 분석만
  .venv/bin/python scripts/backtest_us_strategies.py --test-one   # AAPL 1종목 수집 테스트
"""
from __future__ import annotations

import argparse
import bisect
import csv
import json
import logging
import math
import os
import random
import re
import sys
import threading
import time
from collections import defaultdict
from datetime import datetime, date
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import data_fetcher  # noqa: E402

# ── 경로 & 상수 ────────────────────────────────────────────────────────────────
OUT_DIR = ROOT / "logs" / "analysis" / "us_bt"
DATA_DIR = OUT_DIR / "data"
EARN_DIR = OUT_DIR / "earn"
UNIVERSE_PATH = OUT_DIR / "universe.json"
FETCH_META_PATH = OUT_DIR / "fetch_meta.json"

YAHOO_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
NY_TZ = ZoneInfo("America/New_York")

COST_DEFAULT = 0.001   # 0.1% 편도
COST_SMALL_B = 0.0025  # B 묶음 시총 50억 달러 미만: 0.25% 편도
MCAP_THRESHOLD_B = 5.0 # 50억 달러 (십억 달러 단위)

RANDOM_REPEATS = 20
RANDOM_SEED = 42

YAHOO_MIN_INTERVAL = 1.05    # 초 (1초에 1번 이하)
SEC_MIN_INTERVAL = 1.02      # 초 (1초에 1번 이하, SEC 제한 10/s 대비 보수적)
EARN_SINCE_DATE = "2021-11-01"


def safe_fname(ticker: str) -> str:
    sym = data_fetcher.yahoo_symbol(ticker)
    return re.sub(r"[^A-Za-z0-9._\-]", "_", sym)


def _ensure_dirs() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    EARN_DIR.mkdir(parents=True, exist_ok=True)


# ── 1) 자료 받기 ───────────────────────────────────────────────────────────────
def fetch_universe(force: bool = False) -> dict:
    _ensure_dirs()
    if UNIVERSE_PATH.exists() and not force:
        with open(UNIVERSE_PATH, "r", encoding="utf-8") as f:
            u = json.load(f)
        if u.get("A") and u.get("B"):
            print(f"[유니버스] 기존 파일 재사용: A={len(u['A'])}개, B={len(u['B'])}개", flush=True)
            return u

    print("[유니버스] 네이버 해외주식 시총 목록 조회 시작...", flush=True)
    t0 = time.time()
    ab_map: dict[str, dict] = {}
    nasdaq_map: dict[str, dict] = {}
    total_rows = 0
    stock_rows = 0

    for s in data_fetcher._naver_us_market_rows("t47", sleep=0.3):
        total_rows += 1
        if (s.get("stockEndType") or "").strip().lower() != "stock":
            continue
        stock_rows += 1
        ex_name = ((s.get("stockExchangeType") or {}).get("name") or "").strip().upper()
        if ex_name not in ("NASDAQ", "NYSE"):
            continue
        sym_raw = (s.get("symbolCode") or "").strip()
        if not sym_raw:
            continue
        ticker = data_fetcher._norm_us_ticker(sym_raw)
        mv = data_fetcher._naver_num(s.get("marketValue"))
        if not mv or mv <= 0:
            continue
        mcap_b = round(mv / 1e6, 4)  # 천 달러 -> 십억 달러
        item = {
            "ticker": ticker,
            "raw_symbol": sym_raw,
            "yahoo": data_fetcher.yahoo_symbol(ticker),
            "name": (s.get("stockName") or "").strip(),
            "name_en": (s.get("stockNameEng") or "").strip(),
            "exchange": ex_name,
            "market_value_k": mv,
            "market_cap_b": mcap_b,
        }
        prev = ab_map.get(ticker)
        if prev is None or mv > prev["market_value_k"]:
            ab_map[ticker] = item
        if ex_name == "NASDAQ":
            prev_n = nasdaq_map.get(ticker)
            if prev_n is None or mv > prev_n["market_value_k"]:
                nasdaq_map[ticker] = item

    a_list = sorted(ab_map.values(), key=lambda x: x["market_value_k"], reverse=True)[:550]
    b_list = sorted(nasdaq_map.values(), key=lambda x: x["market_value_k"], reverse=True)[:500]
    u = {
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
        "total_naver_rows": total_rows,
        "stock_rows": stock_rows,
        "A": a_list,
        "B": b_list,
        "benchmarks": ["SPY", "QQQ"],
    }
    with open(UNIVERSE_PATH, "w", encoding="utf-8") as f:
        json.dump(u, f, ensure_ascii=False, indent=2)
    b_small = sum(1 for x in b_list if x["market_cap_b"] < MCAP_THRESHOLD_B)
    a_small = sum(1 for x in a_list if x["market_cap_b"] < MCAP_THRESHOLD_B)
    overlap = len({x["ticker"] for x in a_list} & {x["ticker"] for x in b_list})
    print(
        f"[유니버스] 완료 ({time.time() - t0:.1f}초): A={len(a_list)}(<5B:{a_small}), "
        f"B={len(b_list)}(<5B:{b_small}), 겹침={overlap}, 총 고유={len(a_list)+len(b_list)-overlap}",
        flush=True,
    )
    return u


def _fetch_yahoo_one(session: requests.Session, ticker: str) -> tuple[list[dict] | None, str, bool]:
    """반환: (bars 또는 None, error_reason, is_429)"""
    ysym = data_fetcher.yahoo_symbol(ticker)
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ysym}"
    try:
        r = session.get(url, params={"interval": "1d", "range": "5y"}, timeout=20)
        if r.status_code == 429:
            return None, "HTTP 429", True
        if r.status_code != 200:
            return None, f"HTTP {r.status_code}", False
        payload = r.json()
        chart = payload.get("chart") or {}
        if chart.get("error"):
            return None, f"chart_error:{chart['error'].get('code')}", False
        results = chart.get("result") or []
        if not results:
            return None, "empty_result", False
        res = results[0]
        ts = res.get("timestamp") or []
        quotes = (res.get("indicators") or {}).get("quote") or []
        if not ts or not quotes:
            return None, "no_quote", False
        q = quotes[0]
        opens = q.get("open") or []
        highs = q.get("high") or []
        lows = q.get("low") or []
        closes = q.get("close") or []
        vols = q.get("volume") or []
        adj_wrap = (res.get("indicators") or {}).get("adjclose") or []
        adj_closes = adj_wrap[0].get("adjclose") if adj_wrap else None

        by_date: dict[str, dict] = {}
        for i in range(len(ts)):
            o = opens[i] if i < len(opens) else None
            h = highs[i] if i < len(highs) else None
            l = lows[i] if i < len(lows) else None
            c = closes[i] if i < len(closes) else None
            v = vols[i] if i < len(vols) else 0
            if None in (o, h, l, c) or c <= 0 or o <= 0 or h <= 0 or l <= 0:
                continue
            ac = adj_closes[i] if (adj_closes and i < len(adj_closes)) else None
            if ac is not None and ac > 0:
                ratio = ac / c
                o_adj = o * ratio
                h_adj = h * ratio
                l_adj = l * ratio
                c_adj = ac
            else:
                o_adj, h_adj, l_adj, c_adj = o, h, l, c
            d_str = datetime.fromtimestamp(ts[i], tz=NY_TZ).strftime("%Y-%m-%d")
            by_date[d_str] = {
                "d": d_str,
                "o": round(float(o_adj), 6),
                "h": round(float(h_adj), 6),
                "l": round(float(l_adj), 6),
                "c": round(float(c_adj), 6),
                "v": int(v or 0),
            }
        bars = [by_date[k] for k in sorted(by_date.keys())]
        if not bars:
            return None, "no_valid_bars", False
        return bars, "", False
    except Exception as e:
        return None, f"exc:{type(e).__name__}:{e}", False


class _LogCaptureHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        msg = re.sub(r"token=[^&\s'\"()]+", "token=***", record.getMessage())
        self.messages.append(msg)


class _MaskTokenFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and "token=" in record.msg:
            record.msg = re.sub(r"token=[^&\s'\"()]+", "token=***", record.msg)
        return True


def fetch_yahoo_all(tickers: list[str]) -> dict:
    session = requests.Session()
    session.headers.update(YAHOO_HEADERS)
    failed: dict[str, str] = {}
    cached = 0
    fetched = 0
    consecutive_429 = 0
    aborted_429 = False
    last_req = 0.0

    total = len(tickers)
    for idx, t in enumerate(tickers, 1):
        fpath = DATA_DIR / f"{safe_fname(t)}.json"
        if fpath.exists():
            cached += 1
            continue
        while True:
            wait = YAHOO_MIN_INTERVAL - (time.monotonic() - last_req)
            if wait > 0:
                time.sleep(wait)
            last_req = time.monotonic()
            bars, err, is_429 = _fetch_yahoo_one(session, t)
            if is_429:
                consecutive_429 += 1
                print(f"[야후] {t} 429 발생 ({consecutive_429}/3)...", flush=True)
                if consecutive_429 >= 3:
                    aborted_429 = True
                    failed[t] = "HTTP 429 (3연속 중단)"
                    break
                time.sleep(60)
                continue
            consecutive_429 = 0
            if bars is None:
                failed[t] = err
            else:
                with open(fpath, "w", encoding="utf-8") as f:
                    json.dump({"ticker": t, "yahoo": data_fetcher.yahoo_symbol(t), "bars": bars}, f)
                fetched += 1
            break
        if aborted_429:
            print("[야후] 429 3연속 발생으로 수집 중단!", flush=True)
            break
        if (fetched + len(failed)) % 50 == 0 and (fetched + len(failed)) > 0:
            print(
                f"[야후] 진행 {idx}/{total} (신규 {fetched}, 캐시 {cached}, 실패 {len(failed)})",
                flush=True,
            )

    print(
        f"[야후] 종료: 신규={fetched}, 캐시={cached}, 실패={len(failed)}, 429중단={aborted_429}",
        flush=True,
    )
    return {
        "fetched": fetched,
        "cached": cached,
        "failed": failed,
        "aborted_429": aborted_429,
    }


def _parse_sec_8k_rows(block: dict) -> tuple[list[dict], str]:
    """SEC submissions 블록(recent 또는 추가 파일)에서 8-K Item 2.02 실적 공시 추출."""
    forms = block.get("form") or []
    fdates = block.get("filingDate") or []
    accs = block.get("acceptanceDateTime") or []
    items_list = block.get("items") or []
    out: list[dict] = []
    oldest = "9999-12-31"
    for f, fd, acc, its in zip(forms, fdates, accs, items_list):
        if fd and fd < oldest:
            oldest = fd
        if f != "8-K":
            continue
        if not its or "2.02" not in its:
            continue
        if not fd or fd < EARN_SINCE_DATE:
            continue
        ny_date = fd
        hour = ""
        acc_str = acc or ""
        if acc_str:
            try:
                dt_utc = datetime.fromisoformat(acc_str.replace("Z", "+00:00"))
                dt_ny = dt_utc.astimezone(NY_TZ)
                ny_date = dt_ny.strftime("%Y-%m-%d")
                hhmm = dt_ny.hour * 60 + dt_ny.minute
                if hhmm < 9 * 60 + 30:
                    hour = "bmo"
                elif hhmm >= 16 * 60:
                    hour = "amc"
                else:
                    hour = "dmh"
            except Exception:
                pass
        out.append({
            "date": ny_date,
            "filing_date": fd,
            "hour": hour,
            "acceptance": acc_str,
            "source": "sec_8k_2.02",
        })
    return out, oldest


def fetch_earnings_all(tickers: list[str]) -> dict:
    """과거 실적 발표일 수집.
    참고: data_fetcher.fetch_finnhub_earnings_hist(years=3)는 Finnhub 무료 플랜 제한으로
    최근 ~1개월 이전 과거 일정을 빈 배열로 반환함을 사전 검증(AAPL/NVDA)으로 확인.
    따라서 무료 공식 API인 SEC EDGAR submissions(Form 8-K Item 2.02, data_fetcher._load_sec_cik_map 재사용)으로
    과거 5년치 실적 발표일 및 동부시간 기준 bmo/amc를 수집한다 (1초에 1번 이하).
    """
    cik_map = data_fetcher._load_sec_cik_map()
    session = requests.Session()
    session.headers.update(data_fetcher._SEC_HEADERS)

    failed: dict[str, str] = {}
    cached = 0
    fetched = 0
    no_cik = 0
    consecutive_429 = 0
    aborted_429 = False
    last_req = 0.0

    def _get_json(url: str) -> tuple[dict | None, str, bool]:
        nonlocal last_req
        wait = SEC_MIN_INTERVAL - (time.monotonic() - last_req)
        if wait > 0:
            time.sleep(wait)
        last_req = time.monotonic()
        try:
            r = session.get(url, timeout=20)
            if r.status_code == 429:
                return None, "HTTP 429", True
            if r.status_code != 200:
                return None, f"HTTP {r.status_code}", False
            return r.json(), "", False
        except Exception as e:
            return None, f"exc:{type(e).__name__}:{e}", False

    total = len(tickers)
    for idx, t in enumerate(tickers, 1):
        fpath = EARN_DIR / f"{safe_fname(t)}.json"
        if fpath.exists():
            cached += 1
            continue
        ysym = data_fetcher.yahoo_symbol(t)
        cik = cik_map.get(ysym) or cik_map.get(t.replace("/", "-")) or cik_map.get(t.replace("/", ""))
        if not cik:
            no_cik += 1
            with open(fpath, "w", encoding="utf-8") as f:
                json.dump({"ticker": t, "source": "sec_no_cik", "earnings": []}, f, ensure_ascii=False)
            fetched += 1
            continue

        while True:
            data, err, is_429 = _get_json(f"https://data.sec.gov/submissions/CIK{cik}.json")
            if is_429:
                consecutive_429 += 1
                print(f"[실적-SEC] {t} 429 발생 ({consecutive_429}/3)...", flush=True)
                if consecutive_429 >= 3:
                    aborted_429 = True
                    failed[t] = "SEC 429 (3연속 중단)"
                    break
                time.sleep(60)
                continue
            consecutive_429 = 0
            if data is None:
                failed[t] = err
                break

            filings = data.get("filings") or {}
            recent = filings.get("recent") or {}
            rows, oldest = _parse_sec_8k_rows(recent)

            # recent 가 EARN_SINCE_DATE 이후만 담고 있으면 과거 파일 추가 조회 (최대 5개)
            if oldest > EARN_SINCE_DATE:
                extra_files = filings.get("files") or []
                extra_cnt = 0
                for ef in extra_files:
                    if extra_cnt >= 5:
                        break
                    fto = ef.get("filingTo") or ""
                    fname = ef.get("name") or ""
                    if not fname or (fto and fto < EARN_SINCE_DATE):
                        continue
                    extra_cnt += 1
                    ed, eerr, e429 = _get_json(f"https://data.sec.gov/submissions/{fname}")
                    if e429:
                        time.sleep(60)
                        ed, eerr, e429 = _get_json(f"https://data.sec.gov/submissions/{fname}")
                    if ed:
                        erows, eold = _parse_sec_8k_rows(ed)
                        rows.extend(erows)
                        if eold <= EARN_SINCE_DATE:
                            break

            # 같은 날짜 중복 시 최초 접수 시각 우선
            by_date: dict[str, dict] = {}
            for r in sorted(rows, key=lambda x: x.get("acceptance") or x["date"]):
                if r["date"] not in by_date:
                    by_date[r["date"]] = r
            dedup = sorted(by_date.values(), key=lambda x: x["date"])

            with open(fpath, "w", encoding="utf-8") as f:
                json.dump({"ticker": t, "cik": cik, "source": "sec_8k_2.02", "earnings": dedup}, f, ensure_ascii=False)
            fetched += 1
            break

        if aborted_429:
            print("[실적-SEC] 429 3연속 발생으로 수집 중단!", flush=True)
            break
        if (fetched + len(failed)) % 50 == 0 and (fetched + len(failed)) > 0:
            print(
                f"[실적-SEC] 진행 {idx}/{total} (신규 {fetched}, 캐시 {cached}, CIK없음 {no_cik}, 실패 {len(failed)})",
                flush=True,
            )

    print(
        f"[실적-SEC] 종료: 신규={fetched}, 캐시={cached}, CIK없음={no_cik}, 실패={len(failed)}, 429중단={aborted_429}",
        flush=True,
    )
    return {
        "source": "sec_edgar_8k_2.02",
        "note": "Finnhub 무료 /calendar/earnings는 최근 ~1개월 이전 빈 배열 반환 -> SEC 8-K Item 2.02 대체",
        "fetched": fetched,
        "cached": cached,
        "no_cik": no_cik,
        "failed": failed,
        "aborted_429": aborted_429,
    }


def fetch_all_data(force_universe: bool = False) -> dict:
    u = fetch_universe(force=force_universe)
    all_stock_tickers = list(dict.fromkeys([x["ticker"] for x in u["A"]] + [x["ticker"] for x in u["B"]]))
    yahoo_tickers = list(dict.fromkeys(["SPY", "QQQ"] + all_stock_tickers))

    yahoo_res: dict = {}
    earn_res: dict = {}

    def _run_yahoo() -> None:
        nonlocal yahoo_res
        yahoo_res = fetch_yahoo_all(yahoo_tickers)

    def _run_earn() -> None:
        nonlocal earn_res
        earn_res = fetch_earnings_all(all_stock_tickers)

    t1 = threading.Thread(target=_run_yahoo, name="yahoo")
    t2 = threading.Thread(target=_run_earn, name="sec_earn")
    t0 = time.time()
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    meta = {
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "elapsed_sec": round(time.time() - t0, 1),
        "total_unique_stocks": len(all_stock_tickers),
        "yahoo": yahoo_res,
        "earnings": earn_res,
    }
    with open(FETCH_META_PATH, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    if yahoo_res.get("aborted_429") or earn_res.get("aborted_429"):
        raise RuntimeError("429 3연속 발생으로 자료 수집이 중단되었습니다. fetch_meta.json 확인 필요.")
    return meta


# ── 2) 지표 계산 ───────────────────────────────────────────────────────────────
def calc_sma(arr: list[float], p: int) -> list[float | None]:
    n = len(arr)
    out: list[float | None] = [None] * n
    if n < p:
        return out
    s = sum(arr[:p])
    out[p - 1] = s / p
    for i in range(p, n):
        s += arr[i] - arr[i - p]
        out[i] = s / p
    return out


def calc_prev_ma(arr: list[float], p: int) -> list[float | None]:
    """t일 직전 p일(t-p .. t-1) 평균."""
    n = len(arr)
    out: list[float | None] = [None] * n
    if n <= p:
        return out
    s = sum(arr[:p])
    out[p] = s / p
    for i in range(p + 1, n):
        s += arr[i - 1] - arr[i - 1 - p]
        out[i] = s / p
    return out


def calc_rsi_wilder(closes: list[float], p: int = 2) -> list[float | None]:
    """scripts/backtest_300.py 와 동일한 Wilder 방식 RSI."""
    n = len(closes)
    out: list[float | None] = [None] * n
    if n < p + 1:
        return out
    ag = 0.0
    al = 0.0
    for i in range(1, p + 1):
        d = closes[i] - closes[i - 1]
        if d > 0:
            ag += d
        else:
            al += -d
    ag /= p
    al /= p
    out[p] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    for i in range(p + 1, n):
        d = closes[i] - closes[i - 1]
        g = d if d > 0 else 0.0
        l = -d if d < 0 else 0.0
        ag = (ag * (p - 1) + g) / p
        al = (al * (p - 1) + l) / p
        out[i] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    return out


def calc_bb(closes: list[float], p: int = 20, mult: float = 2.0):
    """볼린저(20, 2) 상단/하단/폭비율((upper-lower)/ma20), 모표준편차(ddof=0)."""
    n = len(closes)
    ma = calc_sma(closes, p)
    upper: list[float | None] = [None] * n
    lower: list[float | None] = [None] * n
    width_ratio: list[float | None] = [None] * n
    for i in range(p - 1, n):
        m = ma[i]
        if m is None or m <= 0:
            continue
        sl = closes[i - p + 1 : i + 1]
        var = sum((x - m) ** 2 for x in sl) / p
        std = math.sqrt(var)
        up = m + mult * std
        lo = m - mult * std
        upper[i] = up
        lower[i] = lo
        width_ratio[i] = (up - lo) / m
    return ma, upper, lower, width_ratio


def load_stock_series(ticker: str) -> dict | None:
    fpath = DATA_DIR / f"{safe_fname(ticker)}.json"
    if not fpath.exists():
        return None
    with open(fpath, "r", encoding="utf-8") as f:
        raw = json.load(f)
    bars = raw.get("bars") or []
    if len(bars) < 30:
        return None
    dates = [b["d"] for b in bars]
    opens = [float(b["o"]) for b in bars]
    highs = [float(b["h"]) for b in bars]
    lows = [float(b["l"]) for b in bars]
    closes = [float(b["c"]) for b in bars]
    vols = [float(b["v"]) for b in bars]
    n = len(bars)

    sma5 = calc_sma(closes, 5)
    sma20, bb_up, bb_lo, bb_w = calc_bb(closes, 20, 2.0)
    sma50 = calc_sma(closes, 50)
    sma120 = calc_sma(closes, 120)
    sma200 = calc_sma(closes, 200)
    rsi2 = calc_rsi_wilder(closes, 2)
    vol_ma20_prev = calc_prev_ma(vols, 20)
    vol_ma50_prev = calc_prev_ma(vols, 50)

    ret126: list[float | None] = [None] * n
    for i in range(126, n):
        if closes[i - 126] > 0:
            ret126[i] = closes[i] / closes[i - 126] - 1.0

    # 직전 252일 최고 종가 (t-252 .. t-1)
    high252_prev: list[float | None] = [None] * n
    for i in range(252, n):
        high252_prev[i] = max(closes[i - 252 : i])

    # 실적 발표일 로드
    epath = EARN_DIR / f"{safe_fname(ticker)}.json"
    earnings: list[dict] = []
    if epath.exists():
        with open(epath, "r", encoding="utf-8") as f:
            earnings = (json.load(f).get("earnings") or [])

    return {
        "ticker": ticker,
        "n": n,
        "dates": dates,
        "date_to_idx": {d: i for i, d in enumerate(dates)},
        "opens": opens,
        "highs": highs,
        "lows": lows,
        "closes": closes,
        "vols": vols,
        "sma5": sma5,
        "sma20": sma20,
        "sma50": sma50,
        "sma120": sma120,
        "sma200": sma200,
        "bb_up": bb_up,
        "bb_lo": bb_lo,
        "bb_w": bb_w,
        "rsi2": rsi2,
        "vol_ma20_prev": vol_ma20_prev,
        "vol_ma50_prev": vol_ma50_prev,
        "ret126": ret126,
        "high252_prev": high252_prev,
        "earnings": earnings,
    }


def map_earnings_reaction_indices(stock: dict) -> tuple[list[tuple[int, dict]], dict]:
    """실적 발표일 -> 반응일 인덱스 매핑.
    hour == 'bmo': 그날(거래일 아니면 5일 내 첫 거래일)
    hour == 'amc': 다음 거래일(발표일보다 엄격히 큰 첫 거래일, 5일 내)
    """
    dates = stock["dates"]
    if not dates:
        return [], {"bmo": 0, "amc": 0, "other": 0}
    first_d, last_d = dates[0], dates[-1]
    seen_idx: dict[int, dict] = {}
    hour_counts = {"bmo": 0, "amc": 0, "other": 0}

    for row in stock["earnings"]:
        ed = row.get("date")
        if not ed or ed < first_d or ed > last_d:
            continue
        hr = (row.get("hour") or "").strip().lower()
        if hr == "bmo":
            hour_counts["bmo"] += 1
            idx = bisect.bisect_left(dates, ed)
        elif hr == "amc":
            hour_counts["amc"] += 1
            idx = bisect.bisect_right(dates, ed)
        else:
            hour_counts["other"] += 1
            continue
        if idx >= len(dates):
            continue
        # 5달력일 이내인지 확인 (휴일/주말 허용, 결측 장기 건너뜀 방지)
        d0 = date.fromisoformat(ed)
        d1 = date.fromisoformat(dates[idx])
        if 0 <= (d1 - d0).days <= 5:
            seen_idx[idx] = row

    items = sorted(seen_idx.items(), key=lambda x: x[0])
    return items, hour_counts


def calc_ret_pct(entry_price: float, exit_price: float, cost: float) -> float:
    return ((exit_price * (1.0 - cost)) / (entry_price * (1.0 + cost)) - 1.0) * 100.0


# ── 3) 5전략 시뮬레이터 ────────────────────────────────────────────────────────
def run_earn_gap(
    stock: dict,
    spy_bull: dict[str, bool],
    spy_filter: bool,
    cost: float,
    gap_pct: float,
    tp_pct: float,
) -> list[dict]:
    trades = []
    n = stock["n"]
    dates = stock["dates"]
    opens, highs, lows, closes, vols = stock["opens"], stock["highs"], stock["lows"], stock["closes"], stock["vols"]
    vol_ma20_prev = stock["vol_ma20_prev"]

    reactions, _ = map_earnings_reaction_indices(stock)
    busy_until = -1

    for t, _erow in reactions:
        if t < 20 or t >= n - 1 or t <= busy_until:
            continue
        if spy_filter and not spy_bull.get(dates[t], False):
            continue
        prev_c = closes[t - 1]
        vma = vol_ma20_prev[t]
        if prev_c <= 0 or not vma or vma <= 0:
            continue
        gap = (opens[t] / prev_c - 1.0) * 100.0
        if gap < gap_pct or vols[t] < 2.0 * vma:
            continue

        entry_idx = t
        entry_price = closes[t]
        stop_level = lows[t]
        tp_price = entry_price * (1.0 + tp_pct / 100.0)

        exit_idx = min(t + 20, n - 1)
        exit_price = closes[exit_idx]
        reason = "max_hold" if exit_idx == t + 20 else "eod"

        for k in range(t + 1, min(t + 20, n - 1) + 1):
            hit_sl = closes[k] < stop_level
            hit_tp = highs[k] >= tp_price
            if hit_sl and hit_tp:
                exit_idx, exit_price, reason = k, closes[k], "sl_both"
                break
            if hit_sl:
                exit_idx, exit_price, reason = k, closes[k], "sl"
                break
            if hit_tp:
                exit_idx, exit_price, reason = k, tp_price, "tp"
                break
            if k == t + 20:
                exit_idx, exit_price, reason = k, closes[k], "max_hold"
                break
            if k == n - 1:
                exit_idx, exit_price, reason = k, closes[k], "eod"
                break

        busy_until = exit_idx
        trades.append({
            "ticker": stock["ticker"],
            "signal_date": dates[t],
            "entry_date": dates[entry_idx],
            "entry_price": round(entry_price, 6),
            "exit_date": dates[exit_idx],
            "exit_price": round(exit_price, 6),
            "reason": reason,
            "hold_days": exit_idx - entry_idx,
            "cost_pct": round(cost * 100, 4),
            "ret_pct": round(calc_ret_pct(entry_price, exit_price, cost), 4),
            "entry_mode": "close",
        })
    return trades


def run_high52_rs(
    stock: dict,
    spy_bull: dict[str, bool],
    spy_filter: bool,
    cost: float,
    rs_cutoff: dict[str, float],
    sl_pct: float,
) -> list[dict]:
    trades = []
    n = stock["n"]
    dates = stock["dates"]
    opens, lows, closes, vols = stock["opens"], stock["lows"], stock["closes"], stock["vols"]
    high252_prev = stock["high252_prev"]
    vol_ma50_prev = stock["vol_ma50_prev"]
    ret126 = stock["ret126"]
    sma50 = stock["sma50"]

    busy_until = -1
    for t in range(252, n - 1):
        if t <= busy_until:
            continue
        if spy_filter and not spy_bull.get(dates[t], False):
            continue
        h252 = high252_prev[t]
        vma = vol_ma50_prev[t]
        r126 = ret126[t]
        cutoff = rs_cutoff.get(dates[t])
        if h252 is None or not vma or vma <= 0 or r126 is None or cutoff is None:
            continue
        if not (closes[t] > h252 and vols[t] >= 1.5 * vma and r126 >= cutoff):
            continue

        entry_idx = t + 1
        entry_price = opens[entry_idx]
        if entry_price <= 0:
            continue
        stop_price = entry_price * (1.0 - sl_pct / 100.0)

        exit_idx = min(entry_idx + 60, n - 1)
        exit_price = closes[exit_idx]
        reason = "max_hold" if exit_idx == entry_idx + 60 else "eod"
        pending_ma_exit = False

        for k in range(entry_idx, min(entry_idx + 60, n - 1) + 1):
            if pending_ma_exit:
                exit_idx = k
                exit_price = opens[k]
                reason = "sl_gap" if opens[k] <= stop_price else "ma50_exit"
                break
            if lows[k] <= stop_price:
                exit_idx = k
                exit_price = opens[k] if opens[k] <= stop_price else stop_price
                reason = "sl"
                break
            if k == entry_idx + 60:
                exit_idx, exit_price, reason = k, closes[k], "max_hold"
                break
            if k == n - 1:
                exit_idx, exit_price, reason = k, closes[k], "eod"
                break
            if sma50[k] is not None and closes[k] < sma50[k]:
                pending_ma_exit = True

        busy_until = exit_idx
        trades.append({
            "ticker": stock["ticker"],
            "signal_date": dates[t],
            "entry_date": dates[entry_idx],
            "entry_price": round(entry_price, 6),
            "exit_date": dates[exit_idx],
            "exit_price": round(exit_price, 6),
            "reason": reason,
            "hold_days": exit_idx - entry_idx,
            "cost_pct": round(cost * 100, 4),
            "ret_pct": round(calc_ret_pct(entry_price, exit_price, cost), 4),
            "entry_mode": "open",
        })
    return trades


def run_squeeze_break(
    stock: dict,
    spy_bull: dict[str, bool],
    spy_filter: bool,
    cost: float,
    tp_pct: float,
) -> list[dict]:
    trades = []
    n = stock["n"]
    dates = stock["dates"]
    opens, highs, lows, closes = stock["opens"], stock["highs"], stock["lows"], stock["closes"]
    bb_up = stock["bb_up"]
    bb_w = stock["bb_w"]

    busy_until = -1
    # bb_w[i] 는 i >= 19 부터 유효 -> 직전 126일(t-126 .. t-1) 모두 유효하려면 t - 126 >= 19 => t >= 145
    for t in range(145, n - 1):
        if t <= busy_until:
            continue
        if spy_filter and not spy_bull.get(dates[t], False):
            continue
        up_t = bb_up[t]
        up_prev = bb_up[t - 1]
        w_prev = bb_w[t - 1]
        if up_t is None or up_prev is None or w_prev is None:
            continue
        # 어제 위 밴드 이하 -> 오늘 종가가 위 밴드 돌파
        if not (closes[t - 1] <= up_prev and closes[t] > up_t):
            continue
        # 어제 볼린저 폭/20일선이 직전 126일(t-126 .. t-1) 중 하위 10% 안
        win = bb_w[t - 126 : t]
        if any(x is None for x in win):
            continue
        thresh = sorted(win)[12]  # 126개 중 하위 13개 (약 10.3%)
        if w_prev > thresh:
            continue

        entry_idx = t
        entry_price = closes[t]
        stop_price = min(lows[t - 19 : t + 1])  # 직전 20일 최저가
        tp_price = entry_price * (1.0 + tp_pct / 100.0)

        exit_idx = min(t + 30, n - 1)
        exit_price = closes[exit_idx]
        reason = "max_hold" if exit_idx == t + 30 else "eod"

        for k in range(t + 1, min(t + 30, n - 1) + 1):
            hit_sl = lows[k] <= stop_price
            hit_tp = highs[k] >= tp_price
            if hit_sl:
                exit_idx = k
                exit_price = opens[k] if opens[k] <= stop_price else stop_price
                reason = "sl_both" if hit_tp else "sl"
                break
            if hit_tp:
                exit_idx, exit_price, reason = k, tp_price, "tp"
                break
            if k == t + 30:
                exit_idx, exit_price, reason = k, closes[k], "max_hold"
                break
            if k == n - 1:
                exit_idx, exit_price, reason = k, closes[k], "eod"
                break

        busy_until = exit_idx
        trades.append({
            "ticker": stock["ticker"],
            "signal_date": dates[t],
            "entry_date": dates[entry_idx],
            "entry_price": round(entry_price, 6),
            "exit_date": dates[exit_idx],
            "exit_price": round(exit_price, 6),
            "reason": reason,
            "hold_days": exit_idx - entry_idx,
            "cost_pct": round(cost * 100, 4),
            "ret_pct": round(calc_ret_pct(entry_price, exit_price, cost), 4),
            "entry_mode": "close",
        })
    return trades


def run_rsi2_dip(
    stock: dict,
    spy_bull: dict[str, bool],
    spy_filter: bool,
    cost: float,
    rsi_th: float,
) -> list[dict]:
    trades = []
    n = stock["n"]
    dates = stock["dates"]
    opens, lows, closes = stock["opens"], stock["lows"], stock["closes"]
    sma200 = stock["sma200"]
    sma5 = stock["sma5"]
    rsi2 = stock["rsi2"]

    busy_until = -1
    for t in range(199, n - 1):
        if t <= busy_until:
            continue
        if spy_filter and not spy_bull.get(dates[t], False):
            continue
        m200 = sma200[t]
        r2 = rsi2[t]
        if m200 is None or r2 is None:
            continue
        if not (closes[t] > m200 and r2 < rsi_th):
            continue

        entry_idx = t
        entry_price = closes[t]
        stop_price = entry_price * 0.95

        exit_idx = min(t + 10, n - 1)
        exit_price = closes[exit_idx]
        reason = "max_hold" if exit_idx == t + 10 else "eod"

        for k in range(t + 1, min(t + 10, n - 1) + 1):
            hit_sl = lows[k] <= stop_price
            hit_tp = sma5[k] is not None and closes[k] > sma5[k]
            if hit_sl:
                exit_idx = k
                exit_price = opens[k] if opens[k] <= stop_price else stop_price
                reason = "sl_both" if hit_tp else "sl"
                break
            if hit_tp:
                exit_idx, exit_price, reason = k, closes[k], "ma5_exit"
                break
            if k == t + 10:
                exit_idx, exit_price, reason = k, closes[k], "max_hold"
                break
            if k == n - 1:
                exit_idx, exit_price, reason = k, closes[k], "eod"
                break

        busy_until = exit_idx
        trades.append({
            "ticker": stock["ticker"],
            "signal_date": dates[t],
            "entry_date": dates[entry_idx],
            "entry_price": round(entry_price, 6),
            "exit_date": dates[exit_idx],
            "exit_price": round(exit_price, 6),
            "reason": reason,
            "hold_days": exit_idx - entry_idx,
            "cost_pct": round(cost * 100, 4),
            "ret_pct": round(calc_ret_pct(entry_price, exit_price, cost), 4),
            "entry_mode": "close",
        })
    return trades


def run_ma_support(
    stock: dict,
    spy_bull: dict[str, bool],
    spy_filter: bool,
    cost: float,
    ma_len: int,
) -> list[dict]:
    trades = []
    n = stock["n"]
    dates = stock["dates"]
    opens, highs, lows, closes = stock["opens"], stock["highs"], stock["lows"], stock["closes"]
    ma = stock[f"sma{ma_len}"]

    start_i = ma_len - 1 + 59
    if start_i >= n - 1:
        return trades

    # 각 날 close > ma 여부를 0/1 배열 + 누적합으로 빠르게 60일 중 일수 계산
    above = [1 if (ma[i] is not None and closes[i] > ma[i]) else 0 for i in range(n)]
    pref = [0] * (n + 1)
    for i in range(n):
        pref[i + 1] = pref[i] + above[i]

    busy_until = -1
    for t in range(start_i, n - 1):
        if t <= busy_until:
            continue
        if spy_filter and not spy_bull.get(dates[t], False):
            continue
        ma_t = ma[t]
        ma_prev20 = ma[t - 20]
        if ma_t is None or ma_prev20 is None or ma_t <= 0:
            continue
        if not (ma_t > ma_prev20):
            continue
        # 직전 60일(t-59 .. t) 중 55일 이상 그 선 위
        cnt_above = pref[t + 1] - pref[t - 59]
        if cnt_above < 55:
            continue
        # 그날 저가가 선의 ±2% 안
        if not (ma_t * 0.98 <= lows[t] <= ma_t * 1.02):
            continue

        # 다음 날부터 3일 안에 고가가 신호일 고가를 넘으면 그 가격(시가가 이미 넘었으면 시가)에 매수
        sig_high = highs[t]
        entry_idx = -1
        entry_price = 0.0
        for d in range(t + 1, min(t + 4, n)):
            if highs[d] > sig_high:
                entry_idx = d
                entry_price = opens[d] if opens[d] > sig_high else sig_high
                break
        if entry_idx < 0:
            continue

        high60 = max(highs[t - 59 : t + 1])
        tp15 = entry_price * 1.15
        tp_price = min(high60, tp15) if high60 > entry_price else tp15

        exit_idx = min(entry_idx + 30, n - 1)
        exit_price = closes[exit_idx]
        reason = "max_hold" if exit_idx == entry_idx + 30 else "eod"
        pending_sl_exit = False

        for k in range(entry_idx, min(entry_idx + 30, n - 1) + 1):
            if pending_sl_exit:
                exit_idx, exit_price, reason = k, opens[k], "sl_ma"
                break
            sl_today = ma[k] is not None and closes[k] < ma[k] * 0.97
            hit_tp = highs[k] >= tp_price
            # 같은 날 익절과 종가 손절이 동시에 발생하면 보수적으로 손절 우선
            if hit_tp and not sl_today:
                exit_idx, exit_price, reason = k, tp_price, "tp"
                break
            if k == entry_idx + 30:
                exit_idx, exit_price, reason = k, closes[k], "max_hold"
                break
            if k == n - 1:
                exit_idx, exit_price, reason = k, closes[k], "eod"
                break
            if sl_today:
                pending_sl_exit = True

        busy_until = exit_idx
        trades.append({
            "ticker": stock["ticker"],
            "signal_date": dates[t],
            "entry_date": dates[entry_idx],
            "entry_price": round(entry_price, 6),
            "exit_date": dates[exit_idx],
            "exit_price": round(exit_price, 6),
            "reason": reason,
            "hold_days": exit_idx - entry_idx,
            "cost_pct": round(cost * 100, 4),
            "ret_pct": round(calc_ret_pct(entry_price, exit_price, cost), 4),
            "entry_mode": "open",
        })
    return trades


# ── 4) 통계 · 비교군 · 성적표 ──────────────────────────────────────────────────
def calc_buy_hold(bars: list[dict], start_date: str, end_date: str) -> dict:
    sub = [b for b in bars if start_date <= b["d"] <= end_date]
    if len(sub) < 2:
        return {"start": "", "end": "", "ret_pct": 0.0, "mdd_pct": 0.0, "days": len(sub)}
    c0 = sub[0]["c"]
    c1 = sub[-1]["c"]
    ret_pct = (c1 / c0 - 1.0) * 100.0
    peak = c0
    mdd = 0.0
    for b in sub:
        c = b["c"]
        if c > peak:
            peak = c
        dd = (c / peak - 1.0) * 100.0
        if dd < mdd:
            mdd = dd
    return {
        "start": sub[0]["d"],
        "end": sub[-1]["d"],
        "ret_pct": round(ret_pct, 2),
        "mdd_pct": round(mdd, 2),
        "days": len(sub),
    }


def calc_trade_stats(trades: list[dict], years: float) -> dict:
    n = len(trades)
    if n == 0:
        return {
            "n_trades": 0,
            "trades_per_year": 0.0,
            "win_rate": 0.0,
            "avg_win": 0.0,
            "avg_loss": 0.0,
            "payoff_ratio": 0.0,
            "expectancy": 0.0,
            "profit_factor": 0.0,
            "avg_hold": 0.0,
            "trade_mdd": 0.0,
            "trade_mdd_pp": 0.0,
            "note": "표본없음",
        }
    rets = [t["ret_pct"] for t in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    win_rate = len(wins) / n * 100.0
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0  # <= 0
    payoff = (avg_win / abs(avg_loss)) if avg_loss < 0 else (99.99 if avg_win > 0 else 0.0)
    expectancy = sum(rets) / n
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = (gross_win / gross_loss) if gross_loss > 0 else (99.99 if gross_win > 0 else 0.0)
    avg_hold = sum(t["hold_days"] for t in trades) / n

    # 거래를 날짜순(청산일 -> 매수일 -> 티커)으로 이어 붙인 최대 낙폭:
    # - trade_mdd: 1거래 = 자본 5% 투입(20슬롯 분산 가정) 복리 곡선 MDD(%)
    #   (1거래=100% 몰빵 복리는 동시 손절 시 모든 전략이 -99~-100%로 수렴해 비교 불가)
    # - trade_mdd_pp: 1거래 = 1단위 단리 누적 합산의 고점 대비 최대 하락(%p)
    ordered = sorted(trades, key=lambda x: (x["exit_date"], x["entry_date"], x["ticker"]))
    eq = 1.0
    peak_eq = 1.0
    mdd = 0.0
    cum = 0.0
    peak_cum = 0.0
    mdd_pp = 0.0
    for tr in ordered:
        r = tr["ret_pct"]
        eq *= max(0.0001, 1.0 + 0.05 * r / 100.0)
        if eq > peak_eq:
            peak_eq = eq
        dd = (eq / peak_eq - 1.0) * 100.0
        if dd < mdd:
            mdd = dd
        cum += r
        if cum > peak_cum:
            peak_cum = cum
        dd_pp = cum - peak_cum
        if dd_pp < mdd_pp:
            mdd_pp = dd_pp

    tpy = (n / years) if years > 0 else 0.0
    return {
        "n_trades": n,
        "trades_per_year": round(tpy, 1),
        "win_rate": round(win_rate, 2),
        "avg_win": round(avg_win, 2),
        "avg_loss": round(avg_loss, 2),
        "payoff_ratio": round(payoff, 2),
        "expectancy": round(expectancy, 3),
        "profit_factor": round(pf, 2),
        "avg_hold": round(avg_hold, 1),
        "trade_mdd": round(mdd, 2),
        "trade_mdd_pp": round(mdd_pp, 1),
        "note": "참고(<30)" if n < 30 else "",
    }


def build_random_index(stocks: dict[str, dict], tickers: list[str]) -> dict[str, list[tuple[str, int]]]:
    """날짜 -> [(ticker, idx), ...] 매핑."""
    by_date: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for t in tickers:
        st = stocks.get(t)
        if not st:
            continue
        for i, d in enumerate(st["dates"]):
            by_date[d].append((t, i))
    return by_date


def calc_random_baseline(
    trades: list[dict],
    stocks: dict[str, dict],
    by_date: dict[str, list[tuple[str, int]]],
    cost_map: dict[str, float],
    seed_key: str,
) -> float:
    """각 거래와 같은 매수일·같은 보유일수로 대상 종목 중 무작위 선택(20회 반복 평균 기대값%)."""
    if not trades:
        return 0.0
    # seed 결정론적 고정
    seed_val = RANDOM_SEED + sum((i + 1) * ord(ch) for i, ch in enumerate(seed_key))
    rng = random.Random(seed_val)

    # 거래별 (entry_date, hold_days, entry_mode) 리스트
    specs = [(tr["entry_date"], max(0, int(tr["hold_days"])), tr.get("entry_mode", "close")) for tr in trades]

    rep_means = []
    for _ in range(RANDOM_REPEATS):
        s_ret = 0.0
        cnt = 0
        for ed, hold, mode in specs:
            cands = by_date.get(ed)
            if not cands:
                continue
            # 최대 10번 뽑아 hold일 이후 봉이 존재하는 종목 선택
            picked = None
            for _try in range(10):
                tk, idx = cands[rng.randrange(len(cands))]
                st = stocks[tk]
                ex_idx = idx + hold
                if ex_idx < st["n"]:
                    picked = (tk, st, idx, ex_idx)
                    break
            if picked is None:
                continue
            tk, st, idx, ex_idx = picked
            ep = st["opens"][idx] if mode == "open" else st["closes"][idx]
            xp = st["closes"][ex_idx]
            if ep <= 0 or xp <= 0:
                continue
            s_ret += calc_ret_pct(ep, xp, cost_map[tk])
            cnt += 1
        if cnt > 0:
            rep_means.append(s_ret / cnt)
    return round(sum(rep_means) / len(rep_means), 3) if rep_means else 0.0


def build_rs_cutoffs(stocks: dict[str, dict], tickers: list[str]) -> dict[str, float]:
    """묶음 내 날짜별 126일 수익률 상위 20% 컷오프 계산."""
    by_date: dict[str, list[float]] = defaultdict(list)
    for t in tickers:
        st = stocks.get(t)
        if not st:
            continue
        r126 = st["ret126"]
        for d, val in zip(st["dates"], r126):
            if val is not None:
                by_date[d].append(val)
    cutoffs: dict[str, float] = {}
    for d, vals in by_date.items():
        if len(vals) < 10:
            continue
        vals.sort()
        top_n = max(1, int(len(vals) * 0.2))
        cutoffs[d] = vals[len(vals) - top_n]
    return cutoffs


STRATEGY_CONFIGS = [
    ("earn_gap", [{"gap": g, "tp": tp} for g in (3, 4, 6) for tp in (10, 15, 20)]),
    ("high52_rs", [{"sl": sl} for sl in (5, 7, 10)]),
    ("squeeze_break", [{"tp": tp} for tp in (10, 15, 20)]),
    ("rsi2_dip", [{"rsi": r} for r in (5, 10)]),
    ("ma_support", [{"ma": m} for m in (50, 120, 200)]),
]


def fmt_params(strat: str, p: dict) -> str:
    if strat == "earn_gap":
        return f"gap={p['gap']}%/tp={p['tp']}%"
    if strat == "high52_rs":
        return f"sl={p['sl']}%"
    if strat == "squeeze_break":
        return f"tp={p['tp']}%"
    if strat == "rsi2_dip":
        return f"rsi<{p['rsi']}"
    if strat == "ma_support":
        return f"ma={p['ma']}"
    return json.dumps(p)


def _years_between(d0: str, d1: str) -> float:
    return max(0.05, (date.fromisoformat(d1) - date.fromisoformat(d0)).days / 365.25)


def run_analysis() -> dict:
    _ensure_dirs()
    if not UNIVERSE_PATH.exists():
        raise FileNotFoundError(f"{UNIVERSE_PATH} 없음. 먼저 수집 실행 필요.")
    with open(UNIVERSE_PATH, "r", encoding="utf-8") as f:
        u = json.load(f)

    # 벤치마크 로드
    spy_path = DATA_DIR / "SPY.json"
    qqq_path = DATA_DIR / "QQQ.json"
    with open(spy_path, "r", encoding="utf-8") as f:
        spy_bars = json.load(f)["bars"]
    with open(qqq_path, "r", encoding="utf-8") as f:
        qqq_bars = json.load(f)["bars"]

    spy_dates = [b["d"] for b in spy_bars]
    spy_closes = [float(b["c"]) for b in spy_bars]
    spy_sma200 = calc_sma(spy_closes, 200)
    spy_bull = {
        d: (spy_sma200[i] is not None and spy_closes[i] > spy_sma200[i])
        for i, d in enumerate(spy_dates)
    }

    split_idx = int(len(spy_dates) * 0.7)
    first_date = spy_dates[0]
    split_date = spy_dates[split_idx]
    front_end_date = spy_dates[split_idx - 1]
    last_date = spy_dates[-1]

    print(
        f"[분석] SPY 기간: {first_date} ~ {last_date} ({len(spy_dates)}거래일), "
        f"앞70%: ~{front_end_date}, 뒤30%: {split_date}~",
        flush=True,
    )

    # 종목 데이터 로드
    all_items = {x["ticker"]: x for x in (u["A"] + u["B"])}
    stocks: dict[str, dict] = {}
    earn_with_data = 0
    earn_hour_total = {"bmo": 0, "amc": 0, "other": 0}
    earn_min_date = "9999-12-31"
    earn_max_date = "0000-01-01"

    for tk in all_items:
        st = load_stock_series(tk)
        if st is not None:
            stocks[tk] = st
            if st["earnings"]:
                earn_with_data += 1
                _, hc = map_earnings_reaction_indices(st)
                for k in earn_hour_total:
                    earn_hour_total[k] += hc[k]
                for er in st["earnings"]:
                    ed = er.get("date") or ""
                    if first_date <= ed <= last_date:
                        if ed < earn_min_date:
                            earn_min_date = ed
                        if ed > earn_max_date:
                            earn_max_date = ed

    print(
        f"[분석] 로드 완료: 유효 종목 {len(stocks)}/{len(all_items)}, "
        f"실적 보유 종목 {earn_with_data}개 (bmo={earn_hour_total['bmo']}, amc={earn_hour_total['amc']}, other={earn_hour_total['other']})",
        flush=True,
    )

    # 벤치마크 Buy & Hold
    benchmarks = {
        "SPY": {
            "front": calc_buy_hold(spy_bars, first_date, front_end_date),
            "back": calc_buy_hold(spy_bars, split_date, last_date),
            "all": calc_buy_hold(spy_bars, first_date, last_date),
        },
        "QQQ": {
            "front": calc_buy_hold(qqq_bars, first_date, front_end_date),
            "back": calc_buy_hold(qqq_bars, split_date, last_date),
            "all": calc_buy_hold(qqq_bars, first_date, last_date),
        },
    }

    # 전략별 유효 앞/뒤 기간 연수 계산
    # (일반 전략은 워밍업 200~252일 제외 가능하지만 날짜 기준 70%/30%를 명확히 적용하되,
    #  earn_gap은 Finnhub 3년 데이터 시작일 이후로 앞 구간 유효 연수 보정)
    warmup_start_200 = spy_dates[min(200, len(spy_dates) - 1)]
    warmup_start_252 = spy_dates[min(252, len(spy_dates) - 1)]
    warmup_start_145 = spy_dates[min(145, len(spy_dates) - 1)]
    earn_start = earn_min_date if earn_min_date < split_date else first_date

    def _effective_years(strat: str, period: str, params: dict) -> float:
        if period == "back":
            return _years_between(split_date, last_date)
        if strat == "earn_gap":
            return _years_between(earn_start, front_end_date)
        if strat == "high52_rs":
            return _years_between(warmup_start_252, front_end_date)
        if strat == "squeeze_break":
            return _years_between(warmup_start_145, front_end_date)
        if strat == "rsi2_dip":
            return _years_between(warmup_start_200, front_end_date)
        if strat == "ma_support":
            idx_s = min(params["ma"] + 59, len(spy_dates) - 1)
            return _years_between(spy_dates[idx_s], front_end_date)
        return _years_between(first_date, front_end_date)

    # 묶음 정의: A, B (그리고 B는 시총 >=50억 / <50억 별도 집계)
    universes_def = {
        "A": [x for x in u["A"] if x["ticker"] in stocks],
        "B": [x for x in u["B"] if x["ticker"] in stocks],
    }

    rs_cutoffs = {
        uname: build_rs_cutoffs(stocks, [x["ticker"] for x in items])
        for uname, items in universes_def.items()
    }
    rand_indices = {
        uname: build_random_index(stocks, [x["ticker"] for x in items])
        for uname, items in universes_def.items()
    }
    cost_maps = {
        "A": {x["ticker"]: COST_DEFAULT for x in universes_def["A"]},
        "B": {
            x["ticker"]: (COST_SMALL_B if x["market_cap_b"] < MCAP_THRESHOLD_B else COST_DEFAULT)
            for x in universes_def["B"]
        },
    }
    mcap_bucket_map = {
        x["ticker"]: (">=5B" if x["market_cap_b"] >= MCAP_THRESHOLD_B else "<5B")
        for x in (u["A"] + u["B"])
    }

    # B 묶음 시총 구분별 랜덤 인덱스
    b_ge5_tickers = [x["ticker"] for x in universes_def["B"] if x["market_cap_b"] >= MCAP_THRESHOLD_B]
    b_lt5_tickers = [x["ticker"] for x in universes_def["B"] if x["market_cap_b"] < MCAP_THRESHOLD_B]
    rand_indices["B_ge5B"] = build_random_index(stocks, b_ge5_tickers)
    rand_indices["B_lt5B"] = build_random_index(stocks, b_lt5_tickers)

    result_rows: list[dict] = []
    trades_by_strategy: dict[str, list[dict]] = {s: [] for s, _ in STRATEGY_CONFIGS}

    for strat, param_list in STRATEGY_CONFIGS:
        print(f"[백테스트] 전략: {strat} ({len(param_list)}조합 × 2필터 × 2묶음)...", flush=True)
        for p in param_list:
            p_str = fmt_params(strat, p)
            for spy_filter in (True, False):
                for uname in ("A", "B"):
                    items = universes_def[uname]
                    cmap = cost_maps[uname]
                    all_tr: list[dict] = []

                    for item in items:
                        tk = item["ticker"]
                        st = stocks[tk]
                        c = cmap[tk]
                        if strat == "earn_gap":
                            trs = run_earn_gap(st, spy_bull, spy_filter, c, p["gap"], p["tp"])
                        elif strat == "high52_rs":
                            trs = run_high52_rs(st, spy_bull, spy_filter, c, rs_cutoffs[uname], p["sl"])
                        elif strat == "squeeze_break":
                            trs = run_squeeze_break(st, spy_bull, spy_filter, c, p["tp"])
                        elif strat == "rsi2_dip":
                            trs = run_rsi2_dip(st, spy_bull, spy_filter, c, p["rsi"])
                        elif strat == "ma_support":
                            trs = run_ma_support(st, spy_bull, spy_filter, c, p["ma"])
                        else:
                            trs = []
                        mb = mcap_bucket_map[tk]
                        for tr in trs:
                            period = "front" if tr["entry_date"] < split_date else "back"
                            tr["universe"] = uname
                            tr["mcap_bucket"] = mb
                            tr["params"] = p_str
                            tr["spy_filter"] = "ON" if spy_filter else "OFF"
                            tr["period"] = period
                            all_tr.append(tr)

                    trades_by_strategy[strat].extend(all_tr)

                    # 집계 대상 그룹: A는 A만, B는 B 전체 + B_ge5B + B_lt5B
                    groups = [(uname, all_tr, rand_indices[uname], cmap)]
                    if uname == "B":
                        groups.append((
                            "B_ge5B",
                            [tr for tr in all_tr if tr["mcap_bucket"] == ">=5B"],
                            rand_indices["B_ge5B"],
                            cmap,
                        ))
                        groups.append((
                            "B_lt5B",
                            [tr for tr in all_tr if tr["mcap_bucket"] == "<5B"],
                            rand_indices["B_lt5B"],
                            cmap,
                        ))

                    for gname, g_trs, r_idx, r_cmap in groups:
                        for period in ("front", "back"):
                            p_trs = [tr for tr in g_trs if tr["period"] == period]
                            yrs = _effective_years(strat, period, p)
                            st_stats = calc_trade_stats(p_trs, yrs)
                            rand_exp = calc_random_baseline(
                                p_trs,
                                stocks,
                                r_idx,
                                r_cmap,
                                seed_key=f"{strat}|{p_str}|{spy_filter}|{gname}|{period}",
                            )
                            edge = round(st_stats["expectancy"] - rand_exp, 3) if p_trs else 0.0
                            result_rows.append({
                                "universe": gname,
                                "strategy": strat,
                                "params": p_str,
                                "spy_filter": "ON" if spy_filter else "OFF",
                                "period": period,
                                **st_stats,
                                "rand_exp": rand_exp,
                                "edge_vs_rand": edge,
                            })

    # 거래 목록 CSV 저장 (전략별)
    trade_fields = [
        "universe", "mcap_bucket", "params", "spy_filter", "period",
        "ticker", "signal_date", "entry_date", "entry_price",
        "exit_date", "exit_price", "reason", "hold_days", "cost_pct", "ret_pct",
    ]
    for strat, trs in trades_by_strategy.items():
        tpath = OUT_DIR / f"trades_{strat}.csv"
        with open(tpath, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=trade_fields, extrasaction="ignore")
            w.writeheader()
            for tr in sorted(trs, key=lambda x: (x["universe"], x["params"], x["spy_filter"], x["entry_date"], x["ticker"])):
                w.writerow(tr)
        print(f"[저장] {tpath.name}: {len(trs)}건", flush=True)

    # 성적표 CSV 저장
    res_fields = [
        "universe", "strategy", "params", "spy_filter", "period",
        "n_trades", "trades_per_year", "win_rate", "avg_win", "avg_loss",
        "payoff_ratio", "expectancy", "rand_exp", "edge_vs_rand",
        "profit_factor", "avg_hold", "trade_mdd", "trade_mdd_pp", "note",
    ]
    csv_path = OUT_DIR / "results.csv"
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=res_fields)
        w.writeheader()
        w.writerows(result_rows)
    print(f"[저장] {csv_path.name}: {len(result_rows)}행", flush=True)

    # 성적표 MD 작성
    summary_info = {
        "first_date": first_date,
        "front_end_date": front_end_date,
        "split_date": split_date,
        "last_date": last_date,
        "spy_days": len(spy_dates),
        "n_valid_stocks": len(stocks),
        "n_a": len(universes_def["A"]),
        "n_b": len(universes_def["B"]),
        "n_b_ge5": len(b_ge5_tickers),
        "n_b_lt5": len(b_lt5_tickers),
        "earn_with_data": earn_with_data,
        "earn_hour_total": earn_hour_total,
        "earn_min_date": earn_min_date,
        "earn_max_date": earn_max_date,
        "benchmarks": benchmarks,
    }
    write_results_md(result_rows, summary_info)
    with open(OUT_DIR / "analysis_summary.json", "w", encoding="utf-8") as f:
        json.dump(summary_info, f, ensure_ascii=False, indent=2)
    return summary_info


def _pick_best_front(rows: list[dict], universe: str, strat: str) -> tuple[dict | None, dict | None]:
    """앞 기간 기준 최선 조합(표본 30건 이상 우선, 기대값 최대)과 해당 조합의 뒤 기간 결과."""
    fronts = [r for r in rows if r["universe"] == universe and r["strategy"] == strat and r["period"] == "front"]
    if not fronts:
        return None, None
    eligible = [r for r in fronts if r["n_trades"] >= 30]
    pool = eligible if eligible else [r for r in fronts if r["n_trades"] > 0]
    if not pool:
        return fronts[0], None
    best_f = max(pool, key=lambda r: (r["expectancy"], r["profit_factor"]))
    back = next(
        (
            r for r in rows
            if r["universe"] == universe
            and r["strategy"] == strat
            and r["params"] == best_f["params"]
            and r["spy_filter"] == best_f["spy_filter"]
            and r["period"] == "back"
        ),
        None,
    )
    return best_f, back


def write_results_md(rows: list[dict], info: dict) -> None:
    lines: list[str] = []
    lines.append("# 미국 주식 5전략 과거 시험 성적표 (Task 47)")
    lines.append("")
    lines.append(
        f"- 전체 기간: `{info['first_date']}` ~ `{info['last_date']}` ({info['spy_days']}거래일) | "
        f"앞 70%: `~{info['front_end_date']}` | 뒤 30%: `{info['split_date']}~`"
    )
    lines.append(
        f"- 대상 종목: **A 대형주** {info['n_a']}개 (비용 편도 0.1%), "
        f"**B 나스닥** {info['n_b']}개 (시총 ≥50억 {info['n_b_ge5']}개: 0.1%, <50억 {info['n_b_lt5']}개: 0.25%)"
    )
    lines.append(
        f"- 실적 자료 보유: {info['earn_with_data']}개 (`{info['earn_min_date']}` ~ `{info['earn_max_date']}`, "
        f"bmo={info['earn_hour_total']['bmo']}, amc={info['earn_hour_total']['amc']}, 기타제외={info['earn_hour_total']['other']})"
    )
    lines.append("- 표본 30건 미만은 `참고(<30)` 표시. 다중 파라미터 비교이므로 우연 가능성 유의.")
    lines.append("- 최대낙폭(MDD): 거래를 청산일 순으로 이어 붙이되 **1거래 = 자본 5% 투입(20슬롯 분산 가정)** 복리 기준 (1거래 100% 몰빵 복리는 동시 손절 시 모든 전략이 -99%로 수렴해 비교 불가; 1단위 단리 누적 %p 낙폭은 `results.csv`의 `trade_mdd_pp`에 별도 수록).")
    lines.append("")

    # 0. 지수 Buy & Hold 비교 기준
    lines.append("## 0. 비교 기준 — 지수 단순 보유 (Buy & Hold)")
    lines.append("| 지수 | 구간 | 시작일 | 종료일 | 거래일 | 누적 수익% | 최대 낙폭(MDD%) |")
    lines.append("|---|---|---|---|---:|---:|---:|")
    for bm in ("SPY", "QQQ"):
        for pk, plabel in (("front", "앞 70%"), ("back", "뒤 30%"), ("all", "전체 5년")):
            d = info["benchmarks"][bm][pk]
            lines.append(
                f"| {bm} | {plabel} | {d['start']} | {d['end']} | {d['days']} | {d['ret_pct']:+.2f}% | {d['mdd_pct']:.2f}% |"
            )
    lines.append("")

    # 1. 맨 위 핵심 요약표: 전략별 최선 조합(앞 기간 기준) -> 뒤 기간 결과
    lines.append("## 1. 전략별 최선 조합 (앞 70% 기준 선정 → 뒤 30% 확인)")
    for uname, ulabel in (
        ("A", "A 묶음 — 대형주 상위 550 (SPY 기준)"),
        ("B", "B 묶음 — 나스닥 상위 500 (QQQ 기준)"),
        ("B_ge5B", "B 묶음 중 시총 50억 달러 이상 (비용 0.1%)"),
        ("B_lt5B", "B 묶음 중 시총 50억 달러 미만 (비용 0.25%)"),
    ):
        lines.append(f"### {ulabel}")
        lines.append(
            "| 전략 | 최선 조합(앞70%) | SPY필터 | 앞 거래(년당) | 앞 승률 | 앞 손익비 | 앞 기대값 | 앞 vs무작위 | 앞 PF | "
            "뒤 거래(년당) | 뒤 승률 | 뒤 손익비 | 뒤 기대값 | 뒤 vs무작위 | 뒤 PF | 뒤 MDD | 비고 |"
        )
        lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
        for strat, _ in STRATEGY_CONFIGS:
            bf, bb = _pick_best_front(rows, uname, strat)
            if not bf:
                continue
            bb = bb or {
                "n_trades": 0, "trades_per_year": 0.0, "win_rate": 0.0, "payoff_ratio": 0.0,
                "expectancy": 0.0, "edge_vs_rand": 0.0, "profit_factor": 0.0, "trade_mdd": 0.0, "note": "표본없음",
            }
            note = "/".join(x for x in (bf["note"], bb["note"]) if x)
            lines.append(
                f"| {strat} | `{bf['params']}` | {bf['spy_filter']} | "
                f"{bf['n_trades']} ({bf['trades_per_year']}) | {bf['win_rate']:.1f}% | {bf['payoff_ratio']:.2f} | "
                f"{bf['expectancy']:+.3f}% | {bf['edge_vs_rand']:+.3f}% | {bf['profit_factor']:.2f} | "
                f"{bb['n_trades']} ({bb['trades_per_year']}) | {bb['win_rate']:.1f}% | {bb['payoff_ratio']:.2f} | "
                f"{bb['expectancy']:+.3f}% | {bb['edge_vs_rand']:+.3f}% | {bb['profit_factor']:.2f} | "
                f"{bb['trade_mdd']:.1f}% | {note} |"
            )
        lines.append("")

    # 2. 전체 조합 상세표
    lines.append("## 2. 전체 조합 성적표")
    for uname, ulabel in (
        ("A", "A 묶음 (대형주 550)"),
        ("B", "B 묶음 (나스닥 500 전체)"),
        ("B_ge5B", "B 묶음 — 시총 ≥ 50억 달러 (비용 0.1%)"),
        ("B_lt5B", "B 묶음 — 시총 < 50억 달러 (비용 0.25%)"),
    ):
        lines.append(f"### {ulabel}")
        lines.append(
            "| 전략 | 조합 | 필터 | 기간 | 거래수 | 연거래 | 승률% | 평균수익% | 평균손실% | 손익비 | 기대값% | 무작위% | 전략몫% | PF | 보유일 | 최대낙폭% | 비고 |"
        )
        lines.append("|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
        sub = [r for r in rows if r["universe"] == uname]
        for r in sub:
            pl = "앞70%" if r["period"] == "front" else "뒤30%"
            lines.append(
                f"| {r['strategy']} | `{r['params']}` | {r['spy_filter']} | {pl} | "
                f"{r['n_trades']} | {r['trades_per_year']} | {r['win_rate']:.1f} | "
                f"{r['avg_win']:+.2f} | {r['avg_loss']:.2f} | {r['payoff_ratio']:.2f} | "
                f"{r['expectancy']:+.3f} | {r['rand_exp']:+.3f} | {r['edge_vs_rand']:+.3f} | "
                f"{r['profit_factor']:.2f} | {r['avg_hold']:.1f} | {r['trade_mdd']:.1f} | {r['note']} |"
            )
        lines.append("")

    md_path = OUT_DIR / "results.md"
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"[저장] {md_path.name}", flush=True)


def test_one_ticker(ticker: str = "AAPL") -> None:
    _ensure_dirs()
    session = requests.Session()
    session.headers.update(YAHOO_HEADERS)
    bars, err, is_429 = _fetch_yahoo_one(session, ticker)
    print(f"[TEST Yahoo] {ticker}: bars={len(bars) if bars else 0}, err={err}, 429={is_429}")
    if bars:
        print(f"  first={bars[0]}, last={bars[-1]}")
        with open(DATA_DIR / f"{safe_fname(ticker)}.json", "w", encoding="utf-8") as f:
            json.dump({"ticker": ticker, "yahoo": data_fetcher.yahoo_symbol(ticker), "bars": bars}, f)
    epath = EARN_DIR / f"{safe_fname(ticker)}.json"
    if epath.exists():
        epath.unlink()
    res = fetch_earnings_all([ticker])
    with open(epath, "r", encoding="utf-8") as f:
        ed = json.load(f)
    print(f"[TEST SEC Earn] {ticker}: count={len(ed['earnings'])}, sample={ed['earnings'][:3]}, last={ed['earnings'][-2:]}")


def main() -> None:
    parser = argparse.ArgumentParser(description="미국 주식 5전략 과거 시험 (Task 47)")
    parser.add_argument("--fetch-only", action="store_true", help="자료 수집만 수행")
    parser.add_argument("--analyze-only", action="store_true", help="저장된 자료로 백테스트·성적표만 생성")
    parser.add_argument("--force-universe", action="store_true", help="유니버스 강제 재수집")
    parser.add_argument("--test-one", action="store_true", help="AAPL 1종목 수집 테스트")
    args = parser.parse_args()

    if args.test_one:
        test_one_ticker("AAPL")
        return

    if not args.analyze_only:
        fetch_all_data(force_universe=args.force_universe)

    if not args.fetch_only:
        run_analysis()


if __name__ == "__main__":
    main()
