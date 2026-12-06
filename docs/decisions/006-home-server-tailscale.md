# 006. 집 서버(Proxmox CT)에서 24시간 실행 + Tailscale 사설망 접속

- 상태: **확정** (2026-11-18) · 11-29 바깥 통로 추가 → [010](010-cloudflare-access.md) (Tailscale은 예비·서버 사이 연결) — [001](001-local-only-access.md)의 "외부 접속 안 함"을 대체 (`127.0.0.1` 바인딩 원칙은 그대로)
- **12-06 역할 정리**: 사람이 쓰는 주소는 **도메인(010) 하나**. Tailscale 주소는 ① 기계끼리 통로(개발 서버 → 집 서버 데일리 리포트 올리기, 분석 자료 내려받기) ② 정문(Cloudflare·로그인 서버)이 고장 났을 때 비상구로만 둔다. 사용자에게 보내는 링크(텔레그램 등)·안내에는 쓰지 않는다 — 사용자 "굳이 헷갈리게 들어가게 할 필요가 있어?"

## 결정
- 실사용 서버는 **집 서버 PC(Proxmox VE 9.2)의 LXC 컨테이너** `stockview`에서 24시간 돌린다. 내 PC(WSL) 5001은 **개발·테스트용**으로만 켠다
- 접속은 **Tailscale 사설망**으로만: `https://stockview.<tailnet>.ts.net` (`tailscale serve`가 https → `127.0.0.1:5001` 중계). 같은 Tailscale 계정에 로그인한 내 기기만 접속 가능
- 앱 host는 `127.0.0.1` 그대로 — 집 와이파이의 다른 기기도 `서버IP:5001`로는 직접 못 들어온다. 공유기 포트포워딩·공개 배포는 하지 않는다

## 이유
| 고려 | 내용 |
|------|------|
| 로그인 기능 없음 | 08-24에 외부 접속을 되돌린 이유와 같음. 앱 대신 "누가 들어오나"를 Tailscale 계정이 막아 준다 |
| 08-18 방식과 차이 | 그때는 host를 Tailscale IP로 바꾸고 http로 접속 → 모바일 https 자동 승격 문제. 이번엔 `serve`가 정식 https 인증서를 붙이고 host는 안 바꿈 |
| 대안 비교 | 집 와이파이 전용(host 변경 필요, 밖에서 불가) · Cloudflare Tunnel+Access(도메인 필요) · 포트포워딩(인터넷 전체 공개 — 불가) |
| Ubuntu 24.04 | 기본 Python 3.12 = WSL `.venv`(3.12.3)와 같은 버전. 26.04는 Python이 달라 제외(사용자 결정) |
| LXC(CT) | VM보다 가볍고 백업·재생성이 쉬움. Tailscale용 `/dev/net/tun`은 Proxmox "Device Passthrough"로 추가 |

## 서버 구성 (11-18 설치)
| 항목 | 값 |
|------|-----|
| CT | Proxmox CT `stockview` — Ubuntu 24.04, 2 CPU · 2 GB · 20 GB, 부팅 시 자동 시작, 시간대 Asia/Seoul(코드 일부가 컴퓨터 시각을 KST로 가정) |
| 앱 위치·사용자 | `/home/stockview/stockview` (일반 사용자 `stockview`로 실행, root 아님), `.venv` Python 3.12.3 |
| 서비스 | systemd `stockview.service` — `PORT=5001`, `ExecStart=.venv/bin/python app.py`, `Restart=always`(5초 뒤 재시작), `enable`(부팅 시 시작) |
| 키·데이터 | `api/`(권한 600)·`data/signal_history.json`·`us_names_ko.json`·`kr_per_cache.json`·`kr_stocks_backup.json`은 11-18 내 PC에서 1회 복사. 이후 데이터는 서버가 직접 만든다 |
| 접속 | `tailscale serve --bg 5001` (tailnet 전용) |

## 운영 방법
- **코드 반영** (푸시 승인 후): 서버는 코드를 직접 고치지 않으므로 GitHub 기준으로 맞춘다. 서버가 갱신하는 추적 파일 `data/pe_eps_cache.json`이 있어 `pull` 대신 `reset`을 쓴다(캐시는 서버가 다시 만듦)
  ```bash
  ssh root@<서버IP> 'cd /home/stockview/stockview && sudo -u stockview git fetch -q && sudo -u stockview git reset -q --hard origin/main && systemctl restart stockview'
  ```
