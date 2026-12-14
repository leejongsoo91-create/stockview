# 011. StockView 로그인 페이지 — Authelia(아이디·비밀번호)를 Cloudflare Access 로그인 방법으로

- 상태: **확정** (2026-11-29) — [010](010-cloudflare-access.md)의 로그인 방법(이메일 코드)을 바꿈. 문지기는 그대로 Cloudflare Access
- 배경: 사용자 "로그인 창을 띄워서 아이디·비밀번호만 넣으면 바로" + 손님 네이버 메일에 코드가 늦게·스팸으로 와서 첫 로그인에 애먹음

## 결정
- 집 서버 CT에 **Authelia**(무료·오픈소스 로그인 서버, apt 공식 저장소)를 두고 OIDC로 Cloudflare Access에 연결. `<도메인>`을 열면 곧바로 `login.<도메인>`(StockView 로그인 페이지, 어두운 화면·한국어)으로 가서 **아이디·비밀번호** → 앱
- 관리자(그룹 admins)는 비밀번호 + **인증 앱 6자리(TOTP)**, 손님(guests)은 비밀번호만 — 관리자는 개발 화면·터미널·모의투자까지 열리므로 한 겹 더 (사용자 기본값 선택)
- 이메일 코드 로그인은 지우지 않고 **꺼 둠**(비상용 — `scripts/cf_setup.py --both`로 다시 함께 표시)

## 비교
| 방법 | 판단 |
|------|------|
| **Authelia를 Access 로그인 방법으로** | ✅ 아이디·비밀번호 + 우리 로그인 페이지, 문지기는 Cloudflare 그대로(로그인 전 요청은 집 서버 앱에 안 닿음), 비밀번호 해시·잠금은 검증된 프로그램이 맡음 |
| 앱 안에 로그인 직접 구현 | ❌ 010의 B안과 같은 이유 — 문을 앱이 지켜야 함 |
| Google 로그인만 | 손님마다 Gmail 필요, 아이디·비밀번호 창이 아님 |
| Authentik·Keycloak | 무거움(DB·메모리 1GB+), 집 서버 2GB에 부담 |

## 구성
- 집 서버: `authelia.service`(사용자 authelia, `127.0.0.1:9091`), 설정 `/etc/authelia/configuration.yml`(`scripts/auth_setup.py config`가 만듦 — 직접 고치지 말 것), 비밀값 `/etc/authelia/secrets/`(세션·저장소·OIDC 서명 키, 600, systemd drop-in `secrets.conf`로 넘김), 아이디 `/etc/authelia/users.yml`(JSON, argon2 해시, 바뀌면 자동 다시 읽음), 로그인 기록 `/var/lib/authelia/db.sqlite3`
- 잠금: 10분 안에 5번 틀리면 30분 잠김. 로그인 기억 30일(Access 앱 유지도 30일)
- OIDC 클라이언트 `cloudflare-access`: **`client_secret_basic`**(Cloudflare가 이 방식으로 보냄 — post로 두면 토큰 단계에서 실패), **claims_policy로 ID 토큰에 email 넣기**(4.39 기본은 안 넣어 Cloudflare가 "User email was not returned"), 동의 화면 생략(implicit). 비밀값 원본은 작업 PC `api/authelia-oidc.txt`, Authelia엔 pbkdf2 해시만
- Cloudflare: 터널 `stockview-home`에 `login.<도메인>` → `127.0.0.1:9091`(로그인 페이지 자체라 Access 문 없음), Access 로그인 방법 "StockView 로그인"(OIDC) 하나 → 바로 이동
- 백업: `scripts/backup_home.py`가 `/etc/authelia`·`/var/lib/authelia`도 묶음(비밀값 포함 → 묶음 640, 감시 CT 폴더 700)
- 감시: 자동 점검마다 `login.<도메인>/api/health`(감시 CT env `SV_LOGIN_URL`)
- 업데이트: unattended-upgrades에 Authelia·cloudflared 저장소 추가(`/etc/apt/apt.conf.d/52stockview-unattended`)

