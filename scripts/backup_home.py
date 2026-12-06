"""집 서버 데이터 매일 백업 (11-29) — 모든 작업 데이터를 집 서버에 모으기 전에 안전장치부터.

  make     집 서버(root, 매일 05:20 타이머): data/ 파일을 한 묶음(tar.gz)으로. sqlite는 쓰는 중에도 안전하게 복사(백업 API).
           /var/backups/stockview/에 최근 3개만 둔다. 묶음 안 MANIFEST.json에 만든 시각·파일·크기.
  send     집 서버: 가장 최근 묶음을 표준 출력으로 — 감시 CT 전용 SSH 키의 강제 명령(이 명령밖에 못 씀).
  pull     감시 CT(root, 매일 05:40 타이머): SSH로 받아 → 검사(verify) → /var/lib/sv-backup/에 날짜 이름으로, 14일 지난 것 삭제.
           --telegram이면 실패할 때 텔레그램(/etc/sv-check/env의 봇 — 자동 점검과 같은 봇).
  offsite  감시 CT(root, pull 뒤 06:10 타이머): 검사 통과한 오늘 묶음을 rclone으로 집 밖(구글 드라이브, rclone crypt로 암호화)에 올림 (12-06)
           → 올라갔는지 목록으로 확인 → SV_OFFSITE_KEEP일(기본 30) 지난 것 삭제 → 점검 기록(mode offsite) + 실패하면 텔레그램.
  verify   묶음 하나를 임시 폴더에 풀어 sqlite 무결성(integrity_check)·표별 줄 수, json 읽기, MANIFEST 시각 확인 = 되살리기 시험.

API 키(api/)는 넣지 않는다 — 작업 PC에 원본이 있고, 키를 여러 곳에 흩어 두지 않기 위해.
로그인 페이지(Authelia) /etc/authelia·/var/lib/authelia는 넣는다(11-29) — 비밀값이 들어 있어 묶음은 640·감시 CT 폴더는 700.
외부 패키지 없이 python3 표준 라이브러리만 (감시 CT에는 .venv가 없음).

사용:
  sudo python3 scripts/backup_home.py make                       # 집 서버
  python3 scripts/backup_home.py verify /var/lib/sv-backup/stockview-20261129.tar.gz
  python3 /opt/sv-backup/backup_home.py pull --telegram         # 감시 CT 타이머
환경 변수 (감시 CT: /etc/sv-backup/env, 권한 600 — 주소를 저장소에 쓰지 않는다):
  SV_BACKUP_SSH   집 서버 백업 계정 (예: svbackup@<집 서버 IP>)     SV_BACKUP_KEY  SSH 키 (기본 /etc/sv-backup/id_ed25519)
  SV_CHECK_LOG    점검 기록 (기본 /var/lib/sv-check/results.jsonl — 결과를 한 줄 덧붙임, 12-02)
  SV_BACKUP_DIR   받은 묶음 위치 (기본 /var/lib/sv-backup)          SV_BACKUP_KEEP 보관 일수 (기본 14)
  SV_OFFSITE_REMOTE  rclone 보관처 (예: gcrypt:stockview — 암호화 remote. 없으면 offsite는 실패로 기록)
  SV_OFFSITE_KEEP    집 밖 보관 일수 (기본 30)                         SV_RCLONE_CONFIG rclone 설정 (기본 /etc/sv-backup/rclone.conf)
"""
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
DATA = Path(os.environ.get("SV_DATA") or "/home/stockview/stockview/data")
OUT = Path(os.environ.get("SV_BACKUP_OUT") or "/var/backups/stockview")
# data/ 말고도 함께 묶을 폴더 — 로그인 페이지(Authelia) 설정·아이디·로그인 기록 (11-29, 결정 011). 없으면 건너뜀
EXTRA = [Path(x) for x in (os.environ.get("SV_BACKUP_EXTRA") or "/etc/authelia:/var/lib/authelia").split(":") if x]
# data/ 안 하위 폴더 중 같이 묶을 것(안쪽 폴더까지 전부) — 12-06 daily_reports(리포트·작업 원본 raw/)·analysis_archive(분석 결과) 추가.
# 조건검색 원자료(12-06: 검색마다 결과·장 마감 뒤 1분봉 원본, 다시 받을 수 없음). 다른 하위 폴더는 제외
SUBDIRS = ("cond_scans", "cond_bars", "daily_reports", "analysis_archive")
LOCAL_KEEP = 3
MAX_AGE_H = 26          # 받은 묶음이 이보다 오래 전에 만들어졌으면 집 서버 make가 멈춘 것


