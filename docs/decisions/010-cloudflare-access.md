# 010. 외부 접속 — Cloudflare Tunnel + Access (Tailscale 없이 어느 기기에서나)

- 상태: **확정** (2026-11-29) · 같은 날 로그인 방법을 아이디·비밀번호(Authelia)로 → [011](011-authelia-login.md) (이메일 코드는 비상용) — [006](006-home-server-tailscale.md)의 "Tailscale 사설망으로만"에 바깥 통로를 더함. Tailscale 주소는 예비 통로·서버 사이 연결로 그대로 둔다. [001](001-local-only-access.md)의 `127.0.0.1` 바인딩·공유기 포트 안 열기는 유지
- 배경: 사용자 요청 "모든 작업 데이터는 집 서버에서, 어떤 기기·어느 장소에서든 쓰고 개발까지, Tailscale 없이" (🌐 어디서든 쓰고 개발하기 3단계)

## 결정
- 앱에 로그인이 없으므로 **로그인을 Cloudflare Access가 앱 앞에서 맡는다.** 허용 이메일 1개만, 이메일로 받는 6자리 코드(One-time PIN). 로그인 안 한 요청은 집 서버까지 오지 않는다
- 집 서버는 Cloudflare로 **나가는 연결(터널)만** 만든다 — 공유기 포트 안 엶, 집 IP 안 드러남, 앱은 `127.0.0.1:5001` 그대로
- 도메인은 Cloudflare에서 산 유료 도메인 1개(연 약 $10.44, 자동 갱신). **도메인·팀 이름은 저장소가 공개라 코드·문서에 쓰지 않는다** — git 제외 `api/` 파일에만

## 이유 (비교)
| 방법 | 판단 |
|------|------|
| **Cloudflare Tunnel + Access** | ✅ 로그인을 검증된 서비스가 앱 앞에서 막음, 같은 로그인으로 개발 화면·터미널도 보호, 무료(도메인만 유료) |
| Tailscale Funnel + 앱 로그인 직접 구현 | ❌ 로그인 검사를 빠뜨린 API 하나가 그대로 인터넷에 열림 — 기능을 자주 더하는 앱이라 위험이 계속 따라다님 |
| ngrok 무료 | ❌ 월 1GB·요청 2만 건 — 실시간 화면(수급 3초)이 하루 이틀에 넘음 |
| 무료 도메인(DigitalPlat·eu.org) | ❌ 정문 주소의 실제 주인이 작은 무료 서비스(중단 위험), eu.org는 승인 수개월 |
| 공유기 포트포워딩 | ❌ 결정 006에서 제외 |

## 구성 (11-29 설정 — `scripts/cf_setup.py`로 다시 만들 수 있음)
| 주소 | 터널 → 대상 | 로그인 유지 |
|------|------|------|
| `<도메인>` | `stockview-home` → 집 서버 `127.0.0.1:5001` | 30일 (720h) |
| `dev.<도메인>` | `stockview-dev` → 개발 CT `127.0.0.1:5001` (4단계에 연결) | 30일 |
| `term.<도메인>` | `stockview-dev` → 개발 CT SSH (브라우저 터미널, 4단계) | **12시간** — 서버를 직접 다루는 가장 강한 권한 |
- Access: 정책 `owner-only`(허용 이메일 1개 — 같은 주소의 첫 글자 대문자 표기도 함께: 휴대폰 자판이 대문자로 바꿔 거절된 일, 11-29) 재사용, 로그인 방법 이메일 코드만(바로 이메일 입력 화면), 쿠키 HttpOnly·SameSite=Lax, 앱 목록(App Launcher)에 안 보임
- 집 서버: `cloudflared-stockview.service`(systemd, DynamicUser·NoNewPrivileges, `--no-autoupdate`) — 터널 열쇠는 `/etc/cloudflared/tunnel.env`(root 600, 환경 변수로 넘겨 명령줄·프로세스 목록에 안 보임)
- **느림·520 (11-29 측정)**: 작업 PC·집 서버 모두 Cloudflare **홍콩(HKG)** 지점으로 들어감(무료 요금제에서 한국은 흔함) — 한국→홍콩→집 서버. 밤에 가끔 3~11초 멈추거나 520. 집 서버·Authelia(직접 0.0005초)·집 인터넷(손실 0%)은 정상. 터널을 HTTP/2로 바꿔 봤으나 더 느려서(로그인 12~16초 vs QUIC 2~5초) **QUIC 유지**. 집 안에서는 Tailscale 주소가 빠름
- 앱: 실시간 연결(Socket.IO) 허용 출처를 git 제외 `api/allowed-origins.txt` + 로컬로 제한(다른 사이트가 로그인된 브라우저로 몰래 연결 못 하게), 외부 주소로 열면 헤더에 🚪 로그아웃(`/cdn-cgi/access/logout`)
- 파일(git 제외): `api/cloudflare.txt`(설정용 API 토큰 7일·도메인·허용 이메일·계정 ID — **평소엔 만료된 상태가 안전**, 바꿀 일 있을 때 7일짜리 새로 발급), `api/cf-tunnel-home.env`·`cf-tunnel-dev.env`(터널 열쇠, 600)

