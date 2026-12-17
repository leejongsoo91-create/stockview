#!/usr/bin/env python3
"""scripts/us_paper_bot.py — 미국 모의투자 봇 (2전략 독립 가상계좌, KIS 시세 전용)

기준 문서: docs/us-paper-bot-rules.md
- 전략 ① high52_rs: 52주 신고가 + 상대강도 상위 20% (장 마감 뒤 신호 → 다음 거래일 시가 매수,
  장중 -10% 손절, 종가 < 50일선 → 다음 거래일 시가 청산, 최대 60거래일째 종가 청산)
- 전략 ② earn_gap: 실적 발표 뒤 갭 (ET 08:30 실적 일정 → 반응일 15:45 갭 ≥ +6% & 거래량 ≥ 20일평균×2
  & 전날 SPY > 200일선 → 종가 매수, 장중 +20% 익절, 15:45 가격 < 반응일 저가 → 종가 손절, 최대 20거래일째 종가 청산)
- 계좌: 전략별 $50,000 고정 배정(합 $100,000), 종목당 $2,500(내림 수량), 최대 20종목,
  수수료 0.25%(양쪽) + 매도 SEC 0.00206%, 센트 단위 반올림.
- 시세: 한국투자증권 KIS 해외주식 조회 API만 사용 (초당 5회 이하, 장중 감시는 보유 종목만).
- 프리·애프터마켓 거래, 숏, 레버리지 없음.
- 12-18(보고서4): 장 마감 직후 KIS 일봉은 애프터마켓이 섞인 덜 끝난 값 → 종가 주문 체결·①신호·50일선 청산
  판단·하루 성적표는 다음 거래일 ET 08:00 확정 일봉으로(step_finalize_prev_day), 체결가는 야후 공식가와 대조
  (0.5% 넘게 다르면 price_mismatch). 장중 감시는 종목마다 마지막으로 본 1분봉 뒤를 이어 받아 빠짐없이
  (KIS 한 번 120개·이어 받기), 못 덮은 구간은 monitor_gap.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import signal
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import data_fetcher  # noqa: E402
import kis  # noqa: E402

# ── 시간대 & 경로 상수 ──────────────────────────────────────────────────────────
ET_TZ = ZoneInfo("America/New_York")
KST_TZ = ZoneInfo("Asia/Seoul")

UNIVERSE_SRC_PATH = ROOT / "logs" / "analysis" / "us_bt" / "universe.json"
YAHOO_DATA_DIR = ROOT / "logs" / "analysis" / "us_bt" / "data"
DEFAULT_STATE_DIR = ROOT / "logs" / "paperlab_us"
DEFAULT_DRY_DIR = ROOT / "logs" / "paperlab_us_dry"
DEFAULT_BARS_DIR = DEFAULT_STATE_DIR / "bars"

STRATEGIES = ("high52_rs", "earn_gap")
EXCHANGE_MAP = {"NASDAQ": "NAS", "NYSE": "NYS", "AMEX": "AMS"}
SPY_EXCD = "AMS"

# ── 거래 규칙 상수 (docs/us-paper-bot-rules.md 기준) ─────────────────────────────
CONFIG = {
    "start_cash_per_strategy": 50_000.00,
    "target_slot_usd": 2_500.00,
    "max_positions": 20,
    "fee_rate": 0.0025,            # 매수·매도 각 0.25%
    "sec_fee_rate": 0.0000206,     # 매도 SEC 0.00206%
    "active_start_hm": (7, 55),    # ET 07:55 (08:00 전날 확정 처리 전)
    "active_end_hm": (16, 45),     # ET 16:45
    "loop_interval_sec": 45.0,     # 30~60초 주기
    "finalize_m": 8 * 60,          # ET 08:00 — 전 거래일 확정 일봉으로 종가 체결·신호·성적표 (12-18 보고서4)
    "finalize_deadline_m": 9 * 60 + 20,  # 09:20까지 확정 못 하면 오늘 신규 시가 매수 건너뜀
    "finalize_retry_sec": 300,     # 확정 일봉이 아직이면 5분마다 다시
    "minute_nrec_max": 120,        # KIS 해외 1분봉 한 번 최대 120개(12-18 확인)
    "minute_max_pages": 4,         # 이어 받기 최대 4쪽(약 8시간)
    "yahoo_check_pct": 0.5,        # 체결가 vs 야후 공식가 차이 경고 기준 %
    "kis_min_interval_sec": 0.22,  # 초당 5회 이하 보장 (kis.py _GAP=0.35초와 함께 동작)
    "init_target_bars": 300,       # 초기 일봉 300거래일
    "kr_bot_block_kst": ((7, 50), (20, 10)),  # 국내 봇 시간대 --init-bars 금지
    "high52_rs": {
        "high_lookback": 252,
        "vol_ma_days": 50,
        "vol_mult": 1.5,
        "rs_days": 126,
        "rs_top_pct": 0.20,
        "stop_loss_pct": 10.0,
        "ma_exit_days": 50,
        "max_hold_days": 60,
    },
    "earn_gap": {
        "gap_min_pct": 6.0,
        "vol_ma_days": 20,
        "vol_mult": 2.0,
        "take_profit_pct": 20.0,
        "max_hold_days": 20,
    },
}

# 미국 정규장 휴장일 및 조기 폐장일 (ET 13:00 마감)
US_HOLIDAYS: set[str] = {
    "2026-12-25",
    "2027-01-01",
    "2027-01-18",
    "2027-02-15",
    "2027-03-26",
    "2027-05-31",
    "2027-06-18",
    "2027-07-05",
    "2027-09-06",
    "2027-11-25",
    "2027-12-24",
}

US_EARLY_CLOSE: set[str] = {
    "2026-12-24",
    "2027-11-26",
}

# KIS 해외주식 API 경로 & TR ID
KIS_PATH_PRICE = "/uapi/overseas-price/v1/quotations/price"
KIS_TR_PRICE = "HHDFS00000300"
KIS_PATH_DETAIL = "/uapi/overseas-price/v1/quotations/price-detail"
KIS_TR_DETAIL = "HHDFS76200200"
KIS_PATH_MIN = "/uapi/overseas-price/v1/quotations/inquire-time-itemchartprice"
KIS_TR_MIN = "HHDFS76950200"
KIS_PATH_DAILY = "/uapi/overseas-price/v1/quotations/dailyprice"
KIS_TR_DAILY = "HHDFS76240000"

_STOP = False
log = logging.getLogger("us_paper_bot")


def _on_signal(signum, _frame):
    global _STOP
    _STOP = True


# ── 유틸리티 ────────────────────────────────────────────────────────────────────
def round_cent(val: float) -> float:
    return round(float(val) + 1e-12, 2) if val >= 0 else round(float(val) - 1e-12, 2)


def _f(v) -> float | None:
    if v in (None, ""):
        return None
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _i(v) -> int:
    fv = _f(v)
    return int(round(fv)) if fv is not None else 0


def safe_fname(ticker: str) -> str:
    sym = data_fetcher.yahoo_symbol(ticker)
    return re.sub(r"[^A-Za-z0-9._\-]", "_", sym)


def norm_ticker_key(sym: str) -> str:
    """실적 일정 심볼(예: HEI.A)과 유니버스 티커(예: HEI/A) 매칭용 정규화."""
    return re.sub(r"[\s./\-]+", "/", sym.strip().upper())


def fmt_ymd(d_str: str) -> str:
    s = str(d_str or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s[:10]


def to_ymd8(d_str: str) -> str:
    return d_str.replace("-", "")[:8]


def is_us_trading_day(d: date) -> bool:
    if d.weekday() >= 5:
        return False
    return d.isoformat() not in US_HOLIDAYS


def prev_us_trading_day(day_str: str) -> str:
    d = date.fromisoformat(day_str) - timedelta(days=1)
    while not is_us_trading_day(d):
        d -= timedelta(days=1)
    return d.isoformat()


def next_us_trading_day(day_str: str) -> str:
    d = date.fromisoformat(day_str) + timedelta(days=1)
    while not is_us_trading_day(d):
        d += timedelta(days=1)
    return d.isoformat()


def count_us_trading_days(entry_day: str, today_day: str, holiday_extra: set[str] | None = None) -> int:
    """entry_day 다음 날부터 today_day까지 미국 거래일 수 (체결 다음 거래일 = 1)."""
    if not entry_day or entry_day >= today_day:
        return 0
    extra = holiday_extra or set()
    d = date.fromisoformat(entry_day) + timedelta(days=1)
    end = date.fromisoformat(today_day)
    cnt = 0
    while d <= end:
        ds = d.isoformat()
        if d.weekday() < 5 and ds not in US_HOLIDAYS and ds not in extra:
            cnt += 1
        d += timedelta(days=1)
    return cnt


def schedule_for_day(day_str: str) -> dict:
    """일반일(16:00 마감) vs 조기 폐장일(13:00 마감) ET 시각표(분 단위)."""
    early = day_str in US_EARLY_CLOSE
    close_h = 13 if early else 16
    return {
        "early_close": early,
        "open_m": 9 * 60 + 30,
        "moo_fill_m": 9 * 60 + 31,
        "holiday_check_m": 9 * 60 + 40,
        "pre_close_m": (close_h - 1) * 60 + 45,   # 15:45 또는 12:45
        "close_m": close_h * 60,                  # 16:00 또는 13:00
        "close_hhmmss": f"{close_h:02d}0000",
        "moc_fill_m": close_h * 60 + 5,           # 16:05 또는 13:05
        "eod_update_m": close_h * 60 + 10,        # 16:10 또는 13:10
        "pending_cutoff_m": close_h * 60 + 40,    # 16:40 또는 13:40
    }


def hm_min(dt: datetime) -> int:
    return dt.hour * 60 + dt.minute


def _hhmmss_add_min(hhmmss: str, n: int) -> str:
    h, m = int(hhmmss[:2]), int(hhmmss[2:4])
    t = h * 60 + m + n
    return f"{t // 60:02d}{t % 60:02d}00"


def parse_now_arg(now_str: str | None) -> datetime:
    if not now_str:
        return datetime.now(ET_TZ)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(now_str.strip(), fmt).replace(tzinfo=ET_TZ)
        except ValueError:
            continue
    raise ValueError(f"--now 형식 오류 (예: '2026-12-15 16:20'): {now_str}")


def is_kr_bot_hours(now_kst: datetime | None = None) -> bool:
    dt = now_kst or datetime.now(KST_TZ)
    (sh, sm), (eh, em) = CONFIG["kr_bot_block_kst"]
    cur = hm_min(dt)
    return (sh * 60 + sm) <= cur <= (eh * 60 + em)


# ── 지표 계산 (scripts/backtest_us_strategies.py 와 동일 정의) ──────────────────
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


# ── 유니버스 로드 ───────────────────────────────────────────────────────────────
def load_universe() -> list[dict]:
    """과거 시험 A 묶음 유효 547종목 로드 (universe.json A 중 유효 종목)."""
    if not UNIVERSE_SRC_PATH.exists():
        raise FileNotFoundError(f"유니버스 파일 없음: {UNIVERSE_SRC_PATH}")
    with open(UNIVERSE_SRC_PATH, "r", encoding="utf-8") as f:
        u = json.load(f)
    a_rows = u.get("A") or []
    out: list[dict] = []
    has_yahoo_dir = YAHOO_DATA_DIR.exists()
    for x in a_rows:
        tk = (x.get("ticker") or "").strip()
        ex_raw = (x.get("exchange") or "").strip().upper()
        excd = EXCHANGE_MAP.get(ex_raw)
        if not tk or not excd:
            continue
        if has_yahoo_dir:
            yp = YAHOO_DATA_DIR / f"{safe_fname(tk)}.json"
            if not yp.exists():
                continue
            try:
                with open(yp, "r", encoding="utf-8") as yf:
                    ybars = json.load(yf).get("bars") or []
                if len(ybars) < 30:
                    continue
            except (OSError, ValueError):
                continue
        out.append({
            "ticker": tk,
            "excd": excd,
            "exchange": ex_raw,
            "name": (x.get("name") or "").strip(),
            "name_en": (x.get("name_en") or "").strip(),
        })
    return out


# ── KIS 해외주식 클라이언트 (초당 5회 이하) ─────────────────────────────────────
class UsKisClient:
    def __init__(self, min_interval: float = CONFIG["kis_min_interval_sec"]):
        self.min_interval = max(0.20, float(min_interval))
        self._last_call = 0.0
        self.call_count = 0

    def _call(self, path: str, tr_id: str, params: dict) -> dict | None:
        wait = self.min_interval - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.monotonic()
        self.call_count += 1
        return kis.get(path, tr_id, params)

    def get_price(self, excd: str, symb: str) -> dict | None:
        j = self._call(KIS_PATH_PRICE, KIS_TR_PRICE, {"AUTH": "", "EXCD": excd, "SYMB": symb})
        o = (j or {}).get("output") or {}
        last = _f(o.get("last"))
        if not o.get("rsym") or last is None or last <= 0:
            return None
        return {
            "rsym": o.get("rsym", ""),
            "last": last,
            "base": _f(o.get("base")),
            "tvol": _i(o.get("tvol")),
            "pvol": _i(o.get("pvol")),
            "rate": _f(o.get("rate")),
        }

    def get_detail(self, excd: str, symb: str) -> dict | None:
        j = self._call(KIS_PATH_DETAIL, KIS_TR_DETAIL, {"AUTH": "", "EXCD": excd, "SYMB": symb})
        o = (j or {}).get("output") or {}
        if not o.get("rsym"):
            return None
        return {
            "rsym": o.get("rsym", ""),
            "open": _f(o.get("open")),
            "high": _f(o.get("high")),
            "low": _f(o.get("low")),
            "last": _f(o.get("last")),
            "base": _f(o.get("base")),
            "tvol": _i(o.get("tvol")),
            "pvol": _i(o.get("pvol")),
            "t_rate": _f(o.get("t_rate")),
        }

    def get_minute_bars(self, excd: str, symb: str, nrec: int = 30, keyb: str = "") -> list[dict] | None:
        j = self._call(KIS_PATH_MIN, KIS_TR_MIN, {
            "AUTH": "", "EXCD": excd, "SYMB": symb,
            "NMIN": "1", "PINC": "0", "NEXT": "1" if keyb else "", "NREC": str(nrec),
            "FILL": "", "KEYB": keyb,
        })
        if j is None:
            return None
        rows = j.get("output2") or []
        out: list[dict] = []
        for r in rows:
            xymd = str(r.get("xymd") or "").strip()
            xhms = str(r.get("xhms") or "").strip()
            o, h, l, c = _f(r.get("open")), _f(r.get("high")), _f(r.get("low")), _f(r.get("last"))
            if not xymd or not xhms or None in (o, h, l, c) or c <= 0:
                continue
            out.append({
                "d": fmt_ymd(xymd),
                "xymd": xymd,
                "xhms": xhms.zfill(6),
                "o": o, "h": h, "l": l, "c": c,
                "v": _i(r.get("evol")),
            })
        out.sort(key=lambda x: (x["xymd"], x["xhms"]))
        return out

    def get_minute_bars_since(self, excd: str, symb: str, day: str, since_hhmmss: str) -> tuple[list[dict] | None, str | None]:
        """그날 since_hhmmss 이후 1분봉을 빠짐없이(최대 minute_max_pages쪽, 쪽당 120개) — (봉 목록 시간순, 받은 가장 이른 봉 시각).
        KEYB = 받은 것 중 가장 이른 봉의 xymd+xhms, NEXT=1이면 그보다 앞쪽(그 봉 포함)을 준다(12-18 실제 호출로 확인)."""
        by_key: dict[tuple, dict] = {}
        keyb = ""
        self.last_minute_fetch_failed = False
        for _ in range(CONFIG["minute_max_pages"]):
            page = self.get_minute_bars(excd, symb, nrec=CONFIG["minute_nrec_max"], keyb=keyb)
            if page is None:
                self.last_minute_fetch_failed = True   # 조회 실패 — 빈틈이 생겨도 다음 주기에 다시 받는다(QA53 P3)
                if not by_key:
                    return None, None
                break
            if not page:
                break
            for b in page:
                by_key[(b["xymd"], b["xhms"])] = b
            first = page[0]
            if first["d"] < day or (first["d"] == day and first["xhms"] <= since_hhmmss):
                break
            nk = first["xymd"] + first["xhms"]
            if nk == keyb:
                break
            keyb = nk
        bars = sorted(by_key.values(), key=lambda x: (x["xymd"], x["xhms"]))
        today = [b for b in bars if b["d"] == day]
        earliest = today[0]["xhms"] if today else None
        if bars and bars[0]["d"] < day:
            earliest = "000000"   # 그날 첫 봉 앞(전날)까지 받음 → 그날은 다 덮음
        return today, earliest

    def get_daily_page(self, excd: str, symb: str, bymd: str = "") -> list[dict] | None:
        j = self._call(KIS_PATH_DAILY, KIS_TR_DAILY, {
            "AUTH": "", "EXCD": excd, "SYMB": symb,
            "GUBN": "0", "BYMD": bymd, "MODP": "1",
        })
        if j is None:
            return None
        rows = j.get("output2") or []
        out: list[dict] = []
        for r in rows:
            xymd = str(r.get("xymd") or "").strip()
            o, h, l, c = _f(r.get("open")), _f(r.get("high")), _f(r.get("low")), _f(r.get("clos"))
            if not xymd or None in (o, h, l, c) or c <= 0 or o <= 0 or h <= 0 or l <= 0:
                continue
            out.append({
                "d": fmt_ymd(xymd),
                "o": round(o, 6),
                "h": round(h, 6),
                "l": round(l, 6),
                "c": round(c, 6),
                "v": _i(r.get("tvol")),
            })
        return out

    def fetch_daily_history(
        self, excd: str, symb: str, target_bars: int = 300, exclude_date: str | None = None
    ) -> list[dict]:
        """페이지당 100봉 조회해 최근 target_bars 거래일 확보."""
        by_date: dict[str, dict] = {}
        bymd = (date.fromisoformat(exclude_date) - timedelta(days=1)).strftime("%Y%m%d") if exclude_date else ""
        for _ in range(5):
            page = self.get_daily_page(excd, symb, bymd=bymd)
            if not page:
                break
            oldest_d = None
            added = 0
            for b in page:
                d = b["d"]
                if exclude_date and d == exclude_date:
                    continue
                if d not in by_date:
                    by_date[d] = b
                    added += 1
                if oldest_d is None or d < oldest_d:
                    oldest_d = d
            if len(by_date) >= target_bars or not oldest_d or added == 0:
                break
            prev_dt = date.fromisoformat(oldest_d) - timedelta(days=1)
            bymd = prev_dt.strftime("%Y%m%d")
        return [by_date[k] for k in sorted(by_date.keys())]


# ── 일봉 저장소 (logs/paperlab_us/bars/<티커>.json) ────────────────────────────
class BarStore:
    def __init__(self, bars_dir: Path, fallback_read_dir: Path | None = None):
        self.bars_dir = Path(bars_dir)
        self.fallback_read_dir = Path(fallback_read_dir) if fallback_read_dir else None

    def path_for(self, ticker: str) -> Path:
        return self.bars_dir / f"{safe_fname(ticker)}.json"

    def read_path_for(self, ticker: str) -> Path:
        p = self.path_for(ticker)
        if p.exists():
            return p
        if self.fallback_read_dir:
            fp = self.fallback_read_dir / f"{safe_fname(ticker)}.json"
            if fp.exists():
                return fp
        return p

    def load(self, ticker: str) -> list[dict]:
        p = self.read_path_for(ticker)
        if not p.exists():
            return []
        try:
            with open(p, "r", encoding="utf-8") as f:
                return json.load(f).get("bars") or []
        except (OSError, ValueError):
            return []

    def save(self, ticker: str, excd: str, bars: list[dict], updated_et: str) -> None:
        self.bars_dir.mkdir(parents=True, exist_ok=True)
        # 날짜 기준 중복 제거 및 정렬
        by_d = {b["d"]: b for b in bars if b.get("d")}
        ordered = [by_d[k] for k in sorted(by_d.keys())]
        payload = {
            "ticker": ticker,
            "excd": excd,
            "updated_et": updated_et,
            "count": len(ordered),
            "bars": ordered,
        }
        p = self.path_for(ticker)
        tmp = p.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, p)

    def merge_append(
        self, ticker: str, excd: str, new_bars: list[dict], updated_et: str, exclude_date: str | None = None
    ) -> list[dict]:
        existing = self.load(ticker)
        by_d = {b["d"]: b for b in existing if b.get("d")}
        for b in new_bars:
            d = b.get("d")
            if not d or (exclude_date and d == exclude_date):
                continue
            by_d[d] = b
        ordered = [by_d[k] for k in sorted(by_d.keys())]
        self.save(ticker, excd, ordered, updated_et)
        return ordered


# ── Nasdaq 실적 일정 조회 (원본 time 필드 포함) ─────────────────────────────────
def fetch_nasdaq_earnings_raw(date_str: str) -> tuple[list[dict], str]:
    """Nasdaq 실적 일정 조회.
    참고: data_fetcher.fetch_earnings_calendar()는 'time-pre-market'을 '—'로 변환하므로
    동일 Nasdaq 무료 API에서 원본 time 필드를 직접 파싱해 bmo/amc를 정확히 분류하고,
    실패 시 data_fetcher.fetch_earnings_calendar()로 폴백한다.
    반환: (rows, source_note)
      각 row: {symbol, name, date, raw_time, session('bmo'|'amc'|'other'), eps_forecast, market_cap}
    """
    url = f"https://api.nasdaq.com/api/calendar/earnings?date={date_str}"
    try:
        r = requests.get(url, headers=data_fetcher._NASDAQ_HDR, timeout=12)
        if r.status_code == 200:
            rows = (r.json().get("data") or {}).get("rows") or []
            out: list[dict] = []
            for row in rows:
                sym = (row.get("symbol") or "").strip()
                if not sym:
                    continue
                raw_t = (row.get("time") or "").strip()
                tl = raw_t.lower()
                if "pre" in tl or "before" in tl or tl == "bmo":
                    sess = "bmo"
                elif "after" in tl or tl == "amc":
                    sess = "amc"
                else:
                    sess = "other"
                out.append({
                    "symbol": sym,
                    "name": (row.get("name") or "").strip(),
                    "date": date_str,
                    "raw_time": raw_t,
                    "session": sess,
                    "eps_forecast": row.get("epsForecast") or "—",
                })
            return out, "nasdaq_direct"
    except Exception as e:
        log.warning("nasdaq direct earnings(%s) 실패, data_fetcher 폴백: %s", date_str, e)

    # 폴백: data_fetcher.fetch_earnings_calendar
    fb_rows = data_fetcher.fetch_earnings_calendar(date_str)
    out = []
    for row in fb_rows:
        raw_t = (row.get("time") or "").strip()
        tl = raw_t.lower()
        sess = "bmo" if ("before" in tl or "pre" in tl) else ("amc" if "after" in tl else "other")
        out.append({
            "symbol": row.get("symbol", ""),
            "name": row.get("name", ""),
            "date": date_str,
            "raw_time": raw_t,
            "session": sess,
            "eps_forecast": row.get("eps_forecast") or "—",
        })
    return out, "data_fetcher_fallback"


# ── JSONL 로거 & 상태 관리 ──────────────────────────────────────────────────────
class UsJsonlLogger:
    def __init__(self, state_dir: Path, dry_run: bool):
        self.state_dir = Path(state_dir)
        self.dry_run = dry_run

    def write(self, now_et: datetime, strategy: str, event: str, **fields) -> dict:
        day = now_et.strftime("%Y-%m-%d")
        now_kst = now_et.astimezone(KST_TZ)
        path = self.state_dir / day / f"{strategy}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        rec = {
            "ts_et": now_et.strftime("%Y-%m-%d %H:%M:%S"),
            "ts_kst": now_kst.strftime("%Y-%m-%d %H:%M:%S"),
            "strategy": strategy,
            "dry_run": self.dry_run,
            "event": event,
        }
        for k, v in fields.items():
            if v is not None:
                rec[k] = v
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec


class UsBotState:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.data = self._blank()
        self._load()

    @staticmethod
    def _blank() -> dict:
        start_cash = CONFIG["start_cash_per_strategy"]
        return {
            "created_at_et": datetime.now(ET_TZ).strftime("%Y-%m-%d %H:%M:%S"),
            "next_order_id": 1,
            "cash": {s: start_cash for s in STRATEGIES},
            "start_cash": {s: start_cash for s in STRATEGIES},
            "realized_pnl": {s: 0.0 for s in STRATEGIES},
            "total_fees": {s: 0.0 for s in STRATEGIES},
            "positions": {s: {} for s in STRATEGIES},
            "closed_trades": {s: [] for s in STRATEGIES},
            "pending_orders": [],          # list of order dicts
            "pending_high52_buys": {},     # signal_day -> [cand_dict, ...]
            "pending_high52_sells": {},    # signal_day -> [sell_dict, ...]
            "earn_candidates": {},         # reaction_day -> [cand_dict, ...]
            "earn_1545_checks": {},        # day -> {"buys": [...], "sells": [...]}
            "earn_vs_close": {},           # day -> {missed_buys, false_buys, missed_sells, false_sells}
            "daily_realized_pnl": {},      # day -> {strategy: float}
            "daily_signals": {},           # day -> {strategy: [...]}
            "daily_missed": {},            # day -> {strategy: [...]}
            "missed_seen": {},             # day -> ["strategy:ticker:reason", ...]
            "holiday_detected": {},        # day -> bool
            "steps_done": {},              # day -> [step_name, ...]
            "last_bar_update": {},         # {day, ok, fail, failed_tickers, spy_ok, spy_close, spy_sma200, spy_bull}
            "last_fx_rate": None,          # KIS t_rate (USD/KRW, 보고서 환산 참고용)
            "open_fills": {},              # day -> [{strategy,ticker,excd,price,order_id}] 다음 날 확정 일봉·야후 대조용 (12-18)
            "finalize_last_try": {},       # 전 거래일 -> 마지막 확정 시도 time.time()
            "skip_new_buys": {},           # day -> True (전날 확정 실패로 신규 시가 매수 건너뜀)
        }

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                blank = self._blank()
                for k, default in blank.items():
                    if k in loaded and isinstance(loaded[k], type(default)):
                        self.data[k] = loaded[k]
                if "last_fx_rate" in loaded:
                    self.data["last_fx_rate"] = loaded["last_fx_rate"]
                for s in STRATEGIES:
                    self.data["cash"].setdefault(s, CONFIG["start_cash_per_strategy"])
                    self.data["start_cash"].setdefault(s, CONFIG["start_cash_per_strategy"])
                    self.data["realized_pnl"].setdefault(s, 0.0)
                    self.data["total_fees"].setdefault(s, 0.0)
                    self.data["positions"].setdefault(s, {})
                    self.data["closed_trades"].setdefault(s, [])
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for k in (
            "pending_high52_buys", "pending_high52_sells", "earn_candidates",
            "earn_1545_checks", "earn_vs_close", "daily_realized_pnl",
            "daily_signals", "daily_missed", "missed_seen", "holiday_detected", "steps_done",
            "open_fills", "finalize_last_try", "skip_new_buys",
        ):
            d = self.data.get(k)
            if isinstance(d, dict) and len(d) > 30:
                for old_k in sorted(d.keys())[:-30]:
                    d.pop(old_k, None)
        tmp = self.path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def alloc_order_id(self) -> int:
        oid = int(self.data.get("next_order_id") or 1)
        self.data["next_order_id"] = oid + 1
        return oid

    def step_done(self, day: str, step: str) -> bool:
        return step in (self.data["steps_done"].get(day) or [])

    def mark_step_done(self, day: str, step: str) -> None:
        arr = self.data["steps_done"].setdefault(day, [])
        if step not in arr:
            arr.append(step)


# ── 전략 ① 신호 계산 (과거 시험 backtest_us_strategies.py 와 동일 정의) ─────────
def compute_spy_filter(spy_bars: list[dict], as_of_day: str) -> dict:
    """as_of_day 이하의 가장 최근(또는 정확히 as_of_day) SPY 종가 > SMA200 판정."""
    sub = [b for b in spy_bars if b["d"] <= as_of_day]
    if not sub:
        return {"date": "", "close": None, "sma200": None, "bull": False, "exact": False}
    closes = [float(b["c"]) for b in sub]
    sma200 = calc_sma(closes, 200)
    last_bar = sub[-1]
    m200 = sma200[-1]
    c = float(last_bar["c"])
    return {
        "date": last_bar["d"],
        "close": round(c, 4),
        "sma200": round(m200, 4) if m200 is not None else None,
        "bull": bool(m200 is not None and c > m200),
        "exact": (last_bar["d"] == as_of_day),
    }


def compute_high52_rs_signals(
    universe: list[dict],
    bar_store: BarStore,
    signal_day: str,
    spy_info: dict,
) -> dict:
    """signal_day 종가 기준 ① high52_rs 신규 매수 신호 및 50일선 이탈 정보 계산.
    반환: {
      signal_day, spy, rs_cutoff, rs_valid_count,
      buy_signals: [{ticker, excd, name, close, high252_prev, vol, vol_ma50_prev, vol_ratio, ret126, sma50}],
      sma50_map: {ticker: {close, sma50, below_sma50}},
    }
    """
    cfg = CONFIG["high52_rs"]
    ret126_vals: list[float] = []
    per_stock: dict[str, dict] = {}
    sma50_map: dict[str, dict] = {}

    for item in universe:
        tk = item["ticker"]
        bars = [b for b in bar_store.load(tk) if b["d"] <= signal_day]
        if not bars or bars[-1]["d"] != signal_day:
            continue
        n = len(bars)
        t = n - 1
        closes = [float(b["c"]) for b in bars]
        vols = [float(b["v"]) for b in bars]

        sma50_arr = calc_sma(closes, cfg["ma_exit_days"])
        m50 = sma50_arr[t]
        if m50 is not None:
            sma50_map[tk] = {
                "close": round(closes[t], 4),
                "sma50": round(m50, 4),
                "below_sma50": closes[t] < m50,
            }

        r126 = None
        if t >= cfg["rs_days"] and closes[t - cfg["rs_days"]] > 0:
            r126 = closes[t] / closes[t - cfg["rs_days"]] - 1.0
            ret126_vals.append(r126)

        if t >= cfg["high_lookback"]:
            h252 = max(closes[t - cfg["high_lookback"] : t])
            vma50 = sum(vols[t - cfg["vol_ma_days"] : t]) / cfg["vol_ma_days"] if t >= cfg["vol_ma_days"] else None
            per_stock[tk] = {
                "item": item,
                "close": closes[t],
                "vol": vols[t],
                "high252_prev": h252,
                "vol_ma50_prev": vma50,
                "ret126": r126,
                "sma50": m50,
            }

    rs_cutoff = None
    if len(ret126_vals) >= 10:
        ret126_vals.sort()
        top_n = max(1, int(len(ret126_vals) * cfg["rs_top_pct"]))
        rs_cutoff = ret126_vals[len(ret126_vals) - top_n]

    buy_signals: list[dict] = []
    if spy_info.get("bull") and rs_cutoff is not None:
        for tk, st in per_stock.items():
            h252 = st["high252_prev"]
            vma = st["vol_ma50_prev"]
            r126 = st["ret126"]
            if h252 is None or not vma or vma <= 0 or r126 is None:
                continue
            if st["close"] > h252 and st["vol"] >= cfg["vol_mult"] * vma and r126 >= rs_cutoff:
                buy_signals.append({
                    "ticker": tk,
                    "excd": st["item"]["excd"],
                    "name": st["item"]["name"],
                    "signal_day": signal_day,
                    "close": round(st["close"], 4),
                    "high252_prev": round(h252, 4),
                    "vol": int(st["vol"]),
                    "vol_ma50_prev": round(vma, 1),
                    "vol_ratio": round(st["vol"] / vma, 2),
                    "ret126": round(r126, 6),
                    "ret126_pct": round(r126 * 100.0, 2),
                    "sma50": round(st["sma50"], 4) if st["sma50"] is not None else None,
                })
        # 순서: 126일 수익률 높은 순 (동률 시 티커 알파벳 순)
        buy_signals.sort(key=lambda x: (-x["ret126"], x["ticker"]))

    return {
        "signal_day": signal_day,
        "spy": spy_info,
        "rs_cutoff": round(rs_cutoff, 6) if rs_cutoff is not None else None,
        "rs_cutoff_pct": round(rs_cutoff * 100.0, 2) if rs_cutoff is not None else None,
        "rs_valid_count": len(ret126_vals),
        "buy_signals": buy_signals,
        "sma50_map": sma50_map,
    }


# ── 미국 모의투자 봇 본체 ───────────────────────────────────────────────────────
class UsPaperBot:
    def __init__(
        self,
        dry_run: bool = False,
        state_dir: Path | None = None,
        bars_dir: Path | None = None,
        skip_bar_update: bool = False,
    ):
        self.dry_run = dry_run
        self.state_dir = Path(state_dir) if state_dir else (DEFAULT_DRY_DIR if dry_run else DEFAULT_STATE_DIR)
        if bars_dir:
            self.bars_dir = Path(bars_dir)
            fallback_bars = None
        elif dry_run:
            # dry-run은 실전 bars를 읽기 전용 기반으로 쓰고 갱신본은 state_dir/bars에 따로 저장
            self.bars_dir = self.state_dir / "bars"
            fallback_bars = DEFAULT_BARS_DIR
        else:
            self.bars_dir = DEFAULT_BARS_DIR
            fallback_bars = None

        self.skip_bar_update = skip_bar_update
        self.universe = load_universe()
        self.uni_by_ticker = {x["ticker"]: x for x in self.universe}
        self.uni_by_norm = {norm_ticker_key(x["ticker"]): x for x in self.universe}
        self.kis = UsKisClient()
        self.bars = BarStore(self.bars_dir, fallback_read_dir=fallback_bars)
        self.logger = UsJsonlLogger(self.state_dir, dry_run)
        self.state = UsBotState(self.state_dir / "state.json")

    # ── 로깅 & 못 산 신호 헬퍼 ────────────────────────────────────────────────
    def _record_missed(
        self, now_et: datetime, strategy: str, ticker: str, reason: str, ref_price: float | None, **extra
    ) -> None:
        day = now_et.strftime("%Y-%m-%d")
        seen = self.state.data["missed_seen"].setdefault(day, [])
        tag = f"{strategy}:{ticker}:{reason}"
        if tag in seen:
            return
        seen.append(tag)
        rec = self.logger.write(
            now_et, strategy, "missed",
            ticker=ticker, reason=reason, ref_price=ref_price, **extra,
        )
        self.state.data["daily_missed"].setdefault(day, {}).setdefault(strategy, []).append({
            "ticker": ticker, "reason": reason, "ref_price": ref_price, **extra,
        })

    def _active_order_exists(self, strategy: str, ticker: str, side: str) -> bool:
        for o in self.state.data["pending_orders"]:
            if o.get("status") in ("pending", "fill_pending") and o["strategy"] == strategy and o["ticker"] == ticker and o["side"] == side:
                return True
        return False

    def _reserved_cash(self, strategy: str) -> float:
        tot = 0.0
        for o in self.state.data["pending_orders"]:
            if o.get("status") in ("pending", "fill_pending") and o["strategy"] == strategy and o["side"] == "buy":
                est = float(o.get("ref_price") or 0) * int(o.get("qty") or 0) * (1.0 + CONFIG["fee_rate"])
                tot += est
        return round_cent(tot)

    def _effective_pos_count(self, strategy: str) -> int:
        held = set(self.state.data["positions"][strategy].keys())
        buying = {
            o["ticker"] for o in self.state.data["pending_orders"]
            if o.get("status") in ("pending", "fill_pending") and o["strategy"] == strategy and o["side"] == "buy"
        }
        return len(held | buying)

    # ── 가상 체결 처리 (센트 반올림, 수수료 0.25% + 매도 SEC 0.00206%) ─────────
    def _execute_buy_fill(
        self, now_et: datetime, strategy: str, ticker: str, excd: str, qty: int,
        fill_price: float, fill_day: str, order_type: str, reason: str,
        meta: dict | None = None, order_id: int | None = None,
    ) -> bool:
        meta = meta or {}
        if ticker in self.state.data["positions"][strategy]:
            self.logger.write(now_et, strategy, "skip_fill", ticker=ticker, order_id=order_id, reason="already_held")
            return False

        cash = float(self.state.data["cash"][strategy])
        gross = round_cent(fill_price * qty)
        fee = round_cent(gross * CONFIG["fee_rate"])
        total_cost = round_cent(gross + fee)
        # 시가/종가 상승으로 현금이 부족하면 가용 현금 내로 수량 조정, 0주면 missed
        if total_cost > cash:
            adj_qty = int(math.floor(cash / (fill_price * (1.0 + CONFIG["fee_rate"]))))
            if adj_qty <= 0:
                self._record_missed(
                    now_et, strategy, ticker, "insufficient_cash_at_fill",
                    ref_price=round(fill_price, 4), cash=cash, wanted_qty=qty,
                )
                return False
            qty = adj_qty
            gross = round_cent(fill_price * qty)
            fee = round_cent(gross * CONFIG["fee_rate"])
            total_cost = round_cent(gross + fee)

        self.state.data["cash"][strategy] = round_cent(cash - total_cost)
        self.state.data["total_fees"][strategy] = round_cent(self.state.data["total_fees"][strategy] + fee)

        pos = {
            "ticker": ticker,
            "excd": excd,
            "name": (self.uni_by_ticker.get(ticker) or {}).get("name", ""),
            "qty": qty,
            "entry_price": round(fill_price, 4),
            "entry_gross": gross,
            "entry_fee": fee,
            "cost_basis": total_cost,
            "entry_date": fill_day,
            "entry_type": order_type,  # "MOO" or "MOC"
            "entry_bar_hhmm": "093000" if order_type == "MOO" else "160000",
            "reason": reason,
        }
        if strategy == "high52_rs":
            pos["stop_price"] = round(fill_price * (1.0 - CONFIG["high52_rs"]["stop_loss_pct"] / 100.0), 4)
        elif strategy == "earn_gap":
            pos["tp_price"] = round(fill_price * (1.0 + CONFIG["earn_gap"]["take_profit_pct"] / 100.0), 4)
            pos["reaction_low"] = meta.get("reaction_low")

        self.state.data["positions"][strategy][ticker] = pos
        self.logger.write(
            now_et, strategy, "fill",
            order_id=order_id, side="buy", order_type=order_type,
            ticker=ticker, qty=qty, price=round(fill_price, 4),
            gross=gross, fee=fee, sec_fee=0.0, total_cost=total_cost,
            fill_day=fill_day, reason=reason,
            stop_price=pos.get("stop_price"), tp_price=pos.get("tp_price"),
            reaction_low=pos.get("reaction_low"),
            cash_after=self.state.data["cash"][strategy],
        )
        return True

    def _execute_sell_fill(
        self, now_et: datetime, strategy: str, ticker: str,
        fill_price: float, fill_day: str, order_type: str, reason: str,
        order_id: int | None = None, bar_info: dict | None = None,
    ) -> bool:
        pos = self.state.data["positions"][strategy].pop(ticker, None)
        if not pos:
            self.logger.write(now_et, strategy, "skip_fill", ticker=ticker, order_id=order_id, reason="no_position")
            return False

        qty = int(pos["qty"])
        gross = round_cent(fill_price * qty)
        fee = round_cent(gross * CONFIG["fee_rate"])
        sec_fee = round_cent(gross * CONFIG["sec_fee_rate"])
        net_proceeds = round_cent(gross - fee - sec_fee)
        cost_basis = float(pos["cost_basis"])
        pnl = round_cent(net_proceeds - cost_basis)
        pnl_pct = round((pnl / cost_basis) * 100.0, 2) if cost_basis > 0 else 0.0

        self.state.data["cash"][strategy] = round_cent(self.state.data["cash"][strategy] + net_proceeds)
        self.state.data["realized_pnl"][strategy] = round_cent(self.state.data["realized_pnl"][strategy] + pnl)
        self.state.data["total_fees"][strategy] = round_cent(self.state.data["total_fees"][strategy] + fee + sec_fee)

        day_pnl = self.state.data["daily_realized_pnl"].setdefault(fill_day, {})
        day_pnl[strategy] = round_cent(float(day_pnl.get(strategy) or 0.0) + pnl)

        hold_days = count_us_trading_days(
            pos["entry_date"], fill_day,
            holiday_extra={d for d, v in self.state.data["holiday_detected"].items() if v},
        )
        trade_rec = {
            "ticker": ticker,
            "qty": qty,
            "entry_date": pos["entry_date"],
            "entry_price": pos["entry_price"],
            "exit_date": fill_day,
            "exit_price": round(fill_price, 4),
            "hold_days": hold_days,
            "pnl": pnl,
            "pnl_pct": pnl_pct,
            "fee": round_cent(float(pos["entry_fee"]) + fee + sec_fee),
            "reason": reason,
        }
        self.state.data["closed_trades"][strategy].append(trade_rec)
        self.logger.write(
            now_et, strategy, "fill",
            order_id=order_id, side="sell", order_type=order_type,
            ticker=ticker, qty=qty, price=round(fill_price, 4),
            gross=gross, fee=fee, sec_fee=sec_fee, net_proceeds=net_proceeds,
            pnl=pnl, pnl_pct=pnl_pct, hold_days=hold_days,
            fill_day=fill_day, reason=reason, bar=bar_info,
            cash_after=self.state.data["cash"][strategy],
        )
        return True

    # ── 전날 fill_pending 주문 일봉으로 해소 ───────────────────────────────────
    def _resolve_fill_pending_from_daily(self, now_et: datetime) -> None:
        """전날 16:40까지 공식가를 못 받아 fill_pending 남은 주문을 일봉으로 체결."""
        still: list[dict] = []
        for o in self.state.data["pending_orders"]:
            if o.get("status") != "fill_pending":
                still.append(o)
                continue
            target_day = o["target_day"]
            page = self.kis.get_daily_page(o["excd"], o["ticker"], bymd="")
            bar = next((b for b in (page or []) if b["d"] == target_day), None)
            if not bar:
                still.append(o)
                continue
            fill_px = bar["o"] if o["order_type"] == "MOO" else bar["c"]
            meta = dict(o.get("meta") or {})
            if o["strategy"] == "earn_gap" and o["side"] == "buy":
                meta["reaction_low"] = bar["l"]
            if o["side"] == "buy":
                self._execute_buy_fill(
                    now_et, o["strategy"], o["ticker"], o["excd"], o["qty"],
                    fill_px, target_day, o["order_type"], o["reason"] + "_backfill",
                    meta=meta, order_id=o["id"],
                )
            else:
                self._execute_sell_fill(
                    now_et, o["strategy"], o["ticker"],
                    fill_px, target_day, o["order_type"], o["reason"] + "_backfill",
                    order_id=o["id"],
                )
        self.state.data["pending_orders"] = still

    # ── ET 08:30: 실적 일정 조회 & 시가 주문 확정 ──────────────────────────────
    def step_morning_0830(self, now_et: datetime) -> None:
        day = now_et.strftime("%Y-%m-%d")
        if self.state.step_done(day, "morning_0830"):
            return

        # 1) 전날 fill_pending 해소 시도
        self._resolve_fill_pending_from_daily(now_et)

        # 2) ② earn_gap: 오늘(bmo) + 전 거래일(amc) 실적 일정 조회
        prev_day = prev_us_trading_day(day)
        _hol = {d for d, v in self.state.data["holiday_detected"].items() if v}   # QA53 P6
        while prev_day in _hol:
            prev_day = prev_us_trading_day(prev_day)
        rows_today, src_today = fetch_nasdaq_earnings_raw(day)
        rows_prev, src_prev = fetch_nasdaq_earnings_raw(prev_day)

        candidates: dict[str, dict] = {}
        raw_matched: list[dict] = []

        for r in rows_prev:
            u = self.uni_by_norm.get(norm_ticker_key(r["symbol"]))
            if not u:
                continue
            raw_matched.append({**r, "matched_ticker": u["ticker"], "source": src_prev})
            if r["session"] == "amc":
                candidates[u["ticker"]] = {
                    "ticker": u["ticker"],
                    "excd": u["excd"],
                    "name": u["name"],
                    "announce_date": prev_day,
                    "session": "amc",
                    "raw_time": r["raw_time"],
                    "reaction_day": day,
                    "source": src_prev,
                }

        for r in rows_today:
            u = self.uni_by_norm.get(norm_ticker_key(r["symbol"]))
            if not u:
                continue
            raw_matched.append({**r, "matched_ticker": u["ticker"], "source": src_today})
            if r["session"] == "bmo":
                candidates[u["ticker"]] = {
                    "ticker": u["ticker"],
                    "excd": u["excd"],
                    "name": u["name"],
                    "announce_date": day,
                    "session": "bmo",
                    "raw_time": r["raw_time"],
                    "reaction_day": day,
                    "source": src_today,
                }

        cand_list = sorted(candidates.values(), key=lambda x: x["ticker"])
        self.state.data["earn_candidates"][day] = cand_list
        self.logger.write(
            now_et, "earn_gap", "earnings_calendar",
            day=day, prev_trading_day=prev_day,
            fetched_today=len(rows_today), fetched_prev=len(rows_prev),
            source_today=src_today, source_prev=src_prev,
            universe_matched=len(raw_matched),
            reaction_candidates=len(cand_list),
            candidates=cand_list,
            excluded_other=[x for x in raw_matched if x["session"] == "other"],
        )

        # 3) ① high52_rs: 전 거래일 마감 신호로 시가 매도·매수 주문 확정
        # 가장 최근 미처리 signal_day(보통 prev_day)를 찾는다.
        sell_list = self.state.data["pending_high52_sells"].pop(prev_day, None)
        if sell_list is None:
            # 직전 거래일 키가 다를 수 있으므로 오늘 이전 가장 최근 키 확인
            old_keys = [k for k in sorted(self.state.data["pending_high52_sells"].keys()) if k < day]
            if old_keys:
                sell_list = self.state.data["pending_high52_sells"].pop(old_keys[-1])
            else:
                sell_list = []

        for s in sell_list:
            tk = s["ticker"]
            pos = self.state.data["positions"]["high52_rs"].get(tk)
            if not pos or self._active_order_exists("high52_rs", tk, "sell"):
                continue
            oid = self.state.alloc_order_id()
            order = {
                "id": oid,
                "strategy": "high52_rs",
                "ticker": tk,
                "excd": pos["excd"],
                "side": "sell",
                "order_type": "MOO",
                "qty": pos["qty"],
                "ref_price": s.get("close"),
                "target_day": day,
                "reason": s.get("reason", "ma50_exit"),
                "status": "pending",
                "created_et": now_et.strftime("%Y-%m-%d %H:%M:%S"),
            }
            self.state.data["pending_orders"].append(order)
            self.logger.write(
                now_et, "high52_rs", "order",
                order_id=oid, side="sell", order_type="MOO",
                ticker=tk, qty=pos["qty"], ref_price=s.get("close"),
                reason=order["reason"],
            )

        buy_list = self.state.data["pending_high52_buys"].pop(prev_day, None)
        if buy_list is None:
            old_keys = [k for k in sorted(self.state.data["pending_high52_buys"].keys()) if k < day]
            if old_keys:
                buy_list = self.state.data["pending_high52_buys"].pop(old_keys[-1])
            else:
                buy_list = []

        # 126일 수익률 높은 순 (이미 정렬되어 있지만 재보장)
        buy_list.sort(key=lambda x: (-float(x.get("ret126") or 0.0), x["ticker"]))
        skip_buys = bool(self.state.data.get("skip_new_buys", {}).get(day))
        for b in buy_list:
            tk = b["ticker"]
            ref_px = float(b.get("close") or 0.0)
            if skip_buys:
                self._record_missed(now_et, "high52_rs", tk, "finalize_failed", ref_px,
                                    ret126_pct=b.get("ret126_pct"))
                continue
            if tk in self.state.data["positions"]["high52_rs"] or self._active_order_exists("high52_rs", tk, "buy"):
                continue
            if ref_px <= 0:
                self._record_missed(now_et, "high52_rs", tk, "invalid_ref_price", ref_px)
                continue
            qty = int(math.floor(CONFIG["target_slot_usd"] / ref_px))
            if qty <= 0:
                self._record_missed(
                    now_et, "high52_rs", tk, "qty_zero", ref_px,
                    ret126_pct=b.get("ret126_pct"),
                )
                continue
            if self._effective_pos_count("high52_rs") >= CONFIG["max_positions"]:
                self._record_missed(
                    now_et, "high52_rs", tk, "max_positions", ref_px,
                    ret126_pct=b.get("ret126_pct"),
                )
                continue
            avail_cash = round_cent(float(self.state.data["cash"]["high52_rs"]) - self._reserved_cash("high52_rs"))
            need_cash = round_cent(qty * ref_px * (1.0 + CONFIG["fee_rate"]))
            if need_cash > avail_cash:
                self._record_missed(
                    now_et, "high52_rs", tk, "insufficient_cash", ref_px,
                    need_cash=need_cash, avail_cash=avail_cash, ret126_pct=b.get("ret126_pct"),
                )
                continue
            oid = self.state.alloc_order_id()
            order = {
                "id": oid,
                "strategy": "high52_rs",
                "ticker": tk,
                "excd": b["excd"],
                "side": "buy",
                "order_type": "MOO",
                "qty": qty,
                "ref_price": ref_px,
                "target_day": day,
                "reason": "high52_rs_signal",
                "status": "pending",
                "created_et": now_et.strftime("%Y-%m-%d %H:%M:%S"),
                "meta": {"ret126_pct": b.get("ret126_pct"), "signal_day": b.get("signal_day")},
            }
            self.state.data["pending_orders"].append(order)
            self.logger.write(
                now_et, "high52_rs", "order",
                order_id=oid, side="buy", order_type="MOO",
                ticker=tk, qty=qty, ref_price=ref_px,
                est_cost=need_cash, ret126_pct=b.get("ret126_pct"),
                reason="high52_rs_signal",
            )

        self.state.mark_step_done(day, "morning_0830")
        self.state.save()

    # ── 장 시작 10분 뒤(ET 09:40~) SPY 오늘 시세로 휴장 자동 판별 ─────────────
    def check_market_open_via_spy(self, now_et: datetime) -> bool:
        """장 개장 여부 확인. 휴장으로 판정되면 False 반환."""
        day = now_et.strftime("%Y-%m-%d")
        if day in self.state.data["holiday_detected"]:
            return not self.state.data["holiday_detected"][day]
        sched = schedule_for_day(day)
        if hm_min(now_et) < sched["holiday_check_m"]:
            return True

        # KIS 일봉에서 오늘 날짜 확인 (없으면 1분봉도 확인)
        daily = self.kis.get_daily_page(SPY_EXCD, "SPY", bymd="")
        has_today = any(b["d"] == day for b in (daily or []))
        if not has_today:
            m_bars = self.kis.get_minute_bars(SPY_EXCD, "SPY", nrec=5)
            has_today = any(b["d"] == day for b in (m_bars or []))

        if not has_today:
            self.state.data["holiday_detected"][day] = True
            # QA53 P2: 목록에 없던 휴장일에 걸린 시가 주문은 다음 거래일 시가로 미룬다(안 그러면 영원히 대기·현금 묶임)
            nxt = next_us_trading_day(day)
            for o in self.state.data["pending_orders"]:
                if o.get("status") in ("pending", "fill_pending") and o["order_type"] == "MOO" and o["target_day"] == day:
                    o["target_day"] = nxt
                    o["status"] = "pending"
                    self.logger.write(now_et, o["strategy"], "order_moved", order_id=o["id"], ticker=o["ticker"],
                                      side=o["side"], from_day=day, to_day=nxt, reason="휴장 감지 — 다음 거래일 시가로")
            for s in STRATEGIES:
                self.logger.write(
                    now_et, s, "market_holiday",
                    day=day, reason="장 시작 10분 뒤에도 SPY 오늘 시세 없음 → 휴장으로 판정",
                )
            self.state.save()
            return False

        self.state.data["holiday_detected"][day] = False
        self.state.save()
        return True

    # ── 공식 시가 확인 (ET 09:31 이후: price-detail open + 오늘 날짜 검증) ─────
    def _fetch_official_open(self, excd: str, ticker: str, day: str) -> float | None:
        detail = self.kis.get_detail(excd, ticker)
        if detail and detail.get("t_rate"):
            self.state.data["last_fx_rate"] = detail["t_rate"]
        # price-detail에는 날짜 필드가 없으므로 dailyprice(또는 1분봉)로 오늘 날짜 여부 확인
        daily = self.kis.get_daily_page(excd, ticker, bymd="")
        today_bar = next((b for b in (daily or []) if b["d"] == day), None)
        if not today_bar:
            return None
        # 상세 시가는 「지금 오늘」 값 — 과거 날짜(--now 되돌려 시험)면 일봉 시가를 쓴다
        if day == datetime.now(ET_TZ).strftime("%Y-%m-%d") and detail and detail.get("open") and detail["open"] > 0:
            return float(detail["open"])
        return float(today_bar["o"]) if today_bar["o"] > 0 else None

    def step_fill_moo_orders(self, now_et: datetime) -> None:
        """ET 09:31 이후 대기 중인 MOO(시가) 주문을 공식 시가로 체결."""
        day = now_et.strftime("%Y-%m-%d")
        remaining: list[dict] = []
        changed = False
        for o in self.state.data["pending_orders"]:
            if o.get("status") != "pending" or o["order_type"] != "MOO" or o["target_day"] != day:
                remaining.append(o)
                continue
            open_px = self._fetch_official_open(o["excd"], o["ticker"], day)
            if not open_px or open_px <= 0:
                remaining.append(o)
                continue
            changed = True
            self.state.data.setdefault("open_fills", {}).setdefault(day, []).append({
                "strategy": o["strategy"], "ticker": o["ticker"], "excd": o["excd"],
                "price": float(open_px), "order_id": o["id"]})
            if o["side"] == "sell":
                self._execute_sell_fill(
                    now_et, o["strategy"], o["ticker"],
                    open_px, day, "MOO", o["reason"], order_id=o["id"],
                )
            else:
                self._execute_buy_fill(
                    now_et, o["strategy"], o["ticker"], o["excd"], o["qty"],
                    open_px, day, "MOO", o["reason"], meta=o.get("meta"), order_id=o["id"],
                )
        if changed:
            self.state.data["pending_orders"] = remaining
            self.state.save()

    # ── 장중 보유 종목 1분봉 감시 (ET 09:30 ~ 마감) ───────────────────────────
    def step_monitor_intraday(self, now_et: datetime) -> None:
        """보유 종목 1분봉 손절·익절 감시 — 종목마다 마지막으로 본 봉 뒤를 빠짐없이 본다(12-18 보고서4).
        예전에는 매번 최근 30개만 봐서 봇이 30분 넘게 멈추면 그사이 손절가를 놓칠 수 있었다.
        이어 받아도 못 덮은 구간은 event="monitor_gap"으로 남긴다."""
        day = now_et.strftime("%Y-%m-%d")
        sched = schedule_for_day(day)
        close_hhmmss = sched["close_hhmmss"]
        now_hhmm00 = now_et.strftime("%H%M") + "00"
        changed = False

        for strat in STRATEGIES:
            positions = list(self.state.data["positions"][strat].items())
            for tk, pos in positions:
                # 당일 종가 매수(MOC)는 장중 감시 대상 아님
                if pos["entry_date"] == day and pos["entry_type"] == "MOC":
                    continue
                # 첫 판정 봉: 오늘 시가 매수면 09:31봉부터(체결 다음 1분봉), 아니면 09:30봉부터
                start_excl = "093000" if pos["entry_date"] == day else "092959"
                last = pos.get("mon_last") or ""
                since = last[11:] if last[:10] == day and last[11:] > start_excl else start_excl
                bars, earliest = self.kis.get_minute_bars_since(pos["excd"], tk, day, since)
                if not bars:
                    continue
                # 못 덮은 구간 (받은 가장 이른 봉이 since 다음 1분보다 늦음)
                want = _hhmmss_add_min(since, 1) if since != "092959" else "093000"
                has_gap = bool(earliest and earliest != "000000" and earliest > want)
                fetch_failed = bool(getattr(self.kis, "last_minute_fetch_failed", False))
                if has_gap and fetch_failed:
                    # QA53 P3: 조회가 중간에 실패해 생긴 빈틈 — 판정은 받은 봉으로 하되 「봤음」 표시는 올리지 않는다
                    pass
                elif has_gap and pos.get("mon_gap_logged") != f"{day} {since}":
                    pos["mon_gap_logged"] = f"{day} {since}"
                    self.logger.write(
                        now_et, strat, "monitor_gap", ticker=tk, day=day,
                        gap_from=want, gap_to=earliest,
                        reason="1분봉 이어 받기로도 못 덮은 구간 — 이 사이 손절·익절은 판정 못 함",
                    )
                    changed = True

                stop_px = pos.get("stop_price")  # high52_rs: -10%
                tp_px = pos.get("tp_price")      # earn_gap: +20%
                done_upto = None
                for b in bars:
                    if b["xhms"] <= since or b["xhms"] >= close_hhmmss:
                        continue
                    if b["xhms"] < now_hhmm00:
                        done_upto = b["xhms"]   # 끝난 봉까지만 「봤음」으로 (지금 1분은 다음에 다시)
                    hit_sl = bool(stop_px is not None and b["l"] <= stop_px)
                    hit_tp = bool(tp_px is not None and b["h"] >= tp_px)
                    if not hit_sl and not hit_tp:
                        continue
                    # 같은 1분봉에 손절·익절 둘 다 → 손절 우선(보수적)
                    if hit_sl:
                        fill_px = b["o"] if b["o"] <= stop_px else stop_px
                        reason = "sl_intraday_both" if hit_tp else "sl_intraday"
                    else:
                        fill_px = b["o"] if b["o"] >= tp_px else tp_px
                        reason = "tp_intraday"

                    self._execute_sell_fill(
                        now_et, strat, tk, fill_px, day, "INTRADAY_1M", reason,
                        bar_info={"xhms": b["xhms"], "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"]},
                    )
                    changed = True
                    done_upto = None
                    break
                if done_upto and tk in self.state.data["positions"][strat] and not (has_gap and fetch_failed):
                    self.state.data["positions"][strat][tk]["mon_last"] = f"{day} {done_upto}"
                    changed = True

        if changed:
            self.state.save()

    def step_pre_close_1545(self, now_et: datetime) -> None:
        day = now_et.strftime("%Y-%m-%d")
        if self.state.step_done(day, "pre_close_1545"):
            return
        holiday_extra = {d for d, v in self.state.data["holiday_detected"].items() if v}
        checks_buy: list[dict] = []
        checks_sell: list[dict] = []

        # 1) ① high52_rs: 60거래일째 종가 청산
        for tk, pos in list(self.state.data["positions"]["high52_rs"].items()):
            held_days = count_us_trading_days(pos["entry_date"], day, holiday_extra=holiday_extra)
            if held_days >= CONFIG["high52_rs"]["max_hold_days"]:
                if not self._active_order_exists("high52_rs", tk, "sell"):
                    oid = self.state.alloc_order_id()
                    order = {
                        "id": oid, "strategy": "high52_rs", "ticker": tk, "excd": pos["excd"],
                        "side": "sell", "order_type": "MOC", "qty": pos["qty"],
                        "ref_price": pos["entry_price"], "target_day": day,
                        "reason": "max_hold_60d", "status": "pending",
                        "created_et": now_et.strftime("%Y-%m-%d %H:%M:%S"),
                    }
                    self.state.data["pending_orders"].append(order)
                    self.logger.write(
                        now_et, "high52_rs", "order",
                        order_id=oid, side="sell", order_type="MOC",
                        ticker=tk, qty=pos["qty"], hold_days=held_days, reason="max_hold_60d",
                    )

        # 2) ② earn_gap: 보유 종목 청산 (20거래일째 또는 15:45 가격 < 반응일 저가)
        for tk, pos in list(self.state.data["positions"]["earn_gap"].items()):
            held_days = count_us_trading_days(pos["entry_date"], day, holiday_extra=holiday_extra)
            detail = self.kis.get_detail(pos["excd"], tk)
            px_1545 = detail["last"] if (detail and detail.get("last")) else None
            rlow = pos.get("reaction_low")
            sell_reason = None
            if held_days >= CONFIG["earn_gap"]["max_hold_days"]:
                sell_reason = "max_hold_20d"
            elif px_1545 is not None and rlow is not None and px_1545 < rlow:
                sell_reason = "sl_close_1545"

            checks_sell.append({
                "ticker": tk,
                "px_1545": px_1545,
                "reaction_low": rlow,
                "hold_days": held_days,
                "triggered": sell_reason is not None,
                "reason": sell_reason,
            })

            if sell_reason and not self._active_order_exists("earn_gap", tk, "sell"):
                oid = self.state.alloc_order_id()
                order = {
                    "id": oid, "strategy": "earn_gap", "ticker": tk, "excd": pos["excd"],
                    "side": "sell", "order_type": "MOC", "qty": pos["qty"],
                    "ref_price": px_1545 or pos["entry_price"], "target_day": day,
                    "reason": sell_reason, "status": "pending",
                    "created_et": now_et.strftime("%Y-%m-%d %H:%M:%S"),
                }
                self.state.data["pending_orders"].append(order)
                self.logger.write(
                    now_et, "earn_gap", "order",
                    order_id=oid, side="sell", order_type="MOC",
                    ticker=tk, qty=pos["qty"], ref_price=px_1545,
                    reaction_low=rlow, hold_days=held_days, reason=sell_reason,
                )

        # 3) ② earn_gap: 반응일 신규 매수 판단 (SPY 필터 = 전날 종가 기준)
        prev_day = prev_us_trading_day(day)
        spy_info = compute_spy_filter(self.bars.load("SPY"), prev_day)
        cands = self.state.data["earn_candidates"].get(day) or []
        passed_cands: list[dict] = []

        for c in cands:
            tk, excd = c["ticker"], c["excd"]
            hist = [b for b in self.bars.load(tk) if b["d"] < day]
            if len(hist) < CONFIG["earn_gap"]["vol_ma_days"]:
                checks_buy.append({"ticker": tk, "passed": False, "note": "insufficient_bars"})
                continue
            prev_close = float(hist[-1]["c"])
            vol_ma20 = sum(float(b["v"]) for b in hist[-CONFIG["earn_gap"]["vol_ma_days"] :]) / CONFIG["earn_gap"]["vol_ma_days"]

            detail = self.kis.get_detail(excd, tk)
            if detail and detail.get("t_rate"):
                self.state.data["last_fx_rate"] = detail["t_rate"]
            daily = self.kis.get_daily_page(excd, tk, bymd="")
            today_bar = next((b for b in (daily or []) if b["d"] == day), None)
            if not detail or not today_bar or not detail.get("open") or not detail.get("last"):
                checks_buy.append({"ticker": tk, "passed": False, "note": "no_today_quote"})
                continue

            open_px = float(detail["open"])
            last_px = float(detail["last"])
            low_px = float(detail.get("low") or today_bar["l"])
            vol_1545 = int(detail.get("tvol") or today_bar["v"])
            gap_pct = (open_px / prev_close - 1.0) * 100.0 if prev_close > 0 else 0.0
            vol_ratio = (vol_1545 / vol_ma20) if vol_ma20 > 0 else 0.0
            cond_gap = gap_pct >= CONFIG["earn_gap"]["gap_min_pct"]
            cond_vol = vol_1545 >= vol_ma20 * CONFIG["earn_gap"]["vol_mult"]
            passed = bool(spy_info["bull"] and cond_gap and cond_vol)

            chk = {
                "ticker": tk, "excd": excd, "session": c.get("session"),
                "prev_close": round(prev_close, 4),
                "open": round(open_px, 4), "low_1545": round(low_px, 4), "last_1545": round(last_px, 4),
                "gap_pct": round(gap_pct, 2),
                "vol_1545": vol_1545, "vol_ma20": round(vol_ma20, 1), "vol_ratio": round(vol_ratio, 2),
                "spy_bull_prev": spy_info["bull"],
                "cond_gap": cond_gap, "cond_vol": cond_vol, "passed": passed,
            }
            checks_buy.append(chk)
            if passed:
                passed_cands.append(chk)

        # 갭 큰 순 정렬
        passed_cands.sort(key=lambda x: (-x["gap_pct"], x["ticker"]))
        self.state.data["earn_1545_checks"][day] = {"spy_prev": spy_info, "buys": checks_buy, "sells": checks_sell}
        self.state.data["daily_signals"].setdefault(day, {})["earn_gap"] = passed_cands
        self.logger.write(
            now_et, "earn_gap", "signal_1545",
            spy_prev=spy_info, candidate_count=len(cands), passed_count=len(passed_cands),
            passed=passed_cands, checks=checks_buy,
        )

        for pc in passed_cands:
            tk = pc["ticker"]
            ref_px = float(pc["last_1545"])
            if tk in self.state.data["positions"]["earn_gap"] or self._active_order_exists("earn_gap", tk, "buy"):
                continue
            qty = int(math.floor(CONFIG["target_slot_usd"] / ref_px)) if ref_px > 0 else 0
            if qty <= 0:
                self._record_missed(now_et, "earn_gap", tk, "qty_zero", ref_px, gap_pct=pc["gap_pct"])
                continue
            if self._effective_pos_count("earn_gap") >= CONFIG["max_positions"]:
                self._record_missed(now_et, "earn_gap", tk, "max_positions", ref_px, gap_pct=pc["gap_pct"])
                continue
            avail_cash = round_cent(float(self.state.data["cash"]["earn_gap"]) - self._reserved_cash("earn_gap"))
            need_cash = round_cent(qty * ref_px * (1.0 + CONFIG["fee_rate"]))
            if need_cash > avail_cash:
                self._record_missed(
                    now_et, "earn_gap", tk, "insufficient_cash", ref_px,
                    need_cash=need_cash, avail_cash=avail_cash, gap_pct=pc["gap_pct"],
                )
                continue
            oid = self.state.alloc_order_id()
            order = {
                "id": oid, "strategy": "earn_gap", "ticker": tk, "excd": pc["excd"],
                "side": "buy", "order_type": "MOC", "qty": qty,
                "ref_price": ref_px, "target_day": day,
                "reason": "earn_gap_signal", "status": "pending",
                "created_et": now_et.strftime("%Y-%m-%d %H:%M:%S"),
                "meta": {"reaction_low": pc["low_1545"], "gap_pct": pc["gap_pct"]},
            }
            self.state.data["pending_orders"].append(order)
            self.logger.write(
                now_et, "earn_gap", "order",
                order_id=oid, side="buy", order_type="MOC",
                ticker=tk, qty=qty, ref_price=ref_px,
                gap_pct=pc["gap_pct"], reaction_low=pc["low_1545"], reason="earn_gap_signal",
            )

        self.state.mark_step_done(day, "pre_close_1545")
        self.state.save()

    # ── ET 16:05 이후 (조기 폐장 13:05): 종가 주문 공식 종가 체결 ──────────────
    # ── 다음 거래일 ET 08:00: 전 거래일 확정 일봉으로 종가 체결·신호·성적표 (12-18 보고서4) ──
    def _yahoo_daily(self, ticker: str) -> dict[str, dict]:
        """야후 일봉 {날짜: {o, c}} — 체결가 대조용(실패하면 빈 dict, 체결은 KIS 값으로 그대로)."""
        cache = getattr(self, "_yahoo_cache", None)
        if cache is None:
            cache = self._yahoo_cache = {}
        if ticker in cache:
            return cache[ticker]
        out: dict[str, dict] = {}
        try:
            r = requests.get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker.replace('.', '-')}",
                params={"range": "1mo", "interval": "1d"},
                headers={"User-Agent": "Mozilla/5.0"}, timeout=10,
            )
            res = r.json()["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            for ts, o, c in zip(res["timestamp"], q["open"], q["close"]):
                if o is None or c is None:
                    continue
                d = datetime.fromtimestamp(ts, ET_TZ).strftime("%Y-%m-%d")
                out[d] = {"o": round(float(o), 4), "c": round(float(c), 4)}
        except Exception:  # noqa: BLE001
            out = {}
        cache[ticker] = out
        return out

    def _check_fill_vs_yahoo(self, now_et: datetime, strategy: str, ticker: str, day: str,
                             kind: str, fill_px: float, order_id=None) -> None:
        y = self._yahoo_daily(ticker).get(day)
        if not y:
            self.logger.write(now_et, strategy, "price_check", ticker=ticker, day=day, kind=kind,
                              fill_price=fill_px, price_check="skip", order_id=order_id)
            return
        ref = y["o"] if kind == "open" else y["c"]
        diff = (fill_px / ref - 1.0) * 100.0 if ref else 0.0
        ev = "price_mismatch" if abs(diff) > CONFIG["yahoo_check_pct"] else "price_check"
        self.logger.write(now_et, strategy, ev, ticker=ticker, day=day, kind=kind,
                          fill_price=fill_px, yahoo=ref, diff_pct=round(diff, 3),
                          price_check="mismatch" if ev == "price_mismatch" else "ok", order_id=order_id)

    def step_finalize_prev_day(self, now_et: datetime) -> bool:
        """전 거래일 확정 처리 — 끝났으면(또는 포기했으면) True. 오늘 08:30 시가 주문 확정은 이게 끝난 뒤에."""
        today = now_et.strftime("%Y-%m-%d")
        prev = prev_us_trading_day(today)
        holiday_extra = {d for d, v in self.state.data["holiday_detected"].items() if v}
        while prev in holiday_extra:
            prev = prev_us_trading_day(prev)
        # QA53 P2: 휴장으로 판정된 날에 걸린 주문 — 시가는 오늘 시가로 미루고 종가는 취소(영원히 대기·현금 묶임 방지)
        moved = False
        for o in self.state.data["pending_orders"]:
            if o.get("status") in ("pending", "fill_pending") and o["target_day"] < today and o["target_day"] in holiday_extra:
                moved = True
                if o["order_type"] == "MOO":
                    self.logger.write(now_et, o["strategy"], "order_moved", order_id=o["id"], ticker=o["ticker"],
                                      side=o["side"], from_day=o["target_day"], to_day=today, reason="그날 휴장 — 오늘 시가로")
                    o["target_day"], o["status"] = today, "pending"
                else:
                    o["status"] = "cancelled"
                    self.logger.write(now_et, o["strategy"], "cancel", order_id=o["id"], ticker=o["ticker"],
                                      side=o["side"], target_day=o["target_day"], reason="그날 휴장 — 종가 주문 취소")
        if moved:
            self.state.data["pending_orders"] = [o for o in self.state.data["pending_orders"] if o.get("status") != "cancelled"]
            self.state.save()
        if self.state.step_done(prev, "finalized"):
            return True
        cur_m = hm_min(now_et)
        last_try = self.state.data.setdefault("finalize_last_try", {}).get(prev, 0)
        if time.time() - last_try < CONFIG["finalize_retry_sec"] and cur_m < CONFIG["finalize_deadline_m"]:
            return False
        self.state.data["finalize_last_try"][prev] = time.time()

        spy_page = self.kis.get_daily_page(SPY_EXCD, "SPY", bymd="")
        if not any(b["d"] == prev for b in (spy_page or [])):
            if cur_m < CONFIG["finalize_deadline_m"]:
                self.state.save()
                return False
            for s_ in STRATEGIES:
                self.logger.write(now_et, s_, "error", day=prev,
                                  reason=f"ET {now_et.strftime('%H:%M')}까지 {prev} 확정 일봉을 못 받음 — 종가 체결·신호는 다음 실행 때, 오늘 신규 시가 매수는 건너뜀")
            self.state.data.setdefault("skip_new_buys", {})[today] = True
            # QA53 P2: 그날이 목록에 없던 휴장일이었을 수 있다 — 그날 시가 주문은 오늘 시가로 미룬다(09:20 < 09:31 체결)
            for o in self.state.data["pending_orders"]:
                if o.get("status") in ("pending", "fill_pending") and o["order_type"] == "MOO" and o["target_day"] == prev:
                    o["target_day"], o["status"] = today, "pending"
                    self.logger.write(now_et, o["strategy"], "order_moved", order_id=o["id"], ticker=o["ticker"],
                                      side=o["side"], from_day=prev, to_day=today,
                                      reason="그날 확정 일봉 없음(휴장일 수 있음) — 오늘 시가로")
            # QA53 P1: 포기했으면 끝난 것으로 표시 — 안 그러면 45초마다 다시 조회·오류 기록이 쌓였다.
            # 남은 종가 주문은 다음 거래일 확정 때(target_day ≤ 그날 전 거래일) 체결되고, 이날 신호만 빠진다.
            self.state.mark_step_done(prev, "finalized")
            self.state.mark_step_done(prev, "finalize_failed")
            self.state.save()
            return True   # 08:30 단계는 진행(청산 주문은 나감), 신규 매수만 건너뜀

        # 1) 전 거래일(또는 그 전) 종가·못 끝난 시가 주문을 확정 일봉으로 체결
        still: list[dict] = []
        filled: list[tuple] = []
        # QA53 P2: SPY 일봉이 그 뒤 날짜는 있는데 그날만 없으면 그날은 휴장(목록에 없던) — 그날 시가 주문은 오늘로 미루고
        # 종가 주문은 취소(현금이 묶이지 않게)
        spy_days = {b["d"] for b in (spy_page or [])}
        for o in self.state.data["pending_orders"]:
            td = o["target_day"]
            if (o.get("status") in ("pending", "fill_pending") and td <= prev and td not in spy_days
                    and spy_days and min(spy_days) < td < max(spy_days)):
                self.state.data["holiday_detected"][td] = True
                if o["order_type"] == "MOO":
                    o["target_day"], o["status"] = today, "pending"
                    self.logger.write(now_et, o["strategy"], "order_moved", order_id=o["id"], ticker=o["ticker"],
                                      side=o["side"], from_day=td, to_day=today, reason="그날 휴장(SPY 일봉 없음) — 오늘 시가로")
                else:
                    o["status"] = "cancelled"
                    self.logger.write(now_et, o["strategy"], "cancel", order_id=o["id"], ticker=o["ticker"],
                                      side=o["side"], target_day=td, reason="그날 휴장(SPY 일봉 없음) — 종가 주문 취소")
        self.state.data["pending_orders"] = [o for o in self.state.data["pending_orders"] if o.get("status") != "cancelled"]
        for o in self.state.data["pending_orders"]:
            if o.get("status") not in ("pending", "fill_pending") or o["target_day"] > prev:
                still.append(o)
                continue
            if o["order_type"] == "MOO" and o["target_day"] == today:
                still.append(o)
                continue
            page = self.kis.get_daily_page(o["excd"], o["ticker"], bymd="")
            bar = next((b for b in (page or []) if b["d"] == o["target_day"]), None)
            if not bar or bar["c"] <= 0:
                still.append(o)
                # QA53 P5: 못 받으면 조용히 남지 않게 기록 (다음 거래일 확정 때 다시)
                self.logger.write(now_et, o["strategy"], "fill_delayed", order_id=o["id"], ticker=o["ticker"],
                                  order_type=o["order_type"], target_day=o["target_day"],
                                  reason="확정 일봉을 못 받음(조회 실패 또는 그날 거래 없음) — 다음 확정 때 다시")
                continue
            kind = "open" if o["order_type"] == "MOO" else "close"
            px = float(bar["o"] if kind == "open" else bar["c"])
            meta = dict(o.get("meta") or {})
            if o["strategy"] == "earn_gap" and o["side"] == "buy":
                meta["reaction_low"] = float(bar["l"])
            reason = o["reason"] + ("" if o["order_type"] == "MOC" else "_backfill")
            if o["side"] == "sell":
                ok = self._execute_sell_fill(now_et, o["strategy"], o["ticker"], px, o["target_day"],
                                             o["order_type"], reason, order_id=o["id"])
            else:
                ok = self._execute_buy_fill(now_et, o["strategy"], o["ticker"], o["excd"], o["qty"], px,
                                            o["target_day"], o["order_type"], reason, meta=meta, order_id=o["id"])
            if ok:
                filled.append((o["strategy"], o["ticker"], o["target_day"], kind, px, o["id"]))
        self.state.data["pending_orders"] = still

        # 2) 전 거래일 시가 체결(09:31에 상세 시가로 한 것)도 확정 일봉·야후와 대조
        for f in self.state.data.get("open_fills", {}).pop(prev, []):
            filled.append((f["strategy"], f["ticker"], prev, "open", f["price"], f.get("order_id")))
            page = self.kis.get_daily_page(f["excd"], f["ticker"], bymd="")
            bar = next((b for b in (page or []) if b["d"] == prev), None)
            if bar and bar["o"] > 0 and abs(f["price"] / bar["o"] - 1.0) * 100 > CONFIG["yahoo_check_pct"]:
                self.logger.write(now_et, f["strategy"], "price_mismatch", ticker=f["ticker"], day=prev, kind="open",
                                  fill_price=f["price"], kis_daily_open=bar["o"], order_id=f.get("order_id"),
                                  reason="09:31 상세 시가 ≠ 확정 일봉 시가")
        for st_, tk, d_, kind, px, oid in filled:
            self._check_fill_vs_yahoo(now_et, st_, tk, d_, kind, px, order_id=oid)

        # 3) 일봉 갱신 → 신호(①)·50일선 청산 후보 → 전날 성적표
        self.step_eod_update_and_signals(now_et, day=prev)
        self.state.mark_step_done(prev, "finalized")
        self.state.save()
        return True

    # ── ET 16:10~16:40: 일봉 갱신 → 신호 계산 → 15:45 vs 종가 대조 → report.md ─
    def step_eod_update_and_signals(self, now_et: datetime, day: str | None = None) -> None:
        """day(신호일) 일봉 갱신 → 신호 계산 → report.md. 12-18부터 다음 거래일 ET 08:00 step_finalize_prev_day가
        확정 일봉으로 부른다(장 마감 직후 KIS 일봉은 애프터마켓이 섞인 덜 끝난 값)."""
        today = now_et.strftime("%Y-%m-%d")
        day = day or today
        excl = today if today != day else None
        if self.state.step_done(day, "eod_signals"):
            return

        ts_et = now_et.strftime("%Y-%m-%d %H:%M:%S")
        ok_cnt = 0
        failed: list[str] = []
        spy_ok = False

        if not self.skip_bar_update:
            # 1) SPY 일봉 1회 갱신
            spy_page = self.kis.get_daily_page(SPY_EXCD, "SPY", bymd="")
            if spy_page:
                self.bars.merge_append("SPY", SPY_EXCD, spy_page, ts_et, exclude_date=excl)
                spy_ok = any(b["d"] == day for b in spy_page)
            else:
                failed.append("SPY")

            # 2) 대상 547종목 일봉 1회씩 갱신
            for item in self.universe:
                tk, excd = item["ticker"], item["excd"]
                page = self.kis.get_daily_page(excd, tk, bymd="")
                if page:
                    self.bars.merge_append(tk, excd, page, ts_et, exclude_date=excl)
                    ok_cnt += 1
                else:
                    failed.append(tk)
        else:
            spy_bars = self.bars.load("SPY")
            spy_ok = any(b["d"] == day for b in spy_bars)
            ok_cnt = len(self.universe)

        # 3) SPY 필터 및 ① high52_rs 신호 계산
        spy_info = compute_spy_filter(self.bars.load("SPY"), day)
        sig_res = compute_high52_rs_signals(self.universe, self.bars, day, spy_info)

        self.state.data["last_bar_update"] = {
            "day": day,
            "updated_et": ts_et,
            "skip_bar_update": self.skip_bar_update,
            "ok": ok_cnt,
            "fail": len(failed),
            "failed_tickers": failed[:30],
            "spy_ok": spy_ok,
            "spy_date": spy_info["date"],
            "spy_close": spy_info["close"],
            "spy_sma200": spy_info["sma200"],
            "spy_bull": spy_info["bull"],
        }

        # 다음 날 시가 매수 후보 저장 (이미 보유 중 종목은 제외)
        held_h52 = set(self.state.data["positions"]["high52_rs"].keys())
        new_buys = [b for b in sig_res["buy_signals"] if b["ticker"] not in held_h52]
        self.state.data["pending_high52_buys"][day] = new_buys
        self.state.data["daily_signals"].setdefault(day, {})["high52_rs"] = sig_res["buy_signals"]

        # 보유 종목 종가 < 50일선 → 다음 거래일 시가 청산 후보 저장
        ma_sells: list[dict] = []
        for tk, pos in self.state.data["positions"]["high52_rs"].items():
            m_info = sig_res["sma50_map"].get(tk)
            if m_info and m_info["below_sma50"]:
                ma_sells.append({
                    "ticker": tk,
                    "close": m_info["close"],
                    "sma50": m_info["sma50"],
                    "reason": "ma50_exit",
                })
        self.state.data["pending_high52_sells"][day] = ma_sells

        self.logger.write(
            now_et, "high52_rs", "eod_signals",
            day=day,
            bars_ok=ok_cnt, bars_fail=len(failed),
            spy=spy_info,
            rs_cutoff=sig_res["rs_cutoff"],
            rs_cutoff_pct=sig_res["rs_cutoff_pct"],
            rs_valid_count=sig_res["rs_valid_count"],
            signal_count=len(sig_res["buy_signals"]),
            new_buy_count=len(new_buys),
            ma50_exit_count=len(ma_sells),
            signals=sig_res["buy_signals"],
            ma50_exits=ma_sells,
        )

        # 4) ② earn_gap: 15:45 판단 vs 실제 종가·일봉 거래량 차이 집계
        self._audit_earn_1545_vs_close(now_et, day)

        # 5) 환율 갱신 (보고서 원화 환산용, 아직 없으면 SPY detail 1회 조회)
        if not self.state.data.get("last_fx_rate"):
            d_spy = self.kis.get_detail(SPY_EXCD, "SPY")
            if d_spy and d_spy.get("t_rate"):
                self.state.data["last_fx_rate"] = d_spy["t_rate"]

        # 6) 하루 성적표 report.md 작성
        self.write_daily_report(now_et, day, sig_res)

        self.state.mark_step_done(day, "eod_signals")
        self.state.save()

    def _audit_earn_1545_vs_close(self, now_et: datetime, day: str) -> None:
        chk = self.state.data["earn_1545_checks"].get(day)
        if not chk:
            return
        missed_buys, false_buys, missed_sells, false_sells = [], [], [], []
        spy_bull_prev = bool((chk.get("spy_prev") or {}).get("bull"))

        for b in chk.get("buys") or []:
            tk = b.get("ticker")
            bars = self.bars.load(tk)
            tbar = next((x for x in reversed(bars) if x["d"] == day), None)
            if not tbar or not b.get("vol_ma20") or not b.get("prev_close"):
                continue
            final_gap = (tbar["o"] / b["prev_close"] - 1.0) * 100.0
            final_pass = bool(
                spy_bull_prev
                and final_gap >= CONFIG["earn_gap"]["gap_min_pct"]
                and tbar["v"] >= b["vol_ma20"] * CONFIG["earn_gap"]["vol_mult"]
            )
            p1545 = bool(b.get("passed"))
            if final_pass and not p1545:
                missed_buys.append({"ticker": tk, "vol_1545": b.get("vol_1545"), "vol_close": tbar["v"], "gap_pct": round(final_gap, 2)})
            elif p1545 and not final_pass:
                false_buys.append({"ticker": tk, "vol_1545": b.get("vol_1545"), "vol_close": tbar["v"], "gap_pct": round(final_gap, 2)})

        for s in chk.get("sells") or []:
            tk = s.get("ticker")
            rlow = s.get("reaction_low")
            if rlow is None or s.get("reason") == "max_hold_20d":
                continue
            bars = self.bars.load(tk)
            tbar = next((x for x in reversed(bars) if x["d"] == day), None)
            if not tbar:
                continue
            final_sl = tbar["c"] < rlow
            sl_1545 = (s.get("reason") == "sl_close_1545")
            if final_sl and not sl_1545:
                missed_sells.append({"ticker": tk, "px_1545": s.get("px_1545"), "close": tbar["c"], "reaction_low": rlow})
            elif sl_1545 and not final_sl:
                false_sells.append({"ticker": tk, "px_1545": s.get("px_1545"), "close": tbar["c"], "reaction_low": rlow})

        summary = {
            "missed_buys": missed_buys,
            "false_buys": false_buys,
            "missed_sells": missed_sells,
            "false_sells": false_sells,
        }
        self.state.data["earn_vs_close"][day] = summary
        self.logger.write(now_et, "earn_gap", "audit_1545_vs_close", day=day, **summary)

    # ── 일일 성적표 report.md 작성 ─────────────────────────────────────────────
    def write_daily_report(self, now_et: datetime, day: str, sig_res: dict | None = None) -> Path:
        now_kst = now_et.astimezone(KST_TZ)
        fx = self.state.data.get("last_fx_rate")
        bu = self.state.data.get("last_bar_update") or {}
        holiday_extra = {d for d, v in self.state.data["holiday_detected"].items() if v}

        def _fmt_krw(usd: float) -> str:
            return f" (약 {usd * fx:,.0f}원)" if fx else ""

        lines: list[str] = []
        lines.append(f"# 미국 모의투자 일일 성적표 ({day} ET)")
        lines.append("")
        lines.append(
            f"- 작성 시각: ET `{now_et.strftime('%Y-%m-%d %H:%M:%S')}` / KST `{now_kst.strftime('%Y-%m-%d %H:%M:%S')}`"
            + (" · **[DRY-RUN]**" if self.dry_run else "")
        )
        if fx:
            lines.append(f"- 참고 환율(KIS): `1 USD = {fx:,.2f} KRW` (계좌 계산은 USD 기준, 원화는 보고서 참고용)")
        spy_str = f"SPY `{bu.get('spy_date', '-')}` 종가 `${bu.get('spy_close', '-')}` vs 200일선 `${bu.get('spy_sma200', '-')}` → **{'ON (매수 허용)' if bu.get('spy_bull') else 'OFF (신규 매수 중단)'}**"
        lines.append(f"- 시장 필터: {spy_str}")
        lines.append(f"- 일봉 갱신: 성공 `{bu.get('ok', 0)}` / 실패 `{bu.get('fail', 0)}` (SPY: `{bu.get('spy_ok', False)}`)")
        lines.append("")

        # 전략별 요약표
        lines.append("## 1. 전략별 손익 요약")
        lines.append("| 전략 | 배정($) | 현금($) | 보유평가($) | 총자산($) | 오늘 실현($ / %) | 평가손익($ / %) | 누적 손익($ / %) | 청산건수 | 승률 |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")

        tot_start = tot_cash = tot_eval = tot_day_real = tot_unreal = tot_all_pnl = 0.0
        pos_details: dict[str, list[dict]] = {}

        for strat in STRATEGIES:
            start_c = float(self.state.data["start_cash"][strat])
            cash = float(self.state.data["cash"][strat])
            day_real = float((self.state.data["daily_realized_pnl"].get(day) or {}).get(strat) or 0.0)
            eval_val = 0.0
            cost_val = 0.0
            rows = []
            for tk, pos in sorted(self.state.data["positions"][strat].items()):
                bars = [b for b in self.bars.load(tk) if b["d"] <= day]
                last_c = float(bars[-1]["c"]) if bars else float(pos["entry_price"])
                mv = round_cent(last_c * pos["qty"])
                cb = float(pos["cost_basis"])
                upnl = round_cent(mv - cb)
                upct = (upnl / cb * 100.0) if cb > 0 else 0.0
                eval_val = round_cent(eval_val + mv)
                cost_val = round_cent(cost_val + cb)
                rows.append({
                    **pos, "last_price": round(last_c, 4), "market_val": mv,
                    "unreal_pnl": upnl, "unreal_pct": round(upct, 2),
                    "hold_days": count_us_trading_days(pos["entry_date"], day, holiday_extra=holiday_extra),
                })
            pos_details[strat] = rows
            equity = round_cent(cash + eval_val)
            unreal = round_cent(eval_val - cost_val)
            unreal_pct = (unreal / cost_val * 100.0) if cost_val > 0 else 0.0
            day_real_pct = (day_real / start_c * 100.0) if start_c > 0 else 0.0
            cum_pnl = round_cent(equity - start_c)
            cum_pct = (cum_pnl / start_c * 100.0) if start_c > 0 else 0.0

            closed = self.state.data["closed_trades"][strat]
            n_closed = len(closed)
            wins = sum(1 for t in closed if float(t.get("pnl") or 0) > 0)
            wr = f"{wins / n_closed * 100.0:.1f}%" if n_closed > 0 else "-"

            tot_start += start_c
            tot_cash += cash
            tot_eval += eval_val
            tot_day_real += day_real
            tot_unreal += unreal
            tot_all_pnl += cum_pnl

            lines.append(
                f"| `{strat}` | ${start_c:,.2f} | ${cash:,.2f} | ${eval_val:,.2f} | ${equity:,.2f}{_fmt_krw(equity)} | "
                f"${day_real:+,.2f} ({day_real_pct:+.2f}%) | ${unreal:+,.2f} ({unreal_pct:+.2f}%) | "
                f"${cum_pnl:+,.2f} ({cum_pct:+.2f}%) | {n_closed} | {wr} |"
            )

        tot_eq = round_cent(tot_cash + tot_eval)
        tot_pct = (tot_all_pnl / tot_start * 100.0) if tot_start > 0 else 0.0
        lines.append(
            f"| **합계** | **${tot_start:,.2f}** | **${tot_cash:,.2f}** | **${tot_eval:,.2f}** | "
            f"**${tot_eq:,.2f}{_fmt_krw(tot_eq)}** | **${tot_day_real:+,.2f}** | **${tot_unreal:+,.2f}** | "
            f"**${tot_all_pnl:+,.2f} ({tot_pct:+.2f}%)** | - | - |"
        )
        lines.append("")

        # 보유 종목 목록
        lines.append("## 2. 현재 보유 종목")
        for strat in STRATEGIES:
            rows = pos_details[strat]
            lines.append(f"### `{strat}` ({len(rows)}/{CONFIG['max_positions']}종목)")
            if not rows:
                lines.append("- 보유 종목 없음")
            else:
                lines.append("| 티커 | 수량 | 매수일 | 매수가($) | 종가($) | 평가손익($) | 수익률 | 보유일 | 손절/익절가 |")
                lines.append("|---|---:|---|---:|---:|---:|---:|---:|---|")
                for r in rows:
                    lvl = f"SL ${r['stop_price']:.2f}" if r.get("stop_price") else f"TP ${r.get('tp_price', 0):.2f} / 저가 ${r.get('reaction_low') or 0:.2f}"
                    lines.append(
                        f"| {r['ticker']} | {r['qty']} | {r['entry_date']} | {r['entry_price']:.2f} | "
                        f"{r['last_price']:.2f} | {r['unreal_pnl']:+,.2f} | {r['unreal_pct']:+.2f}% | {r['hold_days']}일 | {lvl} |"
                    )
            lines.append("")

        # 오늘 신호 & 못 산 신호
        lines.append("## 3. 오늘 신호 및 못 산 신호 (`missed`)")
        h52_sigs = (self.state.data["daily_signals"].get(day) or {}).get("high52_rs") or []
        if sig_res:
            lines.append(f"### ① `high52_rs` 장 마감 신호 (RS 상위 20% 기준: `{sig_res.get('rs_cutoff_pct')}%`, 유효 `{sig_res.get('rs_valid_count')}`종목) — {len(h52_sigs)}종목")
        else:
            lines.append(f"### ① `high52_rs` 장 마감 신호 — {len(h52_sigs)}종목")
        if h52_sigs:
            lines.append("| 순위 | 티커 | 거래소 | 종가($) | 직전252일 최고($) | 거래량비(50일) | 126일 수익률 |")
            lines.append("|---:|---|---|---:|---:|---:|---:|")
            for idx, s in enumerate(h52_sigs, 1):
                lines.append(
                    f"| {idx} | {s['ticker']} | {s['excd']} | {s['close']:.2f} | {s['high252_prev']:.2f} | "
                    f"{s['vol_ratio']:.2f}x | {s['ret126_pct']:+.2f}% |"
                )
        else:
            lines.append("- 신호 없음")
        lines.append("")

        eg_sigs = (self.state.data["daily_signals"].get(day) or {}).get("earn_gap") or []
        lines.append(f"### ② `earn_gap` 15:45 통과 신호 — {len(eg_sigs)}종목")
        if eg_sigs:
            for s in eg_sigs:
                lines.append(f"- `{s['ticker']}` ({s.get('session')}): 갭 `{s['gap_pct']:+.2f}%`, 거래량 `{s['vol_ratio']:.2f}x`, 15:45가 `${s['last_1545']:.2f}`")
        else:
            lines.append("- 신호 없음")
        lines.append("")

        missed_day = self.state.data["daily_missed"].get(day) or {}
        lines.append("### 못 산 신호 (`missed`)")
        any_missed = False
        for strat in STRATEGIES:
            mlist = missed_day.get(strat) or []
            for m in mlist:
                any_missed = True
                lines.append(f"- `{strat}` `{m['ticker']}`: 이유=`{m['reason']}`, 기준가=`{m.get('ref_price')}`")
        if not any_missed:
            lines.append("- 없음")
        lines.append("")

        # earn_gap 15:45 vs 종가 차이 감사
        evc = self.state.data["earn_vs_close"].get(day)
        if evc:
            lines.append("## 4. `earn_gap` 15:45 판단 vs 실제 종가 차이")
            lines.append(
                f"- 놓친 매수(15:45 미달→종가 충족): `{len(evc['missed_buys'])}`건 | "
                f"잘못 들어간 매수: `{len(evc['false_buys'])}`건 | "
                f"놓친 종가 손절: `{len(evc['missed_sells'])}`건 | "
                f"잘못 낸 종가 손절: `{len(evc['false_sells'])}`건"
            )
            lines.append("")

        rpath = self.state_dir / day / "report.md"
        rpath.parent.mkdir(parents=True, exist_ok=True)
        with open(rpath, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return rpath

    # ── 단일 주기 실행 ──────────────────────────────────────────────────────────
    def run_cycle(self, now_et: datetime) -> None:
        day = now_et.strftime("%Y-%m-%d")
        d_obj = now_et.date()

        if not is_us_trading_day(d_obj):
            log.info("[%s ET] 미국 휴장일/주말 — 건너뜀", now_et.strftime("%Y-%m-%d %H:%M"))
            return

        cur_m = hm_min(now_et)
        sched = schedule_for_day(day)

        # 0) ET 08:00 이후: 전 거래일 확정 일봉으로 종가 체결·신호·성적표 (12-18 보고서4)
        finalized = True
        if cur_m >= CONFIG["finalize_m"]:
            finalized = self.step_finalize_prev_day(now_et)

        # 1) ET 08:30 이후: 실적 일정 + 시가 주문 확정 (전날 확정이 끝난 뒤 — 신호가 거기서 나옴)
        if cur_m >= 8 * 60 + 30 and finalized:
            self.step_morning_0830(now_et)

        # 2) ET 09:40 이후: SPY 오늘 시세로 휴장 자동 확인
        if cur_m >= sched["holiday_check_m"]:
            if not self.check_market_open_via_spy(now_et):
                return

        # 3) ET 09:31 이후: 시가 주문(MOO) 체결
        if cur_m >= sched["moo_fill_m"]:
            self.step_fill_moo_orders(now_et)

        # 4) 정규장(09:30 ~ 마감): 보유 종목 1분봉 손절·익절 감시
        if sched["open_m"] <= cur_m <= sched["close_m"] + 2:
            self.step_monitor_intraday(now_et)

        # 5) ET 15:45 (조기 폐장 12:45) 이후: 실적 갭 매수 + 종가 청산 판단
        if cur_m >= sched["pre_close_m"]:
            self.step_pre_close_1545(now_et)

        # 6) 종가 주문(MOC) 체결·신호 계산·성적표는 장 마감 직후 하지 않는다 — 그때 KIS 일봉은 애프터마켓이
        #    섞인 덜 끝난 값(12-18 확인). 다음 거래일 ET 08:00 step_finalize_prev_day가 확정 일봉으로 한다.

    # ── 초기 300거래일 일봉 채우기 (--init-bars) ───────────────────────────────
    def init_bars(self, force: bool = False) -> dict:
        now_kst = datetime.now(KST_TZ)
        if is_kr_bot_hours(now_kst):
            msg = f"국내 봇 실행 시간대(KST 07:50~20:10, 현재 {now_kst.strftime('%H:%M')})이므로 --init-bars를 건너뜁니다."
            print(msg, flush=True)
            return {"skipped": True, "reason": msg}

        now_et = datetime.now(ET_TZ)
        real_today_et = now_et.strftime("%Y-%m-%d")
        sched = schedule_for_day(real_today_et)
        # 현재 미국 정규장 진행 중이면 오늘 미완성 봉은 제외하고 전 거래일 확정 봉까지만 저장
        exclude_today = real_today_et if (is_us_trading_day(now_et.date()) and hm_min(now_et) < sched["close_m"]) else None

        targets = [{"ticker": "SPY", "excd": SPY_EXCD, "name": "SPY"}] + self.universe
        target_bars = CONFIG["init_target_bars"]
        t0 = time.time()
        ok = 0
        cached = 0
        failed: list[str] = []

        print(
            f"[init-bars] 시작: 총 {len(targets)}종목 (목표 {target_bars}거래일, 미완성 제외일={exclude_today or '없음'})",
            flush=True,
        )
        for idx, item in enumerate(targets, 1):
            if _STOP:
                break
            tk, excd = item["ticker"], item["excd"]
            if not force:
                existing = self.bars.load(tk)
                if len(existing) >= target_bars - 10:
                    cached += 1
                    continue
            bars = self.kis.fetch_daily_history(excd, tk, target_bars=target_bars, exclude_date=exclude_today)
            if not bars:
                # 1회 재시도
                time.sleep(1.0)
                bars = self.kis.fetch_daily_history(excd, tk, target_bars=target_bars, exclude_date=exclude_today)
            if bars:
                self.bars.save(tk, excd, bars, datetime.now(ET_TZ).strftime("%Y-%m-%d %H:%M:%S"))
                ok += 1
            else:
                failed.append(tk)

            if idx % 50 == 0 or idx == len(targets):
                elapsed = time.time() - t0
                print(
                    f"[init-bars] 진행 {idx}/{len(targets)} (수집={ok}, 기존={cached}, 실패={len(failed)}, "
                    f"경과={elapsed:.1f}초, KIS호출={self.kis.call_count})",
                    flush=True,
                )

        elapsed = round(time.time() - t0, 1)
        meta = {
            "completed_et": datetime.now(ET_TZ).strftime("%Y-%m-%d %H:%M:%S"),
            "completed_kst": datetime.now(KST_TZ).strftime("%Y-%m-%d %H:%M:%S"),
            "total": len(targets),
            "fetched": ok,
            "cached": cached,
            "failed_count": len(failed),
            "failed_tickers": failed,
            "excluded_intraday_date": exclude_today,
            "kis_calls": self.kis.call_count,
            "elapsed_sec": elapsed,
        }
        self.bars_dir.mkdir(parents=True, exist_ok=True)
        with open(self.bars_dir / "_init_meta.json", "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        print(f"[init-bars] 완료: {json.dumps(meta, ensure_ascii=False)}", flush=True)
        return meta


# ── 메인 루프 & CLI ─────────────────────────────────────────────────────────────
def is_within_active_window(now_et: datetime) -> bool:
    if not is_us_trading_day(now_et.date()):
        return False
    sh, sm = CONFIG["active_start_hm"]
    eh, em = CONFIG["active_end_hm"]
    cur = hm_min(now_et)
    return (sh * 60 + sm) <= cur <= (eh * 60 + em)


def seconds_until_next_window(now_et: datetime) -> float:
    sh, sm = CONFIG["active_start_hm"]
    d = now_et.date()
    cand = datetime(d.year, d.month, d.day, sh, sm, tzinfo=ET_TZ)
    if now_et >= cand or not is_us_trading_day(d):
        d = d + timedelta(days=1)
        while not is_us_trading_day(d):
            d += timedelta(days=1)
        cand = datetime(d.year, d.month, d.day, sh, sm, tzinfo=ET_TZ)
    return max(5.0, (cand - now_et).total_seconds())


def main() -> int:
    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    parser = argparse.ArgumentParser(description="미국 모의투자 봇 (high52_rs + earn_gap)")
    parser.add_argument("--init-bars", action="store_true", help="547종목+SPY 최근 300거래일 KIS 일봉 초기화 후 종료")
    parser.add_argument("--force-init", action="store_true", help="--init-bars 시 기존 파일도 강제 재수집")
    parser.add_argument("--dry-run", action="store_true", help="모의시험 모드 (기본 상태 디렉터리: logs/paperlab_us_dry/)")
    parser.add_argument("--state-dir", type=str, default=None, help="상태·로그 저장 디렉터리")
    parser.add_argument("--bars-dir", type=str, default=None, help="일봉 저장 디렉터리 (기본 logs/paperlab_us/bars)")
    parser.add_argument("--once", action="store_true", help="한 주기만 실행 후 종료")
    parser.add_argument("--now", type=str, default=None, help="ET 가짜 시각 ('YYYY-MM-DD HH:MM', 시세는 진짜 KIS)")
    parser.add_argument("--exit-outside", action="store_true", help="ET 08:20~16:45 범위 밖이면 즉시 종료")
    parser.add_argument("--interval", type=float, default=CONFIG["loop_interval_sec"], help="반복 주기(초, 기본 45)")
    parser.add_argument("--skip-bar-update", action="store_true", help="장 마감 일봉 갱신 생략(이미 저장된 일봉으로만 신호 계산)")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if not kis.enabled():
        log.error("KIS 키가 설정되어 있지 않습니다.")
        return 1

    bot = UsPaperBot(
        dry_run=args.dry_run,
        state_dir=Path(args.state_dir) if args.state_dir else None,
        bars_dir=Path(args.bars_dir) if args.bars_dir else None,
        skip_bar_update=args.skip_bar_update,
    )

    if args.init_bars:
        bot.init_bars(force=args.force_init)
        return 0

    if args.once or args.now:
        now_et = parse_now_arg(args.now)
        if args.exit_outside and not is_within_active_window(now_et):
            log.info("[%s ET] 활성 시간(08:20~16:45) 밖 — --exit-outside 종료", now_et.strftime("%Y-%m-%d %H:%M"))
            return 0
        bot.run_cycle(now_et)
        return 0

    interval = max(30.0, min(60.0, float(args.interval)))
    log.info("미국 모의투자 봇 시작 (dry_run=%s, state_dir=%s, interval=%.0fs)", args.dry_run, bot.state_dir, interval)

    while not _STOP:
        now_et = datetime.now(ET_TZ)
        if not is_within_active_window(now_et):
            if args.exit_outside:
                log.info("[%s ET] 활성 시간 밖 — 종료", now_et.strftime("%Y-%m-%d %H:%M"))
                break
            wait_s = min(seconds_until_next_window(now_et), 300.0)
            log.info("[%s ET] 활성 시간 밖 — %.0f초 대기", now_et.strftime("%Y-%m-%d %H:%M"), wait_s)
            for _ in range(int(wait_s)):
                if _STOP:
                    break
                time.sleep(1.0)
            continue

        try:
            bot.run_cycle(now_et)
        except Exception as e:
            log.exception("주기 실행 오류: %s", e)

        for _ in range(int(interval)):
            if _STOP:
                break
            time.sleep(1.0)

    log.info("미국 모의투자 봇 정상 종료")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
