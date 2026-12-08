"""
push_daily_report.py -- 검사 끝난 데일리 리포트를 서버에 올린다 (12-06)

흐름: 개발 서버에서 facts.json(사실 묶음) → Gemini가 report.json·worklog.md → 검사기(verify.json)
      → 이 스크립트가 화면에 필요한 것만 묶어 POST /api/daily-report-push (관리자 전용)
묶음: 보고서 본문 + 실제로 쓴 근거만(뉴스 제목·출처·시각·링크, 숫자 값) + 지수·섹터·시장 폭 + 신뢰성 점검 + 작성 보고서
올릴 곳: api/report-push-url.txt(집 서버 주소, git 제외). --local이면 이 컴퓨터 5001.
12-07: 저녁판(id 끝 -evening) 국내 마감 근거 KF#·KS#·KM#, 미국 장 전 UP#·UE#도 이름을 붙여 보냄.
12-06: 작업 폴더의 원본(*.json·*.md — 자료 묶음·원고·작업 보고서·검사·고친 기록)도 같이 보내
      집 서버 data/daily_reports/raw/<id>/<올린 시각>/ 에 판마다 모은다(분석·정리용). --no-raw면 빼고 보냄.

실행(루트에서): .venv/bin/python scripts/push_daily_report.py logs/analysis/morning/2026-12-06 2026-12-07-morning [--local]
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KST = timezone(timedelta(hours=9))


def bundle(d: str, rid: str) -> dict:
    R = json.load(open(os.path.join(d, 'report.json'), encoding='utf-8'))
    F = json.load(open(os.path.join(d, 'facts.json'), encoding='utf-8'))
    V = json.load(open(os.path.join(d, 'verify.json'), encoding='utf-8'))
    p = os.path.join(d, 'claude_notes.json')
    notes = json.load(open(p, encoding='utf-8')) if os.path.exists(p) else {}
    p = os.path.join(d, 'report.md')
    report_md = open(p, encoding='utf-8').read() if os.path.exists(p) else ''
    p = os.path.join(d, 'worklog.md')
    worklog = open(p, encoding='utf-8').read() if os.path.exists(p) else ''

    ids = {}
    for sec in F.values():
        if isinstance(sec, list):
            for x in sec:
                if isinstance(x, dict) and isinstance(x.get('id'), str):
                    ids[x['id']] = x
    # 보고서에서 쓴 근거만 (기사 정리 칸 포함)
    used = set(V.get('used') or [])
    for st in R.get('stories', []):
        used.update(st.get('src') or [])
    for a in R.get('articles', []):
        for it in a.get('items', []):
            used.add(it.get('src'))
    sources = {}
    for k in sorted(x for x in used if x in ids):
        o = ids[k]
        if k.startswith('N'):
            sources[k] = {'t': 'news', 'title': o.get('title'), 'title_ko': (R.get('titles_ko') or {}).get(k),
                          'source': o.get('source'), 'kst': o.get('kst'), 'url': o.get('url'),
                          'summary': o.get('summary') or o.get('lead'), 'market': o.get('market')}
        elif k.startswith('I'):
            sources[k] = {'t': 'num', 'label': f"{o.get('name')} {o.get('value')} ({o.get('change_pct')}%)"}
        elif k.startswith('S'):
            sources[k] = {'t': 'num', 'label': f"{o.get('name')}({o.get('etf')}) {o.get('pct')}%"}
        elif k.startswith('M'):
            sources[k] = {'t': 'num', 'label': f"{o.get('name')} {o.get('last')}{o.get('unit') or ''} ({o.get('date')}, {o.get('src')})"}
        elif k.startswith('R'):
            sources[k] = {'t': 'doc', 'label': f"{o.get('broker')} — {o.get('title')}", 'url': o.get('pdf')}
        elif k.startswith('D'):
            sources[k] = {'t': 'doc', 'label': f"{o.get('company')} — {o.get('title')}", 'url': o.get('link')}
        # 저녁판 국내 마감 자료(12-07): 수급 KF# · 업종 KS# · 종목 KM#
        elif k.startswith('KF'):
            sources[k] = {'t': 'num', 'label': f"{o.get('market')} {o.get('date')} {o.get('kind')} 순매수(억 원) 외국인 {o.get('foreign')} · 기관 {o.get('institution')} · 개인 {o.get('individual')}"}
        elif k.startswith('KS'):
            sources[k] = {'t': 'num', 'label': f"국내 업종 {o.get('sector')} {o.get('pct')}% (시총 가중, {o.get('n')}종목)"}
        elif k.startswith('CR'):
            sources[k] = {'t': 'num', 'label': f"{o.get('name')}({o.get('ticker')}) ${o.get('price')} ({o.get('change_pct')}%" + (', 프리마켓' if o.get('session') == 'pre' else '') + ')'}
        elif k.startswith('US'):
            sources[k] = {'t': 'num', 'label': f"미국 업종 {o.get('sector')} {o.get('pct')}% (S&P500·나스닥100 {o.get('n_stocks')}종목, 시총 가중)"}
        elif k.startswith('KP'):
            sources[k] = {'t': 'num', 'label': f"{o.get('name')}({o.get('code')}) {o.get('price'):,.0f}원 ({o.get('change_pct')}%) · {o.get('basis')}"}
        elif k.startswith('KN'):
            sources[k] = {'t': 'num', 'label': f"{o.get('name')}({o.get('code')}) {o.get('change_pct')}% · {o.get('basis')}"}
        elif k.startswith('BT'):
            sources[k] = {'t': 'num', 'label': f"{o.get('name')}({o.get('ticker')}) ${o.get('price')} ({o.get('change_pct')}%" + (', 프리마켓' if o.get('session') == 'pre' else '') + ')'}
        elif k.startswith('UP'):
            sources[k] = {'t': 'num', 'label': f"{o.get('name')}({o.get('ticker')}) 프리마켓 ${o.get('price')} ({o.get('change_pct')}%, 뉴욕 {str(o.get('at_ny'))[11:16]})"}
        elif k.startswith('UE'):
            sources[k] = {'t': 'num', 'label': f"오늘 밤 실적 {o.get('name')}({o.get('ticker')}) {o.get('time')} · 예상 EPS {o.get('eps_forecast')}"}
        elif k.startswith('KM'):
            sources[k] = {'t': 'num', 'label': f"{o.get('name')} {o.get('price'):,.0f}원 ({o.get('change_pct')}%) 거래대금 {o.get('value_eok'):,}억" + (' · 20:00 애프터 반영' if o.get('session') == 'after' else '')}
    for k in used:
        if k in F and not isinstance(F[k], list):       # 번호 없는 칸(공포탐욕 등)
            sources[k] = {'t': 'num', 'label': k}
        elif k in F and k not in sources:
            sources[k] = {'t': 'num', 'label': k}
    nb = [x for x in V.get('nums_bad', []) if x[1] not in notes]
    trust = {'claims': V.get('claims'), 'no_src': len(V.get('no_src', [])), 'bad_src': len(V.get('bad_src', [])),
             'nums_bad': len(nb), 'nums_checked': [{'num': x[1], 'text': x[2], 'note': notes.get(x[1])} for x in V.get('nums_bad', [])],
             'kinds': V.get('kinds'), 'used': len(V.get('used', [])),
             'card': V.get('card'), 'repeats': V.get('repeats'), 'long_sents': (V.get('long_sents') or [])[:10],
             'used_news': sum(1 for x in V.get('used', []) if str(x).startswith('N')), 'news_total': len(F.get('news', []))}
    kind = rid.rsplit('-', 1)[1]
    return {
        'id': rid, 'date': rid[:10], 'kind': kind,
        'title': ('🌅 아침 시황' if kind == 'morning' else '🌙 국내 마감·미장 전') + f" {rid[5:7].lstrip('0')}/{rid[8:10].lstrip('0')}",
        'headline': R.get('headline'), 'made_at': datetime.now(KST).isoformat(timespec='minutes'),
        'basis': F.get('note'), 'writer': 'Gemini', 'checker': os.environ.get('DR_CHECKER', 'Claude'),
        'report': R, 'sources': sources, 'trust': trust, 'worklog': worklog, 'report_md': report_md,
        'market': {'indices': F.get('indices'), 'sectors': F.get('sector_etf_us'),
                   'breadth': F.get('breadth'), 'fear_greed': F.get('fear_greed'),
                   'us_sectors': F.get('us_sectors'),   # 12-07 미국 업종별 흐름(히트맵 업종)
                   'bigtech': F.get('bigtech'), 'crypto': F.get('crypto'),          # 12-07 빅테크 7·크립토 관련주
                   'us_premarket': F.get('us_premarket'), 'kr_flow': F.get('kr_flow'), 'kr_peers': F.get('kr_peers'),
                   'kr_news': F.get('kr_news'), 'flow': F.get('flow')},   # 12-08 국내 종목 이슈 · 수급
    }


if __name__ == '__main__':
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    b = bundle(sys.argv[1], sys.argv[2])
    if '--no-raw' not in sys.argv:
        b['raw_files'] = {n: open(os.path.join(sys.argv[1], n), encoding='utf-8').read()
                          for n in sorted(os.listdir(sys.argv[1])) if n.endswith(('.json', '.md')) and not n.startswith('.')}
    if '--local' in sys.argv:
        base = 'http://127.0.0.1:5001'
    else:
        p = os.path.join(ROOT, 'api', 'report-push-url.txt')
        if not os.path.exists(p):
            sys.exit('api/report-push-url.txt(집 서버 주소)가 없습니다')
        base = open(p).read().strip().rstrip('/')
    r = requests.post(f'{base}/api/daily-report-push', json=b, timeout=60)
    print(r.status_code, r.text[:200])
    sys.exit(0 if r.ok else 1)
