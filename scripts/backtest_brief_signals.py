"""
backtest_brief_signals.py -- 기술적 신호 + Brief 목록형 신호 필요·불필요 가리기 (12-06)

대상: ① 기술적 매수·매도(3가지 계산법 비교 — RSI 다이버전스를 언제 아느냐)
      ② 거래량 급증(2배↑, 오른 날·내린 날) · 캔들 패턴 · RSI 다이버전스(확정 시점) · 52주 고가·저가 근처 진입
비교 기준: "아무 날이나 샀을 때"(같은 종목·같은 기간) — 이보다 못하면 필요 없는 신호
규칙: 신호 다음 날 시가 진입, 10거래일 뒤 방향 / 손절 ATR(14)×2·목표 2:1·최대 20일(R), 비용 KR 0.25%·US 0.05%
      (decisions/003·backtest_trend_signals.py와 같은 규칙 — 숫자를 서로 비교할 수 있게)
데이터: KR = logs/analysis/cache/ (분석 담당이 받은 코스피 128+코스닥 272, 시총 구간별 고르게, 6.5년) — 추가 요청 0
        US = logs/bt_cache/ (없으면 야후에서 1개씩 1초 간격, 5년)
결과: logs/backtest_brief_signals.txt / .json (gitignore — 숫자는 공개 저장소에 안 씀, 결정 012)
실행: .venv/bin/python scripts/backtest_brief_signals.py [kr|us|all]
"""
import gzip, json, os, sys, time
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
_argv = sys.argv; sys.argv = [sys.argv[0]]
import backtest_300 as bt                              # noqa: E402  지표 함수 재사용
import backtest_trend_signals as tr                    # noqa: E402  fetch·atr·trades·summarize·sig_current
sys.argv = _argv
WHICH = sys.argv[1] if len(sys.argv) > 1 else 'all'
FWD = 10
ORDER = 5                                              # 다이버전스 고점·저점 확정에 필요한 뒤 봉 수


def load_kr():
    d = os.path.join(ROOT, 'logs', 'analysis', 'cache'); out = {}
    for f in sorted(os.listdir(d)):
        if not f.endswith('.json.gz') or f.startswith('IDX_'): continue
        rows = json.load(gzip.open(os.path.join(d, f)))
        o = [{'time': int(datetime.strptime(r['t'], '%Y-%m-%d').timestamp()), 'open': r['o'], 'high': r['h'],
              'low': r['l'], 'close': r['c'], 'volume': r.get('v') or 0} for r in rows
             if None not in (r.get('o'), r.get('h'), r.get('l'), r.get('c')) and r['c'] > 0 and r['o'] > 0]
        # 야후 국내 일봉에 분할·병합 미반영 봉이 있음(분석 담당 12-06 발견) → 하루 ±35% 넘는 봉이 있는 종목은 뺌
        if any(abs(o[i]['close'] / o[i - 1]['close'] - 1) > 0.35 for i in range(1, len(o))): continue
        if len(o) >= 300: out[f.split('_')[0]] = o
    return out


def load_us():
    out = {}
    for k, t in enumerate(bt.US_300, 1):
        p = os.path.join(tr.CACHE, f'{t}_5y.json')
        cached = os.path.exists(p)
        o = tr.fetch(t)
        if not cached: time.sleep(1.0)                 # 야후 429 방지 — 1개씩 약 1.25초 간격
        if len(o) >= 300: out[t] = o
        if k % 50 == 0: print(f'  US 데이터 {k}/{len(bt.US_300)}', flush=True)
    return out


# ── 신호 (+1 매수 / -1 매도 / 0) ─────────────────────────────────────────────
def div_confirmed(o):
    """다이버전스는 두 번째 저점(고점) 뒤 ORDER봉이 지나야 확정 → 확정된 날에 표시 (미래 정보 안 씀)"""
    d = bt.calc_rsi_divergence(o); n = len(o); out = [0] * n
    for i, v in enumerate(d):
        if v and i + ORDER < n: out[i + ORDER] = v
    return out


