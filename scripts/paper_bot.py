#!/usr/bin/env python3
"""scripts/paper_bot_next.py — 모의투자 실무 테스트 봇 (한 계좌 1억 + 6전략 통합 + 전략 꼬리표)

- 한 프로세스가 6개 전략을 함께 돌린다:
  ① cond_next_open (단타·단스 조건검색 → 다음 날 시가 동시호가, 1,000만)
  ② gap_pullback   (09:00~09:30 갭상승 눌림 매수, +4% 익절 / -2% 손절 / 15:10~15:15 정리, 1,000만)
  ③ close_to_open  (15:20 종가 매수 → 다음 날 넥스트 -2% 손절 / 시가 매도, 1,000만)
  ④ leader_open    (전날 주도주 선별 → 다음 날 시가 매수, +4% 익절 / -2% 손절 / 15:10~15:15 정리, 1,000만; 예외: ③·⑤ 밤샘 보유 종목은 같은 시가에 별도 수량으로 중복 매수 허용)
  ⑤ flow_evening   (18:00~19:00 수급 상위 → 19:00~20:00 애프터 지정가 → 다음 날 넥스트 +3%/-1.5% / 시가 매도, 1,000만)
  ⑥ swing_accum    (전날 스윙·스중·멀티 + 최근 10일 기관+외국인 순매수 > 0 → 3분할 매집, 5,000만)
- 계좌 하나(1억 원)를 전략별 고정 배정 금액(단타 ①~⑤ 각 1,000만, ⑥ 5,000만)으로 나누어 관리한다.
- 같은 종목을 두 전략이 동시에 보유·미체결하지 않게 막고, 매도는 그 전략이 산 수량만 낸다.
- 모든 주문은 order_id → strategy 꼬리표를 state.json·JSONL에 저장한다(서버 API·DB 무변경).
- 못 산 신호(돈·종목 수·주문 상한)를 event="missed"로 하루 종목당 1회 기록한다.
- KIS 부담 줄이기: 후보 선별은 /api/kr-stocks(네이버 캐시) 등으로 하고,
  /api/paper/quote/<code>는 실제 주문 직전 종목에만 호출하며 동시 2종목 이하(120초 창)·같은 종목 10초 간격을 지킨다.
- 하루 주문 상한: 전략별 매수 각 10건(매도는 상한 없음) + 전체 주문 100건 시 새 매수 비상 정지, 연속 오류 5회 시 그날 중단.
- 밤새 남은 당일 정리 종목(②·④, entry_day < 오늘)은 다음 거래일 08:40~08:59 시가 시장가(놓치면 09:00~15:19 정규장 시장가)로 즉시 정리.
- 실행 시간: 평일 08:00~20:05.
- app.py·paper.py·kis.py를 import하지 않고 기존 HTTP API만 사용한다.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import requests

# ── 전략·안전 설정 묶음 (docs/paper-bot-rules.md 기준) ─────────────────────────
CONFIG: dict = {
    "start_cash": 100_000_000,        # 새 회차 시작 자금 (1억 원 — 6전략 1억으로 변경)
    "reset_reason": "6전략 1억으로 변경",
    "max_daily_buys_per_strategy": 10,# 전략별 하루 최대 매수 건수 (①~⑥ 각각 10건, 매도는 상한 없음)
    "max_daily_orders_total": 100,    # 하루 전체 주문(매수+매도) 비상 정지 상한 — 도달 시 새 매수만 중단
    "max_consecutive_errors": 5,      # 연속 오류 5회 시 그날 멈춤
    "max_concurrent_quotes": 2,       # 동시 /api/paper/quote 종목 상한 (2개 이하)
    "quote_focus_window_sec": 120.0,  # 서버 _pp_focus 유지 시간(2분)에 맞춘 동시 quote 창(초)
    "quote_min_interval_sec": 10.0,   # 같은 종목 /api/paper/quote 최소 호출 간격(초)
    "active_start": "08:00",          # 평일 봇 활성 시작 시각
    "active_end": "20:05",            # 평일 봇 활성 종료 시각
    "loop_interval_sec": 15.0,        # 장중 기본 반복 주기(초)
    "idle_interval_sec": 60.0,        # 장 밖 대기 주기(초)
    "http_timeout_sec": 10.0,         # 서버 API 타임아웃(초)
    "market_order_buffer": 0.025,     # 시장가 매수 수량 산정 시 안전 버퍼(2.5%)
    "fee_rate": 0.00015,              # 수수료율 0.015% (수량 추정용)

    "cond_next_open": {
        "allocated_cash": 10_000_000, # 전략 배정 금액 (1,000만 원)
        "max_positions": 5,           # 전략 내 최대 보유 종목 수
        "slot_fraction": 0.20,        # 전략 예산 중 종목당 비중 (1/5)
        "allowed_kinds": ("단타", "단스"),
        "entry_start": "08:40",       # 시가 동시호가 매수 시작
        "entry_end": "08:59",         # 시가 동시호가 매수 마감
        "take_profit_pct": 5.0,       # 익절 지정가 (+5%)
        "stop_loss_pct": -3.0,        # 손절 감시 (-3% → 시장가)
        "max_hold_trading_days": 5,   # 최대 보유 거래일 (5거래일 경과 시 종가 정리)
        "eod_close_start": "15:20",   # 만기 종가 동시호가 매도 시작
        "eod_close_end": "15:29",     # 만기 종가 동시호가 매도 마감
        "history_days": 10,           # 전날 조건검색 이력 조회 일수
        "min_price": 1000,            # 최소 주가 필터(원)
    },

    "gap_pullback": {
        "allocated_cash": 10_000_000, # 전략 배정 금액 (1,000만 원)
        "max_positions": 5,           # 전략 내 최대 보유 종목 수
        "slot_fraction": 0.20,        # 전략 예산 중 종목당 비중 (1/5)
        "entry_start": "09:00",       # 갭상승 눌림 매수 시작
        "entry_end": "09:30",         # 갭상승 눌림 매수 마감(이후 미체결 매수 취소)
        "gap_min_pct": 2.0,           # 시가 갭상승 하한 (+2%)
        "gap_max_pct": 15.0,          # 시가 갭상승 상한 (+15%)
        "pullback_pct": -2.0,         # 시가 대비 눌림 지정가 매수 (-2%)
        "take_profit_pct": 4.0,       # 익절 지정가 (+4%, 12-15 추가)
        "stop_loss_pct": -2.0,        # 매수 평단 대비 손절 (-2%)
        "flatten_start": "15:10",     # 당일 15:15 전 정리 시작 시각
        "flatten_deadline": "15:15",  # 당일 정리 목표 마감 시각
        "candidate_cap": 15,          # /api/kr-stocks 1차 후보 상한 (quote는 실제 주문 직전 최대 2종목만)
        "min_trading_value": 1_000_000_000,  # 1차 후보 최소 거래대금(원, 09:05 전 1/5 완화)
        "min_price": 1000,            # 최소 주가 필터(원)
        "prefilter_chg_min": 0.5,     # 1차 필터 등락률 하한(%)
        "prefilter_chg_max": 22.0,    # 1차 필터 등락률 상한(%)
    },

    "close_to_open": {
        "allocated_cash": 10_000_000, # 전략 배정 금액 (1,000만 원)
        "max_positions": 5,           # 전략 내 최대 보유 종목 수
        "slot_fraction": 0.20,        # 전략 예산 중 종목당 비중 (1/5)
        "nxt_pre_start": "08:00",     # 다음 날 넥스트 프리마켓 손절 감시 시작
        "nxt_pre_end": "08:50",       # 다음 날 넥스트 프리마켓 종료(미만)
        "nxt_stop_loss_pct": -2.0,    # 넥스트 프리마켓 손절 (-2%, 12-15 추가)
        "scan_start": "15:15",        # 강한 종목 선별 시작 (/api/kr-stocks 전용)
        "scan_end": "15:19",          # 강한 종목 선별 마감
        "buy_start": "15:20",         # 종가 동시호가 매수 시작
        "buy_end": "15:28",           # 종가 동시호가 매수 마감
        "sell_start": "08:40",        # 다음 날 시가 동시호가 매도 시작
        "sell_end": "08:59",          # 다음 날 시가 동시호가 매도 마감
        "fallback_sell_end": "09:10", # 08:59까지 미매도 시 정규장 초반 시장가 정리 한도
        "chg_min_pct": 3.0,           # 당일 등락률 하한 (+3%)
        "chg_max_pct": 10.0,          # 당일 등락률 상한 (+10%)
        "candidate_cap": 15,          # 거래대금 상위 후보 상한
        "min_price": 1000,            # 최소 주가 필터(원)
    },

    "leader_open": {
        "allocated_cash": 10_000_000, # 전략 배정 금액 (1,000만 원)
        "max_positions": 5,           # 전략 내 최대 보유 종목 수
        "slot_fraction": 0.20,        # 전략 예산 중 종목당 비중 (1/5)
        "scan_start": "15:31",        # 전날 주도주 후보 저장 시작
        "scan_end": "20:00",          # 전날 주도주 후보 저장 마감
        "top_value_rank": 30,         # 거래대금 상위 30개 중 필터
        "chg_min_pct": 5.0,           # 등락률 +5% 이상
        "chg_max_pct": 29.0,          # 등락률 +29% 이상(상한가 근처) 제외
        "min_price": 1000,            # 최소 주가 필터(원)
        "entry_start": "08:40",       # 다음 거래일 시가 동시호가 매수 시작
        "entry_end": "08:59",         # 다음 거래일 시가 동시호가 매수 마감
        "take_profit_pct": 4.0,       # 익절 지정가 (+4%)
        "stop_loss_pct": -2.0,        # 손절 시장가 (-2%)
        "flatten_start": "15:10",     # 당일 15:15 전 정리 시작 시각
        "flatten_deadline": "15:15",  # 당일 정리 목표 마감 시각
    },

    "flow_evening": {
        "allocated_cash": 10_000_000, # 전략 배정 금액 (1,000만 원)
        "max_positions": 5,           # 전략 내 최대 보유 종목 수
        "slot_fraction": 0.20,        # 전략 예산 중 종목당 비중 (1/5)
        "scan_start": "18:00",        # 저녁 수급 후보 선정 시작
        "scan_end": "19:00",          # 저녁 수급 후보 선정 마감
        "top_value_pool": 40,         # /api/kr-stocks 거래대금 상위 40개로 좁힌 뒤 수급 조회
        "candidate_cap": 15,          # 선정 후보 저장 상한
        "min_price": 1000,            # 최소 주가 필터(원)
        "buy_start": "19:00",         # 애프터마켓 지정가 매수 시작
        "buy_end": "19:59",           # 애프터마켓 지정가 매수 마감
        "reprice_hm": "19:55",        # 미체결 매수 1회 가격 정정 시각
        "nxt_pre_start": "08:00",     # 다음 날 넥스트 프리마켓 감시 시작
        "nxt_pre_end": "08:50",       # 다음 날 넥스트 프리마켓 종료(미만)
        "nxt_take_profit_pct": 3.0,   # 넥스트 프리마켓 익절 지정가 (+3%)
        "nxt_stop_loss_pct": -1.5,    # 넥스트 프리마켓 손절 시장가 (-1.5%)
        "sell_start": "08:40",        # 다음 날 시가 동시호가 매도 시작
        "sell_end": "08:59",          # 다음 날 시가 동시호가 매도 마감
        "fallback_sell_end": "09:10", # 08:59까지 미매도 시 정규장 초반 시장가 정리
    },

    "swing_accum": {
        "allocated_cash": 50_000_000, # 전략 배정 금액 (5,000만 원)
        "max_positions": 10,          # 전략 내 최대 보유 종목 수
        "max_stock_budget": 5_000_000,# 종목당 최대 투입 금액 (500만 원)
        "tranches": 3,                # 3번 나눠 매집
        "allowed_kinds": ("스윙", "스중", "멀티"),
        "investor_days": 10,          # 최근 10거래일 기관+외국인 순매수 합계 > 0
        "entry_start": "08:40",       # 다음 날 시가 동시호가 매수/매도 시작
        "entry_end": "08:59",         # 다음 날 시가 동시호가 매수/매도 마감
        "ma_scan_start": "15:31",     # 장 마감 뒤 일봉 20·60일선 계산 시작
        "ma_scan_end": "20:00",       # 장 마감 뒤 일봉 20·60일선 계산 마감
        "ma_short": 20,               # 20일선
        "ma_long": 60,                # 60일선
        "add_ma20_min_pct": 100.0,    # 2·3차 추가 매수: 종가가 20일선의 100~102%
        "add_ma20_max_pct": 102.0,
        "add_profit_min_pct": 5.0,    # 2·3차 추가 매수: 또는 평균 매수가 +5% 초과
        "take_profit_pct": 20.0,      # 익절 +20% 절반 매도
        "stop_loss_pct": -10.0,       # 손절 -10% 장중 시장가 전량
        "max_hold_trading_days": 60,  # 최대 보유 기한 60거래일
        "history_days": 10,           # 전날 조건검색 이력 조회 일수
        "min_price": 1000,            # 최소 주가 필터(원)
    },
}

STRATEGIES = (
    "cond_next_open",
    "gap_pullback",
    "close_to_open",
    "leader_open",
    "flow_evening",
    "swing_accum",
)
SWING_STRATEGIES = ("swing_accum",)
SHORT_TERM_STRATEGIES = tuple(s for s in STRATEGIES if s not in SWING_STRATEGIES)
INTRADAY_ONLY_STRATEGIES = ("gap_pullback", "leader_open")
LEADER_OVERLAP_OWNERS = frozenset(("close_to_open", "flow_evening"))

KST = timezone(timedelta(hours=9))
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL_COND_DB = os.path.join(ROOT_DIR, "data", "cond_hits.sqlite")
PAPER_HEADERS = {"X-StockView": "paper", "Content-Type": "application/json"}
_PREF_RE = re.compile(r"우[A-Z]?$|우\(전환\)$")

_STOP = False


def _on_signal(signum, _frame):
    global _STOP
    _STOP = True


# ── 호가·시간·종목 유틸 ───────────────────────────────────────────────────────
def tick_size(price: float) -> int:
    """국내 주식 호가 단위 (2023-01 개편 기준)."""
    for lim, t in ((2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100), (500000, 500)):
        if price < lim:
            return t
    return 1000


def round_tick(price: float, mode: str = "down", lower: int | None = None, upper: int | None = None) -> int:
    """가격을 국내 호가 단위에 맞춰 내림/올림/반올림하고 상·하한가 범위로 제한한다."""
    p = max(1.0, float(price))
    t = tick_size(p)
    if mode == "up":
        out = int(((int(p) + t - 1) // t) * t)
        if out < p:
            out += tick_size(out)
    elif mode == "nearest":
        out = int(round(p / t) * t)
    else:
        out = int((int(p) // t) * t)
    if out <= 0:
        out = t
    if lower and out < lower:
        lt = tick_size(lower)
        out = ((int(lower) + lt - 1) // lt) * lt
    if upper and out > upper:
        ut = tick_size(upper)
        out = (int(upper) // ut) * ut
    t2 = tick_size(out)
    if out % t2:
        out = (out // t2) * t2
    return max(1, int(out))


def parse_hm(hm: str) -> int:
    h, m = hm.split(":")
    return int(h) * 60 + int(m)


def parse_server_now(now_str: str | None) -> datetime:
    if now_str:
        try:
            return datetime.strptime(now_str[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
        except ValueError:
            pass
    return datetime.now(KST)


def count_trading_days(entry_day: str, today: str) -> int:
    """entry_day 다음 날부터 today까지 평일(월~금) 수."""
    if not entry_day or entry_day >= today:
        return 0
    try:
        d0 = datetime.strptime(entry_day[:10], "%Y-%m-%d").date()
        d1 = datetime.strptime(today[:10], "%Y-%m-%d").date()
    except ValueError:
        return 0
    days = 0
    cur = d0 + timedelta(days=1)
    while cur <= d1:
        if cur.weekday() < 5:
            days += 1
        cur += timedelta(days=1)
    return days


def is_common_stock(row: dict) -> bool:
    """보통주 판별: kind == 'stock'(ETF·ETN 제외) + 우선주(코드 끝자리 0 아님 또는 이름 끝 '우') 제외."""
    if (row.get("kind") or "") != "stock":
        return False
    code = str(row.get("code") or "").strip()
    name = str(row.get("name") or "").strip()
    return len(code) == 6 and code.isdigit() and code[-1] == "0" and not _PREF_RE.search(name)


def ticker_for_code(code: str, kr_by_code: dict[str, dict]) -> str:
    """6자리 종목코드 → /api/chart/<ticker>용 티커 (005930.KS / 196170.KQ)."""
    row = kr_by_code.get(code) or {}
    t = str(row.get("ticker") or "").strip()
    if t and ("." in t):
        return t
    mkt = str(row.get("market") or "").upper()
    suffix = ".KQ" if mkt == "KOSDAQ" else ".KS"
    return f"{code}{suffix}"


def norm_ymd(raw: str | None) -> str:
    """'2026.12.14' 또는 '20261214' → '2026-12-14'."""
    s = str(raw or "").strip()
    if not s:
        return ""
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return s.replace(".", "-")[:10]


def summarize_quote(q: dict | None) -> dict:
    """JSONL 기록 및 슬리피지 분석용 시세 스냅숏 요약."""
    if not isinstance(q, dict):
        return {}
    pr = q.get("price") or {}
    tr = q.get("trade") or {}
    bk = q.get("book") or {}
    asks = bk.get("asks") or []
    bids = bk.get("bids") or []
    ask1 = int(asks[0][0]) if asks and asks[0] else None
    bid1 = int(bids[0][0]) if bids and bids[0] else None
    last = tr.get("price") or pr.get("price")
    spread_bps = None
    if ask1 and bid1 and ask1 > 0 and bid1 > 0:
        mid = (ask1 + bid1) / 2.0
        spread_bps = round((ask1 - bid1) / mid * 10000.0, 2)
    return {
        "venue": q.get("venue"),
        "price": int(last) if last else None,
        "krx_price": int(pr["price"]) if pr.get("price") else None,
        "open": int(pr["open"]) if pr.get("open") else None,
        "high": int(pr["high"]) if pr.get("high") else None,
        "low": int(pr["low"]) if pr.get("low") else None,
        "prev_close": int(pr["prev_close"]) if pr.get("prev_close") else None,
        "upper": int(pr["upper"]) if pr.get("upper") else None,
        "lower": int(pr["lower"]) if pr.get("lower") else None,
        "rate": pr.get("rate"),
        "vol": pr.get("vol"),
        "ask1": ask1,
        "bid1": bid1,
        "spread_bps": spread_bps,
        "nxt": q.get("nxt"),
        "phase": (q.get("phase") or {}).get("id"),
    }


def extract_nxt_price(q: dict | None) -> tuple[int, int | None, int | None, int | None, int | None]:
    """넥스트 프리마켓 quote에서 (nxt_last, bid1, ask1, lower, upper) 추출.
    quote.price는 KRX(J) 기준이므로 넥스트 체결가(venue=='NX'의 trade.price 또는 book.bids[0][0])를 우선 사용한다."""
    if not isinstance(q, dict):
        return 0, None, None, None, None
    pr = q.get("price") or {}
    tr = q.get("trade") or {}
    bk = q.get("book") or {}
    asks = bk.get("asks") or []
    bids = bk.get("bids") or []
    ask1 = int(asks[0][0]) if asks and asks[0] else None
    bid1 = int(bids[0][0]) if bids and bids[0] else None
    lower = int(pr.get("lower") or 0) or None
    upper = int(pr.get("upper") or 0) or None
    nxt_last = 0
    if q.get("venue") == "NX":
        if tr.get("venue") in (None, "NX") and tr.get("price"):
            nxt_last = int(tr["price"])
        elif bk.get("venue") in (None, "NX") and bk.get("price"):
            nxt_last = int(bk["price"])
        elif bid1:
            nxt_last = int(bid1)
    return nxt_last, bid1, ask1, lower, upper


def is_safe_test_base(base_url: str) -> bool:
    """5001 및 원격 서버에는 절대 reset을 보내지 않기 위한 안전 검사."""
    u = urlparse(base_url)
    host = (u.hostname or "").lower()
    port = u.port or (443 if u.scheme == "https" else 80)
    return host in ("127.0.0.1", "localhost", "::1") and port != 5001


def _prune_day_dict(d: dict, keep: int = 14) -> None:
    """날짜 키(YYYY-MM-DD) 딕셔너리가 무한히 커지지 않게 최근 keep일만 유지."""
    if len(d) <= keep:
        return
    for k in sorted(d.keys())[:-keep]:
        d.pop(k, None)


# ── JSONL 로거 & 통합 봇 상태 (logs/paperlab/state.json) ───────────────────────
class JsonlLogger:
    def __init__(self, log_dir: str, dry_run: bool):
        self.log_dir = log_dir
        self.dry_run = dry_run

    def path_for(self, day: str, strategy: str) -> str:
        return os.path.join(self.log_dir, day, f"{strategy}.jsonl")

    def write(self, server_now: datetime, strategy: str, event: str, **fields) -> dict:
        day = server_now.strftime("%Y-%m-%d")
        path = self.path_for(day, strategy)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        rec = {
            "ts": server_now.strftime("%Y-%m-%d %H:%M:%S"),
            "wall_ts": round(time.time(), 3),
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


class BotState:
    """단일 계좌 6전략 통합 상태 (기존 3전략 state.json을 읽어도 새 전략 키가 없어도 깨지지 않게 보완)."""

    def __init__(self, path: str):
        self.path = path
        self.data = self._blank()
        self._load()

    @staticmethod
    def _blank() -> dict:
        return {
            "round_id": None,
            "start_cash": int(CONFIG["start_cash"]),
            "order_strategy": {},          # str(order_id) -> strategy
            "order_meta": {},              # str(order_id) -> {strategy, code, name, side, otype, price, est_price, qty, session, day, tag?}
            "strategy_positions": {s: {} for s in STRATEGIES},   # strategy -> {code: {qty, cost, avg, entry_day, name}}
            "strategy_realized_pnl": {s: 0 for s in STRATEGIES}, # strategy -> 누적 실현손익(원)
            "strategy_buy_fees": {s: 0 for s in STRATEGIES},     # strategy -> 누적 매수 수수료(원)
            "seen_fill_ids": [],           # 처리 완료한 fill id
            "daily_buys": {},              # YYYY-MM-DD -> {strategy: 당일 매수 건수}
            "halt_buys_logged": {},        # YYYY-MM-DD -> True (전체 100건 비상 정지 halt_buys 하루 1회 기록)
            "consecutive_errors": {"day": "", "count": 0, "halted": False, "last_error": ""},
            "selected_close": {},          # YYYY-MM-DD -> ③ 후보 리스트
            "selected_leader": {},         # YYYY-MM-DD -> ④ 전날 주도주 후보 리스트
            "selected_flow": {},           # YYYY-MM-DD -> ⑤ 저녁 수급 후보 리스트
            "gap_attempted": {},           # YYYY-MM-DD -> [code, ...]
            "close_attempted": {},         # YYYY-MM-DD -> [code, ...]
            "cond_attempted": {},          # YYYY-MM-DD -> [code, ...]
            "leader_attempted": {},        # YYYY-MM-DD -> [code, ...]
            "flow_attempted": {},          # YYYY-MM-DD -> [code, ...]
            "flow_repriced": {},           # YYYY-MM-DD -> [code, ...] (19:55 1회 정정 완료)
            "swing_attempted": {},         # YYYY-MM-DD -> [code, ...] (당일 시가 매수 시도)
            "swing_meta": {},              # code -> {tranches_filled, tranche_order_ids, tranche_days, half_tp_done, entry_day}
            "swing_ma": {},                # YYYY-MM-DD -> {code: {day, close, ma20, ma60, bars}}
            "swing_next_actions": {},      # YYYY-MM-DD -> {code: {action, reason, close, ma20, ma60}}
            "swing_inv_daily": {},         # code -> {YYYY-MM-DD: {foreign, institution}} (10거래일 누적용)
            "nxt_cache": {},               # YYYY-MM-DD -> {code: bool}
            "missed_seen": {},             # YYYY-MM-DD -> ["strategy:code", ...]
        }

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                blank = self._blank()
                for k, default in blank.items():
                    if k in loaded and isinstance(loaded[k], type(default)):
                        self.data[k] = loaded[k]
                # 기존 state.json에 새 전략 키가 없어도 안전하게 채움
                for s in STRATEGIES:
                    self.data["strategy_positions"].setdefault(s, {})
                    self.data["strategy_realized_pnl"].setdefault(s, 0)
                    self.data["strategy_buy_fees"].setdefault(s, 0)
                if "round_id" in loaded:
                    self.data["round_id"] = loaded["round_id"]
                if "start_cash" in loaded and loaded["start_cash"]:
                    self.data["start_cash"] = int(loaded["start_cash"])
        except (OSError, ValueError):
            pass

    def reset_for_round(self, round_id: int | None, start_cash: int):
        """새 회차가 시작되면 이전 회차의 포지션·주문 꼬리표·실현손익·스윙 메타를 초기화한다."""
        self.data["round_id"] = round_id
        self.data["start_cash"] = int(start_cash or CONFIG["start_cash"])
        self.data["order_strategy"] = {}
        self.data["order_meta"] = {}
        self.data["strategy_positions"] = {s: {} for s in STRATEGIES}
        self.data["strategy_realized_pnl"] = {s: 0 for s in STRATEGIES}
        self.data["strategy_buy_fees"] = {s: 0 for s in STRATEGIES}
        self.data["seen_fill_ids"] = []
        self.data["swing_meta"] = {}
        self.data["swing_next_actions"] = {}

    def save(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        for k in (
            "daily_buys", "halt_buys_logged", "selected_close", "selected_leader",
            "selected_flow", "gap_attempted", "close_attempted", "cond_attempted",
            "leader_attempted", "flow_attempted", "flow_repriced", "swing_attempted",
            "swing_ma", "swing_next_actions", "nxt_cache", "missed_seen",
        ):
            if isinstance(self.data.get(k), dict):
                _prune_day_dict(self.data[k], keep=14)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)


# ── 서버 API 클라이언트 (기존 HTTP API만 사용 + 동시 quote 2종목 상한) ──────────
class PaperApiClient:
    def __init__(self, base: str, cond_base: str | None = None):
        self.base = base.rstrip("/")
        self.cond_base = (cond_base or base).rstrip("/")
        self.timeout = float(CONFIG["http_timeout_sec"])
        self.quote_gap = float(CONFIG["quote_min_interval_sec"])
        self.focus_window = float(CONFIG["quote_focus_window_sec"])
        self.max_quotes = int(CONFIG["max_concurrent_quotes"])
        self.sess = requests.Session()
        self._quote_cache: dict[str, tuple[float, dict]] = {}
        self._active_quotes: dict[str, float] = {}   # code -> 마지막 실제 quote 호출 monotonic 시각 (120초 창)
        self._step_quote_codes: set[str] = set()     # 이번 step에서 quote한 종목 집합
        self._kr_stocks_cache: tuple[float, list[dict]] = (0.0, [])

    def begin_step(self):
        self._step_quote_codes = set()
        self._prune_active_quotes()

    def _prune_active_quotes(self):
        now_m = time.monotonic()
        expired = [c for c, ts in self._active_quotes.items() if (now_m - ts) >= self.focus_window]
        for c in expired:
            del self._active_quotes[c]

    def active_quote_codes(self) -> list[str]:
        self._prune_active_quotes()
        return sorted(self._active_quotes.keys())

    def can_quote(self, code: str) -> bool:
        """동시에 quote하는 종목이 max_concurrent_quotes(2개) 이하인지 검사."""
        self._prune_active_quotes()
        if code not in self._step_quote_codes and len(self._step_quote_codes) >= self.max_quotes:
            return False
        if code not in self._active_quotes and len(self._active_quotes) >= self.max_quotes:
            return False
        return True

    def get_state(self) -> dict:
        r = self.sess.get(f"{self.base}/api/paper/state", timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def reset_round(self, amount: int) -> dict:
        if not is_safe_test_base(self.base):
            raise RuntimeError(f"안전 차단: 5001 또는 외부 서버({self.base})에는 reset을 보내지 않습니다.")
        r = self.sess.post(
            f"{self.base}/api/paper/reset",
            headers=PAPER_HEADERS,
            json={"amount": int(amount)},
            timeout=self.timeout,
        )
        r.raise_for_status()
        return r.json()

    def get_quote(
        self, code: str, name: str = "", session: str | None = None, force: bool = False
    ) -> tuple[dict | None, bool, str | None]:
        """실제 주문 직전 종목만 /api/paper/quote/<code> 조회 (동시 2종목 이하 + 10초 캐시).
        반환: (quote_dict, from_cache, cap_reason)."""
        now_m = time.monotonic()
        cache_key = f"{code}:{session or ''}"
        cached = self._quote_cache.get(cache_key)
        if not force and cached and (now_m - cached[0]) < self.quote_gap:
            return cached[1], True, None
        if not self.can_quote(code):
            return None, False, f"동시 quote 상한({self.max_quotes}종목/{int(self.focus_window)}초) 도달: {self.active_quote_codes()}"
        params = {}
        if name:
            params["name"] = name[:40]
        if session:
            params["session"] = session
        r = self.sess.get(f"{self.base}/api/paper/quote/{code}", params=params, timeout=self.timeout)
        r.raise_for_status()
        d = r.json()
        now_m2 = time.monotonic()
        self._quote_cache[cache_key] = (now_m2, d)
        self._active_quotes[code] = now_m2
        self._step_quote_codes.add(code)
        return d, False, None

    def place_order(
        self, code: str, name: str, side: str, otype: str, price: int | None, qty: int, session: str
    ) -> tuple[int, dict]:
        payload = {
            "code": code,
            "name": name[:40],
            "side": side,
            "otype": otype,
            "price": price,
            "qty": int(qty),
            "session": session,
        }
        r = self.sess.post(
            f"{self.base}/api/paper/order",
            headers=PAPER_HEADERS,
            json=payload,
            timeout=self.timeout,
        )
        try:
            body = r.json()
        except ValueError:
            body = {"error": r.text[:200]}
        return r.status_code, body

    def cancel_order(self, order_id: int) -> tuple[int, dict]:
        r = self.sess.post(
            f"{self.base}/api/paper/cancel",
            headers=PAPER_HEADERS,
            json={"id": int(order_id)},
            timeout=self.timeout,
        )
        try:
            body = r.json()
        except ValueError:
            body = {"error": r.text[:200]}
        return r.status_code, body

    def get_kr_stocks(self, ttl: float = 20.0) -> list[dict]:
        now_m = time.monotonic()
        if self._kr_stocks_cache[1] and (now_m - self._kr_stocks_cache[0]) < ttl:
            return self._kr_stocks_cache[1]
        r = self.sess.get(f"{self.base}/api/kr-stocks", timeout=self.timeout)
        r.raise_for_status()
        rows = r.json()
        if isinstance(rows, list):
            self._kr_stocks_cache = (now_m, rows)
            return rows
        return []

    def get_cond_history(self, days: int = 10) -> list[dict]:
        r = self.sess.get(f"{self.cond_base}/api/cond-search/history", params={"days": days}, timeout=self.timeout)
        r.raise_for_status()
        d = r.json()
        return d if isinstance(d, list) else []

    def get_cond_state(self) -> dict:
        r = self.sess.get(f"{self.cond_base}/api/cond-search", timeout=self.timeout)
        r.raise_for_status()
        d = r.json()
        return d if isinstance(d, dict) else {}

    def get_kr_flow(self, code: str) -> tuple[dict | None, str]:
        """종목 수급(/api/kr-flow/<code>): base 우선, KIS 없거나 실패 시 cond_base(집 서버) 읽기 전용 폴백."""
        for label, host in (("base", self.base), ("cond_base", self.cond_base)):
            if label == "cond_base" and self.cond_base == self.base:
                continue
            try:
                r = self.sess.get(f"{host}/api/kr-flow/{code}", timeout=max(self.timeout, 15.0))
                if r.status_code == 200:
                    d = r.json()
                    if isinstance(d, dict) and not d.get("error"):
                        return d, label
            except Exception:
                continue
        return None, "none"

    def get_kr_investor(self, code: str) -> tuple[list[dict], str]:
        """종목 최근 5일 투자자별 순매수(/api/kr-investor/<code>, 네이버 캐시): base 우선, 실패 시 cond_base 폴백."""
        for label, host in (("base", self.base), ("cond_base", self.cond_base)):
            if label == "cond_base" and self.cond_base == self.base:
                continue
            try:
                r = self.sess.get(f"{host}/api/kr-investor/{code}", timeout=self.timeout)
                if r.status_code == 200:
                    d = r.json()
                    if isinstance(d, list) and d:
                        return d, label
            except Exception:
                continue
        return [], "none"

    def get_kr_short(self, code: str) -> tuple[dict | None, str]:
        """종목 수급 보조(/api/kr-short/<code> — d1/d5/d20 합계): base 우선, 실패 시 cond_base 폴백."""
        for label, host in (("base", self.base), ("cond_base", self.cond_base)):
            if label == "cond_base" and self.cond_base == self.base:
                continue
            try:
                r = self.sess.get(f"{host}/api/kr-short/{code}", timeout=max(self.timeout, 15.0))
                if r.status_code == 200:
                    d = r.json()
                    if isinstance(d, dict) and d.get("investor"):
                        return d, label
            except Exception:
                continue
        return None, "none"

    def get_chart_daily(self, ticker: str, period: str = "6mo") -> list[dict]:
        """일봉 차트(/api/chart/<ticker>?period=6mo&interval=1d): 20·60일선 계산용."""
        for label, host in (("base", self.base), ("cond_base", self.cond_base)):
            if label == "cond_base" and self.cond_base == self.base:
                continue
            try:
                r = self.sess.get(
                    f"{host}/api/chart/{ticker}",
                    params={"period": period, "interval": "1d"},
                    timeout=max(self.timeout, 15.0),
                )
                if r.status_code == 200:
                    d = r.json()
                    if isinstance(d, list) and len(d) >= 20:
                        return d
            except Exception:
                continue
        return []


# ── 통합 모의투자 봇 (1계좌 1억 + 6전략) ──────────────────────────────────────
class PaperBot:
    def __init__(
        self,
        strategies: list[str] | tuple[str, ...],
        base: str,
        dry_run: bool = False,
        log_dir: str = "logs/paperlab",
        cond_base: str | None = None,
        state_file: str | None = None,
        signals_file: str | None = None,
    ):
        self.strategies = list(strategies)
        self.base = base.rstrip("/")
        self.dry_run = dry_run
        self.signals_file = signals_file
        self.client = PaperApiClient(self.base, cond_base=cond_base)
        self.logger = JsonlLogger(log_dir, dry_run)
        sf = state_file or os.path.join(log_dir, "state.json")
        self.state = BotState(sf)
        self._cond_raw_cache: dict[str, tuple[str, list[dict]]] = {}  # today -> (source, raw_rows)
        self._cond_kind_cache: dict[tuple[str, str], tuple[str, list[dict]]] = {}  # (today, strat) -> (source, cands)
        self._preset_kinds_cache: dict[str, dict[str, str] | None] = {}  # today -> {preset_id: kind}
        self._dry_spent: dict[str, float] = {s: 0.0 for s in STRATEGIES}
        self._dry_owned: dict[str, str] = {}   # code -> strategy (dry-run 1회 내 중복 방지)
        self._dry_missed_seen: set[tuple[str, str, str]] = set()
        self._step_errors = 0

    # ── 연속 오류 5회 중단 관리 ───────────────────────────────────────────
    def _error_state(self, today: str) -> dict:
        ce = self.state.data["consecutive_errors"]
        if ce.get("day") != today:
            ce.update(day=today, count=0, halted=False, last_error="")
        return ce

    def is_halted(self, today: str) -> bool:
        return bool(self._error_state(today).get("halted"))

    def _record_error(self, server_now: datetime, strategy: str, reason: str, error: str, **extra) -> bool:
        """오류 기록 + 연속 오류 횟수 누적. 5회 도달 시 그날 멈춤(True 반환)."""
        today = server_now.strftime("%Y-%m-%d")
        self._step_errors += 1
        ce = self._error_state(today)
        ce["count"] = int(ce.get("count") or 0) + 1
        ce["last_error"] = f"{reason}: {error}"[:200]
        self.logger.write(
            server_now,
            strategy,
            "error",
            error=error[:200],
            reason=reason,
            consecutive_errors=ce["count"],
            **extra,
        )
        limit = int(CONFIG["max_consecutive_errors"])
        if ce["count"] >= limit and not ce.get("halted"):
            ce["halted"] = True
            self.logger.write(
                server_now,
                strategy,
                "halt",
                consecutive_errors=ce["count"],
                reason=f"오류가 연속 {limit}번 발생해 오늘({today}) 봇 거래를 중단합니다",
            )
            if not self.dry_run:
                self.state.save()
        return bool(ce.get("halted"))

    def _skip_once(self, server_now: datetime, strat: str, code: str, kind: str, **kw) -> None:
        """같은 날·같은 전략·같은 종목의 같은 생략 이유는 한 번만 기록."""
        key = (server_now.strftime("%Y-%m-%d"), strat, code, kind)
        seen = self.__dict__.setdefault("_skip_seen", set())
        if key in seen:
            return
        seen.add(key)
        self.logger.write(server_now, strat, "skip", code=code, **kw)

    def _record_missed(
        self,
        server_now: datetime,
        strategy: str,
        code: str,
        name: str,
        price: int | float | None,
        reason: str,
        miss_kind: str = "",
        **extra,
    ) -> None:
        """돈·종목 수·주문 상한 때문에 건너뛴 후보를 event='missed'로 기록 (같은 날 같은 종목 한 번만)."""
        today = server_now.strftime("%Y-%m-%d")
        if self.dry_run:
            key = (today, strategy, code)
            if key in self._dry_missed_seen:
                return
            self._dry_missed_seen.add(key)
        else:
            seen_list = self.state.data["missed_seen"].setdefault(today, [])
            tag = f"{strategy}:{code}"
            if tag in seen_list:
                return
            seen_list.append(tag)
        px = int(price) if price and float(price) > 0 else None
        self.logger.write(
            server_now,
            strategy,
            "missed",
            code=code,
            name=name,
            price=px,
            miss_kind=miss_kind or None,
            reason=reason,
            **extra,
        )

    # ── 회차·체결·전략별 예산·종목 소유권 관리 ─────────────────────────────
    def _ensure_round(self, st: dict, server_now: datetime) -> dict:
        if st.get("round"):
            rid = st["round"].get("id")
            sc = int(st["round"].get("start_cash") or CONFIG["start_cash"])
            # 시작 자금(CONFIG)을 바꾸면 장 시작 전(09:00 전)에 한 번 새 회차 — 장중에는 바꾸지 않는다
            if sc != int(CONFIG["start_cash"]) and server_now.strftime("%H:%M") < "09:00" and not self.dry_run:
                amt = int(CONFIG["start_cash"])
                res = self.client.reset_round(amt)
                new_st = res.get("state") or self.client.get_state()
                nrid = (new_st.get("round") or {}).get("id")
                self.state.reset_for_round(nrid, amt)
                self.logger.write(
                    server_now, self.strategies[0], "reset", amount=amt, round_id=nrid,
                    reason=f"{CONFIG['reset_reason']} ({sc:,}원 → {amt:,}원)으로 새 회차 — 이전 회차 보유분은 정리됨",
                )
                return new_st
            if self.state.data.get("round_id") is None:
                self.state.data["round_id"] = rid
                self.state.data["start_cash"] = sc
            elif rid is not None and self.state.data.get("round_id") != rid:
                self.state.reset_for_round(rid, sc)
            return st
        amt = int(CONFIG["start_cash"])
        if self.dry_run:
            self.logger.write(
                server_now,
                self.strategies[0],
                "dry_reset",
                amount=amt,
                reason=f"{CONFIG['reset_reason']} — 회차가 없어 시작 자금으로 새 회차를 열었을 것(--dry-run으로 실행 생략)",
            )
            return {
                **st,
                "round": {"id": 0, "no": 0, "started": time.time(), "start_cash": amt},
                "cash": amt,
                "orderable": amt,
                "equity": amt,
                "stock_value": 0,
                "positions": [],
                "orders": [],
                "fills": [],
            }
        res = self.client.reset_round(amt)
        new_st = res.get("state") or self.client.get_state()
        rid = (new_st.get("round") or {}).get("id")
        self.state.reset_for_round(rid, amt)
        self.logger.write(
            server_now,
            self.strategies[0],
            "reset",
            amount=amt,
            round_id=rid,
            reason=f"{CONFIG['reset_reason']} — 진행 중인 회차가 없어 시험 DB에 새 회차 생성",
        )
        return new_st

    def _sync_fills_and_state(self, st: dict, server_now: datetime) -> None:
        today = server_now.strftime("%Y-%m-%d")
        seen = set(self.state.data["seen_fill_ids"])
        order_strat = self.state.data["order_strategy"]
        order_meta = self.state.data["order_meta"]
        fills = st.get("fills") or []

        for f in sorted(fills, key=lambda x: int(x.get("id") or 0)):
            fid = f.get("id")
            if fid is None or fid in seen:
                continue
            seen.add(fid)
            self.state.data["seen_fill_ids"].append(fid)
            oid_str = str(f.get("order_id") or "")
            strat = order_strat.get(oid_str)
            meta = order_meta.get(oid_str) or {}
            code = str(f.get("code") or "")
            name = str(f.get("name") or code)
            side = f.get("side")
            price = int(f.get("price") or 0)
            qty = int(f.get("qty") or 0)
            fee = int(f.get("fee") or 0)
            tax = int(f.get("tax") or 0)
            pnl = f.get("pnl")

            if strat in STRATEGIES:
                self.logger.write(
                    server_now,
                    strat,
                    "fill",
                    fill_id=fid,
                    order_id=f.get("order_id"),
                    code=code,
                    name=name,
                    side=side,
                    price=price,
                    qty=qty,
                    fee=fee,
                    tax=tax,
                    pnl=pnl,
                    trade_at=f.get("trade_at"),
                    fill_src=f.get("fill_src"),
                    reason="서버 체결 확인",
                )
                spos = self.state.data["strategy_positions"].setdefault(strat, {})
                fts = f.get("trade_at") or f.get("ts")
                fday = datetime.fromtimestamp(fts, KST).strftime("%Y-%m-%d") if fts else today
                if side == "buy" and code and qty > 0:
                    cur = spos.get(code) or {"qty": 0, "cost": 0.0, "avg": 0.0, "entry_day": "", "name": name}
                    nq = int(cur.get("qty") or 0) + qty
                    ncost = float(cur.get("cost") or 0.0) + price * qty
                    spos[code] = {
                        "qty": nq,
                        "cost": round(ncost, 2),
                        "avg": round(ncost / nq, 2) if nq > 0 else 0.0,
                        "entry_day": cur.get("entry_day") or fday,
                        "name": name,
                    }
                    self.state.data["strategy_buy_fees"][strat] = int(self.state.data["strategy_buy_fees"].get(strat, 0)) + fee
                    if strat == "swing_accum":
                        smeta = self.state.data["swing_meta"].setdefault(code, {
                            "tranches_filled": 0,
                            "tranche_order_ids": [],
                            "tranche_days": [],
                            "half_tp_done": False,
                            "entry_day": fday,
                        })
                        if not smeta.get("entry_day"):
                            smeta["entry_day"] = fday
                        oids = smeta.setdefault("tranche_order_ids", [])
                        if oid_str and oid_str not in oids:
                            oids.append(oid_str)
                            smeta["tranches_filled"] = min(int(CONFIG["swing_accum"]["tranches"]), len(oids))
                            smeta.setdefault("tranche_days", []).append(fday)
                elif side == "sell" and code and qty > 0:
                    cur = spos.get(code)
                    if cur:
                        old_q = int(cur.get("qty") or 0)
                        old_cost = float(cur.get("cost") or 0.0)
                        rem_q = max(0, old_q - qty)
                        if rem_q <= 0:
                            del spos[code]
                            if strat == "swing_accum":
                                self.state.data["swing_meta"].pop(code, None)
                        else:
                            cur["qty"] = rem_q
                            cur["cost"] = round(old_cost * (rem_q / old_q), 2) if old_q > 0 else 0.0
                            if strat == "swing_accum" and meta.get("tag") == "swing_half_tp":
                                smeta = self.state.data["swing_meta"].setdefault(code, {
                                    "tranches_filled": 1,
                                    "tranche_order_ids": [],
                                    "tranche_days": [cur.get("entry_day") or fday],
                                    "half_tp_done": False,
                                    "entry_day": cur.get("entry_day") or fday,
                                })
                                smeta["half_tp_done"] = True
                    self.state.data["strategy_realized_pnl"][strat] = int(
                        self.state.data["strategy_realized_pnl"].get(strat, 0)
                    ) + int(pnl or 0)
            elif side == "sell" and code and qty > 0:
                # 봇 밖(수동 등)에서 매도 체결된 종목이 전략 포지션에 있으면 수량 동기화
                for s in STRATEGIES:
                    cur = self.state.data["strategy_positions"].get(s, {}).get(code)
                    if cur:
                        old_q = int(cur.get("qty") or 0)
                        rem_q = max(0, old_q - qty)
                        if rem_q <= 0:
                            del self.state.data["strategy_positions"][s][code]
                            if s == "swing_accum":
                                self.state.data["swing_meta"].pop(code, None)
                        else:
                            cur["qty"] = rem_q
                            cur["cost"] = round(float(cur.get("cost") or 0.0) * (rem_q / old_q), 2) if old_q > 0 else 0.0

        if len(self.state.data["seen_fill_ids"]) > 2000:
            self.state.data["seen_fill_ids"] = self.state.data["seen_fill_ids"][-2000:]

    def _order_est_cost(self, order: dict) -> float:
        """미체결 매수 주문의 남은 예약 금액 추정."""
        oid_str = str(order.get("id") or "")
        rem_qty = max(0, int(order.get("qty") or 0) - int(order.get("filled") or 0))
        if rem_qty <= 0:
            return 0.0
        meta = self.state.data["order_meta"].get(oid_str) or {}
        if order.get("otype") == "limit" and order.get("price"):
            est_px = float(order["price"])
        elif meta.get("est_price"):
            est_px = float(meta["est_price"])
        elif order.get("price"):
            est_px = float(order["price"])
        else:
            est_px = 0.0
        return rem_qty * est_px * (1.0 + float(CONFIG["fee_rate"]))

    def _strategy_budget_info(self, strategy: str, st: dict) -> dict:
        """전략별 고정 배정 금액(단타 ①~⑤ 각 1,000만, ⑥ 5,000만)·쓴 돈·남은 예산 계산."""
        allocated = int(CONFIG[strategy]["allocated_cash"])
        realized_pnl = int(self.state.data["strategy_realized_pnl"].get(strategy, 0))
        buy_fees = int(self.state.data["strategy_buy_fees"].get(strategy, 0))
        budget_cap = max(0.0, float(allocated + realized_pnl - buy_fees))

        spos = self.state.data["strategy_positions"].get(strategy) or {}
        holding_cost = sum(
            float(p.get("cost") if p.get("cost") is not None else (int(p.get("qty") or 0) * float(p.get("avg") or 0.0)))
            for p in spos.values()
            if int(p.get("qty") or 0) > 0
        )

        order_strat = self.state.data["order_strategy"]
        open_buy_reserved = 0.0
        for o in (st.get("orders") or []):
            if o.get("status") == "open" and o.get("side") == "buy" and order_strat.get(str(o.get("id"))) == strategy:
                open_buy_reserved += self._order_est_cost(o)

        dry_spent = float(self._dry_spent.get(strategy, 0.0)) if self.dry_run else 0.0
        spent = holding_cost + open_buy_reserved + dry_spent
        remaining = max(0.0, budget_cap - spent)
        orderable = max(0.0, float(st.get("orderable") or 0.0) - (sum(self._dry_spent.values()) if self.dry_run else 0.0))
        return {
            "allocated": allocated,
            "budget_cap": budget_cap,
            "holding_cost": holding_cost,
            "open_buy_reserved": open_buy_reserved,
            "spent": spent,
            "remaining": remaining,
            "effective_buy_limit": min(remaining, orderable),
        }

    def _code_owner(self, code: str, st: dict) -> str | None:
        """이 종목을 현재 보유·미체결(또는 dry-run 진입) 중인 전략 이름 반환. 비어 있으면 None."""
        if self.dry_run and code in self._dry_owned:
            return self._dry_owned[code]
        for s in STRATEGIES:
            pos = (self.state.data["strategy_positions"].get(s) or {}).get(code)
            if pos and int(pos.get("qty") or 0) > 0:
                return s
        order_strat = self.state.data["order_strategy"]
        for o in (st.get("orders") or []):
            if o.get("status") == "open" and o.get("code") == code:
                return order_strat.get(str(o.get("id"))) or "untagged"
        for p in (st.get("positions") or []):
            if p.get("code") == code and int(p.get("qty") or 0) > 0:
                return "untagged"
        return None

    def _code_owners(self, code: str, st: dict) -> set[str]:
        """이 종목을 현재 보유·미체결(또는 dry-run 진입) 중인 전략 이름 전부 반환."""
        owners: set[str] = set()
        if self.dry_run and code in self._dry_owned:
            owners.add(self._dry_owned[code])
        has_strat_pos = False
        for s in STRATEGIES:
            pos = (self.state.data["strategy_positions"].get(s) or {}).get(code)
            if pos and int(pos.get("qty") or 0) > 0:
                owners.add(s)
                has_strat_pos = True
        order_strat = self.state.data["order_strategy"]
        for o in (st.get("orders") or []):
            if o.get("status") == "open" and o.get("code") == code:
                owners.add(order_strat.get(str(o.get("id"))) or "untagged")
        if not has_strat_pos:
            for p in (st.get("positions") or []):
                if p.get("code") == code and int(p.get("qty") or 0) > 0:
                    owners.add("untagged")
                    break
        return owners

    def _strategy_open_orders(self, strategy: str, st: dict) -> list[dict]:
        order_strat = self.state.data["order_strategy"]
        return [
            o for o in (st.get("orders") or [])
            if o.get("status") == "open" and order_strat.get(str(o.get("id"))) == strategy
        ]

    def _strategy_positions(self, strategy: str, st: dict) -> list[dict]:
        """이 전략이 소유한 보유 종목 목록(매도 가능 수량은 서버 보유·매도가능과 전략 수량 중 작은 값)."""
        srv_by_code = {p["code"]: p for p in (st.get("positions") or []) if int(p.get("qty") or 0) > 0}
        spos = self.state.data["strategy_positions"].get(strategy) or {}
        out = []
        for code, rec in spos.items():
            sq = int(rec.get("qty") or 0)
            if sq <= 0:
                continue
            sp = srv_by_code.get(code)
            srv_qty = int(sp.get("qty") or 0) if sp else 0
            srv_sellable = int(sp.get("sellable") or 0) if sp else 0
            out.append({
                "code": code,
                "name": (sp or {}).get("name") or rec.get("name") or code,
                "qty": sq,
                "cost": float(rec.get("cost") if rec.get("cost") is not None else (sq * float(rec.get("avg") or 0.0))),
                "server_qty": srv_qty,
                "sellable": min(sq, srv_sellable) if sp else 0,
                "avg": float(rec.get("avg") or (sp or {}).get("avg") or 0.0),
                "last": (sp or {}).get("last"),
                "low_60s": (sp or {}).get("low_60s"),      # 서버 최근 60초 체결 저가 (보고서5 2단계)
                "nxt": (sp or {}).get("nxt"),              # 서버가 아는 넥스트 종목 여부 (모르면 None)
                "entry_day": rec.get("entry_day") or "",
            })
        return out

    def _today_buy_count(self, st: dict, today: str, strategy: str) -> int:
        """그날 해당 전략의 매수 주문 건수(서버 목록 기준 vs 상태 파일 daily_buys 중 큰 값)."""
        order_strat = self.state.data["order_strategy"]
        srv_cnt = sum(
            1 for o in (st.get("orders") or [])
            if o.get("day") == today
            and o.get("side") == "buy"
            and order_strat.get(str(o.get("id"))) == strategy
        )
        daily_buys = self.state.data.setdefault("daily_buys", {})
        day_map = daily_buys.get(today)
        if not isinstance(day_map, dict):
            day_map = {}
            daily_buys[today] = day_map
        local_cnt = int(day_map.get(strategy, 0) or 0)
        cnt = max(srv_cnt, local_cnt)
        day_map[strategy] = cnt
        return cnt

    def _bump_buy_count(self, today: str, strategy: str) -> int:
        daily_buys = self.state.data.setdefault("daily_buys", {})
        day_map = daily_buys.get(today)
        if not isinstance(day_map, dict):
            day_map = {}
            daily_buys[today] = day_map
        cnt = int(day_map.get(strategy, 0) or 0) + 1
        day_map[strategy] = cnt
        return cnt

    def _today_total_order_count(self, st: dict, today: str) -> int:
        """그날 모든 전략의 전체 주문(매수+매도, 서버 목록 기준) 합계."""
        return sum(1 for o in (st.get("orders") or []) if o.get("day") == today)

    def _est_unit_cost(self, otype: str, limit_price: int | None, ref_price: int | None) -> float:
        if otype == "limit" and limit_price:
            est = float(limit_price)
        elif ref_price and ref_price > 0:
            est = float(ref_price) * (1.0 + float(CONFIG["market_order_buffer"]))
        else:
            return 0.0
        return est * (1.0 + float(CONFIG["fee_rate"]))

    def _calc_buy_qty(self, budget: float, otype: str, limit_price: int | None, ref_price: int | None) -> int:
        if budget <= 0:
            return 0
        unit_cost = self._est_unit_cost(otype, limit_price, ref_price)
        return int(budget // unit_cost) if unit_cost > 0 else 0

    def _submit_order(
        self,
        strategy: str,
        st: dict,
        server_now: datetime,
        code: str,
        name: str,
        side: str,
        otype: str,
        price: int | None,
        qty: int,
        session: str,
        reason: str,
        ref_quote: dict | None = None,
        ref_price_hint: int | None = None,
        meta_tag: str | None = None,
        allow_overlap_owners: set[str] | frozenset[str] | None = None,
    ) -> tuple[bool, dict]:
        today = server_now.strftime("%Y-%m-%d")
        rq = summarize_quote(ref_quote) if ref_quote else {}
        ref_px_for_log = int(price) if (otype == "limit" and price) else int(rq.get("price") or ref_price_hint or 0)

        if self.is_halted(today):
            self.logger.write(
                server_now, strategy, "skip", code=code, name=name, side=side,
                reason="연속 오류 5회로 오늘 중단 상태 — 주문 생략",
            )
            return False, st

        # 파는 주문(sell)은 하루 상한에 걸리지 않는다 (손절·익절·정리·정정 모두 허용)
        if side == "buy":
            total_cap = int(CONFIG["max_daily_orders_total"])
            total_cnt = self._today_total_order_count(st, today)
            if total_cnt >= total_cap:
                halt_logged = self.state.data.setdefault("halt_buys_logged", {})
                if not halt_logged.get(today):
                    halt_logged[today] = True
                    self.logger.write(
                        server_now, strategy, "halt_buys",
                        total_orders=total_cnt, max_daily_orders_total=total_cap,
                        reason=f"전체 주문 {total_cap}건 — 봇 고장 의심, 새 매수 중단",
                    )
                msg = f"전체 주문 {total_cap}건 비상 정지"
                self.logger.write(
                    server_now, strategy, "skip", code=code, name=name, side=side,
                    total_orders=total_cnt, max_daily_orders_total=total_cap, reason=msg,
                )
                self._record_missed(server_now, strategy, code, name, ref_px_for_log, msg, miss_kind="daily_order_cap")
                return False, st

            buy_cap = int(CONFIG["max_daily_buys_per_strategy"])
            cur_buys = self._today_buy_count(st, today, strategy)
            if cur_buys >= buy_cap:
                msg = f"전략 하루 매수 상한({buy_cap}건) 도달"
                self.logger.write(
                    server_now, strategy, "skip", code=code, name=name, side=side,
                    daily_buys=cur_buys, max_daily_buys=buy_cap, reason=msg,
                )
                self._record_missed(server_now, strategy, code, name, ref_px_for_log, msg, miss_kind="daily_order_cap")
                return False, st

        # 같은 종목 중복 보유·미체결 최종 차단 (매수)
        if side == "buy":
            if allow_overlap_owners:
                others = self._code_owners(code, st) - {strategy}
                blocked = sorted(others - set(allow_overlap_owners))
                if blocked:
                    self.logger.write(
                        server_now, strategy, "skip", code=code, name=name, side=side,
                        owner=blocked[0], owners=sorted(others),
                        reason=f"다른 전략({','.join(blocked)})이 보유·미체결 중인 종목 — 중복 진입 금지",
                    )
                    return False, st
            else:
                owner = self._code_owner(code, st)
                if owner is not None and owner != strategy:
                    self.logger.write(
                        server_now, strategy, "skip", code=code, name=name, side=side,
                        owner=owner,
                        reason=f"다른 전략({owner})이 보유·미체결 중인 종목 — 중복 진입 금지",
                    )
                    return False, st

            # 전략 예산 초과 최종 차단
            binfo = self._strategy_budget_info(strategy, st)
            rq_px = ((ref_quote or {}).get("price") or {}).get("price") or ref_price_hint
            unit_cost = self._est_unit_cost(otype, price, int(rq_px) if rq_px else None)
            if unit_cost <= 0 or binfo["effective_buy_limit"] < unit_cost:
                msg = f"전략 예산 초과 방지(쓴 돈 {binfo['spent']:,.0f}원 / 한도 {binfo['budget_cap']:,.0f}원, 남은 예산 {binfo['remaining']:,.0f}원)"
                self.logger.write(
                    server_now, strategy, "skip", code=code, name=name, side=side,
                    spent=round(binfo["spent"]), budget_cap=round(binfo["budget_cap"]),
                    remaining=round(binfo["remaining"]), reason=msg,
                )
                self._record_missed(server_now, strategy, code, name, ref_px_for_log, msg, miss_kind="budget")
                return False, st
            max_affordable = int(binfo["effective_buy_limit"] // unit_cost)
            if qty > max_affordable:
                qty = max_affordable
            if qty <= 0 or (qty * unit_cost) > binfo["remaining"] + 1e-6:
                msg = f"전략 예산 부족으로 매수 중단(남은 예산 {binfo['remaining']:,.0f}원)"
                self.logger.write(
                    server_now, strategy, "skip", code=code, name=name, side=side,
                    spent=round(binfo["spent"]), budget_cap=round(binfo["budget_cap"]),
                    remaining=round(binfo["remaining"]), reason=msg,
                )
                self._record_missed(server_now, strategy, code, name, ref_px_for_log, msg, miss_kind="budget")
                return False, st
        else:
            # 매도는 반드시 이 전략이 보유한 수량까지만
            spos = (self.state.data["strategy_positions"].get(strategy) or {}).get(code)
            owned_qty = int((spos or {}).get("qty") or 0)
            srv_pos = next((p for p in (st.get("positions") or []) if p.get("code") == code), None)
            srv_sellable = int((srv_pos or {}).get("sellable") or 0)
            allowed = min(owned_qty, srv_sellable)
            if qty > allowed:
                qty = allowed

        if qty <= 0:
            msg = "주문 수량 0주(전략 예산 또는 이 전략 보유 매도 가능 수량 부족)"
            self.logger.write(server_now, strategy, "skip", code=code, name=name, side=side, reason=msg)
            if side == "buy":
                self._record_missed(server_now, strategy, code, name, ref_px_for_log, msg, miss_kind="budget")
            return False, st

        est_px = ref_px_for_log
        est_cost = qty * self._est_unit_cost(otype, price, est_px or None)

        if self.dry_run:
            if side == "buy":
                self._bump_buy_count(today, strategy)
                self._dry_spent[strategy] = self._dry_spent.get(strategy, 0.0) + est_cost
                self._dry_owned.setdefault(code, strategy)
            self.logger.write(
                server_now, strategy, "dry_order",
                code=code, name=name, side=side, otype=otype, price=price,
                qty=qty, session=session, est_cost=round(est_cost),
                tag=meta_tag, reason=reason, ref_quote=rq,
            )
            return True, st

        try:
            status_code, body = self.client.place_order(code, name, side, otype, price, qty, session)
        except Exception as e:
            self._record_error(server_now, strategy, "주문 HTTP 요청 예외", str(e), code=code, name=name, side=side)
            return False, st

        if status_code == 200 and body.get("order"):
            if side == "buy":
                self._bump_buy_count(today, strategy)
            o = body["order"]
            oid = o.get("id")
            if oid is not None:
                oid_str = str(oid)
                self.state.data["order_strategy"][oid_str] = strategy
                self.state.data["order_meta"][oid_str] = {
                    "strategy": strategy,
                    "code": code,
                    "name": name,
                    "side": side,
                    "otype": otype,
                    "price": price,
                    "est_price": est_px,
                    "qty": qty,
                    "session": session,
                    "day": o.get("day") or today,
                    "ts": server_now.strftime("%Y-%m-%d %H:%M:%S"),
                    "tag": meta_tag,
                }
            self.logger.write(
                server_now, strategy, "order",
                order_id=oid, status=o.get("status"), filled=o.get("filled"), avg_fill=o.get("avg_fill"),
                code=code, name=name, side=side, otype=otype, price=price,
                qty=qty, session=session, tag=meta_tag, reason=reason, ref_quote=rq,
            )
            new_st = body.get("state") or st
            self._sync_fills_and_state(new_st, server_now)
            return True, new_st

        self._record_error(
            server_now,
            strategy,
            f"주문 실패(HTTP {status_code})",
            str(body.get("error") or body)[:200],
            http_status=status_code,
            code=code, name=name, side=side, otype=otype, price=price, qty=qty, session=session,
            ref_quote=rq,
        )
        return False, st

    def _cancel_order(self, strategy: str, st: dict, server_now: datetime, order: dict, reason: str) -> tuple[bool, dict]:
        oid = order.get("id")
        if self.state.data["order_strategy"].get(str(oid)) != strategy:
            return False, st
        if self.dry_run:
            self.logger.write(
                server_now, strategy, "dry_cancel",
                order_id=oid, code=order.get("code"), name=order.get("name"),
                side=order.get("side"), price=order.get("price"), qty=order.get("qty"), reason=reason,
            )
            return True, st
        try:
            status_code, body = self.client.cancel_order(oid)
        except Exception as e:
            self._record_error(server_now, strategy, f"취소 요청 예외: {reason}", str(e), order_id=oid, code=order.get("code"))
            return False, st
        if status_code == 200 and body.get("order"):
            self.logger.write(
                server_now, strategy, "cancel",
                order_id=oid, code=order.get("code"), name=order.get("name"),
                side=order.get("side"), status=body["order"].get("status"), reason=reason,
            )
            return True, body.get("state") or st
        self._record_error(
            server_now, strategy, f"취소 실패(HTTP {status_code}): {reason}",
            str(body.get("error") or body)[:200], order_id=oid, code=order.get("code"),
        )
        return False, st

    def _safe_quote(self, strategy: str, server_now: datetime, code: str, name: str = "", session: str | None = None) -> dict | None:
        """실제 주문 직전 종목만 /api/paper/quote 호출 (동시 2종목 상한 준수)."""
        try:
            q, from_cache, cap_reason = self.client.get_quote(code, name=name, session=session)
            if cap_reason:
                self.logger.write(
                    server_now, strategy, "decision", code=code, name=name,
                    reason=f"{cap_reason} — 다음 주기로 이월",
                )
                return None
            if not q or q.get("error"):
                self._record_error(
                    server_now, strategy, "quote 조회 실패",
                    str((q or {}).get("error") or "시세 응답 비어 있음"),
                    code=code, name=name,
                )
                return None
            if not from_cache:
                self.logger.write(server_now, strategy, "quote", code=code, name=name, ref_quote=summarize_quote(q))
            return q
        except Exception as e:
            self._record_error(server_now, strategy, "quote 요청 예외", str(e), code=code, name=name)
            return None

    def _exit_price(self, strat: str, server_now: datetime, pos: dict, kr_row: dict | None, session: str = "regular"
                    ) -> tuple[dict | None, int, int | None, int | None]:
        """보유 종목 손절·익절 판단 가격 (보고서5, 12-18).
        시세 조회 칸(2종목/120초)이 비어 있으면 조회하고, 막혀 있으면 기다리지 않고 서버가 보유 종목마다 받아 둔 현재가(pos.last)로.
        (12-17 시가에 여러 종목을 사면 익절 등록 조회가 칸을 10분 가까이 차지해 손절이 −2% → −5%로 늦게 나감)
        반환: (quote 또는 None, 현재가, 하한가, 상한가) — 조회 없이 쓸 때 상·하한가는 전날 종가로 어림."""
        code, name = pos["code"], pos.get("name") or ""
        if self.client.can_quote(code):
            q = self._safe_quote(strat, server_now, code, name=name, session=session)
            if q:
                pr = q.get("price") or {}
                tr = q.get("trade") or {}
                last = int(tr.get("price") or pr.get("price") or 0)
                if last > 0:
                    return q, last, int(pr.get("lower") or 0) or None, int(pr.get("upper") or 0) or None
        last = int(pos.get("last") or 0)
        lower = upper = None
        r = kr_row or {}
        try:
            prev = float(r.get("price") or 0) - float(r.get("change") or 0)
            if prev > 0:
                upper = round_tick(prev * 1.3, mode="down")
                lower = round_tick(prev * 0.7, mode="up")
        except (TypeError, ValueError):
            pass
        return None, last, lower, upper

    def _get_kr_map(self, strategy: str, server_now: datetime) -> tuple[list[dict], dict[str, dict]]:
        try:
            rows = self.client.get_kr_stocks()
            return rows, {str(s.get("code") or "").strip(): s for s in rows if s.get("code")}
        except Exception as e:
            self._record_error(server_now, strategy, "/api/kr-stocks 조회 실패", str(e))
            return [], {}

    # ── 공용: 정규장 익절(+TP% 지정가) + 손절(-SL% 시장가) 감시 (①·②·④ 공용) ─
    def _monitor_tp_sl_regular(
        self,
        strat: str,
        st: dict,
        server_now: datetime,
        kr_by_code: dict[str, dict],
        take_profit_pct: float,
        stop_loss_pct: float,
        skip_prev_day: bool = False,
    ) -> dict:
        today = server_now.strftime("%Y-%m-%d")
        positions = self._strategy_positions(strat, st)
        for pos in positions:
            if self.is_halted(today):
                break
            if skip_prev_day:
                entry_day = pos.get("entry_day") or ""
                if entry_day and entry_day < today:
                    continue
            code, name, avg = pos["code"], pos["name"], float(pos["avg"])
            sellable = int(pos.get("sellable") or 0)
            open_orders = self._strategy_open_orders(strat, st)
            pos_sells = [o for o in open_orders if o.get("code") == code and o.get("side") == "sell"]

            # 1차 가격 감시 (KIS quote 없이 서버 last / 네이버 캐시 사용)
            est_last = int(pos.get("last") or (kr_by_code.get(code) or {}).get("price") or 0)
            est_low = min(x for x in (est_last, int(pos.get("low_60s") or 0) or est_last) if x) if est_last else 0
            near_stop = bool(est_low > 0 and avg > 0 and ((est_low / avg - 1.0) * 100.0) <= stop_loss_pct + 0.3)
            need_tp = sellable > 0 and not pos_sells

            if not near_stop and not need_tp:
                continue

            q, last, lower, upper = self._exit_price(strat, server_now, pos, kr_by_code.get(code))
            if avg <= 0:
                continue
            if last <= 0:
                if not need_tp:
                    continue
                last = int(avg)          # 현재가를 아직 못 받아도 익절 지정가는 평단 기준이라 걸 수 있음
            chg_from_avg = (last / avg - 1.0) * 100.0
            src = "" if q else ", 서버 현재가"

            real_px = bool(q) or int(pos.get("last") or 0) > 0   # 평단으로 메운 값으로는 손절하지 않음
            # 보고서5 2단계: 서버가 몇 초마다 받은 최근 60초 체결의 저가 — 주기 사이에 손절가를 찍고 올라온 것도 손절
            low60 = int(pos.get("low_60s") or 0)
            last_buy = max((float(f.get("ts") or 0) for f in st.get("fills") or []
                            if f.get("code") == code and f.get("side") == "buy"), default=0.0)
            if last_buy and time.time() - last_buy < 60:
                low60 = 0                                   # 산 지 60초 안이면 사기 전 체결이 섞임 — 안 씀
            if real_px and low60 > 0 and (low60 / avg - 1.0) * 100.0 <= stop_loss_pct < chg_from_avg:
                chg_from_avg = (low60 / avg - 1.0) * 100.0
                src += f", 60초 안 저가 {low60:,}원"
            if real_px and chg_from_avg <= stop_loss_pct:
                for o in pos_sells:
                    _ok, st = self._cancel_order(strat, st, server_now, o, f"손절({chg_from_avg:.2f}%) 실행 전 기존 매도 취소")
                refreshed = next((p for p in self._strategy_positions(strat, st) if p["code"] == code), pos)
                sqty = int(refreshed.get("sellable") or 0)
                _ok, st = self._submit_order(
                    strat, st, server_now, code, name, "sell", "market", None, sqty, "regular",
                    f"손절 도달(평단 {avg:,.0f}원 대비 {chg_from_avg:.2f}% ≤ {stop_loss_pct}%{src})",
                    ref_quote=q, ref_price_hint=last,
                )
                continue

            if need_tp:
                tp_price = round_tick(avg * (1.0 + take_profit_pct / 100.0), mode="up", lower=lower, upper=upper)
                # QA55 Q1: 조회 없이 걸 때 상한가를 모르거나(어림 실패) 어림 상한가 가까이면 조회될 때까지 미룬다 —
                # 가격 범위 거절이 매 주기 반복되면 연속 오류 5번으로 봇 전체가 그날 멈춤
                if not q and (not upper or tp_price > upper * 0.97):
                    continue
                _ok, st = self._submit_order(
                    strat, st, server_now, code, name, "sell", "limit", tp_price, sellable, "regular",
                    f"익절 지정가 등록(평단 {avg:,.0f}원 대비 +{take_profit_pct}% → {tp_price:,}원{src})",
                    ref_quote=q, ref_price_hint=last,
                )
        return st

    # ── 공용: 당일 정리 전략(②·④)의 밤샘 보유분(entry_day < 오늘) 즉시 정리 ─
    def _flatten_overnight_intraday(
        self,
        strat: str,
        st: dict,
        server_now: datetime,
        kr_by_code: dict[str, dict],
    ) -> dict:
        """② gap_pullback·④ leader_open의 전날 미청산 보유분(entry_day < 오늘)을
        다음 거래일 08:40~08:59 시가 동시호가(놓치면 09:00~15:19 정규장) 시장가로 한 번만 정리한다."""
        today = server_now.strftime("%Y-%m-%d")
        hm = server_now.hour * 60 + server_now.minute
        if parse_hm("08:40") <= hm <= parse_hm("08:59"):
            session = "auc_open"
        elif parse_hm("09:00") <= hm < parse_hm("15:20"):
            session = "regular"
        else:
            return st

        order_meta = self.state.data["order_meta"]
        for pos in self._strategy_positions(strat, st):
            if self.is_halted(today):
                break
            entry_day = pos.get("entry_day") or ""
            if not entry_day or entry_day >= today:
                continue
            code, name = pos["code"], pos["name"]
            open_sells = [
                o for o in self._strategy_open_orders(strat, st)
                if o.get("code") == code and o.get("side") == "sell"
            ]
            if session == "auc_open":
                if open_sells:
                    continue
            else:
                # 이미 overnight_fix·시장가·시가 동시호가 매도가 미체결 중이면 중복 매도 금지
                if any(
                    o.get("otype") == "market"
                    or o.get("session") == "auc_open"
                    or (order_meta.get(str(o.get("id"))) or {}).get("tag") == "overnight_fix"
                    for o in open_sells
                ):
                    continue
                for o in open_sells:
                    _ok, st = self._cancel_order(
                        strat, st, server_now, o,
                        "규칙 위반 정리(전날 상한 오류로 못 판 것) 전 기존 지정가 매도 취소",
                    )
                pos = next((p for p in self._strategy_positions(strat, st) if p["code"] == code), pos)

            sqty = int(pos.get("sellable") or 0)
            if sqty <= 0:
                continue
            q = self._safe_quote(strat, server_now, code, name=name, session=session)
            ref_px = int(pos.get("last") or (kr_by_code.get(code) or {}).get("price") or pos.get("avg") or 0) or None
            session_label = "시가 동시호가" if session == "auc_open" else "정규장"
            _ok, st = self._submit_order(
                strat, st, server_now, code, name, "sell", "market", None, sqty, session,
                f"규칙 위반 정리(전날 상한 오류로 못 판 것) — {entry_day} 보유분 {session_label} 시장가 매도",
                ref_quote=q, ref_price_hint=ref_px, meta_tag="overnight_fix",
            )
        return st

    # ── 공용: 넥스트 프리마켓 손절/익절 감시 (③·⑤ 공용) ─────────────────────
    def _monitor_nxt_pre_exits(
        self,
        strat: str,
        st: dict,
        server_now: datetime,
        stop_loss_pct: float,
        take_profit_pct: float | None = None,
    ) -> dict:
        """다음 날 08:00~08:50 넥스트 프리마켓(session='nxt_pre')에서 넥스트 종목 손절(및 ⑤ 익절) 처리.
        넥스트 종목 여부는 /api/paper/quote/<code>?session=nxt_pre 응답의 nxt(bool)로 판별 후 당일 캐시한다."""
        today = server_now.strftime("%Y-%m-%d")
        nxt_day_cache = self.state.data["nxt_cache"].setdefault(today, {})
        positions = self._strategy_positions(strat, st)

        for pos in positions:
            if self.is_halted(today):
                break
            code, name, avg = pos["code"], pos["name"], float(pos["avg"])
            entry_day = pos.get("entry_day") or ""
            if entry_day == today or avg <= 0:
                continue
            if nxt_day_cache.get(code) is False:
                continue

            open_orders = self._strategy_open_orders(strat, st)
            pos_sells = [o for o in open_orders if o.get("code") == code and o.get("side") == "sell"]
            sellable = int(pos.get("sellable") or 0)
            if sellable <= 0 and not pos_sells:
                continue

            if pos.get("nxt") is not None and code not in nxt_day_cache:   # 서버가 이미 아는 넥스트 여부 (보고서5 2단계)
                nxt_day_cache[code] = bool(pos["nxt"])
                if not pos["nxt"]:
                    continue
            # QA55 Q2: 조회 칸이 막혀 있고 오늘 이미 넥스트 종목으로 확인됐으면 서버가 받아 둔 NX 현재가로 손절만 판단
            if not self.client.can_quote(code) and nxt_day_cache.get(code) is True and int(pos.get("last") or 0) > 0:
                nxt_last = int(pos["last"])
                chg_from_avg = (nxt_last / avg - 1.0) * 100.0
                if chg_from_avg <= stop_loss_pct:
                    for o in pos_sells:
                        _ok, st = self._cancel_order(strat, st, server_now, o, f"넥스트 프리 손절({chg_from_avg:.2f}%) 전 기존 매도 취소")
                    refreshed = next((p for p in self._strategy_positions(strat, st) if p["code"] == code), pos)
                    sqty = int(refreshed.get("sellable") or 0)
                    if sqty > 0:
                        _ok, st = self._submit_order(
                            strat, st, server_now, code, name, "sell", "market", None, sqty, "nxt_pre",
                            f"넥스트 프리마켓 손절(평단 {avg:,.0f}원 대비 {chg_from_avg:.2f}% ≤ {stop_loss_pct}%, 서버 NX 현재가 {nxt_last:,}원)",
                            ref_quote=None, ref_price_hint=nxt_last,
                        )
                continue
            q = self._safe_quote(strat, server_now, code, name=name, session="nxt_pre")
            if not q:
                continue
            is_nxt = bool(q.get("nxt"))
            nxt_day_cache[code] = is_nxt
            if not is_nxt:
                self._skip_once(
                    server_now, strat, code, "not_nxt", name=name,
                    reason="넥스트레이드 미상장 종목(quote.nxt=False) — 프리마켓 건너뛰고 시가 동시호가 대기",
                )
                continue

            nxt_last, bid1, _ask1, lower, upper = extract_nxt_price(q)
            if nxt_last <= 0:
                self._skip_once(
                    server_now, strat, code, "no_nxt_px", name=name,
                    reason="넥스트 프리마켓 시세(NX) 아직 없음 — 다음 주기 재확인",
                )
                continue

            chg_from_avg = (nxt_last / avg - 1.0) * 100.0

            # 1) 손절 우선 체크 (-2% 또는 -1.5%)
            if chg_from_avg <= stop_loss_pct:
                for o in pos_sells:
                    _ok, st = self._cancel_order(strat, st, server_now, o, f"넥스트 프리 손절({chg_from_avg:.2f}%) 전 기존 매도 취소")
                refreshed = next((p for p in self._strategy_positions(strat, st) if p["code"] == code), pos)
                sqty = int(refreshed.get("sellable") or 0)
                if sqty <= 0:
                    continue
                ok, st = self._submit_order(
                    strat, st, server_now, code, name, "sell", "market", None, sqty, "nxt_pre",
                    f"넥스트 프리마켓 손절(평단 {avg:,.0f}원 대비 {chg_from_avg:.2f}% ≤ {stop_loss_pct}%, NX {nxt_last:,}원)",
                    ref_quote=q, ref_price_hint=nxt_last,
                )
                if not ok and not self.dry_run and not self.is_halted(today):
                    # 넥스트 프리 시장가가 거절되면 최우선 매수호가/현재가 지정가로 폴백
                    lim_px = round_tick(bid1 or nxt_last, mode="down", lower=lower, upper=upper)
                    _ok2, st = self._submit_order(
                        strat, st, server_now, code, name, "sell", "limit", lim_px, sqty, "nxt_pre",
                        f"넥스트 프리마켓 시장가 실패 → 지정가({lim_px:,}원) 손절 폴백",
                        ref_quote=q, ref_price_hint=nxt_last,
                    )
                continue

            # 2) 익절 지정가 등록 (⑤ +3%)
            if take_profit_pct is not None and sellable > 0 and not pos_sells:
                tp_price = round_tick(avg * (1.0 + take_profit_pct / 100.0), mode="up", lower=lower, upper=upper)
                _ok, st = self._submit_order(
                    strat, st, server_now, code, name, "sell", "limit", tp_price, sellable, "nxt_pre",
                    f"넥스트 프리마켓 익절 지정가 등록(평단 {avg:,.0f}원 대비 +{take_profit_pct}% → {tp_price:,}원)",
                    ref_quote=q, ref_price_hint=nxt_last,
                )
        return st

    # ── 공용: 조건검색 프리셋 kind 조회 & 전날 조건검색 신호 로드 (①·⑥ 공용) ──
    def _load_preset_kinds(self, today: str, server_now: datetime, strategy: str) -> dict[str, str] | None:
        """/api/cond-search의 presets[].kind 로 preset_id → kind(단타·단스·스윙·스중·멀티) 맵 조회."""
        if today in self._preset_kinds_cache:
            return self._preset_kinds_cache[today]
        try:
            cs = self.client.get_cond_state()
            presets = cs.get("presets") or []
            pmap = {
                str(p["id"]): str(p["kind"]).strip()
                for p in presets
                if isinstance(p, dict) and p.get("id") and p.get("kind")
            }
            if pmap:
                self._preset_kinds_cache[today] = pmap
                return pmap
            self.logger.write(
                server_now, strategy, "decision",
                reason="/api/cond-search 응답에 presets[].kind가 비어 있음 — kind 기반 필터 불가",
            )
        except Exception as e:
            self.logger.write(
                server_now, strategy, "decision",
                reason=f"/api/cond-search(presets[].kind) 조회 실패: {str(e)[:120]}",
            )
        self._preset_kinds_cache[today] = None
        return None

    def _load_raw_prev_cond_rows(self, today: str, server_now: datetime, strategy: str, history_days: int = 10) -> tuple[str, list[dict]]:
        """전날 조건검색 원시 신호 행 로드 (하루 1회 캐시, ①·⑥ 공용)."""
        if today in self._cond_raw_cache:
            return self._cond_raw_cache[today]

        rows: list[dict] = []
        source = "none"

        if self.signals_file:
            try:
                with open(self.signals_file, encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, list):
                    rows = raw
                    source = f"signals_file:{self.signals_file}"
            except Exception as e:
                self._record_error(server_now, strategy, "signals_file 읽기 실패", str(e))

        if not rows:
            try:
                hist = self.client.get_cond_history(days=history_days)
                prev_rows = [r for r in hist if str(r.get("day") or "") < today and r.get("code")]
                if prev_rows:
                    latest_day = max(str(r["day"]) for r in prev_rows)
                    rows = [r for r in prev_rows if str(r["day"]) == latest_day]
                    source = f"api_cond_history:{latest_day}"
            except Exception as e:
                self.logger.write(server_now, strategy, "decision", reason=f"/api/cond-search/history 조회 실패(폴백 시도): {str(e)[:120]}")

        if not rows:
            try:
                cs = self.client.get_cond_state()
                prev_day = str(cs.get("prev_day") or "")
                last_day = cs.get("last_day") or {}
                if isinstance(last_day, dict) and last_day:
                    tmp = []
                    for pid, items in last_day.items():
                        if isinstance(items, list):
                            for it in items:
                                if isinstance(it, dict) and it.get("code"):
                                    tmp.append({
                                        "day": it.get("day") or prev_day,
                                        "preset": pid,
                                        "code": it["code"],
                                        "name": it.get("name") or it["code"],
                                        "scans": it.get("scans") or 1,
                                    })
                    prev_tmp = [r for r in tmp if not r.get("day") or str(r["day"]) < today]
                    if prev_tmp:
                        rows = prev_tmp
                        source = f"api_cond_last_day:{prev_day or 'unknown'}"
            except Exception as e:
                self.logger.write(server_now, strategy, "decision", reason=f"/api/cond-search 조회 실패(폴백 시도): {str(e)[:120]}")

        if not rows and os.path.isfile(LOCAL_COND_DB):
            try:
                con = sqlite3.connect(f"file:{LOCAL_COND_DB}?mode=ro", uri=True, timeout=5)
                try:
                    drow = con.execute("SELECT MAX(day) FROM hits WHERE day < ?", (today,)).fetchone()
                    latest_day = drow[0] if drow else None
                    if latest_day:
                        qrows = con.execute(
                            "SELECT day, preset, code, name, scans, first_price FROM hits WHERE day = ?",
                            (latest_day,),
                        ).fetchall()
                        rows = [
                            {"day": r[0], "preset": r[1], "code": r[2], "name": r[3], "scans": r[4] or 1, "first_price": r[5]}
                            for r in qrows
                        ]
                        source = f"local_cond_hits:{latest_day}"
                finally:
                    con.close()
            except Exception as e:
                self._record_error(server_now, strategy, "cond_hits.sqlite 읽기 실패", str(e))

        self._cond_raw_cache[today] = (source, rows)
        return source, rows

    def _load_prev_cond_signals(
        self, today: str, server_now: datetime, strategy: str, allowed_kinds: tuple[str, ...]
    ) -> tuple[str, list[dict]]:
        """전날 조건검색 신호를 presets[].kind(allowed_kinds)로 걸러 순위 매긴다.
        kind를 못 받으면 매수하지 않고 이유를 기록한 뒤 빈 목록을 반환한다."""
        ckey = (today, strategy)
        if ckey in self._cond_kind_cache:
            return self._cond_kind_cache[ckey]

        cfg = CONFIG[strategy]
        source, rows = self._load_raw_prev_cond_rows(today, server_now, strategy, history_days=int(cfg["history_days"]))
        preset_kinds = self._load_preset_kinds(today, server_now, strategy)

        # signals_file 항목 자체에 kind가 명시된 시험 입력은 예외적으로 허용
        has_inline_kind = bool(self.signals_file and rows and any(r.get("kind") for r in rows))
        if not preset_kinds and not has_inline_kind:
            msg = f"프리셋 종류(presets[].kind)를 받지 못해 오늘 {strategy} 신규 매수를 생략합니다(허용: {','.join(allowed_kinds)})"
            self._skip_once(server_now, strategy, "*", "no_preset_kinds", reason=msg)
            self._cond_kind_cache[ckey] = ("no_preset_kinds", [])
            return "no_preset_kinds", []

        allowed_set = set(allowed_kinds)
        by_code: dict[str, dict] = {}
        for r in rows:
            code = str(r.get("code") or "").strip().zfill(6)
            if not code.isdigit():
                continue
            pid = str(r.get("preset") or "")
            pkind = (preset_kinds or {}).get(pid) or (str(r.get("kind") or "").strip() if has_inline_kind else "")
            if pkind not in allowed_set:
                continue
            rec = by_code.setdefault(
                code,
                {
                    "code": code,
                    "name": str(r.get("name") or code).strip(),
                    "day": str(r.get("day") or ""),
                    "presets": set(),
                    "kinds": set(),
                    "scans": 0,
                },
            )
            if pid:
                rec["presets"].add(pid)
            if pkind:
                rec["kinds"].add(pkind)
            rec["scans"] += int(r.get("scans") or 1)

        ranked = sorted(by_code.values(), key=lambda x: (-len(x["presets"]), -x["scans"], x["code"]))
        out = [
            {
                "code": x["code"],
                "name": x["name"],
                "day": x["day"],
                "presets": sorted(x["presets"]),
                "kinds": sorted(x["kinds"]),
                "scans": x["scans"],
            }
            for x in ranked
        ]
        self._cond_kind_cache[ckey] = (source, out)
        self.logger.write(
            server_now, strategy, "candidates",
            source=source, allowed_kinds=list(allowed_kinds), count=len(out),
            codes=[x["code"] for x in out[:15]],
            reason=f"전날 조건검색({','.join(allowed_kinds)}) 신호 종목 집계",
        )
        return source, out

    # ── 전략 1: cond_next_open (전날 단타·단스 조건검색 → 다음 날 시가 동시호가) ─
    def _run_cond_next_open(self, st: dict, server_now: datetime, kr_by_code: dict[str, dict]) -> dict:
        strat = "cond_next_open"
        cfg = CONFIG[strat]
        today = server_now.strftime("%Y-%m-%d")
        hm = server_now.hour * 60 + server_now.minute
        open_orders = self._strategy_open_orders(strat, st)
        positions = self._strategy_positions(strat, st)
        held_codes = {p["code"] for p in positions}
        open_buy_codes = {o["code"] for o in open_orders if o.get("side") == "buy"}

        # ① 08:40~08:59 시가 동시호가 매수
        if parse_hm(cfg["entry_start"]) <= hm <= parse_hm(cfg["entry_end"]):
            active_slots = len(held_codes | open_buy_codes)
            max_pos = int(cfg["max_positions"])
            _src, cands = self._load_prev_cond_signals(today, server_now, strat, tuple(cfg["allowed_kinds"]))
            attempted = set(self.state.data["cond_attempted"].get(today, []))

            if active_slots >= max_pos:
                self.logger.write(server_now, strat, "decision", reason=f"최대 보유 슬롯({max_pos}종목) 도달 — 신규 매수 생략")
                for cand in cands:
                    code, name = cand["code"], cand["name"]
                    if code in held_codes or code in open_buy_codes or code in attempted:
                        continue
                    kr_px = int((kr_by_code.get(code) or {}).get("price") or 0)
                    if kr_px > 0 and kr_px < int(cfg["min_price"]):
                        continue
                    self._record_missed(
                        server_now, strat, code, name, kr_px,
                        f"최대 보유 슬롯({max_pos}종목) 도달로 매수 건너뜀", miss_kind="max_positions",
                    )
            else:
                for cand in cands:
                    if self.is_halted(today):
                        break
                    code, name = cand["code"], cand["name"]
                    if code in held_codes or code in open_buy_codes or code in attempted:
                        continue
                    kr_row = kr_by_code.get(code)
                    kr_px = int(kr_row.get("price") or 0) if kr_row else 0
                    if active_slots >= max_pos:
                        if not (kr_px > 0 and kr_px < int(cfg["min_price"])):
                            self._record_missed(
                                server_now, strat, code, name, kr_px,
                                f"최대 보유 슬롯({max_pos}종목) 도달로 매수 건너뜀", miss_kind="max_positions",
                            )
                        continue
                    # 다른 전략이 보유·미체결 중이면 quote 호출 전에 먼저 걸러 KIS 절약
                    owner = self._code_owner(code, st)
                    if owner is not None and owner != strat:
                        self.logger.write(
                            server_now, strat, "skip", code=code, name=name, side="buy", owner=owner,
                            reason=f"다른 전략({owner})이 보유·미체결 중인 종목 — 중복 진입 금지",
                        )
                        continue
                    # /api/kr-stocks 캐시로 최소가·예산 1차 사전 검증 (quote 전)
                    binfo = self._strategy_budget_info(strat, st)
                    slot_budget = binfo["budget_cap"] * float(cfg["slot_fraction"])
                    budget = min(slot_budget, binfo["effective_buy_limit"])
                    if binfo["effective_buy_limit"] < int(cfg["min_price"]):
                        msg = f"전략 예산 초과 방지(쓴 돈 {binfo['spent']:,.0f}원 / 한도 {binfo['budget_cap']:,.0f}원, 남은 예산 {binfo['remaining']:,.0f}원)"
                        self.logger.write(
                            server_now, strat, "skip", code=code, name=name, side="buy",
                            spent=round(binfo["spent"]), budget_cap=round(binfo["budget_cap"]),
                            remaining=round(binfo["remaining"]), reason=msg,
                        )
                        self._record_missed(server_now, strat, code, name, kr_px, msg, miss_kind="budget")
                        continue
                    if kr_px > 0 and kr_px < int(cfg["min_price"]):
                        self.logger.write(server_now, strat, "skip", code=code, name=name, reason=f"기준가({kr_px}원) 최소가 미만")
                        continue
                    if kr_px > 0 and self._calc_buy_qty(budget, "market", None, kr_px) <= 0:
                        msg = f"종목당 한도(약 {budget:,.0f}원)보다 1주 가격({kr_px:,}원)이 비싸 매수 생략 — 오늘은 이 종목 다시 기록 안 함"
                        self._skip_once(
                            server_now, strat, code, "slot",
                            name=name, side="buy", spent=round(binfo["spent"]), budget_cap=round(binfo["budget_cap"]),
                            remaining=round(binfo["remaining"]), slot_budget=round(budget), reason=msg,
                        )
                        self._record_missed(server_now, strat, code, name, kr_px, msg, miss_kind="budget")
                        continue
                    if not self.client.can_quote(code):
                        self.logger.write(
                            server_now, strat, "decision", code=code, name=name,
                            reason=f"동시 quote 상한({CONFIG['max_concurrent_quotes']}종목) 도달 — 나머지 후보 다음 주기로 이월",
                        )
                        break

                    # 실제 주문 직전 종목만 /api/paper/quote 호출
                    q = self._safe_quote(strat, server_now, code, name=name, session="auc_open")
                    if not q:
                        continue
                    pr = q.get("price") or {}
                    ref_px = int(pr.get("price") or pr.get("prev_close") or kr_px or 0)
                    if ref_px < int(cfg["min_price"]):
                        self.logger.write(server_now, strat, "skip", code=code, name=name, reason=f"기준가({ref_px}원) 최소가 미만")
                        continue
                    binfo = self._strategy_budget_info(strat, st)
                    budget = min(binfo["budget_cap"] * float(cfg["slot_fraction"]), binfo["effective_buy_limit"])
                    qty = self._calc_buy_qty(budget, "market", None, ref_px)
                    reason = f"전날 단타·단스 조건검색({','.join(cand['presets']) or 'signal'}) → 시가 동시호가 매수(전략 예산 중 {int(cfg['slot_fraction']*100)}%)"
                    ok, st = self._submit_order(
                        strat, st, server_now, code, name, "buy", "market", None, qty, "auc_open", reason,
                        ref_quote=q, ref_price_hint=ref_px,
                    )
                    if ok:
                        attempted.add(code)
                        self.state.data["cond_attempted"][today] = sorted(attempted)
                        active_slots += 1
                        open_buy_codes.add(code)

        # ② 정규장(09:00~15:19): +5% 익절 지정가 유지 + -3% 손절 감시
        if parse_hm("09:00") <= hm < parse_hm("15:20"):
            st = self._monitor_tp_sl_regular(
                strat, st, server_now, kr_by_code,
                take_profit_pct=float(cfg["take_profit_pct"]),
                stop_loss_pct=float(cfg["stop_loss_pct"]),
            )

        # ③ 15:20~15:29 종가 동시호가: 5거래일 이상 보유 종목 종가 정리
        if parse_hm(cfg["eod_close_start"]) <= hm <= parse_hm(cfg["eod_close_end"]):
            max_days = int(cfg["max_hold_trading_days"])
            for pos in self._strategy_positions(strat, st):
                if self.is_halted(today):
                    break
                code, name = pos["code"], pos["name"]
                entry_day = pos.get("entry_day") or today
                held_days = count_trading_days(entry_day, today)
                if held_days < max_days:
                    continue
                open_orders = self._strategy_open_orders(strat, st)
                if any(o.get("code") == code and o.get("side") == "sell" and o.get("session") == "auc_close" for o in open_orders):
                    continue
                for o in [o for o in open_orders if o.get("code") == code and o.get("side") == "sell"]:
                    _ok, st = self._cancel_order(strat, st, server_now, o, f"{held_days}거래일 만기 종가 정리 전 기존 매도 취소")
                q = self._safe_quote(strat, server_now, code, name=name, session="auc_close")
                refreshed = next((p for p in self._strategy_positions(strat, st) if p["code"] == code), pos)
                sqty = int(refreshed.get("sellable") or 0)
                _ok, st = self._submit_order(
                    strat, st, server_now, code, name, "sell", "market", None, sqty, "auc_close",
                    f"보유 {held_days}거래일 경과(진입 {entry_day}, 기준 {max_days}거래일) → 종가 동시호가 정리",
                    ref_quote=q,
                )
        return st

    # ── 전략 2: gap_pullback (09:00~09:30 갭상승 눌림 매수, +4% 익절 / -2% 손절 / 15:15 전 정리) ─
    def _run_gap_pullback(self, st: dict, server_now: datetime, kr_rows: list[dict], kr_by_code: dict[str, dict]) -> dict:
        strat = "gap_pullback"
        cfg = CONFIG[strat]
        today = server_now.strftime("%Y-%m-%d")
        hm = server_now.hour * 60 + server_now.minute

        # ⓪ 밤새 남은 전날 보유분(entry_day < 오늘) 최우선 정리 (08:40~08:59 시가 / 09:00~15:19 정규장)
        st = self._flatten_overnight_intraday(strat, st, server_now, kr_by_code)

        open_orders = self._strategy_open_orders(strat, st)
        positions = self._strategy_positions(strat, st)
        held_codes = {p["code"] for p in positions}
        open_buy_codes = {o["code"] for o in open_orders if o.get("side") == "buy"}

        # ① 09:00~09:30 /api/kr-stocks로 1차 후보 선별 → 실제 주문 직전 종목만 quote(최대 2종목)
        if parse_hm(cfg["entry_start"]) <= hm <= parse_hm(cfg["entry_end"]):
            active_slots = len(held_codes | open_buy_codes)
            max_pos = int(cfg["max_positions"])
            min_val = float(cfg["min_trading_value"]) * (0.2 if hm < parse_hm("09:05") else 1.0)
            pre = []
            for s in kr_rows:
                if (s.get("kind") or "stock") != "stock":
                    continue
                code = str(s.get("code") or "").strip()
                px = float(s.get("price") or 0)
                chg = s.get("change_pct")
                if not code or px < float(cfg["min_price"]) or chg is None:
                    continue
                if not (float(cfg["prefilter_chg_min"]) <= float(chg) <= float(cfg["prefilter_chg_max"])):
                    continue
                val = float(s.get("value") or (px * float(s.get("volume") or 0)))
                if val < min_val:
                    continue
                pre.append({
                    "code": code,
                    "name": str(s.get("name") or code),
                    "price": int(px),
                    "change_pct": float(chg),
                    "value": val,
                })
            pre.sort(key=lambda x: -x["value"])
            shortlist = pre[: int(cfg["candidate_cap"])]
            attempted = set(self.state.data["gap_attempted"].get(today, []))

            if active_slots >= max_pos:
                for cand in shortlist:
                    code, name = cand["code"], cand["name"]
                    if code in held_codes or code in open_buy_codes or code in attempted:
                        continue
                    self._record_missed(
                        server_now, strat, code, name, cand["price"],
                        f"최대 보유 슬롯({max_pos}종목) 도달로 매수 건너뜀", miss_kind="max_positions",
                    )
            else:
                self.logger.write(
                    server_now, strat, "candidates",
                    source="api_kr_stocks", count=len(shortlist),
                    codes=[x["code"] for x in shortlist],
                    reason="갭상승 1차 후보(/api/kr-stocks 거래대금 상위)",
                )
                for cand in shortlist:
                    if self.is_halted(today):
                        break
                    code, name = cand["code"], cand["name"]
                    if code in held_codes or code in open_buy_codes or code in attempted:
                        continue
                    if active_slots >= max_pos:
                        self._record_missed(
                            server_now, strat, code, name, cand["price"],
                            f"최대 보유 슬롯({max_pos}종목) 도달로 매수 건너뜀", miss_kind="max_positions",
                        )
                        continue
                    # quote 호출 전 중복 보유·예산 먼저 점검 (KIS 절약)
                    owner = self._code_owner(code, st)
                    if owner is not None and owner != strat:
                        self.logger.write(
                            server_now, strat, "skip", code=code, name=name, side="buy", owner=owner,
                            reason=f"다른 전략({owner})이 보유·미체결 중인 종목 — 중복 진입 금지",
                        )
                        continue
                    binfo = self._strategy_budget_info(strat, st)
                    budget = min(binfo["budget_cap"] * float(cfg["slot_fraction"]), binfo["effective_buy_limit"])
                    if binfo["effective_buy_limit"] < int(cfg["min_price"]):
                        msg = f"전략 예산 초과 방지(쓴 돈 {binfo['spent']:,.0f}원 / 한도 {binfo['budget_cap']:,.0f}원, 남은 예산 {binfo['remaining']:,.0f}원)"
                        self.logger.write(
                            server_now, strat, "skip", code=code, name=name, side="buy",
                            spent=round(binfo["spent"]), budget_cap=round(binfo["budget_cap"]),
                            remaining=round(binfo["remaining"]), reason=msg,
                        )
                        self._record_missed(server_now, strat, code, name, cand["price"], msg, miss_kind="budget")
                        continue
                    if self._calc_buy_qty(budget, "limit", cand["price"], cand["price"]) <= 0:
                        msg = f"종목당 한도(약 {budget:,.0f}원)보다 1주 가격({cand['price']:,}원)이 비싸 매수 생략 — 오늘은 이 종목 다시 기록 안 함"
                        self._skip_once(
                            server_now, strat, code, "slot",
                            name=name, side="buy", spent=round(binfo["spent"]), budget_cap=round(binfo["budget_cap"]),
                            remaining=round(binfo["remaining"]), slot_budget=round(budget), reason=msg,
                        )
                        self._record_missed(server_now, strat, code, name, cand["price"], msg, miss_kind="budget")
                        continue
                    if not self.client.can_quote(code):
                        self.logger.write(
                            server_now, strat, "decision", code=code, name=name,
                            reason=f"동시 quote 상한({CONFIG['max_concurrent_quotes']}종목) 도달 — 나머지 후보 다음 주기로 이월",
                        )
                        break

                    q = self._safe_quote(strat, server_now, code, name=name, session="regular")
                    if not q:
                        continue
                    pr = q.get("price") or {}
                    tr = q.get("trade") or {}
                    op = int(pr.get("open") or 0)
                    prev_c = int(pr.get("prev_close") or 0)
                    last = int(tr.get("price") or pr.get("price") or 0)
                    lower = int(pr.get("lower") or 0) or None
                    upper = int(pr.get("upper") or 0) or None
                    if op <= 0 or prev_c <= 0 or last <= 0:
                        continue
                    gap_pct = (op / prev_c - 1.0) * 100.0
                    if not (float(cfg["gap_min_pct"]) <= gap_pct <= float(cfg["gap_max_pct"])):
                        attempted.add(code)
                        self.state.data["gap_attempted"][today] = sorted(attempted)
                        self.logger.write(
                            server_now, strat, "skip", code=code, name=name,
                            reason=f"시가 갭({gap_pct:+.2f}%) 범위(+{cfg['gap_min_pct']}~+{cfg['gap_max_pct']}%) 밖 — 당일 재조회 제외",
                            ref_quote=summarize_quote(q),
                        )
                        continue
                    target_buy = round_tick(op * (1.0 + float(cfg["pullback_pct"]) / 100.0), mode="down", lower=lower, upper=upper)
                    if last <= target_buy * (1.0 + float(cfg["stop_loss_pct"]) / 100.0):
                        self.logger.write(
                            server_now, strat, "skip", code=code, name=name,
                            reason=f"현재가({last:,})가 이미 눌림가({target_buy:,}) 대비 손절선 아래 — 진입 보류",
                            ref_quote=summarize_quote(q),
                        )
                        attempted.add(code)
                        self.state.data["gap_attempted"][today] = sorted(attempted)
                        continue
                    binfo = self._strategy_budget_info(strat, st)
                    budget = min(binfo["budget_cap"] * float(cfg["slot_fraction"]), binfo["effective_buy_limit"])
                    qty = self._calc_buy_qty(budget, "limit", target_buy, last)
                    reason = f"갭상승 +{gap_pct:.2f}%(시가 {op:,}/전일 {prev_c:,}) → 시가 대비 {cfg['pullback_pct']}% 눌림 지정가({target_buy:,}원) 매수"
                    ok, st = self._submit_order(
                        strat, st, server_now, code, name, "buy", "limit", target_buy, qty, "regular", reason,
                        ref_quote=q, ref_price_hint=last,
                    )
                    if ok:
                        attempted.add(code)
                        self.state.data["gap_attempted"][today] = sorted(attempted)
                        active_slots += 1
                        open_buy_codes.add(code)

        # ② 09:30 이후 이 전략의 미체결 매수 주문 자동 취소
        if hm > parse_hm(cfg["entry_end"]):
            for o in [x for x in self._strategy_open_orders(strat, st) if x.get("side") == "buy"]:
                _ok, st = self._cancel_order(strat, st, server_now, o, f"진입 시간({cfg['entry_end']}) 종료로 미체결 매수 취소")

        # ③ 정규장 보유 종목 익절(+4% 지정가) + 손절(-2% 시장가) 감시 (전일 잔고는 ⓪에서 정리하므로 제외)
        if parse_hm("09:00") <= hm < parse_hm(cfg["flatten_start"]):
            st = self._monitor_tp_sl_regular(
                strat, st, server_now, kr_by_code,
                take_profit_pct=float(cfg["take_profit_pct"]),
                stop_loss_pct=float(cfg["stop_loss_pct"]),
                skip_prev_day=True,
            )

        # ④ 15:10~15:19: 이 전략의 미체결 전부 취소 + 이 전략 보유 잔고 시장가 전량 정리
        if parse_hm(cfg["flatten_start"]) <= hm < parse_hm("15:20"):
            order_meta = self.state.data["order_meta"]
            for o in self._strategy_open_orders(strat, st):
                if (order_meta.get(str(o.get("id"))) or {}).get("tag") == "overnight_fix":
                    continue
                _ok, st = self._cancel_order(strat, st, server_now, o, f"{cfg['flatten_deadline']} 전 당일 정리: 미체결 취소")
            for pos in self._strategy_positions(strat, st):
                if self.is_halted(today):
                    break
                entry_day = pos.get("entry_day") or ""
                if entry_day and entry_day < today:
                    continue
                code, name = pos["code"], pos["name"]
                sqty = int(pos.get("sellable") or 0)
                if sqty <= 0:
                    continue
                q = self._safe_quote(strat, server_now, code, name=name, session="regular")
                _ok, st = self._submit_order(
                    strat, st, server_now, code, name, "sell", "market", None, sqty, "regular",
                    f"당일 {cfg['flatten_deadline']} 전 일괄 정리", ref_quote=q,
                )
        return st

    # ── 전략 3: close_to_open (15:20 종가 매수 → 다음 날 넥스트 -2% 손절 / 시가 매도) ─
    def _select_close_candidates(self, server_now: datetime, kr_rows: list[dict]) -> list[dict]:
        cfg = CONFIG["close_to_open"]
        cands = []
        for s in kr_rows:
            if (s.get("kind") or "stock") != "stock":
                continue
            code = str(s.get("code") or "").strip()
            px = float(s.get("price") or 0)
            chg = s.get("change_pct")
            if not code or px < float(cfg["min_price"]) or chg is None:
                continue
            if not (float(cfg["chg_min_pct"]) <= float(chg) <= float(cfg["chg_max_pct"])):
                continue
            val = float(s.get("value") or (px * float(s.get("volume") or 0)))
            cands.append({
                "code": code,
                "name": str(s.get("name") or code),
                "price": int(px),
                "change_pct": float(chg),
                "value": val,
            })
        cands.sort(key=lambda x: -x["value"])
        out = cands[: int(cfg["candidate_cap"])]
        self.logger.write(
            server_now, "close_to_open", "candidates",
            source="api_kr_stocks", count=len(out),
            codes=[x["code"] for x in out],
            reason=f"강한 종목(+{cfg['chg_min_pct']}%~+{cfg['chg_max_pct']}%, 거래대금 상위) 선별",
        )
        return out

    def _run_close_to_open(self, st: dict, server_now: datetime, kr_rows: list[dict], kr_by_code: dict[str, dict]) -> dict:
        strat = "close_to_open"
        cfg = CONFIG[strat]
        today = server_now.strftime("%Y-%m-%d")
        hm = server_now.hour * 60 + server_now.minute
        open_orders = self._strategy_open_orders(strat, st)
        positions = self._strategy_positions(strat, st)
        held_codes = {p["code"] for p in positions}
        open_buy_codes = {o["code"] for o in open_orders if o.get("side") == "buy"}

        # ①-0: 다음 날 08:00~08:50 넥스트 프리마켓 -2% 손절 (넥스트 종목만)
        if parse_hm(cfg["nxt_pre_start"]) <= hm < parse_hm(cfg["nxt_pre_end"]):
            st = self._monitor_nxt_pre_exits(
                strat, st, server_now,
                stop_loss_pct=float(cfg["nxt_stop_loss_pct"]),
                take_profit_pct=None,
            )

        # ① 다음 날 시가 동시호가 매도 (08:40~08:59)
        if parse_hm(cfg["sell_start"]) <= hm <= parse_hm(cfg["sell_end"]):
            for pos in self._strategy_positions(strat, st):
                if self.is_halted(today):
                    break
                code, name = pos["code"], pos["name"]
                entry_day = pos.get("entry_day") or ""
                if entry_day == today:
                    continue
                if any(o.get("code") == code and o.get("side") == "sell" for o in self._strategy_open_orders(strat, st)):
                    continue
                sqty = int(pos.get("sellable") or 0)
                if sqty <= 0:
                    continue
                q = self._safe_quote(strat, server_now, code, name=name, session="auc_open")
                _ok, st = self._submit_order(
                    strat, st, server_now, code, name, "sell", "market", None, sqty, "auc_open",
                    f"전일({entry_day or '이전'}) 종가 매수분 → 다음 날 시가 동시호가 매도", ref_quote=q,
                )

        # ①-보조: 09:00~09:10 시가 미청산 잔고 정규장 시장가 정리
        if parse_hm("09:00") <= hm <= parse_hm(cfg["fallback_sell_end"]):
            for pos in self._strategy_positions(strat, st):
                if self.is_halted(today):
                    break
                code, name = pos["code"], pos["name"]
                entry_day = pos.get("entry_day") or ""
                if entry_day == today:
                    continue
                if any(o.get("code") == code and o.get("side") == "sell" for o in self._strategy_open_orders(strat, st)):
                    continue
                sqty = int(pos.get("sellable") or 0)
                if sqty <= 0:
                    continue
                q = self._safe_quote(strat, server_now, code, name=name, session="regular")
                _ok, st = self._submit_order(
                    strat, st, server_now, code, name, "sell", "market", None, sqty, "regular",
                    f"전일({entry_day or '이전'}) 잔고 시가 미청산 → 정규장 초반 시장가 정리", ref_quote=q,
                )

        # ② 15:15~15:19: 강한 종목 선별 (/api/kr-stocks만 사용, quote 호출 0건)
        if parse_hm(cfg["scan_start"]) <= hm <= parse_hm(cfg["scan_end"]):
            selected = self._select_close_candidates(server_now, kr_rows)
            self.state.data["selected_close"][today] = selected
            self.logger.write(
                server_now, strat, "decision",
                count=len(selected),
                codes=[x["code"] for x in selected[: int(cfg["max_positions"])]],
                reason="15:15~15:19 강한 종목 선별 완료(/api/kr-stocks 전용) — 15:20 종가 동시호가 접수 대기",
            )
            if self.dry_run and selected:
                active_slots = len(held_codes | open_buy_codes)
                max_pos = int(cfg["max_positions"])
                for cand in selected:
                    code, name = cand["code"], cand["name"]
                    if code in held_codes or code in open_buy_codes:
                        continue
                    if active_slots >= max_pos:
                        self._record_missed(
                            server_now, strat, code, name, cand["price"],
                            f"최대 보유 슬롯({max_pos}종목) 도달로 매수 건너뜀", miss_kind="max_positions",
                        )
                        continue
                    binfo = self._strategy_budget_info(strat, st)
                    budget = min(binfo["budget_cap"] * float(cfg["slot_fraction"]), binfo["effective_buy_limit"])
                    qty = self._calc_buy_qty(budget, "market", None, cand["price"])
                    reason = f"15:15~15:19 선별(+{cand['change_pct']:.2f}%, 거래대금 상위) → 15:20 종가 동시호가 매수 예정"
                    ok, st = self._submit_order(
                        strat, st, server_now, code, name, "buy", "market", None, qty, "auc_close", reason,
                        ref_quote=None, ref_price_hint=cand["price"],
                    )
                    if ok:
                        active_slots += 1

        # ③ 15:20~15:28: 종가 동시호가(auc_close) 실제 매수 접수 (주문 직전만 quote, 동시 2종목 이하)
        if parse_hm(cfg["buy_start"]) <= hm <= parse_hm(cfg["buy_end"]):
            active_slots = len(held_codes | open_buy_codes)
            max_pos = int(cfg["max_positions"])
            selected = self.state.data["selected_close"].get(today) or self._select_close_candidates(server_now, kr_rows)
            self.state.data["selected_close"][today] = selected
            attempted = set(self.state.data["close_attempted"].get(today, []))

            if active_slots >= max_pos:
                for cand in selected:
                    code, name = cand["code"], cand["name"]
                    if code in held_codes or code in open_buy_codes or code in attempted:
                        continue
                    self._record_missed(
                        server_now, strat, code, name, cand.get("price"),
                        f"최대 보유 슬롯({max_pos}종목) 도달로 매수 건너뜀", miss_kind="max_positions",
                    )
            else:
                for cand in selected:
                    if self.is_halted(today):
                        break
                    code, name = cand["code"], cand["name"]
                    if code in held_codes or code in open_buy_codes or code in attempted:
                        continue
                    kr_row = kr_by_code.get(code)
                    kr_px = int((kr_row or {}).get("price") or cand.get("price") or 0)
                    if active_slots >= max_pos:
                        self._record_missed(
                            server_now, strat, code, name, kr_px,
                            f"최대 보유 슬롯({max_pos}종목) 도달로 매수 건너뜀", miss_kind="max_positions",
                        )
                        continue
                    owner = self._code_owner(code, st)
                    if owner is not None and owner != strat:
                        self.logger.write(
                            server_now, strat, "skip", code=code, name=name, side="buy", owner=owner,
                            reason=f"다른 전략({owner})이 보유·미체결 중인 종목 — 중복 진입 금지",
                        )
                        continue
                    kr_chg = (kr_row or {}).get("change_pct")
                    if kr_chg is not None and not (float(cfg["chg_min_pct"]) <= float(kr_chg) <= float(cfg["chg_max_pct"])):
                        self.logger.write(
                            server_now, strat, "skip", code=code, name=name,
                            reason=f"/api/kr-stocks 등락률({kr_chg}%)이 범위(+{cfg['chg_min_pct']}~+{cfg['chg_max_pct']}%) 이탈",
                        )
                        continue
                    binfo = self._strategy_budget_info(strat, st)
                    budget = min(binfo["budget_cap"] * float(cfg["slot_fraction"]), binfo["effective_buy_limit"])
                    if kr_px > 0 and self._calc_buy_qty(budget, "market", None, kr_px) <= 0:
                        msg = f"종목당 한도(약 {budget:,.0f}원)보다 1주 가격({kr_px:,}원)이 비싸 매수 생략 — 오늘은 이 종목 다시 기록 안 함"
                        self._skip_once(
                            server_now, strat, code, "slot",
                            name=name, side="buy", spent=round(binfo["spent"]), budget_cap=round(binfo["budget_cap"]),
                            remaining=round(binfo["remaining"]), slot_budget=round(budget), reason=msg,
                        )
                        self._record_missed(server_now, strat, code, name, kr_px, msg, miss_kind="budget")
                        continue
                    if not self.client.can_quote(code):
                        self.logger.write(
                            server_now, strat, "decision", code=code, name=name,
                            reason=f"동시 quote 상한({CONFIG['max_concurrent_quotes']}종목) 도달 — 나머지 후보 다음 주기로 이월",
                        )
                        break

                    q = self._safe_quote(strat, server_now, code, name=name, session="auc_close")
                    if not q:
                        continue
                    pr = q.get("price") or {}
                    ref_px = int(pr.get("price") or kr_px or 0)
                    rate = pr.get("rate")
                    if rate is not None and not (float(cfg["chg_min_pct"]) <= float(rate) <= float(cfg["chg_max_pct"])):
                        self.logger.write(
                            server_now, strat, "skip", code=code, name=name,
                            reason=f"종가 직전 등락률({rate}%)이 범위(+{cfg['chg_min_pct']}~+{cfg['chg_max_pct']}%) 이탈",
                            ref_quote=summarize_quote(q),
                        )
                        continue
                    binfo = self._strategy_budget_info(strat, st)
                    budget = min(binfo["budget_cap"] * float(cfg["slot_fraction"]), binfo["effective_buy_limit"])
                    qty = self._calc_buy_qty(budget, "market", None, ref_px)
                    chg_txt = f"+{rate:.2f}%" if rate is not None else f"+{cand['change_pct']:.2f}%"
                    reason = f"강한 종목({chg_txt}, 거래대금 상위) → 종가 동시호가 매수"
                    ok, st = self._submit_order(
                        strat, st, server_now, code, name, "buy", "market", None, qty, "auc_close", reason,
                        ref_quote=q, ref_price_hint=ref_px,
                    )
                    if ok:
                        attempted.add(code)
                        self.state.data["close_attempted"][today] = sorted(attempted)
                        active_slots += 1
                        open_buy_codes.add(code)
        return st

    # ── 전략 4: leader_open (전날 주도주 선별 → 다음 날 시가 매수, +4%/-2%/15:10 정리) ─
    def _select_leader_candidates(self, server_now: datetime, kr_rows: list[dict]) -> list[dict]:
        """전날 장 마감 기준 거래대금 상위 30 보통주 중 +5% 이상·+29% 미만·1,000원 이상."""
        cfg = CONFIG["leader_open"]
        today = server_now.strftime("%Y-%m-%d")
        pool = []
        for s in kr_rows:
            if not is_common_stock(s):
                continue
            code = str(s.get("code") or "").strip()
            px = float(s.get("price") or 0)
            chg = s.get("change_pct")
            if px < float(cfg["min_price"]) or chg is None:
                continue
            val = float(s.get("value") or (px * float(s.get("volume") or 0)))
            if val <= 0:
                continue
            pool.append({
                "code": code,
                "name": str(s.get("name") or code),
                "price": int(px),
                "change_pct": float(chg),
                "value": val,
                "day": today,
            })
        pool.sort(key=lambda x: -x["value"])
        top30 = pool[: int(cfg["top_value_rank"])]
        out = [
            x for x in top30
            if float(cfg["chg_min_pct"]) <= x["change_pct"] < float(cfg["chg_max_pct"])
        ]
        self.logger.write(
            server_now, "leader_open", "candidates",
            source="api_kr_stocks", top_pool=len(top30), count=len(out),
            codes=[x["code"] for x in out],
            reason=f"전날 주도주 선별(거래대금 상위 {cfg['top_value_rank']} 보통주 중 +{cfg['chg_min_pct']}%~<{cfg['chg_max_pct']}%)",
        )
        return out

    def _run_leader_open(self, st: dict, server_now: datetime, kr_rows: list[dict], kr_by_code: dict[str, dict]) -> dict:
        strat = "leader_open"
        cfg = CONFIG[strat]
        today = server_now.strftime("%Y-%m-%d")
        hm = server_now.hour * 60 + server_now.minute

        # ⓪ 밤새 남은 전날 보유분(entry_day < 오늘) 최우선 정리 (08:40~08:59 시가 / 09:00~15:19 정규장)
        st = self._flatten_overnight_intraday(strat, st, server_now, kr_by_code)

        open_orders = self._strategy_open_orders(strat, st)
        positions = self._strategy_positions(strat, st)
        held_codes = {p["code"] for p in positions}
        open_buy_codes = {o["code"] for o in open_orders if o.get("side") == "buy"}

        # ① 다음 거래일 08:40~08:59 시가 동시호가 매수 (전날 저장된 주도주 상위 5종목)
        if parse_hm(cfg["entry_start"]) <= hm <= parse_hm(cfg["entry_end"]):
            saved = self.state.data["selected_leader"]
            prev_days = sorted(d for d in saved.keys() if d < today)
            cands = saved.get(prev_days[-1], []) if prev_days else []
            if not prev_days:
                self._skip_once(
                    server_now, strat, "*", "no_prev_leader",
                    reason="전날(15:31~20:00) 저장된 주도주 후보가 없어 오늘 시가 매수 생략",
                )
            else:
                active_slots = len(held_codes | open_buy_codes)
                max_pos = int(cfg["max_positions"])
                attempted = set(self.state.data["leader_attempted"].get(today, []))
                if active_slots >= max_pos:
                    self.logger.write(server_now, strat, "decision", reason=f"최대 보유 슬롯({max_pos}종목) 도달 — 신규 매수 생략")
                    for cand in cands:
                        code, name = cand["code"], cand["name"]
                        if code in held_codes or code in open_buy_codes or code in attempted:
                            continue
                        kr_px = int((kr_by_code.get(code) or {}).get("price") or cand.get("price") or 0)
                        self._record_missed(
                            server_now, strat, code, name, kr_px,
                            f"최대 보유 슬롯({max_pos}종목) 도달로 매수 건너뜀", miss_kind="max_positions",
                        )
                else:
                    for cand in cands:
                        if self.is_halted(today):
                            break
                        code, name = cand["code"], cand["name"]
                        if code in held_codes or code in open_buy_codes or code in attempted:
                            continue
                        kr_px = int((kr_by_code.get(code) or {}).get("price") or cand.get("price") or 0)
                        if active_slots >= max_pos:
                            self._record_missed(
                                server_now, strat, code, name, kr_px,
                                f"최대 보유 슬롯({max_pos}종목) 도달로 매수 건너뜀", miss_kind="max_positions",
                            )
                            continue
                        others = self._code_owners(code, st) - {strat}
                        if others:
                            if others <= LEADER_OVERLAP_OWNERS:
                                self.logger.write(
                                    server_now, strat, "overlap", code=code, name=name, side="buy",
                                    owners=sorted(others),
                                    reason="③·⑤ 밤샘 보유 종목 — 같은 시가에 따로 매수(수량은 전략별 관리)",
                                )
                            else:
                                blocked = sorted(others - LEADER_OVERLAP_OWNERS)
                                self.logger.write(
                                    server_now, strat, "skip", code=code, name=name, side="buy",
                                    owner=blocked[0], owners=sorted(others),
                                    reason=f"다른 전략({','.join(blocked)})이 보유·미체결 중인 종목 — 중복 진입 금지",
                                )
                                continue
                        binfo = self._strategy_budget_info(strat, st)
                        budget = min(binfo["budget_cap"] * float(cfg["slot_fraction"]), binfo["effective_buy_limit"])
                        if binfo["effective_buy_limit"] < int(cfg["min_price"]):
                            msg = f"전략 예산 초과 방지(쓴 돈 {binfo['spent']:,.0f}원 / 한도 {binfo['budget_cap']:,.0f}원, 남은 예산 {binfo['remaining']:,.0f}원)"
                            self.logger.write(server_now, strat, "skip", code=code, name=name, side="buy", reason=msg)
                            self._record_missed(server_now, strat, code, name, kr_px, msg, miss_kind="budget")
                            continue
                        if kr_px > 0 and self._calc_buy_qty(budget, "market", None, kr_px) <= 0:
                            msg = f"종목당 한도(약 {budget:,.0f}원)보다 1주 가격({kr_px:,}원)이 비싸 매수 생략"
                            self._skip_once(server_now, strat, code, "slot", name=name, side="buy", reason=msg)
                            self._record_missed(server_now, strat, code, name, kr_px, msg, miss_kind="budget")
                            continue
                        if not self.client.can_quote(code):
                            self.logger.write(
                                server_now, strat, "decision", code=code, name=name,
                                reason=f"동시 quote 상한({CONFIG['max_concurrent_quotes']}종목) 도달 — 나머지 후보 다음 주기로 이월",
                            )
                            break
                        q = self._safe_quote(strat, server_now, code, name=name, session="auc_open")
                        if not q:
                            continue
                        pr = q.get("price") or {}
                        ref_px = int(pr.get("price") or pr.get("prev_close") or kr_px or 0)
                        if ref_px < int(cfg["min_price"]):
                            self.logger.write(server_now, strat, "skip", code=code, name=name, reason=f"기준가({ref_px}원) 최소가 미만")
                            continue
                        binfo = self._strategy_budget_info(strat, st)
                        budget = min(binfo["budget_cap"] * float(cfg["slot_fraction"]), binfo["effective_buy_limit"])
                        qty = self._calc_buy_qty(budget, "market", None, ref_px)
                        reason = f"전날({prev_days[-1]}) 주도주(+{cand['change_pct']:.2f}%, 거래대금 상위 {cfg['top_value_rank']}) → 시가 동시호가 매수"
                        ok, st = self._submit_order(
                            strat, st, server_now, code, name, "buy", "market", None, qty, "auc_open", reason,
                            ref_quote=q, ref_price_hint=ref_px,
                            allow_overlap_owners=LEADER_OVERLAP_OWNERS,
                        )
                        if ok:
                            attempted.add(code)
                            self.state.data["leader_attempted"][today] = sorted(attempted)
                            active_slots += 1
                            open_buy_codes.add(code)

        # ② 정규장(09:00~15:09): +4% 지정가 익절 / -2% 시장가 손절 (전일 잔고는 ⓪에서 정리하므로 제외)
        if parse_hm("09:00") <= hm < parse_hm(cfg["flatten_start"]):
            st = self._monitor_tp_sl_regular(
                strat, st, server_now, kr_by_code,
                take_profit_pct=float(cfg["take_profit_pct"]),
                stop_loss_pct=float(cfg["stop_loss_pct"]),
                skip_prev_day=True,
            )

        # ③ 15:10~15:19: 미체결 취소 + 보유 잔고 시장가 전량 정리
        if parse_hm(cfg["flatten_start"]) <= hm < parse_hm("15:20"):
            order_meta = self.state.data["order_meta"]
            for o in self._strategy_open_orders(strat, st):
                if (order_meta.get(str(o.get("id"))) or {}).get("tag") == "overnight_fix":
                    continue
                _ok, st = self._cancel_order(strat, st, server_now, o, f"{cfg['flatten_deadline']} 전 당일 정리: 미체결 취소")
            for pos in self._strategy_positions(strat, st):
                if self.is_halted(today):
                    break
                entry_day = pos.get("entry_day") or ""
                if entry_day and entry_day < today:
                    continue
                code, name = pos["code"], pos["name"]
                sqty = int(pos.get("sellable") or 0)
                if sqty <= 0:
                    continue
                q = self._safe_quote(strat, server_now, code, name=name, session="regular")
                _ok, st = self._submit_order(
                    strat, st, server_now, code, name, "sell", "market", None, sqty, "regular",
                    f"당일 {cfg['flatten_deadline']} 전 일괄 정리", ref_quote=q,
                )

        # ④ 15:31~20:00 사이 하루 한 번 전날 주도주 후보 저장 (다음 거래일 시가 매수용)
        if parse_hm(cfg["scan_start"]) <= hm <= parse_hm(cfg["scan_end"]):
            if today not in self.state.data["selected_leader"]:
                selected = self._select_leader_candidates(server_now, kr_rows)
                self.state.data["selected_leader"][today] = selected
                self.logger.write(
                    server_now, strat, "decision",
                    day=today, count=len(selected),
                    codes=[x["code"] for x in selected[: int(cfg["max_positions"])]],
                    reason="15:31~20:00 전날 주도주 후보 저장 완료 — 다음 거래일 08:40 시가 동시호가 대기",
                )
        return st

    # ── 전략 5: flow_evening (18:00~19:00 수급 상위 → 19:00~20:00 애프터 지정가 → 다음 날 아침 매도) ─
    def _select_flow_candidates(self, server_now: datetime, kr_rows: list[dict]) -> list[dict]:
        """거래대금 상위 40 보통주에 대해 /api/kr-flow/<code> (보조 /api/kr-investor/<code>) 조회 →
        기관 + 외국인 + 프로그램 순매수 금액 합계 상위 순으로 선별."""
        cfg = CONFIG["flow_evening"]
        today = server_now.strftime("%Y-%m-%d")

        pool = []
        for s in kr_rows:
            if not is_common_stock(s):
                continue
            code = str(s.get("code") or "").strip()
            px = float(s.get("price") or 0)
            if px < float(cfg["min_price"]):
                continue
            val = float(s.get("value") or (px * float(s.get("volume") or 0)))
            if val <= 0:
                continue
            pool.append({
                "code": code,
                "name": str(s.get("name") or code),
                "price": int(px),
                "value": val,
            })
        pool.sort(key=lambda x: -x["value"])
        top_pool = pool[: int(cfg["top_value_pool"])]

        scored = []
        prog_ok_cnt = 0
        flow_sources: set[str] = set()
        for item in top_pool:
            code, name, px = item["code"], item["name"], item["price"]
            fl, fl_src = self.client.get_kr_flow(code)
            inst_amt = 0
            frg_amt = 0
            prog_amt = 0
            has_prog = False
            inv_day = ""
            inv_src = ""

            if fl:
                flow_sources.add(f"kr_flow:{fl_src}")
                prog = fl.get("program")
                if isinstance(prog, dict) and prog.get("amt") is not None:
                    prog_amt = int(prog["amt"])
                    has_prog = True
                    prog_ok_cnt += 1
                conf = fl.get("confirmed") or {}
                c_row = conf.get("today") or conf.get("prev")
                if isinstance(c_row, dict):
                    inv_day = str(c_row.get("day") or "")
                    frg_d = c_row.get("frg") or {}
                    inst_d = c_row.get("inst") or {}
                    if frg_d.get("net_amt") is not None or inst_d.get("net_amt") is not None:
                        frg_amt = int(frg_d.get("net_amt") or 0)
                        inst_amt = int(inst_d.get("net_amt") or 0)
                        inv_src = f"kr_flow_confirmed({inv_day})"
                    else:
                        frg_amt = int(frg_d.get("net") or 0) * px
                        inst_amt = int(inst_d.get("net") or 0) * px
                        inv_src = f"kr_flow_qty_est({inv_day})"

            # confirmed가 없거나 오늘치가 아니면 /api/kr-investor/<code>(네이버 5일, KIS 0건)로 보완
            if not inv_src or (inv_day and inv_day < today):
                inv_rows, inv_host = self.client.get_kr_investor(code)
                if inv_rows:
                    r0 = inv_rows[0]
                    r0_day = norm_ymd(r0.get("date"))
                    if (not inv_src) or (r0_day == today and inv_day < today):
                        frg_amt = int(r0.get("foreign") or 0) * px
                        inst_amt = int(r0.get("institution") or 0) * px
                        inv_day = r0_day
                        inv_src = f"kr_investor:{inv_host}({r0_day})"
                        flow_sources.add(f"kr_investor:{inv_host}")

            if not inv_src and not has_prog:
                continue
            total_amt = inst_amt + frg_amt + prog_amt
            if total_amt <= 0:
                continue
            scored.append({
                "code": code,
                "name": name,
                "price": px,
                "value": item["value"],
                "inst_amt": inst_amt,
                "frg_amt": frg_amt,
                "prog_amt": prog_amt,
                "total_amt": total_amt,
                "has_program": has_prog,
                "inv_day": inv_day,
                "inv_src": inv_src,
                "day": today,
            })

        scored.sort(key=lambda x: (-x["total_amt"], -x["value"]))
        out = scored[: int(cfg["candidate_cap"])]
        self.logger.write(
            server_now, "flow_evening", "candidates",
            source=",".join(sorted(flow_sources)) or "none",
            pool_size=len(top_pool),
            program_available=prog_ok_cnt,
            count=len(out),
            codes=[x["code"] for x in out[: int(cfg["max_positions"])]],
            top5=[
                {
                    "code": x["code"], "name": x["name"], "total_amt": x["total_amt"],
                    "inst_amt": x["inst_amt"], "frg_amt": x["frg_amt"], "prog_amt": x["prog_amt"],
                    "inv_day": x["inv_day"], "has_program": x["has_program"],
                }
                for x in out[: int(cfg["max_positions"])]
            ],
            reason=f"저녁 수급 후보 선정(거래대금 상위 {len(top_pool)} 보통주 중 기관+외국인+프로그램 순매수 금액 상위, 프로그램 확보 {prog_ok_cnt}종목)",
        )
        return out

    def _run_flow_evening(self, st: dict, server_now: datetime, kr_rows: list[dict], kr_by_code: dict[str, dict]) -> dict:
        strat = "flow_evening"
        cfg = CONFIG[strat]
        today = server_now.strftime("%Y-%m-%d")
        hm = server_now.hour * 60 + server_now.minute
        open_orders = self._strategy_open_orders(strat, st)
        positions = self._strategy_positions(strat, st)
        held_codes = {p["code"] for p in positions}
        open_buy_codes = {o["code"] for o in open_orders if o.get("side") == "buy"}

        # ① 다음 날 08:00~08:50 넥스트 프리마켓: +3% 지정가 익절 / -1.5% 시장가 손절 (넥스트 종목만)
        if parse_hm(cfg["nxt_pre_start"]) <= hm < parse_hm(cfg["nxt_pre_end"]):
            st = self._monitor_nxt_pre_exits(
                strat, st, server_now,
                stop_loss_pct=float(cfg["nxt_stop_loss_pct"]),
                take_profit_pct=float(cfg["nxt_take_profit_pct"]),
            )

        # ② 다음 날 08:40~08:59 시가 동시호가 매도 (남은 종목)
        if parse_hm(cfg["sell_start"]) <= hm <= parse_hm(cfg["sell_end"]):
            # 08:50 이후 아직 미체결로 남은 nxt_pre 매도 주문이 있으면 정리 후 시가 동시호가 전환
            if hm >= parse_hm(cfg["nxt_pre_end"]):
                for o in [x for x in self._strategy_open_orders(strat, st) if x.get("side") == "sell" and x.get("session") == "nxt_pre"]:
                    _ok, st = self._cancel_order(strat, st, server_now, o, "넥스트 프리마켓 종료 — 시가 동시호가 매도 전환")
            for pos in self._strategy_positions(strat, st):
                if self.is_halted(today):
                    break
                code, name = pos["code"], pos["name"]
                entry_day = pos.get("entry_day") or ""
                if entry_day == today:
                    continue
                if any(o.get("code") == code and o.get("side") == "sell" for o in self._strategy_open_orders(strat, st)):
                    continue
                sqty = int(pos.get("sellable") or 0)
                if sqty <= 0:
                    continue
                q = self._safe_quote(strat, server_now, code, name=name, session="auc_open")
                _ok, st = self._submit_order(
                    strat, st, server_now, code, name, "sell", "market", None, sqty, "auc_open",
                    f"전일({entry_day or '이전'}) 저녁 수급 매수분 → 다음 날 시가 동시호가 매도", ref_quote=q,
                )

        # ③ 다음 날 09:00~09:10 시가 미청산 잔고 정규장 시장가 정리
        if parse_hm("09:00") <= hm <= parse_hm(cfg["fallback_sell_end"]):
            for pos in self._strategy_positions(strat, st):
                if self.is_halted(today):
                    break
                code, name = pos["code"], pos["name"]
                entry_day = pos.get("entry_day") or ""
                if entry_day == today:
                    continue
                if any(o.get("code") == code and o.get("side") == "sell" for o in self._strategy_open_orders(strat, st)):
                    continue
                sqty = int(pos.get("sellable") or 0)
                if sqty <= 0:
                    continue
                q = self._safe_quote(strat, server_now, code, name=name, session="regular")
                _ok, st = self._submit_order(
                    strat, st, server_now, code, name, "sell", "market", None, sqty, "regular",
                    f"전일({entry_day or '이전'}) 저녁 수급 잔고 시가 미청산 → 정규장 초반 시장가 정리", ref_quote=q,
                )

        # ④ 18:00~19:00 하루 한 번 저녁 수급 후보 선정
        if parse_hm(cfg["scan_start"]) <= hm < parse_hm(cfg["scan_end"]):
            if today not in self.state.data["selected_flow"]:
                selected = self._select_flow_candidates(server_now, kr_rows)
                self.state.data["selected_flow"][today] = selected
                self.logger.write(
                    server_now, strat, "decision",
                    day=today, count=len(selected),
                    codes=[x["code"] for x in selected[: int(cfg["max_positions"])]],
                    reason="18:00~19:00 저녁 수급 후보 선정 완료 — 19:00 애프터마켓 지정가 매수 대기",
                )

        # ⑤ 19:00~19:59 애프터마켓 지정가(현재가) 매수 + 19:55 미체결 1회 가격 정정
        if parse_hm(cfg["buy_start"]) <= hm <= parse_hm(cfg["buy_end"]):
            selected = self.state.data["selected_flow"].get(today)
            if selected is None:
                # 19시 이후 처음 켜졌을 때 한 번 선정
                selected = self._select_flow_candidates(server_now, kr_rows)
                self.state.data["selected_flow"][today] = selected

            active_slots = len(held_codes | open_buy_codes)
            max_pos = int(cfg["max_positions"])
            attempted = set(self.state.data["flow_attempted"].get(today, []))

            if active_slots >= max_pos:
                for cand in selected:
                    code, name = cand["code"], cand["name"]
                    if code in held_codes or code in open_buy_codes or code in attempted:
                        continue
                    kr_px = int((kr_by_code.get(code) or {}).get("price") or cand.get("price") or 0)
                    self._record_missed(
                        server_now, strat, code, name, kr_px,
                        f"최대 보유 슬롯({max_pos}종목) 도달로 매수 건너뜀", miss_kind="max_positions",
                    )
            else:
                for cand in selected:
                    if self.is_halted(today):
                        break
                    code, name = cand["code"], cand["name"]
                    if code in held_codes or code in open_buy_codes or code in attempted:
                        continue
                    kr_px = int((kr_by_code.get(code) or {}).get("price") or cand.get("price") or 0)
                    if active_slots >= max_pos:
                        self._record_missed(
                            server_now, strat, code, name, kr_px,
                            f"최대 보유 슬롯({max_pos}종목) 도달로 매수 건너뜀", miss_kind="max_positions",
                        )
                        continue
                    owner = self._code_owner(code, st)
                    if owner is not None and owner != strat:
                        self.logger.write(
                            server_now, strat, "skip", code=code, name=name, side="buy", owner=owner,
                            reason=f"다른 전략({owner})이 보유·미체결 중인 종목 — 중복 진입 금지",
                        )
                        continue
                    binfo = self._strategy_budget_info(strat, st)
                    budget = min(binfo["budget_cap"] * float(cfg["slot_fraction"]), binfo["effective_buy_limit"])
                    if binfo["effective_buy_limit"] < int(cfg["min_price"]):
                        msg = f"전략 예산 초과 방지(쓴 돈 {binfo['spent']:,.0f}원 / 한도 {binfo['budget_cap']:,.0f}원, 남은 예산 {binfo['remaining']:,.0f}원)"
                        self.logger.write(server_now, strat, "skip", code=code, name=name, side="buy", reason=msg)
                        self._record_missed(server_now, strat, code, name, kr_px, msg, miss_kind="budget")
                        continue
                    if kr_px > 0 and self._calc_buy_qty(budget, "limit", kr_px, kr_px) <= 0:
                        msg = f"종목당 한도(약 {budget:,.0f}원)보다 1주 가격({kr_px:,}원)이 비싸 매수 생략"
                        self._skip_once(server_now, strat, code, "slot", name=name, side="buy", reason=msg)
                        self._record_missed(server_now, strat, code, name, kr_px, msg, miss_kind="budget")
                        continue
                    if not self.client.can_quote(code):
                        self.logger.write(
                            server_now, strat, "decision", code=code, name=name,
                            reason=f"동시 quote 상한({CONFIG['max_concurrent_quotes']}종목) 도달 — 나머지 후보 다음 주기로 이월",
                        )
                        break

                    q = self._safe_quote(strat, server_now, code, name=name, session="after")
                    if not q:
                        continue
                    pr = q.get("price") or {}
                    tr = q.get("trade") or {}
                    bk = q.get("book") or {}
                    asks = bk.get("asks") or []
                    ask1 = int(asks[0][0]) if asks and asks[0] else 0
                    lower = int(pr.get("lower") or 0) or None
                    upper = int(pr.get("upper") or 0) or None
                    cur_px = int(tr.get("price") or pr.get("price") or ask1 or kr_px or 0)
                    if cur_px < int(cfg["min_price"]):
                        self.logger.write(server_now, strat, "skip", code=code, name=name, reason=f"애프터 현재가({cur_px}원) 최소가 미만")
                        continue
                    lim_px = round_tick(cur_px, mode="nearest", lower=lower, upper=upper)
                    binfo = self._strategy_budget_info(strat, st)
                    budget = min(binfo["budget_cap"] * float(cfg["slot_fraction"]), binfo["effective_buy_limit"])
                    qty = self._calc_buy_qty(budget, "limit", lim_px, cur_px)
                    tot_eok = cand["total_amt"] / 1e8
                    reason = f"저녁 수급 합계 +{tot_eok:.1f}억 원(기관+외국인{'+프로그램' if cand.get('has_program') else ''}) → 애프터마켓 지정가({lim_px:,}원) 매수"
                    ok, st = self._submit_order(
                        strat, st, server_now, code, name, "buy", "limit", lim_px, qty, "after", reason,
                        ref_quote=q, ref_price_hint=cur_px,
                    )
                    if ok:
                        attempted.add(code)
                        self.state.data["flow_attempted"][today] = sorted(attempted)
                        active_slots += 1
                        open_buy_codes.add(code)

            # 19:55~19:59 미체결 매수 주문 1회 가격 정정(취소 → 현재가/최우선 매도호가 지정가 재주문)
            if hm >= parse_hm(cfg["reprice_hm"]):
                repriced = set(self.state.data["flow_repriced"].get(today, []))
                for o in [x for x in self._strategy_open_orders(strat, st) if x.get("side") == "buy"]:
                    if self.is_halted(today):
                        break
                    code = str(o.get("code") or "")
                    name = str(o.get("name") or code)
                    if not code or code in repriced:
                        continue
                    rem_qty = max(0, int(o.get("qty") or 0) - int(o.get("filled") or 0))
                    if rem_qty <= 0:
                        continue
                    if not self.client.can_quote(code):
                        break
                    q = self._safe_quote(strat, server_now, code, name=name, session="after")
                    if not q:
                        continue
                    pr = q.get("price") or {}
                    tr = q.get("trade") or {}
                    bk = q.get("book") or {}
                    asks = bk.get("asks") or []
                    ask1 = int(asks[0][0]) if asks and asks[0] else 0
                    lower = int(pr.get("lower") or 0) or None
                    upper = int(pr.get("upper") or 0) or None
                    new_raw = ask1 or int(tr.get("price") or pr.get("price") or 0)
                    if new_raw <= 0:
                        continue
                    new_lim = round_tick(new_raw, mode="nearest", lower=lower, upper=upper)
                    old_lim = int(o.get("price") or 0)
                    if new_lim == old_lim:
                        repriced.add(code)
                        self.state.data["flow_repriced"][today] = sorted(repriced)
                        continue
                    cok, st = self._cancel_order(strat, st, server_now, o, f"19:55 애프터 미체결 가격 정정({old_lim:,}원 → {new_lim:,}원)")
                    if cok:
                        binfo = self._strategy_budget_info(strat, st)
                        max_q = self._calc_buy_qty(binfo["effective_buy_limit"], "limit", new_lim, new_lim)
                        new_qty = min(rem_qty, max_q) if max_q > 0 else 0
                        _ok, st = self._submit_order(
                            strat, st, server_now, code, name, "buy", "limit", new_lim, new_qty, "after",
                            f"19:55 애프터 미체결 1회 가격 정정 재주문({old_lim:,}원 → {new_lim:,}원)",
                            ref_quote=q, ref_price_hint=new_lim,
                        )
                        repriced.add(code)
                        self.state.data["flow_repriced"][today] = sorted(repriced)
        return st

    # ── 전략 6: swing_accum (전날 스윙·스중·멀티 + 10일 수급 > 0 → 3분할 매집) ─
    def _check_swing_10d_flow(self, code: str, server_now: datetime) -> tuple[int | None, int, str]:
        """최근 10거래일 기관+외국인 순매수 합계 확인.
        기존 /api/kr-investor/<code>(최근 5일)를 state.json(swing_inv_daily)에 일별 누적해 최대 10거래일 합산.
        누적이 10일 미만인 초기에는 확보된 최근 거래일(5~9일) 합계로 근사하고, 실패 시 /api/kr-short(d5) 폴백."""
        target_days = int(CONFIG["swing_accum"]["investor_days"])
        store = self.state.data["swing_inv_daily"].setdefault(code, {})
        rows, host = self.client.get_kr_investor(code)
        for r in rows:
            d = norm_ymd(r.get("date"))
            if not d:
                continue
            store[d] = {
                "foreign": int(r.get("foreign") or 0),
                "institution": int(r.get("institution") or 0),
            }
        # 최근 20거래일만 유지
        if len(store) > 20:
            for old_d in sorted(store.keys())[:-20]:
                store.pop(old_d, None)

        if store:
            recent_days = sorted(store.keys(), reverse=True)[:target_days]
            net_sum = sum(int(store[d]["foreign"]) + int(store[d]["institution"]) for d in recent_days)
            n_days = len(recent_days)
            note = f"kr_investor:{host}({n_days}일누적" + ("" if n_days >= target_days else f"/목표{target_days}일") + ")"
            return net_sum, n_days, note

        sh, sh_host = self.client.get_kr_short(code)
        if sh and isinstance(sh.get("investor"), dict):
            inv = sh["investor"]
            d5 = inv.get("d5") or {}
            if d5:
                net5 = int(d5.get("frg") or 0) + int(d5.get("inst") or 0)
                return net5, 5, f"kr_short_d5:{sh_host}(API 10일 미제공)"
        return None, 0, "none"

    def _compute_ma_for_code(
        self, code: str, kr_by_code: dict[str, dict], cutoff_day: str | None = None
    ) -> dict | None:
        """일봉 차트(/api/chart/<ticker>)로 종가·20일선·60일선 계산. cutoff_day 지정 시 그 날짜 이하 봉만 사용."""
        cfg = CONFIG["swing_accum"]
        ticker = ticker_for_code(code, kr_by_code)
        bars = self.client.get_chart_daily(ticker, period="6mo")
        if not bars:
            return None
        by_day: dict[str, float] = {}
        for b in bars:
            d = norm_ymd(b.get("time") or b.get("date"))
            c = b.get("close")
            if not d or c is None or float(c) <= 0:
                continue
            if cutoff_day and d > cutoff_day:
                continue
            by_day[d] = float(c)
        if not by_day:
            return None
        days_sorted = sorted(by_day.keys())
        closes = [by_day[d] for d in days_sorted]
        n_s = int(cfg["ma_short"])
        n_l = int(cfg["ma_long"])
        ma20 = sum(closes[-n_s:]) / n_s if len(closes) >= n_s else None
        ma60 = sum(closes[-n_l:]) / n_l if len(closes) >= n_l else None
        return {
            "ticker": ticker,
            "day": days_sorted[-1],
            "close": round(closes[-1], 2),
            "ma20": round(ma20, 2) if ma20 is not None else None,
            "ma60": round(ma60, 2) if ma60 is not None else None,
            "bars": len(closes),
        }

    def _evaluate_swing_eod(
        self, st: dict, server_now: datetime, kr_by_code: dict[str, dict], extra_codes: list[str] | None = None
    ) -> dict[str, dict]:
        """장 마감 뒤(15:31~20:00) 하루 한 번 보유·후보 종목의 20·60일선 계산 및 다음 날 시가 액션 산출."""
        strat = "swing_accum"
        cfg = CONFIG[strat]
        today = server_now.strftime("%Y-%m-%d")
        positions = self._strategy_positions(strat, st)
        pos_by_code = {p["code"]: p for p in positions}

        target_codes = list(pos_by_code.keys())
        for c in (extra_codes or []):
            if c not in pos_by_code and c not in target_codes:
                target_codes.append(c)

        ma_map: dict[str, dict] = {}
        actions: dict[str, dict] = {}

        for code in target_codes:
            info = self._compute_ma_for_code(code, kr_by_code)
            if not info:
                continue
            ma_map[code] = info
            pos = pos_by_code.get(code)
            if not pos:
                continue

            close_px = float(info["close"])
            ma20 = info.get("ma20")
            ma60 = info.get("ma60")
            avg = float(pos.get("avg") or 0.0)
            entry_day = pos.get("entry_day") or today
            smeta = self.state.data["swing_meta"].get(code) or {}
            tranches = int(smeta.get("tranches_filled") or 1)
            half_done = bool(smeta.get("half_tp_done"))

            # 우선순위 1: 종가 < 60일선 → 다음 날 시가 전량 손절
            if ma60 is not None and close_px < float(ma60):
                actions[code] = {
                    "action": "sell_all_ma60",
                    "close": close_px, "ma20": ma20, "ma60": ma60,
                    "reason": f"종가({close_px:,.0f}) < 60일선({ma60:,.0f}) → 다음 날 시가 전량 손절",
                }
                continue

            # 우선순위 2: 60거래일 기한 도래 예정(다음 거래일이 60거래일 이상)
            if count_trading_days(entry_day, today) >= int(cfg["max_hold_trading_days"]) - 1:
                actions[code] = {
                    "action": "sell_all_expired",
                    "close": close_px, "ma20": ma20, "ma60": ma60,
                    "reason": f"보유 기한 {cfg['max_hold_trading_days']}거래일 도래(진입 {entry_day}) → 다음 날 시가 전량 정리",
                }
                continue

            # 우선순위 3: +20% 절반 익절 완료 후 종가 < 20일선 → 다음 날 시가 잔여 전량 정리
            if half_done and ma20 is not None and close_px < float(ma20):
                actions[code] = {
                    "action": "sell_all_ma20_trail",
                    "close": close_px, "ma20": ma20, "ma60": ma60,
                    "reason": f"+20% 절반 익절 후 종가({close_px:,.0f}) < 20일선({ma20:,.0f}) → 다음 날 시가 잔여 정리",
                }
                continue

            # 우선순위 4: 2·3차 분할 매집 조건 (종가가 20일선의 100~102% 또는 평균 매수가 +5% 초과)
            if tranches < int(cfg["tranches"]) and not half_done:
                hit_reasons = []
                if ma20 is not None and float(ma20) > 0:
                    ratio_pct = (close_px / float(ma20)) * 100.0
                    if float(cfg["add_ma20_min_pct"]) <= ratio_pct <= float(cfg["add_ma20_max_pct"]):
                        hit_reasons.append(f"종가({close_px:,.0f})가 20일선({ma20:,.0f})의 {ratio_pct:.2f}%(100~102%)")
                if avg > 0:
                    prof_pct = (close_px / avg - 1.0) * 100.0
                    if prof_pct > float(cfg["add_profit_min_pct"]):
                        hit_reasons.append(f"종가({close_px:,.0f})가 평단({avg:,.0f}) 대비 +{prof_pct:.2f}% > +{cfg['add_profit_min_pct']}%")
                if hit_reasons:
                    actions[code] = {
                        "action": "add_tranche",
                        "next_tranche": tranches + 1,
                        "close": close_px, "ma20": ma20, "ma60": ma60,
                        "reason": f"{tranches + 1}차 추가 매수 조건 충족({' / '.join(hit_reasons)}) → 다음 날 시가 매수",
                    }

        self.state.data["swing_ma"][today] = ma_map
        self.state.data["swing_next_actions"][today] = actions
        self.logger.write(
            server_now, strat, "swing_eod_ma",
            day=today,
            computed=len(ma_map),
            ma_sample={k: v for k, v in list(ma_map.items())[:10]},
            actions=actions,
            reason=f"장 마감 일봉 20·60일선 계산 완료({len(ma_map)}종목, 다음 날 액션 {len(actions)}건)",
        )
        return actions

    def _run_swing_accum(self, st: dict, server_now: datetime, kr_by_code: dict[str, dict]) -> dict:
        strat = "swing_accum"
        cfg = CONFIG[strat]
        today = server_now.strftime("%Y-%m-%d")
        hm = server_now.hour * 60 + server_now.minute
        open_orders = self._strategy_open_orders(strat, st)
        positions = self._strategy_positions(strat, st)
        pos_by_code = {p["code"]: p for p in positions}
        held_codes = set(pos_by_code.keys())
        open_buy_codes = {o["code"] for o in open_orders if o.get("side") == "buy"}

        # ① 08:40~08:59 시가 동시호가: (A) 전날 마감 판정 매도 → (B) 2·3차 추가 매집 → (C) 1차 신규 진입
        if parse_hm(cfg["entry_start"]) <= hm <= parse_hm(cfg["entry_end"]):
            saved_actions = self.state.data["swing_next_actions"]
            prev_act_days = sorted(d for d in saved_actions.keys() if d < today)
            prev_actions = saved_actions.get(prev_act_days[-1], {}) if prev_act_days else {}

            # A. 전날 마감 판정 매도 + 60거래일 만기 매도
            for pos in list(positions):
                if self.is_halted(today):
                    break
                code, name = pos["code"], pos["name"]
                if any(o.get("code") == code and o.get("side") == "sell" for o in self._strategy_open_orders(strat, st)):
                    continue
                sqty = int(pos.get("sellable") or 0)
                if sqty <= 0:
                    continue
                act = prev_actions.get(code) or {}
                act_type = act.get("action")
                entry_day = pos.get("entry_day") or today
                held_days = count_trading_days(entry_day, today)

                sell_reason = None
                if act_type in ("sell_all_ma60", "sell_all_ma20_trail", "sell_all_expired"):
                    sell_reason = act.get("reason")
                elif held_days >= int(cfg["max_hold_trading_days"]):
                    sell_reason = f"보유 {held_days}거래일 경과(진입 {entry_day}, 기한 {cfg['max_hold_trading_days']}거래일) → 시가 전량 정리"
                if not sell_reason:
                    continue
                q = self._safe_quote(strat, server_now, code, name=name, session="auc_open")
                _ok, st = self._submit_order(
                    strat, st, server_now, code, name, "sell", "market", None, sqty, "auc_open",
                    sell_reason, ref_quote=q,
                )

            # 상태 갱신
            positions = self._strategy_positions(strat, st)
            pos_by_code = {p["code"]: p for p in positions}
            held_codes = set(pos_by_code.keys())
            open_orders = self._strategy_open_orders(strat, st)
            open_buy_codes = {o["code"] for o in open_orders if o.get("side") == "buy"}
            attempted = set(self.state.data["swing_attempted"].get(today, []))

            # B. 2·3차 분할 추가 매수 (전날 마감 조건 충족 종목)
            max_stock_budget = float(cfg["max_stock_budget"])
            tranche_unit = max_stock_budget / float(cfg["tranches"])
            for code, act in prev_actions.items():
                if self.is_halted(today):
                    break
                if act.get("action") != "add_tranche":
                    continue
                if code not in pos_by_code or code in open_buy_codes or code in attempted:
                    continue
                pos = pos_by_code[code]
                name = pos["name"]
                smeta = self.state.data["swing_meta"].get(code) or {}
                tranches_filled = int(smeta.get("tranches_filled") or 1)
                if tranches_filled >= int(cfg["tranches"]) or smeta.get("half_tp_done"):
                    continue
                rem_stock_cap = max(0.0, max_stock_budget - float(pos.get("cost") or 0.0))
                next_tranche = tranches_filled + 1
                # 마지막 3차는 종목당 500만 원 남은 한도까지 채움
                want_budget = rem_stock_cap if next_tranche >= int(cfg["tranches"]) else min(tranche_unit, rem_stock_cap)
                binfo = self._strategy_budget_info(strat, st)
                budget = min(want_budget, binfo["effective_buy_limit"])
                kr_px = int((kr_by_code.get(code) or {}).get("price") or act.get("close") or 0)
                if budget < int(cfg["min_price"]) or (kr_px > 0 and self._calc_buy_qty(budget, "market", None, kr_px) <= 0):
                    msg = f"스윙 {next_tranche}차 추가 매수 예산 부족(종목 잔여 {rem_stock_cap:,.0f}원, 전략 잔여 {binfo['remaining']:,.0f}원)"
                    self._record_missed(server_now, strat, code, name, kr_px, msg, miss_kind="budget")
                    continue
                if not self.client.can_quote(code):
                    self.logger.write(
                        server_now, strat, "decision", code=code, name=name,
                        reason=f"동시 quote 상한({CONFIG['max_concurrent_quotes']}종목) 도달 — 추가 매수 다음 주기로 이월",
                    )
                    break
                q = self._safe_quote(strat, server_now, code, name=name, session="auc_open")
                if not q:
                    continue
                pr = q.get("price") or {}
                ref_px = int(pr.get("price") or pr.get("prev_close") or kr_px or 0)
                if ref_px < int(cfg["min_price"]):
                    continue
                qty = self._calc_buy_qty(budget, "market", None, ref_px)
                ok, st = self._submit_order(
                    strat, st, server_now, code, name, "buy", "market", None, qty, "auc_open",
                    act.get("reason") or f"스윙 {next_tranche}차 추가 매집 → 시가 동시호가 매수",
                    ref_quote=q, ref_price_hint=ref_px, meta_tag=f"swing_tranche_{next_tranche}",
                )
                if ok:
                    attempted.add(code)
                    self.state.data["swing_attempted"][today] = sorted(attempted)
                    open_buy_codes.add(code)

            # C. 1차 신규 진입 (전날 스윙·스중·멀티 검색식 + 최근 10거래일 기관+외국인 순매수 > 0)
            active_slots = len(held_codes | open_buy_codes)
            max_pos = int(cfg["max_positions"])
            _src, cands = self._load_prev_cond_signals(today, server_now, strat, tuple(cfg["allowed_kinds"]))

            if active_slots >= max_pos:
                self.logger.write(server_now, strat, "decision", reason=f"스윙 최대 보유 슬롯({max_pos}종목) 도달 — 신규 매수 생략")
                for cand in cands:
                    code, name = cand["code"], cand["name"]
                    if code in held_codes or code in open_buy_codes or code in attempted:
                        continue
                    kr_px = int((kr_by_code.get(code) or {}).get("price") or 0)
                    if kr_px > 0 and kr_px < int(cfg["min_price"]):
                        continue
                    self._record_missed(
                        server_now, strat, code, name, kr_px,
                        f"최대 보유 슬롯({max_pos}종목) 도달로 스윙 1차 매수 건너뜀", miss_kind="max_positions",
                    )
            else:
                for cand in cands:
                    if self.is_halted(today):
                        break
                    code, name = cand["code"], cand["name"]
                    if code in held_codes or code in open_buy_codes or code in attempted:
                        continue
                    kr_row = kr_by_code.get(code)
                    kr_px = int(kr_row.get("price") or 0) if kr_row else 0
                    if kr_px > 0 and kr_px < int(cfg["min_price"]):
                        self.logger.write(server_now, strat, "skip", code=code, name=name, reason=f"기준가({kr_px}원) 최소가 미만")
                        continue
                    if active_slots >= max_pos:
                        self._record_missed(
                            server_now, strat, code, name, kr_px,
                            f"최대 보유 슬롯({max_pos}종목) 도달로 스윙 1차 매수 건너뜀", miss_kind="max_positions",
                        )
                        continue
                    owner = self._code_owner(code, st)
                    if owner is not None and owner != strat:
                        self.logger.write(
                            server_now, strat, "skip", code=code, name=name, side="buy", owner=owner,
                            reason=f"다른 전략({owner})이 보유·미체결 중인 종목 — 중복 진입 금지",
                        )
                        continue
                    # 최근 10거래일 기관+외국인 순매수 합계 > 0 검증
                    net10, n_days, flow_note = self._check_swing_10d_flow(code, server_now)
                    if net10 is None or net10 <= 0:
                        self._skip_once(
                            server_now, strat, code, "flow10_neg", name=name,
                            net_10d=net10, days=n_days, source=flow_note,
                            reason=f"최근 {n_days or cfg['investor_days']}거래일 기관+외국인 순매수 합계({net10}) ≤ 0 — 스윙 후보 제외",
                        )
                        attempted.add(code)
                        self.state.data["swing_attempted"][today] = sorted(attempted)
                        continue
                    binfo = self._strategy_budget_info(strat, st)
                    budget = min(tranche_unit, binfo["effective_buy_limit"])
                    if binfo["effective_buy_limit"] < int(cfg["min_price"]):
                        msg = f"전략 예산 초과 방지(쓴 돈 {binfo['spent']:,.0f}원 / 한도 {binfo['budget_cap']:,.0f}원, 남은 예산 {binfo['remaining']:,.0f}원)"
                        self.logger.write(server_now, strat, "skip", code=code, name=name, side="buy", reason=msg)
                        self._record_missed(server_now, strat, code, name, kr_px, msg, miss_kind="budget")
                        continue
                    if kr_px > 0 and self._calc_buy_qty(budget, "market", None, kr_px) <= 0:
                        msg = f"1차 매집 한도(약 {budget:,.0f}원)보다 1주 가격({kr_px:,}원)이 비싸 매수 생략"
                        self._skip_once(server_now, strat, code, "slot", name=name, side="buy", reason=msg)
                        self._record_missed(server_now, strat, code, name, kr_px, msg, miss_kind="budget")
                        continue
                    if not self.client.can_quote(code):
                        self.logger.write(
                            server_now, strat, "decision", code=code, name=name,
                            reason=f"동시 quote 상한({CONFIG['max_concurrent_quotes']}종목) 도달 — 나머지 후보 다음 주기로 이월",
                        )
                        break
                    q = self._safe_quote(strat, server_now, code, name=name, session="auc_open")
                    if not q:
                        continue
                    pr = q.get("price") or {}
                    ref_px = int(pr.get("price") or pr.get("prev_close") or kr_px or 0)
                    if ref_px < int(cfg["min_price"]):
                        continue
                    binfo = self._strategy_budget_info(strat, st)
                    budget = min(tranche_unit, binfo["effective_buy_limit"])
                    qty = self._calc_buy_qty(budget, "market", None, ref_px)
                    reason = (
                        f"스윙 1차 매집(전날 {','.join(cand['kinds'])}:{','.join(cand['presets'])}, "
                        f"기관+외국인 순매수 +{net10:,}주 [{flow_note}]) → 시가 동시호가 매수(1/3)"
                    )
                    ok, st = self._submit_order(
                        strat, st, server_now, code, name, "buy", "market", None, qty, "auc_open", reason,
                        ref_quote=q, ref_price_hint=ref_px, meta_tag="swing_tranche_1",
                    )
                    if ok:
                        attempted.add(code)
                        self.state.data["swing_attempted"][today] = sorted(attempted)
                        active_slots += 1
                        open_buy_codes.add(code)

        # ② 정규장(09:00~15:19): 장중 손절(-10% 시장가 전량) + 익절(+20% 도달 시 절반 매도)
        if parse_hm("09:00") <= hm < parse_hm("15:20"):
            sl_pct = float(cfg["stop_loss_pct"])
            tp_pct = float(cfg["take_profit_pct"])
            for pos in self._strategy_positions(strat, st):
                if self.is_halted(today):
                    break
                code, name, avg = pos["code"], pos["name"], float(pos["avg"])
                sellable = int(pos.get("sellable") or 0)
                if avg <= 0 or sellable <= 0:
                    continue
                smeta = self.state.data["swing_meta"].get(code) or {}
                half_done = bool(smeta.get("half_tp_done"))
                open_orders = self._strategy_open_orders(strat, st)
                pos_sells = [o for o in open_orders if o.get("code") == code and o.get("side") == "sell"]

                est_last = int(pos.get("last") or (kr_by_code.get(code) or {}).get("price") or 0)
                if est_last <= 0:
                    continue
                est_chg = (est_last / avg - 1.0) * 100.0
                near_sl = est_chg <= (sl_pct + 0.5)
                near_tp = (not half_done) and (not pos_sells) and (est_chg >= tp_pct - 0.5)
                if not near_sl and not near_tp:
                    continue

                q, last, lower, upper = self._exit_price(strat, server_now, pos, kr_by_code.get(code))
                if last <= 0:
                    continue
                chg_from_avg = (last / avg - 1.0) * 100.0

                if chg_from_avg <= sl_pct:
                    for o in pos_sells:
                        _ok, st = self._cancel_order(strat, st, server_now, o, f"스윙 손절({chg_from_avg:.2f}%) 전 기존 매도 취소")
                    refreshed = next((p for p in self._strategy_positions(strat, st) if p["code"] == code), pos)
                    sqty = int(refreshed.get("sellable") or 0)
                    _ok, st = self._submit_order(
                        strat, st, server_now, code, name, "sell", "market", None, sqty, "regular",
                        f"스윙 장중 손절 도달(평단 {avg:,.0f}원 대비 {chg_from_avg:.2f}% ≤ {sl_pct}%{'' if q else ', 서버 현재가'})",
                        ref_quote=q, ref_price_hint=last, meta_tag="swing_stop_loss",
                    )
                    continue

                if not half_done and not pos_sells and chg_from_avg >= tp_pct:
                    half_qty = sellable // 2 if sellable >= 2 else sellable
                    tp_price = round_tick(avg * (1.0 + tp_pct / 100.0), mode="up", lower=lower, upper=upper)
                    _ok, st = self._submit_order(
                        strat, st, server_now, code, name, "sell", "limit", tp_price, half_qty, "regular",
                        f"스윙 익절 도달(평단 {avg:,.0f}원 대비 +{chg_from_avg:.2f}% ≥ +{tp_pct}%) → 절반({half_qty}/{sellable}주) 지정가({tp_price:,}원)",
                        ref_quote=q, ref_price_hint=last, meta_tag="swing_half_tp",
                    )

        # ③ 15:31~20:00 하루 한 번: 보유·후보 종목 일봉 20·60일선 계산 + 다음 날 시가 액션 저장
        if parse_hm(cfg["ma_scan_start"]) <= hm <= parse_hm(cfg["ma_scan_end"]):
            if today not in self.state.data["swing_ma"]:
                # 보유 종목 + 당일(또는 직전) 스윙·스중·멀티 후보(최대 10개)에 대해 이평 계산
                extra_codes: list[str] = []
                try:
                    pmap = self._load_preset_kinds(today, server_now, strat)
                    if pmap:
                        cs = self.client.get_cond_state()
                        allowed = set(cfg["allowed_kinds"])
                        for bucket_name in ("results", "last_day"):
                            bucket = cs.get(bucket_name) or {}
                            if not isinstance(bucket, dict):
                                continue
                            for pid, items in bucket.items():
                                if pmap.get(pid) not in allowed or not isinstance(items, list):
                                    continue
                                for it in items:
                                    c = str((it or {}).get("code") or "").strip().zfill(6)
                                    if c.isdigit() and c not in extra_codes:
                                        extra_codes.append(c)
                            if extra_codes:
                                break
                except Exception:
                    pass
                self._evaluate_swing_eod(st, server_now, kr_by_code, extra_codes=extra_codes[:10])
        return st

    # ── 1회 틱 & 루프 실행 ────────────────────────────────────────────────
    def _ordered_strategies(self, server_now: datetime) -> list[str]:
        """아침(08:00~09:10)에는 전일 보유분 매도(③⑤)가 신규 매수(①④⑥)보다 먼저 실행되도록 순서 조정."""
        hm = server_now.hour * 60 + server_now.minute
        if parse_hm("08:00") <= hm <= parse_hm("09:10"):
            priority = ("close_to_open", "flow_evening", "swing_accum", "cond_next_open", "leader_open", "gap_pullback")
            return [s for s in priority if s in self.strategies] + [s for s in self.strategies if s not in priority]
        return list(self.strategies)

    def step(self) -> dict:
        self._step_errors = 0
        self._dry_spent = {s: 0.0 for s in STRATEGIES}
        self._dry_owned = {}
        self.client.begin_step()

        try:
            st = self.client.get_state()
        except Exception as e:
            now_err = datetime.now(KST)
            self._record_error(now_err, self.strategies[0], "/api/paper/state 조회 실패", str(e))
            if not self.dry_run:
                self.state.save()
            raise

        server_now = parse_server_now(st.get("now"))
        today = server_now.strftime("%Y-%m-%d")
        if self.is_halted(today):
            self.logger.write(
                server_now, self.strategies[0], "halt_skip",
                consecutive_errors=self._error_state(today).get("count"),
                reason=f"연속 오류 {CONFIG['max_consecutive_errors']}회로 오늘({today}) 거래 중단 상태",
            )
            return st

        st = self._ensure_round(st, server_now)
        self._sync_fills_and_state(st, server_now)

        # /api/kr-stocks는 한 틱당 한 번만 조회해 6전략이 공유 (네이버 캐시, KIS 호출 0)
        kr_rows, kr_by_code = self._get_kr_map(self.strategies[0], server_now)

        for strat in self._ordered_strategies(server_now):
            if self.is_halted(today):
                break
            if strat == "cond_next_open":
                st = self._run_cond_next_open(st, server_now, kr_by_code)
            elif strat == "gap_pullback":
                st = self._run_gap_pullback(st, server_now, kr_rows, kr_by_code)
            elif strat == "close_to_open":
                st = self._run_close_to_open(st, server_now, kr_rows, kr_by_code)
            elif strat == "leader_open":
                st = self._run_leader_open(st, server_now, kr_rows, kr_by_code)
            elif strat == "flow_evening":
                st = self._run_flow_evening(st, server_now, kr_rows, kr_by_code)
            elif strat == "swing_accum":
                st = self._run_swing_accum(st, server_now, kr_by_code)
            else:
                raise ValueError(f"알 수 없는 전략: {strat}")

        if self._step_errors == 0 and not self.is_halted(today):
            self._error_state(today)["count"] = 0

        if not self.dry_run:
            self.state.save()
        return st

    def run(self, once: bool = False, interval: float | None = None):
        gap = float(interval if interval is not None else CONFIG["loop_interval_sec"])
        idle_gap = float(CONFIG["idle_interval_sec"])
        try:
            st0 = self.client.get_state()
            now0 = parse_server_now(st0.get("now"))
        except Exception as e:
            now0 = datetime.now(KST)
            self._record_error(now0, self.strategies[0], f"서버({self.base}) 연결 실패", str(e))
            if not self.dry_run:
                self.state.save()
            raise
        for s in self.strategies:
            self.logger.write(
                now0, s, "start",
                base=self.base, strategies=self.strategies, once=once, interval_sec=gap,
                reason=f"통합 봇 시작 ({','.join(self.strategies)})",
            )
        while not _STOP:
            sleep_for = gap
            try:
                st = self.step()
                now_cur = parse_server_now(st.get("now"))
                if not once:
                    hm = now_cur.hour * 60 + now_cur.minute
                    if (
                        now_cur.weekday() >= 5
                        or hm < parse_hm(CONFIG["active_start"])
                        or hm > parse_hm(CONFIG["active_end"])
                    ):
                        sleep_for = idle_gap
            except Exception as e:
                if self._step_errors == 0:
                    self._record_error(datetime.now(KST), self.strategies[0], "루프 실행 오류", str(e))
                    if not self.dry_run:
                        self.state.save()
                if once:
                    raise
            if once:
                break
            slept = 0.0
            while slept < sleep_for and not _STOP:
                time.sleep(min(0.5, sleep_for - slept))
                slept += 0.5
        for s in self.strategies:
            self.logger.write(datetime.now(KST), s, "stop", reason="통합 봇 정상 종료")


def parse_strategies(raw: str | None, legacy_one: str | None = None) -> list[str]:
    if legacy_one:
        if legacy_one not in STRATEGIES:
            raise SystemExit(f"알 수 없는 전략: {legacy_one} (가능: {', '.join(STRATEGIES)})")
        return [legacy_one]
    if not raw:
        return list(STRATEGIES)
    out = []
    for item in raw.split(","):
        s = item.strip()
        if not s:
            continue
        if s not in STRATEGIES:
            raise SystemExit(f"알 수 없는 전략: {s} (가능: {', '.join(STRATEGIES)})")
        if s not in out:
            out.append(s)
    if not out:
        raise SystemExit("실행할 전략이 비어 있습니다.")
    return out


def main():
    parser = argparse.ArgumentParser(description="StockView 모의투자 실무 테스트 통합 봇 (한 계좌 1억 + 6전략)")
    parser.add_argument("--base", required=True, help="시험 서버 주소 (예: http://127.0.0.1:5002)")
    parser.add_argument(
        "--strategies",
        default=",".join(STRATEGIES),
        help="함께 돌릴 전략 목록(쉼표 구분, 기본 6전략 전부)",
    )
    parser.add_argument("--strategy", default=None, help="(하위 호환) 단일 전략만 실행")
    parser.add_argument("--dry-run", action="store_true", help="실제 주문을 보내지 않고 냈을 주문만 기록")
    parser.add_argument("--once", action="store_true", help="1회만 점검·실행하고 종료")
    parser.add_argument("--interval", type=float, default=None, help="반복 간격(초, 기본 15초)")
    parser.add_argument("--log-dir", default="logs/paperlab", help="JSONL·state.json 디렉터리")
    parser.add_argument("--cond-base", default=None, help="조건검색 이력·수급 폴백 조회용 서버 주소(기본 --base)")
    parser.add_argument("--state-file", default=None, help="봇 상태 JSON 파일 경로(기본 <log-dir>/state.json)")
    parser.add_argument("--signals-file", default=None, help="cond_next_open/swing_accum 오프라인·시험용 신호 JSON 파일")
    args = parser.parse_args()

    strategies = parse_strategies(args.strategies, args.strategy)
    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    bot = PaperBot(
        strategies=strategies,
        base=args.base,
        dry_run=args.dry_run,
        log_dir=args.log_dir,
        cond_base=args.cond_base,
        state_file=args.state_file,
        signals_file=args.signals_file,
    )
    bot.run(once=args.once, interval=args.interval)


if __name__ == "__main__":
    main()
