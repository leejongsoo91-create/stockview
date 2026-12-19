# 서버 PC 제한 명령 (11-30 초안 → 같은 날 설치·확인)

노트북 없이 개발 CT에서 ① 감시 CT의 점검 파일 갱신 ② 집 서버 데이터 상태 확인을 할 수 있게 한다. 11-30 22:10 사용자가 노트북 관리자 열쇠로 설치했고, 두 명령이 되고 다른 명령은 거절되는 것을 확인했다.
**권한을 바꾸는 일이므로 설치는 사용자가 Proxmox 콘솔에서 직접 한다.** Claude는 설치하지 않는다.

| 명령 (개발 CT에서) | 하는 일 | 못 하는 일 |
|---|---|---|
| `ssh sv-monitor update-check` | GitHub main의 점검 파일로 바꿈 | 다른 파일·임의 코드 보내기 |
| `ssh sv-home data-check` | 집 서버 DB 무결성·줄 수·평가 멈춤 | 내용 보기, 쓰기 |

## 설치 (Proxmox 웹 화면 → CT → 콘솔, root)
### 감시 CT (monitor)
1. `C=<커밋 해시>` — 개발 CT에서 `git rev-parse origin/main`으로 확인한 값
2. `curl -fsS -o /usr/local/bin/sv-check-update https://raw.githubusercontent.com/leejongsoo91-create/stockview/$C/scripts/ops/sv-check-update`
3. 내용을 읽어 보고 `chown root:root /usr/local/bin/sv-check-update && chmod 755 /usr/local/bin/sv-check-update`
4. `cp /usr/local/bin/sv-read /usr/local/bin/sv-read.prev` 뒤 `sv-read`의 허용 명령 확인 부분에 한 갈래를 더한다.
   명령 전체가 정확히 같을 때만: `[ "$SSH_ORIGINAL_COMMAND" = "update-check" ] && exec /usr/local/bin/sv-check-update`
5. 시험: 개발 CT에서 `ssh sv-monitor update-check`, 그리고 `ssh sv-monitor "update-check; id"`가 **거절되는지**

### 집 서버 CT (stockview)
1. `install -d -o root -g root -m 755 /usr/local/lib/sv-ops`
2. `curl -fsS -o /usr/local/lib/sv-ops/data_check.py https://raw.githubusercontent.com/leejongsoo91-create/stockview/$C/scripts/ops/data_check.py` → 읽어 보고 `chmod 644`
3. `cp /usr/local/bin/sv-gate /usr/local/bin/sv-gate.prev` 뒤 `sv-gate`에 한 갈래:
   `[ "$SSH_ORIGINAL_COMMAND" = "data-check" ] && exec sudo -u stockview python3 -I /usr/local/lib/sv-ops/data_check.py`
4. 시험: 개발 CT에서 `ssh sv-home data-check`, `ssh sv-home "data-check; id"`가 거절되는지, `ssh sv-home status`가 그대로 되는지

⚠️ `sv-read`·`sv-gate`의 실제 내용은 개발 CT에서 볼 수 없어 4번·3번 줄은 **그 파일의 모양에 맞게** 넣어야 한다.
되돌리기: `.prev` 파일을 제자리로.

## 백업 결과를 점검 기록에 남기기 (12-02) — 감시 CT에 한 번 설치
`backup_home.py pull`이 결과를 `/var/lib/sv-check/results.jsonl`에 한 줄 덧붙인다. 개발 서버 '불러오기'(`server_check.py --report`)는 예정 시각에 기록이 없으면 ❌ 기록 끊김으로 알린다(감시 CT·타이머가 멈춘 것까지). `update-check`는 점검 파일만 바꾸므로 백업 도구는 사용자가 넣는다.

