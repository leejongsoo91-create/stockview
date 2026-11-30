"""개발 CT에서 집 서버 보기 (읽기 전용, 11-30) — 반영 전용 열쇠(ssh sv-home)로 되는 status·logs만 쓴다.

사용 (루트에서):
  python3 scripts/home_view.py errors   # 최근 2,000줄에서 오류·경고만, 같은 오류는 한 줄로 묶음 (30초마다)
  python3 scripts/home_view.py logs     # 최근 기록 (30초마다)
  python3 scripts/home_view.py status   # 서비스 상태 (60초마다)
작업 PC(Tailscale 있음)는 server_watch.sh home · home_logs.sh를 쓴다. Ctrl+C로 종료.
"""
import re
import subprocess
import sys
import time

BAD = re.compile(r"\[(ERROR|CRITICAL|WARNING)\]|Traceback|[A-Za-z]+(Error|Exception):|EGW\d+|실패|오류|\" 50\d ")
FINE = re.compile(r"실패 0\b")
NOISE = re.compile(r"GET /|socket\.io|Running job|executed successfully|indices_update")


def home(*cmd: str) -> tuple[list[str], str]:
    try:
        r = subprocess.run(["ssh", "-n", "-o", "ConnectTimeout=8", "sv-home", *cmd], capture_output=True, timeout=40)
    except Exception as e:
        return [], str(e)
    return r.stdout.decode("utf-8", "replace").splitlines(), r.stderr.decode("utf-8", "replace").strip()


def grouped(lines: list[str]) -> list[tuple[int, str, str]]:
    """[(횟수, 마지막 시각, 내용)] 최근 것부터 — 숫자만 다른 줄은 같은 오류로 본다."""
    g: dict[str, tuple[int, str, str]] = {}
    for l in lines:
        if not BAD.search(l) or FINE.search(l):
            continue
        msg = re.sub(r"^[\d-]+ [\d:,]+ ", "", re.sub(r"^.*?\]: ", "", l))
        k = re.sub(r"\d+", "#", msg)
        g[k] = (g.pop(k, (0,))[0] + 1, l[7:15], msg)
    return list(reversed(g.values()))


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in ("errors", "logs", "status"):
        print(__doc__)
        return 1
    wait = 60 if mode == "status" else 30
    title = {"errors": "📋 집서버 오류", "logs": "📜 집서버 로그", "status": "📊 집서버감시"}[mode]
    while True:
        lines, err = home("status") if mode == "status" else home("logs", "2000" if mode == "errors" else "200")
        out = [f"{title} · {time.strftime('%T')} 확인 · {wait}초마다"]
        if not lines:
            out.append(f"❌ 집 서버에서 못 받음: {err[:200]}")
        elif mode == "errors":
            out[0] += f" · 범위 {lines[0][:15]} 부터 (최근 {len(lines)}줄)"
            out += ["", *(f"마지막 {t}  {n:>4}번  {m[:300]}" for n, t, m in grouped(lines))]
            if len(out) == 2:
                out.append("✅ 오류 없음")
        elif mode == "logs":
            out += [l for l in lines if not NOISE.search(l)][-30:]
        else:
            out += lines
        print("\033[2J\033[3J\033[H" + "\n".join(out), flush=True)
        time.sleep(wait)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
