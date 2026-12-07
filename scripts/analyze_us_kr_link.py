"""
analyze_us_kr_link.py -- 미국 → 국내 다음 날 연동 분석 (12-08)

왜: 데일리 리포트의 「🇰🇷 국내 영향」 줄이 기억 속 짝(애플→LG이노텍 등)에 기대고 있었음.
    실제로 다음 날 국내 주가가 따라가는지 과거 주가로 재서, 근거 있는 짝만 쓰기 위함(사용자 12-08).

방법
- 미국 쪽 움직임: 하루 등락에서 나스닥100(QQQ) 등락을 뺀 「고유 움직임」(크립토는 그대로).
  국내 거래일 t에는 직전 국내 거래일 ~ t 전날 사이의 미국 거래일 등락을 모두 곱해 붙인다(휴일·주말 처리).
  비트코인은 날짜(UTC) 마감이 한국 09:00 → 국내 t일 시가와 겹침. 그래서 t일 「전전날 UTC 마감까지」로 한 칸 늦춘 값도 따로 잰다(btc_lag).
- 국내 쪽: t일 시가 갭·종가 등락에서 자기 시장 지수(코스피·코스닥)를 뺀 초과 몫.
- 지표: 시가 초과와의 상관(corr_gap), 종가 초과와의 상관(corr_close),
  미국 고유 움직임 ±3%(업종·반도체 ETF는 ±1.5% — 하루 3%는 드묾) 이상인 날 다음 국내 같은 방향 비율(hit)과 평균 초과(up_avg·dn_avg).
- 기간: 찾기 2023-01-01~2024-12-31, 확인 2025-01-01~끝. 판정은 확인 구간 값으로만.
- 짝 찾기: 미국 종목마다 국내 시총 3,000억 이상 보통주 전부에서 찾기 구간 corr_gap 상위 10 → 확인 구간 값 같이 기록.

자료: logs/bt_cache/<T>_5y.json(미국, 없으면 야후로 받아 logs/bt_cache_link/에 저장), logs/bt_cache_kr/<코드>.json.gz(네이버 수정주가)
결과: logs/analysis/link/<날짜>/results.json · summary.md (저장소 제외 — 분석 결과 숫자는 공개 저장소에 올리지 않음)
실행: .venv/bin/python scripts/analyze_us_kr_link.py   (루트에서)
"""
import gzip
import json
import math
import os
import sys
import time
from datetime import datetime, timezone, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
KST = timezone(timedelta(hours=9))
TRAIN = ('2023-01-01', '2024-12-31')
TEST = ('2025-01-01', '2099-12-31')
FETCH_DIR = os.path.join(ROOT, 'logs', 'bt_cache_link')

DRIVERS = ['NVDA', 'MU', 'AMD', 'AVGO', 'TSM', 'QCOM', 'AMAT', 'LRCX', 'AAPL', 'MSFT', 'AMZN', 'GOOGL', 'META', 'TSLA', 'LLY', 'ORCL', 'NFLX',
           'SOXX', 'XLK', 'XLI', 'XLV', 'XLF', 'XLY', 'XLP', 'XLE', 'XLU', 'XLRE', 'XLC', 'XLB', 'COIN', 'MSTR', 'BTC-USD', 'ETH-USD']
CRYPTO = {'BTC-USD', 'ETH-USD'}
ETFS = {'SOXX', 'XLK', 'XLI', 'XLV', 'XLF', 'XLY', 'XLP', 'XLE', 'XLU', 'XLRE', 'XLC', 'XLB'}
# 리포트에 들어가 있던 짝(12-07) — 따로 표로 보여 줌
CURRENT = {'NVDA': ['SK하이닉스', '삼성전자', '한미반도체', '이수페타시스'], 'TSLA': ['LG에너지솔루션', '삼성SDI', '에코프로비엠', '포스코퓨처엠'],
           'AAPL': ['LG이노텍', '삼성전기'], 'MSFT': ['SK하이닉스', '삼성전자', 'LS ELECTRIC', 'HD현대일렉트릭'],
           'AMZN': ['SK하이닉스', '삼성전자', 'LS ELECTRIC', 'HD현대일렉트릭'], 'GOOGL': ['SK하이닉스', '삼성전자', 'NAVER', '카카오'],
           'META': ['SK하이닉스', '삼성전자', 'NAVER', '카카오'], 'BTC-USD': ['우리기술투자', '한화투자증권', '위메이드'],
           'MU': ['SK하이닉스', '삼성전자'], 'LLY': ['한미약품', '펩트론', '삼성바이오로직스'],
           'XLK': ['삼성전자', 'SK하이닉스', '한미반도체', '이수페타시스'], 'XLE': ['S-Oil', 'SK이노베이션', '한화솔루션'],
           'XLF': ['KB금융', '신한지주', '미래에셋증권', '삼성생명'], 'XLV': ['삼성바이오로직스', '셀트리온', '한미약품', '유한양행', '알테오젠'],
           'XLU': ['한국전력', 'LS ELECTRIC', 'HD현대일렉트릭', '효성중공업'], 'XLRE': ['삼성물산', '현대건설'], 'XLC': ['SK텔레콤', 'KT'],
           'XLP': ['이마트', '아모레퍼시픽'], 'XLB': ['POSCO홀딩스', '고려아연', 'LG화학', '포스코퓨처엠'],
           'XLI': ['LG에너지솔루션', '삼성SDI', '현대차', 'HD현대중공업', '한화에어로스페이스', '두산에너빌리티'], 'XLY': ['현대차', '기아', '이마트', '아모레퍼시픽']}


