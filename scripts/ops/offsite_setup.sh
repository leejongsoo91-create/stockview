#!/usr/bin/env bash
# 감시 CT(monitor) — 집 밖 백업(구글 드라이브, 암호화) 한 번에 설치 (12-17)
#   README "집 밖 백업" 1~9번을 한 스크립트로. root로, 사용자가 내용을 읽어 본 뒤 실행한다(Claude는 감시 CT에 설치하지 않음).
#
# 준비(노트북 WSL): 구글 허락을 받아 감시 CT로 바로 보냄 — 화면에 토큰이 찍히지 않음
#   rclone authorize "drive" "eyJzY29wZSI6ImRyaXZlLmZpbGUifQ" | ssh root@<감시 CT> 'umask 077; cat > /root/rclone-authorize.txt'
# 실행(감시 CT, root):
#   C=<커밋 해시>; curl -fsS -o /root/offsite_setup.sh https://raw.githubusercontent.com/leejongsoo91-create/stockview/$C/scripts/ops/offsite_setup.sh
#   less /root/offsite_setup.sh   # 읽어 보기
#   bash /root/offsite_setup.sh $C
# 되돌리기: systemctl disable --now sv-backup-offsite.timer ; cat /opt/sv-backup/backup_home.py.prev > /opt/sv-backup/backup_home.py
set -euo pipefail

C="${1:?커밋 해시를 주세요 (개발 CT에서 git rev-parse origin/main)}"
[[ "$(id -u)" == 0 ]] || { echo "root로 실행하세요" >&2; exit 1; }
[[ -f /opt/sv-backup/backup_home.py && -f /etc/sv-backup/env ]] || { echo "11-29 집 안 백업(pull) 설치가 없습니다 — 먼저 확인 필요" >&2; exit 1; }
CONF=/etc/sv-backup/rclone.conf
RAW="https://raw.githubusercontent.com/leejongsoo91-create/stockview/$C"
step() { echo; echo "== $*"; }

step "1) backup_home.py 최신으로 (문법 확인 뒤, 이전 것은 .prev)"
curl -fsS -o /root/backup_home.new "$RAW/scripts/backup_home.py"
python3 -I -c 'import ast;ast.parse(open("/root/backup_home.new",encoding="utf-8").read())'
[[ -f /opt/sv-backup/backup_home.py.prev ]] || cp -p /opt/sv-backup/backup_home.py /opt/sv-backup/backup_home.py.prev   # 다시 실행해도 처음 원본을 지킴
cat /root/backup_home.new > /opt/sv-backup/backup_home.py
echo "문법 OK · 바꿈"

step "2) rclone 설치"
command -v rclone >/dev/null || apt-get install -y rclone >/dev/null
rclone version 2>/dev/null | head -1 || true   # head가 먼저 닫아도(pipefail) 멈추지 않게

step "3) rclone 설정 (구글 drive.file + 암호화 crypt)"
if [[ -s "$CONF" ]]; then
  echo "이미 $CONF 가 있어 그대로 둡니다"
else
  [[ -s /root/rclone-authorize.txt ]] || { echo "/root/rclone-authorize.txt 가 없습니다 — 맨 위 '준비'를 먼저" >&2; exit 1; }
  TOKEN="$(python3 -I - <<'EOF'
import base64, json, re
t = open("/root/rclone-authorize.txt", encoding="utf-8").read()
m = re.search(r"--->\s*(.*?)\s*<---", t, re.S)
blob = (m.group(1) if m else t).strip()
try:
    d = json.loads(blob)
except Exception:
    b = blob + "=" * (-len(blob) % 4)
    d = None
    for dec in (base64.urlsafe_b64decode, base64.b64decode):
        try:
            d = json.loads(dec(b)); break
        except Exception:
            pass
if d is None:
    raise SystemExit("허락 파일 형식을 읽지 못함")