def weekly_trend_real(o, p=13):
    """주봉 13주선 추세를 그날까지 아는 값으로만: 이번 주 종가 = 그날 종가 (bt.get_weekly_trend_array는 그 주 금요일 종가를 미리 씀)"""
    from datetime import datetime as _dt, timedelta as _td
    closes = []; key = None; out = [0] * len(o)
    for i, bar in enumerate(o):
        d = _dt.fromtimestamp(bar['time'], __import__('datetime').timezone.utc); k = (d - _td(days=d.weekday())).strftime('%Y%m%d')
        if k != key: closes.append(bar['close']); key = k
        else: closes[-1] = bar['close']
        if len(closes) >= p:
            ma = sum(closes[-p:]) / p
            out[i] = 1 if closes[-1] > ma else -1
    return out


def sig_tech(o, is_kr, mode, real_week=True):
    """mode: 'old' = 예전 시험(다이버전스를 저점 날에 앎 — 미래 정보), 'real' = 확정된 날에 앎, 'none' = 다이버전스 없이.
    지금 서버·화면이 오늘 신호를 낼 때는 오늘이 저점일 수 없어 사실상 'none'과 같다."""
    c = [d['close'] for d in o]; n = len(c)
    base = bt.base_sig(o)
    div = bt.calc_rsi_divergence(o) if mode == 'old' else (div_confirmed(o) if mode == 'real' else [0] * n)
    s = [base[i] + div[i] for i in range(n)]
    wt = weekly_trend_real(o) if real_week else bt.get_weekly_trend_array(o, 13); pb = bt.calc_bb(c)
    pat = bt.calc_candle_patterns(o) if is_kr else None
    thr_sell = 0.85 if is_kr else 0.65
    out = [0] * n; prev = 0
    for i in range(n):
        v = s[i]
        if (wt[i] == 1 and v < 0) or (wt[i] == -1 and v > 0): v = 0
        if pb[i] is not None:
            if v >= 2 and pb[i] >= 0.35: v = 0
            if v <= -2 and pb[i] <= thr_sell: v = 0
        if is_kr and v <= -2 and not any(pat[j] < 0 for j in range(max(0, i - 2), i + 1)): v = 0
        if v != prev and abs(v) >= 2: out[i] = 1 if v > 0 else -1
        prev = v
    return out


def sig_volume(o, side):
    n = len(o); out = [0] * n
    for i in range(21, n):
        vs = [o[j]['volume'] for j in range(i - 20, i) if o[j]['volume']]
        if not vs or not o[i]['volume']: continue
        if o[i]['volume'] / (sum(vs) / len(vs)) < 2.0: continue
        up = o[i]['close'] > o[i - 1]['close']
        if side == 'any': out[i] = 1
        elif side == 'up' and up: out[i] = 1
        elif side == 'down' and not up: out[i] = 1
    return out


def sig_52w(o, side, near=10):
    n = len(o); out = [0] * n; prev = None
    for i in range(252, n):
        hi = max(x['high'] for x in o[i - 251:i + 1]); lo = min(x['low'] for x in o[i - 251:i + 1])
        if hi <= lo: prev = None; continue
        pos = (o[i]['close'] - lo) / (hi - lo) * 100
        if prev is not None:
            if side == 'high' and pos >= 100 - near and prev < 100 - near: out[i] = 1
            if side == 'low' and pos <= near and prev > near: out[i] = 1
        prev = pos
    return out


def only(arr, v):
    return [1 if x == v else 0 for x in arr]


