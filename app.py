import base64
import gzip
import hashlib
import json
import logging
import os
import queue
import random
import re
import time
import sqlite3
import threading
import requests
from contextlib import closing
from datetime import date, datetime, timedelta
from flask import Flask, render_template, jsonify, request, send_from_directory, g
from flask_socketio import SocketIO, join_room
from apscheduler.schedulers.background import BackgroundScheduler

from cache import Cache
import data_fetcher as df
import kis
import paper
import condsearch as cs
from collections import deque

PE_EPS_FILE  = os.path.join(os.path.dirname(__file__), "data", "pe_eps_cache.json")

# AI 음성 브리핑 스위치 — 켜면 서버 시작 270초 뒤 + 24시간마다 Claude API·Google TTS 유료 호출.
# 다시 쓰려면 True로 바꾸고 서버 재시작. (2026-11-04 꺼둠)
VOICE_BRIEFING_ENABLED = False

KR_STOCKS_FILE = os.path.join(os.path.dirname(__file__), "data", "kr_stocks.json")

def _load_kr_base() -> list:
    try:
        if os.path.exists(KR_STOCKS_FILE):
            with open(KR_STOCKS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception as e:
        log.warning(f"kr_stocks.json 로드 실패: {e}")
    return []

KR_PER_FILE = os.path.join(os.path.dirname(__file__), "data", "kr_per_cache.json")

def _load_kr_per() -> dict:
    """{"updated_at": 유닉스초, "data": {code: {"pe", "eps"}}} — refresh_kr_per()가 1일 1회 갱신."""
    try:
        if os.path.exists(KR_PER_FILE):
            with open(KR_PER_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception as e:
        log.warning(f"kr_per_cache.json 로드 실패: {e}")
    return {}

def _apply_kr_per(rows: list) -> list:
    """kr_stocks.json의 옛 EPS 앵커(07-02 수집)를 kr_per_cache.json의 최신 값으로 교체.
    PER은 현재가/EPS로 재계산, 적자(EPS<=0)는 네이버 PER(0)을 그대로 쓴다."""
    per_map = (_load_kr_per().get("data") or {})
    if not per_map:
        return rows
    out = []
    for s in rows:
        v = per_map.get(s.get("code"))
        if v:
            s = dict(s)
            eps, price = v.get("eps") or 0, s.get("price") or 0
            s["eps"] = eps
            s["pe"]  = round(price / eps, 1) if eps > 0 and price > 0 else (v.get("pe") or 0)
        out.append(s)
    return out

def _load_pe_eps() -> dict:
    try:
        if os.path.exists(PE_EPS_FILE):
            with open(PE_EPS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception as e:
        log.warning(f"pe_eps_cache.json 로드 실패: {e}")
    return {}

def _save_pe_eps(data: dict):
    try:
        with open(PE_EPS_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except Exception as e:
        log.warning(f"PE/EPS 파일 저장 실패: {e}")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger(__name__)

app      = Flask(__name__)
def _socket_origins():
    """실시간 연결(Socket.IO)을 받아 줄 화면 주소 (11-29). 외부 주소(Cloudflare)로 열면 다른 사이트가 내 로그인으로
    몰래 연결하지 못하게 목록만 허용한다. 목록은 git 제외 api/allowed-origins.txt(한 줄에 하나, 예: https://내도메인) —
    공개 저장소라 도메인을 코드에 쓰지 않는다. 파일이 없으면 예전처럼 전부 허용(작업 PC·시험 서버)."""
    path = os.environ.get("STOCKVIEW_ORIGINS_FILE") or os.path.join(os.path.dirname(__file__), "api", "allowed-origins.txt")
    try:
        with open(path, encoding="utf-8") as f:
            listed = [l.strip().rstrip("/") for l in f if l.strip().startswith("http")]
    except OSError:
        return "*"
    port = os.environ.get("PORT", "5001")
    return listed + [f"http://127.0.0.1:{port}", f"http://localhost:{port}"]


socketio = SocketIO(app, cors_allowed_origins=_socket_origins(), async_mode="threading", logger=False, engineio_logger=False)


# ── 누가 로그인했나 (11-29, 가족·지인 함께 쓰기) ──────────────────────────────────
# 바깥 주소는 Cloudflare Access가 로그인을 받고, 요청마다 서명된 로그인 증명(Cf-Access-Jwt-Assertion, RS256)을 붙인다.
# 서버는 그 서명을 Cloudflare 공개키로 검증해 이메일을 얻는다(헤더 흉내 불가). 관리자 이메일이면 'owner', 아니면 손님(uid=이메일).
# Cloudflare를 거치지 않은 요청(집 안 Tailscale 주소·127.0.0.1)은 내 기기뿐이라 관리자로 본다.
# Cloudflare를 거쳤는데(Cf-Ray) 증명이 없거나 틀리면 거절 — 새 주소를 로그인 문 없이 터널에 붙이는 실수가 있어도 열리지 않게.
# 설정은 git 제외 api/access-config.json {team, aud: [로그인 문 태그], owners: [이메일]} — scripts/cf_setup.py가 만든다.
ACCESS_CONFIG = os.environ.get("STOCKVIEW_ACCESS_CONFIG") or os.path.join(os.path.dirname(__file__), "api", "access-config.json")
_acc = {"cfg": None, "cfg_at": 0.0, "keys": {}, "keys_at": 0.0}
_acc_lock = threading.Lock()


def _b64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _access_cfg() -> dict | None:
    if time.time() - _acc["cfg_at"] > 60:
        try:
            with open(ACCESS_CONFIG, encoding="utf-8") as f:
                _acc["cfg"] = json.load(f)
        except (OSError, ValueError):
            _acc["cfg"] = None
        _acc["cfg_at"] = time.time()
    return _acc["cfg"]


def _access_key(kid: str):
    """Cloudflare 공개키(kid별). 1시간 기억, 모르는 kid면 다시 받음(키 교체 대비). 시험용으로 설정에 jwks를 직접 넣을 수 있다."""
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicNumbers
    cfg = _access_cfg() or {}
    with _acc_lock:
        if kid in _acc["keys"] and time.time() - _acc["keys_at"] < 3600:
            return _acc["keys"][kid]
        jwks = cfg.get("jwks")
        if not jwks:
            try:
                jwks = requests.get(cfg["team"].rstrip("/") + "/cdn-cgi/access/certs", timeout=8).json()
            except Exception as e:
                log.warning(f"Cloudflare 공개키 못 받음: {e}")
                return _acc["keys"].get(kid)
        keys = {}
        for k in jwks.get("keys", []):
            if k.get("kty") == "RSA":
                n = int.from_bytes(_b64u(k["n"]), "big"); e = int.from_bytes(_b64u(k["e"]), "big")
                keys[k.get("kid")] = RSAPublicNumbers(e, n).public_key()
        _acc["keys"], _acc["keys_at"] = keys, time.time()
        return keys.get(kid)


def _access_claims(tok: str) -> dict | None:
    """서명·만료·발급처·로그인 문(aud)을 검사한 증명 내용. 하나라도 틀리면 None."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    cfg = _access_cfg()
    if not cfg or not tok or tok.count(".") != 2:
        return None
    try:
        h64, p64, s64 = tok.split(".")
        head, claims = json.loads(_b64u(h64)), json.loads(_b64u(p64))
        if head.get("alg") != "RS256":
            return None
        key = _access_key(head.get("kid"))
        if key is None:
            return None
        key.verify(_b64u(s64), f"{h64}.{p64}".encode(), padding.PKCS1v15(), hashes.SHA256())
    except Exception:
        return None
    now = time.time()
    aud = claims.get("aud") or []
    aud = [aud] if isinstance(aud, str) else aud
    if claims.get("exp", 0) < now - 30 or claims.get("nbf", 0) > now + 30:
        return None
    if claims.get("iss", "").rstrip("/") != cfg.get("team", "").rstrip("/") or not set(aud) & set(cfg.get("aud") or []):
        return None
    return claims if claims.get("email") else None


def current_user() -> dict:
    """{uid, email, owner, via} — uid는 내 데이터 칸 이름('owner' 또는 손님 이메일). 거절이면 uid None."""
    if "sv_user" in g:
        return g.sv_user
    tok = request.headers.get("Cf-Access-Jwt-Assertion")
    if not tok and not request.headers.get("Cf-Ray"):
        u = {"uid": "owner", "email": None, "owner": True, "via": "local"}
    else:
        c = _access_claims(tok)
        if not c:
            u = {"uid": None, "email": None, "owner": False, "via": "cloudflare"}
        else:
            email = c["email"].strip().lower()
            owner = email in {o.lower() for o in (_access_cfg() or {}).get("owners", [])}
            u = {"uid": "owner" if owner else email, "email": email, "owner": owner, "via": "cloudflare",
                 # 로그인 한 번마다 바뀌는 값(identity_nonce)의 짧은 해시 — 팀 로그인으로 조용히 다시 들어오면 그대로,
                 # 비밀번호로 새로 로그인하면 바뀐다(11-29 실험). 🚪 로그아웃이 제대로 끝났는지 화면이 확인하는 데 쓴다.
                 "sess": hashlib.sha256(str(c.get("identity_nonce", "")).encode()).hexdigest()[:12]}
    g.sv_user = u
    return u


@app.before_request
def _access_gate():
    """Cloudflare를 거친 요청은 검증된 로그인 증명이 있어야만 (없으면 403). 관리자 전용 주소는 손님 거절."""
    if request.path.startswith("/share/"):
        return None                     # 가족 방 공유 링크(12-13) — 서명·기간을 share_page가 직접 확인, 리포트 한 편만
    u = current_user()
    if u["uid"] is None:
        return jsonify({"error": "로그인 증명이 없거나 올바르지 않음"}), 403
    if not u["owner"] and request.path.startswith(_OWNER_ONLY):
        return jsonify({"error": "관리자 전용"}), 403


_OWNER_ONLY = ("/api/paper/", "/api/kis-status", "/api/cond-analysis/", "/api/sys-disk", "/api/daily-report-push", "/api/daily-report-raw", "/api/analysis-push", "/api/analysis-archive", "/api/daily-report-share/")          # 손님 금지 — 모의투자(12-03 뒤 사람별 계좌로 바꿀 때 뺀다)
_owner_sids: set = set()                # 관리자 화면의 실시간 연결 — 모의투자 체결·계좌 알림은 여기로만


@socketio.on("connect")
def _on_connect(*_a):
    u = current_user()
    if u["uid"] is None:
        return False                    # 증명 없는 실시간 연결 거절
    if u["owner"]:
        join_room("owner")
        _owner_sids.add(request.sid)


@app.route("/api/me")
def me_api():
    """지금 로그인한 사람 — 화면이 이메일 표시·관리자 전용 메뉴 숨김에 쓴다."""
    u = current_user()
    return jsonify({"email": u["email"], "owner": u["owner"], "via": u["via"], "sess": u.get("sess")})
cache    = Cache()

# ── 응답 압축(gzip) ───────────────────────────────────────────────────────────
# 5,000건짜리 JSON 목록 등을 70~85% 줄여 전송한다. 환경변수 DISABLE_GZIP=1 이면 끈다.
# - 대상: JSON/HTML/JS/CSS/SVG/텍스트 (오디오 등 이미 압축된 파일은 제외)
# - Socket.IO 경로, HEAD 요청, 오류/304/206 응답, 1KB 미만 응답은 건드리지 않는다
# - 무료 서버(0.1 vCPU)에서 같은 큰 응답을 매번 다시 압축하지 않도록 결과를 캐시한다
_GZIP_TYPES   = {"application/json", "text/html", "text/css", "application/javascript",
                 "text/javascript", "image/svg+xml", "text/plain"}
_GZIP_MIN     = 1024
_GZIP_LEVEL   = 5
_GZIP_CACHE_MAX = 24
_gzip_cache: "dict[str, bytes]" = {}
_gzip_lock = threading.Lock()


def _gzip_bytes(data: bytes) -> bytes:
    key = hashlib.md5(data).hexdigest()
    with _gzip_lock:
        hit = _gzip_cache.get(key)
    if hit is not None:
        return hit
    gz = gzip.compress(data, compresslevel=_GZIP_LEVEL, mtime=0)
    with _gzip_lock:
        if len(_gzip_cache) >= _GZIP_CACHE_MAX:
            _gzip_cache.pop(next(iter(_gzip_cache)))      # 가장 오래된 항목부터 제거
        _gzip_cache[key] = gz
    return gz


@app.after_request
def _compress_response(resp):
    try:
        if os.environ.get("DISABLE_GZIP") == "1":
            return resp
        if request.method == "HEAD" or request.path.startswith("/socket.io"):
            return resp
        if resp.status_code != 200 or "Content-Encoding" in resp.headers:
            return resp
        if resp.mimetype not in _GZIP_TYPES:
            return resp
        resp.headers.add("Vary", "Accept-Encoding")
        if "gzip" not in request.headers.get("Accept-Encoding", "").lower():
            return resp
        if resp.direct_passthrough:                       # 정적 파일(send_file) 응답
            resp.direct_passthrough = False
        data = resp.get_data()
        if len(data) < _GZIP_MIN:
            return resp
        gz = _gzip_bytes(data)
        if len(gz) >= len(data):
            return resp
        resp.set_data(gz)
        resp.headers["Content-Encoding"] = "gzip"
        resp.headers["Content-Length"] = str(len(gz))
        etag = resp.headers.get("ETag")
        if etag and not etag.startswith("W/"):
            resp.headers["ETag"] = "W/" + etag            # 압축본은 약한 ETag로 표시
    except Exception as e:                                # 압축 실패가 응답 실패로 번지지 않게
        log.debug(f"gzip 건너뜀: {e}")
    return resp

# APScheduler 스레드에서 직접 emit하면 WebSocket 전송이 불안정하므로
# 전용 큐 + start_background_task 워커를 통해 emit한다
_emit_queue: queue.Queue = queue.Queue()

def _emit_worker():
    while True:
        event, data = _emit_queue.get()
        try:
            if str(event).startswith("paper_"):          # 모의투자 체결·계좌는 관리자 화면에만 (11-29 손님 받기)
                socketio.emit(event, data, to="owner")
            else:
                socketio.emit(event, data)
        except Exception as e:
            log.debug(f"emit 오류 ({event}): {e}")

# ── 백그라운드 갱신 함수 ─────────────────────────────────────────────────────

def _apply_market_caps(stocks: list[dict]) -> list[dict]:
    """캐시된 시가총액을 종목 목록에 반영"""
    market_caps: dict = cache.get("market_caps") or {}
    if not market_caps:
        return stocks
    return [{**s, "market_cap": market_caps.get(s["ticker"], s.get("market_cap"))} for s in stocks]


_us_list_retry = [0.0, 0.0]   # [Nasdaq 다시 시도한 시각, 네이버 목록 받은 시각]


def _us_list_from_naver() -> list:
    """12-19: Nasdaq 대신 네이버 미국 보통주 5,000개. S&P 500 종목은 위키 GICS 섹터·업종으로 덮는다
    (네이버 업종 코드는 로이터 기준이라 구글·메타 = 기술, 버크셔 = 필수소비재처럼 다름)."""
    rows = df.fetch_us_list_naver()
    if not rows:
        return []
    sp = df.fetch_sp500_list() or []
    gics = {df._norm_us_ticker(x["ticker"]): x for x in sp if x.get("sector")}
    out = []
    root = {}   # 같은 회사의 다른 주식(BRK/A ↔ BRK/B)도 같은 섹터 — 12-19 BRK/A가 필수소비재로 나옴
    for t, x in gics.items():
        root.setdefault(t.split("/")[0], x)
    for r in rows:
        g = gics.get(r["ticker"]) or root.get(r["ticker"].split("/")[0])
        out.append({**r, "sector": g["sector"], "industry": g.get("industry") or g["sector"]} if g else r)
    if sp:
        cache.set("sp500_tickers", {x["ticker"] for x in sp}, ttl=86400)
    return out


def _set_us_base(rows: list):
    cache.set("stocks_base", rows, ttl=3600)
    cache.set("stocks",      _apply_us_quotes(rows), ttl=300)
    cache.set("market_caps", {s["ticker"]: s["market_cap"] for s in rows if s.get("market_cap")}, ttl=3600)
    _emit_queue.put(("stocks_update", {"count": len(rows)}))


def refresh_stocks():
    """
    종목 가격 갱신.
    - Nasdaq 경로: Nasdaq API 재호출로 최신 가격·시총 일괄 갱신
    - S&P500 폴백 경로: Yahoo Finance 병렬 조회
    갱신 완료 시 WebSocket으로 클라이언트에 Push.
    """
    base = cache.get("stocks_base") or STOCKS
    # 12-19: 시작 때 Nasdaq 목록을 못 받아 S&P 500(503개)·예시 목록으로 채웠으면 예전엔 다시 시도하지 않아
    #   미국 종목이 503개로 굳고 상승·하락(1,000개 이상만 셈)이 멈췄음(개발 12-15~, 집 서버 12-18~).
    #   → 적은 목록이면 10분에 한 번 Nasdaq을 다시 시도한다.
    retry = len(base) < 1000 and time.time() - _us_list_retry[0] >= 600
    if retry:
        _us_list_retry[0] = time.time()
    # 네이버 목록으로 버티는 중이면 Nasdaq(실패 때 20초 대기)은 30분에 한 번만, 네이버 목록은 하루에 한 번 새로 (QA58 U3)
    if len(base) >= 1000 and base[0].get("list_src") == "naver" and time.time() - _us_list_retry[0] < 1800:
        if time.time() - _us_list_retry[1] >= 86400:
            naver = _us_list_from_naver()
            if naver:
                _us_list_retry[1] = time.time()
                _set_us_base(naver)
                return
        _set_us_base(base)
        return
    if len(base) >= 1000 and base[0].get("list_src") == "naver":
        _us_list_retry[0] = time.time()
    if len(base) >= 1000 or retry:
        nasdaq = df.fetch_nasdaq_stocks(min_market_cap_b=0.0)
        if retry and nasdaq:
            log.info(f"미국 종목 목록 다시 받기 성공: {len(base)}개 → {len(nasdaq)}개")
            threading.Thread(target=_load_sp500_tickers_background, daemon=True).start()
        if nasdaq:
            _set_us_base(nasdaq)
            return
        # Nasdaq 실패: 큰 목록이 있으면 그대로 두고 가격만 네이버 시세로 (예전엔 5,000개를 야후로 하나씩 — 무거움)
        if len(base) >= 1000:
            _set_us_base(base)
            return
        naver = _us_list_from_naver()
        if naver:
            log.info(f"미국 종목 목록: Nasdaq 실패 → 네이버 {len(naver)}개 (전 {len(base)}개)")
            _us_list_retry[1] = time.time()
            _set_us_base(naver)
            return
    updated = df.refresh_prices_parallel(base)
    if updated:
        cache.set("stocks", _apply_market_caps(updated), ttl=300)
        _emit_queue.put(("stocks_update", {"count": len(updated)}))


# ── 미국 종목 실시간 시세 (네이버) ────────────────────────────────────────────
# Nasdaq 스크리너 API는 장중에도 전일 종가를 돌려줘(11-06: 앱 AAPL +5.31% = 전일, 실제 -1.27%)
# 가격·등락률·거래량·시총을 네이버 미국 시장 전체 목록으로 1분마다 덮어쓴다. 섹터·업종 등은 Nasdaq 그대로.
_US_QUOTE_FIELDS = ("price", "change", "change_pct", "volume", "value", "session", "session_open", "session_at")   # value = 실제 거래대금 누적(달러, 11-23)
_EXT_MIN_GAP = 110   # 시간외(프리·애프터)에는 전체 목록을 2분에 한 번만 (정규장은 1분)


def _apply_us_quotes(rows: list) -> list:
    """시가총액은 Nasdaq 값(회사 전체 기준)을 가격 변동 비율만큼만 조정 — 네이버 값은 주식 종류별이라
    BRK/B·GOOGL처럼 종류가 여럿인 회사가 작게 나옴(BRK/B $1,277B → $814B)."""
    quotes = cache.get("us_quotes") or {}
    if not quotes:
        return rows
    out = []
    for s in rows:
        q = quotes.get(df._norm_us_ticker(s.get("ticker", "")))
        if q:
            new = {k: q[k] for k in _US_QUOTE_FIELDS if q.get(k) is not None}
            old_p, cap = s.get("price"), s.get("market_cap")
            if cap and old_p and q.get("price"):
                new["market_cap"] = round(cap * q["price"] / old_p, 3)
            s = {**s, **new}
        out.append(s)
    return out


def _us_market_window() -> bool:
    """미국 정규장 앞뒤 여유 포함 (뉴욕 평일 09:25~16:20). 그 밖에는 값이 안 바뀌니 요청하지 않는다."""
    from zoneinfo import ZoneInfo
    ny = datetime.now(ZoneInfo("America/New_York"))
    hm = ny.hour * 60 + ny.minute
    return ny.weekday() < 5 and 9 * 60 + 25 <= hm <= 16 * 60 + 20


def _us_quote_window() -> bool:
    """현재가 갱신 시간 = 프리마켓~애프터마켓 (뉴욕 평일 04:00~20:05, 11-20). 정규장은 _us_market_window."""
    from zoneinfo import ZoneInfo
    ny = datetime.now(ZoneInfo("America/New_York"))
    hm = ny.hour * 60 + ny.minute
    return ny.weekday() < 5 and 4 * 60 <= hm <= 20 * 60 + 5


_us_quotes_ts = 0.0


def refresh_us_quotes(force: bool = False):
    """미국 전 종목 시세 갱신 — 정규장 1분, 프리·애프터 2분 (시간외 가격이 현재가). force=True면 장 밖에도 한 번
    (서버 시작 시 최신 값 반영)."""
    global _us_quotes_ts
    try:
        if not force:
            if not _us_quote_window():
                return
            if not _us_market_window() and time.time() - _us_quotes_ts < _EXT_MIN_GAP:
                return
        _us_quotes_ts = time.time()
        quotes = df.fetch_us_quotes_naver()
        if len(quotes) < 3000:   # 대량 실패(차단·개편) 시 이전 값 유지
            log.warning(f"refresh_us_quotes: {len(quotes)}종목만 수신 — 반영 안 함")
            return
        cache.set("us_quotes", quotes, ttl=6 * 3600)
        rows = cache.get("stocks")
        if rows:
            cache.set("stocks", _apply_us_quotes(rows), ttl=300)
            _emit_queue.put(("stocks_update", {"count": len(rows)}))
    except Exception as e:
        log.error(f"refresh_us_quotes 실패: {e}")


# ── 국내 종목 실시간 시세 (네이버) ────────────────────────────────────────────
_KR_QUOTE_FIELDS = ("price", "change", "change_pct", "volume", "value", "market_cap", "kind",
                    "session", "session_open", "session_at")
_kr_quotes_ts = 0.0     # 마지막 네이버 국내 시세 수신 시각
_kr_yahoo_last = 0.0    # 마지막 Yahoo 국내 갱신 시작 시각
_KR_TTL_OFF = 2400      # 장 밖 kr_stocks 유효 시간(초) — 5분마다 다시 올리므로 넉넉히
_KR_TTL_ON = 420        # 장 시간 kr_stocks 유효 시간 — 5분 주기보다 길게(20:05 장이 끝나는 순간 1분 비던 틈, 12-03)


def _apply_kr_quotes(rows: list) -> list:
    quotes = cache.get("kr_quotes") or {}
    if not quotes:
        return rows
    out = []
    for s in rows:
        q = quotes.get(s.get("code"))
        if q:
            s = {**s, **{k: q[k] for k in _KR_QUOTE_FIELDS if q.get(k) is not None}}
            eps = s.get("eps") or 0
            if eps > 0:   # PER = 현재가 ÷ EPS (EPS가 앵커, .claude/rules/kr.md)
                s["pe"] = round(s["price"] / eps, 1)
        # 52주 최고·최저는 야후에서 하루 한 번 → 오늘 새로 넘어선 가격이면 현재가로 맞춤 (12-03: 30종목이 현재가 > 52주 최고,
        # 네이버에 없는 ETN 11개는 야후 값끼리도 어긋남)
        p = s.get("price") or 0
        if p and (s.get("week52_high") or 0) and p > s["week52_high"]:
            s = {**s, "week52_high": p}
        if p and (s.get("week52_low") or 0) and p < s["week52_low"]:
            s = {**s, "week52_low": p}
        out.append(s)
    return out


def _kr_market_window() -> bool:
    """국내 정규장 앞뒤 여유 포함 (평일 08:55~15:45 KST)."""
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo("Asia/Seoul"))
    hm = now.hour * 60 + now.minute
    return now.weekday() < 5 and 8 * 60 + 55 <= hm <= 15 * 60 + 45


def _kr_quote_window() -> bool:
    """현재가 갱신 시간 = 넥스트레이드 프리~애프터 (평일 07:55~20:05 KST, 11-20). 정규장은 _kr_market_window."""
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo("Asia/Seoul"))
    hm = now.hour * 60 + now.minute
    return now.weekday() < 5 and 7 * 60 + 55 <= hm <= 20 * 60 + 5


def refresh_kr_quotes(force: bool = False):
    """국내 전 종목 시세 갱신 — 정규장 1분, 넥스트레이드 프리·애프터 2분 (시간외 가격이 현재가).
    force=True면 장 밖에도 한 번 (서버 시작 시 최신 값 반영)."""
    global _kr_quotes_ts
    try:
        if not force:
            if not _kr_quote_window():
                return
            if not _kr_market_window() and time.time() - _kr_quotes_ts < _EXT_MIN_GAP:
                return
        quotes = df.fetch_kr_quotes_naver()
        if len(quotes) < 2500:   # 대량 실패 시 이전 값 유지
            log.warning(f"refresh_kr_quotes: {len(quotes)}종목만 수신 — 반영 안 함")
            return
        cache.set("kr_quotes", quotes, ttl=6 * 3600)
        _kr_quotes_ts = time.time()
        rows = cache.get("kr_stocks")
        if rows:
            cache.set("kr_stocks", _apply_kr_quotes(rows), ttl=_KR_TTL_ON if _kr_quote_window() else _KR_TTL_OFF)
            _emit_queue.put(("kr_stocks_update", {"count": len(rows)}))
    except Exception as e:
        log.error(f"refresh_kr_quotes 실패: {e}")


# ── 화면 종목 실시간 시세 (10초) ───────────────────────────────────────────────
# 브라우저가 지금 보는 종목(관심종목·포트폴리오·차트)을 rt_subscribe로 알려주면, 10초마다 네이버 실시간 시세로
# 그 종목만 서버 캐시에 반영하고 rt_quotes로 보낸다(전체 목록 1.6MB를 다시 받지 않게). 지수도 같은 주기로 rt_indices.
# 여러 명이 봐도 서버가 한 번만 받아 나눠준다. 장 밖에는 요청하지 않는다.
RT_INTERVAL = 10
_rt_subs: dict[str, set] = {}
_rt_lock = threading.Lock()


@socketio.on("rt_subscribe")
def _on_rt_subscribe(data):
    tickers = {str(t).upper()[:20] for t in ((data or {}).get("tickers") or [])[:300] if t}
    with _rt_lock:
        _rt_subs[request.sid] = tickers


@socketio.on("disconnect")
def _on_rt_disconnect(*_args):
    with _rt_lock:
        _rt_subs.pop(request.sid, None)
    _owner_sids.discard(request.sid)


def _rt_patch_rows(key: str, quotes: dict, is_kr: bool):
    rows = cache.get(key)
    if not rows:
        return
    out, hit = [], False
    for s in rows:
        q = quotes.get(s.get("ticker"))
        if q:
            hit = True
            new = dict(q)
            if is_kr:
                eps = s.get("eps") or 0
                if eps > 0:
                    new["pe"] = round(q["price"] / eps, 1)
            elif s.get("market_cap") and s.get("price"):
                new["market_cap"] = round(s["market_cap"] * q["price"] / s["price"], 3)
            s = {**s, **new}
        out.append(s)
    if hit:
        cache.set(key, out, ttl=300)


def _rt_tick():
    with _rt_lock:
        tickers = set().union(*_rt_subs.values()) if _rt_subs else set()
    us_open, kr_open = _us_market_window(), _kr_market_window()
    us_live, kr_live = _us_quote_window(), _kr_quote_window()   # 종목 현재가는 프리·애프터까지 (지수는 정규장만)
    quotes_kr, quotes_us = {}, {}
    if kr_live:
        kr = [t for t in tickers if t.endswith((".KS", ".KQ"))]
        if kr:
            quotes_kr = df.fetch_rt_kr(kr)
    if us_live:
        uq = cache.get("us_quotes") or {}
        pairs = {}
        for t in tickers:
            if t.endswith((".KS", ".KQ")) or t.startswith("^") or "=" in t:
                continue
            q = uq.get(df._norm_us_ticker(t))
            if q and q.get("reuters"):
                pairs[q["reuters"]] = t
        if pairs:
            quotes_us = df.fetch_rt_us(pairs)
    if quotes_kr:
        _rt_patch_rows("kr_stocks", quotes_kr, is_kr=True)
    if quotes_us:
        _rt_patch_rows("stocks", quotes_us, is_kr=False)
    if quotes_kr or quotes_us:
        _emit_queue.put(("rt_quotes", {"quotes": {**quotes_us, **quotes_kr}}))

    idx_patch = {}
    if kr_open:
        idx_patch.update(df.fetch_kr_indices_naver())
    if us_open:
        idx_patch.update(df.fetch_us_indices_naver())
    idx = cache.get("indices")
    if idx_patch and idx:
        idx = [{**x, **idx_patch[x.get("name")]} if x.get("name") in idx_patch else x for x in idx]
        cache.set("indices", idx, ttl=90)
        _emit_queue.put(("rt_indices", {"indices": idx}))


def _rt_loop():
    while True:
        socketio.sleep(RT_INTERVAL)
        try:
            _rt_tick()
        except Exception as e:
            log.warning(f"실시간 시세 갱신 실패: {e}")


def refresh_kr_stocks(force: bool = False):
    """국내주식 가격 갱신 (Yahoo Finance). kr_stocks.json 기반.

    시총 큰 종목부터 chunk 단위로 갱신하고 chunk마다 캐시에 즉시 반영한다.
    이전 주기에 갱신된 행(updated_at 있음)은 이어서 쓰므로, 다음 주기 도중에 파일의 옛 값으로 되돌아가지 않는다.

    야후는 하루 한 번만 (12-03): 가격·등락·거래량·시총은 네이버(refresh_kr_quotes)가 1분마다 4,297종목을 덮어쓰고,
    야후에서만 오는 것은 52주 최고·최저와 네이버 목록에 없는 21종목(리츠·ETN 등)뿐이라 30분마다 4,300건을 받을 이유가 없었음.
    → 서버를 켤 때 · 평일 20:30(force) · 장 시간에 네이버가 3분 넘게 끊겼을 때(5분마다, 대신 쓰는 값)만 받는다.
    나머지 5분 주기는 요청 없이 지금 값을 다시 올려 캐시를 신선하게 둔다(감시 Uptime Kuma가 거짓 알림을 내지 않게).
    """
    global _kr_yahoo_last
    window = _kr_quote_window()
    ttl = _KR_TTL_ON if window else _KR_TTL_OFF
    naver_down = window and time.time() - _kr_quotes_ts >= 180
    if not (force or _kr_yahoo_last == 0 or naver_down):
        rows = cache.get("kr_stocks")
        if rows:
            cache.set("kr_stocks", _apply_kr_quotes(rows), ttl=ttl)
        return
    _kr_yahoo_last = time.time()
    base = _load_kr_base()
    if not base:
        return
    prev = {s.get("ticker"): s for s in (cache.get("kr_stocks") or []) if s.get("updated_at")}
    if prev:
        base = [prev.get(s.get("ticker"), s) for s in base]
    base = _apply_kr_per(base)

    def _publish(rows):
        cache.set("kr_stocks", _apply_kr_quotes(rows), ttl=ttl)

    updated = df.fetch_kr_prices(base, on_progress=_publish)
    if updated:
        cache.set("kr_stocks", _apply_kr_quotes(updated), ttl=ttl)
        _emit_queue.put(("kr_stocks_update", {"count": len(updated)}))
        log.info(f"국내주식 가격 갱신: {len(updated)}개")


def refresh_kr_per(force: bool = False):
    """국내주식 PER/EPS 1일 1회 재수집 (네이버) → data/kr_per_cache.json.
    서버 재시작마다 3,900여 건을 다시 요청하지 않도록 20시간 이내 캐시면 건너뛴다."""
    try:
        saved = _load_kr_per()
        if not force and time.time() - (saved.get("updated_at") or 0) < 20 * 3600:
            return
        codes = [s["code"] for s in _load_kr_base() if s.get("code")]
        if not codes:
            return
        new_data = df.fetch_kr_per_eps(codes)
        if len(new_data) < len(codes) * 0.5:   # 대량 실패(차단 등) 시 기존 캐시를 덮어쓰지 않음
            log.warning(f"refresh_kr_per: {len(new_data)}/{len(codes)}개만 성공 — 저장 안 함")
            return
        merged = dict(saved.get("data") or {})
        merged.update(new_data)
        with open(KR_PER_FILE, "w", encoding="utf-8") as f:
            json.dump({"updated_at": int(time.time()), "data": merged}, f)
        rows = cache.get("kr_stocks")
        if rows:
            cache.set("kr_stocks", _apply_kr_per(rows), ttl=_KR_TTL_ON if _kr_quote_window() else _KR_TTL_OFF)
        log.info(f"국내주식 PER/EPS 갱신: {len(new_data)}개")
    except Exception as e:
        log.error(f"refresh_kr_per 실패: {e}")


def refresh_us_names_ko(force: bool = False):
    """미국 종목 한글명 주 1회 재수집 (네이버 해외주식 목록) → data/us_names_ko.json.
    6일 이내 캐시면 건너뛴다. 받은 뒤 지금 캐시의 종목 행에도 바로 반영한다."""
    try:
        saved = df.load_us_names_ko()
        if not force and time.time() - (saved.get("updated_at") or 0) < 6 * 86400:
            return
        names = df.fetch_us_names_ko_naver()
        if len(names) < 3000:   # 대량 실패(차단·개편) 시 기존 파일을 덮어쓰지 않음
            log.warning(f"refresh_us_names_ko: 한글명 {len(names)}개만 수집 — 저장 안 함")
            return
        with open(df.US_NAMES_KO_FILE, "w", encoding="utf-8") as f:
            json.dump({"updated_at": int(time.time()), "data": names}, f, ensure_ascii=False)
        df.set_us_names_ko(names)
        for key in ("stocks_base", "stocks"):
            rows = cache.get(key)
            if rows:
                ttl = 3600 if key == "stocks_base" else 300
                cache.set(key, [{**s, "name_ko": df.name_ko(s["ticker"]) or s.get("name_ko", "")} for s in rows], ttl=ttl)
        log.info(f"미국 종목 한글명 갱신: {len(names)}개")
    except Exception as e:
        log.error(f"refresh_us_names_ko 실패: {e}")


def refresh_pe_eps():
    """Yahoo Finance 종목 페이지 HTML 파싱으로 PE/EPS 수집 (1일 1회).
    이미 있는 종목은 건너뛰고 누락 종목부터 시총 상위 순으로 처리.
    결과는 파일에 저장해 서버 재시작 후에도 유지.
    """
    try:
        stocks = cache.get("stocks") or []
        if len(stocks) < 100:   # 종목 로드 미완료 시 스킵
            log.warning(f"refresh_pe_eps 스킵: stocks {len(stocks)}개 (아직 로드 중)")
            return
        sorted_stocks = sorted(stocks, key=lambda x: x.get("market_cap", 0), reverse=True)
        all_tickers = [s["ticker"] for s in sorted_stocks]

        existing = _load_pe_eps()
        missing  = [t for t in all_tickers if t not in existing]
        refresh  = [t for t in all_tickers if t in existing]
        ordered  = (missing + refresh)[:200]   # 누락 먼저, 기존 갱신은 뒤에

        new_data = df.fetch_pe_eps_yahoo(ordered)
        if new_data:
            existing.update(new_data)
            _save_pe_eps(existing)
            cache.set("pe_eps", existing, ttl=86400)
            log.info(f"PE/EPS 갱신: {len(new_data)}개 신규 / 누적 {len(existing)}개")
    except Exception as e:
        log.error(f"refresh_pe_eps 실패: {e}")


def refresh_extra_fields():
    """PE/EPS/52W 데이터 갱신 (6시간마다). stocks 캐시가 채워진 후 실행."""
    try:
        stocks = cache.get("stocks") or []
        if not stocks:
            return
        tickers = [s["ticker"] for s in stocks]
        extras  = df.fetch_extra_fields(tickers)
        if extras:
            cache.set("extra_fields", extras, ttl=6 * 3600)
            log.info(f"extra_fields 갱신: {len(extras)}개")
    except Exception as e:
        log.error(f"refresh_extra_fields 실패: {e}")


def refresh_market_caps():
    """시가총액 수집 (Yahoo Finance HTML, 6시간마다)"""
    base = cache.get("stocks_base") or STOCKS
    tickers = [s["ticker"] for s in base]
    market_caps = df.fetch_all_market_caps(tickers)
    if market_caps:
        cache.set("market_caps", market_caps, ttl=21600)  # 6시간
        # 현재 stocks 캐시에도 즉시 반영
        stocks = cache.get("stocks")
        if stocks:
            cache.set("stocks", _apply_market_caps(stocks), ttl=300)


# ── 뉴스 기록 쌓기 (11-24) ──────────────────────────────────────────────────
# 뉴스는 10분마다 메모리에서 통째로 바뀌어 지난 기사가 사라졌다 → 받은 기사를 SQLite 한 파일에 계속 쌓는다.
# 제목·한글 제목·출처·시장·분야·시각·감성·링크만(본문은 저작권 문제로 저장 안 함). 종목 뉴스는 news_tk로 종목과 묶는다.
# 날짜별 지난 뉴스(뉴스 탭 날짜 고르기)·종목별 30일 뉴스가 읽는다. 작업 PC는 집 서버 기록을 받아 보여 준다.
NEWS_ARCHIVE_DB = os.path.join(os.path.dirname(__file__), "data", "news_archive.sqlite")
_na_lock = threading.Lock()


def _na_db():
    con = sqlite3.connect(NEWS_ARCHIVE_DB, timeout=10)
    con.execute("CREATE TABLE IF NOT EXISTS news (url TEXT PRIMARY KEY, title TEXT, title_ko TEXT, source TEXT, market TEXT,"
                " category TEXT, ts INTEGER, day TEXT, sentiment TEXT)")
    con.execute("CREATE INDEX IF NOT EXISTS news_day ON news(day, ts)")
    con.execute("CREATE TABLE IF NOT EXISTS news_tk (tk TEXT, url TEXT, PRIMARY KEY (tk, url)) WITHOUT ROWID")
    # 증권사 텔레그램 리서치 (11-24) — 글 하나 = (채널, 글 번호)
    con.execute("CREATE TABLE IF NOT EXISTS tg_posts (ch TEXT, msg INTEGER, ts INTEGER, day TEXT, broker TEXT, title TEXT,"
                " text TEXT, links TEXT, analyst TEXT, opinion TEXT, target REAL, cur TEXT, single INTEGER, PRIMARY KEY (ch, msg))")
    con.execute("CREATE INDEX IF NOT EXISTS tg_posts_ts ON tg_posts(ts)")
    con.execute("CREATE TABLE IF NOT EXISTS tg_tk (tk TEXT, ch TEXT, msg INTEGER, PRIMARY KEY (tk, ch, msg)) WITHOUT ROWID")
    # 리포트 목록 (11-24) — 네이버 리서치(src naver: company·industry·market·economy)·한경 컨센서스(src hk: company·industry)
    con.execute("CREATE TABLE IF NOT EXISTS reports (src TEXT, rid INTEGER, cat TEXT, ts INTEGER, day TEXT, broker TEXT, tk TEXT,"
                " name TEXT, title TEXT, summary TEXT, opinion TEXT, target REAL, cur TEXT, chg TEXT, analyst TEXT, url TEXT, pdf TEXT,"
                " PRIMARY KEY (src, rid))")
    con.execute("CREATE INDEX IF NOT EXISTS reports_day ON reports(day)")
    con.execute("CREATE INDEX IF NOT EXISTS reports_tk ON reports(tk, day)")
    # 실적·공시 이벤트 기록 (11-25) — 나중에 '이벤트 뒤 사면 이겼나' 검증(C2·D)에 쓴다. data = JSON(숫자·반응)
    con.execute("CREATE TABLE IF NOT EXISTS events (kind TEXT, tk TEXT, day TEXT, data TEXT, PRIMARY KEY (kind, tk, day)) WITHOUT ROWID")
    # 국내 공시 (DART, 11-25) — 투자 판단용으로 분류된 것만. data = JSON(잠정실적 숫자 등)
    con.execute("CREATE TABLE IF NOT EXISTS dart (rcept_no TEXT PRIMARY KEY, day TEXT, tk TEXT, corp TEXT, title TEXT, kind TEXT,"
                " tone TEXT, data TEXT)")
    con.execute("CREATE INDEX IF NOT EXISTS dart_tk ON dart(tk, day)")
    con.execute("CREATE INDEX IF NOT EXISTS dart_day ON dart(day)")
    return con


def _archive_news(items: list, tk: str | None = None):
    """기사 목록을 기록에 더한다(이미 있는 링크는 그대로). tk를 주면 그 종목에 묶고, 기사 자체 ticker도 묶는다."""
    from zoneinfo import ZoneInfo
    kst = ZoneInfo("Asia/Seoul")
    rows, tks = [], []
    for n in items or []:
        url, title = n.get("url"), (n.get("title") or "").strip()
        if not url or not title or url.startswith("#"):
            continue
        ts = int(n.get("timestamp") or time.time())
        ko = n.get("title_ko") or (df.news_title_ko(title) if df.news_needs_tr(title) else None)
        rows.append((url, title, ko, n.get("source") or "", n.get("market") or ("KR" if tk and isinstance(tk, str) and tk.endswith((".KS", ".KQ")) else "US"),
                     n.get("category") or "", ts, datetime.fromtimestamp(ts, kst).strftime("%Y-%m-%d"), n.get("sentiment") or ""))
        for t in {tk, n.get("ticker")} - {None, ""}:
            if not (tk and t == tk and n.get("rel") == 0):   # 관련도 낮은 종목 기사는 종목에 묶지 않음
                tks.append((t, url))
    if not rows:
        return
    try:
        with _na_lock, closing(_na_db()) as con:
            con.executemany("INSERT OR IGNORE INTO news VALUES (?,?,?,?,?,?,?,?,?)", rows)
            con.executemany("INSERT OR IGNORE INTO news_tk VALUES (?,?)", tks)
            con.commit()
    except sqlite3.Error as e:
        log.warning(f"뉴스 기록 저장 실패: {e}")


def _archive_fill_ko(titles: list[str]):
    """번역이 끝난 제목의 한글 제목을 기록에도 채운다 (번역 파일은 14일 뒤 지워지므로)."""
    pairs = [(ko, t) for t in dict.fromkeys(titles) if df.news_needs_tr(t) and (ko := df.news_title_ko(t))]
    if not pairs or not os.path.exists(NEWS_ARCHIVE_DB):
        return
    try:
        with _na_lock, closing(_na_db()) as con:
            con.executemany("UPDATE news SET title_ko=? WHERE title=? AND (title_ko IS NULL OR title_ko != ?)", [(k, t, k) for k, t in pairs])
            con.commit()
    except sqlite3.Error as e:
        log.warning(f"뉴스 기록 한글 제목 채우기 실패: {e}")


def _archive_rows(sql: str, args: tuple) -> list[dict]:
    if not os.path.exists(NEWS_ARCHIVE_DB):
        return []
    with _na_lock, closing(_na_db()) as con:
        cur = con.execute(sql, args)
        cols = [c[0] for c in cur.description]
        out = [dict(zip(cols, r)) for r in cur.fetchall()]
    for n in out:
        n["timestamp"] = n.pop("ts")
        # 지금 번역(용어 사전으로 다시 번역된 것 포함)이 있으면 그것, 없으면 기록된 번역 — 둘 다 기사 제목체로 (11-26)
        ko = (df.news_title_ko(n["title"]) if df.news_needs_tr(n.get("title", "")) else None) or n.get("title_ko")
        if ko:
            n["title_ko"] = df.ko_headline(ko)
        else:
            n.pop("title_ko", None)
    return out


# ── 증권사 텔레그램 리서치 수집 (11-24) ───────────────────────────────────────
# 증권사 공식 리서치 채널 공개 미리보기(최근 약 20개 글)를 평일 07~22시 15분마다(그 밖엔 1시간마다) 읽어 새 글만 쌓는다.
# 글마다 종목·투자의견·목표주가를 뽑아(df.tg_extract) 종목과 묶는다. 점검: scripts/tg_extract_check.py
_tg_last = 0.0


def _tg_maps():
    kr = [s for s in (cache.get("kr_stocks") or []) if s.get("code")]
    us = cache.get("stocks") or []
    return ({s["code"]: s["ticker"] for s in kr}, {s["ticker"] for s in us if s.get("ticker")},
            {s["name"]: s["ticker"] for s in kr if s.get("name") and (s.get("kind") or "stock") == "stock"},
            {s["name_ko"]: s["ticker"] for s in us if s.get("name_ko") and not s.get("non_common")})


def refresh_broker_research(force: bool = False):
    global _tg_last
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo("Asia/Seoul"))
    busy = now.weekday() < 5 and 7 <= now.hour < 22
    if not force and not busy and time.time() - _tg_last < 55 * 60:
        return
    kr_codes, us_set, kr_names, us_names = _tg_maps()
    if len(kr_codes) < 1000 or len(us_set) < 1000:   # 종목 목록이 아직 없으면 종목을 못 묶으니 다음에
        return
    _tg_last = time.time()
    kst = ZoneInfo("Asia/Seoul")
    new = 0
    for ch, broker in df.TELEGRAM_RESEARCH:
        posts = df.fetch_tg_channel(ch)
        if not posts:
            continue
        rows, tks = [], []
        for p in posts:
            e = df.tg_extract(p["text"], kr_codes, us_set, kr_names, us_names)
            rows.append((ch, p["msg"], p["ts"], datetime.fromtimestamp(p["ts"], kst).strftime("%Y-%m-%d"), broker, e["title"],
                         p["text"], json.dumps(p["links"], ensure_ascii=False), e["analyst"], e["opinion"],
                         e["target"], e["cur"], int(e["single"])))
            tks += [(t, ch, p["msg"]) for t in e["codes"] + e["us"]]
        try:
            with _na_lock, closing(_na_db()) as con:
                before = con.total_changes
                con.executemany("INSERT OR IGNORE INTO tg_posts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                new += con.total_changes - before
                con.executemany("INSERT OR IGNORE INTO tg_tk VALUES (?,?,?)", tks)
                con.commit()
        except sqlite3.Error as e:
            log.warning(f"증권사 리서치 저장 실패 ({ch}): {e}")
        time.sleep(0.5)
    if new:
        log.info(f"증권사 텔레그램 리서치: 새 글 {new}건")


# ── 리포트 목록 수집 (11-24) — 네이버 리서치 4종 + 한경 컨센서스, 평일 07~22시 30분마다(그 밖 3시간) ──────────
_rp_last = 0.0


def refresh_report_lists(force: bool = False):
    global _rp_last
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo("Asia/Seoul"))
    busy = now.weekday() < 5 and 7 <= now.hour < 22
    if not force and time.time() - _rp_last < (25 * 60 if busy else 170 * 60):
        return
    kr = [x for x in (cache.get("kr_stocks") or []) if x.get("code")]
    if len(kr) < 1000:
        return
    _rp_last = time.time()
    code2tk = {x["code"]: x["ticker"] for x in kr}
    ts = int(time.time())
    try:
        with _na_lock, closing(_na_db()) as con:
            have = {(a, b) for a, b in con.execute("SELECT src, rid FROM reports WHERE day >= ?",
                                                      ((now - timedelta(days=10)).strftime("%Y-%m-%d"),))}
    except sqlite3.Error:
        have = set()
    rows = []
    details = 0
    for cat in df.NAVER_RESEARCH_CATS:
        for x in df.fetch_naver_research(cat, 100):
            if ("naver", x["rid"]) in have:
                continue
            det = {}
            if cat in ("company", "industry") and details < 40:   # 새 리포트만 상세(요약 본문·PDF·목표가) 한 번씩
                det = df.fetch_naver_research_detail(cat, x["rid"]); details += 1
                time.sleep(0.2)
            text = det.get("text") or ""
            rows.append(("naver", x["rid"], cat, ts, x["date"], x["broker"], code2tk.get(x["code"], ""), x["name"], x["title"],
                         text[:1500], det.get("opinion"), det.get("target"), det.get("cur"), df.report_change(text),
                         "", x["url"], det.get("pdf", "")))
    sd, ed = (now - timedelta(days=3)).strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d")
    for rt, cat in (("CO", "company"), ("IN", "industry")):
        for x in df.fetch_hankyung_reports(sd, ed, rt):
            if ("hk", x["rid"]) in have:
                continue
            rows.append(("hk", x["rid"], cat, ts, x["date"], x["broker"], code2tk.get(x["code"], ""), x["name"], x["title"],
                         x["summary"], x["opinion"], x["target"], "KRW" if x["target"] else None, df.report_change(x["title"] + " " + x["summary"]),
                         x["analyst"], x["pdf"], x["pdf"]))
    try:
        with _na_lock, closing(_na_db()) as con:
            if rows:
                con.executemany("INSERT OR IGNORE INTO reports VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                con.commit()
            # 상세를 아직 못 받은 최근 네이버 종목·산업 리포트를 이어서 (한 번에 40건 한도라 남은 것)
            todo = con.execute("SELECT cat, rid FROM reports WHERE src='naver' AND cat IN ('company','industry') AND (summary IS NULL OR summary='')"
                               " AND day >= ? ORDER BY day DESC LIMIT ?", ((now - timedelta(days=5)).strftime("%Y-%m-%d"), max(0, 40 - details))).fetchall()
        upd = []
        for cat, rid in todo:
            det = df.fetch_naver_research_detail(cat, rid)
            time.sleep(0.2)
            text = det.get("text") or ""
            if text:
                upd.append((text[:1500], det.get("opinion"), det.get("target"), det.get("cur"), df.report_change(text), det.get("pdf", ""), rid))
        if upd:
            with _na_lock, closing(_na_db()) as con:
                con.executemany("UPDATE reports SET summary=?, opinion=?, target=?, cur=?, chg=?, pdf=? WHERE src='naver' AND rid=?", upd)
                con.commit()
        if rows or upd:
            log.info(f"리포트 목록: 새 {len(rows)}건 · 상세 {details + len(upd)}건")
    except sqlite3.Error as e:
        log.warning(f"리포트 목록 저장 실패: {e}")


def _names_map() -> dict:
    names = {s["ticker"]: s.get("name") for s in (cache.get("kr_stocks") or [])}
    names.update({s["ticker"]: s.get("name_ko") or s.get("name") for s in (cache.get("stocks") or [])})
    return names


def _feed_rows(days: int, tk: str | None = None, src: str = "", cat: str = "", q: str = "", day: str = "", limit: int = 600) -> list[dict]:
    """텔레그램·네이버·한경을 한 형식으로 [{src, cat, title, broker, bkey, timestamp, day, stocks, opinion, target, cur, chg,
    analyst, url, pdf, text, single}] (최신 먼저). day를 주면 그날(한국 날짜)만."""
    out = []
    since = int(time.time()) - days * 86400
    since_day = datetime.fromtimestamp(since).strftime("%Y-%m-%d")
    if src in ("", "tg") and cat in ("", "company", "industry"):
        where, args = ("WHERE p.day = ?", [day]) if day else ("WHERE p.ts >= ?", [since])
        if tk:
            where = "JOIN tg_tk k ON k.ch = p.ch AND k.msg = p.msg " + where + " AND k.tk = ?"; args.append(tk)
        if q:
            where += " AND (p.text LIKE ? OR p.title LIKE ?)"; args += [f"%{q}%", f"%{q}%"]
        for p in _tg_rows(where, tuple(args), limit):
            c = "company" if p["stocks"] else "industry"
            if cat and c != cat:
                continue
            out.append({"src": "tg", "cat": c, "title": p["title"], "broker": p["broker"], "timestamp": p["timestamp"],
                        "stocks": p["stocks"], "opinion": p["opinion"] if p["single"] else None, "target": p["target"], "cur": p["cur"],
                        "chg": df.report_change(p["text"]) if p["single"] else None, "analyst": p["analyst"], "url": p["url"],
                        "pdf": (p["links"] or [""])[0], "text": p["text"][:600], "single": p["single"]})
    if src in ("", "naver", "hk") and os.path.exists(NEWS_ARCHIVE_DB):
        where, args = (["day = ?"], [day]) if day else (["day >= ?"], [since_day])
        if src:
            where.append("src = ?"); args.append(src)
        if cat:
            where.append("cat = ?"); args.append(cat)
        if tk:
            where.append("tk = ?"); args.append(tk)
        if q:
            where.append("(title LIKE ? OR summary LIKE ? OR name LIKE ?)"); args += [f"%{q}%"] * 3
        with _na_lock, closing(_na_db()) as con:
            cur = con.execute("SELECT * FROM reports WHERE " + " AND ".join(where) + f" ORDER BY day DESC, ts DESC LIMIT {int(limit)}", args)
            cols = [c[0] for c in cur.description]
            rr = [dict(zip(cols, r)) for r in cur.fetchall()]
        names = _names_map()
        for r in rr:
            from zoneinfo import ZoneInfo
            d0 = int(datetime.strptime(r["day"], "%Y-%m-%d").replace(tzinfo=ZoneInfo("Asia/Seoul")).timestamp()) if r["day"] else r["ts"]
            out.append({"src": r["src"], "cat": r["cat"], "title": r["title"], "broker": r["broker"],
                        "timestamp": min(r["ts"], d0 + 86399) if r["day"] else r["ts"],
                        "stocks": [{"ticker": r["tk"], "name": names.get(r["tk"]) or r["name"]}] if r["tk"] else [],
                        "opinion": r["opinion"], "target": r["target"], "cur": r["cur"], "chg": r["chg"], "analyst": r["analyst"],
                        "url": r["url"], "pdf": r["pdf"], "text": (r["summary"] or "")[:600], "single": bool(r["tk"])})
    for x in out:
        x["bkey"] = df.broker_key(x["broker"])
    out.sort(key=lambda x: -x["timestamp"])
    return out[:limit]


def _tg_rows(where: str, args: tuple, limit: int = 400) -> list[dict]:
    if not os.path.exists(NEWS_ARCHIVE_DB):
        return []
    with _na_lock, closing(_na_db()) as con:
        cur = con.execute(f"SELECT p.ch, p.msg, p.ts, p.broker, p.title, p.text, p.links, p.analyst, p.opinion, p.target, p.cur,"
                          f" p.single, (SELECT group_concat(tk) FROM tg_tk t WHERE t.ch = p.ch AND t.msg = p.msg) AS tks"
                          f" FROM tg_posts p {where} ORDER BY p.ts DESC LIMIT {int(limit)}", args)
        cols = [c[0] for c in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    names = {s["ticker"]: s.get("name") for s in (cache.get("kr_stocks") or [])}
    names.update({s["ticker"]: s.get("name_ko") or s.get("name") for s in (cache.get("stocks") or [])})
    for r in rows:
        r["timestamp"] = r.pop("ts")
        r["url"] = f"https://t.me/{r['ch']}/{r['msg']}"
        r["links"] = json.loads(r["links"] or "[]")
        r["stocks"] = [{"ticker": t, "name": names.get(t) or t} for t in (r.pop("tks") or "").split(",") if t]
        r["single"] = bool(r["single"])
        r["text"] = (r["text"] or "")[:1500]
    return rows


def refresh_news():
    log.info("뉴스 갱신 시작...")
    try:
        news_data = df.fetch_news()
        if news_data:
            cache.set("news", news_data, ttl=600)
            _archive_news(news_data)
            log.info(f"뉴스 갱신 완료: {len(news_data)}건")
            _emit_queue.put(("news_update", {"count": len(news_data)}))
    except Exception as e:
        log.warning(f"뉴스 갱신 실패: {e}")
    refresh_news_translations()


def refresh_kr_market_news():
    """국내 경제/증시 RSS 뉴스 갱신 -- 10분 캐시 (해외 뉴스와 동일 주기)"""
    log.info("국내 뉴스 갱신 시작...")
    try:
        kr_news_data = df.fetch_kr_market_news()
        if kr_news_data:
            cache.set("kr_market_news", kr_news_data, ttl=600)
            _archive_news(kr_news_data)
            log.info(f"국내 뉴스 갱신 완료: {len(kr_news_data)}건")
    except Exception as e:
        log.warning(f"국내 뉴스 갱신 실패: {e}")


# 11-22: AlphaVantage 뉴스(NEWS_SENTIMENT)는 11-04부터 프리미엄 전용이라 수집 중단 → Finnhub 시총 상위 종목 뉴스로 대체
def refresh_finnhub_company_news():
    """Finnhub 시총 상위 15종목 뉴스 — 30분마다 (종목당 1요청, 무료 분당 60회 안)"""
    try:
        stocks = cache.get("stocks") or []
        top = [s["ticker"] for s in sorted(stocks, key=lambda s: s.get("market_cap") or 0, reverse=True)
               if s.get("market_cap")][:15]
        if not top:
            top = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "AVGO", "BRK-B", "JPM"]
        data = df.fetch_finnhub_top_company_news(top, names={s["ticker"]: s.get("name") for s in stocks})
        if data:
            cache.set("finnhub_company_news", data, ttl=3600)
            _archive_news(data)
    except Exception as e:
        log.warning(f"Finnhub 종목 뉴스 갱신 실패: {e}")
    refresh_news_translations()


def refresh_news_translations():
    """영어 뉴스 제목 한글 번역 — 뉴스 갱신 직후 백그라운드로. 새로 번역됐으면 화면에 알린다."""
    try:
        titles = [n["title"] for key in ("news", "finnhub_news", "finnhub_company_news", "reports")   # 리포트도 (11-28)
                  for n in (cache.get(key) or []) if n.get("title")]
        if df.translate_news_titles(titles):
            _emit_queue.put(("news_update", {"translated": True}))
            _archive_fill_ko(titles)
    except Exception as e:
        log.warning(f"뉴스 번역 실패: {e}")


def sweep_news_translations():
    """번역 빠진 제목 다시 번역 — 집 서버만, 5분마다 (11-28).
    번역이 이미 돌고 있으면 translate_news_titles가 건너뛰어, 그때 받은 기사는 다음 갱신(10~30분)까지 영어로 남았다.
    번역할 게 없으면 저장된 번역 사전만 보고 끝나므로 번역 글자 수는 늘지 않는다."""
    if not df.NEWS_TR_ENABLED:
        return
    # 12-18: 화면 뉴스(news)를 먼저, 종목별 뉴스(stock)는 하루 몫의 절반 안에서 — data_fetcher 하루 몫 설명
    groups = (("news", ["news", "finnhub_news", "finnhub_company_news", "reports"]),
              ("stock", [k for k in cache.keys("stock_news_") if not k.startswith("stock_news_home_")]))
    for src, keys in groups:
        titles = [n["title"] for k in keys for n in (cache.get(k) or []) if isinstance(n, dict) and n.get("title")]
        todo = [t for t in dict.fromkeys(titles) if df.news_needs_tr(t) and not df.news_title_ko(t)]
        if not todo:
            continue
        try:
            n = df.translate_news_titles(todo, src=src)
            if n:
                log.info(f"번역 빠진 제목 다시 번역({src}): {n}/{len(todo)}건")
                _archive_fill_ko(todo)
                _emit_queue.put(("news_update", {"translated": True}))
        except Exception as e:
            log.warning(f"번역 빠진 제목 다시 번역 실패({src}): {e}")


def refresh_finnhub_news():
    """Finnhub 일반 뉴스 갱신 — 10분 캐시"""
    log.info("Finnhub 뉴스 갱신 시작...")
    try:
        fh_data = df.fetch_finnhub_news()
        if fh_data:
            cache.set("finnhub_news", fh_data, ttl=600)
            _archive_news(fh_data)
            log.info(f"Finnhub 뉴스 갱신 완료: {len(fh_data)}건")
    except Exception as e:
        log.warning(f"Finnhub 뉴스 갱신 실패: {e}")
    refresh_news_translations()


def refresh_reports():
    log.info("리포트 갱신 시작...")
    try:
        data = df.fetch_reports()
        if data:
            cache.set("reports", data, ttl=900)
            log.info(f"리포트 갱신 완료: {len(data)}건")
    except Exception as e:
        log.warning(f"리포트 갱신 실패: {e}")
    refresh_news_translations()          # 리포트 영어 제목도 한글로 (11-28 — 전엔 뉴스만 번역해 리포트는 영문 그대로)


def refresh_earnings():
    """이번 주 + 다음 주 어닝스 캘린더 수집 (1시간 캐시)."""
    try:
        today = date.today()
        # 이번 주 월~금
        mon = today - timedelta(days=today.weekday())
        this_week = [mon + timedelta(days=i) for i in range(5)]
        # 다음 주 월~금
        next_mon = mon + timedelta(weeks=1)
        next_week = [next_mon + timedelta(days=i) for i in range(5)]

        all_items: list[dict] = []
        for d in this_week + next_week:
            items = df.fetch_earnings_calendar(d.strftime("%Y-%m-%d"))
            all_items.extend(items)

        cache.set("earnings", all_items, ttl=3600)
        log.info(f"어닝스 캘린더 갱신: {len(all_items)}건")
        # 11-25: 발표가 끝난 큰 종목(시총 $10B↑, 60개까지)에 주가 반응 — 일봉을 받아야 해서 뒤에서 계산해 다시 저장
        all_items = _earn_tab_reactions(all_items)
        cache.set("earnings", all_items, ttl=3600)
    except Exception as e:
        log.warning(f"refresh_earnings 실패: {e}")


def refresh_indices():
    log.info("지수 갱신 시작...")
    try:
        idx = df.fetch_indices()
        if idx:
            kr_idx = df.fetch_kr_indices_naver()   # 코스피·코스닥은 네이버 실시간 값으로 (Yahoo 등락률 오류)
            if kr_idx:
                idx = [{**x, **kr_idx[x.get("name")]} if x.get("name") in kr_idx else x for x in idx]
            # ttl을 갱신 주기(30초)보다 길게 — 같으면 만료~재수집 사이 1~2초 동안 /api/indices가
            # 더미 INDICES(달러/원 1,350 등)를 돌려줘 티커 테이프·포트폴리오 환율이 순간 틀렸음
            cache.set("indices", idx, ttl=90)
            log.info(f"지수 갱신 완료: {len(idx)}개")
            _emit_queue.put(("indices_update", {"count": len(idx)}))
            log.info("indices_update 큐 등록")
    except Exception as e:
        log.warning(f"지수 갱신 실패: {e}")


def refresh_fear_greed():
    """CNN Fear & Greed Index 갱신 — 30분마다."""
    data = df.fetch_fear_greed()
    if data:
        cache.set("fear_greed", data, ttl=1800)
        log.info(f"Fear & Greed 갱신: {data['score']} ({data['rating']})")


# ── 시장 전체 거래량·거래대금 매일 저장 (11-18) ────────────────────────────
# 거래대금 과거치는 무료 출처가 없어(네이버 지수 거래대금은 오늘 값만) 서버가 매일 한 줄씩 쌓는다.
# data/market_flow.json = {"KOSPI": {날짜: {volume, amount}}, "KOSDAQ": {...}, "US": {날짜: {volume, amount, count}}}
MARKET_FLOW_FILE = os.path.join(os.path.dirname(__file__), "data", "market_flow.json")
_market_flow_lock = threading.Lock()


def _load_market_flow() -> dict:
    try:
        with open(MARKET_FLOW_FILE, encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_market_flow_row(market: str, day: str, row: dict) -> None:
    with _market_flow_lock:
        d = _load_market_flow()
        d.setdefault(market, {})[day] = row
        tmp = MARKET_FLOW_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, MARKET_FLOW_FILE)


# 미국: 네이버 누적 거래량·거래대금은 정규장 시작(09:30) 때 0부터 다시 세고 애프터마켓까지 계속 더해진다
# (11-20: 16:20 110.6억주 → 19:30 123.8억주). 프리마켓은 들어가지 않는다 — 11-23 09:29 기록이 전 거래일 하루 전체 값
# (125.8억주)이라 정규장(16:01 − 09:29)이 마이너스가 됐음. → 뉴욕 16:01(정규장 = 그 시각 누적)·20:05(애프터 = 차이)만 기록.
# 행 = {"s1601": {volume, amount, count}, "s2005": {...}} (11-23엔 쓰지 않는 s0929도 있음) — 11-19·20은 예전 한 번 저장(구분 전).
_US_SNAPS = (("s1601", 16 * 60 + 1), ("s2005", 20 * 60 + 5))


def record_us_market_flow(slot: str | None = None):
    """미국 시장 누적 거래량·실제 거래대금 기록. slot 지정(스케줄러) 또는 None(서버 시작 때 — 기록 시각 10분 안이면).
    이미 기록한 칸은 덮어쓰지 않는다. 휴장일(그날 체결 없음)은 건너뛴다."""
    from zoneinfo import ZoneInfo
    ny = datetime.now(ZoneInfo("America/New_York"))
    hm = ny.hour * 60 + ny.minute
    if ny.weekday() >= 5:
        return
    if slot is None:
        slot = next((k for k, t in _US_SNAPS if t <= hm <= t + 10), None)
        if slot is None:
            return
    day = ny.strftime("%Y-%m-%d")
    row = dict((_load_market_flow().get("US") or {}).get(day) or {})
    if slot in row:
        return
    stocks = cache.get("stocks") or []
    if len(stocks) < 1000:   # 서버 시작 직후 예시 데이터
        return
    quotes = df.fetch_us_quotes_naver()   # 기록 시각의 값이 필요해 새로 받는다(약 70요청·20초, 하루 세 번)
    a = quotes.get("AAPL") or {}
    if str(a.get("traded_at") or "")[:10] != day:      # 오늘 체결이 없으면 휴장
        log.info(f"시장 거래 기록 US {day} {slot}: 오늘 체결 없음(휴장) — 건너뜀")
        return
    r = df.us_market_flow(stocks, quotes, day)   # 오늘 체결 없는 종목(전날 누적이 남음)은 뺌
    if not r["volume"]:
        return
    row[slot] = r
    _save_market_flow_row("US", day, row)
    _save_us_stock_snaps(day, slot, stocks, quotes)
    log.info(f"시장 거래 기록 US {day} {slot}: 누적 거래량 {r['volume']:,}주 · 거래대금 ${r['amount'] / 1e9:.1f}B ({r['count']}종목)")


# 미국 종목별 누적 거래량·실제 거래대금 (11-23) — 시장 합계와 같은 시각(09:29·16:01·20:05)에 종목마다 저장해
# 차이로 프리·정규장·애프터를 나눈다. 종목 약 5,000개 × 하루 3번이라 JSON 대신 SQLite(표준 라이브러리) 한 파일.
US_STOCK_FLOW_DB = os.path.join(os.path.dirname(__file__), "data", "us_stock_flow.sqlite")
_usf_lock = threading.Lock()


def _usf_db():
    con = sqlite3.connect(US_STOCK_FLOW_DB, timeout=10)
    con.execute("CREATE TABLE IF NOT EXISTS snap (tk TEXT, day TEXT, slot TEXT, volume INTEGER, amount REAL,"
                " PRIMARY KEY (tk, day, slot)) WITHOUT ROWID")
    # FINRA 일별 공매도 거래량 (11-25) — 종목별 공매도 비율의 20일 평균 대비를 보려고 매일 쌓는다
    con.execute("CREATE TABLE IF NOT EXISTS short_daily (tk TEXT, day TEXT, short INTEGER, total INTEGER, PRIMARY KEY (tk, day)) WITHOUT ROWID")
    return con


def _save_us_stock_snaps(day: str, slot: str, stocks: list, quotes: dict):
    rows = []
    for s in stocks:
        q = quotes.get(df._norm_us_ticker(s.get("ticker", "")))
        if q and q.get("volume") and str(q.get("traded_at") or "")[:10] == day:   # 오늘 체결이 있는 종목만
            rows.append((s["ticker"], day, slot, int(q["volume"]), float(q.get("value") or 0)))
    try:
        with _usf_lock, closing(_usf_db()) as con:
            con.executemany("INSERT OR IGNORE INTO snap VALUES (?,?,?,?,?)", rows)
            con.commit()
        log.info(f"종목별 거래 기록 US {day} {slot}: {len(rows):,}종목")
    except sqlite3.Error as e:
        log.warning(f"종목별 거래 기록 실패: {e}")


def _us_stock_flow_local(ticker: str, since: str) -> dict:
    """{날짜: 정규장 volume·amount + 프리·애프터} — _us_flow_split과 같은 방식."""
    if not os.path.exists(US_STOCK_FLOW_DB):
        return {}
    try:
        with _usf_lock, closing(_usf_db()) as con:
            cur = con.execute("SELECT day, slot, volume, amount FROM snap WHERE tk=? AND day>=?", (ticker, since))
            days: dict = {}
            for day, slot, vol, amt in cur:
                days.setdefault(day, {})[slot] = {"volume": vol, "amount": amt}
    except sqlite3.Error as e:
        log.warning(f"종목별 거래 기록 읽기 실패: {e}")
        return {}
    return {d: _us_flow_split(v) for d, v in days.items()}


def _us_flow_split(row: dict) -> dict:
    """US 하루 기록 → 정규장(volume·amount)·애프터. 예전 한 번 저장 행은 mixed(구분 전).
    정규장 = 16:01 누적 그대로 (네이버 누적엔 프리마켓이 안 들어감 — 11-23 확인, s0929는 전 거래일 값이라 쓰지 않음)."""
    if "volume" in row and "s1601" not in row:
        return {"volume": row.get("volume"), "amount": row.get("amount"), "mixed": True}
    s1, s2 = row.get("s1601") or {}, row.get("s2005") or {}
    out = {"volume": None, "amount": None}
    if s1:
        out["volume"], out["amount"] = s1["volume"], s1["amount"]
    if s1 and s2:
        out["after_volume"] = max(0, s2["volume"] - s1["volume"])
        out["after_amount"] = max(0, s2["amount"] - s1["amount"])
    return out


def refresh_dynamic_indices():
    """Nasdaq100·Dow30(Wikipedia) + Russell2000(IWM CSV) 구성종목 갱신 — 주 1회."""
    log.info("지수 구성종목 동적 갱신 시작 (Nasdaq100·Dow30·Russell2000)...")

    n100 = df.fetch_nasdaq100_list()
    if n100:
        cache.set("nasdaq100_tickers", n100, ttl=7 * 86400)
        log.info(f"Nasdaq100 갱신 완료: {len(n100)}개")
    else:
        log.warning("Nasdaq100 갱신 실패 — 기존 캐시/정적 폴백 유지")

    d30 = df.fetch_dow30_list()
    if d30:
        cache.set("dow30_tickers", d30, ttl=7 * 86400)
        log.info(f"Dow30 갱신 완료: {len(d30)}개")
    else:
        log.warning("Dow30 갱신 실패 — 기존 캐시/정적 폴백 유지")

    r2000 = df.fetch_russell2000_iwm()
    if r2000:
        cache.set("russell2000_tickers", r2000, ttl=7 * 86400)
        log.info(f"Russell2000 갱신 완료: {len(r2000)}개")
    else:
        log.warning("Russell2000 IWM 실패 — 시총 근사값 폴백 유지")


def refresh_daily_signals():
    """매수/매도 신호 추천 갱신 — 1일 1회. US/KR 각 시총 상위 500개 대상 (chart.js와 동일 신호 로직)."""
    us_stocks = cache.get("stocks") or []
    kr_stocks = cache.get("kr_stocks") or []
    if len(us_stocks) < 100 or len(kr_stocks) < 100:
        log.warning("refresh_daily_signals 스킵: 종목 데이터 아직 로드 중")
        return
    try:
        result = df.build_daily_recommendations(us_stocks, kr_stocks, top_n=500)
        cache.set("daily_signals", result, ttl=90000)
        vs = result["volume_surges"]
        cp = result["candle_patterns"]
        log.info(
            f"일일 신호 추천 갱신 완료: "
            f"US 매수 {len(result['us']['buy'])}/매도 {len(result['us']['sell'])}, "
            f"KR 매수 {len(result['kr']['buy'])}/매도 {len(result['kr']['sell'])}, "
            f"거래량 급증 US {len(vs['us'])}/KR {len(vs['kr'])}, "
            f"캔들패턴 US {len(cp['us']['bullish'])+len(cp['us']['bearish'])}/"
            f"KR {len(cp['kr']['bullish'])+len(cp['kr']['bearish'])}"
        )
    except Exception as e:
        log.error(f"refresh_daily_signals 실패: {e}")


# ── 🎯 조건검색기 (11-26) ── 사용자 조건검색식 프리셋을 장중 5분마다(시가급등예상은 08:30~09:00 2분마다). condsearch.py
# 환경변수 STOCKVIEW_COND=1인 서버(집 서버)만 검색한다 — 네이버·KIS 요청이 서버 수만큼 늘지 않게. 나머지는 집 서버 결과를 받아 보여줌
_COND_ON = os.environ.get("STOCKVIEW_COND", "").strip() == "1"
# 시험 서버 가벼운 모드(STOCKVIEW_PAPER_ONLY=1): 국내 시세·모의투자 루프만 실행 (5001·집 서버 미사용)
_PAPER_ONLY = os.environ.get("STOCKVIEW_PAPER_ONLY", "").strip() == "1"
def _cond_names() -> dict:
    return {r.get("code") or df.kr_code(r.get("ticker")): r.get("name") for r in (cache.get("kr_stocks") or [])}


def refresh_cond_daily():
    """조건검색용 일봉·전일 분봉 — 평일 아침 한 번 (오늘 저장 파일이 있으면 그것을 씀)."""
    if paper.now_kst().weekday() >= 5 or not _pp_open_day():
        return
    rows, quotes = cache.get("kr_stocks") or [], cache.get("kr_quotes") or {}
    if len(rows) < 1000:
        log.info("조건검색 일봉: 종목 목록이 아직 없어 나중에")
        return
    uni = {}
    for r in rows:
        code = r.get("code") or df.kr_code(r.get("ticker"))
        kind = r.get("kind") or (quotes.get(code) or {}).get("kind")
        if kind and cs.is_common(code, r.get("name"), kind):
            uni[code] = (r["ticker"], r.get("name"))
    cs.load_daily(uni)


def refresh_cond_scan():
    if not df.regular_session_now("KR") or not _pp_open_day():
        return
    if not cs.loaded_today():
        if cs.LOAD["state"] != "받는 중":
            threading.Thread(target=refresh_cond_daily, daemon=True).start()
        return
    quotes = cache.get("kr_quotes") or {}
    if len(quotes) < 2500:
        return
    cs.MARKET.clear()      # 신호 분석: 잡힌 순간의 시장 흐름 (12-06)
    cs.MARKET.update({i["name"]: i.get("change_pct") for i in (cache.get("indices") or []) if i.get("name") in ("KOSPI", "KOSDAQ")})
    cs.scan(quotes, _cond_names())
    _emit_queue.put(("cond_update", {"ts": cs.SCAN["ts"]}))


def refresh_cond_close():
    """평일 15:45 — 그날 잡힌·빠진·대조군 종목 1분봉 원본 저장 + 장중 반응 계산 (12-06 신호 분석, 결정 012)."""
    if paper.now_kst().weekday() >= 5 or not _pp_open_day():
        return
    try:
        cs.collect_after_close()
    except Exception as e:
        log.warning(f"조건검색 마감 반응 실패: {e}")


def refresh_cond_nx():
    """넥스트레이드 프리마켓(08:00~08:50) 조건검색 — 넥스트 종목만, KIS 넥스트 1분봉 (11-27)."""
    now = paper.now_kst()
    hm = now.hour * 60 + now.minute
    if not (480 < hm <= 530) or now.weekday() >= 5 or not _pp_open_day() or not kis.enabled() or not cs.loaded_today():
        return
    quotes = cache.get("kr_quotes") or {}
    if len(quotes) < 2500:
        return
    cs.scan(quotes, _cond_names(), nx=True)
    _emit_queue.put(("cond_update", {"ts": cs.SCAN["ts"]}))


def refresh_cond_gap():
    now = paper.now_kst()
    hm = now.hour * 60 + now.minute
    if not (480 <= hm <= 930) or now.weekday() >= 5 or not _pp_open_day() or not cs.loaded_today():
        return
    cs.scan_gap(cache.get("kr_quotes") or {}, _cond_names())
    _emit_queue.put(("cond_update", {"ts": time.time()}))


def refresh_cond_pre():
    now = paper.now_kst()
    hm = now.hour * 60 + now.minute
    if not (510 <= hm < 540) or now.weekday() >= 5 or not _pp_open_day() or not kis.enabled():
        return
    cs.scan_pre(cache.get("kr_quotes") or {}, _cond_names())
    _emit_queue.put(("cond_update", {"ts": time.time()}))


def _compute_market_mood(items: list[dict]) -> dict:
    """뉴스/리포트 감성 분포 -> Market Mood (긍정/부정/중립 비율 + 라벨). /api/brief와 refresh_voice_briefing 공용."""
    sentiments = [i.get("sentiment", "neutral") for i in items]
    pos  = sentiments.count("positive")
    neg  = sentiments.count("negative")
    neut = sentiments.count("neutral")
    total = len(sentiments) or 1
    return {
        "positive": round(pos  / total * 100),
        "negative": round(neg  / total * 100),
        "neutral":  round(neut / total * 100),
        "label": "Bullish" if pos > neg * 1.5 else "Bearish" if neg > pos * 1.5 else "Mixed",
    }


def _dedup_stories(items: list[dict], max_per_source: int = 2, top_n: int = 5) -> list[dict]:
    """중복 제거 + 소스 다양성 + 감성 강도/최신순 가중. /api/brief와 refresh_voice_briefing 공용."""
    seen_words: list[set] = []
    source_count: dict[str, int] = {}
    result = []
    sorted_items = sorted(
        items,
        key=lambda x: (abs(x.get("score", 0)), x.get("timestamp", 0)),
        reverse=True,
    )
    for item in sorted_items:
        if len(result) >= top_n:
            break
        src = item.get("source", "")
        if source_count.get(src, 0) >= max_per_source:
            continue
        # 핵심 단어 기반 중복 체크 (4글자 이상 단어, 한글/영문 공용)
        words = {w.lower() for w in item.get("title", "").split() if len(w) >= 4}
        is_dup = any(len(words & prev) >= 3 for prev in seen_words)
        if is_dup:
            continue
        seen_words.append(words)
        source_count[src] = source_count.get(src, 0) + 1
        result.append(item)
    return result


def refresh_voice_briefing():
    """AI 음성 브리핑 갱신 — 1일 1회. Claude API 대본생성 + Google Cloud TTS 합성.
    오늘 이미 생성된 게 디스크에 있으면 재사용(서버 재시작마다 재과금되는 것 방지)."""
    cached = df.load_cached_voice_briefing()
    if cached:
        cache.set("voice_briefing", cached, ttl=90000)
        log.info(f"음성 브리핑: 오늘 생성분 재사용 ({len(cached['turns'])}개 발화, API 재호출 없음)")
        return

    us_news = cache.get("news") or []
    kr_news = cache.get("kr_market_news") or []
    if len(us_news) < 5 and len(kr_news) < 5:
        log.warning("refresh_voice_briefing 스킵: 뉴스 데이터 아직 로드 중")
        return
    try:
        mood = _compute_market_mood(us_news)
        fear_greed = cache.get("fear_greed")
        # 헤드라인 선정: 캐시 순서 그대로 앞 3개가 아니라, 감성강도+최신순+소스다양성+중복제거 적용
        us_top = _dedup_stories(us_news, max_per_source=1, top_n=3)
        kr_top = _dedup_stories(kr_news, max_per_source=2, top_n=3)
        result = df.build_voice_briefing(us_top, kr_top, mood, fear_greed)
        if result:
            cache.set("voice_briefing", result, ttl=90000)
            log.info(f"음성 브리핑 갱신 완료: {len(result['turns'])}개 발화")
        else:
            log.warning("음성 브리핑 갱신 실패 — 기존 캐시 유지")
    except Exception as e:
        log.error(f"refresh_voice_briefing 실패: {e}")


def _load_sp500_tickers_background():
    """Wikipedia에서 실제 S&P 500 구성 종목 티커 Set을 캐시에 저장 (24시간)."""
    sp500 = df.fetch_sp500_list()
    if sp500:
        tickers = {s["ticker"] for s in sp500}
        cache.set("sp500_tickers", tickers, ttl=86400)
        log.info(f"S&P 500 구성종목 캐시 저장: {len(tickers)}개")
    else:
        log.warning("S&P 500 Wikipedia 파싱 실패 — sp500_tickers 미설정")


def _load_sp500_background():
    """
    서버 시작 후 백그라운드 종목 목록 로드 (우선순위):
    1) Nasdaq API (2500개+, 가격·시총 포함, 단 1회 요청) ← 우선
    2) Wikipedia S&P500 (503개) ← Nasdaq 실패 시 폴백
    3) 기존 60개 더미 ← 최후 폴백
    Nasdaq 성공 시 가격·시총이 이미 포함되므로 별도 갱신 불필요.
    Wikipedia S&P500 티커는 Nasdaq 성공 여부와 무관하게 별도 캐시에 저장.
    """
    # 1) Nasdaq API 시도
    nasdaq = df.fetch_nasdaq_stocks(min_market_cap_b=0.0)
    if nasdaq:
        cache.set("stocks_base", nasdaq, ttl=3600)
        cache.set("stocks",      _apply_us_quotes(nasdaq), ttl=300)
        cache.set("market_caps",
                  {s["ticker"]: s["market_cap"] for s in nasdaq if s.get("market_cap")},
                  ttl=3600)
        log.info(f"Nasdaq 종목 로드 완료: {len(nasdaq)}개 (S&P500+Russell2000 수준)")
        # Nasdaq 성공해도 S&P500 실제 구성종목은 Wikipedia에서 별도 로드
        threading.Thread(target=_load_sp500_tickers_background, daemon=True).start()
        return

    # 2) 네이버 미국 보통주 5,000개 (12-19 — Nasdaq이 12-15~ 응답 없음)
    log.warning("Nasdaq API 실패 → 네이버 미국 종목 목록")
    naver = _us_list_from_naver()
    if naver:
        _set_us_base(naver)
        _us_list_retry[0] = _us_list_retry[1] = time.time()
        log.info(f"네이버 미국 종목 목록 로드: {len(naver)}개")
        return

    # 3) Wikipedia S&P500 폴백
    log.warning("네이버도 실패 → Wikipedia S&P500 폴백")
    sp500 = df.fetch_sp500_list()
    if sp500:
        cache.set("stocks_base", sp500, ttl=86400)
        cache.set("stocks",      sp500, ttl=300)
        tickers = {s["ticker"] for s in sp500}
        cache.set("sp500_tickers", tickers, ttl=86400)
        log.info(f"S&P500 기본 목록 로드: {len(sp500)}개")
    else:
        log.warning("Wikipedia 파싱도 실패 → 기존 60개 유지")
    # 가격 갱신 (S&P500 경로에서만 필요)
    refresh_stocks()
    threading.Thread(target=refresh_market_caps, daemon=True).start()


def initial_load():
    """
    앱 시작 시 캐시 초기화.
    1) 60개 더미 데이터로 즉시 서빙 (사용자가 바로 페이지를 볼 수 있음)
    2) 백그라운드에서 S&P500 503개 목록 로드 + 실시간 가격 갱신
    """
    # 즉시 서빙용 60개 더미 초기화
    base60 = [{**s, "name_ko": df.name_ko(s["ticker"]) or s.get("name_ko", "")} for s in STOCKS]
    cache.set("stocks_base", base60, ttl=86400)
    cache.set("stocks",      base60, ttl=300)
    cache.set("news",    NEWS,    ttl=600)
    cache.set("reports", [],     ttl=900)
    cache.set("indices", INDICES, ttl=30)

    # emit 큐 워커 시작 (socketio 관리 스레드에서 emit 처리)
    socketio.start_background_task(_emit_worker)
    if _PAPER_ONLY:
        threading.Thread(target=_paper_loop, daemon=True, name="paper").start()   # 💹 모의투자 시세·체결
        def _start_paper_after(delay: float, fn):
            def _run():
                if delay:
                    import time as _t; _t.sleep(delay)
                fn()
            threading.Thread(target=_run, daemon=True).start()
        kr_base = _load_kr_base()
        if kr_base:
            cache.set("kr_stocks", _apply_kr_per(kr_base), ttl=300)
            log.info(f"국내주식 파일 캐시 로드(가벼운 모드): {len(kr_base)}개")
            _start_paper_after(5, refresh_kr_stocks)
            _start_paper_after(20, lambda: refresh_kr_quotes(force=True))
        else:
            log.info("kr_stocks.json 없음 — scripts/fetch_kr_stocks.py 실행 필요")
        log.info("모의투자 전용 가벼운 모드(STOCKVIEW_PAPER_ONLY=1): 국내 시세·모의투자 루프만 실행")
        return
    socketio.start_background_task(_rt_loop)   # 화면 종목·지수 10초 실시간 (장중만 요청)
    threading.Thread(target=_paper_loop, daemon=True, name="paper").start()   # 💹 모의투자 시세·체결 (11-26)

    # 백그라운드 갱신 스레드 시작
    # 느린 서버(0.1 vCPU)에서 시작 직후 한꺼번에 몰리지 않도록 작업을 몇 초씩 나눠 시작한다.
    # 사용자가 바로 보는 데이터(지수, 미국 종목, 뉴스)는 즉시, 부가 데이터는 뒤로 미룬다.
    def _start_after(delay: float, fn):
        def _run():
            if delay:
                import time as _t; _t.sleep(delay)
            fn()
        threading.Thread(target=_run, daemon=True).start()

    _start_after(0,  refresh_indices)
    _start_after(0,  _load_sp500_background)
    _start_after(2,  refresh_finnhub_news)
    _start_after(4,  refresh_news)
    _start_after(90, lambda: refresh_broker_research(force=True))   # 종목 목록이 들어온 뒤
    _start_after(120, lambda: refresh_report_lists(force=True))
    _start_after(150, lambda: refresh_dart(force=True))
    _start_after(180, lambda: refresh_finra_short())
    if _COND_ON:
        _start_after(200, refresh_cond_daily)   # 🎯 조건검색: 오늘 일봉 (저장 파일이 있으면 바로)
    _start_after(6,  refresh_fear_greed)
    _start_after(8,  refresh_kr_market_news)
    _start_after(12, refresh_reports)
    _start_after(16, refresh_earnings)
    _start_after(40, refresh_finnhub_company_news)   # 시총이 들어온 뒤
    _start_after(24, refresh_dynamic_indices)
    _start_after(28, refresh_us_names_ko)
    _start_after(15, lambda: refresh_us_quotes(force=True))   # 미국 시세: 시작 시 한 번(장 밖이어도 최신 종가)    # 한글명(6일 이내 파일이면 스킵, 첫 수집 약 30초)
    # extra_fields는 stocks 로드 후 실행 — 약간 지연해서 시작
    def _delayed_extra():
        import time as _t; _t.sleep(30)
        refresh_extra_fields()
    threading.Thread(target=_delayed_extra, daemon=True).start()

    # PE/EPS는 파일 캐시 먼저 로드, stocks 로드 후 60초 지연해서 시작
    saved = _load_pe_eps()
    if saved:
        cache.set("pe_eps", saved, ttl=86400)
        log.info(f"PE/EPS 파일 캐시 로드: {len(saved)}개")
    def _delayed_pe_eps():
        import time as _t; _t.sleep(180)
        refresh_pe_eps()
    threading.Thread(target=_delayed_pe_eps, daemon=True).start()

    # 미국 시장 거래량·거래대금: 서버를 장 마감 뒤에 다시 켰을 때 그날 값이 빠지지 않게 한 번 (미국 종목 로드 후).
    # 국내는 11-21부터 저장하지 않고 다음 금융 과거치를 불러온다(/api/market-flow)
    def _delayed_market_flow():
        import time as _t; _t.sleep(150)
        record_us_market_flow()
    threading.Thread(target=_delayed_market_flow, daemon=True).start()

    # 일일 신호 추천: US·KR 종목 로드 후 240초 지연해서 시작 (PE/EPS 등과 겹치지 않게)
    def _delayed_daily_signals():
        import time as _t; _t.sleep(240)
        refresh_daily_signals()
    threading.Thread(target=_delayed_daily_signals, daemon=True).start()

    # AI 음성 브리핑: 뉴스 로드 후 270초 지연해서 시작 (daily_signals 등과 겹치지 않게)
    if VOICE_BRIEFING_ENABLED:
        def _delayed_voice_briefing():
            import time as _t; _t.sleep(270)
            refresh_voice_briefing()
        threading.Thread(target=_delayed_voice_briefing, daemon=True).start()
    else:
        log.info("AI 음성 브리핑: 꺼짐 (VOICE_BRIEFING_ENABLED=False) — 유료 API 호출 안 함")

    # 국내주식: 파일 기반 베이스 로드 후 백그라운드 가격 갱신
    kr_base = _load_kr_base()
    if kr_base:
        cache.set("kr_stocks", _apply_kr_per(kr_base), ttl=300)
        log.info(f"국내주식 파일 캐시 로드: {len(kr_base)}개")
        _start_after(5, refresh_kr_stocks)        # 3,936종목 시세 갱신은 초반 부하를 피해 5초 뒤 시작
        _start_after(20, lambda: refresh_kr_quotes(force=True))   # 네이버 국내 시세: 시작 시 한 번(장 밖이어도 최신 종가)
        _start_after(300, refresh_kr_per)         # PER/EPS 재수집(캐시 20시간 이내면 스킵) — 음성 브리핑(270초) 뒤
    else:
        log.info("kr_stocks.json 없음 — scripts/fetch_kr_stocks.py 실행 필요")


# ── 시장 상승·하락·보합 종목 수 (11-23) ─────────────────────────────────────
# 정규장 동안만 1분마다 새로 세고, 장이 끝나면 마지막 값(정규장 종가 기준)을 고정해 보여 준다.
# 장 마감 뒤에는 시세가 시간외 가격으로 바뀌므로 브라우저가 직접 세면 애프터마켓이 섞였다.
MARKET_BREADTH_FILE = os.path.join(os.path.dirname(__file__), "data", "market_breadth.json")
_breadth: dict = {}
try:
    with open(MARKET_BREADTH_FILE, encoding="utf-8") as _f:
        _breadth = json.load(_f)
except (OSError, ValueError):
    _breadth = {}


def _breadth_regular(market: str) -> bool:
    """정규장 시간인지 — 미국 뉴욕 09:30~16:01, 국내 09:00~15:31 (평일). 마감 직후 1분은 종가 반영용."""
    from zoneinfo import ZoneInfo
    if market == "us":
        t = datetime.now(ZoneInfo("America/New_York")); lo, hi = 9 * 60 + 30, 16 * 60 + 1
    else:
        t = datetime.now(ZoneInfo("Asia/Seoul")); lo, hi = 9 * 60, 15 * 60 + 31
    hm = t.hour * 60 + t.minute
    return t.weekday() < 5 and lo <= hm <= hi


def _breadth_count(rows: list) -> dict:
    up = down = flat = 0
    for s in rows:
        p = s.get("change_pct") or 0
        if p > 0: up += 1
        elif p < 0: down += 1
        else: flat += 1
    return {"n": len(rows), "up": up, "down": down, "flat": flat}


def _breadth_rows(market: str) -> list:
    if market == "us":
        return [s for s in (cache.get("stocks") or []) if s.get("ticker") and not s.get("non_common")]   # 12-19 우선주·펀드 제외
    return [s for s in (cache.get("kr_stocks") or []) if (s.get("kind") or "stock") == "stock"]   # ETF·ETN 제외


def _breadth_make(market: str, rows: list) -> dict:
    from zoneinfo import ZoneInfo
    tz = "America/New_York" if market == "us" else "Asia/Seoul"
    d = _breadth_count(rows)
    d.update(at=int(time.time()), date=datetime.now(ZoneInfo(tz)).strftime("%Y-%m-%d"))
    if market == "kr":
        d["kospi"] = _breadth_count([s for s in rows if s.get("market") == "KOSPI"])
        d["kosdaq"] = _breadth_count([s for s in rows if s.get("market") == "KOSDAQ"])
    return d


def refresh_market_breadth():
    """1분마다: 정규장인 시장만 새로 세서 저장하고 화면에 알린다."""
    changed = False
    for m in ("us", "kr"):
        if not _breadth_regular(m):
            continue
        rows = _breadth_rows(m)
        if len(rows) < 1000:      # 서버 시작 직후 예시 데이터 등
            continue
        # 휴장일: 정규장 시간인데 대부분 종목이 시간외 값이면(시장이 안 열림) 세지 않는다 — 직전 거래일 값 유지
        if sum(1 for s in rows if s.get("session")) > len(rows) * 0.3:
            continue
        _breadth[m] = _breadth_make(m, rows)
        changed = True
    if changed:
        try:
            with open(MARKET_BREADTH_FILE, "w", encoding="utf-8") as f:
                json.dump(_breadth, f, ensure_ascii=False)
        except OSError as e:
            log.warning(f"상승·하락 저장 실패: {e}")
        _emit_queue.put(("breadth_update", _breadth_payload()))


def _breadth_payload() -> dict:
    out = {}
    for m in ("us", "kr"):
        d = _breadth.get(m)
        if d:
            d = dict(d, live=_breadth_regular(m) and time.time() - d.get("at", 0) < 300, approx=False)
        else:   # 정규장 기록이 아직 없음(처음 설치) → 지금 시세로 세되 시간외가 섞였을 수 있다고 표시
            rows = _breadth_rows(m)
            if len(rows) < 1000:
                continue
            d = dict(_breadth_make(m, rows), live=False, approx=True)
        out[m] = d
    return out


# ── 스케줄러 ─────────────────────────────────────────────────────────────────
# 느린 서버에서 30초 주기 작업이 밀릴 때 'missed' 경고가 쌓이지 않도록 1회로 합치고 60초까지 허용
_scheduler = BackgroundScheduler(job_defaults={"coalesce": True, "misfire_grace_time": 60})
if _PAPER_ONLY:
    _scheduler.add_job(refresh_kr_stocks,       "interval", minutes=5,  id="kr_stocks")   # 야후는 네이버가 끊겼을 때만 — 평소엔 캐시만 다시 올림
    _scheduler.add_job(refresh_kr_quotes,       "interval", minutes=1,  id="kr_quotes")   # 장중만 실제 수집 (네이버, 약 44요청)
    _scheduler.add_job(lambda: refresh_kr_quotes(force=True), "cron", day_of_week="mon-fri", hour=16, minute=5,
                       timezone="Asia/Seoul", id="kr_quotes_close")   # 장 마감 확정 종가
else:
    _scheduler.add_job(refresh_stocks,          "interval", minutes=5,  id="stocks")
    _scheduler.add_job(refresh_us_quotes,       "interval", minutes=1,  id="us_quotes")   # 장중만 실제 수집 (네이버, 약 70요청)
    _scheduler.add_job(refresh_kr_stocks,       "interval", minutes=5,  id="kr_stocks")   # 야후는 네이버가 끊겼을 때만 — 평소엔 캐시만 다시 올림
    # 하루 한 번 야후: 52주 최고·최저, 네이버에 없는 종목 (12-03)
    # 개발 서버는 STOCKVIEW_KR_DAILY=0으로 끈다 — 같은 집 인터넷에서 집 서버와 동시에 받으면 429 (12-04)
    if os.environ.get("STOCKVIEW_KR_DAILY", "").strip() != "0":
        _scheduler.add_job(lambda: refresh_kr_stocks(force=True), "cron", day_of_week="mon-fri", hour=20, minute=30,
                           id="kr_stocks_daily")
    _scheduler.add_job(refresh_kr_quotes,       "interval", minutes=1,  id="kr_quotes")   # 장중만 실제 수집 (네이버, 약 44요청)
    _scheduler.add_job(refresh_market_breadth,  "interval", minutes=1,  id="market_breadth")   # 정규장만 실제로 셈 (11-23)
    _scheduler.add_job(lambda: refresh_kr_quotes(force=True), "cron", day_of_week="mon-fri", hour=16, minute=5,
                       timezone="Asia/Seoul", id="kr_quotes_close")   # 장 마감 확정 종가 (15:30~15:45 야후 값이 늦을 수 있어 한 번 더)
    _scheduler.add_job(refresh_indices,         "interval", seconds=30, id="idx")
    _scheduler.add_job(refresh_news,            "interval", minutes=10, id="news")
    _scheduler.add_job(refresh_broker_research, "interval", minutes=15, id="broker_research")   # 평일 07~22시 15분, 그 밖 1시간 (11-24)
    _scheduler.add_job(refresh_report_lists,    "interval", minutes=30, id="report_lists")      # 네이버 리서치·한경, 평일 30분·그 밖 3시간 (11-24)
    _scheduler.add_job(lambda: refresh_dart(),  "interval", minutes=30, id="dart")
    _scheduler.add_job(lambda: refresh_dart_mine(), "interval", minutes=5, id="dart_mine")   # 내 종목 장중 공시 5분 간격 (12-10)
    _scheduler.add_job(lambda: refresh_finra_short(), "interval", hours=3, id="finra_short")   # FINRA 일별 공매도, 새 파일만 (11-25)              # DART 국내 공시·잠정실적, 평일 30분·그 밖 3시간 (11-25)
    _scheduler.add_job(refresh_kr_market_news,  "interval", minutes=10, id="kr_market_news")
    _scheduler.add_job(refresh_reports,         "interval", minutes=15, id="reports")
    _scheduler.add_job(sweep_news_translations, "interval", minutes=5,  id="news_tr_sweep")   # 번역 빠진 제목 다시 — 집 서버만 (11-28)
    _scheduler.add_job(refresh_earnings,        "interval", hours=1,    id="earnings")
    _scheduler.add_job(refresh_market_caps,     "interval", hours=6,    id="market_caps")
    _scheduler.add_job(refresh_extra_fields,    "interval", hours=6,    id="extra_fields")
    _scheduler.add_job(refresh_pe_eps,          "interval", hours=24,   id="pe_eps")
    _scheduler.add_job(refresh_kr_per,          "interval", hours=24,   id="kr_per")
    _scheduler.add_job(refresh_us_names_ko,     "interval", hours=24,   id="us_names_ko")  # 6일 지난 경우만 실제 수집
    _scheduler.add_job(refresh_finnhub_company_news, "interval", minutes=30, id="finnhub_company_news")
    _scheduler.add_job(refresh_finnhub_news,    "interval", minutes=10, id="finnhub_news")
    _scheduler.add_job(refresh_dynamic_indices, "interval", weeks=1,    id="dyn_indices")
    _scheduler.add_job(refresh_fear_greed,      "interval", minutes=30, id="fear_greed")
    _scheduler.add_job(lambda: refresh_macro(), "interval", hours=1,    id="macro", name="refresh_macro",   # 함수가 아래에 있어 lambda
                       next_run_time=datetime.now() + timedelta(seconds=90))   # 매크로 지표 미리 받기 (보고서6)
    _scheduler.add_job(lambda: refresh_market_daily_views(), "interval", minutes=50, id="market_daily_views", name="refresh_market_daily_views",
                       next_run_time=datetime.now() + timedelta(seconds=120))   # 홈 📊 일별 거래 내용 미리 받기 (보고서6)
    for _slot, _t in _US_SNAPS:   # 미국 시장 누적 거래량·거래대금: 프리 끝·정규장 끝·애프터 끝 (11-21)
        _scheduler.add_job(record_us_market_flow, "cron", day_of_week="mon-fri", hour=_t // 60, minute=_t % 60,
                           timezone="America/New_York", id=f"market_flow_us_{_slot}", args=[_slot])
    _scheduler.add_job(refresh_daily_signals,   "interval", hours=24,   id="daily_signals")
    if _COND_ON:
        _scheduler.add_job(refresh_cond_daily, "cron", day_of_week="mon-fri", hour=7, minute=30, timezone="Asia/Seoul", id="cond_daily")
        _scheduler.add_job(refresh_cond_gap,   "cron", day_of_week="mon-fri", hour="8-15", minute="1-51/10", timezone="Asia/Seoul", id="cond_gap")
        # 12-06: 5분 → 2분 (분봉 재사용 100초, 한 번 약 57초라 1분은 겹침 — 결정 012)
        _scheduler.add_job(refresh_cond_scan,  "cron", day_of_week="mon-fri", hour="9-15", minute="1-59/2", timezone="Asia/Seoul", id="cond_scan")
        _scheduler.add_job(refresh_cond_close, "cron", day_of_week="mon-fri", hour=15, minute=45, timezone="Asia/Seoul", id="cond_close")
        _scheduler.add_job(refresh_cond_nx,    "cron", day_of_week="mon-fri", hour=8, minute="3-48/5", timezone="Asia/Seoul", id="cond_nx")
        _scheduler.add_job(refresh_cond_pre,   "cron", day_of_week="mon-fri", hour=8, minute="30-58/2", timezone="Asia/Seoul", id="cond_pre")
    if VOICE_BRIEFING_ENABLED:
        _scheduler.add_job(refresh_voice_briefing, "interval", hours=24, id="voice_briefing")


# ── Flask 라우트 ─────────────────────────────────────────────────────────────
def _asset_version() -> str:
    """정적 파일(js·css) 중 가장 늦게 바뀐 시각 — index.html이 `?v=`로 붙여, 반영하면 주소가 바뀌어 예전 파일이 안 쓰이게 (11-30).
    no-cache인데도 반영 뒤 예전 main.js가 계속 쓰였다(브라우저·Cloudflare 중간 저장소). 서버 재시작 없이 파일만 바뀌어도 매번 다시 계산."""
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
    latest = 0.0
    for sub, ext in (("js", ".js"), ("css", ".css")):
        try:
            for e in os.scandir(os.path.join(base, sub)):
                if e.name.endswith(ext):
                    latest = max(latest, e.stat().st_mtime)
        except OSError:
            pass
    return str(int(latest))


@app.context_processor
def _inject_asset_version():
    return {"asset_v": _asset_version()}


@app.route("/")
def index():
    resp = app.make_response(render_template("index.html"))
    resp.headers["Cache-Control"] = "no-cache"       # 화면 틀은 매번 확인 — 그래야 새 ?v= 주소를 받는다
    return resp


def _get_merged_us_stocks() -> list:
    """cache의 stocks에 extra_fields(52W)·pe_eps를 병합한 목록 (여러 엔드포인트에서 공용)."""
    data   = cache.get("stocks") or STOCKS
    extras = cache.get("extra_fields") or {}   # 52W
    pe_eps = cache.get("pe_eps") or {}          # PE/EPS
    if not extras and not pe_eps:
        return data
    merged = []
    for s in data:
        tick = s["ticker"]
        row  = dict(s)
        if extras.get(tick):
            row.update(extras[tick])
        if pe_eps.get(tick):
            row.update(pe_eps[tick])
        merged.append(row)
    return merged


@app.route("/api/market-breadth")
def market_breadth():
    """미국·국내 상승·하락·보합 종목 수 — 정규장 중엔 1분마다, 마감 뒤엔 정규장 종가 기준 고정 (11-23)."""
    return jsonify(_breadth_payload())


@app.route("/api/stocks")
def stocks():
    sector = request.args.get("sector", "all")
    data   = _get_merged_us_stocks()
    result = data if sector == "all" else [s for s in data if s["sector"] == sector]
    return jsonify(result)


@app.route("/api/indices")
def indices():
    return jsonify(cache.get("indices") or INDICES)


def _home_list(path: str, key: str, timeout: int = 6) -> list | None:
    """번역 안 하는 서버(작업 PC)는 영어 뉴스가 든 목록을 통째로 집 서버 것으로 쓴다 (11-28).
    전엔 목록은 각자 받고 한글 제목만 같은 제목으로 빌려 와, 두 서버가 다른 시각에 받은 기사(작업 PC에만 있는 것)는
    번역할 곳이 없어 영어로 남았다(QA: 12→18건). 집 서버에 못 닿으면 None → 이 서버가 받은 목록(저장된 번역만)."""
    if df.NEWS_TR_ENABLED:
        return None
    d = _home_json(path, {}, key, None, ttl=60, timeout=timeout)
    return d or None


def _news_list() -> list:
    home = _home_list("/api/news", "news_home")
    if home is not None:
        return home
    return _news_local()


def _news_local() -> list:
    rss_news     = cache.get("news") or NEWS
    finnhub_news = (cache.get("finnhub_news") or []) + (cache.get("finnhub_company_news") or [])
    kr_news      = cache.get("kr_market_news") or []
    # 중복 제거: 제목 기준
    seen   = {n["title"] for n in rss_news}
    extras = []
    for n in finnhub_news + kr_news:
        if n["title"] not in seen:
            seen.add(n["title"])
            extras.append(n)
    merged = []
    for n in list(rss_news) + extras:   # 캐시 원본은 건드리지 않고 복사본에 분야·한글 제목을 붙인다 (11-22)
        n = dict(n)
        n.setdefault("market", "US")
        n.setdefault("category", "econ")
        ko = df.news_title_ko(n["title"]) if df.news_needs_tr(n["title"]) else None
        if ko:
            n["title_ko"] = ko
        merged.append(n)
    # 번역은 집 서버만 한다(결정 007). 작업 PC가 여기까지 오는 건 집 서버에 못 닿았을 때뿐 (_news_list, 11-28)
    merged.sort(key=lambda x: x.get("timestamp", 0), reverse=True)
    for i, n in enumerate(merged, 1):
        n["id"] = i
    return merged


@app.route("/api/news")
def news():
    return jsonify(_news_list())


def _tr_missing() -> dict:
    """화면에 나가는 목록 중 영어인데 한글 제목이 없는 것 (11-28) — 감시 CT 점검(server_check.py)이 0인지 본다.
    작업 PC는 집 서버 목록을 그대로 쓰므로 집 서버 값이 0이면 두 서버 모두 0."""
    out, ex = {}, []
    groups = [("news", _news_list()), ("reports", _reports_list())]
    if df.NEWS_TR_ENABLED:   # 종목 뉴스는 받아 둔 종목만 (작업 PC는 열 때 집 서버 것을 받음)
        groups.append(("stock", [n for k in cache.keys("stock_news_") if not k.startswith("stock_news_home_")
                                 for n in (cache.get(k) or []) if isinstance(n, dict)]))
    for g, items in groups:
        miss = [n.get("title", "") for n in items
                if df.news_needs_tr(n.get("title", "")) and not (n.get("title_ko") or df.news_title_ko(n.get("title", "")))]
        out[g] = len(miss)
        ex += [f"[{g}] {t[:70]}" for t in miss[:3]]
    out["total"] = sum(out.values())
    out["examples"] = ex[:6]
    return out


@app.route("/api/news/translation")
def news_translation_status():
    """제목 번역 서비스별 이번 달 사용량·상태 (11-22) + 화면 목록 중 번역 빠진 수 missing (11-28)
    — scripts/news_translate_status.py, scripts/server_check.py가 읽는다."""
    d = df.translation_status()
    try:
        d["missing"] = _tr_missing()
    except Exception as e:
        d["missing"] = {"error": str(e)[:200]}
    return jsonify(d)


@app.route("/api/kr-stocks")
def kr_stocks():
    """국내주식 목록 (KOSPI + KOSDAQ)."""
    data   = cache.get("kr_stocks") or []
    market = request.args.get("market", "all")  # all | KOSPI | KOSDAQ
    search = request.args.get("q", "").strip().lower()
    if market != "all":
        data = [s for s in data if s.get("market") == market]
    if search:
        data = [s for s in data if search in s.get("code","").lower()
                or search in s.get("name","").lower()]
    return jsonify(data)


@app.route("/api/kr-investor/<code>")
def kr_investor(code: str):
    """국내주식 수급 동향: 외국인·기관·개인 최근 5일 (Naver, 1시간 lazy 캐시)"""
    code = df.kr_code(code)
    if not code:
        return jsonify([])
    key = f"kr_investor_{code}"
    cached = cache.get(key)
    if cached is not None:
        return jsonify(cached)
    data = df.fetch_kr_investor(code)
    cache.set(key, data, ttl=3600 if data else 120)   # 빈 결과(일시 차단 등)는 오래 캐시하지 않는다
    return jsonify(data)


# ── 실시간 수급 창 (11-28, 차트 아래): 프로그램 순매수(체결마다) + 외국인·기관 추정(하루 5번) + 시장 프로그램 ──
# KIS 종목 프로그램 조회는 최근 30건만 주므로, 받은 체결을 모아 오늘 흐름 그래프를 만든다(메모리, 재시작하면 처음부터).
# 웹소켓 서버(STOCKVIEW_KIS_WS=1)는 보는 종목의 실시간 프로그램매매(H0STPGM0)를 받아 체결마다 flow_tick으로 보낸다.
# 그 값은 칸 순서를 장에서 아직 대조하지 못해, 최근 조회값과 맞을 때만 쓴다(_flow_on_ws). 아니면 화면이 3초마다 조회.
_FLOW: dict[str, dict] = {}                 # 종목 → {day, pts: {HHMMSS: (주가, 순매수 주, 순매수 원, 매수 원, 매도 원)}, t, rest, ws_ok}
_FLOW_LOCK = threading.Lock()
_flow_focus = {"code": None, "at": 0.0}     # 차트에서 보는 국내 종목 (웹소켓 구독용)
_FLOW_WS_LOG = {"n": 0}


def _flow_day(now) -> tuple[bool, str]:
    live = _pp_open_day() and now.hour * 60 + now.minute >= 540      # 오늘 장이 열렸으면 오늘 것만, 아니면 전 거래일 마지막 기록
    return live, (now.strftime("%Y-%m-%d") if live else "prev")


def _flow_rec(code: str, day: str) -> dict:
    """_FLOW_LOCK 안에서 부른다."""
    rec = _FLOW.get(code)
    if not rec or rec["day"] != day:
        rec = _FLOW[code] = {"day": day, "pts": {}, "t": 0.0, "rest": None, "ws_ok": None, "fpts": {}, "ft": 0.0, "fnow": None}
        if len(_FLOW) > 60:                                           # 오래 안 본 종목부터 지움
            for k in sorted(_FLOW, key=lambda k: _FLOW[k]["t"])[:10]:
                _FLOW.pop(k, None)
    return rec


def _flow_on_ws(d: dict) -> None:
    """실시간 프로그램매매 한 건 → 최근 조회값과 맞으면 점 하나 추가 + 화면에 flow_tick."""
    code, h = d.get("code"), d.get("hour") or ""
    if _FLOW_WS_LOG["n"] < 5:                                         # 11-30 장에서 칸 순서 대조용
        _FLOW_WS_LOG["n"] += 1
        log.info(f"수급 실시간 프로그램 원본 {d}")
    now = paper.now_kst()
    live, day = _flow_day(now)
    if not code or not live or len(h) != 6:
        return
    with _FLOW_LOCK:
        rec = _flow_rec(code, day)
        rest = rec["rest"]                                            # 마지막 조회 (HHMMSS, 주가, 순매수 주, 순매수 원, 매수 원, 매도 원)
        if not rest:
            return
        # 같은 날 누적값이면 조회값과 크게 다를 수 없다: 순매수 = 매수 − 매도, 매수 금액이 조회값의 20%(최소 5억) 안
        ok = (d["net_q"] == d["buy_q"] - d["sell_q"] and abs(d["buy_amt"] - rest[4]) <= max(rest[4] * 0.2, 5e8)
              and h >= rest[0])
        if rec["ws_ok"] is not ok:
            rec["ws_ok"] = ok
            log.info(f"수급 실시간 {code}: {'조회값과 맞음 — 체결마다 반영' if ok else '조회값과 안 맞음 — 3초 조회로'} (실시간 {d}, 조회 {rest})")
        if not ok:
            return
        last = rec["pts"][max(rec["pts"])] if rec["pts"] else rest[1:]
        tr = (_pp_q.get(code) or {}).get("trade") or {}
        pt = (tr.get("price") or last[0], d["net_q"], d["net_amt"], d["buy_amt"], d["sell_amt"])
        rec["pts"][h] = pt
    _pp_emit("flow_tick", {"code": code, "pt": [h, *pt]})


@socketio.on("flow_watch")
def _on_flow_watch(data):
    code = df.kr_code(str((data or {}).get("code") or "")) or None
    _flow_focus.update(code=code, at=time.time())


@app.route("/api/kr-flow/<code>")
def kr_flow(code: str):
    code = df.kr_code(code)
    if not code:
        return jsonify({"error": "국내 종목이 아님"}), 400
    if not kis.enabled():
        return jsonify({"error": "KIS 키가 없어 수급을 못 받음"})
    now = paper.now_kst()
    live, day = _flow_day(now)
    hms = now.strftime("%H%M%S")
    t = time.time()
    with _FLOW_LOCK:
        rec = _flow_rec(code, day)
        need = t - rec["t"] >= (15 if rec["ws_ok"] else 2.5)          # 실시간이 맞게 들어오면 조회는 15초마다 보정만
        if need:
            rec["t"] = t
    if need:
        ticks = [x for x in (kis.program_ticks(code) or []) if not (live and x[0] > hms)]   # 장 초반 지난 거래일 체결은 버림
        with _FLOW_LOCK:
            for h, *v in ticks:
                rec["pts"][h] = tuple(v)
            if ticks:
                rec["rest"] = ticks[0]
    # 외국계 창구(외국인 실시간 추정): 5초마다, 받은 시각으로 점 하나. 시각이 없는 값이라 오늘 프로그램 체결이 생긴 뒤부터만 쌓는다
    with _FLOW_LOCK:
        fneed = t - rec["ft"] >= 5
        if fneed:
            rec["ft"] = t
    if fneed:
        fm = kis.member_foreign(code)
        with _FLOW_LOCK:
            if fm and (fm["buy"] or fm["sell"]):
                rec["fnow"] = fm
                if live and rec["pts"]:
                    rec["fpts"][hms] = (fm["net"], fm["buy"], fm["sell"])
    est = cache.get(f"kr_flow_est_{code}")
    if est is None:
        est = kis.investor_estimate(code) or []
        cache.set(f"kr_flow_est_{code}", est, ttl=60)
    # 외국인·기관 확정 매수·매도: 장중엔 전 거래일, 15:40 뒤 오늘 줄이 생기면 오늘 (11-28)
    conf_rows = cache.get(f"kr_flow_conf_{code}")
    if conf_rows is None:
        conf_rows = kis.investor_confirmed(code)
        late = now.hour * 60 + now.minute >= 940
        cache.set(f"kr_flow_conf_{code}", conf_rows, ttl=120 if late else 1800)
    today = now.strftime("%Y-%m-%d")
    conf_today = next((r for r in conf_rows if r["day"] == today), None) if now.hour * 60 + now.minute >= 940 else None
    conf_prev = next((r for r in conf_rows if r["day"] < today), None)
    mk = cache.get("kr_flow_market")
    if mk is None:
        mk = {"K": kis.market_program("K"), "Q": kis.market_program("Q")}
        cache.set("kr_flow_market", mk, ttl=30)
    if live:                                                          # 날짜가 없는 값이라, 장 초반 지난 거래일 값(발표 시각이 지금보다 뒤)은 뺀다
        hm = now.strftime("%H:%M")
        est = [r for r in est if r["at"] <= hm]
        mk = {k: (v if v and v[0] <= hms else None) for k, v in mk.items()}
    with _FLOW_LOCK:
        series = [[h, *rec["pts"][h]] for h in sorted(rec["pts"])]
        fseries = [[h, *rec["fpts"][h]] for h in sorted(rec["fpts"])]
        fnow = rec["fnow"]
        ws_ok = bool(rec["ws_ok"])
    last = series[-1] if series else None
    return jsonify({"code": code, "live": live, "series": series, "rt": ws_ok,
                    "program": {"at": last[0], "price": last[1], "qty": last[2], "amt": last[3], "buy": last[4], "sell": last[5]} if last else None,
                    "foreign": fnow if (not live or series) else None, "fseries": fseries,
                    "confirmed": {"today": conf_today, "prev": conf_prev}, "est": est, "market": mk, "ts": t})


@app.route("/api/kr-disclosures")
def kr_disclosures():
    """KRX KIND 오늘 공시 목록 (30분 lazy 캐시)"""
    key = "kr_disclosures"
    cached = cache.get(key)
    if cached is not None:
        return jsonify(cached)
    data = df.fetch_kr_disclosures(page_size=100)
    cache.set(key, data, ttl=1800)
    return jsonify(data)


@app.route("/api/kr-news/<code>")
def kr_news(code: str):
    """국내주식 종목별 뉴스 (네이버 증권 모바일 API, 30분 lazy 캐시)"""
    code = df.kr_code(code)
    if not code:
        return jsonify([])
    key    = f"kr_news_{code}"
    cached = cache.get(key)
    if cached is not None:
        return jsonify(cached)
    name = next((s.get("name") for s in (cache.get("kr_stocks") or [])
                 if s.get("code") == code), "")
    # 1순위: 네이버 증권 모바일 API(키 불필요, 종목에 묶인 기사 — 11-18) → 2순위: 네이버 검색 API(공식, 키 있을 때만)
    # → 3순위: Google News RSS (광고성 기사가 섞여 마지막 예비로만)
    result = df.fetch_kr_stock_news(code)
    if not result:
        result = df.fetch_kr_stock_news_naver_api(name)
        if result:
            log.info(f"KR 뉴스: 네이버 검색API {len(result)}건 ({name})")
    if not result:
        result = df.fetch_kr_stock_news_google(name)
        if result:
            log.info(f"KR 뉴스: Google News 대체 {len(result)}건 ({name})")
    cache.set(key, result, ttl=1800 if result else 120)   # 빈 결과는 짧게만 캐시
    tk = next((s.get("ticker") for s in (cache.get("kr_stocks") or []) if s.get("code") == code), None)
    _archive_news([dict(n, market="KR") for n in result], tk)
    return jsonify(result)


@app.route("/api/stock-news/<ticker>")
def stock_news(ticker: str):
    """종목별 뉴스 (Finnhub company-news, 30분 lazy 캐시) + 영어 제목 한글 번역(title_ko, 11-24).
    번역하는 서버(집 서버)는 처음 받을 때 바로 번역하고, 번역 안 하는 서버(작업 PC)는 집 서버의 한글 제목을 붙인다."""
    ticker = _canon_us_ticker(ticker)
    # 작업 PC: 집 서버 목록 그대로 (11-28, _home_list). 집 서버가 처음 받는 종목은 Finnhub+번역이라 넉넉히 기다림
    home = _home_list(f"/api/stock-news/{ticker}", f"stock_news_home_{ticker}", timeout=15)
    if home is not None:
        return jsonify(home)
    key    = f"stock_news_{ticker}"
    data = cache.get(key)
    if data is None:
        # 11-24: 회사 이름을 넘겨 관련도 순으로 고른다(제목에 티커·이름 → 요약에만 → 없으면 뺌) — scripts/news_relevance_check.py
        name = next((s.get("name") for s in (cache.get("stocks") or []) if s.get("ticker") == ticker), "") or ticker
        data = df.fetch_finnhub_company_news(ticker, name)
        cache.set(key, data, ttl=1800)
        _archive_news(data, ticker)
        if df.NEWS_TR_ENABLED and data:
            try:
                # 전엔 앞 10건만 번역해 '지난 30일 뉴스'에 영어 제목이 섞였다(11-28 QA) → 받은 것 전부(종목당 20건 안팎)
                titles = [n["title"] for n in data[:60] if n.get("title")]
                if df.translate_news_titles(titles, src="stock"):
                    _archive_fill_ko(titles)
            except Exception as e:
                log.warning(f"종목 뉴스 번역 실패 ({ticker}): {e}")
    out = []
    for n in data:
        ko = df.news_title_ko(n.get("title", "")) if df.news_needs_tr(n.get("title", "")) else None
        out.append(dict(n, title_ko=ko) if ko else n)
    return jsonify(out)


@app.route("/api/news-archive")
def news_archive_api():
    """쌓아 둔 지난 뉴스 (11-24). ?date=YYYY-MM-DD(한국 날짜) → 그날 기사, 최신순 최대 1,000건. 작업 PC는 집 서버 기록."""
    day = (request.args.get("date") or "")[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return jsonify({"error": "date=YYYY-MM-DD"}), 400
    home = _home_json("/api/news-archive", {"date": day}, f"na_home_{day}", None)
    if home is not None:
        return jsonify(home)
    return jsonify(_archive_rows("SELECT n.url, title, title_ko, source, market, category, ts, sentiment,"
                                 " (SELECT tk FROM news_tk t WHERE t.url = n.url LIMIT 1) AS ticker"
                                 " FROM news n WHERE day = ? ORDER BY ts DESC LIMIT 1000", (day,)))


@app.route("/api/broker-research")
def broker_research_api():
    """증권사 텔레그램 리서치 글 (최근 days일, 기본 7) — 뉴스 탭 🏦 증권사 리포트. ?ch=채널 &q=검색어. 작업 PC는 집 서버 기록."""
    days = max(1, min(int(request.args.get("days") or 7), 90))
    ch, q = (request.args.get("ch") or "").strip(), (request.args.get("q") or "").strip()
    home = _home_json("/api/broker-research", {"days": days, "ch": ch, "q": q}, f"br_home_{days}_{ch}_{q}", None)
    if home is not None:
        return jsonify(home)
    where, args = "WHERE p.ts >= ?", [int(time.time()) - days * 86400]
    if ch:
        where += " AND p.ch = ?"; args.append(ch)
    if q:
        where += " AND (p.text LIKE ? OR p.title LIKE ?)"; args += [f"%{q}%", f"%{q}%"]
    return jsonify(_tg_rows(where, tuple(args)))


@app.route("/api/broker-research/<ticker>")
def broker_research_stock_api(ticker):
    """한 종목의 증권사 리포트(텔레그램·네이버 리서치·한경) + 요약: 120일 안 증권사별 가장 최근 목표가 평균·현재가 대비 상승 여력·의견 수.
    같은 증권사 리포트가 여러 출처에 있으면 한 번만 센다(한경 > 네이버 > 텔레그램). 미국 종목은 Nasdaq 컨센서스(analyst)도."""
    raw = ticker.strip()
    t = raw.upper() if raw.upper().endswith((".KS", ".KQ")) else _canon_us_ticker(raw)
    days = max(7, min(int(request.args.get("days") or 180), 730))
    home = _home_json(f"/api/broker-research/{t}", {"days": days}, f"brs_home_{t}_{days}", "posts")
    if home is not None:
        return jsonify(home)
    posts = _feed_rows(days, tk=t, cat="company", limit=200)
    is_kr = t.endswith((".KS", ".KQ"))
    src_list = cache.get("kr_stocks" if is_kr else "stocks") or []
    price = next((x.get("price") for x in src_list if x.get("ticker") == t), None)
    want = "KRW" if is_kr else "USD"
    rank = {"hk": 0, "naver": 1, "tg": 2}
    latest = {}
    for p in sorted(posts, key=lambda x: (-x["timestamp"], rank.get(x["src"], 3))):
        if not (p["single"] and p["target"] and (p["cur"] or want) == want and time.time() - p["timestamp"] < 120 * 86400):
            continue
        if price and not (0.3 <= p["target"] / price <= 5):
            continue
        latest.setdefault(p["bkey"], p)
    tg = [p["target"] for p in latest.values()]
    ops = {}
    for p in latest.values():
        if p.get("opinion"):
            ops[p["opinion"]] = ops.get(p["opinion"], 0) + 1
    mean = sum(tg) / len(tg) if tg else None
    out = {"ticker": t, "posts": posts, "summary": {
        "brokers": len(latest), "target_mean": round(mean, 2) if mean else None, "cur": want, "price": price,
        "upside": round((mean / price - 1) * 100, 1) if mean and price else None, "opinions": ops,
        "targets": [{"broker": p["broker"], "target": p["target"], "timestamp": p["timestamp"], "opinion": p["opinion"], "src": p["src"]}
                    for p in latest.values()]}}
    if not is_kr:
        out["analyst"] = _us_analyst(t)
    return jsonify(out)


def _us_analyst(t: str) -> dict:
    key = f"nasdaq_analyst_{t}"
    d = cache.get_fresh(key)
    if d is None:
        d = df.fetch_nasdaq_analyst(t)
        cache.set(key, d, ttl=6 * 3600 if d else 1800)
    return d or {}


# ── 국내 공시·잠정실적 수집 (DART, 11-25) — 평일 07~20시 30분마다(그 밖 3시간) ─────────────────
_dart_last = 0.0
_DART_TONE_KO = {"pos": "호재", "neg": "악재", "neu": "중립", "earn": "실적"}
_DART_MINE_MAX = 40
_dart_mine_lock = threading.Lock()


def _dart_have_rcept(days: int = 10) -> set[str]:
    from zoneinfo import ZoneInfo
    since = (datetime.now(ZoneInfo("Asia/Seoul")) - timedelta(days=days)).strftime("%Y-%m-%d")
    try:
        with _na_lock, closing(_na_db()) as con:
            return {r[0] for r in con.execute("SELECT rcept_no FROM dart WHERE day >= ?", (since,))}
    except sqlite3.Error:
        return set()


def _dart_save_items(items: list[dict], code2tk: dict[str, str], have: set[str], max_prelim: int = 30) -> tuple[int, int]:
    """DART 공시 목록을 분류(df.dart_classify)해 dart·events 표에 저장. (저장 건수, 잠정실적 본문 파싱 건수) 반환."""
    rows, parsed = [], 0
    for x in items:
        rno = x.get("rcept_no")
        code = (x.get("code") or "").strip()
        if not rno or rno in have or not code:
            continue
        tk = code2tk.get(code)
        if not tk:
            continue
        title = x.get("title") or ""
        kind, tone = df.dart_classify(title)
        if not kind:
            continue
        data = {}
        if kind == "prelim" and "정정" not in title and parsed < max_prelim:
            data = df.parse_dart_prelim(rno); parsed += 1
            if data and not data.get("period"):
                data["period"] = df.dart_quarter_of(x["day"])
            time.sleep(0.2)
        rows.append((rno, x["day"], tk, x["corp"], title, kind, tone, json.dumps(data, ensure_ascii=False)))
        have.add(rno)
    if not rows:
        return 0, 0
    try:
        with _na_lock, closing(_na_db()) as con:
            con.executemany("INSERT OR IGNORE INTO dart VALUES (?,?,?,?,?,?,?,?)", rows)
            con.executemany("INSERT OR REPLACE INTO events VALUES (?,?,?,?)",
                            [("kr_" + r[5], r[2], r[1], r[7]) for r in rows if r[5] in ("prelim", "buyback", "rights", "cb", "contract")])
            con.commit()
    except sqlite3.Error as e:
        log.warning(f"DART 저장 실패: {e}")
        return 0, parsed
    return len(rows), parsed


def refresh_dart(force: bool = False):
    global _dart_last
    from zoneinfo import ZoneInfo
    if not df.DART_KEY:
        return
    now = datetime.now(ZoneInfo("Asia/Seoul"))
    busy = now.weekday() < 5 and 7 <= now.hour < 20
    if not force and time.time() - _dart_last < (25 * 60 if busy else 170 * 60):
        return
    kr = [x for x in (cache.get("kr_stocks") or []) if x.get("code")]
    if len(kr) < 1000:
        return
    _dart_last = time.time()
    code2tk = {x["code"]: x["ticker"] for x in kr}
    first = force or not os.path.exists(NEWS_ARCHIVE_DB)
    bgn = (now - timedelta(days=7 if first else 1)).strftime("%Y%m%d")
    end = now.strftime("%Y%m%d")
    have = _dart_have_rcept(days=10)
    items = []
    for ptype in ("I", "B"):
        items.extend(df.fetch_dart_list(bgn, end, ptype, max_pages=15))
    saved, parsed = _dart_save_items(items, code2tk, have, max_prelim=30)
    if saved:
        log.info(f"DART 공시: 새 {saved}건 (잠정실적 본문 {parsed}건)")
        _emit_queue.put(("dart_update", {"count": saved, "mine": False}))


def _my_dart_targets(code2tk: dict[str, str]) -> list[tuple[str, str]]:
    """관리자(owner) 포트폴리오·모의투자 보유·관심종목 중 국내(.KS/.KQ) 6자리 코드 목록 (보유 우선, 중복 제거)."""
    raw_kv: dict[str, str] = {}
    if os.path.exists(USER_DB):
        try:
            with _user_lock, closing(_user_con()) as con:
                for k, v in con.execute(
                    "SELECT key, value FROM ukv WHERE uid='owner' AND key IN ('stockview_portfolio', 'stockview_watchlist')"
                ).fetchall():
                    raw_kv[k] = v
        except sqlite3.Error as e:
            log.warning(f"DART 내 종목(user.sqlite) 읽기 실패: {e}")
    if not raw_kv:
        base = _user_remote()
        if base:
            try:
                r = requests.get(f"{base}/api/user-data", timeout=5)
                if r.ok:
                    ks = (r.json() or {}).get("keys") or {}
                    for k in ("stockview_portfolio", "stockview_watchlist"):
                        v = (ks.get(k) or {}).get("value")
                        if isinstance(v, str):
                            raw_kv[k] = v
            except Exception as e:
                log.warning(f"DART 내 종목(원격 사용자 저장소) 읽기 실패: {e}")

    seen: dict[str, str] = {}
    order: list[str] = []

    def _add_tk(tk: str):
        if not isinstance(tk, str):
            return
        t = tk.strip().upper()
        if not t.endswith((".KS", ".KQ")):
            return
        code = t[:-3]
        if len(code) != 6 or not code.isalnum():
            return
        if code not in seen:
            order.append(code)
            seen[code] = t
        elif not seen[code]:
            seen[code] = t

    def _add_code(code: str):
        c = str(code or "").strip().upper()
        if len(c) != 6 or not c.isalnum():
            return
        tk = code2tk.get(c, "")
        if c not in seen:
            order.append(c)
            seen[c] = tk
        elif not seen[c] and tk:
            seen[c] = tk

    # 1) 포트폴리오 보유
    try:
        pt = json.loads(raw_kv.get("stockview_portfolio") or "{}")
        if isinstance(pt, dict):
            for tk, val in pt.items():
                if not isinstance(val, dict) or (val.get("qty") or 0) > 0:
                    _add_tk(tk)
    except ValueError:
        pass
    # 2) 모의투자 보유 (읽기만)
    try:
        for p in (PAPER.state().get("positions") or []):
            if (p.get("qty") or 0) > 0 and p.get("code"):
                _add_code(p["code"])
    except Exception as e:
        log.warning(f"DART 내 종목(모의투자) 읽기 실패: {e}")
    # 3) 관심종목
    try:
        wl = json.loads(raw_kv.get("stockview_watchlist") or "[]")
        if isinstance(wl, list):
            for tk in wl:
                _add_tk(tk)
    except ValueError:
        pass

    return [(c, seen[c]) for c in order]


def refresh_dart_mine(force: bool = False) -> dict:
    """내 종목(포트폴리오·모의투자·관심종목 국내 최대 40개) 오늘 공시만 평일 08:00~18:00 KST 5분 간격 수집 (12-10)."""
    from zoneinfo import ZoneInfo
    stats = {"targets": 0, "requests": 0, "saved": 0, "parsed": 0, "skipped": ""}
    if not df.DART_KEY:
        stats["skipped"] = "no_key"
        return stats
    now = datetime.now(ZoneInfo("Asia/Seoul"))
    if not force:
        if now.weekday() >= 5 or not (8 <= now.hour < 18):
            stats["skipped"] = "hours"
            return stats
        try:
            if not _pp_open_day():
                stats["skipped"] = "holiday"
                return stats
        except Exception:
            pass
    if not _dart_mine_lock.acquire(blocking=False):
        stats["skipped"] = "busy"
        return stats
    try:
        kr = [x for x in (cache.get("kr_stocks") or []) if x.get("code") and x.get("ticker")]
        code2tk = {x["code"]: x["ticker"] for x in kr}
        targets = _my_dart_targets(code2tk)
        if not targets:
            stats["skipped"] = "no_targets"
            return stats
        corp_map = df.load_dart_corp_map()
        if not corp_map:
            stats["skipped"] = "no_corp_map"
            return stats
        for code, tk in targets:
            if tk and code not in code2tk:
                code2tk[code] = tk
        valid = [(code, corp_map[code]) for code, _ in targets if code in corp_map][:_DART_MINE_MAX]
        stats["targets"] = len(valid)
        if not valid:
            stats["skipped"] = "no_corp_match"
            return stats
        today = now.strftime("%Y%m%d")
        have = _dart_have_rcept(days=2)
        items = []
        for code, corp_code in valid:
            stats["requests"] += 1
            try:
                got = df.fetch_dart_list(today, today, "", corp_code=corp_code, max_pages=1)
            except Exception as e:
                log.warning(f"DART 내 종목 {code} 조회 실패: {e}")
                continue
            for x in got:
                xc = (x.get("code") or "").strip()
                if xc and xc not in code2tk:
                    cls = x.get("cls")
                    if cls == "Y":
                        code2tk[xc] = f"{xc}.KS"
                    elif cls == "K":
                        code2tk[xc] = f"{xc}.KQ"
                items.append(x)
            time.sleep(0.1)
        saved, parsed = _dart_save_items(items, code2tk, have, max_prelim=15)
        stats["saved"] = saved
        stats["parsed"] = parsed
        if saved:
            log.info(f"DART 내 종목 공시: 새 {saved}건 (대상 {stats['targets']}종목, 요청 {stats['requests']}회, 잠정실적 본문 {parsed}건)")
            _emit_queue.put(("dart_update", {"count": saved, "mine": True}))
        return stats
    except Exception as e:
        log.warning(f"DART 내 종목 공시 실패: {e}")
        return stats
    finally:
        _dart_mine_lock.release()


def _dart_rows(where: str, args: tuple, limit: int = 500) -> list[dict]:
    if not os.path.exists(NEWS_ARCHIVE_DB):
        return []
    with _na_lock, closing(_na_db()) as con:
        cur = con.execute(f"SELECT rcept_no, day, tk, corp, title, kind, tone, data FROM dart {where} ORDER BY day DESC, rcept_no DESC LIMIT {int(limit)}", args)
        cols = [c[0] for c in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    for r in rows:
        r["data"] = json.loads(r["data"] or "{}")
        r["url"] = f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={r['rcept_no']}"
        r["tone_ko"] = _DART_TONE_KO.get(r["tone"], "")
    return rows


def _kr_reaction(tk: str, day: str) -> dict:
    """국내 공시 뒤 주가 반응 — 공시 전 거래일 종가 → 공시 다음 거래일 종가(이틀 창), 5거래일 뒤 (다음 금융 일별, 1시간 캐시)."""
    code = df.kr_code(tk)
    key = f"stock_days_kr_{code}"
    bars = cache.get_fresh(key)
    if bars is None:
        bars = df.fetch_kr_stock_days_daum(code, 260)
        cache.set(key, bars, ttl=3600 if bars else 120)
    return _earn_reaction([{"time": b["date"], "close": b["close"]} for b in (bars or [])], day, "")


@app.route("/api/dart-feed")
def dart_feed_api():
    """DART 국내 공시(분류된 것) — ?days=7&tone=pos|neg|neu|earn&kind=&q=. 뉴스 탭 📢 공시·실적발표 탭 국내. 작업 PC는 집 서버 기록."""
    days = max(1, min(int(request.args.get("days") or 7), 90))
    tone, kind, q = request.args.get("tone") or "", request.args.get("kind") or "", (request.args.get("q") or "").strip()
    home = _home_json("/api/dart-feed", {"days": days, "tone": tone, "kind": kind, "q": q}, f"df_home_{days}_{tone}_{kind}_{q}", None, ttl=60)
    if home is not None:
        return jsonify(home)
    where, args = ["day >= ?"], [(date.today() - timedelta(days=days)).isoformat()]
    if tone:
        where.append("tone = ?"); args.append(tone)
    if kind:
        where.append("kind = ?"); args.append(kind)
    if q:
        where.append("(corp LIKE ? OR title LIKE ?)"); args += [f"%{q}%", f"%{q}%"]
    names = _names_map()
    rows = _dart_rows("WHERE " + " AND ".join(where), tuple(args))
    for r in rows:
        r["name"] = names.get(r["tk"]) or r["corp"]
    return jsonify(rows)


# ── 수급·공매도·내부자·매크로 (11-25, A4-③④⑤) ────────────────────────────────────
def refresh_finra_short():
    """FINRA 일별 공매도 파일(미국 동부 18시쯤)을 아직 안 받은 최근 거래일만 받아 우리 종목 목록 것만 쌓는다(3시간마다)."""
    stocks = {s["ticker"] for s in (cache.get("stocks") or []) if s.get("ticker")}
    if len(stocks) < 1000:
        return
    try:
        with _usf_lock, closing(_usf_db()) as con:
            have = {r[0] for r in con.execute("SELECT DISTINCT day FROM short_daily WHERE day >= ?", ((date.today() - timedelta(days=45)).isoformat(),))}
    except sqlite3.Error:
        have = set()
    back = 42 if len(have) < 20 else 8   # 기록이 20거래일 미만이면 6주 전까지 채워 20일 평균을 바로 쓸 수 있게
    for i in range(back, -1, -1):
        d = (date.today() - timedelta(days=i))
        if d.weekday() >= 5 or d.isoformat() in have:
            continue
        data = df.fetch_finra_short(d.isoformat())
        if not data:
            continue
        rows = [(t, d.isoformat(), v[0], v[1]) for t, v in data.items() if t in stocks and v[1] > 0]
        try:
            with _usf_lock, closing(_usf_db()) as con:
                con.executemany("INSERT OR REPLACE INTO short_daily VALUES (?,?,?,?)", rows)
                con.commit()
            log.info(f"FINRA 공매도 {d}: {len(rows):,}종목")
        except sqlite3.Error as e:
            log.warning(f"FINRA 저장 실패: {e}")


def _short_ratio(t: str) -> dict:
    """오늘(가장 최근) 공매도 비율과 그 전 20거래일 평균 → {day, ratio, avg20, x(배수), hist:[[day, ratio]]}."""
    if not os.path.exists(US_STOCK_FLOW_DB):
        return {}
    try:
        with _usf_lock, closing(_usf_db()) as con:
            rows = con.execute("SELECT day, short, total FROM short_daily WHERE tk=? ORDER BY day DESC LIMIT 60", (t,)).fetchall()
    except sqlite3.Error:
        return {}
    if not rows:
        return {}
    r = [(d, s / tot * 100) for d, s, tot in rows if tot]
    if not r:
        return {}
    prev = [x[1] for x in r[1:21]]
    avg = sum(prev) / len(prev) if prev else None
    return {"day": r[0][0], "ratio": round(r[0][1], 1), "avg20": round(avg, 1) if avg else None,
            "x": round(r[0][1] / avg, 2) if avg else None, "n": len(r), "hist": [[d, round(v, 1)] for d, v in reversed(r[:40])]}


@app.route("/api/flow-stock/<ticker>")
def flow_stock_api(ticker):
    """미국 종목 수급·내부자 — 공매도 잔고(Nasdaq)·일별 공매도 비율(FINRA, 20일 평균 대비)·기관 보유(13F)·내부자 거래(Finnhub). 6시간 캐시."""
    t = _canon_us_ticker(ticker.strip())
    key = f"flow_stock_{t}"
    base = cache.get_fresh(key)
    if base is None:
        si = df.fetch_nasdaq_short_interest(t)
        inst = df.fetch_nasdaq_institutional(t)
        ins = df.fetch_finnhub_insider(t)
        cut90 = (date.today() - timedelta(days=90)).isoformat()
        buys = [x for x in ins if x["code"] == "P" and x["date"] >= cut90]
        sells = [x for x in ins if x["code"] == "S" and x["date"] >= cut90]
        val = lambda xs: sum(abs(x["change"] or 0) * (x["price"] or 0) for x in xs)
        base = {"short_interest": si, "institutional": inst,
                "insider": {"buys": len(buys), "sells": len(sells), "buyers": len({x["name"] for x in buys}),
                            "buy_value": round(val(buys)), "sell_value": round(val(sells)),
                            "cluster": len({x["name"] for x in buys if x["date"] >= (date.today() - timedelta(days=30)).isoformat()}) >= 2,
                            "recent": [x for x in ins if x["code"] in ("P", "S")][:8]}}
        cache.set(key, base, ttl=6 * 3600)
    out = dict(base, ticker=t, short_daily=_short_ratio(t))
    si = base["short_interest"]
    if len(si) >= 2 and si[0]["interest"] and si[1]["interest"]:
        out["si_change"] = round((si[0]["interest"] / si[1]["interest"] - 1) * 100, 1)
    inst = base.get("institutional") or {}
    if si and inst.get("shares_out"):
        out["si_pct_out"] = round(si[0]["interest"] / (inst["shares_out"] * 1e6) * 100, 2)
    return jsonify(out)


@app.route("/api/kr-short/<code>")
def kr_short_api(code):
    """국내 종목 수급 (11-26, KIS) — 공매도 비율(20일 평균 대비)·신용 융자 잔고·투자자별 순매수 합계. 6시간 캐시.
    KIS 키(api/kis.txt)가 없는 서버는 집 서버 값을 받아 온다."""
    c = df.kr_code(code)
    key = f"kr_flow_{c}"
    hit = cache.get_fresh(key)
    if hit is not None:
        return jsonify(hit)
    if not kis.enabled():
        home = _home_json(f"/api/kr-short/{c}", {}, f"kr_flow_home_{c}", "code")
        return jsonify(home or {"code": c})
    sh, cr, inv = kis.short_daily(c), kis.credit_daily(c), kis.investor_daily(c)
    out = {"code": c, "at": int(time.time())}
    r = [x for x in sh if x["ratio"] is not None and x["vol"]]
    if r:
        prev = [x["ratio"] for x in r[-21:-1]]
        avg = sum(prev) / len(prev) if prev else None
        last = r[-1]
        out["short"] = {"day": last["day"], "ratio": last["ratio"], "short": last["short"],
                        "avg20": round(avg, 2) if avg else None, "x": round(last["ratio"] / avg, 2) if avg else None,
                        "hist": [[x["day"], x["ratio"]] for x in r[-40:]]}
    if cr:
        last, first = cr[-1], cr[0]
        out["credit"] = {"day": last["day"], "remain": last["remain"], "rate": last["rate"],
                         "chg": round((last["remain"] / first["remain"] - 1) * 100, 1) if first["remain"] else None,
                         "since": first["day"], "hist": [[x["day"], x["remain"]] for x in cr]}
    if inv:
        def tot(n):
            xs = inv[-n:]
            return {"ind": sum(x["ind"] for x in xs), "frg": sum(x["frg"] for x in xs), "inst": sum(x["inst"] for x in xs)}
        out["investor"] = {"day": inv[-1]["day"], "d1": tot(1), "d5": tot(5), "d20": tot(20), "n": len(inv)}
    cache.set(key, out, ttl=6 * 3600 if len(out) > 2 else 600)
    return jsonify(out)


# ── 💹 모의투자 (11-26, E1) ──────────────────────────────────────────────────
# 사이트 자체 가상계좌(paper.py) + KIS 실시간 호가·체결(조회만). 증권사로 주문은 나가지 않는다.
# 보는 종목 하나만 실시간(웹소켓은 STOCKVIEW_KIS_WS=1인 서버만 — 키 하나에 연결 하나라 집 서버만 켬, 나머지는 1.5초 조회),
# 다른 종목의 미체결 주문은 10초마다 현재가로 확인. 결정 docs/decisions/009.
PAPER = paper.Paper()
_pp_lock = threading.Lock()
_pp_focus = {"code": None, "name": "", "session": None, "at": 0.0}
_pp_q: dict[str, dict] = {}          # 종목 → {book, trade, ticks(deque), venue}
_PP_WS = os.environ.get("STOCKVIEW_KIS_WS", "").strip() == "1"
# 보유 종목 최근 체결을 몇 초마다 받을지 (0=끔, 예전처럼 30초 현재가만). 봇 시험 서버(5002)만 켠다 — 보고서5
try:
    _PP_HELD_SEC = max(0.0, float(os.environ.get("STOCKVIEW_PAPER_HELD_SEC", "0") or 0))
except ValueError:
    _PP_HELD_SEC = 0.0
_pp_held_wait = [0.0, 0]                    # [다음까지 기다릴 초, 돌아가며 시작할 위치]
_pp_rt = None
_pp_seen: dict[tuple, tuple] = {}     # (종목, 거래소) → (체결 계산에 마지막으로 쓴 체결 HHMMSS, 그 초에 쓴 건수) — 같은 체결 두 번 안 쓰기
_pp_gap = {"day": "", "count": 0}     # 조회 빈틈 하루 횟수(메모리)
_pp_bar_cache: dict[tuple, tuple] = {} # (종목, 거래소) → (마지막 분봉 조회 시각, bars) — 같은 종목 30초 1회 제한
_PP_BAR_TTL = 30.0


def _pp_emit(event, data):
    _emit_queue.put((event, data))


PAPER.on_fill = lambda f: (_pp_emit("paper_fill", f), _pp_emit("paper_acct", PAPER.state()))


def _pp_open_day() -> bool:
    d = paper.now_kst().strftime("%Y-%m-%d")
    v = kis.is_open_day(d) if kis.enabled() else None
    return paper.now_kst().weekday() < 5 if v is None else v


def _pp_feed_venue(session: str | None) -> str:
    """세션 → 시세 출처: 넥스트레이드 NX · 그 밖 통합 UN (16~20시 애프터마켓도 UN — NXT 종목이면 KRX+NXT 합친 값, 12-03 관찰)."""
    if not session or session not in paper.SESSIONS:
        return "UN"
    return "NX" if paper.SESSIONS[session][4] == "NX" else "UN"


def _pp_etp(code: str) -> bool | None:
    """ETF·ETN인지 — 애프터마켓(16~20시)에 거래하지 않음 (12-03 관찰: KODEX 200 16시 뒤 체결 0).
    종목 목록을 아직 못 받았으면(서버 켠 직후) None."""
    rows = cache.get("kr_stocks") or []
    if not any(x.get("kind") for x in rows[:200]):              # 켠 직후 야후 값만 있고 네이버 종류(주식·ETF·ETN)가 아직 없음
        return None
    return next((x.get("kind") in ("etf", "etn") for x in rows if x.get("code") == code), False)


def _pp_nxt_known(code: str) -> bool | None:
    """넥스트레이드에서 거래하는 종목인지 (12시간 캐시). 조회를 못 했으면 None — 기억하지 않고 20초 뒤 다시."""
    k = f"pp_nx_{code}"
    v = cache.get_fresh(k)
    if v is None:
        if not kis.enabled():
            return False
        if cache.get_fresh(k + "_fail"):
            return None
        v = kis.nxt_listed(code)
        if v is None:
            cache.set(k + "_fail", True, ttl=20)
            return None
        cache.set(k, v, ttl=12 * 3600)
    return bool(v)


def _pp_nxt(code: str) -> bool:
    return bool(_pp_nxt_known(code))


def _pp_auto(code: str, now=None) -> str | None:
    """이 종목의 통합 주문이 지금 들어갈 세션."""
    return paper.auto_session(now or paper.now_kst(), _pp_nxt(code), _pp_open_day())


def _pp_phase(code: str) -> dict:
    """화면 위 '지금 장' 표시: 지금 세션·끝나는 시각·다음 안내."""
    now = paper.now_kst()
    nx = _pp_nxt(code)
    s = paper.auto_session(now, nx, _pp_open_day())
    if not s:
        return {"id": None, "nxt": nx, "name": "장 닫힘", "note": paper.next_open_text(now, nx) if _pp_open_day() else "오늘은 휴장"}
    v = paper.SESSIONS[s]
    note = {"close_prev": "시장가는 전일 종가로 바로 체결 · 지정가는 9시 시가 동시호가로", "close_today": "시장가는 오늘 종가로 바로 체결 · 지정가는 16시 애프터마켓으로",
            "auc_open": "9시 시가로 한 번에 체결", "auc_close": "15:30 종가로 한 번에 체결"}.get(v[3], "")
    limit_only = s == "after" and paper.AFTER_LIMIT_ONLY
    if s == "after":
        note = ("KRX+넥스트레이드 통합 시세로 연속 체결" if nx else "KRX 시세로 연속 체결") + (" · 지정가만" if limit_only else "")
        if _pp_etp(code):
            note = "ETF·ETN은 애프터마켓에 거래하지 않아요"
    return {"id": s, "nxt": nx, "name": v[0], "kind": v[3], "end": v[2], "note": note, "limit_only": limit_only}


def _pp_default_session(now=None) -> str | None:
    """지금 고를 세션 기본값: 정규장 > 동시호가 > 시간외 종가·단일가 > 넥스트레이드."""
    op = paper.open_sessions(now or paper.now_kst(), _pp_open_day())
    for k in ("regular", "auc_open", "auc_close", "pre_close", "post_close", "after", "nxt_pre", "nxt_after"):
        if k in op:
            return k
    return None


def _pp_on_data(d: dict) -> None:
    """실시간·조회 시세 한 건 → 캐시·체결 계산·화면 전송."""
    if d.get("type") == "program":                       # 📊 수급 창 실시간 프로그램매매 — 모의투자 계산과 무관
        _flow_on_ws(d)
        return
    code, venue = d.get("code"), d.get("venue")
    if not code:
        return
    q = _pp_q.setdefault(code, {"ticks": deque(maxlen=40)})
    if d["type"] == "book":
        q["book"] = dict(d, at=time.time())
        if venue in ("UN", "NX"):
            PAPER.on_book(code, venue, d["asks"], d["bids"])
        _pp_emit("paper_book", q["book"])
    else:
        prev = q.get("trade") or {}
        q["trade"] = dict(d, at=time.time())
        if d.get("price"):
            if d.get("nofill"):                          # 조회한 현재가 — 화면·평가용. 체결 계산은 _pp_feed_trades가 새 체결로만
                PAPER.mark(code, d["price"])
            elif venue in ("UN", "NX"):                  # 웹소켓 실시간 체결 = 방금 난 체결
                PAPER.on_trade(code, venue, d["price"], d.get("vol") or 0, "cont")
                if d.get("hour"):
                    _pp_seen[(code, venue)] = (str(d["hour"])[:6], 10 ** 6)
            if d.get("vol") and (d.get("acml_vol") != prev.get("acml_vol") or d.get("hour") != prev.get("hour")):
                q["ticks"].appendleft({k: d.get(k) for k in ("hour", "price", "chg", "rate", "vol", "side", "venue")})
        _pp_emit("paper_tick", q["trade"])


def _pp_fill_gap(code: str, venue: str, lh: str, first: str, now) -> list:
    """조회 빈틈 구간 [lh, first)을 1분봉 고가·저가로 보충 판정 (미체결 지정가만, 같은 종목 30초 캐시)."""
    if venue not in kis.MINUTE_BAR_VENUES:
        log.info(f"모의 빈틈 보충 {code} {venue} {lh}~{first} 생략 (분봉 미지원 시장)")
        return []
    ckey = (code, venue)
    t = time.time()
    with _pp_lock:
        cached = _pp_bar_cache.get(ckey)
    # 저장본이 이번 빈틈의 마지막 분까지 덮을 때만 다시 씀(12-12 Claude — 30초 전 분봉엔 최근 분이 없을 수 있음)
    covers = bool(cached and cached[1] and max((str(r[1])[:4] for r in cached[1] if len(r) > 1 and r[1]), default="") >= first[:4])
    if cached and t - cached[0] < _PP_BAR_TTL and covers:
        bars = cached[1]
    else:
        try:
            bars = kis.minute_bars(code, venue, now.strftime("%H%M00"))
        except Exception as e:
            log.warning(f"모의 빈틈 보충 {code} {venue} {lh}~{first} 분봉 조회 오류: {e}")
            bars = None
        with _pp_lock:
            _pp_bar_cache[ckey] = (t, bars)
    if not bars:
        log.info(f"모의 빈틈 보충 {code} {venue} {lh}~{first} 분봉 없음/실패 → 미체결")
        return []
    today_ymd = now.strftime("%Y%m%d")
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    lh_hm = lh[:4]
    gap_bars = []
    for row in bars:
        if len(row) < 7:
            continue
        b_day, bh, _o, h, l, _c, v = row[:7]
        if b_day and b_day != today_ymd:
            continue
        if not bh or len(bh) < 4:
            continue
        hi_p, lo_p, vol = int(h or 0), int(l or 0), int(v or 0)
        if hi_p <= 0 or lo_p <= 0 or vol <= 0:
            continue
        bhm = bh[:4]
        bar_start = bhm + "00"
        if bhm >= lh_hm and bar_start < first:
            bar_ts = day0 + int(bhm[:2]) * 3600 + int(bhm[2:4]) * 60
            gap_bars.append((bar_start, bar_ts, hi_p, lo_p, vol))
    if not gap_bars:
        log.info(f"모의 빈틈 보충 {code} {venue} {lh}~{first} 구간 분봉 없음 → 미체결")
        return []
    gap_bars.sort(key=lambda x: x[0])
    lo = min(b[3] for b in gap_bars)
    hi = max(b[2] for b in gap_bars)
    vol_sum = sum(b[4] for b in gap_bars)
    fills = PAPER.on_gap_bars(code, venue, gap_bars, now=now) if vol_sum > 0 else []
    log.info(f"모의 빈틈 보충 {code} {venue} {lh}~{first} 최저 {lo} 최고 {hi} → {'체결' if fills else '미체결'}")
    return fills


def _pp_feed_trades(code: str, venue: str) -> None:
    """최근 체결 목록에서 지난번 뒤에 새로 난 체결만 체결 계산에 넣는다(체결 시각 함께 — 주문 전 체결은 안 씀).
    12-03 QA: 현재가(15:19:59 마지막 체결)를 새 체결로 봐서 넥스트레이드 거래가 없던 15:34에 주문이 체결됨."""
    rows = kis.recent_trades(code, venue)
    if not rows:
        return
    now = paper.now_kst()
    nowh = now.strftime("%H%M%S")
    rows = [r for r in rows if r[0] <= nowh]             # 시각이 지금보다 뒤면 전날 기록 — 안 씀
    if not rows:
        return
    PAPER.mark(code, rows[0][1])
    key = (code, venue)
    prev = _pp_seen.get(key)
    lh, ln = prev or ((now - timedelta(seconds=60)).strftime("%H%M%S"), 0)   # 처음 보면 최근 1분만
    first = min(r[0] for r in rows)
    has_gap = bool(prev and first > lh)
    if has_gap and PAPER.open_orders(code):
        with _pp_lock:
            today = now.strftime("%Y-%m-%d")
            if _pp_gap["day"] != today:
                _pp_gap["day"], _pp_gap["count"] = today, 0
            _pp_gap["count"] += 1
        log.info(f"모의 조회 빈틈 {code} {venue} 지난 {lh} → 이번 가장 오래된 {first}")
    newest = rows[0][0]
    _pp_seen[key] = (newest, sum(1 for r in rows if r[0] == newest)) if newest != lh else (lh, max(ln, sum(1 for r in rows if r[0] == lh)))
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    same = 0
    for h, p, v in reversed(rows):                       # 오래된 것부터
        if h < lh:
            continue
        if h == lh:
            same += 1
            if same <= ln:
                continue
        at = day0 + int(h[:2]) * 3600 + int(h[2:4]) * 60 + int(h[4:6])
        PAPER.on_trade(code, venue, p, v, "cont", at=at)
    if has_gap and PAPER.has_open_limit(code, venue, now=now):
        _pp_fill_gap(code, venue, lh, first, now)


def _pp_rest_focus(code: str, venue: str) -> None:
    """보는 종목 호가·현재가를 조회해 화면에 넘기고, 웹소켓이 없으면 새로 난 체결로 체결 계산."""
    b = kis.book(code, venue)
    if b:
        _pp_on_data({"type": "book", "venue": venue, "code": code, "asks": b["asks"], "bids": b["bids"],
                     "total_ask": b["total_ask"], "total_bid": b["total_bid"], "hour": b.get("hour")})
    t = kis.price(code, venue)
    if t:
        prev = (_pp_q.get(code) or {}).get("trade") or {}
        dv = t["vol"] - prev["acml_vol"] if prev.get("acml_vol") and prev.get("venue") == venue else 0
        _pp_on_data({"type": "trade", "venue": venue, "code": code, "price": t["price"], "chg": t["chg"], "rate": t["rate"],
                     "open": t["open"], "high": t["high"], "low": t["low"], "vol": max(dv, 0), "acml_vol": t["vol"],
                     "side": "", "hour": paper.now_kst().strftime("%H%M%S"), "nofill": True})
    if not _pp_rt:                                        # 웹소켓이면 실시간 체결이 이미 들어옴
        _pp_feed_trades(code, venue)


def _paper_loop():
    """1초마다: 보는 종목 시세(웹소켓 구독 맞추기 또는 조회), 다른 종목 미체결 확인(10초), 동시호가·단일가 체결, 세션 종료 취소, 평가 기록."""
    global _pp_rt
    time.sleep(20)
    if not kis.enabled():
        log.info("모의투자: KIS 키 없음 — 시세 없이 계좌 조회만")
        return
    if _PP_WS:
        _pp_rt = kis.Realtime(_pp_on_data)
        threading.Thread(target=_pp_rt.run, daemon=True, name="kis-ws").start()
    last = {"focus": 0.0, "others": 0.0, "expire": 0.0, "equity": 0.0, "acct": 0.0, "held": 0.0, "held_fast": 0.0}
    while True:
        try:
            now = paper.now_kst()
            t = time.time()
            open_day = _pp_open_day()
            op = paper.open_sessions(now, open_day)
            with _pp_lock:
                f = dict(_pp_focus)
            code = f["code"] if t - f["at"] < 120 else None      # 2분 동안 화면이 안 보면 멈춤
            sess = f["session"] if f["session"] in op else (_pp_auto(code, now) if code else None)
            venue = _pp_feed_venue(sess)
            if _pp_rt:
                want = {(kis.TR_BOOK[venue], code), (kis.TR_TRADE[venue], code)} if code and op else set()
                fc = _flow_focus["code"] if t - _flow_focus["at"] < 90 else None   # 📊 수급 창이 보는 종목 — 실시간 프로그램매매 (11-28)
                if fc and op:
                    want.add((kis.TR_PGM, fc))
                _pp_rt.set_want(want)
                if code and op and t - last["focus"] > 30:       # 웹소켓이어도 30초마다 한 번 조회(놓친 값 보정)
                    last["focus"] = t
                    _pp_rest_focus(code, venue)
            elif code and t - last["focus"] >= (1.5 if op else 30):
                last["focus"] = t
                _pp_rest_focus(code, venue)
            # 보유 종목 최근 체결 — 몇 초마다 그 사이 난 체결을 받는다(손절이 사이 저가도 보게, 보고서5).
            # QA56 P2: KIS 조회는 한 잠금에 0.35초 간격이라 — 한 번에 최대 6종목씩 돌아가며, 다음까지 max(설정, 0.8초×이번 종목 수)
            # (동시호가 처리·보는 종목·봇 조회가 밀리지 않게), 봇이 손절을 보는 08:00~15:20에만
            if _PP_HELD_SEC and op and 800 <= now.hour * 100 + now.minute < 1520 and t - last["held_fast"] >= _pp_held_wait[0]:
                last["held_fast"] = t
                held = sorted({p["code"] for p in PAPER.state().get("positions") or []} - ({code} if code else set()))
                _pp_held_wait[0] = _PP_HELD_SEC
                if held:
                    k = _pp_held_wait[1] % len(held)
                    batch = (held[k:] + held[:k])[:6]
                    _pp_held_wait[1] = k + len(batch)
                    _pp_held_wait[0] = max(_PP_HELD_SEC, len(batch) * 0.8)   # 한 종목은 (종목 수/6)×이 간격마다
                    for h_code in batch:
                        hs = _pp_auto(h_code, now)
                        s_def = paper.SESSIONS.get(hs) if hs else None
                        if s_def and s_def[3] == "cont":
                            _pp_feed_trades(h_code, s_def[4])
            # 다른 종목 미체결 (연속 매매) — 10초마다 현재가로
            if t - last["others"] >= 10:
                last["others"] = t
                for o_code in PAPER.open_codes() - ({code} if code and op else set()):
                    effs = [paper.SESSIONS.get(PAPER.eff_session(o, now, open_day)) for o in PAPER.open_orders(o_code)]
                    kinds = {s[4] for s in effs if s and s[3] == "cont"}
                    for v in kinds:
                        _pp_feed_trades(o_code, v)               # 새로 난 체결만 (현재가를 체결로 보지 않음 — 12-03 QA)
            # 보유 종목 중 시세가 안 들어오는 것 — 30초마다 현재가만 받아 평가액에 반영
            if op and t - last["held"] >= 30:
                last["held"] = t
                for h_code in {p["code"] for p in PAPER.state().get("positions") or []}:
                    if t - PAPER.last_at.get(h_code, 0) < 25:       # 실시간·미체결 확인으로 방금 받은 종목
                        continue
                    fv = _pp_feed_venue(_pp_auto(h_code, now) or "regular")
                    pr = kis.price(h_code, fv) or kis.price(h_code, "J")
                    if pr and pr.get("price"):
                        PAPER.mark(h_code, pr["price"])
            # 동시호가: 9시 시가·15시 30분 종가로 (5분 동안 시도)
            # 시가는 정해지기 전엔 0으로 와서 기다리면 되지만, 현재가는 15:30:00~15:30:0x 동안 아직 15:20 직전 값이다.
            # → 종가는 KRX 최근 체결 시각이 15:30:00 이후(15:40 전)로 찍힌 뒤에만 그 가격으로 (11-27 QA ❌ 수정)
            m = now.hour * 60 + now.minute
            for kind, lo in (("auc_open", 540), ("auc_close", 930)):
                if lo <= m < lo + 5:
                    for o_code in {o["code"] for o in PAPER.open_orders() if o["session"] in (kind, paper.AUTO)}:
                        if kind == "auc_open":
                            pr = kis.price(o_code, "J")
                            px = pr.get("open") if pr else 0
                        else:
                            lt = kis.last_trade(o_code, "J")
                            px = lt[1] if lt and "153000" <= lt[0] < "154000" else 0
                        if px:
                            PAPER.on_trade(o_code, "J", px, 0, "open" if kind == "auc_open" else "close")
            if t - last["expire"] >= 30:
                last["expire"] = t
                if PAPER.expire(now, open_day):
                    _pp_emit("paper_acct", PAPER.state())
            if op and t - last["acct"] >= 5:                 # 보유 종목 평가액이 시세를 따라가게 5초마다 계좌 보내기
                last["acct"] = t
                st = PAPER.state()
                if st.get("positions"):
                    _pp_emit("paper_acct", st)
            if op and t - last["equity"] >= 300:
                last["equity"] = t
                if not PAPER.snapshot_equity():
                    log.warning("모의투자: 보유 종목 시세가 오래돼 평가 기록을 건너뜀")
        except Exception as e:
            log.warning(f"모의투자 루프 오류: {e}")
        time.sleep(1)


def _pp_post_ok() -> bool:
    """주문·리셋은 우리 화면에서만 (다른 사이트가 몰래 보내는 요청 방지 — 사용자 정의 헤더는 다른 출처에서 못 붙임)."""
    return request.headers.get("X-StockView") == "paper"


def _pp_sessions_now() -> list[dict]:
    op = paper.open_sessions(paper.now_kst(), _pp_open_day())
    return [{"id": k, "name": paper.SESSIONS[k][0], "kind": paper.SESSIONS[k][3], "end": paper.SESSIONS[k][2]} for k in op]


@socketio.on("paper_watch")
def _on_paper_watch(data):
    if request.sid not in _owner_sids:     # 손님은 모의투자 없음
        return
    d = data or {}
    code = df.kr_code(str(d.get("code") or "")) or None
    with _pp_lock:
        _pp_focus.update(code=code, name=str(d.get("name") or "")[:40], session=d.get("session") or None, at=time.time())


# ── 내 데이터 서버 저장 (11-29, 🌐 어디서든 쓰고 개발하기 2단계) ─────────────────
# 관심종목·포트폴리오·북마크·알림·그리기·프리셋을 집 서버 data/user.sqlite에 — 어느 기기·주소에서 열어도 같게. 11-29부터 사람별(current_user).
# 화면은 지금처럼 localStorage를 읽고 쓰고, main.js가 아래 키만 서버와 맞춘다(키·형식 그대로). 화면 설정(탭·접힘·테마)은 기기별.
# 작업 PC 5001(사용자 메인)은 집 서버로 그대로 넘긴다. 시험 서버(5002~)는 자기 파일(STOCKVIEW_USER_DB)이라 실제 데이터를 안 건드린다.
USER_DB = os.environ.get("STOCKVIEW_USER_DB") or os.path.join(os.path.dirname(__file__), "data", "user.sqlite")
USER_KEYS = {
    "stockview_watchlist", "stockview_watchlist_groups", "stockview_watchlist_group_names", "stockview_watchlist_notes",
    "stockview_portfolio", "stockview_portfolio_groups", "stockview_portfolio_group_names", "stockview_portfolio_notes",
    "pt_history", "stockview_news_bookmarks", "stockview_price_alerts", "stockview_chart_drawings", "sc_presets",
}
_USER_MAX = 4_000_000          # 키 하나 최대 글자 수 (차트 그리기가 가장 큼)
_USER_HIST_KEEP = 30           # 키마다 이전 값 30개 보관 — 실수로 지웠을 때 되살리기용
_user_lock = threading.Lock()


def _user_remote() -> str | None:
    """이 서버가 내 데이터를 집 서버로 넘기는지. 집 서버 자신(주소 파일 없음)·시험 서버(5002~)는 None."""
    if os.environ.get("STOCKVIEW_USER_DB"):
        return None
    if os.environ.get("PORT", "5001") != "5001" and os.environ.get("STOCKVIEW_USER_HOME") != "1":
        return None
    return _home_base()


def _user_con():
    """사람별 칸 ukv(uid, key) — uid는 'owner'(관리자) 또는 손님 이메일 (11-29). 예전 한 벌짜리 kv는 관리자 것으로 한 번 옮긴다."""
    con = sqlite3.connect(USER_DB, timeout=10)
    con.execute("CREATE TABLE IF NOT EXISTS ukv (uid TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, ts INTEGER NOT NULL, dev TEXT,"
                " PRIMARY KEY (uid, key))")
    con.execute("CREATE TABLE IF NOT EXISTS hist (key TEXT, value TEXT, ts INTEGER, dev TEXT)")
    if "uid" not in [r[1] for r in con.execute("PRAGMA table_info(hist)")]:
        con.execute("ALTER TABLE hist ADD COLUMN uid TEXT NOT NULL DEFAULT 'owner'")
    if con.execute("SELECT name FROM sqlite_master WHERE name='kv'").fetchone():
        with con:
            con.execute("INSERT OR IGNORE INTO ukv SELECT 'owner', key, value, ts, dev FROM kv")
            con.execute("ALTER TABLE kv RENAME TO kv_old_single")      # 지우지 않고 이름만 (되돌리기용)
    return con


@app.route("/api/user-data")
def user_data_get():
    """저장된 내 데이터 전부 {key: {value, ts}} — ts는 서버가 마지막으로 받은 시각(ms)."""
    base = _user_remote()
    if base:
        try:
            r = requests.get(f"{base}/api/user-data", timeout=8)
            return (r.content, r.status_code, {"Content-Type": "application/json"})
        except Exception as e:
            return jsonify({"error": f"집 서버 연결 실패: {e}"[:200]}), 503
    uid = current_user()["uid"]
    with _user_lock, closing(_user_con()) as con:
        rows = con.execute("SELECT key, value, ts FROM ukv WHERE uid=?", (uid,)).fetchall()
    return jsonify({"keys": {k: {"value": v, "ts": t} for k, v, t in rows if k in USER_KEYS}, "uid": uid,
                    "now": int(time.time() * 1000)})


@app.route("/api/user-data/<key>", methods=["PUT"])
def user_data_put(key: str):
    """한 키 저장. body {value: 문자열(JSON), base: 이 기기가 마지막으로 본 ts}.
    base보다 서버 값이 새로우면(다른 기기가 먼저 바꿈) {conflict, value, ts} → 브라우저가 합쳐서 다시 보낸다."""
    if key not in USER_KEYS:
        return jsonify({"error": "저장하지 않는 키"}), 400
    base = _user_remote()
    if base:
        try:
            r = requests.put(f"{base}/api/user-data/{key}", json=request.get_json(silent=True),
                             headers={"X-SV-Device": request.headers.get("X-SV-Device", "")}, timeout=8)
            return (r.content, r.status_code, {"Content-Type": "application/json"})
        except Exception as e:
            return jsonify({"error": f"집 서버 연결 실패: {e}"[:200]}), 503
    body = request.get_json(silent=True) or {}
    value, seen = body.get("value"), int(body.get("base") or 0)
    if not isinstance(value, str) or len(value) > _USER_MAX:
        return jsonify({"error": "값이 문자열이 아니거나 너무 큼"}), 400
    try:
        json.loads(value)
    except ValueError:
        return jsonify({"error": "JSON 아님"}), 400
    dev = (request.headers.get("X-SV-Device") or "")[:40]
    uid = current_user()["uid"]
    with _user_lock, closing(_user_con()) as con, con:
        cur = con.execute("SELECT value, ts FROM ukv WHERE uid=? AND key=?", (uid, key)).fetchone()
        if cur and cur[1] > seen:
            if cur[0] == value:
                return jsonify({"ts": cur[1], "same": True})
            return jsonify({"conflict": True, "value": cur[0], "ts": cur[1]})   # 200으로 — 409면 브라우저 콘솔에 오류로 찍힘
        if cur and cur[0] == value:
            return jsonify({"ts": cur[1], "same": True})
        ts = max(int(time.time() * 1000), (cur[1] + 1) if cur else 0)
        if cur:
            con.execute("INSERT INTO hist (key, value, ts, dev, uid) VALUES (?,?,?,?,?)", (key, cur[0], cur[1], dev, uid))
            con.execute("DELETE FROM hist WHERE uid=? AND key=? AND rowid NOT IN"
                        " (SELECT rowid FROM hist WHERE uid=? AND key=? ORDER BY ts DESC LIMIT ?)", (uid, key, uid, key, _USER_HIST_KEEP))
        con.execute("INSERT OR REPLACE INTO ukv VALUES (?,?,?,?,?)", (uid, key, value, ts, dev))
    return jsonify({"ts": ts})


@app.route("/api/paper/state")
def paper_state_api():
    st = PAPER.state()
    for p in st.get("positions") or []:            # 넥스트 종목인지(이미 알면) — 봇이 08:00 첫 판단부터 조회 없이 (보고서5)
        v = cache.get_fresh(f"pp_nx_{p['code']}")
        p["nxt"] = None if v is None else bool(v)
    st.update(sessions=_pp_sessions_now(), default_session=_pp_default_session(), now=paper.now_kst().strftime("%Y-%m-%d %H:%M:%S"),
              all_sessions=[{"id": k, "name": v[0], "start": v[1], "end": v[2], "kind": v[3]} for k, v in paper.SESSIONS.items()],
              feed="실시간" if _pp_rt else "1.5초 조회", feed_status=_pp_rt.status if _pp_rt else ("KIS 연결" if kis.enabled() else "KIS 키 없음"))
    return jsonify(st)


@app.route("/api/paper/quote/<code>")
def paper_quote_api(code):
    """종목 첫 화면용 스냅숏: 현재가·호가·최근 체결 + 넥스트레이드 거래 여부. 이 종목을 '보는 종목'으로."""
    c = df.kr_code(code)
    sess = request.args.get("session") or None
    with _pp_lock:
        _pp_focus.update(code=c, name=request.args.get("name", "")[:40], session=sess, at=time.time())
    if not kis.enabled():
        return jsonify({"code": c, "error": "KIS 키 없음"})
    q = _pp_q.get(c) or {}
    venue = _pp_feed_venue(sess if sess in paper.SESSIONS else _pp_auto(c))
    if not q.get("book") or time.time() - q["book"].get("at", 0) > 10 or q["book"].get("venue") != venue:
        _pp_rest_focus(c, venue)
        q = _pp_q.get(c) or {}
    pr = kis.price(c, "J") or {}
    return jsonify({"code": c, "venue": venue, "book": q.get("book"), "trade": q.get("trade"), "ticks": list(q.get("ticks") or []),
                    "price": pr, "nxt": _pp_nxt(c), "phase": _pp_phase(c)})


@app.route("/api/paper/order", methods=["POST"])
def paper_order_api():
    if not _pp_post_ok():
        return jsonify({"error": "허용되지 않은 요청"}), 403
    d = request.get_json(silent=True) or {}
    c = df.kr_code(str(d.get("code") or ""))
    sess = d.get("session") or paper.AUTO
    if not c:
        return jsonify({"error": "종목을 고르세요"}), 400
    nx = _pp_nxt_known(c)
    pr = kis.price(c, "J") if nx is not None else None
    if not pr:                                                # 시세 없이 받으면 거래소·가격 범위를 틀리게 정함 (11-30)
        return jsonify({"error": "지금 시세를 받지 못해 주문을 받을 수 없어요. 잠시 뒤 다시 해 주세요"}), 503
    eff = _pp_auto(c) if sess == paper.AUTO else sess
    venue = _pp_feed_venue(eff)
    q = _pp_q.get(c) or {}
    t0 = time.time()
    fresh = lambda x, age: bool(x) and x.get("venue") == venue and (x.get("at", 0) >= t0 or t0 - x.get("at", 0) <= age)
    if not (fresh(q.get("book"), 5) and fresh(q.get("trade"), 35)):   # 실시간은 체결이 뜸할 수 있어 35초(30초마다 보정 조회)
        _pp_rest_focus(c, venue)
        q = _pp_q.get(c) or {}
    book = q.get("book") if fresh(q.get("book"), 5) else {}
    last = q["trade"].get("price") if fresh(q.get("trade"), 35) else None
    if eff in paper.SESSIONS and paper.SESSIONS[eff][3] == "cont" and not (book and last):
        return jsonify({"error": "지금 호가를 받지 못해 주문을 받을 수 없어요. 잠시 뒤 다시 해 주세요"}), 503
    quote = {"price": last or pr.get("price"), "prev_close": pr.get("prev_close"),
             "close": pr.get("price"), "upper": pr.get("upper"), "lower": pr.get("lower"),
             "asks": book.get("asks") or [], "bids": book.get("bids") or []}
    if venue == "NX" and not nx:
        return jsonify({"error": "넥스트레이드에서 거래하지 않는 종목이에요"}), 400
    etp = _pp_etp(c)
    if etp is None and eff in ("after", "post_close"):           # ETF·ETN인지 모르면 애프터마켓 주문을 받지 않음
        return jsonify({"error": "종목 정보를 불러오는 중이에요. 잠시 뒤 다시 해 주세요"}), 503
    try:
        nm = str(d.get("name") or "").strip() or next((x.get("name") for x in (cache.get("kr_stocks") or []) if x.get("code") == c), "") or c
        o = PAPER.place(c, nm[:40], str(d.get("side")), str(d.get("otype") or "limit"),
                        d.get("price"), int(d.get("qty") or 0), sess, quote, open_day=_pp_open_day(), nxt=nx, etp=bool(etp))
    except (paper.PaperError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    st = PAPER.state()
    _pp_emit("paper_acct", st)
    return jsonify({"order": o, "state": st})


@app.route("/api/paper/cancel", methods=["POST"])
def paper_cancel_api():
    if not _pp_post_ok():
        return jsonify({"error": "허용되지 않은 요청"}), 403
    try:
        o = PAPER.cancel(int((request.get_json(silent=True) or {}).get("id") or 0))
    except (paper.PaperError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    st = PAPER.state()
    _pp_emit("paper_acct", st)
    return jsonify({"order": o, "state": st})


@app.route("/api/paper/reset", methods=["POST"])
def paper_reset_api():
    """지금 회차를 끝내고(결과는 회차 기록에 남김) 새 시작 금액으로 새 회차."""
    if not _pp_post_ok():
        return jsonify({"error": "허용되지 않은 요청"}), 403
    try:
        PAPER.new_round(int((request.get_json(silent=True) or {}).get("amount") or 0))
    except (paper.PaperError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    st = PAPER.state()
    _pp_emit("paper_acct", st)
    return jsonify({"state": st, "rounds": PAPER.rounds()})


@app.route("/api/paper/rounds")
def paper_rounds_api():
    return jsonify(PAPER.rounds())


@app.route("/api/cond-search")
def cond_search_api():
    """🎯 조건검색 — 프리셋·최근 결과·준비 상태 (11-26). 검색을 안 하는 서버는 집 서버 결과를 받아 보여준다."""
    if not _COND_ON:
        d = _home_json("/api/cond-search", {}, "home_cond", "presets")
        if d:
            return jsonify(d)
        return jsonify({**cs.state(), "off": True})
    return jsonify(cs.state())


@app.route("/api/cond-search/history")
def cond_search_history_api():
    days = min(max(int(request.args.get("days", 20) or 20), 1), 120)
    preset = request.args.get("preset") or None
    if not _COND_ON:
        d = _home_json("/api/cond-search/history", {"days": days, "preset": preset or ""}, f"home_cond_hist_{preset}_{days}", None)
        if d is not None:
            return jsonify(d)
    return jsonify(cs.history(preset, days))


_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@app.route("/api/cond-analysis/export")
def cond_analysis_export_api():
    """신호 분석 원자료 내려받기 (주인만, 12-06 결정 012).
    kind=snaps|outcomes → CSV (from·to 날짜, 없으면 전부) · kind=scans|bars&day=YYYY-MM-DD → 그날 원본 gz."""
    kind = request.args.get("kind", "")
    if kind in ("scans", "bars"):
        day = request.args.get("day", "")
        if not _DAY_RE.match(day):
            return jsonify({"error": "day=YYYY-MM-DD"}), 400
        d, name = (cs.SCANS_DIR, f"{day}.jsonl.gz") if kind == "scans" else (cs.BARS_DIR, f"{day}.json.gz")
        if not os.path.isfile(os.path.join(d, name)):
            return jsonify({"error": "없음"}), 404
        return send_from_directory(d, name, as_attachment=True, mimetype="application/gzip")
    if kind not in ("snaps", "outcomes"):
        return jsonify({"error": "kind=snaps|outcomes|scans|bars"}), 400
    lo, hi = request.args.get("from", "0000-00-00"), request.args.get("to", "9999-99-99")
    if not (_DAY_RE.match(lo) or lo == "0000-00-00") or not (_DAY_RE.match(hi) or hi == "9999-99-99"):
        return jsonify({"error": "from·to=YYYY-MM-DD"}), 400
    import csv
    import io
    with cs._db() as con:
        cur = con.execute(f"SELECT * FROM {kind} WHERE day BETWEEN ? AND ? ORDER BY day, preset, code", (lo, hi))
        cols = [c[0] for c in cur.description]
        rows = cur.fetchall()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    w.writerows(rows)
    resp = app.response_class("\ufeff" + buf.getvalue(), mimetype="text/csv; charset=utf-8")
    resp.headers["Content-Disposition"] = f"attachment; filename=cond_{kind}_{lo[:10]}_{hi[:10]}.csv"
    return resp


@app.route("/api/sys-disk")
def sys_disk_api():
    """디스크 여유 + 조건검색 원자료 크기 (주인만, 감시 CT 자동 점검이 읽음 — 12-06)."""
    return jsonify(cs.disk_info())


def _macro_item(hist: list, freq: str, yoy: bool = False) -> dict:
    """시계열 → {last, date, w1, m1(변화), lo, hi(1년 범위), spark:[값]}. yoy면 전년 같은 달 대비 %로 바꾼 뒤."""
    if yoy:
        hist = [(hist[i][0], round((hist[i][1] / hist[i - 12][1] - 1) * 100, 2)) for i in range(12, len(hist))]
    if not hist:
        return {}
    vals = [v for _, v in hist]
    last = vals[-1]
    k1, k2, ky = (5, 21, 252) if freq in ("d", "D") else (None, 1, 12)   # 월간 지표는 1주 변화 없음
    year = vals[-ky:]
    step = max(1, len(year) // 60)
    return {"last": last, "date": hist[-1][0], "w1": round(last - vals[-1 - k1], 3) if k1 and len(vals) > k1 else None,
            "m1": round(last - vals[-1 - k2], 3) if len(vals) > k2 else None,
            "lo": min(year), "hi": max(year), "spark": year[::step][-60:], "hist": [[d, v] for d, v in hist]}


# 차트 탭에서 열 수 있는 지표 → 시세 종목 (11-25). 나머지는 매크로 창 안에서 3년 그래프를 펼친다
MACRO_CHART = {"DGS10": "^TNX", "VIXCLS": "^VIX", "DTWEXBGS": "DX-Y.NYB", "DCOILWTICO": "CL=F", "731Y001": "KRW=X"}


@app.route("/api/macro-series/<sid>")
def macro_series_api(sid):
    """매크로 지표 하나의 약 3년 시계열 [[날짜, 값]] — /api/macro가 받아 둔 것을 쓴다."""
    hist = ((_macro_full() or {}).get("hist") or {}).get(sid)
    return jsonify(hist or [])


MACRO_FILE = os.path.join(os.path.dirname(__file__), "data", "macro_cache.json")
# 매크로 지표 ↔ 홈 지수 실시간 시세 (보고서6) — FRED·ECOS는 하루~일주일 늦은 값이라 지금 시세를 옆에 같이.
# 달러 지수 DTWEXBGS(넓은 달러, 약 120)는 DXY(약 100)와 다른 지수라 넣지 않는다
MACRO_LIVE = {"VIXCLS": "VIX", "DGS10": "10Y Yield", "DCOILWTICO": "WTI Crude", "731Y001": "USD/KRW"}
_macro_lock = threading.Lock()


def _build_macro(prev: dict | None = None) -> dict | None:
    """FRED·ECOS를 받아 매크로 묶음을 만든다. 지표 하나를 못 받으면 지난 값(prev)을 그대로 — 창이 비지 않게 (보고서6)."""
    old = {x["id"]: x for x in (prev or {}).get("items") or []}
    old_hist = (prev or {}).get("hist") or {}
    items, hist = [], {}
    src = [(sid, name, unit, desc, risk, "FRED", "미국", lambda sid=sid, freq=freq: _macro_item(df.fetch_fred(sid), freq, yoy=(sid == "CPIAUCSL")))
           for sid, name, unit, freq, desc, risk in df.MACRO_FRED]
    src += [(code, name, unit, desc, "up" if code == "731Y001" else "", "ECOS", "한국", lambda code=code, item=item, cyc=cyc: _macro_item(df.fetch_ecos(code, item, cyc), "d"))
            for code, item, cyc, name, unit, desc in df.MACRO_ECOS]
    for sid, name, unit, desc, risk, s_name, group, get in src:
        try:
            it = get()
        except Exception as e:
            log.warning(f"매크로 {sid} 받기 실패: {e}")
            it = None
        if it:
            hist[sid] = it.pop("hist")
            items.append(dict(it, id=sid, name=name, unit=unit, desc=desc, risk=risk, src=s_name, group=group, chart=MACRO_CHART.get(sid)))
        elif sid in old:
            items.append(dict(old[sid], stale=True))       # 못 받음 — 지난 값 (화면에 기준일이 그대로 보임)
            if sid in old_hist:
                hist[sid] = old_hist[sid]
    if not items:
        return None
    # 한눈에 위험 신호 (일반적인 기준 — 투자 조언 아님)
    g = {x["id"]: x for x in items}
    flags = []
    if g.get("T10Y2Y", {}).get("last", 1) < 0:
        flags.append("장단기 금리차 역전")
    if g.get("VIXCLS", {}).get("last", 0) >= 25:
        flags.append(f"VIX {g['VIXCLS']['last']:.1f} (불안)")
    if g.get("BAMLH0A0HYM2", {}).get("last", 0) >= 5:
        flags.append("하이일드 스프레드 5%p 이상")
    return {"items": items, "flags": flags, "at": int(time.time()), "hist": hist}


def _macro_load_file() -> dict | None:
    try:
        with open(MACRO_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if d.get("items") else None
    except (OSError, ValueError):
        return None


def refresh_macro() -> dict | None:
    """1시간마다 서버가 미리 받아 두고 파일에도 저장 — 창은 받아 둔 것만 보여 줘 항상 바로 뜬다 (보고서6).
    서버를 다시 켜도 파일에서 바로 읽고, 받기에 실패하면 지난 값을 그대로 둔다."""
    with _macro_lock:
        prev = cache.get("macro_full") or _macro_load_file()
        if prev and time.time() - (prev.get("at") or 0) < 60:   # QA57 R2: 잠금을 기다리는 동안 방금 다른 요청이 받음
            return prev
        d = _build_macro(prev)
        if not d:
            if not prev:
                cache.set("macro_fail", True, ttl=600)          # QA57 R1: 처음+전부 실패는 10분 기억 — 요청마다 13개를 다시 기다리지 않게
            return prev
        cache.set("macro_full", d, ttl=7 * 24 * 3600)
        try:
            tmp = MACRO_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False)
            os.replace(tmp, MACRO_FILE)
        except OSError as e:
            log.warning(f"매크로 파일 저장 실패: {e}")
        return d


def _macro_full() -> dict | None:
    d = cache.get("macro_full")
    if d is None:
        d = _macro_load_file()
        if d:
            cache.set("macro_full", d, ttl=7 * 24 * 3600)
            threading.Thread(target=refresh_macro, daemon=True).start()   # 파일 값 먼저 보여 주고 뒤에서 새로
        elif not cache.get_fresh("macro_fail"):
            d = refresh_macro()                                            # 처음 한 번만 기다림 (실패면 10분은 다시 안 기다림)
    return d


@app.route("/api/macro")
def macro_api():
    """매크로 지표 — 미국 FRED(금리·장단기 금리차·VIX·하이일드 스프레드·달러·유가·CPI·실업률)·한국 ECOS(기준금리·국고채·원달러).
    서버가 1시간마다 미리 받아 둔 것(파일에도 저장)을 바로 준다 + 실시간 시세가 있는 지표는 지금 값(live) (보고서6)."""
    d = _macro_full()
    if not d:
        return jsonify({"items": [], "flags": [], "at": 0})
    idx = {x.get("name"): x for x in (cache.get("indices") or []) if isinstance(x, dict)}
    items = []
    for x in d["items"]:
        x = dict(x)
        lv = idx.get(MACRO_LIVE.get(x["id"], ""))
        if lv and lv.get("value") is not None:
            x["live"] = {"value": lv["value"], "change": lv.get("change"), "change_pct": lv.get("change_pct")}
        items.append(x)
    return jsonify({"items": items, "flags": d.get("flags") or [], "at": d.get("at")})


# ── 미국 종목 실적 (11-25) ─────────────────────────────────────────────────────
def _earn_reaction(bars: list, day: str, hour: str) -> dict:
    """실적 발표 주가 반응 — 장 후(amc): 발표일 종가 → 다음 거래일 종가, 장 전(bmo): 전 거래일 종가 → 발표일 종가,
    모름: 전 거래일 종가 → 다음 거래일 종가(이틀 창). 5일 반응은 기준 종가 → 5거래일 뒤 종가."""
    days = [str(b.get("time"))[:10] for b in bars]
    if not days or day > days[-1]:
        return {}
    i = next((k for k, d in enumerate(days) if d >= day), None)   # 발표일(또는 그 뒤 첫 거래일)
    if i is None:
        return {}
    on = days[i] == day
    if hour == "amc" and on:
        b, a = i, i + 1
    elif hour == "bmo" and on:
        b, a = i - 1, i
    else:
        b, a = i - 1, (i + 1 if on else i)
    if b < 0 or a >= len(bars):
        return {}
    base = bars[b]["close"]
    out = {"r1": round((bars[a]["close"] / base - 1) * 100, 2)}
    if a + 4 < len(bars):
        out["r5"] = round((bars[a + 4]["close"] / base - 1) * 100, 2)
    return out


@app.route("/api/earnings-stock/<ticker>")
def earnings_stock_api(ticker):
    """미국 종목 실적 한눈에 — 다음 발표일(남은 일수·장 전/후), 분기·연간 EPS 예상, 최근 4분기 서프라이즈와 발표 뒤 주가 반응,
    요약(예상 상회 횟수·평균 반응). 6시간 캐시. 발표 결과는 events 표에도 쌓는다."""
    raw = ticker.strip()
    if raw.upper().endswith((".KS", ".KQ")):
        return jsonify(_kr_earnings_stock(raw.upper()))
    t = _canon_us_ticker(raw)
    key = f"earn_stock_{t}"
    hit = cache.get_fresh(key)
    if hit is not None:
        return jsonify(hit)
    cal = df.fetch_finnhub_earnings_hist(t)
    nq = df.fetch_nasdaq_eps(t)
    today = date.today().isoformat()
    nxt = next((x for x in cal if x["date"] >= today), None)
    hours = {x["date"]: x["hour"] for x in cal}
    hist = {x["date"]: {"date": x["date"], "period": x["period"], "eps": x["eps"], "est": x["est"], "pct": x["pct"]} for x in nq["surprise"]}
    for x in cal:   # Finnhub에만 있는 최근 결과
        if x["date"] < today and x["eps_act"] is not None and x["date"] not in hist and x["eps_est"]:
            hist[x["date"]] = {"date": x["date"], "period": f"{x['year']} Q{x['quarter']}", "eps": x["eps_act"], "est": round(x["eps_est"], 2),
                               "pct": round((x["eps_act"] / x["eps_est"] - 1) * 100, 2) if x["eps_est"] else None}
    rows = sorted(hist.values(), key=lambda x: x["date"], reverse=True)[:8]
    bars = _chart_rows(t, "2y", "1d", None)
    for r in rows:
        r["hour"] = hours.get(r["date"], "")
        r.update(_earn_reaction(bars, r["date"], r["hour"]))
    beats = [r for r in rows if r.get("pct") is not None and r["pct"] > 0]
    reacts = [r["r1"] for r in rows if r.get("r1") is not None]
    out = {"ticker": t, "market": "US", "next": None, "quarterly": nq["quarterly"], "yearly": nq["yearly"], "history": rows,
           "summary": {"n": len([r for r in rows if r.get("pct") is not None]), "beats": len(beats),
                       "avg_abs_move": round(sum(abs(x) for x in reacts) / len(reacts), 2) if reacts else None,
                       "avg_move_beat": round(sum(r["r1"] for r in beats if r.get("r1") is not None) / max(1, len([r for r in beats if r.get("r1") is not None])), 2) if beats else None}}
    if nxt:
        out["next"] = {"date": nxt["date"], "hour": nxt["hour"], "days": (date.fromisoformat(nxt["date"]) - date.today()).days,
                       "eps_est": nxt["eps_est"], "rev_est": nxt["rev_est"]}
    try:   # 이벤트 기록 (이미 있으면 반응 값만 갱신)
        evs = [("us_earn", t, r["date"], json.dumps({k: r.get(k) for k in ("period", "eps", "est", "pct", "hour", "r1", "r5")})) for r in rows]
        if evs:
            with _na_lock, closing(_na_db()) as con:
                con.executemany("INSERT OR REPLACE INTO events VALUES (?,?,?,?)", evs)
                con.commit()
    except sqlite3.Error as e:
        log.warning(f"실적 이벤트 저장 실패: {e}")
    cache.set(key, out, ttl=6 * 3600 if (rows or nxt) else 1800)
    return jsonify(out)


def _kr_earnings_stock(t: str) -> dict:
    """국내 종목 실적·공시 — 최근 잠정실적(매출·영업이익·순이익과 증감률, 공시 뒤 주가 반응), 분기 실적 추이(정기보고서),
    최근 180일 주요 공시(호재·악재·중립), 다음 IR 일정(네이버). 6시간 캐시(공시 목록은 바로 반영)."""
    key = f"kr_earn_{t}"
    base = cache.get_fresh(key)
    if base is None:
        code = df.kr_code(t)
        corp = df.load_dart_corp_map().get(code)
        quarterly = df.fetch_dart_quarterly(corp) if corp else []
        ir = None
        try:
            d = requests.get(f"https://m.stock.naver.com/api/stock/{code}/integration", headers={"User-Agent": "Mozilla/5.0"}, timeout=10).json()
            ir = d.get("irScheduleInfo") or None
        except Exception:
            pass
        base = {"quarterly": quarterly[-8:], "ir": ir}
        cache.set(key, base, ttl=6 * 3600)
    since = (date.today() - timedelta(days=400)).isoformat()
    prelim = [r for r in _dart_rows("WHERE tk = ? AND kind = 'prelim' AND day >= ?", (t, since), 12) if r["data"]][:6]
    for r in prelim:
        r.update(_kr_reaction(t, r["day"]))
    discl = _dart_rows("WHERE tk = ? AND kind != 'prelim' AND day >= ?", (t, (date.today() - timedelta(days=180)).isoformat()), 30)
    return {"ticker": t, "market": "KR", "prelim": prelim, "quarterly": base["quarterly"], "disclosures": discl, "ir": base["ir"]}


@app.route("/api/earnings-soon")
def earnings_soon_api():
    """실적 발표가 가까운 미국 종목 {티커: {date, time, days}} — 이번 주·다음 주 캘린더(Nasdaq)에서 오늘 이후. D-n 배지용."""
    today = date.today()
    out = {}
    for x in cache.get("earnings") or []:
        try:
            d = date.fromisoformat(x["date"])
        except (ValueError, KeyError):
            continue
        if d >= today and x["symbol"] not in out:
            out[x["symbol"].replace(".", "/")] = {"date": x["date"], "time": x.get("time"), "days": (d - today).days}
    return jsonify(out)


@app.route("/api/reports-feed")
def reports_feed_api():
    """뉴스 탭 🏦 증권사 리포트 목록 — 텔레그램·네이버 리서치·한경을 합쳐. ?days=7&src=tg|naver|hk&cat=company|industry|market|economy&q="""
    days = max(1, min(int(request.args.get("days") or 7), 90))
    src, cat, q = (request.args.get("src") or ""), (request.args.get("cat") or ""), (request.args.get("q") or "").strip()
    home = _home_json("/api/reports-feed", {"days": days, "src": src, "cat": cat, "q": q}, f"rf_home_{days}_{src}_{cat}_{q}", None)
    if home is not None:
        return jsonify(home)
    return jsonify(_feed_rows(days, src=src, cat=cat, q=q))


@app.route("/api/report-digest")
def report_digest_api():
    """📋 오늘의 리포트 정리 (11-24, 규칙 기반·무료). ?date=YYYY-MM-DD(한국 날짜, 기본 오늘).
    목표가 상향·하향·신규(리포트 문구 또는 같은 증권사의 이전 목표가와 비교) · 의견 변경 · 업종 의견 · 많이 다뤄진 종목 · 증권사별 건수."""
    from zoneinfo import ZoneInfo
    day = (request.args.get("date") or datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d"))[:10]
    home = _home_json("/api/report-digest", {"date": day}, f"rd_home_{day}", "date")
    if home is not None:
        return jsonify(home)
    items = _feed_rows(1, day=day, limit=1000)
    prices = {x["ticker"]: x.get("price") for x in (cache.get("kr_stocks") or [])}
    prices.update({x["ticker"]: x.get("price") for x in (cache.get("stocks") or [])})
    # 같은 증권사·종목의 이전 목표가·의견 (그날 이전, 최근 1년)
    prev = {}
    if os.path.exists(NEWS_ARCHIVE_DB):
        with _na_lock, closing(_na_db()) as con:
            for broker, tk, target, opinion, d in con.execute(
                    "SELECT broker, tk, target, opinion, day FROM reports WHERE tk != '' AND day < ? AND day >= ? ORDER BY day",
                    (day, (datetime.strptime(day, "%Y-%m-%d") - timedelta(days=365)).strftime("%Y-%m-%d"))):
                k = (df.broker_key(broker), tk)
                cur = prev.get(k, {})
                prev[k] = {"target": target or cur.get("target"), "opinion": opinion or cur.get("opinion")}
    # 같은 증권사·같은 종목 리포트는 하나로 합친다 — 목표가·의견은 한경 > 네이버 > 텔레그램, 변화 문구(상향·하향·신규)는 있는 출처에서
    rank = {"hk": 0, "naver": 1, "tg": 2}
    merged = {}
    for p in sorted(items, key=lambda x: rank.get(x["src"], 3)):
        if not (p["single"] and p["stocks"]):
            continue
        k = (p["bkey"], p["stocks"][0]["ticker"])
        m = merged.get(k)
        if m is None:
            merged[k] = dict(p)
            continue
        for f in ("target", "cur", "opinion", "chg", "url"):
            if not m.get(f) and p.get(f):
                m[f] = p[f]
        if m.get("chg") in (None, "keep") and p.get("chg") in ("up", "down", "new"):
            m["chg"] = p["chg"]
    rows = []
    for (bk, tk), p in merged.items():
        k = (bk, tk)
        pv = prev.get(k, {})
        chg = p["chg"]
        if chg in (None, "keep") and p["target"] and pv.get("target"):
            chg = "up" if p["target"] > pv["target"] * 1.001 else "down" if p["target"] < pv["target"] * 0.999 else chg
        price = prices.get(tk)
        rows.append({"ticker": tk, "name": p["stocks"][0]["name"], "broker": p["broker"], "src": p["src"], "title": p["title"],
                     "opinion": p["opinion"], "prev_opinion": pv.get("opinion"), "target": p["target"], "prev_target": pv.get("target"),
                     "cur": p["cur"] or "KRW", "chg": chg, "price": price, "url": p["url"],
                     "upside": round((p["target"] / price - 1) * 100, 1) if p["target"] and price and 0.3 <= p["target"] / price <= 5 else None})
    by = lambda c: sorted([r for r in rows if r["chg"] == c], key=lambda r: -(r["upside"] or -999))
    op_changes = [r for r in rows if r["opinion"] and r["prev_opinion"] and r["opinion"] != r["prev_opinion"]]
    industry = []
    for p in items:
        m = re.search(r"([가-힣A-Za-z/·&\s]{2,20})\s*\(\s*(Overweight|Neutral|Underweight|비중\s*확대|중립|비중\s*축소|Positive|Negative)\s*\)", p["title"], re.I)
        if p["cat"] == "industry" or m:
            industry.append({"title": p["title"], "broker": p["broker"], "src": p["src"], "url": p["url"],
                             "sector": m.group(1).strip() if m else "", "view": (m.group(2) if m else "")})
    cnt = {}
    for p in items:
        for st in p["stocks"]:
            c = cnt.setdefault(st["ticker"], {"ticker": st["ticker"], "name": st["name"], "count": 0, "brokers": set()})
            c["count"] += 1; c["brokers"].add(p["bkey"])
    top = sorted(cnt.values(), key=lambda c: (-len(c["brokers"]), -c["count"]))[:10]
    for c in top:
        c["brokers"] = len(c["brokers"])
    brokers = {}
    for p in items:
        brokers[p["bkey"]] = brokers.get(p["bkey"], 0) + 1
    return jsonify({"date": day, "total": len(items), "stock_reports": len(rows),
                    "up": by("up"), "down": by("down"), "new": by("new"), "opinion_changes": op_changes,
                    "industry": industry[:40], "top": top, "brokers": sorted(brokers.items(), key=lambda x: -x[1])[:20],
                    "rows": sorted(rows, key=lambda r: -(r["upside"] or -999))})


DAILY_REPORT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "daily_reports")
_DR_ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-(morning|evening|sat_am|sat_pm|sun_am|sun_pm)$")


@app.route("/api/daily-report")
def daily_report_list_api():
    """🌅 데일리 리포트 목록 (12-06). 리포트는 개발 서버가 만들어 집 서버로 올린다 → 개발 서버는 집 서버 목록을 보여 준다."""
    home = _home_json("/api/daily-report", {}, "dr_home_list", None, ttl=60)
    if home is not None:
        return jsonify(home)
    out = []
    if os.path.isdir(DAILY_REPORT_DIR):
        for fn in sorted(os.listdir(DAILY_REPORT_DIR), reverse=True)[:60]:
            if not fn.endswith(".json") or not _DR_ID_RE.match(fn[:-5]):
                continue
            try:
                with open(os.path.join(DAILY_REPORT_DIR, fn), encoding="utf-8") as f:
                    d = json.load(f)
                out.append({k: d.get(k) for k in ("id", "date", "kind", "title", "headline", "made_at")})
            except Exception:
                continue
    return jsonify(out)


@app.route("/api/daily-report/<rid>")
def daily_report_get_api(rid):
    """리포트 한 편 (보고서 본문 + 쓴 근거만 + 신뢰성 점검 + 작성 보고서)."""
    if not _DR_ID_RE.match(rid):
        return jsonify({"error": "잘못된 리포트 이름"}), 400
    home = _home_json(f"/api/daily-report/{rid}", {}, f"dr_home_{rid}", "id", ttl=60)
    if home is not None:
        return jsonify(home)
    p = os.path.join(DAILY_REPORT_DIR, rid + ".json")
    if not os.path.exists(p):
        return jsonify({"error": "없는 리포트"}), 404
    with open(p, encoding="utf-8") as f:
        return jsonify(json.load(f))


# ── 가족 방 리포트 공유 링크 (12-13, 24시간) ─────────────────────────────────
# 링크 = /share/<base64url("리포트이름.만료시각")>.<HMAC-SHA256 앞 32자>. 비밀 키는 집 서버 api/share-secret.txt
# (없으면 처음 쓸 때 만든다 — 다른 곳에 옮길 필요 없음, 바꾸면 이전 링크가 모두 끊긴다).
# Cloudflare Access는 on-stock.com/share/* 만 로그인 없이 통과(Bypass) — 그 밖의 주소는 그대로 로그인.
# 공유 화면은 리포트 한 편만(읽기 전용), 다른 API·메뉴를 부르지 않는다. 쓰는 파일 2개도 /share/_a/ 아래로만 준다.
SHARE_TTL = 24 * 3600
_SHARE_ASSETS = {"style.css": ("static/css/style.css", "text/css"), "dailyreport.js": ("static/js/dailyreport.js", "application/javascript")}


def _share_secret() -> bytes:
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "api", "share-secret.txt")
    try:
        with open(p, encoding="utf-8") as f:
            k = f.read().strip()
        if len(k) >= 32:
            return k.encode()
    except OSError:
        pass
    import secrets
    k = secrets.token_hex(32)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(k + "\n")
    return k.encode()


def _share_sig(payload: str) -> str:
    import hmac
    return hmac.new(_share_secret(), payload.encode(), hashlib.sha256).hexdigest()[:32]


def share_token(rid: str, exp: int) -> str:
    payload = f"{rid}.{int(exp)}"
    return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=") + "." + _share_sig(payload)


def share_check(token: str):
    """(리포트 이름, 만료 시각, 상태) — 상태 'ok' | 'expired' | 'bad'."""
    import hmac
    try:
        b, sig = token.rsplit(".", 1)
        payload = base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)).decode()
        rid, exp = payload.rsplit(".", 1)
        exp = int(exp)
    except Exception:
        return None, 0, "bad"
    if not _DR_ID_RE.match(rid) or not hmac.compare_digest(sig, _share_sig(payload)):
        return None, 0, "bad"
    return rid, exp, ("ok" if time.time() < exp else "expired")


@app.route("/api/daily-report-share/<rid>")
def daily_report_share_api(rid):
    """관리자만 — 리포트 공유 링크 만들기(24시간). auto_run이 가족 방 알림에 붙인다."""
    if not _DR_ID_RE.match(rid) or not os.path.exists(os.path.join(DAILY_REPORT_DIR, rid + ".json")):
        return jsonify({"error": "없는 리포트"}), 404
    exp = int(time.time()) + SHARE_TTL
    return jsonify({"path": "/share/" + share_token(rid, exp), "expires": exp})


def _share_html(title: str, body: str, status: int):
    from flask import make_response
    r = make_response(f"""<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow"><title>{title}</title><link rel="stylesheet" href="/share/_a/style.css"></head>