tok = d.get("token", d)
print(tok if isinstance(tok, str) else json.dumps(tok, separators=(",", ":")))
EOF
)"
  # 파이프 중간에 끊는 head는 pipefail에서 스크립트를 멈추므로 python으로 만든다
  P1="$(python3 -I -c 'import secrets,string;a=string.ascii_letters+string.digits;print("".join(secrets.choice(a) for _ in range(40)))')"
  P2="$(python3 -I -c 'import secrets,string;a=string.ascii_letters+string.digits;print("".join(secrets.choice(a) for _ in range(40)))')"
  umask 077
  cat > "$CONF" <<EOF
[gdrive]
type = drive
scope = drive.file
token = $TOKEN

[gcrypt]
type = crypt
remote = gdrive:sv-backup
filename_encryption = standard
directory_name_encryption = true
password = $(rclone obscure "$P1")
password2 = $(rclone obscure "$P2")
EOF
  chmod 600 "$CONF"
  rclone --config "$CONF" lsd gdrive: >/dev/null   # 구글 연결 확인 (실패하면 여기서 멈춤, 허락 파일은 남음)
  rm -f /root/rclone-authorize.txt
  echo "구글 연결 OK"
  echo
  echo "################################################################"
  echo "#  ⚠️ 아래 두 값을 비밀번호 관리자 등에 지금 적어 두세요."
  echo "#  잃으면 구글 드라이브의 집 밖 백업을 풀 수 없습니다."
  echo "#  (나중에 다시 보기: rclone reveal <설정 파일의 password 값>)"
  echo "#    password : $P1"
  echo "#    salt     : $P2"
  echo "################################################################"
fi

step "4) /etc/sv-backup/env"
grep -q '^SV_OFFSITE_REMOTE=' /etc/sv-backup/env || echo 'SV_OFFSITE_REMOTE=gcrypt:stockview' >> /etc/sv-backup/env
grep -q '^SV_OFFSITE_KEEP=' /etc/sv-backup/env || echo 'SV_OFFSITE_KEEP=30' >> /etc/sv-backup/env
grep -q '^SV_RCLONE_CONFIG=' /etc/sv-backup/env || echo "SV_RCLONE_CONFIG=$CONF" >> /etc/sv-backup/env
grep '^SV_OFFSITE\|^SV_RCLONE' /etc/sv-backup/env

step "5) 타이머 (매일 06:10, pull 뒤)"
cat > /etc/systemd/system/sv-backup-offsite.service <<'U'
[Unit]
Description=StockView 집 밖 백업 (구글 드라이브, 암호화)
After=network-online.target sv-backup-pull.service
[Service]
Type=oneshot
EnvironmentFile=/etc/sv-backup/env
ExecStart=/usr/bin/python3 -I /opt/sv-backup/backup_home.py offsite --telegram
U
cat > /etc/systemd/system/sv-backup-offsite.timer <<'U'
[Unit]
Description=StockView 집 밖 백업 매일 06:10
[Timer]
OnCalendar=*-*-* 06:10:00
Persistent=true
[Install]
WantedBy=timers.target
U
systemctl daemon-reload
systemctl enable --now sv-backup-offsite.timer
systemctl list-timers 'sv-backup-*' --no-pager | head -4 || true

step "6) 지금 한 번: 받기(pull) → 집 밖 올리기(offsite)"
systemctl start sv-backup-pull || echo "⚠️ pull 실패 — journalctl -u sv-backup-pull -n 20"
systemctl start sv-backup-offsite || echo "⚠️ offsite 실패 — journalctl -u sv-backup-offsite -n 20"
tail -n 2 /var/lib/sv-check/results.jsonl 2>/dev/null || echo "(점검 기록 파일 없음)"

step "7) 되살리기 시험: 드라이브에서 다시 받아 검사"
LAST="$(rclone --config "$CONF" lsf gcrypt:stockview | sort | tail -1)"
[[ -n "$LAST" ]] || { echo "❌ 드라이브에 묶음이 없음" >&2; exit 1; }
rm -rf /tmp/rt && mkdir -p /tmp/rt
rclone --config "$CONF" copy "gcrypt:stockview/$LAST" /tmp/rt/
python3 -I /opt/sv-backup/backup_home.py verify "/tmp/rt/$LAST"
rm -rf /tmp/rt
echo
echo "✅ 끝 — 드라이브의 sv-backup 폴더 안 이름은 암호화돼 알아볼 수 없는 게 정상입니다."