def _sqlite_copy(src: Path, dst: Path):
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30)
    d = sqlite3.connect(dst)
    with d:
        s.backup(d)
    s.close()
    d.close()


def make() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    now = datetime.now(KST)
    name = f"stockview-{now:%Y%m%d-%H%M}.tar.gz"
    files = []
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "data"
        stage.mkdir()
        srcs = [(p, p.name) for p in sorted(DATA.iterdir())]
        for sub in SUBDIRS:
            if (DATA / sub).is_dir():
                srcs += [(p, f"{sub}/{p.relative_to(DATA / sub).as_posix()}") for p in sorted((DATA / sub).rglob("*"))]
        for ex in EXTRA:
            if ex.is_dir():
                srcs += [(p, "extra" + str(p)) for p in sorted(ex.rglob("*"))]
        for p, rel in srcs:
            if not p.is_file() or p.name.endswith(("-journal", "-wal", "-shm", ".lock", ".tmp")):
                continue
            q = stage / rel
            q.parent.mkdir(parents=True, exist_ok=True)
            if p.suffix in (".sqlite", ".sqlite3"):
                _sqlite_copy(p, q)
            else:
                shutil.copy2(p, q)
            files.append({"name": rel, "size": q.stat().st_size})
        man = {"made": now.isoformat(timespec="seconds"), "ts": int(time.time()), "src": str(DATA), "files": files}
        (stage / "MANIFEST.json").write_text(json.dumps(man, ensure_ascii=False, indent=1), encoding="utf-8")
        part = OUT / (name + ".part")
        with tarfile.open(part, "w:gz") as tar:
            tar.add(stage, arcname="data")
        part.rename(OUT / name)
    os.chmod(OUT / name, 0o640)
    try:                                   # send(감시 CT 전용 계정)가 읽을 수 있게
        shutil.chown(OUT / name, group="svbackup")
    except (LookupError, PermissionError):
        pass
    old = sorted(OUT.glob("stockview-*.tar.gz"))[:-LOCAL_KEEP]
    for p in old:
        p.unlink()
    total = sum(f["size"] for f in files)
    print(f"{name}: 파일 {len(files)}개 {total / 1e6:.1f}MB → 묶음 {(OUT / name).stat().st_size / 1e6:.1f}MB")
    return 0


def send() -> int:
    arc = sorted(OUT.glob("stockview-*.tar.gz"))
    if not arc:
        print("묶음 없음", file=sys.stderr)
        return 1
    with open(arc[-1], "rb") as f:
        shutil.copyfileobj(f, sys.stdout.buffer)
    return 0