<body class="light-theme share-page">{body}</body></html>""", status)
    r.headers.update({"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow",
                      "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY"})
    return r


@app.route("/share/_a/<name>")
def share_asset(name):
    if name not in _SHARE_ASSETS:
        return "", 404
    rel, mime = _SHARE_ASSETS[name]
    return send_from_directory(os.path.dirname(os.path.abspath(__file__)), rel, mimetype=mime, max_age=3600)


@app.route("/share/<token>")
def share_page(token):
    rid, exp, st = share_check(token)
    if st == "bad":
        return _share_html("없는 링크", '<div class="share-msg"><div class="share-ic">🔗</div><h2>열 수 없는 링크예요</h2><p>주소가 잘못됐거나 바뀐 링크예요.</p></div>', 404)
    end = datetime.fromtimestamp(exp).strftime("%m/%d %H:%M")
    if st == "expired":
        return _share_html("기간이 지난 링크", f'<div class="share-msg"><div class="share-ic">⌛</div><h2>기간이 지난 링크예요</h2><p>이 리포트는 {end}까지 볼 수 있었어요.<br>새 리포트는 가족 알림방의 가장 최근 알림에서 열어 주세요.</p></div>', 410)
    p = os.path.join(DAILY_REPORT_DIR, rid + ".json")
    if not os.path.exists(p):
        return _share_html("없는 리포트", '<div class="share-msg"><div class="share-ic">📭</div><h2>리포트를 찾을 수 없어요</h2></div>', 404)
    with open(p, encoding="utf-8") as f:
        d = json.load(f)
    data = json.dumps(d, ensure_ascii=False).replace("</", "<\\/")
    lst = json.dumps([{"id": d.get("id"), "title": d.get("title")}], ensure_ascii=False).replace("</", "<\\/")
    body = f"""<div class="share-bar"><b>📈 StockView 리포트</b> · 공유 보기 <span class="share-left" data-exp="{exp}">⏳ {end}까지</span></div>
