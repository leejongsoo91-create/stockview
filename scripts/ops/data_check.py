"""[초안 — 집 서버에 root 소유로 설치, stockview 사용자로 실행] 데이터 상태 요약 (읽기 전용).

sqlite 무결성·표별 줄 수·최근 시각, 모의투자 평가가 같은 값으로 멈춘 구간만 출력한다.
관심종목·포트폴리오 내용, 손님 이메일, 키·토큰은 읽지도 출력하지도 않는다. 인자를 받지 않는다.
시험: SV_DATA=data python3 scripts/ops/data_check.py
"""
import os
import sqlite3
import time
from pathlib import Path

DATA = Path(os.environ.get("SV_DATA") or "/home/stockview/stockview/data")
RECENT = {("news_archive.sqlite", "news"): "ts", ("paper.sqlite", "equity"): "ts", ("paper.sqlite", "orders"): "ts", ("paper.sqlite", "fills"): "ts"}


def when(t) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(t)) if t else "-"


def stuck(con) -> list[str]:
    """평가액이 1시간 넘게 같은 값인 구간 (장중 기록만 쌓이므로 시세가 멈춘 신호)."""
    out, run = [], None
    for rid, ts, v in con.execute("SELECT round_id, ts, value FROM equity WHERE ts > ? ORDER BY ts", (time.time() - 7 * 86400,)):
        if run and run[0] == rid and run[3] == v and ts - run[2] < 1800:
            run[2] = ts
            run[4] += 1
        else:
            if run and run[2] - run[1] >= 3600:
                out.append(f"{when(run[1])}~{when(run[2])} 같은 값 {run[4]}번")
            run = [rid, ts, ts, v, 1]
    if run and run[2] - run[1] >= 3600:
        out.append(f"{when(run[1])}~{when(run[2])} 같은 값 {run[4]}번")
    return out


def main() -> int:
    bad = 0
    print(f"데이터 확인 {when(time.time())}")
    for p in sorted(DATA.glob("*.sqlite")):
        try:
            con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=10)
            ok = con.execute("PRAGMA quick_check").fetchone()[0]
            tabs = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            parts = []
            for t in tabs:
                n = con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
                col = RECENT.get((p.name, t))
                parts.append(f"{t} {n:,}" + (f"(최근 {when(con.execute(f'SELECT MAX({col}) FROM {t}').fetchone()[0])})" if col and n else ""))
            print(f"{'✅' if ok == 'ok' else '❌'} {p.name} {p.stat().st_size // 1024:,}KB · " + " · ".join(parts))
            bad += ok != "ok"
            if p.name == "paper.sqlite":
                for s in stuck(con):
                    print(f"   ⚠️ 평가 멈춤: {s}")
            con.close()
        except sqlite3.Error as e:
            print(f"❌ {p.name}: {type(e).__name__}")
            bad += 1
    for p in sorted(DATA.glob("*.json")):
        print(f"   {p.name} {p.stat().st_size // 1024:,}KB (수정 {when(p.stat().st_mtime)})")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
