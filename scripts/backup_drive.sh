#!/usr/bin/env bash
# 개발 CT 데이터 바깥 백업 — Google Drive (12-17)
#   집 서버 데이터는 backup_home.py(감시 CT pull → offsite, scripts/ops/README.md)가 맡는다. 이 스크립트는 개발 CT 전용.
#   GitHub에 없는 것(data/의 DB·캐시, api/ 키·설정 원본, 모의투자 봇 기록)을
#   앱이 켜진 채로 안전하게 복사 → 압축 → gpg 암호화(AES256) → rclone으로 Drive에 올린다.
#
# 사용: scripts/backup_drive.sh dev [--local DIR]   (매일 03:40 stockview-backup.timer, /etc에만 있음)
#   --local DIR : 올리지 않고 DIR에 암호화 파일만 만든다(시험용)
# 필요: api/rclone.conf (remote 이름 gdrive, scope drive.file), api/backup-pass.txt (암호 — 잃으면 복원 불가)
# 보관: gdrive:StockView-backup/dev/ — daily/ 15일, monthly/(매달 1일) 185일
# 복원: gpg -d stockview-<이름>-<날짜>.tgz.gpg | tar xz   (암호 = api/backup-pass.txt 내용)
set -euo pipefail

NAME="${1:-}"
[[ "$NAME" == "dev" ]] || { echo "사용: $0 dev [--local DIR]  (집 서버는 backup_home.py)" >&2; exit 2; }
LOCAL_OUT=""
[[ "${2:-}" == "--local" ]] && LOCAL_OUT="${3:?--local 뒤에 폴더}"

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CONF="$ROOT/api/rclone.conf"
PASS="$ROOT/api/backup-pass.txt"
REMOTE="gdrive:StockView-backup/$NAME"
STATUS="$ROOT/logs/backup_drive.status"
TS="$(date +%Y%m%d)"
PY="$ROOT/.venv/bin/python"; [[ -x "$PY" ]] || PY=python3

[[ -s "$PASS" ]] || { echo "암호 파일 없음: api/backup-pass.txt" >&2; exit 1; }
[[ -n "$LOCAL_OUT" || -s "$CONF" ]] || { echo "rclone 설정 없음: api/rclone.conf" >&2; exit 1; }

WORK="$(mktemp -d)"; chmod 700 "$WORK"
trap 'rm -rf "$WORK"' EXIT
B="$WORK/b"; mkdir -p "$B"
cd "$ROOT"

# 1) SQLite — 앱이 쓰는 중이어도 일관된 사본(sqlite backup API)
find data -name '*.sqlite' -type f | while read -r db; do
  mkdir -p "$B/$(dirname "$db")"
  "$PY" - "$db" "$B/$db" <<'EOF'
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=30)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst); dst.close(); src.close()
EOF
done

# 2) 나머지 data/ (JSON 캐시 등), api/
tar cf - --exclude='*.sqlite' --exclude='*.sqlite-wal' --exclude='*.sqlite-shm' data api | tar xf - -C "$B"

# 3) 개발 CT: 모의투자 봇 기록 (미국 일봉은 KIS에서 다시 받을 수 있어 제외)
if [[ "$NAME" == "dev" ]]; then
  for d in logs/paperlab logs/paperlab_us; do
    [[ -d "$d" ]] && tar cf - --exclude="$d/bars" --exclude="$d/shots" "$d" | tar xf - -C "$B"
  done
fi

# 4) 압축 + 암호화
OUT="$WORK/stockview-$NAME-$TS.tgz.gpg"
tar czf - -C "$B" . | gpg --batch --yes --quiet --pinentry-mode loopback \
  --passphrase-file "$PASS" --symmetric --cipher-algo AES256 -o "$OUT"
SIZE="$(du -k "$OUT" | cut -f1)"

if [[ -n "$LOCAL_OUT" ]]; then
  mkdir -p "$LOCAL_OUT"; cp "$OUT" "$LOCAL_OUT/"
  echo "만듦(올리지 않음): $LOCAL_OUT/$(basename "$OUT") ${SIZE}KB"
  exit 0
fi

# 5) 올리기 + 오래된 것 정리
RC="rclone --config $CONF --retries 3"
$RC copy "$OUT" "$REMOTE/daily/"
[[ "$(date +%d)" == "01" ]] && $RC copy "$OUT" "$REMOTE/monthly/"
# 폴더가 아직 없으면(첫 달 monthly) 지울 것도 없음 — 재시도 없이 조용히 넘어감
rclone --config "$CONF" -q --retries 1 --low-level-retries 1 delete "$REMOTE/daily/" --min-age 15d 2>/dev/null || true
rclone --config "$CONF" -q --retries 1 --low-level-retries 1 delete "$REMOTE/monthly/" --min-age 185d 2>/dev/null || true

# 6) 상태 기록 — 불러오기 상태 보고(session_snapshot.sh)가 읽음
mkdir -p "$(dirname "$STATUS")"
LINE="$(date '+%m-%d %H:%M') $NAME 올림 ${SIZE}KB"
echo "$LINE" > "$STATUS"
echo "$LINE"