STRATS = [
    # (이름, 함수, 방향: 'buy' = 오르면 맞음 / 'sell' = 내리면 맞음)
    ('아무 날이나 (비교 기준)',        lambda o, kr: [1] * len(o), 'base'),
    ('기술적 매수 — 예전 시험식',      lambda o, kr: only(sig_tech(o, kr, 'old', real_week=False), 1), 'buy'),
    ('기술적 매수 — 주봉만 바로잡음',  lambda o, kr: only(sig_tech(o, kr, 'old'), 1), 'buy'),
    ('기술적 매수 — 실제(확정 뒤)',    lambda o, kr: only(sig_tech(o, kr, 'real'), 1), 'buy'),
    ('기술적 매수 — 다이버전스 없이',  lambda o, kr: only(sig_tech(o, kr, 'none'), 1), 'buy'),
    ('기술적 매도 — 예전 시험식',      lambda o, kr: only(sig_tech(o, kr, 'old', real_week=False), -1), 'sell'),
    ('기술적 매도 — 실제(확정 뒤)',    lambda o, kr: only(sig_tech(o, kr, 'real'), -1), 'sell'),
    ('기술적 매도 — 다이버전스 없이',  lambda o, kr: only(sig_tech(o, kr, 'none'), -1), 'sell'),
    ('거래량 급증 2배 (전부)',          lambda o, kr: sig_volume(o, 'any'), 'buy'),
    ('거래량 급증 + 오른 날',          lambda o, kr: sig_volume(o, 'up'), 'buy'),
    ('거래량 급증 + 내린 날',          lambda o, kr: sig_volume(o, 'down'), 'buy'),
    ('캔들 상승 패턴',                 lambda o, kr: only(bt.calc_candle_patterns(o), 1), 'buy'),
    ('캔들 하락 패턴',                 lambda o, kr: only(bt.calc_candle_patterns(o), -1), 'sell'),
    ('RSI 상승 다이버전스 (확정 뒤)',  lambda o, kr: only(div_confirmed(o), 1), 'buy'),
    ('RSI 하락 다이버전스 (확정 뒤)',  lambda o, kr: only(div_confirmed(o), -1), 'sell'),
    ('52주 고가 근처 진입 (90%↑)',     lambda o, kr: sig_52w(o, 'high'), 'buy'),
    ('52주 저가 근처 진입 (10%↓)',     lambda o, kr: sig_52w(o, 'low'), 'buy'),
]


def fwd_stats(o, sig):
    """신호 다음 날 시가 → 10거래일 뒤 종가 수익률 목록 (비용 전)"""
    r = []
    for i in range(len(o) - FWD - 1):
        if sig[i]:
            e = o[i + 1]['open']
            if e > 0: r.append(o[i + 1 + FWD - 1]['close'] / e - 1)
    return r


def run(label, data, is_kr, cost):
    print(f'\n== {label}: {len(data)}종목 ==', flush=True)
    print(f'{"신호":<26}{"건수":>7}{"10일 오름":>9}{"10일 평균":>9} | {"2:1 매매 건수":>11}{"승률":>7}{"평균R":>7}{"PF":>6}')
    rows = {}
    for name, fn, side in STRATS:
        fr = []; ra = []
        for t, o in data.items():
            s = fn(o, is_kr)
            fr += fwd_stats(o, s)
            if side != 'sell':
                a14 = tr.atr(o, 14)
                s2 = [v if (v and a14[i] and a14[i] / o[i]['close'] >= 0.005) else 0 for i, v in enumerate(s)]
                ra += tr.trades(o, s2, 'A', cost)
        up = sum(1 for x in fr if x > 0) / len(fr) * 100 if fr else 0
        avg = sum(fr) / len(fr) * 100 if fr else 0
        A = tr.summarize(ra)
        fa = f'{A["n"]:>11}{A["win"]:>6.1f}%{A["avg"]:>+7.2f}{A["pf"]:>6.2f}' if A else ' ' * 31
        print(f'{name:<26}{len(fr):>7}{up:>8.1f}%{avg:>+8.2f}% | {fa}', flush=True)
        rows[name] = {'n': len(fr), 'up': up, 'avg': avg, 'A': A}
    return rows


if __name__ == '__main__':
    t0 = time.time(); out = {}
    if WHICH in ('kr', 'all'): out['KR'] = run('국내 (분석 담당 표본, 6.5년)', load_kr(), True, 0.0025)
    if WHICH in ('us', 'all'): out['US'] = run('미국 (시총 상위 300, 5년)', load_us(), False, 0.0005)
    with open(os.path.join(ROOT, 'logs', 'backtest_brief_signals.json'), 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1, default=str)
    print(f'\n걸린 시간 {time.time() - t0:.0f}초')
