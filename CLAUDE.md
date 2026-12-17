# CLAUDE.md — StockView 프로젝트 작업 규칙

<!-- 관리 메모 (Claude에게는 전달되지 않음):
     - 2026-11-02 구조 개편: 상세 규칙은 .claude/rules/(경로별 자동 로드), 양식·절차는 .claude/skills/, 기록은 docs/ 로 분리.
     - 이 파일은 150줄 이하 유지. 특정 파일에만 해당하는 규칙은 rules/에, 가끔 쓰는 절차는 skills/에 넣는다.
     - 개편 전 원본: git show fac219f:CLAUDE.md -->

## ⚡ 스킬 발동 트리거 (최우선 규칙)

아래 상황이 되면 **해당 스킬을 먼저 실행**한 뒤 진행한다.

| 이런 상황이면 | 이 스킬을 먼저 쓴다 | 하는 일 |
|---|---|---|
| 사용자가 **"불러오기"** 입력 (또는 현황·작업 리스트 요청) | `load-status` | CHANGELOG 앞 30줄 + ROADMAP으로 현황 보고서 출력. 다른 작업보다 우선 |
| 기능 추가·버그 수정·리팩토링 **착수** | `work-report` (A. 계획서) | 작업계획서 작성 → 사용자 확인 후 진행 |
| 작업 **완료**, 커밋 직전 | `work-report` (B. 보고서) | 검증 → CHANGELOG·ROADMAP 기록 → 결과보고서 → 커밋 → 푸시 확인 |
| 화면이 바뀌는 작업을 마침 / "확인해봐" | `stockview-verify` | 서버·API 점검 + Playwright 화면 캡처 |
| "동시에", "병렬로", "창 여러 개로" | `parallel-work` | worktree·브랜치·포트 분리 |
| "레이아웃", "창 배치", "화면확인 모드" | `wmux-layout` (노트북 wmux 프리셋) | 서버 PC에서는 herdr로 창을 옮긴다(`herdr pane move` — 켜진 Claude·QA는 닫지 않음) |
| **"정리하고 리셋"**, "리셋", "마무리", `/clear` 전 | `wrap-up` | 커밋·푸시·기록 확인 → 인수인계 노트 `logs/session-handoff.md`. 리셋 직후엔 훅(`scripts/session_snapshot.sh`)이 노트+상태를 자동으로 넣음 — ⚠️ 항목(푸시 대기·집 서버 미반영)은 먼저 알린다 |
| **"불러오기"·작업 착수** 시 (메인 Claude만) | `bash scripts/dev_ct_autostart.sh` (서버 PC) | 없는 창만 추가: 메인(🤖) · QA(🔍 QA, 🔧 명령) · 서버(🖥 기록, 📋 집서버 오류) · 홈서버 공간. 켜진 창·Claude는 건드리지 않는다(셸만 떠 있는 창에만 명령). `STOCKVIEW_PANE`이 메인이 아닌 창(QA·보조)에서는 실행하지 않는다. 노트북 wmux에서만 `scripts/team_up.py` |

작업을 시작할 때는 `docs/ROADMAP.md`의 **"진행 중"** 칸만 확인한다 (전체 이력은 읽지 않는다).

---

## 필수 규칙

