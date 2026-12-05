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
