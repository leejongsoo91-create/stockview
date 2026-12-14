#!/usr/bin/env python3
"""scripts/paper_bot.py — 모의투자 실무 테스트 봇 (한 계좌 + 3전략 통합 + 전략 꼬리표)

- 한 프로세스가 3개 전략(cond_next_open, gap_pullback, close_to_open)을 함께 돌린다.
- 계좌 하나(1,000만 원)를 전략당 1/3 예산으로 나누어 logs/paperlab/state.json으로 관리한다.
- 같은 종목을 두 전략이 동시에 보유·미체결하지 않게 막고, 매도는 그 전략이 산 수량만 낸다.
- 모든 주문은 order_id → strategy 꼬리표를 state.json·JSONL에 저장한다(서버 API·DB 무변경).
- KIS 부담 줄이기: 후보 선별은 /api/kr-stocks(네이버 캐시)로만 하고,
  /api/paper/quote/<code>는 실제 주문 직전 종목에만 호출하며 동시 2종목 이하로 제한한다.
- 하루 주문 상한 30건(3전략 합), 연속 오류 5회 시 그날 중단.
- app.py·paper.py·kis.py를 import하지 않고 기존 HTTP API만 사용한다.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import requests

# ── 전략·안전 설정 묶음 (숫자는 여기서 한 번에 조정) ────────────────────────────
CONFIG: dict = {
    "start_cash": 30_000_000,         # 새 회차 시작 자금 (3,000만 원 — 12-14 사용자: 1,000만 원이면 종목당 약 67만 원이라 SK하이닉스 등 대형주 1주도 못 삼)
    "budget_fraction": 1.0 / 3.0,     # 전략당 배정 비중 (계좌의 1/3)
    "max_daily_orders": 30,           # 하루 최대 주문 건수 (3전략 합산)
    "max_consecutive_errors": 5,      # 연속 오류 5회 시 그날 멈춤
    "max_concurrent_quotes": 2,       # 동시 /api/paper/quote 종목 상한 (2개 이하)
    "quote_focus_window_sec": 120.0,  # 서버 _pp_focus 유지 시간(2분)에 맞춘 동시 quote 창(초)
    "quote_min_interval_sec": 10.0,   # 같은 종목 /api/paper/quote 최소 호출 간격(초)
    "loop_interval_sec": 15.0,        # 장중 기본 반복 주기(초)
    "idle_interval_sec": 60.0,        # 장 밖 대기 주기(초)
    "http_timeout_sec": 10.0,         # 서버 API 타임아웃(초)
    "market_order_buffer": 0.025,     # 시장가 매수 수량 산정 시 안전 버퍼(2.5%)
    "fee_rate": 0.00015,              # 수수료율 0.015% (수량 추정용)

    "cond_next_open": {
        "max_positions": 5,           # 전략 내 최대 보유 종목 수
        "slot_fraction": 0.20,        # 전략 예산(1/3) 중 종목당 비중 (1/5)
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
        "max_positions": 5,           # 전략 내 최대 보유 종목 수
        "slot_fraction": 0.20,        # 전략 예산(1/3) 중 종목당 비중 (1/5)
        "entry_start": "09:00",       # 갭상승 눌림 매수 시작
        "entry_end": "09:30",         # 갭상승 눌림 매수 마감(이후 미체결 매수 취소)
        "gap_min_pct": 2.0,           # 시가 갭상승 하한 (+2%)
        "gap_max_pct": 15.0,          # 시가 갭상승 상한 (+15%)
        "pullback_pct": -2.0,         # 시가 대비 눌림 지정가 매수 (-2%)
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
        "max_positions": 5,           # 전략 내 최대 보유 종목 수
        "slot_fraction": 0.20,        # 전략 예산(1/3) 중 종목당 비중 (1/5)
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
}

STRATEGIES = ("cond_next_open", "gap_pullback", "close_to_open")
KST = timezone(timedelta(hours=9))
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL_COND_DB = os.path.join(ROOT_DIR, "data", "cond_hits.sqlite")
PAPER_HEADERS = {"X-StockView": "paper", "Content-Type": "application/json"}

_STOP = False


def _on_signal(signum, _frame):
    global _STOP
    _STOP = True


# ── 호가·시간 유틸 ────────────────────────────────────────────────────────────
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


def is_safe_test_base(base_url: str) -> bool:
    """5001 및 원격 서버에는 절대 reset을 보내지 않기 위한 안전 검사."""
    u = urlparse(base_url)
    host = (u.hostname or "").lower()
    port = u.port or (443 if u.scheme == "https" else 80)
    return host in ("127.0.0.1", "localhost", "::1") and port != 5001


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
    """단일 계좌 3전략 통합 상태 (order_id→strategy, 전략별 포지션·쓴 돈·오류 연속 횟수 등)."""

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
            "order_meta": {},              # str(order_id) -> {strategy, code, name, side, otype, price, est_price, qty, session, day}
            "strategy_positions": {s: {} for s in STRATEGIES},  # strategy -> {code: {qty, cost, avg, entry_day, name}}
            "strategy_realized_pnl": {s: 0 for s in STRATEGIES},  # strategy -> 누적 실현손익(원)
            "strategy_buy_fees": {s: 0 for s in STRATEGIES},      # strategy -> 누적 매수 수수료(원)
            "seen_fill_ids": [],           # 처리 완료한 fill id
            "daily_orders": {},            # YYYY-MM-DD -> 3전략 합 주문 건수
            "consecutive_errors": {"day": "", "count": 0, "halted": False, "last_error": ""},
            "selected_close": {},          # YYYY-MM-DD -> [candidate dict, ...]
            "gap_attempted": {},           # YYYY-MM-DD -> [code, ...]
            "close_attempted": {},         # YYYY-MM-DD -> [code, ...]
            "cond_attempted": {},          # YYYY-MM-DD -> [code, ...]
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
                # 전략 키 보완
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
        """새 회차가 시작되면 이전 회차의 포지션·주문 꼬리표·실현손익을 초기화한다."""
        self.data["round_id"] = round_id
        self.data["start_cash"] = int(start_cash or CONFIG["start_cash"])
        self.data["order_strategy"] = {}
        self.data["order_meta"] = {}
        self.data["strategy_positions"] = {s: {} for s in STRATEGIES}
        self.data["strategy_realized_pnl"] = {s: 0 for s in STRATEGIES}
        self.data["strategy_buy_fees"] = {s: 0 for s in STRATEGIES}
        self.data["seen_fill_ids"] = []

    def save(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)


# ── 서버 API 클라이언트 (기존 API만 사용 + 동시 quote 2종목 상한) ─────────────────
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
        # 이번 step 내 서로 다른 종목 수 2개 이하
        if code not in self._step_quote_codes and len(self._step_quote_codes) >= self.max_quotes:
            return False
        # 120초(_pp_focus) 창 내 서로 다른 종목 수 2개 이하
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
        cached = self._quote_cache.get(code)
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
        self._quote_cache[code] = (now_m2, d)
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


# ── 통합 모의투자 봇 (1계좌 + 3전략) ──────────────────────────────────────────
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
        self._cond_cache: dict[str, tuple[str, list[dict]]] = {}  # today -> (source, candidates)
        self._dry_spent: dict[str, float] = {s: 0.0 for s in STRATEGIES}
        self._dry_owned: dict[str, str] = {}   # code -> strategy (dry-run 1회 내 중복 방지)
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
        """12-14: 같은 날·같은 전략·같은 종목의 같은 생략 이유는 한 번만 기록(성적표 기록이 반복으로 가득 차던 것)."""
        key = (server_now.strftime("%Y-%m-%d"), strat, code, kind)
        seen = self.__dict__.setdefault("_skip_seen", set())
        if key in seen:
            return
        seen.add(key)
        self.logger.write(server_now, strat, "skip", code=code, **kw)

    # ── 회차·체결·전략별 예산·종목 소유권 관리 ─────────────────────────────
    def _ensure_round(self, st: dict, server_now: datetime) -> dict:
        if st.get("round"):
            rid = st["round"].get("id")
            sc = int(st["round"].get("start_cash") or CONFIG["start_cash"])
            # 12-14: 시작 자금(CONFIG)을 바꾸면 장 시작 전(09:00 전)에 한 번 새 회차 — 장중에는 바꾸지 않는다
            if sc != int(CONFIG["start_cash"]) and server_now.strftime("%H:%M") < "09:00" and not self.dry_run:
                amt = int(CONFIG["start_cash"])
                res = self.client.reset_round(amt)
                new_st = res.get("state") or self.client.get_state()
                nrid = (new_st.get("round") or {}).get("id")
                self.state.reset_for_round(nrid, amt)
                self.logger.write(server_now, self.strategies[0], "reset", amount=amt, round_id=nrid,
                                  reason=f"시작 자금 변경({sc:,}원 → {amt:,}원)으로 새 회차 — 이전 회차 보유분은 정리됨")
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
                reason="회차가 없어 시작 자금으로 새 회차를 열었을 것(--dry-run으로 실행 생략)",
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
            reason="진행 중인 회차가 없어 시험 DB에 새 회차 생성",
        )
        return new_st

    def _sync_fills_and_state(self, st: dict, server_now: datetime) -> None:
        today = server_now.strftime("%Y-%m-%d")
        seen = set(self.state.data["seen_fill_ids"])
        order_strat = self.state.data["order_strategy"]
        fills = st.get("fills") or []

        for f in sorted(fills, key=lambda x: int(x.get("id") or 0)):
            fid = f.get("id")
            if fid is None or fid in seen:
                continue
            seen.add(fid)
            self.state.data["seen_fill_ids"].append(fid)
            oid_str = str(f.get("order_id") or "")
            strat = order_strat.get(oid_str)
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
                if side == "buy" and code and qty > 0:
                    cur = spos.get(code) or {"qty": 0, "cost": 0.0, "avg": 0.0, "entry_day": "", "name": name}
                    nq = int(cur.get("qty") or 0) + qty
                    ncost = float(cur.get("cost") or 0.0) + price * qty
                    fts = f.get("trade_at") or f.get("ts")
                    fday = datetime.fromtimestamp(fts, KST).strftime("%Y-%m-%d") if fts else today
                    spos[code] = {
                        "qty": nq,
                        "cost": round(ncost, 2),
                        "avg": round(ncost / nq, 2) if nq > 0 else 0.0,
                        "entry_day": cur.get("entry_day") or fday,
                        "name": name,
                    }
                    self.state.data["strategy_buy_fees"][strat] = int(self.state.data["strategy_buy_fees"].get(strat, 0)) + fee
                elif side == "sell" and code and qty > 0:
                    cur = spos.get(code)
                    if cur:
                        old_q = int(cur.get("qty") or 0)
                        old_cost = float(cur.get("cost") or 0.0)
                        rem_q = max(0, old_q - qty)
                        if rem_q <= 0:
                            del spos[code]
                        else:
                            cur["qty"] = rem_q
                            cur["cost"] = round(old_cost * (rem_q / old_q), 2) if old_q > 0 else 0.0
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
        """전략별 1/3 예산 한도·쓴 돈(보유 원가 + 미체결 매수 예약 + dry)·남은 예산 계산."""
        start_cash = int((st.get("round") or {}).get("start_cash") or self.state.data.get("start_cash") or CONFIG["start_cash"])
        allocated = int(start_cash * float(CONFIG["budget_fraction"]))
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
                "server_qty": srv_qty,
                "sellable": min(sq, srv_sellable) if sp else 0,
                "avg": float(rec.get("avg") or (sp or {}).get("avg") or 0.0),
                "last": (sp or {}).get("last"),
                "entry_day": rec.get("entry_day") or "",
            })
        return out

    def _today_order_count(self, st: dict, today: str) -> int:
        srv_cnt = sum(1 for o in (st.get("orders") or []) if o.get("day") == today)
        local_cnt = int(self.state.data["daily_orders"].get(today, 0))
        cnt = max(srv_cnt, local_cnt)
        self.state.data["daily_orders"][today] = cnt
        return cnt

    def _bump_order_count(self, today: str) -> int:
        cnt = int(self.state.data["daily_orders"].get(today, 0)) + 1
        self.state.data["daily_orders"][today] = cnt
        return cnt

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
    ) -> tuple[bool, dict]:
        today = server_now.strftime("%Y-%m-%d")
        if self.is_halted(today):
            self.logger.write(
                server_now, strategy, "skip", code=code, name=name, side=side,
                reason="연속 오류 5회로 오늘 중단 상태 — 주문 생략",
            )
            return False, st

        cap = int(CONFIG["max_daily_orders"])
        cur_cnt = self._today_order_count(st, today)
        if cur_cnt >= cap:
            self.logger.write(
                server_now, strategy, "skip", code=code, name=name, side=side,
                reason=f"하루 주문 상한({cap}건, 3전략 합) 도달 — 추가 주문 중단",
            )
            return False, st

        # 같은 종목 중복 보유·미체결 최종 차단 (매수)
        if side == "buy":
            owner = self._code_owner(code, st)
            if owner is not None and owner != strategy:
                self.logger.write(
                    server_now, strategy, "skip", code=code, name=name, side=side,
                    owner=owner,
                    reason=f"다른 전략({owner})이 보유·미체결 중인 종목 — 중복 진입 금지",
                )
                return False, st

            # 전략 1/3 예산 초과 최종 차단
            binfo = self._strategy_budget_info(strategy, st)
            rq_px = ((ref_quote or {}).get("price") or {}).get("price") or ref_price_hint
            unit_cost = self._est_unit_cost(otype, price, int(rq_px) if rq_px else None)
            if unit_cost <= 0 or binfo["effective_buy_limit"] < unit_cost:
                self.logger.write(
                    server_now, strategy, "skip", code=code, name=name, side=side,
                    spent=round(binfo["spent"]),
                    budget_cap=round(binfo["budget_cap"]),
                    remaining=round(binfo["remaining"]),
                    reason=f"전략 예산 초과 방지(쓴 돈 {binfo['spent']:,.0f}원 / 한도 {binfo['budget_cap']:,.0f}원, 남은 예산 {binfo['remaining']:,.0f}원)",
                )
                return False, st
            max_affordable = int(binfo["effective_buy_limit"] // unit_cost)
            if qty > max_affordable:
                qty = max_affordable
            if qty <= 0 or (qty * unit_cost) > binfo["remaining"] + 1e-6:
                self.logger.write(
                    server_now, strategy, "skip", code=code, name=name, side=side,
                    spent=round(binfo["spent"]),
                    budget_cap=round(binfo["budget_cap"]),
                    remaining=round(binfo["remaining"]),
                    reason=f"전략 예산 부족으로 매수 중단(남은 예산 {binfo['remaining']:,.0f}원)",
                )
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
            self.logger.write(
                server_now, strategy, "skip", code=code, name=name, side=side,
                reason="주문 수량 0주(전략 예산 또는 이 전략 보유 매도 가능 수량 부족)",
            )
            return False, st

        rq = summarize_quote(ref_quote) if ref_quote else {}
        est_px = int(price) if (otype == "limit" and price) else int(rq.get("price") or ref_price_hint or 0)
        est_cost = qty * self._est_unit_cost(otype, price, est_px or None)

        if self.dry_run:
            self._bump_order_count(today)
            if side == "buy":
                self._dry_spent[strategy] = self._dry_spent.get(strategy, 0.0) + est_cost
                self._dry_owned[code] = strategy
            self.logger.write(
                server_now, strategy, "dry_order",
                code=code, name=name, side=side, otype=otype, price=price,
                qty=qty, session=session, est_cost=round(est_cost),
                reason=reason, ref_quote=rq,
            )
            return True, st

        try:
            status_code, body = self.client.place_order(code, name, side, otype, price, qty, session)
        except Exception as e:
            self._record_error(server_now, strategy, "주문 HTTP 요청 예외", str(e), code=code, name=name, side=side)
            return False, st

        if status_code == 200 and body.get("order"):
            self._bump_order_count(today)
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
                }
            self.logger.write(
                server_now, strategy, "order",
                order_id=oid, status=o.get("status"), filled=o.get("filled"), avg_fill=o.get("avg_fill"),
                code=code, name=name, side=side, otype=otype, price=price,
                qty=qty, session=session, reason=reason, ref_quote=rq,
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

    def _get_kr_map(self, strategy: str, server_now: datetime) -> tuple[list[dict], dict[str, dict]]:
        try:
            rows = self.client.get_kr_stocks()
            return rows, {str(s.get("code") or "").strip(): s for s in rows if s.get("code")}
        except Exception as e:
            self._record_error(server_now, strategy, "/api/kr-stocks 조회 실패", str(e))
            return [], {}

    # ── 전략 1: cond_next_open (전날 조건검색 → 다음 날 시가 동시호가) ─────────
    def _load_prev_cond_signals(self, today: str, server_now: datetime) -> tuple[str, list[dict]]:
        if today in self._cond_cache:
            return self._cond_cache[today]

        cfg = CONFIG["cond_next_open"]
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
                self._record_error(server_now, "cond_next_open", "signals_file 읽기 실패", str(e))

        if not rows:
            try:
                hist = self.client.get_cond_history(days=int(cfg["history_days"]))
                prev_rows = [r for r in hist if str(r.get("day") or "") < today and r.get("code")]
                if prev_rows:
                    latest_day = max(str(r["day"]) for r in prev_rows)
                    rows = [r for r in prev_rows if str(r["day"]) == latest_day]
                    source = f"api_cond_history:{latest_day}"
            except Exception as e:
                self.logger.write(server_now, "cond_next_open", "decision", reason=f"/api/cond-search/history 조회 실패(폴백 시도): {str(e)[:120]}")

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
                self.logger.write(server_now, "cond_next_open", "decision", reason=f"/api/cond-search 조회 실패(폴백 시도): {str(e)[:120]}")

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
                self._record_error(server_now, "cond_next_open", "cond_hits.sqlite 읽기 실패", str(e))

        by_code: dict[str, dict] = {}
        for r in rows:
            code = str(r.get("code") or "").strip().zfill(6)
            if not code.isdigit():
                continue
            # 12-15 LS 검색식 38개(ls_…)·우량주판(pre_blue) 추가 — 회차 도중 후보 기준이 바뀌지 않게 기존 12개만 본다
            pid = str(r.get("preset") or "")
            if pid.startswith("ls_") or pid == "pre_blue":
                continue
            rec = by_code.setdefault(
                code,
                {
                    "code": code,
                    "name": str(r.get("name") or code).strip(),
                    "day": str(r.get("day") or ""),
                    "presets": set(),
                    "scans": 0,
                },
            )
            if r.get("preset"):
                rec["presets"].add(str(r["preset"]))
            rec["scans"] += int(r.get("scans") or 1)

        ranked = sorted(by_code.values(), key=lambda x: (-len(x["presets"]), -x["scans"], x["code"]))
        out = [
            {"code": x["code"], "name": x["name"], "day": x["day"], "presets": sorted(x["presets"]), "scans": x["scans"]}
            for x in ranked
        ]
        self._cond_cache[today] = (source, out)
        self.logger.write(
            server_now, "cond_next_open", "candidates",
            source=source, count=len(out), codes=[x["code"] for x in out[:15]],
            reason="전날 조건검색 신호 종목 집계",
        )
        return source, out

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
            if active_slots >= max_pos:
                self.logger.write(server_now, strat, "decision", reason=f"최대 보유 슬롯({max_pos}종목) 도달 — 신규 매수 생략")
            else:
                _src, cands = self._load_prev_cond_signals(today, server_now)
                attempted = set(self.state.data["cond_attempted"].get(today, []))
                for cand in cands:
                    if active_slots >= max_pos or self.is_halted(today):
                        break
                    code, name = cand["code"], cand["name"]
                    if code in held_codes or code in open_buy_codes or code in attempted:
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
                        self.logger.write(
                            server_now, strat, "skip", code=code, name=name, side="buy",
                            spent=round(binfo["spent"]), budget_cap=round(binfo["budget_cap"]),
                            remaining=round(binfo["remaining"]),
                            reason=f"전략 예산 초과 방지(쓴 돈 {binfo['spent']:,.0f}원 / 한도 {binfo['budget_cap']:,.0f}원, 남은 예산 {binfo['remaining']:,.0f}원)",
                        )
                        break
                    kr_row = kr_by_code.get(code)
                    kr_px = int(kr_row.get("price") or 0) if kr_row else 0
                    if kr_px > 0 and kr_px < int(cfg["min_price"]):
                        self.logger.write(server_now, strat, "skip", code=code, name=name, reason=f"기준가({kr_px}원) 최소가 미만")
                        continue
                    if kr_px > 0 and self._calc_buy_qty(budget, "market", None, kr_px) <= 0:
                        self._skip_once(server_now, strat, code, "slot",
                            name=name, side="buy", spent=round(binfo["spent"]), budget_cap=round(binfo["budget_cap"]),
                            remaining=round(binfo["remaining"]), slot_budget=round(budget),
                            reason=f"종목당 한도(약 {budget:,.0f}원)보다 1주 가격({kr_px:,}원)이 비싸 매수 생략 — 오늘은 이 종목 다시 기록 안 함",
                        )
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
                    reason = f"전날 조건검색({','.join(cand['presets']) or 'signal'}) → 시가 동시호가 매수(전략 1/3 예산 중 {int(cfg['slot_fraction']*100)}%)"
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
        #    평소 감시는 서버 positions.last 또는 /api/kr-stocks로 수행 → 실제 매도 주문 직전만 quote 호출!
        if parse_hm("09:00") <= hm < parse_hm("15:20"):
            for pos in positions:
                if self.is_halted(today):
                    break
                code, name, qty, avg = pos["code"], pos["name"], int(pos["qty"]), float(pos["avg"])
                sellable = int(pos.get("sellable") or 0)
                open_orders = self._strategy_open_orders(strat, st)
                pos_sells = [o for o in open_orders if o.get("code") == code and o.get("side") == "sell"]

                # 1차 가격 감시 (KIS quote 없이 서버 last / 네이버 캐시 사용)
                est_last = int(pos.get("last") or (kr_by_code.get(code) or {}).get("price") or 0)
                near_stop = bool(est_last > 0 and avg > 0 and ((est_last / avg - 1.0) * 100.0) <= float(cfg["stop_loss_pct"]) + 0.3)
                need_tp = sellable > 0 and not pos_sells

                if not near_stop and not need_tp:
                    continue

                q = self._safe_quote(strat, server_now, code, name=name, session="regular")
                if not q:
                    continue
                pr = q.get("price") or {}
                tr = q.get("trade") or {}
                last = int(tr.get("price") or pr.get("price") or 0)
                upper = int(pr.get("upper") or 0) or None
                lower = int(pr.get("lower") or 0) or None
                if last <= 0 or avg <= 0:
                    continue
                chg_from_avg = (last / avg - 1.0) * 100.0

                if chg_from_avg <= float(cfg["stop_loss_pct"]):
                    for o in pos_sells:
                        _ok, st = self._cancel_order(strat, st, server_now, o, f"손절({chg_from_avg:.2f}%) 실행 전 기존 매도 취소")
                    refreshed = next((p for p in self._strategy_positions(strat, st) if p["code"] == code), pos)
                    sqty = int(refreshed.get("sellable") or 0)
                    _ok, st = self._submit_order(
                        strat, st, server_now, code, name, "sell", "market", None, sqty, "regular",
                        f"손절 도달(평단 {avg:,.0f}원 대비 {chg_from_avg:.2f}% ≤ {cfg['stop_loss_pct']}%)",
                        ref_quote=q, ref_price_hint=last,
                    )
                    continue

                if need_tp:
                    tp_price = round_tick(avg * (1.0 + float(cfg["take_profit_pct"]) / 100.0), mode="up", lower=lower, upper=upper)
                    _ok, st = self._submit_order(
                        strat, st, server_now, code, name, "sell", "limit", tp_price, sellable, "regular",
                        f"익절 지정가 등록(평단 {avg:,.0f}원 대비 +{cfg['take_profit_pct']}% → {tp_price:,}원)",
                        ref_quote=q, ref_price_hint=last,
                    )

        # ③ 15:20~15:29 종가 동시호가: 5거래일 이상 보유 종목 종가 정리
        if parse_hm(cfg["eod_close_start"]) <= hm <= parse_hm(cfg["eod_close_end"]):
            max_days = int(cfg["max_hold_trading_days"])
            for pos in positions:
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

    # ── 전략 2: gap_pullback (09:00~09:30 갭상승 눌림 매수, -2% 손절, 15:15 전 정리) ─
    def _run_gap_pullback(self, st: dict, server_now: datetime, kr_rows: list[dict], kr_by_code: dict[str, dict]) -> dict:
        strat = "gap_pullback"
        cfg = CONFIG[strat]
        today = server_now.strftime("%Y-%m-%d")
        hm = server_now.hour * 60 + server_now.minute
        open_orders = self._strategy_open_orders(strat, st)
        positions = self._strategy_positions(strat, st)
        held_codes = {p["code"] for p in positions}
        open_buy_codes = {o["code"] for o in open_orders if o.get("side") == "buy"}

        # ① 09:00~09:30 /api/kr-stocks로 1차 후보 선별 → 실제 주문 직전 종목만 quote(최대 2종목)
        if parse_hm(cfg["entry_start"]) <= hm <= parse_hm(cfg["entry_end"]):
            active_slots = len(held_codes | open_buy_codes)
            max_pos = int(cfg["max_positions"])
            if active_slots < max_pos:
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
                self.logger.write(
                    server_now, strat, "candidates",
                    source="api_kr_stocks", count=len(shortlist),
                    codes=[x["code"] for x in shortlist],
                    reason="갭상승 1차 후보(/api/kr-stocks 거래대금 상위)",
                )
                attempted = set(self.state.data["gap_attempted"].get(today, []))
                for cand in shortlist:
                    if active_slots >= max_pos or self.is_halted(today):
                        break
                    code, name = cand["code"], cand["name"]
                    if code in held_codes or code in open_buy_codes or code in attempted:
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
                        self.logger.write(
                            server_now, strat, "skip", code=code, name=name, side="buy",
                            spent=round(binfo["spent"]), budget_cap=round(binfo["budget_cap"]),
                            remaining=round(binfo["remaining"]),
                            reason=f"전략 예산 초과 방지(쓴 돈 {binfo['spent']:,.0f}원 / 한도 {binfo['budget_cap']:,.0f}원, 남은 예산 {binfo['remaining']:,.0f}원)",
                        )
                        break
                    if self._calc_buy_qty(budget, "limit", cand["price"], cand["price"]) <= 0:
                        self._skip_once(server_now, strat, code, "slot",
                            name=name, side="buy", spent=round(binfo["spent"]), budget_cap=round(binfo["budget_cap"]),
                            remaining=round(binfo["remaining"]), slot_budget=round(budget),
                            reason=f"종목당 한도(약 {budget:,.0f}원)보다 1주 가격({cand['price']:,}원)이 비싸 매수 생략 — 오늘은 이 종목 다시 기록 안 함",
                        )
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
                        # 시가 갭 조건 미달 종목은 오늘 다시 quote하지 않도록 기록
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

        # ③ 정규장 보유 종목 손절 감시 (-2%): 평소엔 last / kr_stocks로 감시, 손절 근접 시만 quote
        if parse_hm("09:00") <= hm < parse_hm(cfg["flatten_start"]):
            for pos in positions:
                if self.is_halted(today):
                    break
                code, name, avg = pos["code"], pos["name"], float(pos["avg"])
                est_last = int(pos.get("last") or (kr_by_code.get(code) or {}).get("price") or 0)
                if est_last <= 0 or avg <= 0:
                    continue
                if ((est_last / avg - 1.0) * 100.0) > float(cfg["stop_loss_pct"]) + 0.3:
                    continue
                q = self._safe_quote(strat, server_now, code, name=name, session="regular")
                if not q:
                    continue
                pr = q.get("price") or {}
                tr = q.get("trade") or {}
                last = int(tr.get("price") or pr.get("price") or 0)
                if last <= 0:
                    continue
                chg_from_avg = (last / avg - 1.0) * 100.0
                if chg_from_avg <= float(cfg["stop_loss_pct"]):
                    for o in [x for x in self._strategy_open_orders(strat, st) if x.get("code") == code and x.get("side") == "sell"]:
                        _ok, st = self._cancel_order(strat, st, server_now, o, "손절 실행 전 기존 매도 취소")
                    refreshed = next((p for p in self._strategy_positions(strat, st) if p["code"] == code), pos)
                    sqty = int(refreshed.get("sellable") or 0)
                    _ok, st = self._submit_order(
                        strat, st, server_now, code, name, "sell", "market", None, sqty, "regular",
                        f"당일 손절 도달(평단 {avg:,.0f}원 대비 {chg_from_avg:.2f}% ≤ {cfg['stop_loss_pct']}%)",
                        ref_quote=q, ref_price_hint=last,
                    )

        # ④ 15:10~15:19: 이 전략의 미체결 전부 취소 + 이 전략 보유 잔고 시장가 전량 정리
        if parse_hm(cfg["flatten_start"]) <= hm < parse_hm("15:20"):
            for o in self._strategy_open_orders(strat, st):
                _ok, st = self._cancel_order(strat, st, server_now, o, f"{cfg['flatten_deadline']} 전 당일 정리: 미체결 취소")
            for pos in self._strategy_positions(strat, st):
                if self.is_halted(today):
                    break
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

    # ── 전략 3: close_to_open (15:15~15:19 선별 → 15:20 종가 매수 → 다음 날 시가 매도) ─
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

        # ① 다음 날 시가 동시호가 매도 (08:40~08:59)
        if parse_hm(cfg["sell_start"]) <= hm <= parse_hm(cfg["sell_end"]):
            for pos in positions:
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
            for pos in positions:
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
                    if active_slots >= max_pos:
                        break
                    code, name = cand["code"], cand["name"]
                    if code in held_codes or code in open_buy_codes:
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
            if active_slots < max_pos:
                selected = self.state.data["selected_close"].get(today) or self._select_close_candidates(server_now, kr_rows)
                self.state.data["selected_close"][today] = selected
                attempted = set(self.state.data["close_attempted"].get(today, []))
                for cand in selected:
                    if active_slots >= max_pos or self.is_halted(today):
                        break
                    code, name = cand["code"], cand["name"]
                    if code in held_codes or code in open_buy_codes or code in attempted:
                        continue
                    owner = self._code_owner(code, st)
                    if owner is not None and owner != strat:
                        self.logger.write(
                            server_now, strat, "skip", code=code, name=name, side="buy", owner=owner,
                            reason=f"다른 전략({owner})이 보유·미체결 중인 종목 — 중복 진입 금지",
                        )
                        continue
                    # /api/kr-stocks 최신 등락률·가격으로 1차 사전 검증 (quote 전)
                    kr_row = kr_by_code.get(code)
                    kr_px = int((kr_row or {}).get("price") or cand.get("price") or 0)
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
                        self._skip_once(server_now, strat, code, "slot",
                            name=name, side="buy", spent=round(binfo["spent"]), budget_cap=round(binfo["budget_cap"]),
                            remaining=round(binfo["remaining"]), slot_budget=round(budget),
                            reason=f"종목당 한도(약 {budget:,.0f}원)보다 1주 가격({kr_px:,}원)이 비싸 매수 생략 — 오늘은 이 종목 다시 기록 안 함",
                        )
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

    # ── 1회 틱 & 루프 실행 ────────────────────────────────────────────────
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

        # /api/kr-stocks는 한 틱당 한 번만 조회해 3전략이 공유 (네이버 캐시, KIS 호출 0)
        kr_rows, kr_by_code = self._get_kr_map(self.strategies[0], server_now)

        # 아침 08:40~09:10에는 close_to_open 매도가 먼저 실행돼 현금·종목을 비우도록 자연스러운 순서 유지
        for strat in self.strategies:
            if self.is_halted(today):
                break
            if strat == "cond_next_open":
                st = self._run_cond_next_open(st, server_now, kr_by_code)
            elif strat == "gap_pullback":
                st = self._run_gap_pullback(st, server_now, kr_rows, kr_by_code)
            elif strat == "close_to_open":
                st = self._run_close_to_open(st, server_now, kr_rows, kr_by_code)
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
                    if now_cur.weekday() >= 5 or hm < parse_hm("08:30") or hm > parse_hm("15:40"):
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
    parser = argparse.ArgumentParser(description="StockView 모의투자 실무 테스트 통합 봇 (한 계좌 + 3전략)")
    parser.add_argument("--base", required=True, help="시험 서버 주소 (예: http://127.0.0.1:5002)")
    parser.add_argument(
        "--strategies",
        default=",".join(STRATEGIES),
        help="함께 돌릴 전략 목록(쉼표 구분, 기본 cond_next_open,gap_pullback,close_to_open)",
    )
    parser.add_argument("--strategy", default=None, help="(하위 호환) 단일 전략만 실행")
    parser.add_argument("--dry-run", action="store_true", help="실제 주문을 보내지 않고 냈을 주문만 기록")
    parser.add_argument("--once", action="store_true", help="1회만 점검·실행하고 종료")
    parser.add_argument("--interval", type=float, default=None, help="반복 간격(초, 기본 15초)")
    parser.add_argument("--log-dir", default="logs/paperlab", help="JSONL·state.json 디렉터리")
    parser.add_argument("--cond-base", default=None, help="조건검색 이력 조회용 서버 주소(기본 --base)")
    parser.add_argument("--state-file", default=None, help="봇 상태 JSON 파일 경로(기본 <log-dir>/state.json)")
    parser.add_argument("--signals-file", default=None, help="cond_next_open 오프라인/시험용 신호 JSON 파일")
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