1. **작업 전 계획서, 작업 후 보고서** — 모든 작업(기능·버그·리팩토링)은 `work-report` 양식으로 계획서를 보여주고 사용자 확인 후 진행, 끝나면 결과보고서를 쓴다.
2. **직접 확인한 것만 보고** — 테스트 결과는 실제로 확인한 항목만 체크한다. 화면 변경은 `stockview-verify`로 캡처까지 한 뒤 보고한다.
3. **진행 과정은 한글로** 보여준다. 결과보고서에는 초보자용 설명을 넣는다.
4. **GitHub 푸시는 확인 후에만** — 결과보고서 끝에 푸시 대기 커밋을 보여주고 승인받는다. 자동 푸시 금지 (공개 저장소, Render 배포 연결 가능성).
5. **무료 도구만** — 검증·병렬 도구는 무료(herdr, wmux, Playwright)만 쓴다. 유료 서비스·유료 API 호출(음성 브리핑 재생성 등)은 먼저 묻는다.
6. **기록은 docs/에** — 완료는 `docs/CHANGELOG.md` 맨 위 한 줄, 할 일은 `docs/ROADMAP.md`. 메모리에는 짧은 사실·선호만 남긴다.
7. **herdr 창·wmux 프리셋 공간**을 닫거나 다시 만들기 전에는 진행 중인 Claude·서버가 있는지 확인하고 사용자에게 묻는다.
8. **커밋 메시지에 `왜:`·`작업:` 줄** — 제목 아래 본문에 `왜: <작업한 이유>`, `작업: <번호>`(아래 「개발 관리 보드」), 바꾼 내용은 `- ` 줄들. 기록은 `scripts/worklog.py`가 대시보드(lee-0011) 개발 관리 보드로 보낸다(12-18, 대시보드 보고서40-1). 노트북 예전 `.git/hooks/post-commit` 훅은 끈다(worklog.py commit으로 대신). 이미 커밋한 것을 amend·rebase하면 기록이 겹칠 수 있으니 되도록 새 커밋으로 고친다.

---

## 개발 관리 보드 (대시보드 보고서47·40-1과 같은 기준, 12-18)

- 작업 번호는 한글: 작업계획서(보고서) 단계는 `보고서N-M`(단계 없으면 `보고서N`), 보고서 없는 작은 수정은 `수정-YYYYMMDD-N`.
  보고서 번호 = 보드 카드 번호(주식-N). 번호는 주식끼리 이어 쓴다(대시보드 번호와 따로).
1. 보고서를 올리면 카드를 만든다: `python3 scripts/worklog.py card 보고서<N> --title "<제목>" --section "결정 대기" --report <주소>`
   아이디어는 `card new --title "…" --section "아이디어"`로 다음 번호를 받는다.
2. 계획 승인 때: `python3 scripts/worklog.py start <번호> "<제목>" --reason "<왜>" --report <보고서 주소>`
3. 커밋 메시지 본문: `왜: <이유>` 줄, `작업: <번호>` 줄, 바꾼 내용은 `- ` 줄들
4. 커밋·푸시 뒤: `python3 scripts/worklog.py commit <번호> [커밋...]` (바뀐 파일·줄 수·분야는 git에서)
5. 배포 확인 통과 뒤: `python3 scripts/worklog.py done <번호>` (되돌렸으면 `revert`)
- 칸: 아이디어 · 결정 대기 · 할 일 · 진행 중 · 확인 대기 · 완료 · 보류. 진행 중·확인 대기·완료는 2·4·5가 알아서 옮긴다.
- 단계마다 한 줄 기록: `python3 scripts/worklog.py log <lead|review|qa|devops> <kind> <running|pass|fail|info> "한 줄 요약" --work <번호>`
- 요약에 비밀 값·코드 본문·계좌/손익 숫자를 넣지 않는다. 기록 실패는 작업을 막지 않는다(못 보낸 것은 `logs/worklog-pending.jsonl` → `worklog.py flush`).
- 비밀 값·입구 주소는 `api/stock-log-secret.txt`(1줄 비밀, 2줄 주소, 권한 600) — 커밋 금지.

---

## 프로젝트 개요