<div id="dr-panel"></div><div class="share-foot">읽기 전용 · 이 리포트만 볼 수 있어요</div>
<script>function _escHtml(s){{return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;')}}
async function api(){{throw new Error('공유 보기')}}</script>
<script src="/share/_a/dailyreport.js"></script>
<script>_drList={lst};_drCur={data};_drLoaded=true;_drRender();
(function(){{const e=document.querySelector('.share-left'),x=+e.dataset.exp*1000;function t(){{const m=Math.max(0,Math.floor((x-Date.now())/60000));e.textContent=m>0?'⏳ '+Math.floor(m/60)+'시간 '+(m%60)+'분 남음':'⌛ 기간 끝';}}t();setInterval(t,30000);}})();</script>"""
    return _share_html(d.get("title") or "StockView 리포트", body, 200)


@app.route("/api/daily-report-push", methods=["POST"])
def daily_report_push_api():
    """리포트 올리기 — 관리자만(_OWNER_ONLY). scripts/push_daily_report.py가 개발 서버에서 집 서버로 보낸다."""
    d = request.get_json(silent=True) or {}
    rid = str(d.get("id") or "")
    if not _DR_ID_RE.match(rid) or not isinstance(d.get("report"), dict):
        return jsonify({"error": "id(YYYY-MM-DD-morning|evening|sat_am|sat_pm|sun_am|sun_pm)와 report가 필요"}), 400
    files = d.pop("raw_files", None) or {}
    saved = _dr_save_raw(rid, files) if files else None
    if isinstance(saved, tuple):
        return saved
    raw = json.dumps(d, ensure_ascii=False)
    if len(raw) > 3_000_000:
        return jsonify({"error": "너무 큼"}), 413
    os.makedirs(DAILY_REPORT_DIR, exist_ok=True)
    p = os.path.join(DAILY_REPORT_DIR, rid + ".json")
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        f.write(raw)
    os.replace(p + ".tmp", p)
    return jsonify({"ok": True, "id": rid, "bytes": len(raw), "raw": saved})


# 리포트 작업 원본(자료 묶음 facts·원고·작업 보고서·검사 결과·고친 기록)도 집 서버 한 곳에 모은다 (12-06 사용자 "분석이나 정리할 수 있게 한 곳에")
# data/daily_reports/raw/<id>/<올린 시각>/파일 — 같은 id를 다시 올려도 덮지 않고 판마다 남긴다(1편 → 고친 판 비교)
DAILY_REPORT_RAW_DIR = os.path.join(DAILY_REPORT_DIR, "raw")
_DR_RAW_NAME = re.compile(r"^[\w.\-]{1,80}$")
_DR_STAMP = re.compile(r"^\d{8}-\d{6}$")


def _dr_save_raw(rid: str, files: dict, base_dir: str = ""):
    if not isinstance(files, dict) or len(files) > 40:
        return jsonify({"error": "raw_files는 {파일 이름: 글} 40개 이하"}), 400
    total = 0
    for name, text in files.items():
        if not isinstance(name, str) or not _DR_RAW_NAME.match(name) or name.startswith(".") or not isinstance(text, str):
            return jsonify({"error": f"파일 이름·내용이 맞지 않음: {str(name)[:40]}"}), 400
        total += len(text.encode("utf-8"))
    if total > 8_000_000:
        return jsonify({"error": "원본이 너무 큼(8MB 초과)"}), 413
    from zoneinfo import ZoneInfo
    stamp = datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y%m%d-%H%M%S")
    d = os.path.join(base_dir or DAILY_REPORT_RAW_DIR, rid, stamp) if rid else os.path.join(base_dir, stamp)
    os.makedirs(d, exist_ok=True)
    for name, text in files.items():
        with open(os.path.join(d, name), "w", encoding="utf-8") as f:
            f.write(text)
    return {"stamp": stamp, "files": len(files), "bytes": total}


@app.route("/api/daily-report-raw")
@app.route("/api/daily-report-raw/<rid>")
def daily_report_raw_list_api(rid: str = ""):
    """모아 둔 원본 목록 — 관리자만. id 없이 부르면 [{id, versions}], id를 주면 판마다 파일 목록."""
    if not os.path.isdir(DAILY_REPORT_RAW_DIR):
        return jsonify([])
    if not rid:
        return jsonify([{"id": r, "versions": len(os.listdir(os.path.join(DAILY_REPORT_RAW_DIR, r)))}
                        for r in sorted(os.listdir(DAILY_REPORT_RAW_DIR), reverse=True) if _DR_ID_RE.match(r)])
    if not _DR_ID_RE.match(rid) or not os.path.isdir(os.path.join(DAILY_REPORT_RAW_DIR, rid)):
        return jsonify({"error": "없음"}), 404
    base = os.path.join(DAILY_REPORT_RAW_DIR, rid)
    return jsonify([{"stamp": st, "files": [{"name": n, "bytes": os.path.getsize(os.path.join(base, st, n))}
                                           for n in sorted(os.listdir(os.path.join(base, st)))]}
                    for st in sorted(os.listdir(base), reverse=True) if _DR_STAMP.match(st)])


@app.route("/api/daily-report-raw/<rid>/<stamp>/<name>")
def daily_report_raw_file_api(rid: str, stamp: str, name: str):
    """원본 파일 하나 — 관리자만 (분석 담당이 GET으로 내려받기)."""
    if not (_DR_ID_RE.match(rid) and _DR_STAMP.match(stamp) and _DR_RAW_NAME.match(name)) or name.startswith("."):
        return jsonify({"error": "잘못된 경로"}), 400
    d = os.path.join(DAILY_REPORT_RAW_DIR, rid, stamp)
    if not os.path.isfile(os.path.join(d, name)):
        return jsonify({"error": "없음"}), 404
    return send_from_directory(d, name, mimetype="application/json" if name.endswith(".json") else "text/plain; charset=utf-8")


# 분석 결과 모으기 (12-06 사용자 "분석 자료도 한 곳에") — 개발 서버의 백테스트·팩터 검증 결과·보고서(작은 글 파일)를
# scripts/push_analysis.py가 올리면 data/analysis_archive/<올린 시각>/ 에 판마다 남긴다. 백업 묶음에 함께 들어가 집 밖까지 간다.
ANALYSIS_ARCHIVE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "analysis_archive")


@app.route("/api/analysis-push", methods=["POST"])
def analysis_push_api():
    """분석 결과 올리기 — 관리자만. body {files: {파일 이름: 글}}"""
    files = (request.get_json(silent=True) or {}).get("files") or {}
    if not files:
        return jsonify({"error": "files가 비어 있음"}), 400
    saved = _dr_save_raw("", files, ANALYSIS_ARCHIVE_DIR)
    if isinstance(saved, tuple):
        return saved
    return jsonify({"ok": True, **saved})


@app.route("/api/analysis-archive")
@app.route("/api/analysis-archive/<stamp>")
def analysis_archive_list_api(stamp: str = ""):
    """모은 분석 결과 — 관리자만. 시각 없이 부르면 판 목록, 시각을 주면 파일 목록."""
    if not os.path.isdir(ANALYSIS_ARCHIVE_DIR):
        return jsonify([])
    if not stamp:
        return jsonify([{"stamp": st, "files": len(os.listdir(os.path.join(ANALYSIS_ARCHIVE_DIR, st)))}
                        for st in sorted(os.listdir(ANALYSIS_ARCHIVE_DIR), reverse=True) if _DR_STAMP.match(st)])
    d = os.path.join(ANALYSIS_ARCHIVE_DIR, stamp)
    if not _DR_STAMP.match(stamp) or not os.path.isdir(d):
        return jsonify({"error": "없음"}), 404
    return jsonify([{"name": n, "bytes": os.path.getsize(os.path.join(d, n))} for n in sorted(os.listdir(d))])


@app.route("/api/analysis-archive/<stamp>/<name>")
def analysis_archive_file_api(stamp: str, name: str):
    if not (_DR_STAMP.match(stamp) and _DR_RAW_NAME.match(name)) or name.startswith("."):
        return jsonify({"error": "잘못된 경로"}), 400
    d = os.path.join(ANALYSIS_ARCHIVE_DIR, stamp)
    if not os.path.isfile(os.path.join(d, name)):
        return jsonify({"error": "없음"}), 404
    return send_from_directory(d, name, mimetype="application/json" if name.endswith(".json") else "text/plain; charset=utf-8")


@app.route("/api/news-archive/days")
def news_archive_days_api():
    """기록이 있는 날짜와 기사 수 (최근 90일) [{day, count}]."""
    home = _home_json("/api/news-archive/days", {}, "na_home_days", None)
    if home is not None:
        return jsonify(home)
    if not os.path.exists(NEWS_ARCHIVE_DB):
        return jsonify([])
    with _na_lock, closing(_na_db()) as con:
        rows = con.execute("SELECT day, COUNT(*) FROM news GROUP BY day ORDER BY day DESC LIMIT 90").fetchall()
    return jsonify([{"day": d, "count": c} for d, c in rows])


@app.route("/api/stock-news-archive/<ticker>")
def stock_news_archive_api(ticker):
    """종목에 묶어 쌓아 둔 뉴스 (최근 days일, 기본 30) — 차트 오른쪽 칸 '지난 30일 뉴스'."""
    raw = ticker.strip()
    t = raw.upper() if raw.upper().endswith((".KS", ".KQ")) else _canon_us_ticker(raw)
    days = max(1, min(int(request.args.get("days") or 30), 365))
    home = _home_json(f"/api/stock-news-archive/{t}", {"days": days}, f"sna_home_{t}_{days}", None)
    if home is not None:
        return jsonify(home)
    since = int(time.time()) - days * 86400
    q = ("SELECT n.url, title, title_ko, source, market, category, ts, sentiment FROM news n"
         " JOIN news_tk t ON t.url = n.url WHERE t.tk = ? AND n.ts >= ? ORDER BY n.ts DESC LIMIT 200")
    rows = _archive_rows(q, (t, since))
    # 번역 안 된 지난 기사(예전엔 종목 뉴스 앞 10건만 번역)는 열 때 번역해 채운다 — 집 서버만 (11-28 QA)
    todo = [r["title"] for r in rows if not r.get("title_ko") and df.news_needs_tr(r.get("title", ""))][:80]
    if todo and df.NEWS_TR_ENABLED:
        try:
            if df.translate_news_titles(todo, src="archive"):
                _archive_fill_ko(todo)
                rows = _archive_rows(q, (t, since))
        except Exception as e:
            log.warning(f"지난 종목 뉴스 번역 실패 ({t}): {e}")
    return jsonify(rows)


def _reports_list() -> list:
    """리포트(PR Newswire·Globe Newswire·연준) — 영어 제목엔 title_ko. 번역은 집 서버만(결정 007), 작업 PC는 집 서버 목록 그대로(11-28)."""
    home = _home_list("/api/reports", "reports_home")
    if home is not None:
        return home
    out = []
    for r in cache.get("reports") or []:
        ko = df.news_title_ko(r.get("title", "")) if df.news_needs_tr(r.get("title", "")) else None
        out.append(dict(r, title_ko=df.ko_headline(ko)) if ko else r)
    return out


@app.route("/api/reports")
def reports():
    return jsonify(_reports_list())


def _earn_tab_reactions(items: list) -> list:
    """실적발표 탭의 발표가 끝난 종목(시총 $10B 이상)에 주가 반응(r1)을 붙인다 — 일봉은 캐시된 것 재사용."""
    today = date.today().isoformat()
    out = []
    n = 0
    for x in items:
        x = dict(x)
        if x.get("eps_actual") and x["date"] <= today and (x.get("market_cap") or 0) >= 10 and n < 60:
            n += 1
            hour = "amc" if x.get("time") == "After Close" else "bmo" if x.get("time") == "Before Open" else ""
            try:
                x.update(_earn_reaction(_chart_rows(_canon_us_ticker(x["symbol"]), "3mo", "1d", None), x["date"], hour))
                time.sleep(0.3)   # 야후 429 방지
            except Exception:
                pass
        out.append(x)
    return out


@app.route("/api/earnings")
def earnings():
    period = request.args.get("period", "week")  # today | week | next_week
    all_items = cache.get("earnings") or []

    today = date.today()
    mon   = today - timedelta(days=today.weekday())
    if period == "today":
        target_dates = {today.strftime("%Y-%m-%d")}
    elif period == "next_week":
        next_mon = mon + timedelta(weeks=1)
        target_dates = {(next_mon + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(5)}
    else:
        target_dates = {(mon + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(5)}

    result = [item for item in all_items if item["date"] in target_dates]
    return jsonify(result)


# ── 지수 구성 종목 ──────────────────────────────────────────────────────────────
_DOW30 = {
    "AAPL","AMGN","AXP","BA","CAT","CRM","CSCO","CVX","DIS","DOW",
    "GS","HD","HON","IBM","JNJ","JPM","KO","MCD","MMM","MRK",
    "MSFT","NKE","NVDA","PG","TRV","UBER","UNH","V","VZ","WMT",
}

_NASDAQ100 = {
    "AAPL","ABNB","ADBE","ADI","ADP","ADSK","AEP","AMGN","AMZN","ANSS",
    "ARM","ASML","AVGO","AZN","BIIB","BKNG","BKR","CCEP","CDNS","CDW",
    "CEG","CHTR","CMCSA","COST","CPRT","CRWD","CSCO","CSX","CTAS","CTSH",
    "DDOG","DXCM","EA","EXC","FANG","FAST","FTNT","GEHC","GILD","GOOG",
    "GOOGL","HON","IDXX","INTU","ISRG","KDP","KHC","KLAC","LRCX","LULU",
    "MAR","MCHP","MDLZ","META","MELI","MNST","MRNA","MRVL","MSFT","MU",
    "NFLX","NVDA","NXPI","ODFL","ON","ORLY","PANW","PAYX","PCAR","PDD",
    "PEP","PLTR","PYPL","QCOM","REGN","ROP","ROST","SBUX","SNPS","TCOM",
    "TEAM","TMUS","TSLA","TTD","TXN","VRSK","VRTX","WBD","WDAY","XEL",
    "ZS","AXON","MSTR","INTC","SIRI","NTES",
}


@app.route("/api/index-members")
def index_members():
    all_stocks = cache.get("stocks") or []
    by_cap = sorted(all_stocks, key=lambda x: x.get("market_cap") or 0, reverse=True)

    # S&P 500: Wikipedia 실제 구성종목 우선, 미로드 시 시총 상위 503개 폴백
    sp500_set = cache.get("sp500_tickers") or {s["ticker"] for s in by_cap[:503]}

    # Nasdaq 100: Wikipedia 동적 로드 우선, 미로드 시 정적 Set 폴백
    nasdaq100_set = cache.get("nasdaq100_tickers") or _NASDAQ100

    # Dow 30: Wikipedia 동적 로드 우선, 미로드 시 정적 Set 폴백
    dow30_set = cache.get("dow30_tickers") or _DOW30

    # Russell 2000: IWM CSV 동적 로드 우선, 미로드 시 시총 근사 폴백
    russell2000_set = cache.get("russell2000_tickers") or {
        s["ticker"] for s in by_cap[1000:] if s["ticker"] not in sp500_set
    }

    return jsonify({
        "dow30":       sorted(dow30_set),
        "nasdaq100":   sorted(nasdaq100_set),
        "sp500":       sorted(sp500_set),
        "russell2000": sorted(russell2000_set),
    })


_EMPTY_DAILY_SIGNALS = {
    "us": {"buy": [], "sell": []}, "kr": {"buy": [], "sell": []},
    "volume_surges": {"us": [], "kr": []},
    "candle_patterns": {"us": {"bullish": [], "bearish": []}, "kr": {"bullish": [], "bearish": []}},
    "rsi_divergences": {"us": {"bullish": [], "bearish": []}, "kr": {"bullish": [], "bearish": []}},
    "generated_at": 0,
}


@app.route("/api/daily-signals")
def daily_signals():
    """오늘의 매수/매도 추천 (US/KR 각각, 신호 강도 기준 단기/중기/장기)."""
    data = cache.get("daily_signals")
    return jsonify(data or _EMPTY_DAILY_SIGNALS)


@app.route("/api/volume-surges")
def volume_surges():
    """거래량 급증 종목 (US/KR 각각, 20일 평균 대비 2배 이상) — 일일 신호 배치와 함께 계산됨."""
    data = cache.get("daily_signals") or _EMPTY_DAILY_SIGNALS
    return jsonify(data.get("volume_surges") or {"us": [], "kr": []})


@app.route("/api/candle-patterns")
def candle_patterns():
    """오늘의 캔들 패턴 스캐너 (US/KR 각각, 상승성/하락성) — 일일 신호 배치와 함께 계산됨."""
    data = cache.get("daily_signals") or _EMPTY_DAILY_SIGNALS
    empty = {"bullish": [], "bearish": []}
    return jsonify(data.get("candle_patterns") or {"us": empty, "kr": empty})


@app.route("/api/rsi-divergence")
def rsi_divergence():
    """RSI 다이버전스 스캐너 (US/KR 각각, 상승형/하락형) — 일일 신호 배치와 함께 계산됨."""
    data = cache.get("daily_signals") or _EMPTY_DAILY_SIGNALS
    empty = {"bullish": [], "bearish": []}
    return jsonify(data.get("rsi_divergences") or {"us": empty, "kr": empty})


@app.route("/api/52w-movers")
def week52_movers():
    """52주 신고가/신저가 근접 종목 (US/KR 각각) — 캐시된 데이터로 즉시 계산."""
    kr = cache.get("kr_stocks") or []
    return jsonify({
        "us": df.get_52w_movers(_get_merged_us_stocks()),
        "kr": df.get_52w_movers(kr, is_kr=True),
    })


@app.route("/api/earnings-signals")
def earnings_signals():
    """실적 발표 임박 + 매수/매도 신호 결합 종목 (US 전용, Nasdaq 어닝스 캘린더 소스)."""
    earnings_items = cache.get("earnings") or []
    signals = cache.get("daily_signals") or {}
    return jsonify(df.get_earnings_signal_combo(earnings_items, signals.get("us") or {}))


@app.route("/api/brief")
def brief():
    import time as _time
    from collections import Counter

    period = request.args.get("period", "daily")
    now = _time.time()
    if period == "daily":
        cutoff = now - 86400
    elif period == "weekly":
        cutoff = now - 7 * 86400
    else:  # monthly
        cutoff = now - 30 * 86400

    all_news    = cache.get("news")    or []
    all_reports = cache.get("reports") or []

    news_in    = [n for n in all_news    if n.get("timestamp", 0) >= cutoff]
    reports_in = [r for r in all_reports if r.get("timestamp", 0) >= cutoff]
    combined   = news_in + reports_in

    # ─ Market Mood (감성 분포)
    mood = _compute_market_mood(combined)

    # ─ Top Stories: 중복 제거 + 소스 다양성 + 감성 강도 가중
    top_stories = _dedup_stories(news_in)

    # ─ Most Mentioned Stocks
    tickers = [i["ticker"] for i in combined if i.get("ticker")]
    top_tickers = [{"ticker": t, "count": c} for t, c in Counter(tickers).most_common(8)]

    # ─ Report Highlights: 중복 제거 + 소스 다양성
    report_highlights = _dedup_stories(reports_in, max_per_source=1, top_n=5)

    return jsonify({
        "period":          period,
        "total_items":     len(combined),
        "news_count":      len(news_in),
        "report_count":    len(reports_in),
        "mood":            mood,
        "top_stories":     top_stories,
        "top_tickers":     top_tickers,
        "report_highlights": report_highlights,
    })


VALID_PERIODS   = {"1mo", "3mo", "6mo", "1y", "2y"}
VALID_INTERVALS = {"1m", "5m", "15m", "30m", "60m", "1d", "mo", "yr"}
_CUSTOM_YEARS_RANGE = range(1, 31)  # 기간 직접 입력(연수) 허용 범위 — 2Y 버튼 이상 커버

# interval별 캐시 TTL (초): 분봉일수록 짧게, 월봉·연봉은 하루종일 안 변해도 무방
_CHART_TTL = {
    "1m":  30,
    "5m":  60,
    "15m": 120,
    "30m": 300,
    "60m": 600,
    "1d":  300,
    "mo":  3600,
    "yr":  3600,
}

@app.route("/api/chart/<ticker>")
def chart(ticker):
    t        = _canon_us_ticker(ticker)
    period   = request.args.get("period",   "1y")
    interval = request.args.get("interval", "1d")
    years    = request.args.get("years", type=int)
    if period   not in VALID_PERIODS:   period   = "1y"
    if interval not in VALID_INTERVALS: interval = "1d"
    if years is not None and years not in _CUSTOM_YEARS_RANGE:
        years = None
    ohlcv = _chart_rows(t, period, interval, years)
    return jsonify(ohlcv if ohlcv else _generate_ohlcv_dummy(t))


def _chart_rows(t: str, period: str, interval: str, years: int | None) -> list[dict]:
    """차트 OHLCV (캐시 우선). /api/chart와 /api/chart-warmup 공용. 실패 시 []."""
    ttl  = _CHART_TTL.get(interval, 300)
    key  = f"chart_{t}_{interval}_{years}y-custom" if years else f"chart_{t}_{interval}_{period}"
    cached = cache.get_fresh(key)
    if cached:
        return cached
    ohlcv = df.fetch_ohlcv(t, period=period, interval=interval, years=years)
    if ohlcv:
        cache.set(key, ohlcv, ttl=ttl)
    return ohlcv or []


# 기간 버튼 → 연수 (warmup 조회 범위 계산용)
_PERIOD_YEARS = {"1mo": 1, "3mo": 1, "6mo": 1, "1y": 1, "2y": 2}
_WARMUP_BARS  = 460   # 448일선 + 여유. 화면 첫 봉부터 긴 이평선이 그려지도록 그 앞 데이터를 따로 준다


@app.route("/api/chart-warmup/<ticker>")
def chart_warmup(ticker):
    """일봉 차트의 화면 기간 **앞쪽** 봉(최대 460개). 긴 이동평균선·파란점선 계산에만 쓰고 화면엔 안 그린다.
    /api/chart 응답 모양을 바꾸지 않으려고 따로 둔 엔드포인트 — 일봉(1d)만 지원, 그 외는 []."""
    t        = _canon_us_ticker(ticker)
    period   = request.args.get("period", "1y")
    years    = request.args.get("years", type=int)
    if period not in VALID_PERIODS: period = "1y"
    if years is not None and years not in _CUSTOM_YEARS_RANGE:
        years = None
    rows = _chart_rows(t, period, "1d", years)
    if not rows:
        return jsonify([])
    key = f"chartwarm_{t}_{years}y-custom" if years else f"chartwarm_{t}_{period}"
    hit = cache.get_fresh(key)
    if hit is not None:
        return jsonify(hit)
    ext_years = (years or _PERIOD_YEARS.get(period, 1)) + 2   # 448거래일 ≈ 1.8년
    ext  = df.fetch_ohlcv(t, interval="1d", years=ext_years, _kr_fill=False)
    first = rows[0]["time"]
    warm = [r for r in ext if r["time"] < first][-_WARMUP_BARS:]
    cache.set(key, warm, ttl=6 * 3600 if warm else 300)   # 과거 봉이라 자주 안 바뀜
    return jsonify(warm)


def _canon_us_ticker(raw: str) -> str:
    """URL에는 '/'를 못 넣어 프론트가 BRK/B → BRK-B로 보냄. 목록에 그 표기가 없으면
    BRK/B·LEN.B·OXY.WS 중 목록에 있는 표기로 되돌린다(관심종목 저장값과 같은 키 유지)."""
    t = (raw or "").upper()
    if "-" not in t or t.endswith((".KS", ".KQ")):
        return t
    tickers = {s["ticker"] for s in _get_merged_us_stocks()}
    if t in tickers:
        return t
    alts = [t.replace("-", "/"), t.replace("-", ".")]
    if t.endswith("-WT"):
        alts += [t[:-3] + ".WS", t[:-3] + "/WS"]
    return next((a for a in alts if a in tickers), t)


@app.route("/api/stock/<ticker>")
def stock_detail(ticker):
    t    = _canon_us_ticker(ticker)
    # US 종목 먼저 검색 (_get_merged_us_stocks가 extra_fields·pe_eps 병합까지 처리)
    stock = next((s for s in _get_merged_us_stocks() if s["ticker"] == t), None)
    if stock:
        return jsonify(stock)
    # KR 종목 검색 (.KS / .KQ)
    kr_data = cache.get("kr_stocks") or []
    kr_stock = next((s for s in kr_data if s["ticker"] == t), None)
    if kr_stock:
        return jsonify(dict(kr_stock))
    # 목록(미국 5,000·국내 3,936)에 없는 미국 티커 — ETF 등. Yahoo 현재가로 기본 정보만 만들어 차트가 열리게
    # (11-06 홈 섹터 ETF 칩 → XLK 차트가 "not found"로 비던 문제)
    if re.fullmatch(r"[A-Z][A-Z.\-]{0,9}", t):
        key = f"quote_extra_{t}"
        hit = cache.get_fresh(key)
        if hit is None:
            q = df.fetch_quote(t)
            hit = {}
            if q and q.get("price"):
                sector_ko = dict(df.SECTOR_ETFS).get(t)
                is_etf = q.get("instrument_type") == "ETF" or bool(sector_ko) or t in df.US_ETF_KO
                # 11-12: 이름은 야후 정식 이름(longName), 한글명은 US_ETF_KO·섹터 ETF 표.
                # sector "ETF"면 프론트가 종합 진단·재무제표 요청을 생략(예전엔 404 2건)
                hit = {"ticker": t, "name": q.get("long_name") or t,
                       "name_ko": df.US_ETF_KO.get(t) or (f"{sector_ko} 섹터" if sector_ko else ""),
                       "sector": "ETF" if is_etf else "",
                       "price": q["price"], "change": q["change"], "change_pct": q["change_pct"], "volume": q["volume"],
                       "market_cap": None, "pe": None, "eps": None,
                       "week52_high": q.get("week52_high"), "week52_low": q.get("week52_low")}
            cache.set(key, hit, ttl=60 if hit else 300)
        if hit:
            return jsonify(hit)
    return jsonify({"error": "Not found"}), 404


@app.route("/api/stock-analysis/<ticker>")
def stock_analysis(ticker):
    """종목 종합 진단 — 기술적 신호·밸류에이션·52주 위치·거래량·수급(KR)/뉴스감성(US)을
    항목별로 판정해 요약. 단일 매수/매도 결론을 자동 산출하지 않고 근거만 제공."""
    t = _canon_us_ticker(ticker)
    key = f"stock_analysis_{t}"
    cached = cache.get_fresh(key)
    if cached is not None:
        return jsonify(cached)

    us_stocks = _get_merged_us_stocks()
    stock = next((s for s in us_stocks if s["ticker"] == t), None)
    if stock:
        earnings_items = cache.get("earnings") or []
        result = df.build_stock_analysis(t, stock, us_stocks, is_kr=False, earnings_items=earnings_items)
    else:
        kr_data = cache.get("kr_stocks") or []
        stock = next((s for s in kr_data if s["ticker"] == t), None)
        if not stock:
            return jsonify({"error": "Not found"}), 404
        result = df.build_stock_analysis(t, stock, kr_data, is_kr=True)

    cache.set(key, result, ttl=600)
    return jsonify(result)


@app.route("/api/financials/<ticker>")
def financials(ticker):
    """재무제표 -- KR: 네이버 스크래핑 / US: SEC EDGAR API. 성공 12h / 없음 6h lazy 캐시.
    재무제표 없는 종목(ETF/ADR/SPAC 등)이 US 5,000개 중 상당수라, 404도 캐시해
    차트 열 때마다 SEC EDGAR가 반복 호출되는 것을 막는다(초당 10요청 제한)."""
    t = _canon_us_ticker(ticker)
    key = f"financials_{t}"
    cached = cache.get(key)
    if cached is not None:
        if cached.get("__notfound__"):
            return jsonify({"error": "Not found"}), 404
        return jsonify(cached)

    if t.endswith((".KS", ".KQ")):
        code = df.kr_code(t)
        result = df.fetch_kr_financials(code) if code else None
    else:
        result = df.fetch_us_financials(t)

    if result is None:
        cache.set(key, {"__notfound__": True}, ttl=21600)
        return jsonify({"error": "Not found"}), 404

    cache.set(key, result, ttl=43200)
    return jsonify(result)


@app.route("/api/voice-briefing")
def voice_briefing():
    """오늘의 AI 음성 브리핑 대본+오디오파일 목록. 24시간 배치 캐시(daily_signals와 동일 패턴)."""
    if not VOICE_BRIEFING_ENABLED:
        return jsonify({"turns": [], "generated_at": None, "disabled": True})
    data = cache.get("voice_briefing")
    if not data:
        return jsonify({"turns": [], "generated_at": None})
    return jsonify(data)


@app.route("/api/voice-briefing/audio/<path:filename>")
def voice_briefing_audio(filename):
    return send_from_directory(df.BRIEFING_AUDIO_DIR, filename)


@app.route("/api/fear-greed")
def fear_greed_api():
    data = cache.get("fear_greed")
    if data is None:
        data = df.fetch_fear_greed()
        if data:
            cache.set("fear_greed", data, ttl=1800)
    return jsonify(data or {})


def _home_base() -> str | None:
    """집 서버 주소 (git 제외 api/home-server-url.txt 첫 줄). 집 서버 자신에는 이 파일이 없다."""
    try:
        with open(os.path.join(os.path.dirname(__file__), "api", "home-server-url.txt"), encoding="utf-8") as f:
            base = f.readline().strip().rstrip("/")
    except OSError:
        return None
    return base if base.startswith("http") else None


def _home_json(path: str, params: dict, key: str, need: str, ttl: int = 300, timeout: int = 6) -> dict | None:
    """api/home-server-url.txt(집 서버 주소, git 제외)가 있는 서버만: 집 서버 API 결과를 받아온다(5분 캐시).
    미국 기록은 24시간 켜진 집 서버에만 제대로 쌓인다. 집 서버 자신에는 이 파일이 없어 None → 자기 기록으로."""
    base = _home_base()
    if not base:
        return None
    hit = cache.get_fresh(key)
    if hit is not None:
        return hit or None
    try:
        r = requests.get(f"{base}{path}", params=params, timeout=timeout)
        d = r.json() if r.ok else None
        if need is None:      # 목록 응답 그대로 (종목 뉴스 등)
            d = d if isinstance(d, list) else None
        elif not (isinstance(d, dict) and d.get(need) is not None):
            d = None
    except Exception as e:
        log.info(f"집 서버 {path} 못 받음 — 이 서버 기록 사용: {e}")
        d = None
    if isinstance(d, dict):
        d["from_home"] = True
    # 뉴스 목록인데 번역이 하나도 없으면 집 서버가 막 재시작한 때일 수 있다 → 짧게만 기억 (11-28: 5001이 몇 분간 7/401만 한글)
    raw = d if isinstance(d, list) else None
    no_ko = bool(raw) and any(isinstance(x, dict) and "title" in x for x in raw[:50]) and not any(isinstance(x, dict) and x.get("title_ko") for x in raw)
    cache.set(key, d or {}, ttl=30 if (not d or no_ko) else ttl)
    return d


def _us_flow_from_home(days: int) -> dict | None:
    return _home_json("/api/market-flow", {"market": "US", "days": days}, f"us_flow_home_{days}", "rows")


@app.route("/api/us-stock-flow/<ticker>")
def us_stock_flow_api(ticker):
    """미국 종목 하나의 일별 정규장·프리·애프터 거래량·실제 거래대금 (11-23부터 쌓임). 작업 PC는 집 서버 값."""
    t = _canon_us_ticker(ticker)
    since = (date.today() - timedelta(days=400)).isoformat()
    home = _home_json(f"/api/us-stock-flow/{t}", {}, f"usf_home_{t}", "days")
    if home:
        return jsonify(home)
    return jsonify({"ticker": t, "days": _us_stock_flow_local(t, since)})


@app.route("/api/stock-daily/<ticker>")
def stock_daily_api(ticker):
    """차트 탭 📋 일별 시세 (11-23): 일별 시가·고가·저가·종가·거래량 + 실제 거래대금.
    국내 = 다음 금융 종목 일별(KRX, 과거 거래대금까지). 미국 = 일봉(야후) + 11-23부터 쌓은 종목별 실제 거래대금(정규장)."""
    raw = ticker.strip()
    is_kr = raw.upper().endswith((".KS", ".KQ")) or (len(raw) == 6 and raw[:1].isdigit())
    if is_kr:
        code = df.kr_code(raw)
        key = f"stock_days_kr_{code}"
        rows = cache.get_fresh(key)
        if rows is None:
            rows = df.fetch_kr_stock_days_daum(code, 260)
            cache.set(key, rows, ttl=(600 if _kr_market_window() else 3600) if rows else 120)
        return jsonify({"ticker": raw, "market": "KR", "rows": rows, "amount_source": "daum"})
    t = _canon_us_ticker(raw)
    ohlcv = _chart_rows(t, "2y", "1d", None)[-260:]
    flow = (us_stock_flow_api(t).get_json() or {}).get("days") or {}
    rows = []
    for c in ohlcv:
        d = str(c.get("time"))[:10]
        f = flow.get(d) or {}
        rows.append({"date": d, "open": c.get("open"), "high": c.get("high"), "low": c.get("low"), "close": c.get("close"),
                     "volume": c.get("volume"), "amount": f.get("amount"),
                     "after_amount": f.get("after_amount")})
    amt = [r["date"] for r in rows if r.get("amount")]
    return jsonify({"ticker": t, "market": "US", "rows": rows, "amount_source": "naver",
                    "amount_since": min(amt) if amt else None})


def refresh_market_daily_views():
    """홈 📊 일별 거래 내용 창이 쓰는 국내 지수 일별·투자자별 일별을 50분마다 미리 받아 둔다(캐시 1시간) — 창이 바로 뜨게 (보고서6).
    받기에 실패하면 지난 값을 그대로 둔다."""
    for market in ("KOSPI", "KOSDAQ"):
        try:
            daum = df.fetch_kr_market_history_daum(market, 500)
            if daum:
                cache.set(f"market_hist_daum_{market}", daum, ttl=3600)
            rows = df.fetch_kr_investor_days(market, 300)
            if rows:
                cache.set(f"inv_days_{market}", rows, ttl=3600)
        except Exception as e:
            log.warning(f"일별 거래 내용 미리 받기 실패 {market}: {e}")


@app.route("/api/market-flow")
def market_flow_api():
    """시장 전체 일별 거래량·거래대금. ?market=KOSPI|KOSDAQ|US&days=60
    국내: 다음 금융 지수 일별(거래대금·거래량 약 12,400일, 1시간 캐시)을 불러온다 — 11-21부터 서버 저장 안 함.
    다음이 실패하면 예전에 쌓아 둔 값 + 네이버 거래량 과거치로. 미국: 서버가 매일 쌓은 값(무료 과거치 없음)."""
    market = (request.args.get("market") or "KOSPI").upper()
    if market not in ("KOSPI", "KOSDAQ", "US"):
        return jsonify({"error": "market은 KOSPI·KOSDAQ·US"}), 400
    days = max(5, min(int(request.args.get("days") or 60), 400))
    if market == "US":   # 미국 기록은 24시간 켜진 집 서버에만 제대로 쌓인다 → 다른 서버(작업 PC 등)는 집 서버 값을 보여 준다 (11-23)
        home = _us_flow_from_home(days)
        if home:
            return jsonify(home)
    stored = _load_market_flow().get(market) or {}
    if market == "US":
        rows = {d: _us_flow_split(v) for d, v in stored.items()}
        stored = {d: v for d, v in stored.items() if rows[d].get("amount")}
    else:
        rows = {d: {"volume": v.get("volume"), "amount": v.get("amount")} for d, v in stored.items()}
    if market != "US":
        dkey = f"market_hist_daum_{market}"
        daum = cache.get_fresh(dkey)
        if daum is None:
            daum = df.fetch_kr_market_history_daum(market, 500)
            cache.set(dkey, daum, ttl=3600 if daum else 300)
        if daum:
            rows = {d: dict(v) for d, v in daum.items()}   # 다음 값이 기준 (11-18·19 서버 저장값과 일치 확인)
            stored = {}
        else:
            key = f"market_vol_hist_{market}"
            hist = cache.get(key)
            if hist is None:
                hist = df.fetch_kr_market_volume_history(market, 420)
                cache.set(key, hist, ttl=21600 if hist else 300)
            for d, v in (hist or {}).items():
                rows.setdefault(d, {"volume": v, "amount": None})
    out = [{"date": d, **rows[d]} for d in sorted(rows)][-(days + 20):]   # 앞 20일은 20일 평균 계산용
    amt = [r["date"] for r in out if r.get("amount")]
    return jsonify({"market": market, "rows": out, "source": "daum" if market != "US" and not stored and amt else "stored",
                    "amount_since": min(amt) if amt else None, "amount_days": len(amt)})


@app.route("/api/market-investors")
def market_investors_api():
    """코스피·코스닥 투자자별 순매수 (다음 금융). ?market=KOSPI|KOSDAQ&days=260
    rows: 일별(오래된 날 먼저, 1시간 캐시), now: 가장 최근 장중 잠정치(60초 캐시). 미국은 공개 데이터가 없어 지원 안 함."""
    market = (request.args.get("market") or "KOSPI").upper()
    if market not in ("KOSPI", "KOSDAQ"):
        return jsonify({"error": "market은 KOSPI·KOSDAQ"}), 400
    days = max(5, min(int(request.args.get("days") or 260), 300))
    key = f"inv_days_{market}"
    rows = cache.get_fresh(key)
    if rows is None:
        rows = df.fetch_kr_investor_days(market, 300)
        cache.set(key, rows, ttl=3600 if rows else 120)
    nkey = f"inv_now_{market}"
    now = cache.get_fresh(nkey)
    if now is None:
        now = df.fetch_kr_investor_now(market) or {}
        cache.set(nkey, now, ttl=60)
    rows = list(rows or [])
    if now.get("date") and (not rows or rows[-1]["date"] < now["date"]):   # 오늘 일별 줄이 아직 없으면 장중 값으로
        rows.append({k: v for k, v in now.items() if k != "time"})
    return jsonify({"market": market, "rows": rows[-days:], "now": now or None})


@app.route("/api/heatmap-perf")
def heatmap_perf():
    period = request.args.get("period", "1w")
    if period not in ("1w", "1m", "3m", "6m", "ytd"):
        period = "1w"
    market = request.args.get("market", "us")
    is_kr  = market == "kr"
    key = f"heatmap_perf_{'kr_' if is_kr else ''}{period}"
    cached = cache.get_fresh(key)
    if cached is not None:
        return jsonify(cached)
    stocks = (cache.get("kr_stocks") or []) if is_kr else (cache.get("stocks") or STOCKS)
    tickers = [s["ticker"] for s in stocks]
    perf = df.fetch_heatmap_perf(tickers, period=period, max_workers=80)
    # 거의 전량 실패(Yahoo 레이트리밋 등 일시적 오류)면 짧게만 캐시해 곧 재시도되게 함
    ttl = (3600 if period == "1w" else 7200) if len(perf) >= len(tickers) * 0.5 else 60
    cache.set(key, perf or {}, ttl=ttl)
    return jsonify(perf or {})


@app.route("/api/week-perf")
def week_perf():
    """이번 주 등락(주말판용, 12-19): {ticker: [주간 %, 종가, 하루 %, 날짜]} — 월요일 전 마지막 종가 기준, 같은 야후 일봉."""
    is_kr = request.args.get("market", "us") == "kr"
    key = f"week_perf_{'kr' if is_kr else 'us'}"
    cached = cache.get_fresh(key)
    if cached is not None:
        return jsonify(cached)
    stocks = (cache.get("kr_stocks") or []) if is_kr else (cache.get("stocks") or STOCKS)
    tickers = [s["ticker"] for s in stocks if s.get("ticker")]
    perf = df.fetch_week_perf(tickers)
    cache.set(key, perf or {}, ttl=3600 if len(perf) >= len(tickers) * 0.5 else 60)
    return jsonify(perf or {})


@app.route("/api/sector-etf")
def sector_etf():
    """홈 섹터 줄: S&P 500 섹터 ETF 11개 등락률 (1d·1w·1m). 요청 11번 — 1분 캐시."""
    period = request.args.get("period", "1d")
    if period not in ("1d", "1w", "1m"):
        period = "1d"
    key = f"sector_etf_{period}"
    cached = cache.get_fresh(key)
    if cached is not None:
        return jsonify(cached)
    data = df.fetch_sector_etf_perf(period)
    cache.set(key, data, ttl=60 if len(data) >= 8 else 15)   # 대부분 실패면 짧게만 캐시
    return jsonify(data)


@app.route("/api/economic-calendar")
def economic_calendar():
    days = min(int(request.args.get("days", 21)), 60)
    return jsonify(df.fetch_economic_calendar(days_ahead=days))


@app.route("/api/cache/status")
def cache_status():
    return jsonify(cache.status())


@app.route("/api/kis-status")
def kis_status():
    """KIS 조회 상태 — 자동 점검용 (토큰·키 없음, 관리자만)."""
    return jsonify(kis.status())


# ── 더미 OHLCV 폴백 ──────────────────────────────────────────────────────────
def _generate_ohlcv_dummy(ticker: str, days: int = 180) -> list[dict]:
    """실시간 OHLCV 조회 실패(Yahoo 레이트리밋/차단/폐지 티커 등) 시 폴백용 랜덤 워크.
    각 봉에 "_dummy": True 태그를 달아, 프론트가 예시 데이터 배너를 띄우고
    SIGNAL 카드 등 오해 소지 있는 계산을 숨기게 한다."""
    stock = next((s for s in STOCKS if s["ticker"] == ticker), None)
    base_price = stock["price"] if stock else 100.0
    seed = int(hashlib.md5(ticker.encode()).hexdigest(), 16) % (10 ** 8)
    rng  = random.Random(seed)
    price = base_price * 0.82
    data  = []
    for i in range(days, 0, -1):
        d_str = (datetime.now() - timedelta(days=i)).strftime("%Y-%m-%d")
        op   = price
        cl   = round(op * (1 + rng.gauss(0.0005, 0.018)), 2)
        hi   = round(max(op, cl) * (1 + rng.uniform(0, 0.012)), 2)
        lo   = round(min(op, cl) * (1 - rng.uniform(0, 0.012)), 2)
        vol  = int((stock["volume"] if stock else 1000000) * rng.uniform(0.5, 1.5))
        data.append({"time": d_str, "open": round(op, 2), "high": hi, "low": lo,
                     "close": cl, "volume": vol, "_dummy": True})
        price = cl
    return data


# ── 미국 주식 더미 데이터 (59개 종목) ─────────────────────────────────────────
STOCKS = [
    # Technology (14)
    {"ticker":"AAPL",  "name":"Apple Inc.",               "sector":"Technology",       "price": 175.50, "change":  1.25, "change_pct":  0.72, "volume": 52000000, "market_cap":2750, "pe": 28.5, "eps":  6.16, "week52_high":198.23, "week52_low":124.17},
    {"ticker":"MSFT",  "name":"Microsoft Corp.",           "sector":"Technology",       "price": 415.20, "change": -2.30, "change_pct": -0.55, "volume": 18000000, "market_cap":3080, "pe": 35.2, "eps": 11.80, "week52_high":430.82, "week52_low":309.45},
    {"ticker":"NVDA",  "name":"NVIDIA Corp.",              "sector":"Technology",       "price": 875.40, "change": 28.50, "change_pct":  3.37, "volume": 35000000, "market_cap":2160, "pe": 68.3, "eps": 12.81, "week52_high":974.00, "week52_low":373.18},
    {"ticker":"GOOGL", "name":"Alphabet Inc.",             "sector":"Technology",       "price": 168.90, "change":  0.75, "change_pct":  0.45, "volume": 22000000, "market_cap":2090, "pe": 25.8, "eps":  6.55, "week52_high":193.31, "week52_low":120.21},
    {"ticker":"META",  "name":"Meta Platforms",            "sector":"Technology",       "price": 515.30, "change": -8.20, "change_pct": -1.57, "volume": 14000000, "market_cap":1310, "pe": 26.4, "eps": 19.52, "week52_high":531.49, "week52_low":279.40},
    {"ticker":"TSLA",  "name":"Tesla Inc.",                "sector":"Technology",       "price": 182.60, "change":  5.30, "change_pct":  2.99, "volume": 98000000, "market_cap": 580, "pe": 42.1, "eps":  4.34, "week52_high":299.29, "week52_low":138.80},
    {"ticker":"AMD",   "name":"Advanced Micro Devices",    "sector":"Technology",       "price": 162.30, "change":  4.10, "change_pct":  2.59, "volume": 45000000, "market_cap": 262, "pe":312.0, "eps":  0.52, "week52_high":227.30, "week52_low": 93.12},
    {"ticker":"INTC",  "name":"Intel Corp.",               "sector":"Technology",       "price":  35.20, "change": -0.80, "change_pct": -2.22, "volume": 55000000, "market_cap": 148, "pe":  8.5, "eps":  4.14, "week52_high": 51.28, "week52_low": 18.51},
    {"ticker":"AVGO",  "name":"Broadcom Inc.",             "sector":"Technology",       "price":1580.00, "change": 22.50, "change_pct":  1.44, "volume":  3500000, "market_cap": 736, "pe": 52.4, "eps": 30.15, "week52_high":1977.44,"week52_low":746.22},
    {"ticker":"ORCL",  "name":"Oracle Corp.",              "sector":"Technology",       "price": 128.50, "change":  1.20, "change_pct":  0.94, "volume":  8000000, "market_cap": 350, "pe": 33.2, "eps":  3.87, "week52_high":164.71, "week52_low": 99.26},
    {"ticker":"CRM",   "name":"Salesforce Inc.",           "sector":"Technology",       "price": 265.40, "change":  3.80, "change_pct":  1.45, "volume":  5500000, "market_cap": 258, "pe": 45.8, "eps":  5.79, "week52_high":318.71, "week52_low":195.58},
    {"ticker":"ADBE",  "name":"Adobe Inc.",                "sector":"Technology",       "price": 520.30, "change": -6.40, "change_pct": -1.22, "volume":  3200000, "market_cap": 238, "pe": 46.2, "eps": 11.26, "week52_high":638.25, "week52_low":433.95},
    {"ticker":"QCOM",  "name":"Qualcomm Inc.",             "sector":"Technology",       "price": 168.40, "change":  2.30, "change_pct":  1.38, "volume": 10000000, "market_cap": 188, "pe": 23.5, "eps":  7.17, "week52_high":230.63, "week52_low":106.94},
    {"ticker":"MU",    "name":"Micron Technology",         "sector":"Technology",       "price": 130.20, "change":  4.50, "change_pct":  3.58, "volume": 20000000, "market_cap": 144, "pe": 36.8, "eps":  3.54, "week52_high":157.54, "week52_low": 53.40},
    # Finance (10)
    {"ticker":"JPM",   "name":"JPMorgan Chase",            "sector":"Finance",          "price": 198.40, "change":  2.10, "change_pct":  1.07, "volume": 12000000, "market_cap": 572, "pe": 11.8, "eps": 16.82, "week52_high":220.82, "week52_low":135.19},
    {"ticker":"BAC",   "name":"Bank of America",           "sector":"Finance",          "price":  38.50, "change":  0.45, "change_pct":  1.18, "volume": 42000000, "market_cap": 295, "pe": 12.5, "eps":  3.08, "week52_high": 44.44, "week52_low": 24.96},
    {"ticker":"GS",    "name":"Goldman Sachs",             "sector":"Finance",          "price": 485.20, "change": -3.80, "change_pct": -0.78, "volume":  2800000, "market_cap": 164, "pe": 16.2, "eps": 29.95, "week52_high":532.88, "week52_low":288.56},
    {"ticker":"MS",    "name":"Morgan Stanley",            "sector":"Finance",          "price": 102.30, "change":  1.20, "change_pct":  1.19, "volume": 11000000, "market_cap": 168, "pe": 18.4, "eps":  5.56, "week52_high":116.38, "week52_low": 69.54},
    {"ticker":"V",     "name":"Visa Inc.",                 "sector":"Finance",          "price": 282.50, "change":  1.85, "change_pct":  0.66, "volume":  6800000, "market_cap": 580, "pe": 31.5, "eps":  8.97, "week52_high":290.96, "week52_low":213.83},
    {"ticker":"MA",    "name":"Mastercard Inc.",           "sector":"Finance",          "price": 482.30, "change":  3.20, "change_pct":  0.67, "volume":  3200000, "market_cap": 454, "pe": 36.8, "eps": 13.10, "week52_high":496.30, "week52_low":344.67},
    {"ticker":"WFC",   "name":"Wells Fargo",               "sector":"Finance",          "price":  58.30, "change":  0.90, "change_pct":  1.57, "volume": 22000000, "market_cap": 208, "pe": 12.1, "eps":  4.82, "week52_high": 67.18, "week52_low": 38.38},
    {"ticker":"BLK",   "name":"BlackRock Inc.",            "sector":"Finance",          "price": 798.40, "change":  8.20, "change_pct":  1.04, "volume":  1100000, "market_cap": 119, "pe": 21.8, "eps": 36.62, "week52_high":845.69, "week52_low":632.35},
    {"ticker":"C",     "name":"Citigroup Inc.",            "sector":"Finance",          "price":  62.40, "change": -0.60, "change_pct": -0.95, "volume": 18000000, "market_cap": 119, "pe":  9.8, "eps":  6.37, "week52_high": 73.87, "week52_low": 38.18},
    {"ticker":"AXP",   "name":"American Express",          "sector":"Finance",         "price": 232.80, "change":  2.50, "change_pct":  1.09, "volume":  3500000, "market_cap": 168, "pe": 19.5, "eps": 11.94, "week52_high":242.51, "week52_low":142.06},
    # Healthcare (8)
    {"ticker":"JNJ",   "name":"Johnson & Johnson",         "sector":"Healthcare",       "price": 147.80, "change": -1.20, "change_pct": -0.81, "volume":  9500000, "market_cap": 356, "pe": 24.3, "eps":  6.08, "week52_high":175.97, "week52_low":143.13},
    {"ticker":"UNH",   "name":"UnitedHealth Group",        "sector":"Healthcare",       "price": 492.50, "change":  5.80, "change_pct":  1.19, "volume":  3100000, "market_cap": 453, "pe": 21.5, "eps": 22.91, "week52_high":558.47, "week52_low":419.45},
    {"ticker":"PFE",   "name":"Pfizer Inc.",               "sector":"Healthcare",       "price":  28.30, "change": -0.40, "change_pct": -1.39, "volume": 35000000, "market_cap": 160, "pe": 45.6, "eps":  0.62, "week52_high": 43.01, "week52_low": 25.20},
    {"ticker":"ABBV",  "name":"AbbVie Inc.",               "sector":"Healthcare",       "price": 172.40, "change":  1.90, "change_pct":  1.11, "volume":  7200000, "market_cap": 304, "pe": 52.3, "eps":  3.30, "week52_high":182.04, "week52_low":120.57},
    {"ticker":"LLY",   "name":"Eli Lilly and Co.",         "sector":"Healthcare",       "price": 820.50, "change": 15.30, "change_pct":  1.90, "volume":  3800000, "market_cap": 780, "pe":112.4, "eps":  7.30, "week52_high":862.64, "week52_low":423.82},
    {"ticker":"MRK",   "name":"Merck & Co.",               "sector":"Healthcare",       "price": 128.60, "change":  0.80, "change_pct":  0.63, "volume":  8900000, "market_cap": 326, "pe": 19.2, "eps":  6.70, "week52_high":134.63, "week52_low": 97.02},
    {"ticker":"TMO",   "name":"Thermo Fisher Scientific",  "sector":"Healthcare",       "price": 565.30, "change": -4.20, "change_pct": -0.74, "volume":  1800000, "market_cap": 218, "pe": 31.5, "eps": 17.95, "week52_high":609.86, "week52_low":440.32},
    {"ticker":"ABT",   "name":"Abbott Laboratories",       "sector":"Healthcare",       "price": 108.40, "change":  1.10, "change_pct":  1.02, "volume":  5500000, "market_cap": 188, "pe": 31.8, "eps":  3.41, "week52_high":118.36, "week52_low": 88.47},
    # Energy (4)
    {"ticker":"XOM",   "name":"Exxon Mobil Corp.",         "sector":"Energy",           "price": 112.30, "change": -0.90, "change_pct": -0.80, "volume": 18000000, "market_cap": 453, "pe": 13.8, "eps":  8.14, "week52_high":123.75, "week52_low": 95.77},
    {"ticker":"CVX",   "name":"Chevron Corp.",             "sector":"Energy",           "price": 155.20, "change":  1.40, "change_pct":  0.91, "volume": 11000000, "market_cap": 296, "pe": 15.2, "eps": 10.21, "week52_high":172.72, "week52_low":135.86},
    {"ticker":"COP",   "name":"ConocoPhillips",            "sector":"Energy",           "price": 118.50, "change":  2.10, "change_pct":  1.80, "volume":  7500000, "market_cap": 147, "pe": 14.5, "eps":  8.17, "week52_high":135.94, "week52_low": 95.43},
    {"ticker":"SLB",   "name":"SLB (Schlumberger)",        "sector":"Energy",           "price":  48.20, "change": -0.50, "change_pct": -1.03, "volume": 14000000, "market_cap":  68, "pe": 15.8, "eps":  3.05, "week52_high": 59.32, "week52_low": 42.18},
    # Consumer Disc. (6)
    {"ticker":"AMZN",  "name":"Amazon.com Inc.",           "sector":"Consumer Disc.",   "price": 192.50, "change":  3.20, "change_pct":  1.69, "volume": 28000000, "market_cap":2020, "pe": 58.2, "eps":  3.31, "week52_high":201.20, "week52_low":101.26},
    {"ticker":"HD",    "name":"Home Depot Inc.",           "sector":"Consumer Disc.",   "price": 342.80, "change": -4.20, "change_pct": -1.21, "volume":  4200000, "market_cap": 340, "pe": 22.5, "eps": 15.23, "week52_high":396.52, "week52_low":274.97},
    {"ticker":"COST",  "name":"Costco Wholesale",          "sector":"Consumer Disc.",   "price": 858.30, "change":  8.50, "change_pct":  1.00, "volume":  2200000, "market_cap": 380, "pe": 52.8, "eps": 16.26, "week52_high":923.83, "week52_low":680.82},
    {"ticker":"NKE",   "name":"Nike Inc.",                 "sector":"Consumer Disc.",   "price":  95.40, "change": -1.80, "change_pct": -1.85, "volume": 10000000, "market_cap": 144, "pe": 27.4, "eps":  3.48, "week52_high":123.21, "week52_low": 70.75},
    {"ticker":"MCD",   "name":"McDonald's Corp.",          "sector":"Consumer Disc.",   "price": 285.60, "change":  1.20, "change_pct":  0.42, "volume":  4800000, "market_cap": 204, "pe": 24.8, "eps": 11.51, "week52_high":317.97, "week52_low":245.73},
    {"ticker":"SBUX",  "name":"Starbucks Corp.",           "sector":"Consumer Disc.",   "price":  78.30, "change": -2.10, "change_pct": -2.61, "volume":  9500000, "market_cap":  88, "pe": 23.5, "eps":  3.33, "week52_high":115.48, "week52_low": 71.61},
    # Consumer Staples (4)
    {"ticker":"WMT",   "name":"Walmart Inc.",              "sector":"Consumer Staples", "price":  68.40, "change":  0.55, "change_pct":  0.81, "volume": 15000000, "market_cap": 548, "pe": 36.1, "eps":  1.89, "week52_high": 74.46, "week52_low": 47.19},
    {"ticker":"PG",    "name":"Procter & Gamble",          "sector":"Consumer Staples", "price": 165.20, "change":  0.80, "change_pct":  0.49, "volume":  7200000, "market_cap": 391, "pe": 26.4, "eps":  6.26, "week52_high":173.31, "week52_low":131.96},
    {"ticker":"KO",    "name":"Coca-Cola Co.",             "sector":"Consumer Staples", "price":  62.40, "change":  0.30, "change_pct":  0.48, "volume": 13000000, "market_cap": 269, "pe": 26.5, "eps":  2.36, "week52_high": 66.87, "week52_low": 51.55},
    {"ticker":"PEP",   "name":"PepsiCo Inc.",              "sector":"Consumer Staples", "price": 175.30, "change": -0.70, "change_pct": -0.40, "volume":  5800000, "market_cap": 240, "pe": 24.8, "eps":  7.07, "week52_high":196.88, "week52_low":155.83},
    # Industrial (5)
    {"ticker":"BA",    "name":"Boeing Co.",                "sector":"Industrial",       "price": 188.20, "change": -2.50, "change_pct": -1.31, "volume":  9800000, "market_cap": 115, "pe":   0.0,"eps":-19.45, "week52_high":267.54, "week52_low":159.70},
    {"ticker":"CAT",   "name":"Caterpillar Inc.",          "sector":"Industrial",       "price": 352.40, "change":  4.20, "change_pct":  1.21, "volume":  3500000, "market_cap": 175, "pe": 17.2, "eps": 20.49, "week52_high":388.63, "week52_low":208.37},
    {"ticker":"HON",   "name":"Honeywell Intl.",           "sector":"Industrial",       "price": 196.30, "change":  1.80, "change_pct":  0.93, "volume":  4200000, "market_cap": 127, "pe": 23.4, "eps":  8.39, "week52_high":229.43, "week52_low":181.86},
    {"ticker":"UPS",   "name":"United Parcel Service",     "sector":"Industrial",       "price": 148.20, "change": -3.40, "change_pct": -2.24, "volume":  6800000, "market_cap": 126, "pe": 20.1, "eps":  7.37, "week52_high":193.02, "week52_low":130.66},
    {"ticker":"RTX",   "name":"RTX Corp.",                 "sector":"Industrial",       "price": 105.30, "change":  0.90, "change_pct":  0.86, "volume":  7200000, "market_cap": 140, "pe": 40.5, "eps":  2.60, "week52_high":106.48, "week52_low": 63.76},
    # Communication (3)
    {"ticker":"NFLX",  "name":"Netflix Inc.",              "sector":"Communication",    "price": 628.50, "change": 12.30, "change_pct":  1.99, "volume":  4200000, "market_cap": 271, "pe": 48.2, "eps": 13.04, "week52_high":700.64, "week52_low":344.73},
    {"ticker":"DIS",   "name":"Walt Disney Co.",           "sector":"Communication",    "price": 112.40, "change": -1.60, "change_pct": -1.40, "volume": 12000000, "market_cap": 205, "pe": 72.8, "eps":  1.54, "week52_high":123.74, "week52_low": 78.73},
    {"ticker":"T",     "name":"AT&T Inc.",                 "sector":"Communication",    "price":  18.20, "change":  0.10, "change_pct":  0.55, "volume": 55000000, "market_cap": 130, "pe": 12.5, "eps":  1.46, "week52_high": 20.77, "week52_low": 14.46},
    # Real Estate (2)
    {"ticker":"AMT",   "name":"American Tower Corp.",      "sector":"Real Estate",      "price": 198.40, "change":  2.80, "change_pct":  1.43, "volume":  2400000, "market_cap":  93, "pe": 48.7, "eps":  4.07, "week52_high":242.72, "week52_low":154.58},
    {"ticker":"PLD",   "name":"Prologis Inc.",             "sector":"Real Estate",      "price": 128.30, "change": -1.10, "change_pct": -0.85, "volume":  5800000, "market_cap": 119, "pe": 37.2, "eps":  3.45, "week52_high":140.44, "week52_low":100.59},
    # Materials (2)
    {"ticker":"LIN",   "name":"Linde plc",                 "sector":"Materials",        "price": 458.20, "change":  3.50, "change_pct":  0.77, "volume":  1800000, "market_cap": 218, "pe": 33.8, "eps": 13.56, "week52_high":479.24, "week52_low":352.72},
    {"ticker":"APD",   "name":"Air Products & Chemicals",  "sector":"Materials",        "price": 265.40, "change": -2.20, "change_pct": -0.82, "volume":  1500000, "market_cap":  59, "pe": 23.6, "eps": 11.25, "week52_high":336.86, "week52_low":233.56},
    # Utilities (2)
    {"ticker":"NEE",   "name":"NextEra Energy",            "sector":"Utilities",        "price":  68.30, "change":  0.40, "change_pct":  0.59, "volume":  9500000, "market_cap": 139, "pe": 21.4, "eps":  3.19, "week52_high": 85.76, "week52_low": 44.67},
    {"ticker":"DUK",   "name":"Duke Energy Corp.",         "sector":"Utilities",        "price": 102.40, "change":  0.60, "change_pct":  0.59, "volume":  4200000, "market_cap":  66, "pe": 20.8, "eps":  4.92, "week52_high":108.38, "week52_low": 87.65},
]

# ── 지수 더미 데이터 ────────────────────────────────────────────────────────────
INDICES = [
    {"name":"S&P 500",      "value":  5248.32, "change":   18.54, "change_pct":  0.35},
    {"name":"NASDAQ",       "value": 16428.82, "change":  -45.23, "change_pct": -0.27},
    {"name":"Dow Jones",    "value": 39387.76, "change":  125.08, "change_pct":  0.32},
    {"name":"Russell 2000", "value":  2082.47, "change":    8.34, "change_pct":  0.40},
    {"name":"KOSPI",        "value":  2700.00, "change":   15.00, "change_pct":  0.56},
    {"name":"KOSDAQ",       "value":   870.00, "change":    3.50, "change_pct":  0.40},
    {"name":"US500",        "value":  5230.00, "change":   18.00, "change_pct":  0.34},
    {"name":"US30",         "value": 38950.00, "change":  120.00, "change_pct":  0.31},
    {"name":"US Tech 100",  "value": 18350.00, "change":  -55.00, "change_pct": -0.30},
    {"name":"WTI Crude",    "value":    82.45, "change":    0.87, "change_pct":  1.07},
    {"name":"Gold",         "value":  2325.80, "change":  -12.30, "change_pct": -0.53},
    {"name":"Bitcoin",      "value": 67500.00, "change":  850.00, "change_pct":  1.28},
    {"name":"10Y Yield",    "value":     4.42, "change":    0.03, "change_pct":  0.68},
    {"name":"DXY",          "value":   104.52, "change":   -0.18, "change_pct": -0.17},
    {"name":"EUR/USD",      "value":    1.082, "change":  -0.001, "change_pct": -0.11},
    {"name":"VIX",          "value":    13.52, "change":   -0.48, "change_pct": -3.43},
]

# ── 뉴스 더미 데이터 ────────────────────────────────────────────────────────────
NEWS = [
    {"id": 1, "title":"NVIDIA Surges After Reporting Record Q1 Revenue, Beats Estimates by Wide Margin",   "source":"Bloomberg",       "time":"10m ago",  "ticker":"NVDA", "sentiment":"positive"},
    {"id": 2, "title":"Fed Holds Rates Steady, Signals Just One Cut Possible This Year",                    "source":"Reuters",         "time":"35m ago",  "ticker":None,   "sentiment":"neutral"},
    {"id": 3, "title":"Apple Set to Unveil AI-Powered Features Across iPhone Lineup at WWDC",              "source":"WSJ",             "time":"1h ago",   "ticker":"AAPL", "sentiment":"positive"},
    {"id": 4, "title":"Tesla Faces Expanded Recall on Cybertruck Over Safety Concerns",                     "source":"CNBC",            "time":"2h ago",   "ticker":"TSLA", "sentiment":"negative"},
    {"id": 5, "title":"Eli Lilly's Obesity Drug Zepbound Shows Strong Demand, Raises Full-Year Outlook",   "source":"Financial Times", "time":"3h ago",   "ticker":"LLY",  "sentiment":"positive"},
    {"id": 6, "title":"Meta Confirms 2025 Launch Date for AR Glasses, Shares Jump 3%",                     "source":"TechCrunch",      "time":"4h ago",   "ticker":"META", "sentiment":"positive"},
    {"id": 7, "title":"JPMorgan Raises S&P 500 Year-End Target to 5,500 Amid Earnings Optimism",           "source":"Bloomberg",       "time":"5h ago",   "ticker":"JPM",  "sentiment":"positive"},
    {"id": 8, "title":"Starbucks CEO Steps Down Amid Slowing Sales and Customer Traffic Decline",           "source":"Reuters",         "time":"6h ago",   "ticker":"SBUX", "sentiment":"negative"},
    {"id": 9, "title":"US CPI Comes in Slightly Above Expectations, Weighing on Rate Cut Bets",             "source":"AP",              "time":"7h ago",   "ticker":None,   "sentiment":"negative"},
    {"id":10, "title":"Netflix Adds 9.3M Subscribers in Q1, Surpassing Wall Street Forecasts",             "source":"CNBC",            "time":"8h ago",   "ticker":"NFLX", "sentiment":"positive"},
    {"id":11, "title":"Intel Announces $8.5B in Federal Grants to Boost US Chip Manufacturing",            "source":"WSJ",             "time":"9h ago",   "ticker":"INTC", "sentiment":"positive"},
    {"id":12, "title":"Boeing Faces New FAA Investigation Over Quality Control at 737 MAX Plant",           "source":"Financial Times", "time":"10h ago",  "ticker":"BA",   "sentiment":"negative"},
]


if __name__ == "__main__":
    initial_load()
    _scheduler.start()
    # Render 등 호스팅 서비스는 PORT 환경변수로 포트를 지정하고, 0.0.0.0으로 바인딩해야
    # 외부에서 접속 가능하다. 로컬 실행 시(.env 미설정)에는 기존처럼 5001 포트를 사용.
    # [보안] 0.0.0.0은 Render(RENDER 환경변수 자동 설정)에서만 — 로컬은 127.0.0.1로 고정해
    # 같은 네트워크(공용 와이파이 등)의 다른 기기가 접속하지 못하게 한다.
    _port = int(os.environ.get("PORT", 5001))
    _host = "0.0.0.0" if os.environ.get("RENDER") else "127.0.0.1"
    socketio.run(app, host=_host, port=_port, debug=False, allow_unsafe_werkzeug=True)