Proxmox 웹 화면 → CT monitor → 콘솔(root):
1. `C=<커밋 해시>` — 개발 CT에서 `git rev-parse origin/main`
2. `curl -fsS -o /root/backup_home.new https://raw.githubusercontent.com/leejongsoo91-create/stockview/$C/scripts/backup_home.py && python3 -I -c 'import ast;ast.parse(open("/root/backup_home.new",encoding="utf-8").read())' && echo 문법OK`
3. `cp -p /opt/sv-backup/backup_home.py /opt/sv-backup/backup_home.py.prev && cat /root/backup_home.new > /opt/sv-backup/backup_home.py`
4. 실제로 한 번 받기: `systemctl start sv-backup-pull; tail -n 1 /var/lib/sv-check/results.jsonl` → `"mode": "backup", "status": "ok"`가 나와야 한다. 안 나오면 `journalctl -u sv-backup-pull -n 20`에 '점검 기록에 못 남김'이 있는지 본다(서비스가 그 폴더 쓰기를 막는 경우)
5. 실패 알림이 휴대폰에 오는지(실제 백업·기록은 안 건드림): `SV_BACKUP_SSH=x@127.0.0.1 SV_BACKUP_DIR=/tmp/svtest SV_CHECK_LOG=/tmp/none python3 /opt/sv-backup/backup_home.py pull --telegram`
6. 가장 최근 실제 묶음 검사(줄 수만 나옴): `python3 /opt/sv-backup/backup_home.py verify "$(ls -t /var/lib/sv-backup/stockview-*.tar.gz | head -1)"` → 개발 CT의 `ssh sv-home data-check` 줄 수와 비교
되돌리기: `cat /opt/sv-backup/backup_home.py.prev > /opt/sv-backup/backup_home.py`

## 디스크 점검 · 조건검색 원자료 백업 (12-06)
- `server_check.py` 국내 점검(프리·마감)에 **"집 서버 디스크 여유"** 추가 — 집 서버 `/api/sys-disk`(주인 전용)로 남은 용량·조건검색 원자료 크기·하루 평균을 보고, 남은 용량이 10% 또는 10GB 아래면 ❌(텔레그램), 20% 아래면 ⚠️ 표시. 조건검색 장중 검색 기준은 2분 간격에 맞춰 150회 이상.
  → 감시 CT 반영: 푸시 뒤 개발 CT에서 `ssh sv-monitor update-check` (점검 파일만 바뀜).
- `backup_home.py`가 `data/cond_scans/`·`data/cond_bars/` 하위 폴더도 묶는다(다른 하위 폴더는 제외), `verify`는 `.jsonl.gz`도 줄마다 읽어 본다.
  집 서버 `make`는 저장소 파일을 쓰므로 반영(`ssh sv-home deploy`)만 하면 된다. 감시 CT의 `pull`·`verify` 사본은 위 "백업 결과를 점검 기록에 남기기" 2~4번과 같은 방법으로 새 커밋 파일로 바꾼다(안 바꿔도 받기는 되고, 하위 폴더 `.jsonl.gz` 검사만 빠짐).

## 집 밖 백업 — 구글 드라이브(암호화) (12-06) — 감시 CT에 한 번 설치
흐름: 집 서버 05:20 `make` → 감시 CT 05:40 `pull`(검사) → **감시 CT 06:10 `offsite`**: 검사 통과한 오늘 묶음을 rclone crypt(암호화)로 구글 드라이브에 → 목록 확인 → 30일 지난 것 삭제 → 점검 기록 `mode: offsite`, 실패하면 텔레그램.
묶음에 12-06부터 `daily_reports/`(리포트·작업 원본)·`analysis_archive/`(분석 결과)도 들어간다 — 집 서버는 반영(`ssh sv-home deploy`)만 하면 됨.
구글 권한은 **drive.file**(rclone이 만든 파일만) — 드라이브의 다른 파일은 못 본다. 구글에는 파일 이름·내용 모두 암호화돼 올라간다.
⚠️ **암호화 비밀번호 두 개(password·salt)를 잃으면 집 밖 백업을 못 푼다** — 사용자가 따로 적어 둔다(저장소·메모리에 쓰지 않음).