def verify(path: str, max_age_h: float | None = None) -> tuple[bool, str]:
    """묶음을 풀어 되살릴 수 있는지 본다. (ok, 설명)"""
    with tempfile.TemporaryDirectory() as tmp:
        try:
            with tarfile.open(path, "r:gz") as tar:
                tar.extractall(tmp, filter="data")
        except Exception as e:
            return False, f"풀기 실패: {e}"
        d = Path(tmp) / "data"
        try:
            man = json.loads((d / "MANIFEST.json").read_text(encoding="utf-8"))
        except Exception as e:
            return False, f"MANIFEST 없음: {e}"
        bad, notes = [], []
        for f in man.get("files", []):
            p = d / f["name"]
            if not p.is_file():
                bad.append(f"{f['name']} 없음")
                continue
            if p.suffix in (".sqlite", ".sqlite3"):
                try:
                    con = sqlite3.connect(p)
                    ok = con.execute("PRAGMA integrity_check").fetchone()[0]
                    tabs = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
                    rows = sum(con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tabs)
                    con.close()
                    if ok != "ok":
                        bad.append(f"{f['name']} 무결성 {ok}")
                    notes.append(f"{f['name']} 표 {len(tabs)}·{rows:,}줄")
                except Exception as e:
                    bad.append(f"{f['name']} 열기 실패 {e}")
            elif p.suffix == ".json" or p.name.endswith((".json.gz", ".jsonl.gz")):
                try:
                    raw = p.read_bytes()
                    if p.name.endswith(".gz"):
                        import gzip
                        raw = gzip.decompress(raw)       # 여러 번 덧붙인 gzip(jsonl.gz)도 한 번에 풀림
                    if p.name.endswith(".jsonl.gz"):
                        for line in raw.splitlines():
                            if line.strip():
                                json.loads(line)
                    else:
                        json.loads(raw)
                except Exception as e:
                    bad.append(f"{f['name']} json 읽기 실패 {e}")
        for sub in SUBDIRS:
            n = sum(1 for f in man.get("files", []) if f["name"].startswith(sub + "/"))
            if n:
                notes.append(f"{sub}/ {n}개")
        age_h = (time.time() - man.get("ts", 0)) / 3600
        if max_age_h is not None and age_h > max_age_h:
            bad.append(f"묶음이 {age_h:.0f}시간 전 것 — 집 서버 make가 멈췄을 수 있음")
        head = f"{man.get('made')} 파일 {len(man.get('files', []))}개"
        return (not bad), head + (" ❌ " + " / ".join(bad) if bad else "") + " | " + ", ".join(notes)


def telegram(text: str):
    env = {}
    try:
        for line in Path("/etc/sv-check/env").read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"')
    except OSError:
        pass
    tok, chat = env.get("TELEGRAM_BOT_TOKEN"), env.get("TELEGRAM_CHAT_ID")
    if not tok or not chat:
        return
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data, timeout=15).read()
    except Exception as e:
        print(f"텔레그램 실패: {e}", file=sys.stderr)


def record(ok: bool, msg: str, mode: str = "backup", label: str = "데이터 백업", head: str = "받기·검사 정상 — "):
    """결과를 자동 점검 기록에 한 줄 — 개발 서버 '불러오기'가 보고, 기록이 끊기면 감시 CT가 멈춘 것을 안다 (12-02).
    파일을 새로 만들지 않는다 — sv-check 서비스(DynamicUser) 소유라 root가 만들면 점검이 못 쓴다."""
    p = Path(os.environ.get("SV_CHECK_LOG") or "/var/lib/sv-check/results.jsonl")
    msg = " ".join(msg.split())      # 줄바꿈이 있으면 보고 표가 깨짐
    rec = {"ts": datetime.now(KST).isoformat(timespec="seconds"), "mode": mode, "status": "ok" if ok else "fail",
           "summary": (head if ok else "") + msg[:300], "items": [{"name": label, "ok": ok, "detail": msg[:300]}]}
    try:
        if not p.is_file():
            raise FileNotFoundError(p)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"점검 기록에 못 남김: {e}", file=sys.stderr)


def pull(tg: bool) -> int:
    dest = Path(os.environ.get("SV_BACKUP_DIR") or "/var/lib/sv-backup")
    keep = int(os.environ.get("SV_BACKUP_KEEP") or 14)
    target = os.environ.get("SV_BACKUP_SSH")
    key = os.environ.get("SV_BACKUP_KEY") or "/etc/sv-backup/id_ed25519"
    dest.mkdir(parents=True, exist_ok=True)
    name = f"stockview-{datetime.now(KST):%Y%m%d}.tar.gz"
    part = dest / (name + ".part")
    msg, ok = "", False
    try:
        if not target:
            raise RuntimeError("SV_BACKUP_SSH 없음 (/etc/sv-backup/env)")
        with open(part, "wb") as f:
            r = subprocess.run(["ssh", "-i", key, "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", target],
                               stdout=f, stderr=subprocess.PIPE, timeout=600)
        if r.returncode != 0:
            raise RuntimeError(f"ssh 실패({r.returncode}): {r.stderr.decode(errors='replace')[:200]}")
        ok, msg = verify(str(part), MAX_AGE_H)
        if ok:
            part.rename(dest / name)
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
    finally:
        if part.exists():
            part.unlink()
    cut = time.time() - keep * 86400
    for p in dest.glob("stockview-*.tar.gz"):
        if p.stat().st_mtime < cut:
            p.unlink()
    n = len(list(dest.glob("stockview-*.tar.gz")))
    line = f"{'✅' if ok else '❌'} [StockView 백업] {datetime.now(KST):%m-%d %H:%M} {msg} (보관 {n}개)"
    print(line)
    with open(dest / "pull.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")
    record(ok, msg)
    if tg and not ok:
        telegram(line)
    return 0 if ok else 1


