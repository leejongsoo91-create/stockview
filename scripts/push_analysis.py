"""
push_analysis.py -- 개발 서버의 분석 결과를 집 서버 한 곳에 모은다 (12-06)

왜: 백테스트·팩터 검증 결과와 보고서가 개발 서버 logs/에만 있어, 그 칸이 망가지면 몇 시간짜리 계산과 판단 과정이 사라진다.
    집 서버 data/analysis_archive/<올린 시각>/ 에 판마다 남기면 매일 백업 묶음 → 감시 CT → 집 밖(구글 드라이브)까지 같이 간다.
무엇을: 결과·보고서(글 파일)만. 과거 시세 캐시(logs/bt_cache* 등, 다시 받을 수 있음)와 코드(GitHub)는 넣지 않는다.
       파일 이름의 폴더 구분 '/'는 '__'로 바꿔 한 폴더에 둔다 (예: logs__analysis__factor_check.txt).
지난번과 내용이 같으면 올리지 않는다(logs/analysis/.last_push.json에 지문).

실행(루트에서): .venv/bin/python scripts/push_analysis.py [--local] [--force] [--dry]
"""
import glob
import hashlib
import json
import os
import sys

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATTERNS = [
    "logs/backtest_*.json", "logs/backtest_*.txt",                 # 신호·팩터 백테스트 결과
    "logs/analysis/*.json", "logs/analysis/*.md", "logs/analysis/*.txt",   # 조건검색 백테스트·팩터 검증·분석 지시서
    "docs/analysis/*.md",                                            # 사전 가설(저장소에도 있음 — 같은 판에 묶어 둠)
    "logs/analysis/morning/task-template.md", "logs/analysis/morning/tools/*.py", "logs/analysis/morning/tools/*.html",   # 데일리 리포트 작성 틀·검사 도구(저장소 밖)
]
MAX_FILE = 3_000_000
STATE = os.path.join(ROOT, "logs", "analysis", ".last_push.json")


def collect() -> dict:
    files = {}
    for pat in PATTERNS:
        for p in sorted(glob.glob(os.path.join(ROOT, pat))):
            rel = os.path.relpath(p, ROOT)
            if os.path.getsize(p) > MAX_FILE:
                print(f"  건너뜀(너무 큼) {rel}")
                continue
            try:
                files[rel.replace(os.sep, "__").replace("/", "__")] = open(p, encoding="utf-8").read()
            except UnicodeDecodeError:
                print(f"  건너뜀(글 파일 아님) {rel}")
    return files


if __name__ == "__main__":
    files = collect()
    digest = hashlib.sha256(json.dumps(files, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    total = sum(len(v.encode()) for v in files.values())
    print(f"분석 결과 {len(files)}개 {total / 1e6:.2f}MB")
    for n in files:
        print("  ", n)
    if '--dry' in sys.argv:
        sys.exit(0)
    last = {}
    if os.path.exists(STATE):
        last = json.load(open(STATE))
    local = '--local' in sys.argv
    key = 'local' if local else 'home'
    if last.get(key) == digest and '--force' not in sys.argv:
        print("지난번과 같음 — 올리지 않음 (--force로 강제)")
        sys.exit(0)
    if local:
        base = 'http://127.0.0.1:5001'
    else:
        p = os.path.join(ROOT, 'api', 'report-push-url.txt')
        if not os.path.exists(p):
            sys.exit('api/report-push-url.txt(집 서버 주소)가 없습니다')
        base = open(p).read().strip().rstrip('/')
    r = requests.post(f'{base}/api/analysis-push', json={'files': files}, timeout=60)
    print(r.status_code, r.text[:200])
    if r.ok:
        last[key] = digest
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        json.dump(last, open(STATE, 'w'))
    sys.exit(0 if r.ok else 1)