- 상태·로그: `systemctl status stockview`, `journalctl -u stockview -n 100`
- 감시: 24시간 감시·알림은 CT `monitor`의 Uptime Kuma + 텔레그램(아래). 작업 PC에서 볼 때는 wmux **`SV-home`(집서버) 공간** = 📊 집서버감시(`bash scripts/server_watch.sh home 60`) + 📜 집서버 로그(`bash scripts/home_logs.sh`, SSH로 `journalctl -u stockview -f`, 잡음 줄 제외, 끊기면 10초 뒤 재연결) — 만들기·전환은 `apply-layout.ps1 -Preset home`. **herdr**(WSL 터미널 관리자)를 쓸 때는 같은 두 창을 왼쪽 spaces의 `홈서버` 공간으로: `bash scripts/herdr_home.sh`(있으면 전환만, WSL 재시작으로 사라지면 다시 실행). 11-20부터 작업 공간(팀 레이아웃)에서는 뺐다. 주소는 git 제외 파일 `api/home-server-url.txt`(https)·`api/home-server-ssh.txt`(SSH `user@IP`)에 한 줄씩 — 공개 저장소라 코드·문서에 안 씀
- 끄기: `systemctl disable --now stockview` / 외부 연결만 끄기: `tailscale serve --https=443 off`
- 내 PC와 서버를 동시에 켜면 무료 API 키(Finnhub 등) 한도를 둘이 나눠 쓰게 됨 → 개발할 때만 WSL 5001

## 관리 방침 (11-18 사용자 결정)
- **CT와 Proxmox 본체를 구분해서 관리한다.** Claude는 평소 CT 안(SSH 키, 앱 상태·로그·재시작·코드 반영·업데이트)만 다룬다 — 일상 작업 대부분이 여기서 끝나고, 실수해도 피해가 CT 하나로 끝난다
- CT가 늘어나도 **CT마다 따로** 연결한다 (한 CT의 실수가 다른 CT에 번지지 않게)
- **본체는 지금 연결하지 않는다.** 스냅샷·새 CT·자원 조정이 필요해지면 그때 root SSH 대신 **권한을 좁힌 Proxmox API 토큰**(예: 상태 보기·스냅샷·백업·전원만, 대상 CT 한정)으로 연결한다 — CT 삭제·디스크 변경은 처음부터 불가능하게
- 백업은 본체 연결 없이 Proxmox 웹 화면의 **예약 백업**(Datacenter → Backup, 매일·Snapshot 모드·보관 7개 정도)으로 한다. 같은 디스크(`local`)에 저장하면 실수·잘못된 업데이트는 되돌릴 수 있지만 디스크 고장은 대비 못 함 → 외장 디스크·NAS가 생기면 옮긴다
- 되돌리기 어려운 작업(서비스 중지, 데이터 삭제, OS 업그레이드)은 CT 안이라도 먼저 사용자에게 묻는다

## 데이터 백업 (11-29)
- 집 서버 `sv-backup-make.timer` 매일 05:20 → `/usr/local/sbin/sv-backup.py make`(저장소 `scripts/backup_home.py` 복사본 — 고치면 다시 복사) → `/var/backups/stockview/`(최근 3개, root:svbackup 640)
- 감시 CT `sv-backup-pull.timer` 매일 05:40 → `/opt/sv-backup/backup_home.py pull --telegram` → `/var/lib/sv-backup/stockview-YYYYMMDD.tar.gz`(14일), 기록 `pull.log`. 설정 `/etc/sv-backup/env`(권한 600, 집 서버 주소)
- 감시 CT 키(`/etc/sv-backup/id_ed25519`)는 집 서버 `svbackup` 계정에 `restrict,command="… send"`로만 등록 — 최신 묶음을 보내는 것 말고는 아무것도 못 한다
- 12-02부터 받기 결과를 점검 기록(`/var/lib/sv-check/results.jsonl`, mode backup)에도 남김 → '불러오기'가 예정 시각에 기록이 없으면 ❌(감시 CT가 멈춘 것까지). 감시 CT 설치는 `scripts/ops/README.md`
- 되살리기: 감시 CT에서 `python3 /opt/sv-backup/backup_home.py verify <묶음>`으로 확인 → 묶음을 풀어 `data/`의 해당 파일을 서비스 멈춘 뒤 덮어쓴다(사용자 확인 후)
- Proxmox 예약 백업(CT 통째)은 별도 — 같은 디스크라 디스크 고장 대비는 감시 CT 사본도 같은 본체라는 한계가 있음(외장 디스크·NAS 생기면 옮김)