## 운영
- **아이디 추가·삭제**: `api/access-users.txt` 고침 → `python3 scripts/cf_setup.py`(Cloudflare 명단) → `python3 scripts/auth_setup.py users`(Authelia 아이디, 새 사람 첫 비밀번호는 작업 PC `api/auth-passwords.txt`에만 — 화면 출력 안 함). 아이디 = 이메일 @ 앞부분, 이메일로도 로그인됨
- **비밀번호 잊음**: `python3 scripts/auth_setup.py reset <아이디>` → 새 비밀번호를 전달. 스스로 바꾸기·비밀번호 찾기는 메일 발송(SMTP) 설정이 있어야 해서 꺼 둠 — 필요하면 Gmail 앱 비밀번호로 붙임(사용자 확인)
- **관리자 인증 앱 등록·재등록**: 로그인 페이지가 등록 전 본인 확인 코드를 보내는데 메일 대신 집 서버 `/var/lib/authelia/notification.txt`에 적힘 → 그 코드를 넣고 QR 등록
- **잠긴 사람 풀기**: 30분 기다리거나 `authelia storage user ...`/서비스 재시작은 하지 않음(로그인 기록 보존) — 급하면 대시보드에서 이메일 코드 켜기(`--both`)
- **멈춤 사고(12-07 08:40~12-08 01:36, 약 17시간)**: `/etc/authelia/secrets` 폴더 권한이 700→600(들어가기 x 없음)으로 바뀌어 있어, 다시 켜질 때 비밀값 4개를 못 읽고 멈춤(바뀐 시점·이유 기록 없음, 버전은 4.39.28 그대로). 고침: `chmod 700 /etc/authelia/secrets` → `systemctl restart authelia`. 다시 켜면 로그인 기억이 지워져 옛 쿠키 브라우저는 「Failed to fetch user/group information」(로그 subject is null) → 시크릿 창·쿠키 지우고 다시 로그인
- **두 번째 멈춤(12-13 02:18 재부팅 ~ 12-15 00:57, 약 47시간)**: 같은 원인 — 폴더 권한이 이번엔 640(`drw-r-----`, 들어가기 x 없음)으로 바뀌어 비밀값 4개 permission denied. 누가 바꾸는지는 여전히 모름(`auth_setup.py`는 700으로 만들고, `backup_home.py`는 묶음 파일만 640). **재발 방지**: systemd drop-in `/etc/systemd/system/authelia.service.d/fix-perm.conf`(`ExecStartPre=+/bin/chmod 700 /etc/authelia/secrets`)로 켤 때마다 권한을 바로잡음(서버에만 있음). 감시 알림이 이틀간 안 온 것도 확인 대상
- **로그인 페이지가 죽으면**: 바깥 주소로 새 로그인이 안 됨(이미 로그인한 기기는 30일 유지). 집 안 Tailscale 주소는 로그인 없이 됨. 급하면 `cf_setup.py --both`로 이메일 코드 함께
- **로그아웃(🚪)**: 지울 것 세 가지 — Authelia 로그인 기억 · 그 주소의 Cloudflare 로그인 · **Cloudflare 팀 로그인**. 팀 로그인이 남으면 앱 쿠키가 없어도 비밀번호 없이 조용히 다시 들어와진다(11-29 실험: 앱 쿠키만 지우면 재입장, 로그인 증명의 `identity_nonce`는 그대로 · 새 로그인이면 바뀜). Cloudflare 로그아웃(`/cdn-cgi/access/logout`)은 끝 화면이 고정이고 이동 주소 값도 안 받아서(redirect_url·returnTo·redirect·rd 시험) 같은 창에서 하면 "로그아웃되었습니다"에서 멈춤 → **작은 창**에서 Cloudflare 로그아웃(앱 주소 로그아웃이 팀 로그인도 서버에서 끊음) → `/api/me`가 로그인으로 돌려보내면 2.5초 뒤 이 창은 `login.<도메인>/logout?rd=<지금 주소>/` → 사이트 처음 → 아이디·비밀번호 화면. 안전장치: 돌아왔는데 `/api/me`의 `sess`(identity_nonce 해시)가 로그아웃 전과 같으면 같은 창에서 원래 방식(Authelia → Cloudflare 로그아웃 화면)으로 한 번 더. 작은 창이 막히거나 25초 안에 안 끝나도 원래 방식. Authelia는 같은 도메인 아래 주소만 `rd`로 보내 줌(`/api/logout` safeTargetURL). 남의 PC에서는 그래도 시크릿 창 + 기억하기 체크 안 함을 권함
- 설정 바꾸기: `scripts/auth_setup.py`의 설정 틀을 고치고 `config` → 집 서버 `systemctl restart authelia`

## 바꿀 조건
- 손님이 스스로 비밀번호를 바꾸길 원하면 SMTP 붙이기. 메모리가 빠듯해지면(지금 약 100MB) 다른 CT로 옮기기