def _rclone(args: list, timeout: int = 900) -> subprocess.CompletedProcess:
    cfg = os.environ.get("SV_RCLONE_CONFIG") or "/etc/sv-backup/rclone.conf"
    return subprocess.run(["rclone", "--config", cfg, *args], capture_output=True, text=True, timeout=timeout)


def offsite(tg: bool) -> int:
    """검사 통과한 오늘 묶음을 집 밖으로 (12-06 사용자 "구글 드라이브 먼저"). 같은 PC 안의 원본·감시 CT 사본이 같이 사라지는 경우 대비."""
    dest = Path(os.environ.get("SV_BACKUP_DIR") or "/var/lib/sv-backup")
    remote = (os.environ.get("SV_OFFSITE_REMOTE") or "").rstrip("/")
    keep = int(os.environ.get("SV_OFFSITE_KEEP") or 30)
    ok, msg = False, ""
    try:
        if not remote:
            raise RuntimeError("SV_OFFSITE_REMOTE 없음 (/etc/sv-backup/env)")
        arcs = sorted(dest.glob("stockview-*.tar.gz"))
        if not arcs:
            raise RuntimeError("감시 CT에 받은 묶음이 없음 — pull이 먼저 성공해야 함")
        arc = arcs[-1]
        age_h = (time.time() - arc.stat().st_mtime) / 3600
        if age_h > MAX_AGE_H:
            raise RuntimeError(f"가장 최근 묶음이 {age_h:.0f}시간 전 것({arc.name}) — 오늘 pull이 실패했을 수 있음")
        r = _rclone(["copyto", str(arc), f"{remote}/{arc.name}"])
        if r.returncode != 0:
            raise RuntimeError(f"올리기 실패: {(r.stderr or r.stdout).strip()[-200:]}")
        r = _rclone(["lsjson", remote], timeout=120)
        if r.returncode != 0:
            raise RuntimeError(f"목록 확인 실패: {(r.stderr or r.stdout).strip()[-200:]}")
        listing = {x["Name"]: x for x in json.loads(r.stdout or "[]")}
        if arc.name not in listing:
            raise RuntimeError("올렸는데 목록에 없음")
        r = _rclone(["delete", remote, "--min-age", f"{keep}d", "--include", "stockview-*.tar.gz"], timeout=300)
        if r.returncode != 0:
            print(f"오래된 것 지우기 실패(백업은 됨): {r.stderr.strip()[-200:]}", file=sys.stderr)
        n = sum(1 for k in listing if k.startswith("stockview-"))
        ok, msg = True, f"{arc.name} {arc.stat().st_size / 1e6:.1f}MB 올림 · 집 밖 보관 {n}개 (최근 {keep}일)"
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
    line = f"{'✅' if ok else '❌'} [StockView 집 밖 백업] {datetime.now(KST):%m-%d %H:%M} {msg}"
    print(line)
    try:
        with open(dest / "offsite.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    record(ok, msg, mode="offsite", label="집 밖 백업", head="집 밖 올리기 정상 — ")
    if tg and not ok:
        telegram(line)
    return 0 if ok else 1


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "make":
        sys.exit(make())
    if cmd == "send":
        sys.exit(send())
    if cmd == "pull":
        sys.exit(pull("--telegram" in sys.argv))
    if cmd == "offsite":
        sys.exit(offsite("--telegram" in sys.argv))
    if cmd == "verify" and len(sys.argv) > 2:
        good, text = verify(sys.argv[2])
        print(("✅ " if good else "❌ ") + text)
        sys.exit(0 if good else 1)
    print(__doc__)
    sys.exit(2)