| 항목 | 내용 |
|------|------|
| 프로젝트 | StockView — Finviz 스타일 미국·국내 주식 분석 웹앱 (개인용, 로컬 전용) |
| 실행 | **작업 기준은 서버 PC(집 Proxmox CT `dev`, 11-30~)** — 저장소 `~/stockview`, 5001은 `stockview.service`(재시작 `sudo systemctl restart stockview`, 로그 `journalctl -u stockview`). 노트북·휴대폰은 붙는 화면일 뿐(wmux `dev` 프리셋 = `svdev`, Claude 앱 Remote Control). **실사용 서버:** 집 Proxmox CT `stockview` — `ssh sv-home version\|status\|deploy\|deploy-norestart\|logs N`(푸시 승인 후에만 반영), 개발 서버와 데이터가 따로다. 접속·권한은 `docs/decisions/006`·`010`·`011`<br>노트북에서 옛 방식으로 띄울 때만 WSL `/root/stockview`(`wsl -d Ubuntu -u root`) — Windows의 `python`은 쓰지 않는다 |
| 스택 | Flask + flask-socketio + APScheduler / Vanilla JS + D3.js + Lightweight Charts |
| 환경 | **Python 3.12.3** (Ubuntu 24.04 `.venv` 가상환경). numpy·pandas·yfinance 미설치 — 예전 3.15 알파 시절부터 `requests`로 직접 호출하는 구조를 유지 |
| 규모 | 9탭 (Home·Screener·Heatmap·Chart·News·Brief·Watchlist·Portfolio·Earnings), US 5,000 · KR 4,318종목(주식·ETF·ETN) |
| 저장소 | GitHub **공개(public)** — 키·개인정보를 코드·문서에 쓰지 않는다 |

## 문서 지도 — 필요할 때만 읽는다

| 알고 싶은 것 | 문서 |
|-------------|------|
| 앞으로 할 일 | `docs/ROADMAP.md` |
| 완료 이력 (최신순) | `docs/CHANGELOG.md` |
| 구조·데이터 흐름·API·스케줄러·개발 함정 | `docs/architecture.md` |
| 과거 결정과 이유 (외부접속·집 서버, 해외수급, 신호 백테스트, 음성 브리핑) | `docs/decisions/` |
| 옛 PLAN.md 원본 / 06~11월 상세 경위 | `docs/specs/plan-legacy.md`, `docs/specs/work-history-detail.md` |

## 파일 위치 규칙

| 위치 | 용도 | 기준 |
|------|------|------|
| 루트 | 서버 런타임 핵심 | `app.py`가 import하는 파일만 (`app.py`, `cache.py`, `data_fetcher.py`, `requirements.txt`) |
| `templates/` | HTML | `index.html` 단일 파일 (SPA). **수정하면 서버 재시작 필요** (Jinja 캐시) |
| `static/js/` | 프론트엔드 | 탭 하나당 파일 하나. 여러 탭 공용 유틸은 `main.js` |
| `static/css/` | 스타일 | `style.css` 단일 파일 |
| `scripts/` | 수동 실행 도구 | `app.py`에서 import 금지, 루트에서 실행 |
| `data/` | 캐시·데이터 | 직접 편집 금지 (스크립트·서버가 생성) |
| `docs/` | 문서 | 계획·이력·구조·결정 |
| `logs/`, `api/` | 로그 / API 키 | gitignore. **`api/`는 절대 커밋 금지** |

새 파일이 위 기준에 안 맞으면 만들기 전에 사용자에게 묻는다.

## 공통 코딩 규칙

- 파일별 세부 규칙은 해당 파일을 열 때 자동 로드된다: CSS → `.claude/rules/css.md`, Python·data → `python.md`, 국내주식 → `kr.md`
- 새 기능은 **기존 데이터·API·패턴 재사용**을 먼저 검토한다 (새 외부 API는 최후 수단)
- 신호 로직은 JS(`chart.js`)와 Python(`data_fetcher.py`) **이중 구현** — 한쪽만 고치지 않는다
- localStorage 키·포맷(`WL`, `PT`, `WLG`, `WLN`, `NB` 등)은 기존 사용자 데이터 호환을 유지한다
- 서버 host는 `127.0.0.1` 유지 — `0.0.0.0`은 `RENDER` 환경변수일 때만 (`docs/decisions/001`, 집 서버도 Tailscale serve가 127.0.0.1로 중계 — `006`)
- 병렬 작업 서버는 5002번부터. 5001은 사용자 메인 서버용
