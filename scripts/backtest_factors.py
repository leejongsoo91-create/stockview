"""
backtest_factors.py -- 신호 재료 하나씩 '점수 순위' 시험 (12-06, 조합 만들기 2단계)

방법 (주식 연구에서 쓰는 표준 방식):
  - 10거래일마다 하루를 골라(겹치지 않게) 그날 모든 종목을 재료 값으로 줄 세움 → 10등분
  - 각 칸의 다음 10거래일 수익(다음 날 시가 매수 → 10일째 종가)을 '그날 전체 종목 평균' 대비 초과 수익으로 계산
  - 날짜 하나 = 1건 (같은 날 수백 종목이 같이 움직이는 것을 여러 건으로 세지 않음) → 날짜 단위 t값
  - 해마다 따로: 상위 10%가 평균보다 나은 해가 몇 해인가
  - 0/1 재료(신호 있음/없음)는 그날 '있는 종목 평균 − 전체 평균'
  - 비용: 상위 칸 수익에서 KR 0.43%(수수료·세금 0.23 + 미끄러짐 0.2) · US 0.10% 빼서 '비용 뒤'도 표시
미래 정보 금지: 모든 재료는 그날 종가까지 값만 씀. 주봉은 그날까지, 다이버전스는 확정된 날부터.
데이터: KR logs/bt_cache_kr/ (네이버 수정주가, fetch_kr_daily_naver.py) — 20일 평균 거래대금 10억 원↑만
        US logs/bt_cache/ (야후, 시총 상위 300)
결과: logs/backtest_factors_<시장>.txt / .json (gitignore — 숫자는 공개 저장소에 안 씀, 결정 012)
실행: .venv/bin/python scripts/backtest_factors.py [kr|us|all]
"""
import gzip, json, math, os, sys, time
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
_argv = sys.argv; sys.argv = [sys.argv[0]]
import backtest_300 as bt                              # noqa: E402
import backtest_trend_signals as tr                    # noqa: E402
import backtest_brief_signals as bb                    # noqa: E402  sig_tech(실제)·div_confirmed·weekly_trend_real
sys.argv = _argv
WHICH = sys.argv[1] if len(sys.argv) > 1 else 'all'
FWD, STEP, WARM = 10, 10, 260
MIN_VALUE_KR = 1e9                                     # 20일 평균 거래대금 10억 원


