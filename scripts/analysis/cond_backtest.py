#!/usr/bin/env python3
"""조건검색 일봉 과거 시험 스크립트 (scripts/analysis/cond_backtest.py)

목적:
  - condsearch.py의 조건검색 프리셋 중 일봉으로 판정 가능한 8종(완전 판정 4종 + 부분 근사 4종)을
    과거 4년치 일봉으로 검증한다. (장중·장전 전용 4종은 제외)
  - 사전 가설 문서: docs/analysis/cond-hypotheses.md
  - 파이썬 표준 라이브러리만 사용(numpy·pandas 없음).

안전장치:
  - 야후 파이낸스 일봉 API만 사용(KIS·네이버 호출 없음).
  - 동시 요청 1개(순차), 요청 간 1.2초 이상 대기.
  - 평일(월~금) 08:00~16:00 KST에는 외부 요청 자동 차단(--cache-only는 허용).
  - 받은 일봉은 logs/analysis/cache/에 저장해 재실행 시 다시 받지 않음.

실행 예:
  .venv/bin/python scripts/analysis/cond_backtest.py
  .venv/bin/python scripts/analysis/cond_backtest.py --sample 400 --cache-only
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STOCKS_PATH = os.path.join(ROOT, "data", "kr_stocks.json")
DEFAULT_CACHE_DIR = os.path.join(ROOT, "logs", "analysis", "cache")
DEFAULT_OUT_JSON = os.path.join(ROOT, "logs", "analysis", "cond_backtest.json")

KST = ZoneInfo("Asia/Seoul")
YF_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json",
}

# 거래 비용 (국내 주식): 매수 0.015%, 매도 수수료 0.015% + 매도 세금 0.20% = 왕복 약 0.23%
BUY_FEE = 0.00015
SELL_COST = 0.00215  # 0.00015 + 0.0020

EMA_PERIODS = (5, 15, 20, 60, 112, 150, 224, 448, 500, 600)
HORIZONS = (1, 3, 5, 10)
MIN_SAMPLE_RELIABLE = 30

# 프리셋 메타데이터 (condsearch.py 기준 — 읽기 전용 반영)
PRESET_META = [
    {
        "id": "ymgp",
        "name": "역매공파",
        "alias": "역매공파1",
        "kind": "스윙",
        "mode": "exact_daily",
        "note": "일봉 완전 판정 (과거 시점 KIS 관리·경고 상태 제외 A만 미반영)",
    },
    {
        "id": "ymgp224",
        "name": "역매공파 224",
        "alias": "역매공파224",
        "kind": "스윙",
        "mode": "exact_daily",
        "note": "일봉 완전 판정 (과거 시점 KIS 관리·경고 상태 제외 K만 미반영)",
    },
    {
        "id": "pkj",
        "name": "SAR 매집봉 이평돌파",
        "alias": "파캔장",
        "kind": "스윙",
        "mode": "exact_daily",
        "note": "일봉 완전 판정 (과거 시점 KIS 관리·경고 상태 제외 A만 미반영)",
    },
    {
        "id": "gapup",
        "name": "시초가 갭 상승",
        "alias": "시초가 갭상승",
        "kind": "단타",
        "mode": "exact_daily",
        "note": "일봉 판정(정규장 시가 기준). 실제는 당일 시초가 확인 후 진입이나 규칙 통일상 다음 거래일 시가 매수로 측정",
    },
    {
        "id": "sjfilter",
        "name": "매집봉 이평돌파(재무)",
        "alias": "스중필터링안정화",
        "kind": "스윙",
        "mode": "approx_daily",
        "note": "일봉 부분만 근사 (과거 시점 재무·시총 J~O 조건 제외 — 미래정보 누수 방지)",
    },
    {
        "id": "odol",
        "name": "5일선 강한 반등",
        "alias": "오돌이",
        "kind": "단타",
        "mode": "approx_daily",
        "note": "일봉 부분만 근사 (5분봉 엔벨로프 L · 동시간 거래량 순위 M · 시각 O 제외, P 거래량≥80%로 대체)",
    },
    {
        "id": "odol2",
        "name": "5일선 반등(중대장)",
        "alias": "오돌이(중대장)",
        "kind": "단타",
        "mode": "approx_daily",
        "note": "일봉 부분만 근사 (동시간 순위 D · 5분봉 H/I/N · 1분봉 거래대금 L 제외)",
    },
    {
        "id": "dayup",
        "name": "바닥 갭상승",
        "alias": "DayUp 오돌이",
        "kind": "단타",
        "mode": "approx_daily",
        "note": "일봉 부분만 근사 (동시간 거래량 I · 체결강도 K · 매도잔량비율 L 제외)",
    },
]

EXCLUDED_PRESETS = [
    {"id": "ddeok", "name": "시가급등", "alias": "떡상이", "reason": "핵심 조건이 5분봉 볼린저·엔벨로프·체결강도 전용"},
    {"id": "ddeok2", "name": "시가급등 2%", "alias": "떡상이 마이너스", "reason": "핵심 조건이 5분봉 볼린저·엔벨로프·체결강도 전용"},
    {"id": "force5", "name": "5분봉 강지 세력주", "alias": "5분봉강지세력주", "reason": "핵심 조건이 5분봉 거래량·224선·볼린저·SAR 전용"},
    {"id": "pre", "name": "시가급등예상", "alias": "시가급등예상", "reason": "장전 동시호가 예상체결 전용"},
]

_PREF_RE = re.compile(r"우[A-Z]?$|우\(전환\)$")


# ── 안전장치 & 표본 추출 ──────────────────────────────────────────────────────
def is_weekday_market_hours(now: datetime | None = None) -> bool:
    """평일(월~금) 08:00~16:00 KST 여부."""
    dt = now or datetime.now(KST)
    return dt.weekday() < 5 and 8 <= dt.hour < 16


def load_common_universe(path: str = STOCKS_PATH) -> list[dict]:
    """data/kr_stocks.json에서 보통주(ETF·ETN·우선주·스팩 제외)만 추출."""
    with open(path, encoding="utf-8") as f:
        rows = json.load(f)
    out = []
    for s in rows:
        code = str(s.get("code") or "")
        name = s.get("name") or ""
        market = s.get("market") or ""
        sector = s.get("sector") or ""
        mcap = s.get("market_cap") or 0
        if market not in ("KOSPI", "KOSDAQ"):
            continue
        if not mcap or sector in ("", "기타"):
            continue
        if len(code) != 6 or code[-1] != "0":
            continue
        if _PREF_RE.search(name) or "스팩" in name:
            continue
        out.append({
            "ticker": s["ticker"],
            "code": code,
            "name": name,
            "market": market,
            "market_cap": float(mcap),
        })
    return out


def select_stratified_sample(
    stocks: list[dict],
    n_total: int = 400,
    seed: int = 20261206,
) -> tuple[list[dict], dict]:
    """코스피·코스닥 실제 상장 비율을 맞추고 각 시장 내 시총 4분위에서 고르게 추출."""
    ks = [s for s in stocks if s["market"] == "KOSPI"]
    kq = [s for s in stocks if s["market"] == "KOSDAQ"]
    total_avail = len(ks) + len(kq)
    if n_total >= total_avail:
        chosen = sorted(ks + kq, key=lambda x: x["code"])
        meta = {
            "total_available": total_avail,
            "available_kospi": len(ks),
            "available_kosdaq": len(kq),
            "selected_total": len(chosen),
            "selected_kospi": len(ks),
            "selected_kosdaq": len(kq),
            "method": "full_common_universe",
            "seed": seed,
        }
        return chosen, meta

    ks_ratio = len(ks) / total_avail
    n_ks = max(1, min(len(ks), round(n_total * ks_ratio)))
    n_kq = max(1, min(len(kq), n_total - n_ks))

    rng = random.Random(seed)

    def sample_market(items: list[dict], target: int) -> list[dict]:
        ordered = sorted(items, key=lambda x: (-x["market_cap"], x["code"]))
        # 시총 4분위 분할 (대형·중대형·중소형·소형)
        q_size = len(ordered)
        bins = [
            ordered[(b * q_size) // 4 : ((b + 1) * q_size) // 4]
            for b in range(4)
        ]
        base, rem = divmod(target, 4)
        picked = []
        for idx, b in enumerate(bins):
            k = min(len(b), base + (1 if idx < rem else 0))
            picked.extend(rng.sample(b, k))
        picked.sort(key=lambda x: x["code"])
        return picked

    sel_ks = sample_market(ks, n_ks)
    sel_kq = sample_market(kq, n_kq)
    chosen = sel_ks + sel_kq
    meta = {
        "total_available": total_avail,
        "available_kospi": len(ks),
        "available_kosdaq": len(kq),
        "available_ratio_kospi_pct": round(ks_ratio * 100, 1),
        "selected_total": len(chosen),
        "selected_kospi": len(sel_ks),
        "selected_kosdaq": len(sel_kq),
        "selected_ratio_kospi_pct": round(len(sel_ks) / len(chosen) * 100, 1),
        "method": "market_ratio_and_mcap_quartile_stratified",
        "seed": seed,
    }
    return chosen, meta


# ── 야후 일봉 수집 & 캐시 ────────────────────────────────────────────────────
def _cache_path(cache_dir: str, ticker: str, years_tag: str) -> str:
    safe = ticker.replace("^", "IDX_").replace("/", "_")
    return os.path.join(cache_dir, f"{safe}_{years_tag}.json.gz")


def fetch_yahoo_daily(
    ticker: str,
    years: float,
    cache_dir: str,
    cache_only: bool = False,
    delay: float = 1.2,
    max_age_days: int = 7,
) -> tuple[list[dict], bool, str | None]:
    """야후 일봉 조회(캐시 우선). 반환: (bars, fetched_from_network, error_msg)."""
    os.makedirs(cache_dir, exist_ok=True)
    years_tag = f"{years:g}y"
    path = _cache_path(cache_dir, ticker, years_tag)

    if os.path.exists(path):
        age = time.time() - os.path.getmtime(path)
        if cache_only or age < max_age_days * 86400:
            try:
                with gzip.open(path, "rt", encoding="utf-8") as f:
                    bars = json.load(f)
                if isinstance(bars, list):
                    return bars, False, None
            except Exception:
                pass

    if cache_only:
        return [], False, "cache_miss"

    if is_weekday_market_hours():
        raise RuntimeError(
            "평일 08:00~16:00 KST에는 외부 요청이 금지되어 있습니다. "
            "--cache-only 옵션을 쓰거나 장 외 시간·주말에 실행하세요."
        )

    period2 = int(time.time())
    period1 = period2 - int(years * 365.25 * 86400)
    q = urllib.parse.urlencode({
        "interval": "1d",
        "period1": period1,
        "period2": period2,
    })
    hosts = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
    last_err = None
    for attempt in range(3):
        host = hosts[attempt % len(hosts)]
        url = f"https://{host}/v8/finance/chart/{urllib.parse.quote(ticker)}?{q}"
        req = urllib.request.Request(url, headers=YF_HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
            result = (raw.get("chart") or {}).get("result")
            if not result:
                last_err = "empty_result"
                break
            r0 = result[0]
            ts_list = r0.get("timestamp") or []
            quote = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
            opens = quote.get("open") or []
            highs = quote.get("high") or []
            lows = quote.get("low") or []
            closes = quote.get("close") or []
            vols = quote.get("volume") or []

            by_date: dict[str, dict] = {}
            for i, ts in enumerate(ts_list):
                if i >= len(closes):
                    break
                o = opens[i] if i < len(opens) else None
                h = highs[i] if i < len(highs) else None
                l = lows[i] if i < len(lows) else None
                c = closes[i]
                v = vols[i] if i < len(vols) else 0
                if c is None or c <= 0:
                    continue
                o = c if o is None or o <= 0 else o
                h = max(o, c) if h is None or h <= 0 else h
                l = min(o, c) if l is None or l <= 0 else l
                if h < l:
                    h, l = max(o, h, l, c), min(o, h, l, c)
                day = datetime.fromtimestamp(ts, tz=KST).strftime("%Y-%m-%d")
                by_date[day] = {
                    "t": day,
                    "o": round(float(o), 2),
                    "h": round(float(h), 2),
                    "l": round(float(l), 2),
                    "c": round(float(c), 2),
                    "v": int(v or 0),
                }
            bars = [by_date[d] for d in sorted(by_date)]
            if bars:
                tmp = path + ".tmp"
                with gzip.open(tmp, "wt", encoding="utf-8") as f:
                    json.dump(bars, f, separators=(",", ":"))
                os.replace(tmp, path)
            time.sleep(max(1.0, delay))
            return bars, True, None
        except urllib.error.HTTPError as e:
            last_err = f"HTTP_{e.code}"
            if e.code == 429:
                wait_s = 15 * (attempt + 1)
                print(f"  [경고] {ticker} 429 응답 — {wait_s}초 대기 후 재시도 ({attempt + 1}/3)", flush=True)
                time.sleep(wait_s)
                continue
            if e.code in (404, 400):
                time.sleep(max(1.0, delay))
                break
            time.sleep(3.0)
        except Exception as e:
            last_err = str(e)
            time.sleep(2.0)

    return [], True, last_err


# ── 지표 계산 (condsearch.py와 동일 수식) ────────────────────────────────────
def calc_ema(closes: list[float], p: int) -> list[float | None]:
    a = 2.0 / (p + 1)
    e = None
    out: list[float | None] = []
    for i, x in enumerate(closes):
        e = x if e is None else e + a * (x - e)
        out.append(e if i + 1 >= p else None)
    return out


def calc_bb_upper(closes: list[float], p: int = 40, k: float = 2.0) -> list[float | None]:
    out: list[float | None] = []
    for i in range(len(closes)):
        if i + 1 < p:
            out.append(None)
            continue
        w = closes[i + 1 - p : i + 1]
        m = sum(w) / p
        sd = (sum((x - m) ** 2 for x in w) / p) ** 0.5
        out.append(m + k * sd)
    return out


def calc_sar(
    highs: list[float],
    lows: list[float],
    af0: float = 0.007,
    step: float = 0.007,
    amax: float = 0.15,
) -> list[tuple[float, bool]]:
    out: list[tuple[float, bool]] = []
    if not highs:
        return out
    up, af, ep, s = True, af0, highs[0], lows[0]
    out.append((s, up))
    for i in range(1, len(highs)):
        s = s + af * (ep - s)
        if up:
            s = min(s, lows[i - 1], lows[i - 2] if i >= 2 else lows[i - 1])
            if lows[i] < s:
                up, s, ep, af = False, ep, lows[i], af0
            elif highs[i] > ep:
                ep, af = highs[i], min(af + step, amax)
        else:
            s = max(s, highs[i - 1], highs[i - 2] if i >= 2 else highs[i - 1])
            if highs[i] > s:
                up, s, ep, af = True, ep, highs[i], af0
            elif lows[i] < ep:
                ep, af = lows[i], min(af + step, amax)
        out.append((s, up))
    return out


def calc_ichimoku_spans(
    highs: list[float], lows: list[float]
) -> tuple[list[float | None], list[float | None]]:
    """condsearch.py Day.span(1/2)와 동일: j = i - 25, j < 52이면 None."""
    n = len(highs)
    s1: list[float | None] = [None] * n
    s2: list[float | None] = [None] * n
    for i in range(77, n):  # j = i - 25 >= 52
        j = i - 25
        m9 = (max(highs[j - 8 : j + 1]) + min(lows[j - 8 : j + 1])) / 2.0
        m26 = (max(highs[j - 25 : j + 1]) + min(lows[j - 25 : j + 1])) / 2.0
        m52 = (max(highs[j - 51 : j + 1]) + min(lows[j - 51 : j + 1])) / 2.0
        s1[i] = (m9 + m26) / 2.0
        s2[i] = m52
    return s1, s2


def calc_atr(
    highs: list[float], lows: list[float], closes: list[float], p: int = 14
) -> list[float | None]:
    """와일더 ATR(14)."""
    n = len(closes)
    out: list[float | None] = [None] * n
    if n <= p:
        return out
    tr = [0.0] * n
    for i in range(n):
        if i == 0:
            tr[i] = highs[i] - lows[i]
        else:
            tr[i] = max(
                highs[i] - lows[i],
                abs(highs[i] - closes[i - 1]),
                abs(lows[i] - closes[i - 1]),
            )
    a = sum(tr[:p]) / p
    out[p - 1] = a
    for i in range(p, n):
        a = (a * (p - 1) + tr[i]) / p
        out[i] = a
    return out


def _pct(a: float | None, b: float | None) -> float | None:
    if a is None or not b:
        return None
    return (a / b - 1.0) * 100.0


def _within(v: float | None, lo: float, hi: float) -> bool:
    return v is not None and lo <= v <= hi


def _cross_up(x: list, up: list, i: int) -> bool:
    if i < 1 or i >= len(x) or i >= len(up):
        return False
    a0, a1, b0, b1 = x[i - 1], x[i], up[i - 1], up[i]
    if a0 is None or a1 is None or b0 is None or b1 is None:
        return False
    return a0 <= b0 and a1 > b1


def _cross_dn(a: list, b: list, i: int) -> bool:
    if i < 1 or i >= len(a) or i >= len(b):
        return False
    a0, a1, b0, b1 = a[i - 1], a[i], b[i - 1], b[i]
    if a0 is None or a1 is None or b0 is None or b1 is None:
        return False
    return a0 >= b0 and a1 < b1


def _gap_pct(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or min(a, b) <= 0:
        return None
    return (max(a, b) - min(a, b)) / min(a, b) * 100.0


class StockSeries:
    """종목 1개의 일봉 + 사전 계산된 모든 지표."""

    def __init__(self, meta: dict, bars: list[dict]):
        self.meta = meta
        self.ticker = meta["ticker"]
        self.market = meta["market"]
        self.n = len(bars)
        self.t = [b["t"] for b in bars]
        self.o = [b["o"] for b in bars]
        self.h = [b["h"] for b in bars]
        self.l = [b["l"] for b in bars]
        self.c = [b["c"] for b in bars]
        self.v = [b["v"] for b in bars]
        self.val = [c * v for c, v in zip(self.c, self.v)]
        self.date_to_idx = {d: idx for idx, d in enumerate(self.t)}

        self.ema = {p: calc_ema(self.c, p) for p in EMA_PERIODS}
        self.bb40 = calc_bb_upper(self.c, 40, 2.0)
        self.sar = calc_sar(self.h, self.l)
        self.span1, self.span2 = calc_ichimoku_spans(self.h, self.l)
        self.atr14 = calc_atr(self.h, self.l, self.c, 14)

        # 누적합(거래량·거래대금 평균 O(1) 계산용)
        self.v_pref = [0.0] * (self.n + 1)
        self.val_pref = [0.0] * (self.n + 1)
        for i in range(self.n):
            self.v_pref[i + 1] = self.v_pref[i] + self.v[i]
            self.val_pref[i + 1] = self.val_pref[i] + self.val[i]

        # 50일/40일 고가 점프 등 반복 체크용 사전 배열
        self.h_prev_pct = [None] + [_pct(self.h[i], self.c[i - 1]) for i in range(1, self.n)]
        self.h_open_pct = [_pct(self.h[i], self.o[i]) for i in range(self.n)]
        self.bb_h_cross = [_cross_up(self.h, self.bb40, i) for i in range(self.n)]
        self.e5_dn_e20 = [_cross_dn(self.ema[5], self.ema[20], i) for i in range(self.n)]
        self.e5_up_e112 = [_cross_up(self.ema[5], self.ema[112], i) for i in range(self.n)]

    def avg_v(self, lo: int, hi: int) -> float:
        """인덱스 [lo, hi) 구간 거래량 평균."""
        lo = max(0, lo)
        if hi <= lo:
            return 0.0
        return (self.v_pref[hi] - self.v_pref[lo]) / (hi - lo)

    def avg_val(self, lo: int, hi: int) -> float:
        """인덱스 [lo, hi) 구간 거래대금 평균."""
        lo = max(0, lo)
        if hi <= lo:
            return 0.0
        return (self.val_pref[hi] - self.val_pref[lo]) / (hi - lo)


# ── 프리셋 8종 일봉 판정 (condsearch.py 조건식 그대로) ───────────────────────
def eval_ymgp(s: StockSeries, i: int) -> bool:
    if i < 77:
        return False
    c_i = s.c[i]
    e5 = s.ema[5][i]
    e20 = s.ema[20][i]
    e60 = s.ema[60][i]
    e112 = s.ema[112][i]
    e224 = s.ema[224][i]
    e448 = s.ema[448][i]
    if e448 is None or e20 is None or e60 is None or e112 is None or e224 is None:
        return False
    # U: 양봉 0~30%
    if not _within(_pct(c_i, s.o[i]), 0, 30):
        return False
    # K: 종가 < 448
    if not (c_i < e448):
        return False
    # L: 20선 90~110%
    if not _within(c_i / e20 * 100.0, 90, 110):
        return False
    # H or I or J
    if not (e5 > e20 or e5 > e60 or e20 > e60):
        return False
    # (M and N) or (O and P)
    mn = _within(c_i / e112 * 100.0, 85, 115) and c_i > e60
    op = _within(c_i / e224 * 100.0, 85, 115) and c_i > e112
    if not (mn or op):
        return False
    # Q or R (일목 선행스팬)
    sp1, sp2 = s.span1[i], s.span2[i]
    if not ((sp1 is not None and c_i > sp1) or (sp2 is not None and c_i > sp2)):
        return False
    # T: 최근 10일 평균 거래대금 10억 이상 (오늘 포함)
    if s.avg_val(i - 9, i + 1) < 1e9:
        return False
    # S: 최근 10일 안 고가 BB(40,2) 상향 돌파
    if not any(s.bb_h_cross[k] for k in range(i - 9, i + 1)):
        return False
    # D or E: 최근 50일 안 고가가 전일 종가 또는 당일 시가 대비 12~30%
    de = any(
        _within(s.h_prev_pct[k], 12, 30) or _within(s.h_open_pct[k], 12, 30)
        for k in range(i - 49, i + 1)
    )
    if not de:
        return False
    # F or G: 최근 50일 내내 (112<224<448) or (224<448<600)
    ea112, ea224, ea448, ea600 = s.ema[112], s.ema[224], s.ema[448], s.ema[600]
    f_ok = ea448[i - 49] is not None and all(
        ea112[k] < ea224[k] < ea448[k] for k in range(i - 49, i + 1)
    )
    if f_ok:
        return True
    g_ok = ea600[i - 49] is not None and all(
        ea224[k] < ea448[k] < ea600[k] for k in range(i - 49, i + 1)
    )
    return g_ok


def eval_ymgp224(s: StockSeries, i: int) -> bool:
    if i < 100:
        return False
    c_i = s.c[i]
    e5 = s.ema[5][i]
    e60 = s.ema[60][i]
    e112 = s.ema[112][i]
    e224 = s.ema[224][i]
    e448 = s.ema[448][i]
    bb = s.bb40[i]
    if e448 is None or e224 is None or e112 is None or e60 is None or e5 is None or bb is None:
        return False
    # A, E, F, G, H, I, J 빠른 체크
    if not (e112 < e224 < e448):
        return False
    if not (c_i > e224 and _within(c_i / e224 * 100.0, 100, 105)):
        return False
    if not (c_i < e448 and e5 > e60):
        return False
    if not _within(_pct(c_i, bb), -7, 3):
        return False
    if s.avg_val(i - 10, i) < 5e8:
        return False
    # B (최근 50일) & C (그 앞 50일) -> 최근 100일 내내 224 < 448
    ea224, ea448 = s.ema[224], s.ema[448]
    if ea448[i - 99] is None:
        return False
    if not all(ea224[k] < ea448[k] for k in range(i - 99, i + 1)):
        return False
    # D: 어제 기준 최근 50일 안 고가가 전일 종가 대비 15~30%
    return any(_within(s.h_prev_pct[k], 15, 30) for k in range(i - 50, i))


def eval_pkj(s: StockSeries, i: int) -> bool:
    if i < 40:
        return False
    c_i = s.c[i]
    e20 = s.ema[20][i]
    e20_p = s.ema[20][i - 1]
    e112 = s.ema[112][i]
    e150 = s.ema[150][i]
    e150_p = s.ema[150][i - 1]
    e224 = s.ema[224][i]
    e448 = s.ema[448][i]
    if None in (e20, e20_p, e112, e150, e150_p, e224, e448):
        return False
    # J, K, L, M, N
    if not (e224 <= e448 and c_i > e20 and e20 > e20_p and e150 > e150_p):
        return False
    if s.avg_val(i - 5, i) < 3e8:
        return False
    # G or H
    g_ok = _within(c_i / e112 * 100.0, 100, 107)
    h_ok = _within(c_i / e224 * 100.0, 95, 105)
    if not (g_ok or h_ok):
        return False
    # D: 최근 3일 안 SAR 오름세 연속 1회 이상
    sar = s.sar
    if not any(sar[k][1] and sar[k - 1][1] for k in range(i - 2, i + 1)):
        return False
    # F: 최근 10일 안 고가 BB(40,2) 상향 돌파
    if not any(s.bb_h_cross[k] for k in range(i - 9, i + 1)):
        return False
    # E: 최근 40일 안 고가가 전일 종가 대비 10~30%
    return any(_within(s.h_prev_pct[k], 10, 30) for k in range(i - 39, i + 1))


def eval_gapup(s: StockSeries, i: int) -> bool:
    if i < 2:
        return False
    yday = _pct(s.c[i - 1], s.c[i - 2])
    op = _pct(s.o[i], s.c[i - 1])
    return (yday is not None and yday >= 5.0) and (op is not None and op >= 2.0)


def eval_sjfilter(s: StockSeries, i: int) -> bool:
    """일봉 부분만 근사 (A~G; 재무·시총 J~O 제외)."""
    if i < 50:
        return False
    c_i = s.c[i]
    e5 = s.ema[5][i]
    e20 = s.ema[20][i]
    e112 = s.ema[112][i]
    e224 = s.ema[224][i]
    e500 = s.ema[500][i]
    bb = s.bb40[i]
    if None in (e5, e20, e112, e224, e500, bb):
        return False
    # C, D, E, G
    if not (e112 < e500):
        return False
    if not _within(_pct(c_i, e20), -5, 15):
        return False
    if not _within(_pct(c_i, e224), -15, 15):
        return False
    if not _within(_pct(c_i, bb), -7, 7):
        return False
    # A or B
    if not (e5 >= e112 or any(s.e5_up_e112[k] for k in range(i - 19, i + 1))):
        return False
    # F: 최근 50일 안 고가가 전일 종가 대비 15~30%
    return any(_within(s.h_prev_pct[k], 15, 30) for k in range(i - 49, i + 1))


def eval_odol(s: StockSeries, i: int) -> bool:
    """일봉 부분만 근사 (D·(E|F|G|H)·I·J·K·P; 5분봉 L·동시간순위 M·시각 O 제외)."""
    if i < 60:
        return False
    e5_arr, e15_arr = s.ema[5], s.ema[15]
    e5, e20, e60 = e5_arr[i], s.ema[20][i], s.ema[60][i]
    if None in (e5, e20, e60):
        return False
    # I: 양봉
    if not (s.o[i] <= s.c[i]):
        return False
    # J: 5 < 20 < 60 역배열
    if not (e5 < e20 < e60):
        return False
    # P: 오늘 거래량 >= 어제 80%
    if not (s.v[i] >= 0.8 * s.v[i - 1]):
        return False
    # K: 어제 기준 5일 평균 거래대금 3억 이상
    if s.avg_val(i - 5, i) < 3e8:
        return False
    # D: 어제 기준 최근 4일 내내 종가 <= 5일선
    if not all(e5_arr[k] is not None and s.c[k] <= e5_arr[k] for k in range(i - 4, i)):
        return False
    # E or F or G or H
    return (
        _cross_up(s.o, e5_arr, i)
        or _cross_up(s.c, e5_arr, i)
        or _cross_up(s.c, e15_arr, i)
        or s.o[i] > s.h[i - 1]
    )


def eval_odol2(s: StockSeries, i: int) -> bool:
    """일봉 부분만 근사 ((A|B)·C·E·F·G·J·K·M; 1·5분봉·동시간순위 제외)."""
    if i < 112:
        return False
    e5_arr, e20_arr, e60_arr = s.ema[5], s.ema[20], s.ema[60]
    e20, e60, e112 = e20_arr[i], e60_arr[i], s.ema[112][i]
    if None in (e20, e60, e112) or e60_arr[i - 1] is None or e5_arr[i - 1] is None:
        return False
    # K, M, C, F, G, J
    if not (s.o[i] <= s.c[i]):
        return False
    if not (s.v[i] >= 0.5 * s.v[i - 1]):
        return False
    if not (e60_arr[i - 1] >= e5_arr[i - 1]):
        return False
    if not (e112 >= s.c[i]):
        return False
    gp = _gap_pct(e20, e60)
    if gp is None or gp < 5.0:
        return False
    if s.avg_val(i - 4, i + 1) < 5e7:
        return False
    # A or B
    if not (_cross_up(s.c, e5_arr, i) or _cross_up(s.c, e20_arr, i)):
        return False
    # E: 최근 5일 안 5일선-20일선 데드크로스 제외
    return not any(s.e5_dn_e20[k] for k in range(i - 4, i + 1))


def eval_dayup(s: StockSeries, i: int) -> bool:
    """일봉 부분만 근사 ((A|B)·C·D·E·F·(G|H)·J; 동시간거래량 I·체결강도 K·호가 L 제외)."""
    if i < 448:
        return False
    e5 = s.ema[5][i]
    e20 = s.ema[20][i]
    e60 = s.ema[60][i]
    e112 = s.ema[112][i]
    e224 = s.ema[224][i]
    e448 = s.ema[448][i]
    if None in (e5, e20, e60, e112, e224, e448):
        return False
    # C, D, E, F
    if not (e112 < e224 < e448):
        return False
    if not _within(_gap_pct(e112, e224), 5, 20):
        return False
    if not (e20 < e60 and s.c[i] >= e5):
        return False
    # J: 오늘 거래량 >= 어제 40%
    if not (s.v[i] >= 0.4 * s.v[i - 1]):
        return False
    # G or H
    g_ok = _within(_pct(s.o[i], s.c[i - 1]), 2, 10)
    h_ok = _within(_pct(s.c[i], s.o[i]), 4, 12)
    if not (g_ok or h_ok):
        return False
    # A or B
    return s.avg_v(i - 5, i) >= 50_000 or s.avg_val(i - 5, i) >= 5e8


EVALUATORS = {
    "ymgp": eval_ymgp,
    "ymgp224": eval_ymgp224,
    "pkj": eval_pkj,
    "gapup": eval_gapup,
    "sjfilter": eval_sjfilter,
    "odol": eval_odol,
    "odol2": eval_odol2,
    "dayup": eval_dayup,
}


# ── 체결 불가 필터 & 거래 모의 ───────────────────────────────────────────────
def untradable_reason(s: StockSeries, i: int) -> str | None:
    """신호일 i, 진입일 i+1이 매수 불가(상한가·거래정지 등)인지 판정."""
    e = i + 1
    if e >= s.n:
        return "no_next_bar"
    entry = s.o[e]
    if entry is None or entry <= 0:
        return "invalid_open"
    if i >= 1 and s.c[i - 1] > 0:
        sig_chg = (s.c[i] / s.c[i - 1] - 1.0) * 100.0
        if sig_chg >= 28.0:
            return "signal_upper_limit"
    if s.c[i] > 0:
        gap_open = (entry / s.c[i] - 1.0) * 100.0
        if gap_open >= 25.0:
            return "entry_gap_upper_limit"
    if s.v[e] <= 0:
        return "entry_zero_volume"
    if (
        s.o[e] == s.h[e] == s.l[e] == s.c[e]
        and s.c[i] > 0
        and (s.c[e] / s.c[i] - 1.0) * 100.0 >= 28.0
    ):
        return "entry_locked_upper"
    return None


def net_return_pct(entry_px: float, exit_px: float) -> float:
    """왕복 비용(매수 0.015%, 매도 0.015%+세금 0.20%) 차감 후 순수익률(%)."""
    buy_cost = entry_px * (1.0 + BUY_FEE)
    sell_net = exit_px * (1.0 - SELL_COST)
    return (sell_net / buy_cost - 1.0) * 100.0


def has_data_glitch(s: StockSeries, start_idx: int, end_idx: int) -> bool:
    """KRX 일일 가격제한폭(±30%)을 넘는 ±35% 초과 급변(야후 미조정 액면분할·병합·오류 데이터) 여부."""
    for k in range(max(1, start_idx), min(s.n, end_idx + 1)):
        prev_c = s.c[k - 1]
        if prev_c <= 0:
            return True
        for px in (s.o[k], s.h[k], s.l[k], s.c[k]):
            if abs(px / prev_c - 1.0) > 0.35:
                return True
    return False


def simulate_horizon(s: StockSeries, i: int, h_days: int) -> dict | None:
    """다음 거래일 시가 진입 → h_days 거래일째 종가 청산."""
    e = i + 1
    exit_idx = e + h_days - 1
    if exit_idx >= s.n:
        return None
    if has_data_glitch(s, e, exit_idx):
        return {"glitch": True, "exit_idx": exit_idx}
    entry_px = s.o[e]
    exit_px = s.c[exit_idx]
    ret = net_return_pct(entry_px, exit_px)
    min_low = min(s.l[e : exit_idx + 1])
    max_high = max(s.h[e : exit_idx + 1])
    mae = min(0.0, (min_low / entry_px - 1.0) * 100.0)
    mfe = max(0.0, (max_high / entry_px - 1.0) * 100.0)
    return {
        "ticker": s.ticker,
        "market": s.market,
        "signal_date": s.t[i],
        "entry_date": s.t[e],
        "exit_date": s.t[exit_idx],
        "exit_idx": exit_idx,
        "ret": ret,
        "mae": mae,
        "mfe": mfe,
    }


def simulate_tpsl(
    s: StockSeries,
    i: int,
    mode: str,
    tp_pct: float | None = None,
    sl_pct: float | None = None,
    atr_sl_mult: float = 1.5,
    atr_tp_mult: float = 3.0,
    max_hold: int = 10,
) -> dict | None:
    """고정 % 또는 ATR(14) 익절·손절 모의. 동시 도달 시 보수적으로 손절 우선."""
    e = i + 1
    if e >= s.n:
        return None
    end_idx = min(s.n - 1, e + max_hold - 1)
    # 최대 보유 기간 끝까지 봉이 남아 있어야 공정 비교 (미완결 거래 제외)
    if e + max_hold - 1 >= s.n:
        return None
    if has_data_glitch(s, e, end_idx):
        return {"glitch": True, "exit_idx": end_idx}

    entry_px = s.o[e]
    r_unit = None
    if mode == "fixed":
        tp_px = entry_px * (1.0 + tp_pct / 100.0)
        sl_px = entry_px * (1.0 - sl_pct / 100.0)
    elif mode == "atr":
        a = s.atr14[i]
        if a is None or a <= 0:
            return None
        r_unit = atr_sl_mult * a
        sl_px = entry_px - r_unit
        tp_px = entry_px + atr_tp_mult * a
        if sl_px <= 0:
            return None
    else:
        raise ValueError(mode)

    exit_idx = end_idx
    exit_px = s.c[end_idx]
    reason = "timeout"
    low_so_far = entry_px
    high_so_far = entry_px

    for k in range(e, end_idx + 1):
        if k > e:
            if s.o[k] <= sl_px:
                exit_idx, exit_px, reason = k, s.o[k], "sl_gap"
                low_so_far = min(low_so_far, s.o[k])
                break
            if s.o[k] >= tp_px:
                exit_idx, exit_px, reason = k, s.o[k], "tp_gap"
                high_so_far = max(high_so_far, s.o[k])
                break
        low_so_far = min(low_so_far, s.l[k])
        high_so_far = max(high_so_far, s.h[k])
        hit_sl = s.l[k] <= sl_px
        hit_tp = s.h[k] >= tp_px
        if hit_sl and hit_tp:
            exit_idx, exit_px, reason = k, sl_px, "sl_both"
            break
        if hit_sl:
            exit_idx, exit_px, reason = k, sl_px, "sl"
            break
        if hit_tp:
            exit_idx, exit_px, reason = k, tp_px, "tp"
            break

    ret = net_return_pct(entry_px, exit_px)
    mae = min(0.0, (low_so_far / entry_px - 1.0) * 100.0)
    mfe = max(0.0, (high_so_far / entry_px - 1.0) * 100.0)
    r_mult = None
    if r_unit is not None and r_unit > 0:
        net_ps = exit_px * (1.0 - SELL_COST) - entry_px * (1.0 + BUY_FEE)
        r_mult = net_ps / r_unit

    return {
        "ticker": s.ticker,
        "market": s.market,
        "signal_date": s.t[i],
        "entry_date": s.t[e],
        "exit_date": s.t[exit_idx],
        "exit_idx": exit_idx,
        "ret": ret,
        "mae": mae,
        "mfe": mfe,
        "reason": reason,
        "r_mult": r_mult,
    }


def summarize_trades(trades: list[dict]) -> dict:
    """거래 목록 → 승률·평균수익·손익비·PF·최대하락·건수 집계."""
    n = len(trades)
    if n == 0:
        return {
            "n": 0,
            "reliable": False,
            "note": "표본 없음",
        }
    rets = [t["ret"] for t in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    win_rate = len(wins) / n * 100.0
    avg_ret = sum(rets) / n
    sr = sorted(rets)
    med_ret = sr[n // 2] if n % 2 == 1 else (sr[n // 2 - 1] + sr[n // 2]) / 2.0
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    rr = (avg_win / abs(avg_loss)) if avg_loss < 0 else (None if not wins else 999.0)
    pf = (sum(wins) / abs(sum(losses))) if sum(losses) < 0 else (None if not wins else 999.0)

    maes = [t["mae"] for t in trades]
    avg_mae = sum(maes) / n
    worst_mae = min(maes)

    # 거래 시간순 동일 비중 누적 최대 낙폭 (MDD, %)
    ordered = sorted(trades, key=lambda x: (x["entry_date"], x["exit_date"], x["ticker"]))
    eq = 1.0
    peak = 1.0
    mdd = 0.0
    for t in ordered:
        eq *= max(0.01, 1.0 + t["ret"] / 100.0)
        if eq > peak:
            peak = eq
        dd = (eq / peak - 1.0) * 100.0
        if dd < mdd:
            mdd = dd

    out = {
        "n": n,
        "reliable": n >= MIN_SAMPLE_RELIABLE,
        "tag": "" if n >= MIN_SAMPLE_RELIABLE else "참고(30건 미만)",
        "win_rate_pct": round(win_rate, 2),
        "avg_ret_pct": round(avg_ret, 3),
        "median_ret_pct": round(med_ret, 3),
        "avg_win_pct": round(avg_win, 3),
        "avg_loss_pct": round(avg_loss, 3),
        "payoff_ratio": round(rr, 2) if rr is not None else None,
        "profit_factor": round(pf, 2) if pf is not None else None,
        "avg_mae_pct": round(avg_mae, 2),
        "worst_mae_pct": round(worst_mae, 2),
        "seq_mdd_pct": round(mdd, 2),
    }
    r_vals = [t["r_mult"] for t in trades if t.get("r_mult") is not None]
    if r_vals:
        out["avg_r"] = round(sum(r_vals) / len(r_vals), 3)
    reasons = defaultdict(int)
    for t in trades:
        if "reason" in t:
            reasons[t["reason"]] += 1
    if reasons:
        out["exit_reasons"] = dict(reasons)
    return out


# ── 메인 실행 파이프라인 ─────────────────────────────────────────────────────
def build_index_map(bars: list[dict]) -> tuple[dict[str, int], list[dict]]:
    return {b["t"]: idx for idx, b in enumerate(bars)}, bars


def index_return_for_trades(
    trades: list[dict],
    idx_data: dict[str, tuple[dict[str, int], list[dict]]],
    h_days: int,
) -> dict:
    """각 거래의 (신호일, 시장)에 해당하는 지수(코스피/코스닥) 동일 기간 수익률 평균."""
    rets = []
    for t in trades:
        key = "^KS11" if t["market"] == "KOSPI" else "^KQ11"
        dmap, bars = idx_data.get(key, ({}, []))
        si = dmap.get(t["signal_date"])
        if si is None:
            continue
        e = si + 1
        ex = e + h_days - 1
        if ex >= len(bars) or bars[e]["o"] <= 0:
            continue
        rets.append((bars[ex]["c"] / bars[e]["o"] - 1.0) * 100.0)
    if not rets:
        return {"n": 0, "avg_ret_pct": None}
    return {
        "n": len(rets),
        "avg_ret_pct": round(sum(rets) / len(rets), 3),
        "win_rate_pct": round(sum(1 for r in rets if r > 0) / len(rets) * 100.0, 2),
    }


def run_random_control(
    actual_trades: list[dict],
    signal_set: set[tuple[str, str]],
    by_date_market: dict[tuple[str, str], list[tuple[StockSeries, int]]],
    sim_fn,
    repeats: int = 5,
    seed: int = 42,
) -> dict:
    """실제 거래와 같은 날짜·같은 시장에서 조건 미포착 종목을 무작위 추출해 동일 규칙 평가."""
    if not actual_trades:
        return {"n": 0, "avg_ret_pct": None}
    rng = random.Random(seed)
    ctrl_trades = []
    for _ in range(repeats):
        for tr in actual_trades:
            pool = by_date_market.get((tr["signal_date"], tr["market"]))
            if not pool:
                continue
            # 최대 8번 시도해 비신호·체결가능 종목 선택
            for _try in range(8):
                s, idx = pool[rng.randrange(len(pool))]
                if (s.ticker, tr["signal_date"]) in signal_set:
                    continue
                if untradable_reason(s, idx) is not None:
                    continue
                res = sim_fn(s, idx)
                if res is not None and not res.get("glitch"):
                    ctrl_trades.append(res)
                    break
    out = summarize_trades(ctrl_trades)
    out["repeats"] = repeats
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="조건검색 일봉 과거 시험 (4년)")
    ap.add_argument("--sample", type=int, default=400, help="표본 종목 수 (기본 400)")
    ap.add_argument("--years", type=float, default=6.5, help="수집 기간(년, 워밍업 포함, 기본 6.5)")
    ap.add_argument("--test-years", type=float, default=4.0, help="실제 시험 기간(년, 기본 4.0)")
    ap.add_argument("--delay", type=float, default=1.2, help="야후 요청 간 대기(초, 최소 1.0)")
    ap.add_argument("--seed", type=int, default=20261206, help="표본 추출 고정 시드")
    ap.add_argument("--cache-dir", default=DEFAULT_CACHE_DIR, help="일봉 캐시 폴더")
    ap.add_argument("--out", default=DEFAULT_OUT_JSON, help="결과 JSON 경로")
    ap.add_argument("--cache-only", action="store_true", help="외부 요청 없이 캐시만 사용")
    args = ap.parse_args()

    t0 = time.time()
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    os.makedirs(args.cache_dir, exist_ok=True)

    # 1) 표본 선정
    all_common = load_common_universe(STOCKS_PATH)
    sample_list, sample_meta = select_stratified_sample(all_common, args.sample, args.seed)
    print(
        f"[1/4] 표본 선정 완료: {sample_meta['selected_total']}종목 "
        f"(KOSPI {sample_meta['selected_kospi']} / KOSDAQ {sample_meta['selected_kosdaq']})",
        flush=True,
    )

    # 2) 지수 + 종목 일봉 수집 (동시 1개 순차, 요청 간 ≥1.2초)
    idx_tickers = ["^KS11", "^KQ11"]
    idx_data: dict[str, tuple[dict[str, int], list[dict]]] = {}
    net_calls = 0
    cache_hits = 0
    fetch_errors: dict[str, int] = defaultdict(int)

    for tk in idx_tickers:
        bars, used_net, err = fetch_yahoo_daily(
            tk, args.years, args.cache_dir, cache_only=args.cache_only, delay=args.delay
        )
        net_calls += int(used_net)
        cache_hits += int(not used_net and bool(bars))
        if err:
            fetch_errors[err] += 1
        if bars:
            idx_data[tk] = build_index_map(bars)

    series_list: list[StockSeries] = []
    consec_429 = 0
    for k, meta in enumerate(sample_list, 1):
        bars, used_net, err = fetch_yahoo_daily(
            meta["ticker"],
            args.years,
            args.cache_dir,
            cache_only=args.cache_only,
            delay=args.delay,
        )
        net_calls += int(used_net)
        cache_hits += int(not used_net and bool(bars))
        if err:
            fetch_errors[err] += 1
            if err == "HTTP_429":
                consec_429 += 1
                if consec_429 >= 3:
                    print("[중단] 연속 429 응답으로 수집을 중단합니다. 캐시는 유지됩니다.", flush=True)
                    break
            else:
                consec_429 = 0
        else:
            consec_429 = 0

        if len(bars) >= 120:
            series_list.append(StockSeries(meta, bars))
        if k % 50 == 0 or k == len(sample_list):
            print(
                f"  [2/4] 일봉 준비 {k}/{len(sample_list)} "
                f"(유효 {len(series_list)} · 신규요청 {net_calls} · 캐시 {cache_hits} · {time.time() - t0:.0f}초)",
                flush=True,
            )

    if not series_list:
        print("[오류] 유효한 종목 일봉 데이터가 없습니다.", file=sys.stderr)
        return 1

    # 3) 시험 기간 및 앞 70% / 뒤 30% 분할 날짜 확정
    if "^KS11" in idx_data and idx_data["^KS11"][1]:
        all_dates = [b["t"] for b in idx_data["^KS11"][1]]
    else:
        all_dates = sorted({d for s in series_list for d in s.t})

    end_date = all_dates[-1]
    end_dt = datetime.strptime(end_date, "%Y-%m-%d")
    start_dt = end_dt - timedelta(days=int(round(args.test_years * 365.25)))
    test_start_date = start_dt.strftime("%Y-%m-%d")
    test_dates = [d for d in all_dates if test_start_date <= d <= end_date]
    split_idx = int(len(test_dates) * 0.70)
    split_date = test_dates[split_idx]
    front_end_date = test_dates[split_idx - 1]

    print(
        f"[3/4] 시험 기간 확정: {test_dates[0]} ~ {end_date} ({len(test_dates)}거래일)\n"
        f"      앞 70%: {test_dates[0]} ~ {front_end_date} ({split_idx}거래일)\n"
        f"      뒤 30%: {split_date} ~ {end_date} ({len(test_dates) - split_idx}거래일)",
        flush=True,
    )

    # 날짜·시장별 종목 인덱스 (무작위 대조군용)
    by_date_market: dict[tuple[str, str], list[tuple[StockSeries, int]]] = defaultdict(list)
    for s in series_list:
        for i, d in enumerate(s.t):
            if test_dates[0] <= d <= end_date:
                by_date_market[(d, s.market)].append((s, i))

    # 4) 프리셋별 신호 탐지 및 모의 평가
    results: dict[str, dict] = {}
    rule_defs = {
        "h1": ("horizon", lambda s, i: simulate_horizon(s, i, 1)),
        "h3": ("horizon", lambda s, i: simulate_horizon(s, i, 3)),
        "h5": ("horizon", lambda s, i: simulate_horizon(s, i, 5)),
        "h10": ("horizon", lambda s, i: simulate_horizon(s, i, 10)),
        "fixed_short": (
            "tpsl",
            lambda s, i: simulate_tpsl(s, i, "fixed", tp_pct=5.0, sl_pct=3.0, max_hold=5),
        ),
        "fixed_swing": (
            "tpsl",
            lambda s, i: simulate_tpsl(s, i, "fixed", tp_pct=10.0, sl_pct=5.0, max_hold=10),
        ),
        "atr_2to1": (
            "tpsl",
            lambda s, i: simulate_tpsl(
                s, i, "atr", atr_sl_mult=1.5, atr_tp_mult=3.0, max_hold=10
            ),
        ),
    }

    for pm in PRESET_META:
        pid = pm["id"]
        fn = EVALUATORS[pid]

        raw_signals = {"front70": 0, "back30": 0}
        excluded = {"front70": defaultdict(int), "back30": defaultdict(int)}
        dup_skipped = {rk: {"front70": 0, "back30": 0} for rk in rule_defs}
        glitch_skipped = {rk: {"front70": 0, "back30": 0} for rk in rule_defs}
        trades_by_rule = {rk: {"front70": [], "back30": []} for rk in rule_defs}
        signal_set: set[tuple[str, str]] = set()

        for s in series_list:
            last_exit = {rk: -1 for rk in rule_defs}
            for i, d in enumerate(s.t):
                if d < test_dates[0] or d > end_date:
                    continue
                if not fn(s, i):
                    continue
                bucket = "front70" if d < split_date else "back30"
                raw_signals[bucket] += 1
                signal_set.add((s.ticker, d))

                untr = untradable_reason(s, i)
                if untr is not None:
                    excluded[bucket][untr] += 1
                    continue

                entry_idx = i + 1
                for rk, (_kind, sim_fn) in rule_defs.items():
                    if entry_idx <= last_exit[rk]:
                        dup_skipped[rk][bucket] += 1
                        continue
                    tr = sim_fn(s, i)
                    if tr is None:
                        continue
                    if tr.get("glitch"):
                        glitch_skipped[rk][bucket] += 1
                        continue
                    last_exit[rk] = tr["exit_idx"]
                    trades_by_rule[rk][bucket].append(tr)

        preset_out = {
            **pm,
            "raw_signals": raw_signals,
            "excluded_untradable": {
                "front70": dict(excluded["front70"]),
                "back30": dict(excluded["back30"]),
            },
            "periods": {},
        }

        for bucket in ("front70", "back30"):
            p_res = {}
            for rk, (_kind, sim_fn) in rule_defs.items():
                trs = trades_by_rule[rk][bucket]
                summary = summarize_trades(trs)
                summary["dup_skipped"] = dup_skipped[rk][bucket]
                summary["glitch_skipped"] = glitch_skipped[rk][bucket]
                # 시장별(코스피/코스닥) 보조 집계
                summary["by_market"] = {
                    "KOSPI": summarize_trades([t for t in trs if t["market"] == "KOSPI"]),
                    "KOSDAQ": summarize_trades([t for t in trs if t["market"] == "KOSDAQ"]),
                }
                # 무작위 대조군
                summary["random_control"] = run_random_control(
                    trs,
                    signal_set,
                    by_date_market,
                    sim_fn,
                    repeats=5,
                    seed=args.seed + (zlib.crc32(f"{pid}:{bucket}:{rk}".encode()) % 100000),
                )
                # 지수 벤치마크 (보유 기간 규칙)
                if rk.startswith("h"):
                    h_days = int(rk[1:])
                    summary["index_benchmark"] = index_return_for_trades(trs, idx_data, h_days)
                p_res[rk] = summary
            preset_out["periods"][bucket] = p_res

        results[pid] = preset_out
        f5 = preset_out["periods"]["front70"]["h5"]
        b5 = preset_out["periods"]["back30"]["h5"]
        print(
            f"  [4/4] {pid:<9} ({pm['mode']:<12}) | "
            f"앞70 5일: n={f5['n']:>4} 승률={f5.get('win_rate_pct','-'):>5}% 평균={f5.get('avg_ret_pct','-'):>6}% | "
            f"뒤30 5일: n={b5['n']:>4} 승률={b5.get('win_rate_pct','-'):>5}% 평균={b5.get('avg_ret_pct','-'):>6}%",
            flush=True,
        )

    # 최종 JSON 저장
    payload = {
        "generated_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "elapsed_sec": round(time.time() - t0, 1),
        "assumptions": {
            "entry": "신호 다음 거래일 시가",
            "buy_fee_pct": BUY_FEE * 100,
            "sell_cost_pct": SELL_COST * 100,
            "round_trip_cost_pct": round((BUY_FEE + SELL_COST) * 100, 3),
            "untradable_filter": "신호일 종가 +28% 이상, 진입일 시가 +25% 이상 갭, 거래량 0, 점상한가 제외",
            "data_glitch_filter": "보유 구간 내 전일 종가 대비 ±35% 초과 급변(KRX ±30% 한도 초과 — 야후 미조정 액면분할·병합·오류) 거래 제외",
            "duplicate_policy": "보유 중 같은 종목·같은 프리셋 재진입 금지",
            "survivorship_bias_warning": "현재 상장 보통주(data/kr_stocks.json)만 대상으로 해 상장폐지 종목이 빠져 낙관적 편향 존재",
            "multiple_testing_warning": "프리셋 8종 × 기간 4종 × 청산 3종을 동시 비교하므로 일부 호성적은 우연일 수 있음",
            "min_reliable_n": MIN_SAMPLE_RELIABLE,
        },
        "sample": {
            **sample_meta,
            "valid_loaded_total": len(series_list),
            "valid_loaded_kospi": sum(1 for s in series_list if s.market == "KOSPI"),
            "valid_loaded_kosdaq": sum(1 for s in series_list if s.market == "KOSDAQ"),
            "network_requests": net_calls,
            "cache_hits": cache_hits,
            "fetch_errors": dict(fetch_errors),
        },
        "period": {
            "fetch_years": args.years,
            "test_years": args.test_years,
            "test_start": test_dates[0],
            "test_end": end_date,
            "total_trading_days": len(test_dates),
            "front70_start": test_dates[0],
            "front70_end": front_end_date,
            "front70_days": split_idx,
            "back30_start": split_date,
            "back30_end": end_date,
            "back30_days": len(test_dates) - split_idx,
        },
        "excluded_presets": EXCLUDED_PRESETS,
        "presets": results,
    }

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"\n완료! 결과 저장: {args.out} (총 {time.time() - t0:.1f}초)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
