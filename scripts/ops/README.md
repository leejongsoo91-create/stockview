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