## 서버 감시 CT `monitor` (11-19 설치)
- 작업 PC가 꺼져 있어도 감시하도록 **별도 CT `monitor`**(Ubuntu 24.04, 1 CPU·1 GB·8 GB, `/dev/net/tun`, 부팅 시 시작, KST)에 **Uptime Kuma 2.5.12**(무료, 직접 설치 — Node.js 22, `/opt/uptime-kuma`, 사용자 `kuma`, 데이터 `/var/lib/kuma/data/` SQLite, systemd `uptime-kuma.service`, 127.0.0.1:3001). 같은 CT에 두지 않은 이유: StockView CT가 멈추면 감시도 같이 멈추기 때문
- 접속은 StockView와 같은 방식: `tailscale serve`로 `https://monitor.<tailnet>.ts.net` (tailnet 전용, 인터넷 비공개). 관리자 계정은 사용자만 앎
- 감시 항목 5개(60초 간격, 재시도 2회 → 약 3분 계속 실패해야 알림): ① 화면 `/` 200 ② `/api/cache/status`의 `stocks.size >= 4000` ③ `kr_stocks.size >= 4000` ④ `news.fresh and news.size >= 20` ⑤ `indices·stocks·kr_stocks·fear_greed`가 모두 `fresh` — 2~5는 1.8 KB짜리 상태 주소 하나만 봐서 서버 부담이 거의 없다. 장중 실시간 시세 캐시(`us_quotes`·`kr_quotes`)는 장 시간에만 의미가 있어 아직 넣지 않음(작업 PC `server_watch.sh`가 봄)
- 알림: **텔레그램 봇**(꺼짐·복구 둘 다). 봇 토큰은 Kuma 안에만 저장(저장소·문서에 안 씀). 같은 봇을 보류 중인 StockView 알림에 다시 쓸 수 있다
- 상태·로그: `systemctl status uptime-kuma`, `journalctl -u uptime-kuma -n 100`

## 자동 점검 (11-21)
- CT `monitor`의 systemd 타이머가 `scripts/server_check.py`를 실행 — 평일 국내 프리 08:25·국내 마감 16:40(KST), 미국 프리 04:40·미국 마감 16:40(뉴욕 시각, 서머타임 자동). 시간외 표시·등락 기준(전일 종가 대비, 네이버 원본으로 계산 비교)·KRX 전용 종목·오늘 거래대금·투자자 순매수·미국 시장 거래 저장·하락 종목 존재를 확인, 휴장일은 "휴장"
- 결과는 `/var/lib/sv-check/results.jsonl`에 한 줄씩, **❌일 때만 텔레그램**(Uptime Kuma와 같은 봇 — 토큰은 `/etc/sv-check/env` 권한 600, 저장소에 안 씀). 작업 PC "불러오기" 때 `server_check.py --report`가 지난번 이후 결과를 표로(SSH 주소는 git 제외 `api/monitor-ssh.txt`)
- 구성: `/opt/sv-check/server_check.py`(저장소 파일을 복사 — 고치면 `scp scripts/server_check.py $(cat api/monitor-ssh.txt):/opt/sv-check/`), `sv-check@.service`(읽기 전용, DynamicUser), `sv-check-{kr-pre,kr-close,us-pre,us-after}.timer`. 상태: `systemctl list-timers 'sv-check-*'`, 수동 실행: `systemctl start sv-check@kr-close`
- Claude 세션 예약(CronCreate)은 창·PC가 켜져 있어야 해서(11-20 PC 절전으로 1~17시간 지연) 이걸로 대체

## 주의
- 관심종목·포트폴리오·차트 설정은 **브라우저 localStorage**라 서버로 옮겨지지 않는다(주소가 바뀌면 빈 상태, 휴대폰·PC 따로). 포트폴리오는 CSV 내보내기/가져오기로 이동 가능
- Proxmox 관리 화면(`:8006`)은 인터넷에 열지 않는다