def load_us(t):
    p = os.path.join(ROOT, 'logs', 'bt_cache', f'{t}_5y.json')
    if os.path.exists(p):
        return {datetime.fromtimestamp(r['time'], timezone.utc).strftime('%Y-%m-%d'): r['close'] for r in json.load(open(p)) if r.get('close')}
    os.makedirs(FETCH_DIR, exist_ok=True)
    c = os.path.join(FETCH_DIR, f'{t}.json')
    if not os.path.exists(c):
        import data_fetcher as dfm
        rows = dfm.fetch_ohlcv(t, interval='1d', years=4)
        time.sleep(1.5)
        if not rows:
            return {}
        json.dump(rows, open(c, 'w'))
    return {r['time']: r['close'] for r in json.load(open(c)) if r.get('close')}


def load_kr(code):
    p = os.path.join(ROOT, 'logs', 'bt_cache_kr', f'{code}.json.gz')
    if not os.path.exists(p):
        return {}
    return {r['t']: (r['o'], r['c']) for r in json.load(gzip.open(p)) if r.get('c') and r.get('o')}


def daily_ret(px):
    ks = sorted(px)
    return {ks[i]: px[ks[i]] / px[ks[i - 1]] - 1 for i in range(1, len(ks)) if px[ks[i - 1]]}


def to_kr_days(ret, kr_days, lag=False):
    """미국(또는 크립토) 날짜별 등락 → 국내 거래일 t별 누적 등락 (직전 국내 거래일 ≤ d < t, lag면 한 칸 더 앞)"""
    ds = sorted(ret)
    out, j = {}, 0
    for i in range(1, len(kr_days)):
        lo, hi = kr_days[i - 1], kr_days[i]
        if lag:
            lo = (datetime.strptime(lo, '%Y-%m-%d') - timedelta(days=1)).strftime('%Y-%m-%d')
            hi = (datetime.strptime(hi, '%Y-%m-%d') - timedelta(days=1)).strftime('%Y-%m-%d')
        while j < len(ds) and ds[j] < lo:
            j += 1
        k, acc, n = j, 1.0, 0
        while k < len(ds) and ds[k] < hi:
            acc *= 1 + ret[ds[k]]; n += 1; k += 1
        if n:
            out[hi if not lag else kr_days[i]] = acc - 1
    return out


def kr_excess(kr, idx):
    ks = sorted(kr)
    out = {}
    for i in range(1, len(ks)):
        t, p = ks[i], ks[i - 1]
        if t not in idx or p not in idx:
            continue
        (o, c), pc = kr[t], kr[p][1]
        (mo, mc), mpc = idx[t], idx[p][1]
        if pc and mpc:
            out[t] = (o / pc - 1 - (mo / mpc - 1), c / pc - 1 - (mc / mpc - 1))
    return out


def corr(a, b):
    n = len(a)
    if n < 30:
        return None
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a); vb = sum((y - mb) ** 2 for y in b)
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb) if va and vb else None


def stats(u, ex, lo, hi, thr=0.03):
    days = [t for t in u if lo <= t <= hi and t in ex]
    xs = [u[t] for t in days]; gaps = [ex[t][0] for t in days]; closes = [ex[t][1] for t in days]
    big = [(u[t], ex[t][0], ex[t][1]) for t in days if abs(u[t]) >= thr]
    hit = sum(1 for x, g, c in big if (x > 0) == (c > 0)) / len(big) if big else None
    hit_gap = sum(1 for x, g, c in big if (x > 0) == (g > 0)) / len(big) if big else None
    avg = lambda v: round(sum(v) / len(v) * 100, 2) if v else None
    r = lambda v: round(v, 3) if v is not None else None
    return {'n': len(days), 'corr_gap': r(corr(xs, gaps)), 'corr_close': r(corr(xs, closes)), 'big': len(big),
            'hit_close': round(hit * 100) if hit is not None else None, 'hit_gap': round(hit_gap * 100) if hit_gap is not None else None,
            'up_avg_close': avg([c for x, g, c in big if x > 0]), 'dn_avg_close': avg([c for x, g, c in big if x < 0])}


def grade(s):
    c, h = s.get('corr_gap'), s.get('hit_gap')
    if c is None or h is None or s.get('big', 0) < 15:
        return '판정 불가(표본 적음)'
    if c >= 0.35 and h >= 65:
        return '강함'
    if c >= 0.2 and h >= 58:
        return '보통'
    if c >= 0.1:
        return '약함'
    return '없음'