**12-17: 아래 1~9번을 한 번에 하는 `scripts/ops/offsite_setup.sh`** — 노트북 WSL에서 `rclone authorize "drive" "eyJzY29wZSI6ImRyaXZlLmZpbGUifQ" | ssh root@<감시 CT> 'umask 077; cat > /root/rclone-authorize.txt'`(토큰이 화면에 안 찍힘) → 감시 CT에서 스크립트를 받아 읽어 본 뒤 `bash offsite_setup.sh <커밋 해시>`. 암호 두 개는 실행 화면에 한 번만 나온다.
개발 CT 데이터(봇 기록·api/ 원본)는 개발 CT `scripts/backup_drive.sh`(매일 03:40, gpg 암호, 드라이브 `StockView-backup/dev/`)가 따로 맡는다.

손으로 할 때: Proxmox 웹 화면 → CT monitor → 콘솔(root). 1~2번은 위 "백업 결과를 점검 기록에 남기기" 2~3번과 같다(새 커밋 해시로):
1. `C=<커밋 해시>` 받고 문법 확인 → `/opt/sv-backup/backup_home.py` 바꾸기
2. `apt-get install -y rclone`
3. 구글 연결: `rclone config --config /etc/sv-backup/rclone.conf`
   - `n` → 이름 `gdrive` → 종류 `drive` → client_id·secret 빈칸 → scope `drive.file` → 나머지 기본값 → **"Use web browser to automatically authenticate?" → `n`**
   - 화면에 나온 `rclone authorize "drive" "..."` 한 줄을 **브라우저가 있는 노트북**에서 실행(Windows용 rclone.exe 내려받기, 설치 없음) → 구글 로그인·허락 → 나온 토큰을 감시 CT 화면에 붙여 넣기 → shared drive `n` → `y`
4. 암호화 칸: 같은 화면에서 `n` → 이름 `gcrypt` → 종류 `crypt` → remote `gdrive:sv-backup` → 파일 이름 암호화 `standard` → 폴더 이름 암호화 `true` → 비밀번호 `g`(만들기, 길이 128) → **나온 값을 적어 둠** → salt도 `g` → **적어 둠** → `y` → `q`
5. `chmod 600 /etc/sv-backup/rclone.conf` 그리고 `/etc/sv-backup/env`에 두 줄: `SV_OFFSITE_REMOTE=gcrypt:stockview`, `SV_OFFSITE_KEEP=30`
6. 타이머(06:10, pull 뒤):
```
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
systemctl daemon-reload && systemctl enable --now sv-backup-offsite.timer
```
7. 한 번 해 보기: `systemctl start sv-backup-pull; systemctl start sv-backup-offsite; tail -n 2 /var/lib/sv-check/results.jsonl` → `"mode": "backup"`·`"mode": "offsite"` 둘 다 `"status": "ok"`
8. 구글 쪽 확인: `rclone --config /etc/sv-backup/rclone.conf ls gcrypt:stockview` → 묶음 이름이 보임(구글 드라이브 화면에는 `sv-backup` 폴더 안에 알 수 없는 이름으로 보이는 게 정상)
9. **되살리기 시험**(꼭 한 번): `rclone --config /etc/sv-backup/rclone.conf copy gcrypt:stockview/<묶음 이름> /tmp/rt/ && python3 /opt/sv-backup/backup_home.py verify /tmp/rt/<묶음 이름>` → ✅
되돌리기: `systemctl disable --now sv-backup-offsite.timer` (집 안 백업은 그대로)

## 로그인 관리 명령 sv-auth (12-20, 보고서10) — 집 서버 CT stockview에 한 번 설치
개발 CT가 로그인(Authelia)에 **정해진 네 가지만** 부탁하게 한다. 관리자 계정은 못 건드림, 그룹은 family·guests만, 설정은 정해진 곳만, 바꾸기 전 자동 백업·검사·실패면 자동 되돌림, 계정 변경은 하루 10번·변경마다 관리자 텔레그램 알림.

| 명령 (개발 CT에서) | 하는 일 | 못 하는 일 |
|---|---|---|
| `ssh sv-home auth-backup` | 로그인 설정·계정·기록 백업(`/root/sv-auth-backups`, 최근 10개) | — |
| `ssh sv-home auth-status` | 계정 목록·최근 30일 로그인 성공/실패 | 비밀번호 해시 보기 |
| `ssh sv-home auth-user < 요청.json` | 손님·가족 추가·빼기·그룹·비밀번호 다시·막기 | 관리자 계정 변경, admins 만들기 |
| `ssh sv-home auth-config < 요청.json` | 로고·알림(한 번만) | 메일 발송·비밀번호 잊음 켜기(콘솔 전용), 2단계 인증·잠금·OIDC 등 |

