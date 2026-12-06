"""
fetch_kr_daily_naver.py -- 신호 시험용 국내 일봉(네이버 수정주가) 받기 (12-06)

왜: 야후 국내 일봉에 분할·병합이 반영 안 된 봉이 섞여 있음(분석 담당 12-06 발견, 394종목 중 29종목).
    네이버 일봉 API는 수정주가라 같은 종목도 튀는 봉이 없다.
대상: data/kr_stocks.json 보통주 전부(ETF·ETN·우선주·스팩 제외, 약 2,600) + 코스피·코스닥 지수
기간: 2020-06-01 ~ 오늘 (약 6.5년, 448·600일선 준비 기간 포함)
요청: 1개씩 1초 간격, 429면 30초 쉬고 다시(3번 연속이면 멈춤). 평일 08:00~16:00에는 시작 안 함(장중 서버와 겹침 방지)
저장: logs/bt_cache_kr/<코드>.json.gz (gitignore). 이미 있는 파일은 건너뜀 → 끊겨도 이어받기
실행: .venv/bin/python scripts/fetch_kr_daily_naver.py
"""
import gzip, json, os, re, sys, time
from datetime import datetime, timedelta, timezone

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'logs', 'bt_cache_kr')
KST = timezone(timedelta(hours=9))
START = '20200601'
HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)', 'Referer': 'https://m.stock.naver.com/'}
_PREF_RE = re.compile(r"우[A-Z]?$|우\(전환\)$")


def universe():
    rows = json.load(open(os.path.join(ROOT, 'data', 'kr_stocks.json'), encoding='utf-8'))
    out = []
    for s in rows:
        code, name = str(s.get('code') or ''), s.get('name') or ''
        if s.get('market') not in ('KOSPI', 'KOSDAQ') or not s.get('market_cap') or s.get('sector') in (None, '', '기타'):
            continue
        if len(code) != 6 or code[-1] != '0' or _PREF_RE.search(name) or '스팩' in name:
            continue
        out.append({'code': code, 'market': s['market'], 'name': name, 'market_cap': s['market_cap']})
    return out


def get(path):
    end = datetime.now(KST).strftime('%Y%m%d')
    url = f'https://api.stock.naver.com/chart/domestic/{path}/day?startDateTime={START}0000&endDateTime={end}2359'
    for attempt in range(3):
        r = requests.get(url, headers=HEADERS, timeout=20)
        if r.status_code == 429:
            print(f'  429 — 30초 쉼 ({path})', flush=True); time.sleep(30); continue
        r.raise_for_status()
        rows = []
        for x in r.json() or []:
            c, o = x.get('closePrice'), x.get('openPrice')
            if not c or not o:                     # 거래정지 날(시가 0)은 뺀다
                continue
            rows.append({'t': f"{x['localDate'][:4]}-{x['localDate'][4:6]}-{x['localDate'][6:]}", 'o': o,
                         'h': x.get('highPrice') or c, 'l': x.get('lowPrice') or c, 'c': c,
                         'v': x.get('accumulatedTradingVolume') or 0})
        return rows
    raise RuntimeError('429 3번 연속 — 멈춤')


def save(name, rows):
    p = os.path.join(OUT, f'{name}.json.gz')
    with gzip.open(p + '.tmp', 'wt', encoding='utf-8') as f:
        json.dump(rows, f, separators=(',', ':'))
    os.replace(p + '.tmp', p)


if __name__ == '__main__':
    now = datetime.now(KST)
    if now.weekday() < 5 and 8 <= now.hour < 16:
        sys.exit('평일 08:00~16:00에는 받지 않습니다 (장중 서버와 요청이 겹침)')
    os.makedirs(OUT, exist_ok=True)
    u = universe()
    json.dump(u, open(os.path.join(OUT, 'universe.json'), 'w', encoding='utf-8'), ensure_ascii=False)
    todo = [('IDX_KOSPI', 'index/KOSPI'), ('IDX_KOSDAQ', 'index/KOSDAQ')] + [(s['code'], f"item/{s['code']}") for s in u]
    t0 = time.time(); done = skip = fail = 0
    for k, (name, path) in enumerate(todo, 1):
        if os.path.exists(os.path.join(OUT, f'{name}.json.gz')):
            skip += 1; continue
        try:
            rows = get(path)
            if rows: save(name, rows); done += 1
            else: fail += 1
        except RuntimeError as e:
            print(e); break
        except Exception as e:
            fail += 1; print(f'  실패 {name}: {e}', flush=True)
        if k % 100 == 0:
            print(f'  {k}/{len(todo)} · 받음 {done} · 있던 것 {skip} · 실패 {fail} · {time.time() - t0:.0f}초', flush=True)
        time.sleep(1.0)
    print(f'끝: 전체 {len(todo)} · 받음 {done} · 있던 것 {skip} · 실패 {fail} · {time.time() - t0:.0f}초')