def main():
    krs = json.load(open(os.path.join(ROOT, 'data', 'kr_stocks.json'), encoding='utf-8'))
    byname = {s['name']: s for s in krs}
    idx = {'KOSPI': load_kr('IDX_KOSPI'), 'KOSDAQ': load_kr('IDX_KOSDAQ')}
    kr_days = sorted(idx['KOSPI'])
    qqq = daily_ret(load_us('QQQ'))
    pool = [s for s in krs if s.get('market') in ('KOSPI', 'KOSDAQ') and (s.get('market_cap') or 0) >= 3000e8
            and not (s.get('kind') in ('etf', 'etn')) and not s['name'].endswith(('우', '우B'))]
    ex_cache = {}

    def ex_of(s):
        if s['code'] not in ex_cache:
            ex_cache[s['code']] = kr_excess(load_kr(s['code']), idx[s['market']])
        return ex_cache[s['code']]

    print(f'국내 후보 {len(pool)}종목 · 미국 {len(DRIVERS)}개', flush=True)
    out = {'made_at': datetime.now(KST).isoformat(timespec='minutes'), 'train': TRAIN, 'test': TEST, 'drivers': {}}
    for t in DRIVERS:
        r = daily_ret(load_us(t))
        if not r:
            print('  자료 없음', t); continue
        if t not in CRYPTO:
            r = {d: v - qqq[d] for d, v in r.items() if d in qqq} if t != 'QQQ' else r
        thr = 0.015 if t in ETFS else 0.03
        variants = {'same': to_kr_days(r, kr_days)}
        if t in CRYPTO:
            variants['lag'] = to_kr_days(r, kr_days, lag=True)
        D = {'current': [], 'discovered': []}
        for vname, u in variants.items():
            for nm in CURRENT.get(t, []):
                s = byname.get(nm)
                if not s:
                    continue
                ex = ex_of(s)
                row = {'name': nm, 'code': s['code'], 'variant': vname, 'train': stats(u, ex, *TRAIN, thr), 'test': stats(u, ex, *TEST, thr)}
                row['grade'] = grade(row['test'])
                D['current'].append(row)
            if vname != 'same' and t in CRYPTO:
                continue
            cand = []
            for s in pool:
                ex = ex_of(s)
                st = stats(u, ex, *TRAIN, thr)
                if st['corr_gap'] is not None and st['n'] >= 300:
                    cand.append((st['corr_gap'], s, st))
            cand.sort(key=lambda x: -x[0])
            for c0, s, st in cand[:10]:
                te = stats(u, ex_of(s), *TEST, thr)
                D['discovered'].append({'name': s['name'], 'code': s['code'], 'sector': s.get('sector'), 'train': st, 'test': te, 'grade': grade(te)})
        out['drivers'][t] = D
        print(f"  {t}: 지금 짝 {len(D['current'])} · 찾은 짝 상위 {[(x['name'], x['test']['corr_gap']) for x in D['discovered'][:3]]}", flush=True)
    od = os.path.join(ROOT, 'logs', 'analysis', 'link', datetime.now(KST).strftime('%Y-%m-%d'))
    os.makedirs(od, exist_ok=True)
    json.dump(out, open(os.path.join(od, 'results.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    L = [f"# 미국 → 국내 다음 날 연동 (만든 때 {out['made_at']}) — 판정은 확인 구간({TEST[0]}~) 값\n",
         '기준: 강함 = 시가 상관 ≥0.35·큰 날 시가 같은 방향 ≥65% / 보통 = ≥0.2·≥58% / 약함 = ≥0.1 / 없음\n',
         '| 미국 | 국내 | 방식 | 찾기 상관 | 확인 상관(시가) | 확인 상관(종가) | 큰 날 | 시가 같은 방향 | 종가 같은 방향 | 판정 |', '|---|---|---|---|---|---|---|---|---|---|']
    for t, D in out['drivers'].items():
        for x in D['current']:
            a, b = x['train'], x['test']
            L.append(f"| {t} | {x['name']} | 지금 짝{'·한 칸 늦춤' if x['variant'] == 'lag' else ''} | {a['corr_gap']} | {b['corr_gap']} | {b['corr_close']} | {b['big']} | {b['hit_gap']} | {b['hit_close']} | {x['grade']} |")
    L += ['\n## 데이터로 찾은 짝 (찾기 구간 상위 10 → 확인 구간)\n', '| 미국 | 국내 | 업종 | 찾기 상관 | 확인 상관(시가) | 큰 날 | 시가 같은 방향 | 판정 |', '|---|---|---|---|---|---|---|---|']
    for t, D in out['drivers'].items():
        for x in D['discovered']:
            L.append(f"| {t} | {x['name']} | {x['sector']} | {x['train']['corr_gap']} | {x['test']['corr_gap']} | {x['test']['big']} | {x['test']['hit_gap']} | {x['grade']} |")
    open(os.path.join(od, 'summary.md'), 'w', encoding='utf-8').write('\n'.join(L) + '\n')
    print('저장', od)


if __name__ == '__main__':
    main()