def _ts(d):
    return int(datetime.strptime(d, '%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp())


def load_kr():
    d = os.path.join(ROOT, 'logs', 'bt_cache_kr'); data = {}
    for f in os.listdir(d):
        if not f.endswith('.json.gz'): continue
        rows = json.load(gzip.open(os.path.join(d, f)))
        o = [{'time': _ts(r['t']), 'date': r['t'], 'open': r['o'], 'high': r['h'], 'low': r['l'],
              'close': r['c'], 'volume': r['v']} for r in rows]
        data[f[:-8]] = o
    idx = {'KOSPI': data.pop('IDX_KOSPI'), 'KOSDAQ': data.pop('IDX_KOSDAQ')}
    uni = {s['code']: s['market'] for s in json.load(open(os.path.join(d, 'universe.json'), encoding='utf-8'))}
    return {k: v for k, v in data.items() if len(v) >= WARM + 20}, idx, (lambda c: uni.get(c, 'KOSDAQ'))


def load_us():
    data = {}
    for t in bt.US_300:
        p = os.path.join(tr.CACHE, f'{t}_5y.json')
        if not os.path.exists(p): continue
        o = json.load(open(p))
        for x in o: x['date'] = datetime.fromtimestamp(x['time'], timezone.utc).strftime('%Y-%m-%d')
        if len(o) >= WARM + 20: data[t] = o
    g = tr.fetch('^GSPC')
    for x in g: x['date'] = datetime.fromtimestamp(x['time'], timezone.utc).strftime('%Y-%m-%d')
    return data, {'SPX': g}, (lambda c: 'SPX')


# ── 재료 (그날 종가까지 아는 값) ────────────────────────────────────────────────
def _rsi(c, p=14):
    return bt.calc_rsi(c, p)


def features(o, idx_close_by_date, is_kr, want=None):
    """종목 하나의 날짜별 재료 {줄 번호: dict} — want(시험 날짜의 줄 번호)만 계산·보관.
    12-06: 예전엔 모든 날짜를 보관해 국내 2,500종목 × 약 1,500일 dict가 메모리 4GB를 넘겨 개발 서버가 멈췄다(시험에 쓰는 건 약 130일뿐)."""
    n = len(o); c = [x['close'] for x in o]; v = [x['volume'] for x in o]
    rsi = _rsi(c); tech = bb.sig_tech(o, is_kr, 'real'); div = bb.div_confirmed(o); wt = bb.weekly_trend_real(o)
    pb = bt.calc_bb(c)
    out = {}
    for i in range(WARM, n):
        if want is not None and i not in want:
            continue
        val20 = sum(c[j] * v[j] for j in range(i - 19, i + 1)) / 20
        v20 = sum(v[j] for j in range(i - 20, i)) / 20
        rets = [c[j] / c[j - 1] - 1 for j in range(i - 59, i + 1)]
        m = sum(rets) / 60; sd = math.sqrt(sum((r - m) ** 2 for r in rets) / 59)
        hi = max(x['high'] for x in o[i - 251:i + 1]); lo = min(x['low'] for x in o[i - 251:i + 1])
        ma200 = sum(c[i - 199:i + 1]) / 200; ma50 = sum(c[i - 49:i + 1]) / 50
        ic = idx_close_by_date
        i60 = (ic.get(o[i]['date']), ic.get(o[i - 60]['date']))
        bw = None
        if pb[i] is not None:
            seg = c[i - 19:i + 1]; mu = sum(seg) / 20; s2 = math.sqrt(sum((x - mu) ** 2 for x in seg) / 20)
            bw = 4 * s2 / mu if mu else None
        out[i] = {
            'value20': val20,
            # 연속 재료 (값이 클수록 '좋다'고 미리 정한 방향)
            '단기 반전 (5일 하락폭)':       -(c[i] / c[i - 5] - 1),
            '중기 모멘텀 (12-1개월)':        c[i - 21] / c[i - 252] - 1,
            '52주 고가 근접':               c[i] / hi if hi else None,
            '52주 위치 낮음 (저가 근처)':    -((c[i] - lo) / (hi - lo)) if hi > lo else None,
            '저변동성 (60일)':              -sd,
            '거래량 배수 (20일)':            v[i] / v20 if v20 else None,
            'RSI 낮음 (과매도)':            -rsi[i] if rsi[i] is not None else None,
            '200일선 위 거리':              c[i] / ma200 - 1,
            '상대 강도 (60일, 지수 대비)':   (c[i] / c[i - 60]) - (i60[0] / i60[1]) if all(i60) else None,
            '볼린저 폭 좁음':               -bw if bw else None,
            # 0/1 재료
            '#기술적 매수 신호 (10일 안)':   int(any(tech[j] == 1 for j in range(i - 9, i + 1))),
            '#상승 다이버전스 확정 (10일 안)': int(any(div[j] == 1 for j in range(i - 9, i + 1))),
            '#주봉 13주선 위':              int(wt[i] == 1),
            '#50일선 > 200일선':            int(ma50 > ma200),
            '#거래량 2배 + 양봉':           int(v20 > 0 and v[i] >= 2 * v20 and c[i] > o[i]['open']),
        }
    return out


def run(label, data, idx, market_of, is_kr, cost):
    t0 = time.time()
    icl = {k: {x['date']: x['close'] for x in s} for k, s in idx.items()}
    ref = max(idx.values(), key=len)
    dates = [x['date'] for x in ref][WARM:-(FWD + 1):STEP]
    dset = set(dates)
    feats, pos = {}, {}
    for k, (code, o) in enumerate(data.items(), 1):
        pos[code] = {x['date']: i for i, x in enumerate(o)}
        feats[code] = features(o, icl[market_of(code)], is_kr, {i for d, i in pos[code].items() if d in dset})
        if k % 300 == 0: print(f'  재료 계산 {k}/{len(data)} · {time.time() - t0:.0f}초', flush=True)
    names = [k for k in next(f for fs in feats.values() for f in fs.values() if f).keys() if k != 'value20']
    per = {nm: [] for nm in names}                     # (날짜, 상위, 하위, 상위-평균) 또는 (날짜, 있음-평균, 건수)
    n_used = []
    for d in dates:
        rows = []
        for code, o in data.items():
            i = pos[code].get(d)
            if i is None or i + FWD >= len(o) or feats[code].get(i) is None: continue
            f = feats[code][i]
            if is_kr and f['value20'] < MIN_VALUE_KR: continue
            e = o[i + 1]['open']
            if e <= 0: continue
            r = o[i + FWD]['close'] / e - 1
            if abs(r) > 2: continue                   # 데이터 오류 방어
            rows.append((f, r))
        if len(rows) < 50: continue
        n_used.append(len(rows))
        avg = sum(r for _, r in rows) / len(rows)
        for nm in names:
            if nm.startswith('#'):
                hit = [r for f, r in rows if f[nm]]
                if len(hit) >= 3: per[nm].append((d, sum(hit) / len(hit) - avg, len(hit)))
            else:
                xs = sorted(((f[nm], r) for f, r in rows if f[nm] is not None), key=lambda x: x[0])
                if len(xs) < 50: continue
                k10 = len(xs) // 10
                top = sum(r for _, r in xs[-k10:]) / k10; bot = sum(r for _, r in xs[:k10]) / k10
                per[nm].append((d, top - avg, bot - avg))
    lines = [f'\n== {label}: 종목 {len(data)} · 시험 날짜 {len(n_used)}개(10거래일 간격) · 날짜당 평균 {sum(n_used) / max(1, len(n_used)):.0f}종목 ==',
             '(상위 10% 초과 = 그날 전체 평균 대비 10일 수익 차이, 날짜 평균. t = 날짜 단위 t값, 2 넘으면 우연 아닐 가능성 높음)',
             f'{"재료":<30}{"상위10% 초과":>11}{"t":>6}{"하위10% 초과":>11}{"위-아래":>8}{"비용 뒤 상위":>11}{"좋은 해":>9}']
    res = {}
    for nm in names:
        p = per[nm]
        if not p: continue
        a = [x[1] for x in p]; m = sum(a) / len(a)
        sd = math.sqrt(sum((x - m) ** 2 for x in a) / max(1, len(a) - 1)); t = m / (sd / math.sqrt(len(a))) if sd else 0
        yrs = {}
        for x in p: yrs.setdefault(x[0][:4], []).append(x[1])
        good = sum(1 for y in yrs.values() if sum(y) / len(y) > 0)
        if nm.startswith('#'):
            cnt = sum(x[2] for x in p) / len(p)
            lines.append(f'{nm[1:] + f" (평균 {cnt:.0f}종목)":<30}{m * 100:>+10.2f}%{t:>6.1f}{"":>11}{"":>8}{(m - cost) * 100:>+10.2f}%{good:>5}/{len(yrs)}')
            res[nm] = {'excess': m, 't': t, 'good_years': good, 'years': len(yrs), 'avg_n': cnt}
        else:
            b = [x[2] for x in p]; mb = sum(b) / len(b)
            lines.append(f'{nm:<30}{m * 100:>+10.2f}%{t:>6.1f}{mb * 100:>+10.2f}%{(m - mb) * 100:>+7.2f}%{(m - cost) * 100:>+10.2f}%{good:>5}/{len(yrs)}')
            res[nm] = {'top': m, 't': t, 'bot': mb, 'good_years': good, 'years': len(yrs),
                       'by_year': {y: sum(v) / len(v) for y, v in yrs.items()}}
    lines.append(f'걸린 시간 {time.time() - t0:.0f}초')
    print('\n'.join(lines), flush=True)
    return res, lines


if __name__ == '__main__':
    out = {}
    for mk in (['kr', 'us'] if WHICH == 'all' else [WHICH]):
        if mk == 'kr':
            data, idx, mo = load_kr(); res, lines = run('국내 (네이버 수정주가, 거래대금 10억↑)', data, idx, mo, True, 0.0043)
        else:
            data, idx, mo = load_us(); res, lines = run('미국 (시총 상위 300)', data, idx, mo, False, 0.0010)
        out[mk] = res
        open(os.path.join(ROOT, 'logs', f'backtest_factors_{mk}.txt'), 'w', encoding='utf-8').write('\n'.join(lines))
    json.dump(out, open(os.path.join(ROOT, 'logs', 'backtest_factors.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