Proxmox 웹 화면 → CT stockview → 콘솔(root):
1. `C=<커밋 해시>` — 개발 CT가 알려 준 값. **GitHub 웹 → 저장소 → Commits에서 같은 해시·제목(「sv-auth」)이 있는지 직접 확인**(QA70 S6 — 개발 CT 말만 믿지 않기). 해시로 받으므로 그 커밋의 내용이 그대로 온다
2. `install -d -o root -g root -m 755 /usr/local/lib/sv-ops && curl -fsS -o /usr/local/lib/sv-ops/sv_auth.py https://raw.githubusercontent.com/leejongsoo91-create/stockview/$C/scripts/ops/sv_auth.py && chmod 644 /usr/local/lib/sv-ops/sv_auth.py && sha256sum /usr/local/lib/sv-ops/sv_auth.py`
   → 나온 값을 개발 CT가 알려 준 지문과 비교(참고용). 다르면 여기서 멈춘다.
3. `cp -p /usr/local/bin/sv-gate /usr/local/bin/sv-gate.prev` 뒤 `sv-gate`의 허용 명령 확인 부분(data-check 줄 근처)에 네 줄:
   ```
   [ "$SSH_ORIGINAL_COMMAND" = "auth-backup" ] && exec python3 -I /usr/local/lib/sv-ops/sv_auth.py backup
   [ "$SSH_ORIGINAL_COMMAND" = "auth-status" ] && exec python3 -I /usr/local/lib/sv-ops/sv_auth.py status
   [ "$SSH_ORIGINAL_COMMAND" = "auth-user" ] && exec python3 -I /usr/local/lib/sv-ops/sv_auth.py user
   [ "$SSH_ORIGINAL_COMMAND" = "auth-config" ] && exec python3 -I /usr/local/lib/sv-ops/sv_auth.py config
   ```
4. 시험(개발 CT): `ssh sv-home auth-status` → `{"ok": true, ...}`, `ssh sv-home "auth-status; id"`는 **거절**, `ssh sv-home status`는 그대로.
5. **알림 먼저 켜기(설치 직후, 개발 CT가 바로)**: `auth-config {"op":"alert"}` — 알림은 처음 한 번만 쓸 수 있으니 설치 직후 사용자 관리자 방으로 먼저 박아 둔다(QA70 S7). 「알림이 켜졌습니다」 텔레그램이 와야 한다.
6. **메일 발송(보내기 전용 Gmail을 만든 뒤, 콘솔에서 직접)**: `python3 /usr/local/lib/sv-ops/sv_auth.py smtp-console` → 주소 입력 → 앱 비밀번호 16자리 붙여넣기(화면에 안 보임). `{"ok": true ...}`가 나와야 한다. 앱 비밀번호는 개발 CT·대화창을 거치지 않는다(QA70 S1).
되돌리기: `cp -p /usr/local/bin/sv-gate.prev /usr/local/bin/sv-gate` (프로그램 파일은 남아 있어도 불리지 않음). 로그인 설정은 `/root/sv-auth-backups/`의 묶음을 `tar xzf <묶음> -C /` 뒤 `systemctl restart authelia`.
⚠️ 설치 뒤 노트북 `scripts/auth_setup.py config`를 다시 돌리면 메일 발송·로고 설정이, `users`를 다시 돌리면 sv-auth로 만든 계정이 지워진다 — 이후엔 sv-auth로만(QA70 S10).
알려진 한계: 메일 발송을 켜기 전 손님·가족 첫 비밀번호는 개발 CT가 받아 전달한다(관리자 것은 불가). 보내기 전용 Gmail 계정 자체가 털리면 보낸편지함의 재설정 링크가 보이므로 그 계정에도 2단계 인증을 켠다.
