#!/usr/bin/env python3
"""scripts/paper_report.py — 모의투자 실무 테스트 일일 성적표 생성기

- 기본(한 계좌 모드): 단일 모의투자 DB(data/paperlab/bot.sqlite) 또는 시험 서버 HTTP API(/api/paper/state)의
  체결·주문을 봇 기록(logs/paperlab/state.json 및 JSONL)의 order_id → strategy 꼬리표로 나눠
  전략별(cond_next_open, gap_pullback, close_to_open) 성적 + 「계좌 전체」 성적을 만든다.
- --manual <HTTP base 또는 SQLite DB 경로> 지정 시 수동 계좌도 「수동」 칸에 함께 포함한다(task-41 유지).
- 하위 호환: --bot이 없고 전략별 개별 DB만 있으면 기존 전략별 DB 모드로도 동작한다.
- 표준 라이브러리만 사용(numpy·pandas·requests 없음), SQLite는 읽기 전용(mode=ro).
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sqlite3
import urllib.error
import urllib.request
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_STRATEGIES = ("cond_next_open", "gap_pullback", "close_to_open")
DAILY_ORDER_CAP = 30
BUDGET_FRACTION = 1.0 / 3.0


def fmt_won(v: float | int | None) -> str:
    if v is None:
        return "-"
    return f"{int(round(v)):,}원"


def fmt_pct(v: float | None, signed: bool = False) -> str:
    if v is None:
        return "-"
    if abs(v) < 0.005:
        v = 0.0
    return f"{v:+.2f}%" if signed else f"{v:.2f}%"


def fmt_bps(v: float | None, signed: bool = True) -> str:
    if v is None:
        return "-"
    return f"{v:+.1f}bp" if signed else f"{v:.1f}bp"


def fmt_duration(sec: float | None) -> str:
    if sec is None:
        return "-"
    if sec < 60:
        return f"{sec:.0f}초"
    if sec < 3600:
        return f"{sec / 60.0:.1f}분"
    if sec < 86400:
        return f"{sec / 3600.0:.1f}시간"
    return f"{sec / 86400.0:.2f}일"


def ts_to_kst(ts: float | None) -> datetime | None:
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(float(ts), KST)
    except (OSError, ValueError, TypeError):
        return None


def ts_to_day(ts: float | None) -> str:
    dt = ts_to_kst(ts)
    return dt.strftime("%Y-%m-%d") if dt else ""


def ts_to_hms(ts: float | None) -> str:
    dt = ts_to_kst(ts)
    return dt.strftime("%H:%M:%S") if dt else "-"


# ── 데이터 로딩 (읽기 전용) ────────────────────────────────────────────────────
def load_jsonl(path: str) -> list[dict]:
    if not path or not os.path.isfile(path):
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                if isinstance(rec, dict):
                    out.append(rec)
            except ValueError:
                continue
    return out


def load_bot_state(path: str | None) -> dict:
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def load_order_strategy_map(state_data: dict, log_dir: str) -> dict[int, str]:
    """state.json과 전체 날짜 JSONL 로그에서 order_id → strategy 꼬리표 복원."""
    mapping: dict[int, str] = {}
    # 1) 모든 날짜 JSONL 로그 먼저 스캔 (오래된 기록 포함)
    if log_dir and os.path.isdir(log_dir):
        for entry in sorted(os.listdir(log_dir)):
            sub = os.path.join(log_dir, entry)
            if not os.path.isdir(sub) or len(entry) != 10 or entry[4:5] != "-":
                continue
            for fn in sorted(os.listdir(sub)):
                if not fn.endswith(".jsonl"):
                    continue
                for rec in load_jsonl(os.path.join(sub, fn)):
                    if rec.get("event") == "order" and rec.get("order_id") is not None and rec.get("strategy"):
                        try:
                            mapping[int(rec["order_id"])] = str(rec["strategy"])
                        except (TypeError, ValueError):
                            pass
    # 2) state.json의 order_strategy 우선 반영
    raw_map = state_data.get("order_strategy")
    if isinstance(raw_map, dict):
        for k, v in raw_map.items():
            if v:
                try:
                    mapping[int(k)] = str(v)
                except (TypeError, ValueError):
                    pass
    return mapping


def load_bars_gz(path: str) -> dict[str, list]:
    """cond_bars/<YYYY-MM-DD>.json.gz → {code: [(hm, o, h, l, c, vol), ...]}."""
    if not path or not os.path.isfile(path):
        return {}
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def load_paper_db(db_path: str) -> dict | None:
    if not db_path or not os.path.isfile(db_path):
        return None
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        r = con.execute("SELECT * FROM rounds WHERE ended IS NULL ORDER BY id DESC LIMIT 1").fetchone()
        if not r:
            r = con.execute("SELECT * FROM rounds ORDER BY id DESC LIMIT 1").fetchone()
        if not r:
            return {"round": None, "positions": [], "orders": [], "fills": [], "equity": [], "source": "db"}
        rid = r["id"]
        round_no = con.execute("SELECT COUNT(*) FROM rounds WHERE id<=?", (rid,)).fetchone()[0]
        rdict = dict(r)
        rdict["no"] = round_no
        positions = [dict(x) for x in con.execute("SELECT * FROM positions WHERE round_id=? AND qty>0 ORDER BY code", (rid,))]
        orders = [dict(x) for x in con.execute("SELECT * FROM orders WHERE round_id=? ORDER BY id ASC", (rid,))]
        fills = [dict(x) for x in con.execute("SELECT * FROM fills WHERE round_id=? ORDER BY id ASC", (rid,))]
        equity = [dict(x) for x in con.execute("SELECT * FROM equity WHERE round_id=? ORDER BY ts ASC", (rid,))]
        return {
            "round": rdict,
            "positions": positions,
            "orders": orders,
            "fills": fills,
            "equity": equity,
            "source": "db",
        }
    finally:
        con.close()


def is_http_url(spec: str | None) -> bool:
    return bool(spec and spec.strip().lower().startswith(("http://", "https://")))


def _http_get_json(url: str, timeout: float = 8.0) -> tuple[object | None, str | None]:
    """읽기 전용 GET JSON 조회. 인증 필요(401/403/로그인 HTML) 및 연결 오류를 한글로 분류 반환."""
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "StockView-PaperReport/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            raw = resp.read().decode("utf-8", "replace")
            if "html" in ctype or raw.lstrip().startswith(("<!DOCTYPE", "<html", "<HTML")):
                return None, "로그인 화면(HTML) 반환 — Cloudflare Access 인증이 필요한 주소입니다(Tailscale 주소 또는 DB 경로 사용 권장)"
            try:
                return json.loads(raw), None
            except ValueError as e:
                return None, f"JSON 파싱 실패({e})"
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return None, f"접근 거절(HTTP {e.code}) — 로그인/관리자 권한이 필요합니다(Tailscale 주소 또는 로컬 DB 경로 사용)"
        return None, f"HTTP 오류({e.code} {e.reason})"
    except urllib.error.URLError as e:
        return None, f"연결 실패({e.reason})"
    except OSError as e:
        return None, f"통신 오류({e})"


def load_paper_api(base_url: str, timeout: float = 8.0) -> tuple[dict | None, str | None]:
    """GET /api/paper/state · /api/paper/rounds (읽기 전용)로 계좌 데이터 로드."""
    base = base_url.strip().rstrip("/")
    st, err = _http_get_json(f"{base}/api/paper/state", timeout=timeout)
    if err or not isinstance(st, dict):
        return None, f"/api/paper/state 조회 실패: {err or '응답 형식 오류'}"
    if st.get("error"):
        return None, f"/api/paper/state 오류 응답: {st.get('error')}"

    rounds_raw, r_err = _http_get_json(f"{base}/api/paper/rounds", timeout=timeout)
    rounds_list = rounds_raw if (not r_err and isinstance(rounds_raw, list)) else []

    rnd_raw = st.get("round")
    if not rnd_raw:
        return {
            "round": None,
            "positions": [],
            "orders": [],
            "fills": [],
            "equity": [],
            "api_state": st,
            "api_round": None,
            "api_rounds": rounds_list,
            "rounds_err": r_err,
            "source": "api",
        }, None

    rid = rnd_raw.get("id")
    active_round = next((x for x in rounds_list if isinstance(x, dict) and x.get("id") == rid), None)
    if active_round is None:
        active_round = next((x for x in rounds_list if isinstance(x, dict) and x.get("active")), None)

    rnd = {
        "id": rid,
        "no": rnd_raw.get("no"),
        "started": rnd_raw.get("started"),
        "ended": None,
        "start_cash": int(rnd_raw.get("start_cash") or 0),
        "cash": int(st.get("cash") or 0),
        "end_value": None,
    }
    orders = sorted((st.get("orders") or []), key=lambda x: int(x.get("id") or 0))
    fills = sorted((st.get("fills") or []), key=lambda x: int(x.get("id") or 0))
    positions = list(st.get("positions") or [])
    return {
        "round": rnd,
        "positions": positions,
        "orders": orders,
        "fills": fills,
        "equity": [],
        "api_state": st,
        "api_round": active_round,
        "api_rounds": rounds_list,
        "rounds_err": r_err,
        "source": "api",
    }, None


def load_paper_source(spec: str, timeout: float = 8.0) -> tuple[dict | None, str | None]:
    """HTTP base URL 또는 SQLite DB 경로 자동 판별 로드."""
    s = spec.strip()
    if is_http_url(s):
        return load_paper_api(s, timeout=timeout)
    return load_paper_db(s), None


# ── 지표·체결 현실성·이상 징후 계산 ───────────────────────────────────────────
def compute_mdd(equity_rows: list[dict], start_cash: int) -> float:
    vals = [float(start_cash)] if start_cash else []
    vals.extend(float(e["value"]) for e in equity_rows if e.get("value") is not None)
    if not vals:
        return 0.0
    peak = vals[0]
    mdd = 0.0
    for v in vals:
        if v > peak:
            peak = v
        if peak > 0:
            dd = (v / peak - 1.0) * 100.0
            if dd < mdd:
                mdd = dd
    return round(mdd, 2)


def compute_avg_hold(fills: list[dict], orders_by_id: dict[int, dict] | None = None) -> tuple[float | None, int]:
    """FIFO 매칭으로 매수→매도 평균 보유 시간(초)과 청산 건수 계산."""
    orders_by_id = orders_by_id or {}

    def _fill_time(f: dict) -> float:
        if f.get("trade_at") is not None:
            return float(f["trade_at"])
        fts = float(f.get("ts") or 0)
        o = orders_by_id.get(int(f.get("order_id") or 0))
        if o and o.get("ts") is not None and abs(fts - float(o["ts"])) > 3600:
            return float(o["ts"])
        return fts

    lots: dict[str, deque] = defaultdict(deque)
    total_qty_sec = 0.0
    total_qty = 0
    closed_sells = 0
    for f in sorted(fills, key=lambda x: (_fill_time(x), x.get("id") or 0)):
        t = _fill_time(f)
        code = f.get("code") or ""
        qty = int(f.get("qty") or 0)
        if not code or qty <= 0:
            continue
        if f.get("side") == "buy":
            lots[code].append([qty, t])
        elif f.get("side") == "sell":
            rem = qty
            matched_any = False
            while rem > 0 and lots[code]:
                b_qty, b_t = lots[code][0]
                take = min(rem, b_qty)
                dt = max(0.0, t - b_t)
                total_qty_sec += take * dt
                total_qty += take
                matched_any = True
                rem -= take
                if take >= b_qty:
                    lots[code].popleft()
                else:
                    lots[code][0][0] -= take
            if matched_any:
                closed_sells += 1
    if total_qty <= 0:
        return None, 0
    return total_qty_sec / total_qty, closed_sells


def lookup_minute_bar(bars_by_code: dict[str, list], code: str, ts: float | None) -> tuple[dict | None, str]:
    """ts(KST) 시각에 해당하는 1분봉(또는 ±1분) 조회."""
    rows = bars_by_code.get(code)
    dt = ts_to_kst(ts)
    if not rows or not dt:
        return None, ""
    hm = dt.hour * 60 + dt.minute - 540
    by_hm = {int(r[0]): r for r in rows if len(r) >= 6}
    for delta in (0, -1, 1):
        r = by_hm.get(hm + delta)
        if r:
            tag = "정확 분봉" if delta == 0 else f"인접({delta:+d}분) 분봉"
            return {"hm": int(r[0]), "open": r[1], "high": r[2], "low": r[3], "close": r[4], "vol": r[5]}, tag
    return None, ""


def build_strategy_slice_db(
    full_db: dict,
    strategy: str,
    order_strategy: dict[int, str],
    alloc_cash: int,
    jsonl_last_quote: dict[str, dict],
) -> dict:
    """한 계좌 DB/API 데이터에서 특정 전략의 order_id에 해당하는 주문·체결·가상현금·포지션·평가곡선 분리."""
    rnd = full_db.get("round")
    if not rnd:
        return {"round": None, "positions": [], "orders": [], "fills": [], "equity": [], "source": full_db.get("source") or "db"}

    def _belongs(oid) -> bool:
        try:
            tag = order_strategy.get(int(oid))
        except (TypeError, ValueError):
            tag = None
        if strategy == "미분류":
            return tag is None or tag not in DEFAULT_STRATEGIES
        return tag == strategy

    s_orders = [o for o in (full_db.get("orders") or []) if _belongs(o.get("id"))]
    s_fills = [f for f in (full_db.get("fills") or []) if _belongs(f.get("order_id"))]

    # paper.py와 동일한 회계식으로 전략 가상 현금·보유·평가곡선 재구성
    v_cash = float(alloc_cash)
    v_pos: dict[str, dict] = {}
    last_px: dict[str, int] = {}
    eq_rows: list[dict] = []
    if rnd.get("started") is not None:
        eq_rows.append({"ts": rnd.get("started"), "value": alloc_cash})

    for f in sorted(s_fills, key=lambda x: (int(x.get("id") or 0), float(x.get("ts") or 0))):
        code = str(f.get("code") or "")
        name = str(f.get("name") or code)
        side = f.get("side")
        price = int(f.get("price") or 0)
        qty = int(f.get("qty") or 0)
        fee = int(f.get("fee") or 0)
        tax = int(f.get("tax") or 0)
        if not code or qty <= 0:
            continue
        cur = v_pos.get(code) or {"code": code, "name": name, "qty": 0, "avg": 0.0}
        pq, pavg = cur["qty"], cur["avg"]
        if side == "buy":
            v_cash -= (price * qty + fee)
            nq = pq + qty
            navg = (pq * pavg + price * qty) / nq if nq > 0 else 0.0
            v_pos[code] = {"code": code, "name": name, "qty": nq, "avg": round(navg, 2)}
        elif side == "sell":
            sq = min(qty, pq) if pq > 0 else qty
            v_cash += (price * sq - fee - tax)
            nq = max(0, pq - sq)
            if nq <= 0:
                v_pos.pop(code, None)
            else:
                v_pos[code] = {"code": code, "name": name, "qty": nq, "avg": pavg}
        last_px[code] = price
        sv = sum(p["qty"] * (last_px.get(c) or p["avg"]) for c, p in v_pos.items() if p["qty"] > 0)
        eq_rows.append({"ts": f.get("trade_at") or f.get("ts") or 0, "value": int(round(v_cash + sv))})

    # 서버 실시간 현재가(positions.last) 반영
    srv_pos_by_code = {p["code"]: p for p in (full_db.get("positions") or []) if p.get("code")}
    out_positions = []
    stock_val_now = 0
    for code, p in sorted(v_pos.items()):
        if p["qty"] <= 0:
            continue
        sp = srv_pos_by_code.get(code) or {}
        qpx = (jsonl_last_quote.get(code) or {}).get("price")
        mark = int(sp.get("last") or qpx or last_px.get(code) or p["avg"] or 0)
        val = int(p["qty"] * mark)
        stock_val_now += val
        out_positions.append({
            "code": code,
            "name": sp.get("name") or p["name"],
            "qty": p["qty"],
            "avg": p["avg"],
            "last": sp.get("last"),
        })

    if eq_rows or s_fills:
        eq_rows.append({"ts": datetime.now(KST).timestamp(), "value": int(round(v_cash + stock_val_now))})

    sliced_round = {
        "id": rnd.get("id"),
        "no": rnd.get("no"),
        "started": rnd.get("started"),
        "ended": rnd.get("ended"),
        "start_cash": alloc_cash,
        "cash": int(round(v_cash)),
        "end_value": None,
    }
    return {
        "round": sliced_round,
        "positions": out_positions,
        "orders": s_orders,
        "fills": s_fills,
        "equity": eq_rows,
        "source": full_db.get("source") or "db",
        "is_sliced": True,
    }


def analyze_strategy(
    strategy: str,
    day: str,
    db_path: str | None,
    jsonl_path: str | None,
    bars_by_code: dict[str, list],
    *,
    db_override: dict | None = None,
    logs_override: list[dict] | None = None,
    source_label: str | None = None,
    is_manual: bool = False,
    is_account_total: bool = False,
    is_sliced: bool = False,
    api_error: str | None = None,
    extra_anomalies: list[str] | None = None,
) -> dict:
    db = db_override if db_override is not None else (load_paper_db(db_path) if db_path else None)
    logs = logs_override if logs_override is not None else (load_jsonl(jsonl_path) if jsonl_path else [])
    src_label = source_label or db_path or "없음"

    log_counts = defaultdict(int)
    order_ref_by_oid: dict[int, dict] = {}
    last_quote_by_code: dict[str, dict] = {}
    error_logs: list[dict] = []
    dry_orders: list[dict] = []

    for rec in logs:
        ev = str(rec.get("event") or "unknown")
        log_counts[ev] += 1
        code = rec.get("code")
        rq = rec.get("ref_quote")
        if code and isinstance(rq, dict) and rq:
            last_quote_by_code[code] = rq
        if ev == "order" and rec.get("order_id") is not None:
            order_ref_by_oid[int(rec["order_id"])] = {
                "ref_quote": rq if isinstance(rq, dict) else {},
                "otype": rec.get("otype"),
                "order_price": rec.get("price"),
                "reason": rec.get("reason"),
                "ts": rec.get("ts"),
            }
        elif ev == "dry_order":
            dry_orders.append(rec)
        elif ev == "error":
            error_logs.append(rec)

    anomalies: list[str] = list(extra_anomalies or [])
    if api_error:
        who = "수동 계좌" if is_manual else "봇 계좌"
        anomalies.append(f"{who} API 조회 실패({src_label}): {api_error}")
        return {
            "strategy": strategy,
            "is_manual": is_manual,
            "is_account_total": is_account_total,
            "is_sliced": is_sliced,
            "source_kind": "api",
            "source_label": src_label,
            "db_path": db_path,
            "jsonl_path": jsonl_path,
            "has_db": False,
            "has_round": False,
            "api_error": api_error,
            "log_counts": dict(log_counts),
            "dry_orders": dry_orders,
            "error_logs": error_logs,
            "anomalies": anomalies,
        }

    if db is None:
        anomalies.append(f"DB 파일 없음({src_label})")
        if dry_orders:
            anomalies.append(f"--dry-run 가상 주문 {len(dry_orders)}건만 기록됨(실제 모의 DB 기록 없음)")
        return {
            "strategy": strategy,
            "is_manual": is_manual,
            "is_account_total": is_account_total,
            "is_sliced": is_sliced,
            "source_kind": "db",
            "source_label": src_label,
            "db_path": db_path,
            "jsonl_path": jsonl_path,
            "has_db": False,
            "has_round": False,
            "log_counts": dict(log_counts),
            "dry_orders": dry_orders,
            "error_logs": error_logs,
            "anomalies": anomalies,
        }

    source_kind = db.get("source") or "db"
    sliced = bool(is_sliced or db.get("is_sliced"))
    rnd = db["round"]
    if not rnd:
        anomalies.append("진행 중인 모의투자 회차(round)가 없음 — 시작 자금 초기화 필요")
        if dry_orders:
            anomalies.append(f"--dry-run 가상 주문 {len(dry_orders)}건 기록됨")
        return {
            "strategy": strategy,
            "is_manual": is_manual,
            "is_account_total": is_account_total,
            "is_sliced": sliced,
            "source_kind": source_kind,
            "source_label": src_label,
            "db_path": db_path,
            "jsonl_path": jsonl_path,
            "has_db": True,
            "has_round": False,
            "log_counts": dict(log_counts),
            "dry_orders": dry_orders,
            "error_logs": error_logs,
            "anomalies": anomalies,
        }

    positions = db["positions"]
    orders = db["orders"]
    fills = db["fills"]
    equity_rows = db["equity"]
    api_state = db.get("api_state") or {}
    api_round = db.get("api_round") or {}
    orders_by_id = {o["id"]: o for o in orders if o.get("id") is not None}

    start_cash = int(rnd["start_cash"] or 0)
    cash = int(rnd["cash"] or 0)

    last_fill_px = {}
    for f in fills:
        if f.get("code") and f.get("price"):
            last_fill_px[f["code"]] = int(f["price"])
    stock_val = 0
    enriched_pos = []
    for p in positions:
        code = p["code"]
        qpx = (last_quote_by_code.get(code) or {}).get("price")
        mark = int(p.get("last") or qpx or last_fill_px.get(code) or p["avg"] or 0)
        val = int(p["value"]) if (not sliced and source_kind == "api" and p.get("value") is not None) else int(p["qty"] * mark)
        stock_val += val
        cost_basis = p["qty"] * float(p["avg"] or 0)
        upnl = int(p["pnl"]) if (not sliced and source_kind == "api" and p.get("pnl") is not None) else int(val - cost_basis)
        upct = float(p["pct"]) if (not sliced and source_kind == "api" and p.get("pct") is not None) else (
            round((mark / float(p["avg"]) - 1.0) * 100.0, 2) if p["avg"] else None
        )
        enriched_pos.append({**p, "mark": mark, "value": val, "upnl": upnl, "upct": upct})

    if not sliced and source_kind == "api" and api_state.get("equity") is not None:
        est_equity = int(api_state["equity"])
        if api_state.get("stock_value") is not None:
            stock_val = int(api_state["stock_value"])
        db_last_equity = est_equity
    else:
        db_last_equity = int(equity_rows[-1]["value"]) if equity_rows else (cash + stock_val)
        est_equity = int(rnd["end_value"]) if rnd.get("ended") else (cash + stock_val)

    pnl = est_equity - start_cash
    return_pct = round((est_equity / start_cash - 1.0) * 100.0, 2) if start_cash else None
    if not sliced and source_kind == "api" and api_round.get("mdd") is not None:
        mdd_pct = float(api_round["mdd"])
    else:
        mdd_pct = compute_mdd(equity_rows, start_cash)

    # 승률·손익비 (매도 주문 단위)
    sell_pnl_by_oid: dict[int, int] = defaultdict(int)
    for f in fills:
        if f.get("side") == "sell":
            sell_pnl_by_oid[int(f["order_id"])] += int(f.get("pnl") or 0)
    sell_pnls = list(sell_pnl_by_oid.values())
    wins = [x for x in sell_pnls if x > 0]
    losses = [x for x in sell_pnls if x <= 0]
    sells_total = len(sell_pnls)
    wins_total = len(wins)
    win_rate = round(wins_total / sells_total * 100.0, 1) if sells_total else None
    avg_win = (sum(wins) / len(wins)) if wins else None
    avg_loss = (sum(losses) / len(losses)) if losses else None
    payoff = round(avg_win / abs(avg_loss), 2) if (avg_win is not None and avg_loss is not None and avg_loss != 0) else None

    avg_hold_sec, closed_cnt = compute_avg_hold(fills, orders_by_id)

    total_fee = sum(int(f.get("fee") or 0) for f in fills)
    total_tax = sum(int(f.get("tax") or 0) for f in fills)
    total_cost = total_fee + total_tax
    total_notional = sum(int(f.get("price") or 0) * int(f.get("qty") or 0) for f in fills)
    realized_pnl = sum(int(f.get("pnl") or 0) for f in fills if f.get("side") == "sell")
    fills_total_count = len(fills)
    api_fills_truncated = False
    if not sliced and source_kind == "api" and api_round:
        rnd_trades = int(api_round.get("trades") or 0)
        if rnd_trades > len(fills):
            api_fills_truncated = True
            fills_total_count = rnd_trades
            sells_total = int(api_round.get("sells") or sells_total)
            wins_total = int(api_round.get("wins") or wins_total)
            if api_round.get("win_rate") is not None:
                win_rate = float(api_round["win_rate"])
            if api_round.get("cost") is not None:
                total_cost = int(api_round["cost"])
            if api_round.get("realized") is not None:
                realized_pnl = int(api_round["realized"])

    gross_realized = realized_pnl + sum(int(f.get("fee") or 0) + int(f.get("tax") or 0) for f in fills if f.get("side") == "sell")
    cost_vs_notional = round(total_cost / total_notional * 100.0, 4) if (total_notional > 0 and not api_fills_truncated) else None
    cost_vs_start = round(total_cost / start_cash * 100.0, 3) if start_cash > 0 else None
    cost_vs_gross = round(total_cost / abs(gross_realized) * 100.0, 1) if (gross_realized != 0 and not api_fills_truncated) else None

    day_orders = [o for o in orders if o.get("day") == day or ts_to_day(o.get("ts")) == day]
    day_fills = [
        f for f in fills
        if ts_to_day(f.get("trade_at") or f.get("ts")) == day
        or (orders_by_id.get(int(f.get("order_id") or 0)) or {}).get("day") == day
    ]
    day_orders_filled = sum(1 for o in day_orders if o.get("status") == "filled")
    day_orders_open = sum(1 for o in day_orders if o.get("status") == "open")
    day_orders_cancelled = sum(1 for o in day_orders if o.get("status") in ("cancelled", "partial"))
    day_orders_rejected = sum(1 for o in day_orders if o.get("status") == "rejected")
    day_fills_buy = sum(1 for f in day_fills if f.get("side") == "buy")
    day_fills_sell = sum(1 for f in day_fills if f.get("side") == "sell")
    day_realized_pnl = sum(int(f.get("pnl") or 0) for f in day_fills if f.get("side") == "sell")
    day_cost = sum(int(f.get("fee") or 0) + int(f.get("tax") or 0) for f in day_fills)
    day_notional = sum(int(f.get("price") or 0) * int(f.get("qty") or 0) for f in day_fills)
    check_fills = day_fills if day_fills else fills

    # ── 체결 현실성 분석 ───────────────────────────────────────────────────
    gap_count = 0
    trade_at_count = 0
    delays: list[float] = []
    bar_checked = 0
    bar_in_range = 0
    bar_out_range = 0
    day_range_checked = 0
    day_range_out = 0
    slippages_bps: list[float] = []
    total_slippage_won = 0.0
    realism_rows = []

    for f in check_fills:
        oid = int(f.get("order_id") or 0)
        o = orders_by_id.get(oid) or {}
        f_src = f.get("fill_src") or "normal"
        is_gap = f_src == "gap_minute"
        if is_gap:
            gap_count += 1
        t_exec = f.get("ts")
        t_trd = f.get("trade_at")
        delay = None
        if t_trd is not None:
            trade_at_count += 1
            if t_exec is not None:
                delay = round(float(t_exec) - float(t_trd), 1)
                delays.append(delay)

        code = f.get("code") or ""
        px = int(f.get("price") or 0)
        qty = int(f.get("qty") or 0)
        side = f.get("side") or ""

        bar_ts = t_trd if t_trd is not None else (
            o["ts"] if (o.get("ts") is not None and t_exec is not None and abs(float(t_exec) - float(o["ts"])) > 3600) else t_exec
        )
        bar, bar_tag = lookup_minute_bar(bars_by_code, code, bar_ts)
        range_text = "분봉 없음"
        range_ok = None
        if bar:
            bar_checked += 1
            lo, hi = int(bar["low"]), int(bar["high"])
            if lo <= px <= hi:
                bar_in_range += 1
                range_ok = True
                range_text = f"{lo:,}~{hi:,} ({bar_tag}, 범위 내)"
            else:
                bar_out_range += 1
                range_ok = False
                diff = (lo - px) if px < lo else (px - hi)
                range_text = f"{lo:,}~{hi:,} ({bar_tag}, ⚠️ {diff:,}원 이탈)"

        oref = order_ref_by_oid.get(oid) or {}
        rq = oref.get("ref_quote") or last_quote_by_code.get(code) or {}
        if range_ok is None and rq.get("low") and rq.get("high"):
            day_range_checked += 1
            dlo, dhi = int(rq["low"]), int(rq["high"])
            if dlo <= px <= dhi:
                range_ok = True
                range_text = f"장중 {dlo:,}~{dhi:,} (범위 내)"
            else:
                day_range_out += 1
                range_ok = False
                range_text = f"장중 {dlo:,}~{dhi:,} (⚠️ 이탈)"

        ref_px = rq.get("price") or rq.get("krx_price")
        slip_bps = None
        slip_won = None
        if ref_px and ref_px > 0 and px > 0:
            if side == "buy":
                slip_bps = round((px - ref_px) / ref_px * 10000.0, 1)
                slip_won = (px - ref_px) * qty
            else:
                slip_bps = round((ref_px - px) / ref_px * 10000.0, 1)
                slip_won = (ref_px - px) * qty
            slippages_bps.append(slip_bps)
            total_slippage_won += slip_won

        realism_rows.append({
            "id": f.get("id"),
            "order_id": oid,
            "code": code,
            "name": f.get("name") or code,
            "side": side,
            "otype": o.get("otype") or oref.get("otype") or "-",
            "order_price": o.get("price"),
            "price": px,
            "qty": qty,
            "ts_hms": ts_to_hms(t_exec),
            "trade_at_hms": ts_to_hms(t_trd),
            "delay": delay,
            "fill_src": "분봉 보충" if is_gap else "일반",
            "ref_px": ref_px,
            "spread_bps": rq.get("spread_bps"),
            "range_text": range_text,
            "range_ok": range_ok,
            "slip_bps": slip_bps,
            "slip_won": slip_won,
        })

    # ── 이상 징후 자동 진단 ────────────────────────────────────────────────
    rejected = [o for o in day_orders if o.get("status") == "rejected"]
    cancelled = [o for o in day_orders if o.get("status") in ("cancelled", "partial")]
    if rejected:
        reasons = ", ".join(sorted({str(o.get("reason") or "사유 미상") for o in rejected}))
        anomalies.append(f"당일 거절 주문 {len(rejected)}건 ({reasons})")
    if cancelled:
        reasons = ", ".join(sorted({str(o.get("reason") or "취소") for o in cancelled}))
        anomalies.append(f"당일 취소/부분취소 주문 {len(cancelled)}건 ({reasons})")
    if not is_manual and (is_account_total or not sliced):
        if len(day_orders) >= DAILY_ORDER_CAP:
            anomalies.append(f"하루 주문 상한({DAILY_ORDER_CAP}건) 도달: 당일 {len(day_orders)}건")
        elif len(day_orders) >= int(DAILY_ORDER_CAP * 0.8):
            anomalies.append(f"하루 주문 상한 근접: 당일 {len(day_orders)}/{DAILY_ORDER_CAP}건")
    if error_logs:
        sample_err = str(error_logs[-1].get("error") or error_logs[-1].get("reason") or "")[:80]
        anomalies.append(f"봇 JSONL 오류 로그 {len(error_logs)}건 (최근: {sample_err})")
    if check_fills:
        gap_ratio = gap_count / len(check_fills) * 100.0
        if gap_count > 0:
            anomalies.append(
                f"분봉 보충 체결(gap_minute) {gap_count}/{len(check_fills)}건({gap_ratio:.1f}%) — 호가 잔량 줄서기 없이 지정가 전량 체결로 낙관 편향 가능"
            )
        slow = [d for d in delays if d > 60.0]
        if slow:
            anomalies.append(f"체결 시각 지연(ts - trade_at > 60초) {len(slow)}건 (최대 {max(slow):.1f}초)")
        if bar_out_range > 0:
            anomalies.append(f"1분봉 실제 고저 범위 이탈 체결 {bar_out_range}건")
        if day_range_out > 0:
            anomalies.append(f"장중 고저 범위 이탈 체결 {day_range_out}건")
        big_slip = [r for r in realism_rows if r["slip_bps"] is not None and r["slip_bps"] > 30.0]
        if big_slip:
            anomalies.append(f"슬리피지 30bp 초과 체결 {len(big_slip)}건 (최대 {max(r['slip_bps'] for r in big_slip):+.1f}bp)")
    if not is_manual and not is_account_total and strategy == "gap_pullback" and positions:
        anomalies.append(f"당일 정리 전략(gap_pullback)에 잔여 보유 종목 {len(positions)}개 남아 있음(15:15 전 정리 확인 필요)")
    if dry_orders and not day_orders:
        anomalies.append(f"--dry-run 가상 주문 {len(dry_orders)}건만 기록됨(실제 모의 주문 0건)")
    if not sliced and source_kind == "db" and len(equity_rows) <= 1:
        anomalies.append("평가 스냅숏(equity) 1건 이하 — MDD는 참고치")
    if not sliced and source_kind == "api" and db.get("rounds_err"):
        anomalies.append(f"/api/paper/rounds 조회 실패({db['rounds_err']}) — MDD는 참고치")
    if api_fills_truncated:
        anomalies.append(f"API 최근 체결 100건 제한(회차 전체 {fills_total_count}건) — 체결 현실성·평균 보유는 최근 100건 기준")

    return {
        "strategy": strategy,
        "is_manual": is_manual,
        "is_account_total": is_account_total,
        "is_sliced": sliced,
        "source_kind": source_kind,
        "source_label": src_label,
        "db_path": db_path,
        "jsonl_path": jsonl_path,
        "has_db": True,
        "has_round": True,
        "round": rnd,
        "start_cash": start_cash,
        "cash": cash,
        "stock_value": stock_val,
        "equity": est_equity,
        "db_last_equity": db_last_equity,
        "pnl": pnl,
        "return_pct": return_pct,
        "realized_pnl": realized_pnl,
        "mdd_pct": mdd_pct,
        "orders_total": len(orders),
        "orders_day": len(day_orders),
        "day_orders_filled": day_orders_filled,
        "day_orders_open": day_orders_open,
        "day_orders_cancelled": day_orders_cancelled,
        "day_orders_rejected": day_orders_rejected,
        "day_orders_rows": day_orders,
        "fills_total": fills_total_count,
        "fills_day": len(day_fills),
        "day_fills_buy": day_fills_buy,
        "day_fills_sell": day_fills_sell,
        "day_realized_pnl": day_realized_pnl,
        "day_cost": day_cost,
        "day_notional": day_notional,
        "sells": sells_total,
        "wins": wins_total,
        "win_rate": win_rate,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "payoff": payoff,
        "avg_hold_sec": avg_hold_sec,
        "closed_cnt": closed_cnt,
        "total_fee": total_fee,
        "total_tax": total_tax,
        "total_cost": total_cost,
        "total_notional": total_notional,
        "cost_vs_notional": cost_vs_notional,
        "cost_vs_start": cost_vs_start,
        "cost_vs_gross": cost_vs_gross,
        "positions": enriched_pos,
        "realism": {
            "checked": len(check_fills),
            "scope": "당일 체결" if day_fills else "전체 체결",
            "gap_count": gap_count,
            "gap_pct": round(gap_count / len(check_fills) * 100.0, 1) if check_fills else 0.0,
            "trade_at_count": trade_at_count,
            "avg_delay": round(sum(delays) / len(delays), 1) if delays else None,
            "max_delay": round(max(delays), 1) if delays else None,
            "bar_checked": bar_checked,
            "bar_in_range": bar_in_range,
            "bar_out_range": bar_out_range,
            "day_range_checked": day_range_checked,
            "day_range_out": day_range_out,
            "avg_slip_bps": round(sum(slippages_bps) / len(slippages_bps), 1) if slippages_bps else None,
            "total_slip_won": round(total_slippage_won) if slippages_bps else None,
            "rows": realism_rows,
        },
        "log_counts": dict(log_counts),
        "dry_orders": dry_orders,
        "error_logs": error_logs,
        "anomalies": anomalies,
    }


def analyze_one_account(
    bot_spec: str,
    strategies: list[str],
    day: str,
    log_dir: str,
    state_file: str,
    bars_by_code: dict[str, list],
    timeout: float = 8.0,
) -> tuple[list[dict], dict, dict]:
    """한 계좌(DB 또는 HTTP API) 데이터를 order_id → strategy 꼬리표로 나눠 전략별 + 계좌 전체 분석."""
    full_db, err = load_paper_source(bot_spec, timeout=timeout)
    state_data = load_bot_state(state_file)
    order_strategy = load_order_strategy_map(state_data, log_dir)

    # 전략별 JSONL 및 통합 JSONL 로드
    logs_by_strat: dict[str, list[dict]] = {}
    all_logs: list[dict] = []
    all_last_quote: dict[str, dict] = {}
    for s in strategies:
        p = os.path.join(log_dir, day, f"{s}.jsonl")
        recs = load_jsonl(p)
        logs_by_strat[s] = recs
        all_logs.extend(recs)
        for rec in recs:
            c = rec.get("code")
            rq = rec.get("ref_quote")
            if c and isinstance(rq, dict) and rq:
                all_last_quote[c] = rq

    # 계좌 전체 이상 징후(연속 오류 중단, 미분류 체결 등)
    acct_extra: list[str] = []
    ce = state_data.get("consecutive_errors") or {}
    if ce.get("day") == day and ce.get("halted"):
        acct_extra.append(f"봇 연속 오류 {ce.get('count')}회로 당일 거래 중단됨 (마지막: {ce.get('last_error') or '-'})")

    untagged_orders = 0
    untagged_fills = 0
    if full_db and full_db.get("round"):
        untagged_orders = sum(1 for o in (full_db.get("orders") or []) if order_strategy.get(int(o.get("id") or 0)) not in DEFAULT_STRATEGIES)
        untagged_fills = sum(1 for f in (full_db.get("fills") or []) if order_strategy.get(int(f.get("order_id") or 0)) not in DEFAULT_STRATEGIES)
        if untagged_orders or untagged_fills:
            acct_extra.append(f"꼬리표(order_id→strategy) 없는 주문 {untagged_orders}건 / 체결 {untagged_fills}건 존재 (미분류 칸 참고)")

    account_total = analyze_strategy(
        "계좌 전체",
        day,
        None if is_http_url(bot_spec) else bot_spec,
        None,
        bars_by_code,
        db_override=full_db,
        logs_override=all_logs,
        source_label=bot_spec.strip().rstrip("/") if is_http_url(bot_spec) else bot_spec,
        is_account_total=True,
        api_error=err,
        extra_anomalies=acct_extra,
    )

    strat_results: list[dict] = []
    start_cash = int(((full_db or {}).get("round") or {}).get("start_cash") or state_data.get("start_cash") or 10_000_000)
    alloc_cash = int(start_cash * BUDGET_FRACTION)

    target_strats = list(strategies)
    if (untagged_orders or untagged_fills) and "미분류" not in target_strats:
        target_strats.append("미분류")

    for s in target_strats:
        jpath = os.path.join(log_dir, day, f"{s}.jsonl") if s != "미분류" else None
        s_logs = logs_by_strat.get(s, [])
        if full_db is None or err:
            sliced_db = None
        else:
            s_alloc = 0 if s == "미분류" else alloc_cash
            sliced_db = build_strategy_slice_db(full_db, s, order_strategy, s_alloc, all_last_quote)
        strat_results.append(
            analyze_strategy(
                s,
                day,
                None if is_http_url(bot_spec) else bot_spec,
                jpath,
                bars_by_code,
                db_override=sliced_db,
                logs_override=s_logs,
                source_label=f"{bot_spec} (order_id 꼬리표: {s})",
                is_sliced=True,
                api_error=err,
            )
        )

    meta = {
        "mode": "one_account",
        "bot_spec": bot_spec,
        "state_file": state_file,
        "tagged_orders": len(order_strategy),
        "alloc_cash": alloc_cash,
    }
    return strat_results, account_total, meta


def analyze_manual(manual_spec: str, day: str, bars_by_code: dict[str, list], timeout: float = 8.0) -> dict:
    """수동 계좌 분석: HTTP base URL(/api/paper/state·rounds) 또는 SQLite DB 경로 자동 판별."""
    spec = manual_spec.strip()
    if is_http_url(spec):
        db, err = load_paper_api(spec, timeout=timeout)
        return analyze_strategy(
            "수동",
            day,
            None,
            None,
            bars_by_code,
            db_override=db,
            source_label=spec.rstrip("/"),
            is_manual=True,
            api_error=err,
        )
    return analyze_strategy(
        "수동",
        day,
        spec,
        None,
        bars_by_code,
        source_label=spec,
        is_manual=True,
    )


# ── 마크다운 성적표 렌더링 ────────────────────────────────────────────────────
def _render_summary_row(r: dict) -> str:
    if r.get("is_manual"):
        label = "**수동**"
    elif r.get("is_account_total"):
        label = "**계좌 전체**"
    else:
        label = f"`{r['strategy']}`"
    if not r.get("has_round"):
        if r.get("is_manual") or r.get("is_account_total"):
            note = "조회 실패" if r.get("api_error") else "회차 없음"
            return f"| {label} | - | - | - | {note} | - | - | - | - | - | - |"
        dry_n = len(r.get("dry_orders") or [])
        return f"| {label} | - | - | - | 0/0 (dry {dry_n}) | - | - | - | - | - | - |"
    rl = r["realism"]
    wr = f"{r['win_rate']:.1f}% ({r['wins']}/{r['sells'] - r['wins']})" if r["win_rate"] is not None else "-"
    po = f"{r['payoff']:.2f}" if r["payoff"] is not None else "-"
    cost_txt = f"{fmt_won(r['total_cost'])}"
    if r["cost_vs_notional"] is not None:
        cost_txt += f" ({r['cost_vs_notional']:.3f}%)"
    gap_txt = f"{rl['gap_count']}/{rl['checked']} ({rl['gap_pct']:.0f}%)" if rl["checked"] else "-"
    slip_txt = fmt_bps(rl["avg_slip_bps"]) if rl["avg_slip_bps"] is not None else "-"
    return (
        f"| {label} | {fmt_pct(r['return_pct'], signed=True)} | {fmt_won(r['pnl'])} | "
        f"{fmt_pct(r['mdd_pct'])} | {r['fills_day']}/{r['fills_total']} | {wr} | {po} | "
        f"{fmt_duration(r['avg_hold_sec'])} | {cost_txt} | {gap_txt} | {slip_txt} |"
    )


def _render_realism_lines(rl: dict) -> list[str]:
    out = ["", f"### 체결 현실성 ({rl['scope']} {rl['checked']}건)"]
    if rl["checked"] == 0:
        out.append("- 체결 내역이 없어 체결 현실성 대조 대상이 없습니다.")
        return out
    delay_txt = f"평균 {rl['avg_delay']}초 / 최대 {rl['max_delay']}초" if rl["avg_delay"] is not None else "trade_at 없음(즉시 호가·시간외 체결)"
    slip_summary = (
        f"평균 {fmt_bps(rl['avg_slip_bps'])} (합계 약 {fmt_won(rl['total_slip_won'])}, 양수=불리·음수=유리)"
        if rl["avg_slip_bps"] is not None
        else "기준 시세 스냅숏 없음"
    )
    out.extend([
        f"- 분봉 보충 체결(`fill_src='gap_minute'`): **{rl['gap_count']}건 / {rl['checked']}건 ({rl['gap_pct']:.1f}%)**",
        f"- `trade_at` 기록: {rl['trade_at_count']}/{rl['checked']}건 · 체결 처리 지연(`ts - trade_at`): {delay_txt}",
        f"- 실제 범위 대조: 1분봉 확인 {rl['bar_checked']}건(범위 내 {rl['bar_in_range']}, 이탈 {rl['bar_out_range']}) · "
        f"장중 범위 대체 확인 {rl['day_range_checked']}건(이탈 {rl['day_range_out']})",
        f"- 슬리피지 추정(주문 시점 기준가 대비): {slip_summary}",
        "",
        "| 시각(체결/trade_at) | 종목 | 구분 | 주문/체결가 | 수량 | 출처 | 실제 범위 대조 | 슬리피지 |",
        "|---|---|---|---|---:|---|---|---:|",
    ])
    for row in rl["rows"][-30:]:
        opx = f"{row['order_price']:,}" if row["order_price"] else "시장가"
        side_ko = "매수" if row["side"] == "buy" else "매도"
        d_txt = f" (+{row['delay']}s)" if row["delay"] is not None else ""
        out.append(
            f"| {row['ts_hms']} / {row['trade_at_hms']}{d_txt} | {row['name']} ({row['code']}) | "
            f"{side_ko}({row['otype']}) | {opx} → **{row['price']:,}원** | {row['qty']:,} | "
            f"{row['fill_src']} | {row['range_text']} | {fmt_bps(row['slip_bps'])} |"
        )
    return out


def _render_positions_lines(positions: list[dict]) -> list[str]:
    if not positions:
        return []
    out = [
        "",
        "### 현재 보유 종목",
        "| 종목 | 수량 | 평단 | 기준가 | 평가액 | 평가손익(률) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for p in positions:
        out.append(
            f"| {p['name']} ({p['code']}) | {p['qty']:,}주 | {p['avg']:,.1f}원 | "
            f"{p['mark']:,}원 | {fmt_won(p['value'])} | {fmt_won(p['upnl'])} ({fmt_pct(p['upct'], signed=True)}) |"
        )
    return out


def render_report(
    day: str,
    results: list[dict],
    bars_path: str | None,
    bars_loaded: int,
    *,
    account_total: dict | None = None,
    manual_result: dict | None = None,
    meta: dict | None = None,
) -> str:
    now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")
    lines = [
        f"# 모의투자 실무 테스트 성적표 — {day}",
        "",
        f"- 생성 시각: {now_str}",
        f"- 기준 날짜: `{day}`",
    ]
    if meta and meta.get("mode") == "one_account":
        lines.append(
            f"- 집계 방식: **한 계좌 + 전략 꼬리표(`order_id → strategy`) 분리** "
            f"(출처: `{meta.get('bot_spec')}`, 상태 파일: `{meta.get('state_file')}`, 꼬리표 {meta.get('tagged_orders', 0)}건, 전략당 배정 예산 {fmt_won(meta.get('alloc_cash'))})"
        )
    lines.append(
        f"- 1분봉 대조 파일: `{bars_path}` ({bars_loaded}종목 로드)" if bars_loaded else "- 1분봉 대조 파일: 없음(주문 시점 호가 스냅숏으로 대체 대조)"
    )
    if manual_result:
        src_tag = "HTTP API 읽기 전용" if manual_result.get("source_kind") == "api" else "SQLite 읽기 전용"
        lines.append(f"- 수동 계좌 출처: `{manual_result.get('source_label')}` ({src_tag})")

    lines.extend([
        "",
        "## 1. 전략별 한눈에 비교",
        "",
        "| 전략 | 수익률 | 손익 | 최대 손실(MDD) | 당일/전체 체결 | 승률(승/패) | 손익비 | 평균 보유 | 수수료+세금(대금비중) | 분봉보충 | 추정 슬리피지 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for r in results:
        lines.append(_render_summary_row(r))
    if account_total:
        lines.append(_render_summary_row(account_total))
    if manual_result:
        lines.append(_render_summary_row(manual_result))

    lines.append("")
    if meta and meta.get("mode") == "one_account":
        lines.append("> 한 계좌(1,000만 원)에서 전략별 수익률·MDD는 각 전략 배정 예산(1/3) 기준으로 계산합니다. 표본(매도 완료 건수)이 30건 미만이면 승률·손익비는 **참고** 수준으로만 봅니다.")
    else:
        lines.append("> 표본(매도 완료 건수)이 30건 미만이면 승률·손익비는 **참고** 수준으로만 봅니다.")
    lines.append("")

    if account_total:
        a = account_total
        lines.append("## 2-0. 계좌 전체 (봇 통합 계좌)")
        lines.append("")
        src_tag = "HTTP API (`/api/paper/state`·`/api/paper/rounds`)" if a.get("source_kind") == "api" else "SQLite DB (읽기 전용)"
        lines.append(f"- 출처: `{a.get('source_label')}` ({src_tag})")
        if a.get("has_round"):
            lines.extend([
                f"- 계좌 현황: 시작 {fmt_won(a['start_cash'])} → 평가 **{fmt_won(a['equity'])}** "
                f"(현금 {fmt_won(a['cash'])} + 주식 {fmt_won(a['stock_value'])}, 손익 {fmt_won(a['pnl'])}, 수익률 {fmt_pct(a['return_pct'], signed=True)})",
                f"- 당일 요약: 주문 {a['orders_day']}/{DAILY_ORDER_CAP}건 (체결 {a['day_orders_filled']} · 미체결 {a['day_orders_open']} · 취소 {a['day_orders_cancelled']} · 거절 {a['day_orders_rejected']}) · "
                f"체결 {a['fills_day']}건 (매수 {a['day_fills_buy']} / 매도 {a['day_fills_sell']}) · 당일 실현손익 {fmt_won(a['day_realized_pnl'])}",
                f"- 누적 성과: 실현손익 {fmt_won(a['realized_pnl'])} · 최대 손실 폭(MDD) {fmt_pct(a['mdd_pct'])} · "
                f"수수료+세금 **{fmt_won(a['total_cost'])}** (거래대금 대비 {fmt_pct(a['cost_vs_notional'])}, 시작금 대비 {fmt_pct(a['cost_vs_start'])})",
            ])
            lines.extend(_render_positions_lines(a["positions"]))
        lines.append("")
        lines.append("### 계좌 전체 이상한 점")
        if a["anomalies"]:
            for an in a["anomalies"]:
                lines.append(f"- ⚠️ {an}")
        else:
            lines.append("- ✅ 특이 사항 없음")
        lines.append("")

    for idx, r in enumerate(results, 1):
        lines.append(f"## 2-{idx}. 전략 상세 — `{r['strategy']}`")
        lines.append("")
        lines.append(f"- 출처: `{r.get('source_label') or r.get('db_path') or '없음'}`")
        lines.append(f"- JSONL: `{r.get('jsonl_path') or '없음'}` (로그 요약: `{json.dumps(r.get('log_counts') or {}, ensure_ascii=False)}`)")

        if r.get("has_round"):
            cap_label = "배정 예산(1/3)" if r.get("is_sliced") else "시작 자금"
            lines.extend([
                f"- 자금 현황: {cap_label} {fmt_won(r['start_cash'])} → 평가 {fmt_won(r['equity'])} "
                f"(가상 현금 {fmt_won(r['cash'])} + 보유 평가 {fmt_won(r['stock_value'])}, 손익 {fmt_won(r['pnl'])}, 수익률 {fmt_pct(r['return_pct'], signed=True)})",
                f"- 성과 요약: 실현손익 {fmt_won(r['realized_pnl'])} · 최대 손실 폭(MDD) {fmt_pct(r['mdd_pct'])} · "
                f"평균 보유 {fmt_duration(r['avg_hold_sec'])} (청산 {r['closed_cnt']}건)",
                f"- 비용 비중: 수수료 {fmt_won(r['total_fee'])} + 세금 {fmt_won(r['total_tax'])} = **{fmt_won(r['total_cost'])}** "
                f"(거래대금 {fmt_won(r['total_notional'])} 대비 {fmt_pct(r['cost_vs_notional'])}, 배정금 대비 {fmt_pct(r['cost_vs_start'])}, "
                f"비용전 실현손익 대비 {fmt_pct(r['cost_vs_gross'])})",
            ])
            lines.extend(_render_positions_lines(r["positions"]))
            lines.extend(_render_realism_lines(r["realism"]))

        if r.get("dry_orders"):
            lines.append("")
            lines.append(f"### `--dry-run` 가상 주문 기록 ({len(r['dry_orders'])}건)")
            lines.append("| 시각 | 종목 | 구분 | 가격 | 수량 | 세션 | 이유 |")
            lines.append("|---|---|---|---:|---:|---|---|")
            for d in r["dry_orders"][-20:]:
                px_txt = f"{int(d['price']):,}원" if d.get("price") else "시장가"
                lines.append(
                    f"| {d.get('ts', '-')} | {d.get('name', '-')} ({d.get('code', '-')}) | "
                    f"{d.get('side', '-')}/{d.get('otype', '-')} | {px_txt} | {d.get('qty', 0):,} | "
                    f"{d.get('session', '-')} | {d.get('reason', '-')} |"
                )

        lines.append("")
        lines.append("### 오늘 이상한 점")
        if r["anomalies"]:
            for a in r["anomalies"]:
                lines.append(f"- ⚠️ {a}")
        else:
            lines.append("- ✅ 특이 사항 없음")
        lines.append("")

    if manual_result:
        m = manual_result
        src_tag = "HTTP API (`/api/paper/state`·`/api/paper/rounds`)" if m.get("source_kind") == "api" else "SQLite DB (읽기 전용)"
        lines.append("## 3. 수동 (내 모의투자 계좌)")
        lines.append("")
        lines.append(f"- 출처: `{m.get('source_label')}` ({src_tag})")
        if m.get("has_round"):
            rno = m["round"].get("no")
            rno_txt = f"{rno}회차 · " if rno else ""
            lines.extend([
                f"- 계좌 현황 ({rno_txt}시작 {fmt_won(m['start_cash'])}): 평가 **{fmt_won(m['equity'])}** "
                f"(현금 {fmt_won(m['cash'])} + 주식 {fmt_won(m['stock_value'])}, 총 손익 {fmt_won(m['pnl'])}, 수익률 {fmt_pct(m['return_pct'], signed=True)})",
                f"- 오늘 주문·체결·손익: 주문 **{m['orders_day']}건** "
                f"(체결 {m['day_orders_filled']} · 미체결 {m['day_orders_open']} · 취소 {m['day_orders_cancelled']} · 거절 {m['day_orders_rejected']}) · "
                f"체결 **{m['fills_day']}건** (매수 {m['day_fills_buy']} / 매도 {m['day_fills_sell']}, 거래대금 {fmt_won(m['day_notional'])}) · "
                f"오늘 실현손익 **{fmt_won(m['day_realized_pnl'])}** · 오늘 수수료+세금 {fmt_won(m['day_cost'])}",
                f"- 회차 누적 성과: 실현손익 {fmt_won(m['realized_pnl'])} · 최대 손실 폭(MDD) {fmt_pct(m['mdd_pct'])} · "
                f"평균 보유 {fmt_duration(m['avg_hold_sec'])} (청산 {m['closed_cnt']}건) · "
                f"누적 비용 **{fmt_won(m['total_cost'])}** (시작금 대비 {fmt_pct(m['cost_vs_start'])})",
            ])

            if m["day_orders_rows"]:
                lines.append("")
                lines.append(f"### 오늘 주문 내역 ({len(m['day_orders_rows'])}건)")
                lines.append("| 시각 | 종목 | 구분 | 가격 | 체결/주문 | 세션 | 상태 |")
                lines.append("|---|---|---|---:|---:|---|---|")
                st_ko = {"filled": "체결", "open": "미체결", "cancelled": "취소", "partial": "부분취소", "rejected": "거절"}
                for o in m["day_orders_rows"][-30:]:
                    side_ko = "매수" if o.get("side") == "buy" else "매도"
                    px_txt = f"{int(o['price']):,}원" if o.get("price") else "시장가"
                    status_txt = st_ko.get(o.get("status"), str(o.get("status") or "-"))
                    if o.get("reason"):
                        status_txt += f" ({o['reason']})"
                    lines.append(
                        f"| {ts_to_hms(o.get('ts'))} | {o.get('name') or o.get('code')} ({o.get('code')}) | "
                        f"{side_ko}({o.get('otype') or '-'}) | {px_txt} | {o.get('filled', 0)}/{o.get('qty', 0)} | "
                        f"{o.get('session') or '-'} | {status_txt} |"
                    )

            lines.extend(_render_positions_lines(m["positions"]))
            lines.extend(_render_realism_lines(m["realism"]))

        lines.append("")
        lines.append("### 오늘 이상한 점 (수동)")
        if m["anomalies"]:
            for a in m["anomalies"]:
                lines.append(f"- ⚠️ {a}")
        else:
            lines.append("- ✅ 특이 사항 없음")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def discover_strategies(db_dir: str, log_dir: str, day: str, explicit_dbs: dict[str, str], cli_strategies: str | None) -> list[str]:
    if cli_strategies:
        return [s.strip() for s in cli_strategies.split(",") if s.strip()]
    found = list(DEFAULT_STRATEGIES)
    for k in explicit_dbs:
        if k not in found:
            found.append(k)
    if os.path.isdir(db_dir):
        for fn in sorted(os.listdir(db_dir)):
            if fn.endswith(".sqlite") and not fn.endswith("_user.sqlite") and fn != "bot.sqlite":
                name = fn[:-7]
                if name not in found:
                    found.append(name)
    day_log_dir = os.path.join(log_dir, day)
    if os.path.isdir(day_log_dir):
        for fn in sorted(os.listdir(day_log_dir)):
            if fn.endswith(".jsonl"):
                name = fn[:-6]
                if name not in found:
                    found.append(name)
    return found


def main():
    parser = argparse.ArgumentParser(description="StockView 모의투자 실무 테스트 성적표 생성기")
    parser.add_argument("--date", default=datetime.now(KST).strftime("%Y-%m-%d"), help="기준 날짜 YYYY-MM-DD (기본 오늘)")
    parser.add_argument("--bot", default=None, help="한 계좌 봇 소스 (SQLite DB 경로 예: data/paperlab/bot.sqlite 또는 HTTP base URL)")
    parser.add_argument("--state-file", default=None, help="봇 상태 JSON 경로 (기본 <log-dir>/state.json)")
    parser.add_argument("--db-dir", default="data/paperlab", help="SQLite 디렉터리 (기본 data/paperlab)")
    parser.add_argument("--log-dir", default="logs/paperlab", help="JSONL·state.json 로그 디렉터리")
    parser.add_argument("--db", action="append", default=[], help="(하위 호환) 전략별 DB 직접 지정 (예: --db cond_next_open=/tmp/a.sqlite)")
    parser.add_argument("--strategies", default=None, help="포함할 전략 목록(쉼표 구분)")
    parser.add_argument("--bars-file", default=None, help="1분봉 대조 파일(.json.gz, 기본 data/cond_bars/<날짜>.json.gz)")
    parser.add_argument("--manual", default=None, help="수동 계좌 소스 (HTTP base URL 또는 SQLite DB 경로)")
    parser.add_argument("--manual-timeout", type=float, default=8.0, help="HTTP API 조회 타임아웃(초, 기본 8)")
    parser.add_argument("--out", default=None, help="출력 마크다운 경로 (기본 <log-dir>/report_<날짜>.md)")
    args = parser.parse_args()

    explicit_dbs: dict[str, str] = {}
    for item in args.db:
        if "=" in item:
            k, v = item.split("=", 1)
            explicit_dbs[k.strip()] = v.strip()

    state_file = args.state_file or os.path.join(args.log_dir, "state.json")
    default_bot_db = os.path.join(args.db_dir, "bot.sqlite")
    bars_path = args.bars_file or os.path.join(ROOT_DIR, "data", "cond_bars", f"{args.date}.json.gz")
    bars_by_code = load_bars_gz(bars_path)

    use_one_account = bool(args.bot) or (not explicit_dbs and (os.path.isfile(default_bot_db) or os.path.isfile(state_file)))
    account_total = None
    meta = None

    if use_one_account:
        bot_spec = args.bot or default_bot_db
        strategies = (
            [s.strip() for s in args.strategies.split(",") if s.strip()]
            if args.strategies
            else list(DEFAULT_STRATEGIES)
        )
        results, account_total, meta = analyze_one_account(
            bot_spec, strategies, args.date, args.log_dir, state_file, bars_by_code, timeout=args.manual_timeout
        )
    else:
        strategies = discover_strategies(args.db_dir, args.log_dir, args.date, explicit_dbs, args.strategies)
        results = []
        for strat in strategies:
            db_path = explicit_dbs.get(strat) or os.path.join(args.db_dir, f"{strat}.sqlite")
            jsonl_path = os.path.join(args.log_dir, args.date, f"{strat}.jsonl")
            results.append(analyze_strategy(strat, args.date, db_path, jsonl_path, bars_by_code))

    manual_result = analyze_manual(args.manual, args.date, bars_by_code, timeout=args.manual_timeout) if args.manual else None

    out_path = args.out or os.path.join(args.log_dir, f"report_{args.date}.md")
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    md = render_report(
        args.date,
        results,
        bars_path if bars_by_code else None,
        len(bars_by_code),
        account_total=account_total,
        manual_result=manual_result,
        meta=meta,
    )
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(md)
    extra_msg = (" + 계좌 전체" if account_total else "") + (" + 수동 계좌" if manual_result else "")
    print(f"성적표 생성 완료: {out_path} (전략 {len(results)}개{extra_msg})")


if __name__ == "__main__":
    main()
