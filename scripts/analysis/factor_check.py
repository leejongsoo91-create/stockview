#!/usr/bin/env python3
"""신호 재료 '점수 순위' 독립 시험 스크립트 (scripts/analysis/factor_check.py)

목적:
  - logs/analysis/task-02-factors.md 명세에 따라 국내 보통주 전체(logs/bt_cache_kr/)로
    15가지 신호 재료(연속 10종 + 0/1 5종)의 10거래일 초과 수익을 독립 계산한다.
  - 파이썬 표준 라이브러리만 사용(외부 요청 없음).

실행:
  .venv/bin/python scripts/analysis/factor_check.py
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_CACHE_DIR = os.path.join(ROOT, "logs", "bt_cache_kr")
DEFAULT_OUT_TXT = os.path.join(ROOT, "logs", "analysis", "factor_check.txt")
KST = ZoneInfo("Asia/Seoul")

WARMUP_DAYS = 260
STEP_DAYS = 10
HOLD_DAYS = 10
MIN_AVG_VAL = 1_000_000_000.0  # 20일 평균 거래대금 10억 원 이상
MAX_ABS_RET = 2.0              # |수익| > 200% 제외
COST_TOTAL = 0.0043            # 수수료·세금 0.23% + 미끄러짐 0.20% = 0.43%
MIN_BINARY_HITS = 3            # 0/1 재료는 해당 3종목 이상인 날만

# (키, 표시 이름, 종류: "cont" | "bin")
FACTOR_SPECS = [
    ("short_rev",   "단기 반전",                 "cont"),
    ("mid_mom",     "중기 모멘텀",               "cont"),
    ("near_52h",    "52주 고가 근접",            "cont"),
    ("low_52pos",   "52주 위치 낮음",            "cont"),
    ("low_vol",     "저변동성",                  "cont"),
    ("vol_ratio",   "거래량 배수",               "cont"),
    ("low_rsi",     "RSI 낮음",                  "cont"),
    ("dist_ma200",  "200일선 위 거리",           "cont"),
    ("rel_str",     "상대 강도",                 "cont"),
    ("narrow_bb",   "볼린저 폭 좁음",            "cont"),
    ("tech_buy10",  "#기술적 매수 신호 10일 안", "bin"),
    ("bull_div10",  "#상승 다이버전스 확정 10일 안", "bin"),
    ("wk_above13",  "#주봉 13주선 위",           "bin"),
    ("ma50_gt_200", "#50일선 > 200일선",         "bin"),
    ("vol2_bull",   "#거래량 2배 + 양봉",        "bin"),
]


# ── 지표 계산 (미래 정보 없음, 100% 인과적) ──────────────────────────────────
def calc_ema_sma_seed(arr: list[float | None], period: int) -> list[float | None]:
    """첫 유효 구간 period개의 단순평균으로 시드하는 EMA (decisions/003 기준)."""
    n = len(arr)
    out: list[float | None] = [None] * n
    start = next((i for i, v in enumerate(arr) if v is not None), None)
    if start is None or start + period - 1 >= n:
        return out
    first_slice = arr[start : start + period]
    if any(v is None for v in first_slice):
        return out
    k = 2.0 / (period + 1)
    e = sum(first_slice) / period
    out[start + period - 1] = e
    for i in range(start + period, n):
        v = arr[i]
        if v is None:
            continue
        e = v * k + e * (1.0 - k)
        out[i] = e
    return out


def calc_sma(arr: list[float | None], period: int) -> list[float | None]:
    n = len(arr)
    out: list[float | None] = [None] * n
    s = 0.0
    none_cnt = 0
    for i, v in enumerate(arr):
        if v is None:
            none_cnt += 1
        else:
            s += v
        if i >= period:
            old = arr[i - period]
            if old is None:
                none_cnt -= 1
            else:
                s -= old
        if i + 1 >= period and none_cnt == 0:
            out[i] = s / period
    return out


def calc_rsi_wilder(closes: list[float], period: int = 14) -> list[float | None]:
    n = len(closes)
    out: list[float | None] = [None] * n
    if n < period + 1:
        return out
    ag = al = 0.0
    for i in range(1, period + 1):
        d = closes[i] - closes[i - 1]
        if d > 0:
            ag += d
        else:
            al += -d
    ag /= period
    al /= period
    out[period] = 100.0 if al == 0.0 else 100.0 - 100.0 / (1.0 + ag / al)
    for i in range(period + 1, n):
        d = closes[i] - closes[i - 1]
        g = d if d > 0 else 0.0
        l = -d if d < 0 else 0.0
        ag = (ag * (period - 1) + g) / period
        al = (al * (period - 1) + l) / period
        out[i] = 100.0 if al == 0.0 else 100.0 - 100.0 / (1.0 + ag / al)
    return out


def calc_sto(highs: list[float], lows: list[float], closes: list[float], period: int = 14, smooth_d: int = 3):
    n = len(closes)
    raw_k: list[float | None] = [None] * n
    for i in range(period - 1, n):
        hi = max(highs[i - period + 1 : i + 1])
        lo = min(lows[i - period + 1 : i + 1])
        raw_k[i] = 50.0 if hi == lo else (closes[i] - lo) / (hi - lo) * 100.0
    return raw_k, calc_sma(raw_k, smooth_d)


def calc_bb_pctb(closes: list[float], period: int = 20, mult: float = 2.0) -> list[float | None]:
    n = len(closes)
    out: list[float | None] = [None] * n
    for i in range(period - 1, n):
        sl = closes[i - period + 1 : i + 1]
        m = sum(sl) / period
        std = (sum((x - m) ** 2 for x in sl) / period) ** 0.5
        bw = 2.0 * mult * std
        out[i] = (closes[i] - (m - mult * std)) / bw if bw > 0 else 0.5
    return out


def calc_causal_weekly_trend(dates: list[str], closes: list[float], ma_period: int = 13) -> list[int]:
    """인과적 주봉 13주선 추세: 각 거래일 i에서 '완료된 직전 12주 종가 + 오늘 종가'의 평균과 오늘 종가 비교.
    반환: +1(위), -1(아래/같음), 0(13주 미만 준비 부족)."""
    n = len(closes)
    out = [0] * n
    completed: list[float] = []
    cur_week: str | None = None
    prev_close: float | None = None

    for i in range(n):
        dt = datetime.strptime(dates[i], "%Y-%m-%d")
        mon = (dt - timedelta(days=dt.weekday())).strftime("%Y-%m-%d")
        if cur_week is not None and mon != cur_week:
            completed.append(prev_close)
        cur_week = mon
        prev_close = closes[i]

        if len(completed) >= ma_period - 1:
            wma = (sum(completed[-(ma_period - 1) :]) + closes[i]) / ma_period
            out[i] = 1 if closes[i] > wma else -1
    return out


def calc_causal_rsi_divergence(
    closes: list[float],
    rsi: list[float | None],
    order: int = 5,
    min_gap: int = 5,
    max_gap: int = 60,
) -> tuple[list[int], list[bool]]:
    """확정일(두 번째 저점/고점 + order봉)에만 기록되는 인과적 RSI 다이버전스.
    반환: (div[-1/0/+1], bull_confirmed[bool])."""
    n = len(closes)
    div = [0] * n
    bull = [False] * n
    lows: list[int] = []
    highs: list[int] = []

    for p in range(order, n - order):
        if rsi[p] is None:
            continue
        cp = closes[p]
        is_low = True
        is_high = True
        for j in range(p - order, p + order + 1):
            if j == p:
                continue
            cj = closes[j]
            if cj < cp:
                is_low = False
            if cj > cp:
                is_high = False
            if not is_low and not is_high:
                break
        if is_low:
            lows.append(p)
        if is_high:
            highs.append(p)

    for k in range(1, len(lows)):
        i1, i2 = lows[k - 1], lows[k]
        if not (min_gap <= i2 - i1 <= max_gap):
            continue
        if closes[i2] < closes[i1] and rsi[i2] > rsi[i1]:
            c_idx = i2 + order
            if c_idx < n:
                div[c_idx] = 1
                bull[c_idx] = True

    for k in range(1, len(highs)):
        i1, i2 = highs[k - 1], highs[k]
        if not (min_gap <= i2 - i1 <= max_gap):
            continue
        if closes[i2] > closes[i1] and rsi[i2] < rsi[i1]:
            c_idx = i2 + order
            if c_idx < n:
                div[c_idx] = -1

    return div, bull


def calc_tech_buy_series(
    dates: list[str],
    highs: list[float],
    lows: list[float],
    closes: list[float],
    rsi: list[float | None],
    wtrend: list[int],
    div: list[int],
) -> list[bool]:
    """decisions/003 매수 신호(final >= 2), 주봉·다이버전스 미래 정보 제거 버전."""
    n = len(closes)
    out = [False] * n
    if n < 60:
        return out

    # 1) MACD(12,26,9) 상태머신
    e12 = calc_ema_sma_seed(closes, 12)
    e26 = calc_ema_sma_seed(closes, 26)
    macd = [a - b if a is not None and b is not None else None for a, b in zip(e12, e26)]
    msig = calc_ema_sma_seed(macd, 9)

    sig = [0] * n
    state = 0
    for i in range(1, n):
        m0, m1, s0, s1 = macd[i - 1], macd[i], msig[i - 1], msig[i]
        if m0 is not None and m1 is not None and s0 is not None and s1 is not None:
            if m0 <= s0 and m1 > s1:
                state = 1
            elif m0 >= s0 and m1 < s1:
                state = -1 if m1 < 0 else 0
        sig[i] += state

    # 2) RSI(14) 상태머신
    state = 0
    for i in range(1, n):
        r0, r1 = rsi[i - 1], rsi[i]
        if r0 is not None and r1 is not None:
            if r0 < 30.0 and r1 >= 30.0:
                state = 1
            elif r0 >= 30.0 and r1 < 30.0:
                state = -1
            elif r0 > 70.0 and r1 <= 70.0:
                state = -1
            elif r0 <= 70.0 and r1 > 70.0:
                state = 1
        sig[i] += state

    # 3) STO(14,3) 상태머신
    sk, sd = calc_sto(highs, lows, closes, 14, 3)
    state = 0
    for i in range(1, n):
        k0, k1, d0, d1 = sk[i - 1], sk[i], sd[i - 1], sd[i]
        if k0 is not None and k1 is not None and d0 is not None and d1 is not None:
            if k0 <= d0 and k1 > d1 and k0 <= 30.0:
                state = 1
            if k0 >= d0 and k1 < d1 and k0 >= 70.0:
                state = -1
        sig[i] += state

    # 4) 합산 + 인과 주봉 13주선 필터 + BB %B < 0.35 필터 (MA50 필터 없음, 11-28 기준)
    pb = calc_bb_pctb(closes, 20, 2.0)
    for i in range(59, n):
        score = sig[i] + div[i]
        if wtrend[i] == 1 and score < 0:
            score = 0
        elif wtrend[i] == -1 and score > 0:
            score = 0
        if score >= 2 and pb[i] is not None and pb[i] >= 0.35:
            score = 0
        if score >= 2:
            out[i] = True
    return out


# ── 데이터 로딩 및 날짜별 재료 수집 ──────────────────────────────────────────
def load_gz_bars(path: str) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def build_index_ret60(bars: list[dict]) -> dict[str, float]:
    """지수 날짜 -> 최근 60거래일 수익률 배수(idx[t]/idx[t-60])."""
    out: dict[str, float] = {}
    for i in range(60, len(bars)):
        c0 = bars[i - 60]["c"]
        c1 = bars[i]["c"]
        if c0 and c0 > 0 and c1 and c1 > 0:
            out[bars[i]["t"]] = c1 / c0
    return out


def process_stock(
    code: str,
    market: str,
    bars: list[dict],
    test_specs: list[tuple[str, str, str]],  # [(sig_date, buy_date, sell_date), ...]
    idx_ratio60: dict[str, float],
    day_obs: dict[str, list[tuple[str, float, dict[str, float | int | None]]]],
    stats: dict[str, int],
) -> None:
    n = len(bars)
    if n < 30:
        return

    dates = [b["t"] for b in bars]
    opens = [float(b["o"]) for b in bars]
    highs = [float(b["h"]) for b in bars]
    lows = [float(b["l"]) for b in bars]
    closes = [float(b["c"]) for b in bars]
    vols = [float(b["v"]) for b in bars]
    d2i = {d: idx for idx, d in enumerate(dates)}

    # 이 종목이 실제로 거래대금/수익 조건을 통과하는 시험 날짜만 먼저 선별
    eligible: list[tuple[str, int, float]] = []
    for sig_d, buy_d, sell_d in test_specs:
        si = d2i.get(sig_d)
        if si is None or si < 19:
            continue
        # 20일 평균 거래대금(종가×거래량) >= 10억 원
        avg_val = sum(closes[k] * vols[k] for k in range(si - 19, si + 1)) / 20.0
        if avg_val < MIN_AVG_VAL:
            continue
        bi = d2i.get(buy_d)
        ei = d2i.get(sell_d)
        if bi is None or ei is None:
            stats["skip_missing_buy_sell"] += 1
            continue
        bo = opens[bi]
        ec = closes[ei]
        if bo <= 0 or ec <= 0:
            stats["skip_invalid_px"] += 1
            continue
        if vols[bi] <= 0:
            stats["skip_halt_buy_day"] += 1
            continue
        ret = ec / bo - 1.0
        if abs(ret) > MAX_ABS_RET:
            stats["skip_outlier_ret"] += 1
            continue
        eligible.append((sig_d, si, ret))

    if not eligible:
        return

    # 이 종목이 1개 이상 시험 날짜를 통과했을 때만 전체 시계열 지표 계산
    rsi = calc_rsi_wilder(closes, 14)
    wtrend = calc_causal_weekly_trend(dates, closes, 13)
    div, bull_div = calc_causal_rsi_divergence(closes, rsi, 5, 5, 60)
    tech_buy = calc_tech_buy_series(dates, highs, lows, closes, rsi, wtrend, div)

    for sig_d, i, ret in eligible:
        ci = closes[i]
        oi = opens[i]
        vi = vols[i]
        fvals: dict[str, float | int | None] = {}

        # 1) 단기 반전: -(c[t]/c[t-5] - 1)
        fvals["short_rev"] = -(ci / closes[i - 5] - 1.0) if i >= 5 and closes[i - 5] > 0 else None

        # 2) 중기 모멘텀: c[t-21]/c[t-252] - 1
        fvals["mid_mom"] = (
            closes[i - 21] / closes[i - 252] - 1.0
            if i >= 252 and closes[i - 252] > 0
            else None
        )

        # 3) 52주 고가 근접 & 4) 52주 위치 낮음
        if i >= 251:
            hi252 = max(highs[i - 251 : i + 1])
            lo252 = min(lows[i - 251 : i + 1])
            fvals["near_52h"] = (ci / hi252) if hi252 > 0 else None
            fvals["low_52pos"] = -((ci - lo252) / (hi252 - lo252)) if hi252 > lo252 else None
        else:
            fvals["near_52h"] = None
            fvals["low_52pos"] = None

        # 5) 저변동성: -(최근 60일 일간 수익률 표준편차)
        if i >= 60:
            rets60 = [
                closes[k] / closes[k - 1] - 1.0
                for k in range(i - 59, i + 1)
                if closes[k - 1] > 0
            ]
            if len(rets60) == 60:
                m60 = sum(rets60) / 60.0
                sd60 = (sum((x - m60) ** 2 for x in rets60) / 60.0) ** 0.5
                fvals["low_vol"] = -sd60
            else:
                fvals["low_vol"] = None
        else:
            fvals["low_vol"] = None

        # 6) 거래량 배수: v[t] / (t-20 ~ t-1 평균 거래량)
        if i >= 20:
            avg_v20 = sum(vols[i - 20 : i]) / 20.0
            fvals["vol_ratio"] = (vi / avg_v20) if avg_v20 > 0 else None
            # 15) #거래량 2배 + 양봉
            fvals["vol2_bull"] = (1 if (avg_v20 > 0 and vi >= 2.0 * avg_v20 and ci > oi) else 0) if avg_v20 > 0 else None
        else:
            fvals["vol_ratio"] = None
            fvals["vol2_bull"] = None

        # 7) RSI 낮음: -RSI(14, 와일더)
        fvals["low_rsi"] = -rsi[i] if rsi[i] is not None else None

        # 8) 200일선 위 거리 & 14) #50일선 > 200일선
        if i >= 199:
            ma200 = sum(closes[i - 199 : i + 1]) / 200.0
            ma50 = sum(closes[i - 49 : i + 1]) / 50.0
            fvals["dist_ma200"] = (ci / ma200 - 1.0) if ma200 > 0 else None
            fvals["ma50_gt_200"] = 1 if ma50 > ma200 else 0
        else:
            fvals["dist_ma200"] = None
            fvals["ma50_gt_200"] = None

        # 9) 상대 강도: c[t]/c[t-60] - 지수[t]/지수[t-60]
        idx_r = idx_ratio60.get(sig_d)
        if i >= 60 and closes[i - 60] > 0 and idx_r is not None:
            fvals["rel_str"] = (ci / closes[i - 60]) - idx_r
        else:
            fvals["rel_str"] = None

        # 10) 볼린저 폭 좁음: -(4 * 20일 표준편차 / 20일 평균)
        if i >= 19:
            sl20 = closes[i - 19 : i + 1]
            m20 = sum(sl20) / 20.0
            if m20 > 0:
                sd20 = (sum((x - m20) ** 2 for x in sl20) / 20.0) ** 0.5
                fvals["narrow_bb"] = -(4.0 * sd20 / m20)
            else:
                fvals["narrow_bb"] = None
        else:
            fvals["narrow_bb"] = None

        # 11) #기술적 매수 신호 10일 안 (i >= 59, 오늘 포함 최근 10봉)
        if i >= 59:
            fvals["tech_buy10"] = 1 if any(tech_buy[k] for k in range(max(0, i - 9), i + 1)) else 0
        else:
            fvals["tech_buy10"] = None

        # 12) #상승 다이버전스 확정 10일 안 (오늘 포함 최근 10봉)
        if i >= 24:  # RSI 14 + order 5 + min_gap 5
            fvals["bull_div10"] = 1 if any(bull_div[k] for k in range(max(0, i - 9), i + 1)) else 0
        else:
            fvals["bull_div10"] = None

        # 13) #주봉 13주선 위 (wtrend == 0이면 13주 미만으로 제외)
        fvals["wk_above13"] = (1 if wtrend[i] == 1 else 0) if wtrend[i] != 0 else None

        day_obs[sig_d].append((code, ret, fvals))


# ── 통계 집계 ────────────────────────────────────────────────────────────────
def mean_and_t(xs: list[float]) -> tuple[float | None, float | None]:
    n = len(xs)
    if n == 0:
        return None, None
    m = sum(xs) / n
    if n < 2:
        return m, None
    var = sum((x - m) ** 2 for x in xs) / (n - 1)
    sd = math.sqrt(var)
    t = (m / (sd / math.sqrt(n))) if sd > 0 else 0.0
    return m, t


def evaluate_factors(
    test_dates: list[str],
    day_obs: dict[str, list[tuple[str, float, dict[str, float | int | None]]]],
) -> tuple[list[dict], dict]:
    # 각 날짜의 전체 평균 수익률 계산
    day_mkt_mean: dict[str, float] = {}
    day_counts: list[int] = []
    for d in test_dates:
        rows = day_obs.get(d, [])
        if not rows:
            continue
        day_mkt_mean[d] = sum(r[1] for r in rows) / len(rows)
        day_counts.append(len(rows))

    valid_dates = [d for d in test_dates if d in day_mkt_mean]
    meta_summary = {
        "n_test_dates": len(valid_dates),
        "first_date": valid_dates[0] if valid_dates else None,
        "last_date": valid_dates[-1] if valid_dates else None,
        "avg_stocks_per_date": (sum(day_counts) / len(day_counts)) if day_counts else 0.0,
        "min_stocks_per_date": min(day_counts) if day_counts else 0,
        "max_stocks_per_date": max(day_counts) if day_counts else 0,
    }

    rows_out: list[dict] = []
    for key, label, kind in FACTOR_SPECS:
        top_by_date: list[tuple[str, float]] = []
        bot_by_date: list[tuple[str, float]] = []
        ls_by_date: list[float] = []
        n_used_per_date: list[int] = []
        n_top_per_date: list[int] = []

        for d in valid_dates:
            mkt = day_mkt_mean[d]
            obs = day_obs[d]
            valid = [(code, ret - mkt, fvals[key]) for code, ret, fvals in obs if fvals.get(key) is not None]
            if not valid:
                continue

            if kind == "cont":
                m = len(valid)
                if m < 10:
                    continue
                # 값 오름차순 정렬 (동점은 코드순으로 결정론적 정렬)
                valid.sort(key=lambda x: (x[2], x[0]))
                k = max(1, int(m * 0.10))
                bot_ex = sum(x[1] for x in valid[:k]) / k
                top_ex = sum(x[1] for x in valid[-k:]) / k
                top_by_date.append((d, top_ex))
                bot_by_date.append((d, bot_ex))
                ls_by_date.append(top_ex - bot_ex)
                n_used_per_date.append(m)
                n_top_per_date.append(k)
            else:
                hits = [x[1] for x in valid if x[2] == 1]
                non_hits = [x[1] for x in valid if x[2] == 0]
                if len(hits) < MIN_BINARY_HITS:
                    continue
                hit_ex = sum(hits) / len(hits)
                top_by_date.append((d, hit_ex))
                if non_hits:
                    nh_ex = sum(non_hits) / len(non_hits)
                    bot_by_date.append((d, nh_ex))
                    ls_by_date.append(hit_ex - nh_ex)
                n_used_per_date.append(len(valid))
                n_top_per_date.append(len(hits))

        top_vals = [x[1] for x in top_by_date]
        bot_vals = [x[1] for x in bot_by_date]
        top_m, top_t = mean_and_t(top_vals)
        bot_m, _ = mean_and_t(bot_vals)
        ls_m, ls_t = mean_and_t(ls_by_date)

        # 해마다 따로: 상위 10%(또는 0/1 해당) 초과 평균이 +인 해의 수
        by_year: dict[str, list[float]] = defaultdict(list)
        for d, val in top_by_date:
            by_year[d[:4]].append(val)
        good_years = sum(1 for ys in by_year.values() if (sum(ys) / len(ys)) > 0)
        total_years = len(by_year)
        year_means = {yr: round((sum(ys) / len(ys)) * 100.0, 2) for yr, ys in sorted(by_year.items())}

        rows_out.append({
            "key": key,
            "label": label,
            "kind": kind,
            "n_dates": len(top_by_date),
            "avg_valid_n": (sum(n_used_per_date) / len(n_used_per_date)) if n_used_per_date else 0.0,
            "avg_top_n": (sum(n_top_per_date) / len(n_top_per_date)) if n_top_per_date else 0.0,
            "top_excess": top_m,
            "top_t": top_t,
            "bot_excess": bot_m,
            "ls_spread": ls_m,
            "ls_t": ls_t,
            "after_cost_top": (top_m - COST_TOTAL) if top_m is not None else None,
            "good_years": good_years,
            "total_years": total_years,
            "year_means_pct": year_means,
        })

    return rows_out, meta_summary


def format_report(
    rows: list[dict],
    meta: dict,
    loaded_stocks: int,
    total_universe: int,
    stats: dict[str, int],
    elapsed: float,
) -> str:
    lines: list[str] = []
    lines.append("# 신호 재료 '점수 순위' 독립 시험 결과 (logs/analysis/factor_check.txt)")
    lines.append(f"- 생성 시각: {datetime.now(KST).strftime('%Y-%m-%d %H:%M:%S KST')} (소요 {elapsed:.1f}초)")
    lines.append(f"- 데이터: logs/bt_cache_kr/ (보통주 {loaded_stocks}/{total_universe}종목 로드)")
    lines.append(
        f"- 시험 날짜: {meta['n_test_dates']}개 "
        f"({meta['first_date']} ~ {meta['last_date']}, 처음 {WARMUP_DAYS}거래일 준비 후 {STEP_DAYS}거래일 간격 비중복)"
    )
    lines.append(
        f"- 날짜당 조건 통과 종목 수(20일 평균 거래대금 ≥ 10억): "
        f"평균 {meta['avg_stocks_per_date']:.1f}종목 (최소 {meta['min_stocks_per_date']} ~ 최대 {meta['max_stocks_per_date']})"
    )
    lines.append(
        f"- 제외 건수: 매수·매도일 결측 {stats['skip_missing_buy_sell']}건, "
        f"매수일 거래량 0(거래정지) {stats['skip_halt_buy_day']}건, "
        f"가격 오류 {stats['skip_invalid_px']}건, |수익|>200% {stats['skip_outlier_ret']}건"
    )
    lines.append("")

    def fpct(v: float | None) -> str:
        return f"{v * 100:+6.2f}%" if v is not None else "    -  "

    def ft(v: float | None) -> str:
        return f"{v:+5.2f}" if v is not None else "  -  "

    header = (
        f"{'재료':<24} | {'상위10%초과':>10} | {'t':>6} | {'하위10%초과':>10} | "
        f"{'위-아래':>8} | {'비용뒤상위':>9} | {'좋은해':>6} | {'날짜수':>5} | {'평균종목(상위)':>14}"
    )
    lines.append(header)
    lines.append("-" * len(header))

    for r in rows:
        gy = f"{r['good_years']}/{r['total_years']}" if r["total_years"] else "-"
        cnt_s = f"{r['avg_valid_n']:5.0f} ({r['avg_top_n']:4.1f})"
        if r["kind"] == "cont":
            bot_s = fpct(r["bot_excess"])
            ls_s = fpct(r["ls_spread"])
        else:
            # 0/1 재료는 '하위10%' 대신 미해당 종목 초과를 참고 표시(위-아래 = 해당-미해당)
            bot_s = fpct(r["bot_excess"])
            ls_s = fpct(r["ls_spread"])
        lines.append(
            f"{r['label']:<24} | {fpct(r['top_excess']):>10} | {ft(r['top_t']):>6} | "
            f"{bot_s:>10} | {ls_s:>8} | {fpct(r['after_cost_top']):>9} | "
            f"{gy:>6} | {r['n_dates']:>5} | {cnt_s:>14}"
        )

    lines.append("")
    lines.append("※ 0/1 재료(# 표시): '상위10%초과' = 해당 종목 평균 − 전체 평균(해당 3종목 이상인 날만), "
                 "'하위10%초과' = 미해당 종목 평균 − 전체 평균, '위-아래' = 해당 − 미해당.")
    lines.append("※ 비용 뒤 상위 = 상위 초과 − 0.43% (수수료·세금 0.23% + 미끄러짐 0.20%).")
    lines.append("※ t값: 날짜별 상위 초과 수익(날짜 1개 = 1건)의 0 대비 단표본 t값.")
    lines.append("")
    lines.append("## 연도별 상위 초과 평균 (%)")
    for r in rows:
        ym = "  ".join(f"{yr}:{v:+.2f}%" for yr, v in r["year_means_pct"].items())
        lines.append(f"- {r['label']:<24}: {ym}")

    lines.append("")
    lines.append("## 계산하면서 정한 세부 선택 목록")
    lines.append("1. 시험 날짜 달력: IDX_KOSPI.json.gz 거래일 기준. 인덱스 260부터 10거래일 간격(마지막 idx+10 < 전체 길이).")
    lines.append("2. 매수·매도일 정렬: 시장 달력의 [idx+1] 시가 매수 → [idx+10] 종가 매도. 해당 날짜 봉이 없거나 매수일 거래량이 0(거래정지)이면 제외.")
    lines.append("3. 초과 수익 기준 전체 평균: 각 날짜에서 20일 평균 거래대금 10억 원 이상 및 유효 수익(|수익|≤200%)을 통과한 전체 종목 평균을 사용(특정 재료 결측 종목도 전체 평균에 포함).")
    lines.append("4. 상위/하위 10% 절사: 값 오름차순(동점 시 종목코드순) 정렬 후 k = max(1, int(m * 0.10))개 사용(최소 10종목 이상인 날만).")
    lines.append("5. 52주 고가·저가: 최근 252거래일(오늘 포함 i-251..i)의 고가(h) 최고값·저가(l) 최저값 사용(고가=저가이면 52주 위치 제외).")
    lines.append("6. 저변동성·볼린저 폭 표준편차: 모표준편차(/N) 사용 (순위 기반이므로 표본표준편차 /(N-1)과 순위 100% 동일).")
    lines.append("7. 거래량 배수 및 #거래량 2배 + 양봉: 오늘 제외 직전 20거래일(t-20..t-1) 평균 거래량 기준(평균 0이면 제외).")
    lines.append("8. 상대 강도: 종목(c[t]/c[t-60]) − 소속 시장 지수(KOSPI/KOSDAQ, idx[t]/idx[t-60]).")
    lines.append("9. #주봉 13주선 위: 월요일 시작 주간 기준, 완료된 직전 12주 종가 + 오늘 종가의 13주 단순평균보다 오늘 종가가 크면 1(12주 미만 준비 부족일은 제외).")
    lines.append("10. #상승 다이버전스 확정 10일 안: 종가 기준 앞뒤 5봉 이하(≤)를 저점으로 보고, 직전 저점과 5~60봉 간격·가격↓·RSI↑이면 두 번째 저점+5봉을 확정일로 기록. 오늘 포함 최근 10봉(i-9..i) 안에 확정일이 있으면 1.")
    lines.append("11. #기술적 매수 신호 10일 안: decisions/003 로직(MACD 12/26/9 + RSI 14 + STO 14/3 상태머신 + 확정일 RSI 다이버전스 + 인과 주봉 13주선 필터 + BB %B < 0.35, MA50 필터 제외)에서 오늘 포함 최근 10봉(i-9..i) 안에 최종 점수 ≥ 2가 있으면 1.")
    lines.append("12. 다중 비교 주의: 15개 재료를 동시에 비교하므로 일부 수치는 우연일 수 있음.")
    lines.append("13. 생존자 편향: 현재 상장 보통주(universe.json 2,586종목) 기준이므로 과거 상장폐지 종목이 빠져 낙관 편향이 있을 수 있음.")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="신호 재료 15종 점수 순위 독립 시험")
    ap.add_argument("--cache-dir", default=DEFAULT_CACHE_DIR, help="일봉 캐시 폴더")
    ap.add_argument("--out", default=DEFAULT_OUT_TXT, help="결과 보고서 텍스트 경로")
    ap.add_argument("--allow-partial", action="store_true", help="일부 파일만 있어도 시험 실행(테스트용)")
    args = ap.parse_args()

    t0 = time.time()
    uni_path = os.path.join(args.cache_dir, "universe.json")
    ks_path = os.path.join(args.cache_dir, "IDX_KOSPI.json.gz")
    kq_path = os.path.join(args.cache_dir, "IDX_KOSDAQ.json.gz")

    for p in (uni_path, ks_path, kq_path):
        if not os.path.exists(p):
            print(f"[오류] 필수 파일 없음: {p}", file=sys.stderr)
            return 1

    with open(uni_path, encoding="utf-8") as f:
        universe = json.load(f)

    ks_bars = load_gz_bars(ks_path)
    kq_bars = load_gz_bars(kq_path)
    cal = [b["t"] for b in ks_bars]

    test_idxs = list(range(WARMUP_DAYS, len(cal) - HOLD_DAYS, STEP_DAYS))
    test_specs = [(cal[idx], cal[idx + 1], cal[idx + HOLD_DAYS]) for idx in test_idxs]
    test_dates = [x[0] for x in test_specs]

    idx_ret60 = {
        "KOSPI": build_index_ret60(ks_bars),
        "KOSDAQ": build_index_ret60(kq_bars),
    }

    missing = 0
    loaded = 0
    day_obs: dict[str, list[tuple[str, float, dict[str, float | int | None]]]] = defaultdict(list)
    stats: dict[str, int] = defaultdict(int)

    for k, item in enumerate(universe, 1):
        code = item["code"]
        market = item["market"]
        fp = os.path.join(args.cache_dir, f"{code}.json.gz")
        if not os.path.exists(fp):
            missing += 1
            continue
        try:
            bars = load_gz_bars(fp)
        except Exception:
            missing += 1
            continue
        loaded += 1
        process_stock(code, market, bars, test_specs, idx_ret60[market], day_obs, stats)
        if k % 500 == 0 or k == len(universe):
            print(
                f"  진행 {k}/{len(universe)} (로드 {loaded} · 누락 {missing} · {time.time() - t0:.1f}초)",
                flush=True,
            )

    if missing > 200 and not args.allow_partial:
        print(
            f"[오류] 아직 누락 파일이 {missing}개입니다. 데이터 수집 완료 후 실행하거나 --allow-partial을 쓰세요.",
            file=sys.stderr,
        )
        return 2

    rows, meta = evaluate_factors(test_dates, day_obs)
    elapsed = time.time() - t0
    report = format_report(rows, meta, loaded, len(universe), stats, elapsed)

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(report)

    print("\n" + report, flush=True)
    print(f"저장 완료: {args.out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