## 운영
- **휴대폰 분실·남의 PC에서 로그아웃 깜빡**: Cloudflare Zero Trust → 사용자(Users)에서 그 세션 끊기(Revoke) → 다음 접속부터 다시 로그인
- **바깥 통로만 끄기**: 집 서버 `systemctl disable --now cloudflared-stockview` (Tailscale 주소는 그대로)
- **터널 열쇠가 새었을 때**: 대시보드에서 터널 열쇠 갱신(Refresh token) → `cf_setup.py` 다시 실행 → 집 서버 `/etc/cloudflared/tunnel.env` 교체
- 허용 이메일 바꾸기: `api/cloudflare.txt` 3줄 고치고(새 토큰) `cf_setup.py` — 정책 `owner-only`를 고쳐 씀(현재 스크립트는 이름이 있으면 새로 안 만듦 → 대시보드 Access → 정책에서 직접 고치는 편이 빠름)
- PC방 등 일회성: 시크릿 창 + 이메일 코드(Google 로그인 쓰지 않음) → 끝나면 🚪 로그아웃 → 창 닫기. 터미널은 12시간 뒤 저절로 끊김
- Cloudflare 장애 때: Tailscale 주소로 접속(006)

## 11-29 추가: 가족·지인 함께 쓰기 (손님 최대 10명 예상)
- 사용자 결정: 아는 사람 몇 명(약 10명)에게 열기. 스스로 가입은 없고 **관리자가 명단에 넣은 이메일만** — `api/access-users.txt`(git 제외, '이메일 이름') 고치고 `python3 scripts/cf_setup.py` → 손님 그룹 `stockview-family` 갱신. 설정용 토큰이 만료됐으면 7일짜리 새로 발급
- 정책: `owner-only`(관리자 — `dev.`·`term.`), `family`(관리자+손님 그룹 — 앱). 손님 로그인은 이메일 코드(네이버 등 아무 메일) 또는 Google(손님 Gmail을 Google 테스트 사용자에 추가)
- 앱은 Cloudflare 로그인 증명(JWT)을 **서명 검증**해 누구인지 안다(헤더만 믿지 않음). Cloudflare를 거친 요청에 증명이 없거나 틀리면 403 — 로그인 문 없는 주소를 터널에 붙여도 열리지 않게. 설정 `api/access-config.json`(team·로그인 문 aud·관리자 이메일, cf_setup.py가 만듦 — 집 서버·개발 CT api/에 복사)
- 손님: 보기 전부, 관심종목·포트폴리오·북마크·알림·그리기·프리셋은 각자(처음엔 빈 칸), 모의투자 없음(12-03 뒤 사람별 계좌). 관리자 전용 경로는 `app._OWNER_ONLY` — **새로 쓰기·돈 드는 기능을 만들면 손님 허용 여부를 정해 여기에 넣는다**
- 손님 코드 메일이 안 올 때(11-29 네이버): 로그인 화면이 'Enter your code'면 Cloudflare는 보낸 것 → 네이버 스팸메일함·전체메일, 보낸 사람 `noreply@notify.cloudflare.com`(영어), 1~3분 뒤 Resend, 허용 주소에 추가. 'does not have access'면 명단과 주소가 다름. 그래도 안 되면 Gmail·다음 주소로
- 한도: Access 무료 50명, Google 테스트 사용자 100명. 시세·뉴스는 관리자 키를 함께 씀(대부분 서버 캐시) — 손님이 늘어 Finnhub 분당 60회에 닿으면 캐시를 늘린다

