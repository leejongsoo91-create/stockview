#!/usr/bin/env python3
"""acf_decode.py — LS증권(옛 이베스트) 조건검색 파일(.ACF)을 조건 목록 JSON으로 푼다 (12-15)

사용: .venv/bin/python scripts/acf_decode.py <ACF 파일 또는 폴더> [--json | --server]
  --server: data/ls_conditions.json(조건검색기가 읽는 파일)을 새로 만든다
  - 폴더면 그 안의 *.ACF 전부. 출력은 파일마다 조합식 + 조건 줄(글자·봉 주기·조건 번호·값).
  - 조건 번호의 뜻은 condsearch.py 프리셋 주석과 logs/ls-conditions/해독표에 정리(번호만으로는 이름이 없음).

파일 구조(직접 풀어 본 것, LS 공식 문서 없음):
  맨 앞 "000000" + 조건 수(4) + 조합식(A&B|(C...)) + "!"
  조건마다 " " + 순번(2) + 조건 수(4) + 봉 주기(4: 0361 일봉 · 0001/0005/0030/0060 분봉) + 조건 번호(6)
            + 부번호(2) + 기간 칸(가변: 며칠 전·최근 N봉·N번 이상·제외) + 글자(A~Z) + "000000" + 4바이트 + 값 18개(각 16자 고정 소수)
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys
import unicodedata

_COND = re.compile(r' (\d{2})(\d{4})(\d{4})(\d{6})(\d{2})(\d+)\x00?([A-Z])000000[\s\S]{4}((?:[-\d. ]{16}){18})')
PERIOD = {"0361": "일봉", "0001": "1분봉", "0005": "5분봉", "0030": "30분봉", "0060": "60분봉"}


def _num(s: str):
    v = float(s)
    return int(v) if v == int(v) else v


def parse(path: str) -> dict:
    d = open(path, "rb").read().decode("latin-1")
    m = re.match(r"\d{6}(\d{4})([^!]*)!", d)
    expr = m.group(2) if m else ""
    conds = []
    for c in _COND.finditer(d):
        vals = [_num(c.group(8)[j * 16:(j + 1) * 16]) for j in range(18)]
        conds.append({"key": c.group(7), "period": PERIOD.get(c.group(3), c.group(3)), "code": c.group(4),
                      "sub": c.group(5), "flags": c.group(6), "vals": vals})
    name = unicodedata.normalize("NFC", os.path.basename(path))[:-4]
    return {"name": name, "expr": expr, "conds": conds}


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    src = sys.argv[1]
    files = sorted(glob.glob(os.path.join(src, "*.ACF"))) if os.path.isdir(src) else [src]
    out = [parse(p) for p in files]
    if "--server" in sys.argv:
        # 조건검색기(condsearch.py)가 읽는 파일 — 기간 칸(flags)을 숫자로 풀어 둔다
        for f in out:
            for c in f["conds"]:
                fl = c.pop("flags")
                c.update(shift=int(fl[0:4]), win=int(fl[4:8]), need=int(fl[16:20]), neg=fl[29:30] == "1")
        dst = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "ls_conditions.json")
        with open(dst, "w", encoding="utf-8") as fp:
            json.dump(out, fp, ensure_ascii=False, separators=(",", ":"))
        print(f"{dst} — 검색식 {len(out)}개, 조건 {sum(len(f['conds']) for f in out)}개")
        return
    if "--json" in sys.argv:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return
    for f in out:
        print(f"== {f['name']}  [{f['expr']}]")
        for c in f["conds"]:
            v = " ".join(str(x) for x in c["vals"])
            print(f"  {c['key']} {c['period']:5} {c['code']}-{c['sub']} {c['flags']}  {v}")


if __name__ == "__main__":
    main()