## 11-30 추가: 개발 CT (4단계) — 작업은 개발 CT 한 곳, 기기마다 붙는 문만 다르게
- **개발 CT**: Proxmox CT 102 `dev`(Ubuntu 24.04, 4코어·4GB·30GB, 부팅 시 시작). 사용자 = 관리자 이메일 @ 앞부분(브라우저 터미널 인증서 규칙), sudo 가능. 저장소 `~/stockview`, `stockview.service`(이 사용자, 127.0.0.1:5001), `cloudflared-dev.service`(터널 `stockview-dev`), 자동 보안 업데이트(cloudflared 포함)
- **독립 서버**(사용자 결정 11-29): Tailscale 없음, `api/home-server-url.txt` 없음 → 내 데이터·모의투자는 개발 CT 안에만, 조건검색·번역 안 함. 시세·뉴스는 스스로 받음. 실제 데이터를 잘못 바꿀 일이 없게. 키는 앱에 필요한 것만(Cloudflare 설정 토큰·집 터널 열쇠·로그인 비밀번호 파일 제외) — 11-30 사용자가 관리 열쇠 4개(접속 명단·로그인 비밀번호·OIDC·Cloudflare 설정 토큰)를 개발 CT `api/`에 직접 복사(노트북 없이 관리하려고, 집 터널 열쇠는 아직 노트북에만)
- **붙는 문** (어느 문이든 같은 herdr 작업 공간 🤖 Claude · 🖥 개발 서버 기록 · 🔧 명령 — 배치는 11-30 바뀜: 메인·QA·서버 탭 + 홈서버 공간, 여러 기기 동시 가능)
  | 기기 | 방법 |
  |---|---|
  | 작업 PC | herdr 원격 머신 **🛠 개발 서버**(`herdr machine add sv-dev`), 또는 `ssh sv-dev` (WSL `~/.ssh/config`, 집 안) — 대화형 SSH는 `.bashrc`가 herdr에 자동 연결(실패하면 일반 셸) |
  | 휴대폰 | Claude 앱 **Remote Control** — 개발 CT에서 `claude --remote-control "StockView 개발"` (구독 로그인, 나가는 연결만) |
  | 작업 PC 터미널 (집 안팎) | `svdev`(WSL·PowerShell) — 집 안 주소가 열리면 바로, 아니면 `cloudflared` 클라이언트로 `term.` 통로(Tailscale 불필요, 관리자 로그인 12시간). `ssh sv-dev`·herdr 🛠 개발 서버 공용. 로그인이 없으면 프록시(`sv-dev-proxy`)는 안내만 하고 끝남 — herdr 자동 재연결 때 로그인 창이 쏟아지지 않게. 파일은 작업 PC `/usr/local/bin`·`~/.ssh/config`(저장소 밖). **12-05 Tailscale 길 추가**(밖에서 Cloudflare가 시애틀·홍콩을 돌아 타자가 끊김): 개발 CT에 Tailscale(기기 `sv-dev`, 열쇠 만료 끔) — 길은 작업 PC `sv-route`가 집 안 → Tailscale → Cloudflare 순서로 고르고 `svdev`·`ssh sv-dev` 공용(시험 강제 `SV_ROUTE=ts|cf`, 원본 `.bak-20261205`, 되돌리기 `~/svdev-ts-undo.sh`). 집 안·Tailscale·Cloudflare 실제 접속 3가지 확인. 다음 후보: Mosh(덮었다 열어도 연결 유지) |
  | 남의 PC (비상용, 사용자 결정 11-30) | 브라우저 터미널 `term.<도메인>` — Access 앱 type `ssh`(브라우저 SSH) + 짧은 수명 인증서(앱 CA 공개키 → 개발 CT `/etc/ssh/ca.pub`, `TrustedUserCAKeys`, `cf_setup.py`가 `api/term-ca.pub`에도 저장). 관리자만·12시간 |
- **개발 CT의 권한** (열쇠마다 범위를 좁힘)
  - GitHub: 저장소 배포 키 `stockview-dev-ct`(읽기·쓰기, 이 저장소만) — `~/.ssh/id_github_stockview`, origin은 `git@github.com:…`
  - 집 서버: `~/.ssh/id_sv_ops` → 집 서버 root `authorized_keys`에 `from="집 안 대역",command="/usr/local/bin/sv-gate",restrict`. 허용 명령만: `ssh sv-home version|status|deploy|deploy-norestart|logs N|data-check`(data-check = 데이터 상태 요약, 11-30) (그 외 거절, `journalctl -t sv-gate`에 남음). 리셋 훅의 버전 확인 명령도 받음
  - 감시 CT: 같은 열쇠 → `/usr/local/bin/sv-read` — 점검 결과 읽기(`server_check.py --report`가 보내는 명령)와 `update-check`(GitHub main의 점검 파일로 바꾸기, 인자 없음, 11-30)
- **부팅 자동 시작**: `sv-dev-autostart.service`(oneshot, KillMode=process) → `scripts/dev_ct_autostart.sh` — herdr 서버가 없으면 띄우고(작업 PC 🛠 개발 서버 연결이 먼저 띄우기도 함 — 그래서 서버를 별도 서비스로 두면 "이미 실행 중" 실패 반복), 복원이 끝난 뒤 없는 창만 만들고, 🖥에 서버 기록, 🤖에 `claude --continue --remote-control "StockView 개발"`. herdr가 되살린 Claude(`--resume`)는 원격 연결이 안 살아나(code 4090) 끄고 새로 켬. 재부팅 4번 시험
- **화면 캡처**: Playwright 1.49 + 한글 글꼴(`fonts-noto-cjk`) — `node ~/.local/share/sv-playwright/shot.js <주소> <파일> [탭]`
- **메모리**: 작업 PC와 따로 쌓임 — 11-30 작업 PC 것을 복사(+개발 CT 전용 `dev-ct-this-machine`). 메인을 옮길 때(12-03 뒤) 한 번 더 맞추고 그 뒤엔 개발 CT 쪽만
- 아직 작업 PC에 남은 것(12-03 뒤 옮김): QA 창, 대시보드 커밋 기록 훅(LEE0011·`DEV_LOG_SECRET`)

## 바꿀 조건
- Access 무료 한도(50명)·정책이 바뀌어 요금이 생기면 재검토. 도메인 갱신 가격이 크게 오르면 다른 등록 업체로 옮김(네임서버만 Cloudflare 유지)
