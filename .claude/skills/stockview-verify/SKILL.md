---
name: stockview-verify
description: StockView 작업 후 실제 동작 검증 — 서버 기동 확인, 핵심 API 점검, Playwright로 탭별 화면 캡처·콘솔 에러 확인. 기능 추가·버그 수정을 끝내고 결과보고서를 쓰기 전, 또는 사용자가 "확인해봐", "화면 봐줘", "검증해줘"라고 할 때 사용.
---

# StockView 검증 절차

결과보고서의 "테스트 결과"는 이 절차로 직접 확인한 것만 체크한다. 못 한 항목은 체크 해제로 남긴다.

## 1. 서버 상태

- `curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:5001/` → 200이면 실행 중
- 실행 중이 아니면: `systemctl status stockview --no-pager`로 이유를 보고 `sudo systemctl restart stockview` (노트북에서만 WSL `cd /root/stockview && .venv/bin/python app.py`)
- **재시작 필요 여부**: `app.py`·`data_fetcher.py`·`cache.py`·`templates/index.html`(Jinja 캐시) 변경 → 재시작 필요.
  `static/js`·`static/css`만 변경 → 재시작 불필요, 브라우저 새로고침만
- 재시작: `sudo systemctl restart stockview` → 200 응답까지 대기 (다른 창·QA가 쓰는 중인지 먼저 확인)
- **시험 서버**: 5002부터. 실제 데이터를 건드리지 않게 DB를 따로 준다:
  `(PORT=5002 STOCKVIEW_PAPER_DB=<스크래치패드>/pp.sqlite STOCKVIEW_USER_DB=<스크래치패드>/u.sqlite timeout 150 .venv/bin/python app.py > <스크래치패드>/s.log 2>&1 &)`
  시세 요청이 늘어 집 서버 조회 제한(429)에 영향을 줄 수 있으니 짧게 켜고 끈다. 끄기 전 `/proc/<pid>/environ`의 PORT로 내가 띄운 것인지 확인

## 2. API 점검 (변경과 관련된 것 위주)

| 영역 | 엔드포인트 | 확인 포인트 |
|------|-----------|------------|
| 공통 | `/api/cache/status` | 캐시 키별 상태 |
| 홈 | `/api/indices`, `/api/stocks`, `/api/fear-greed` | 지수 19개, 종목 5,000개 내외 |
| KR | `/api/kr-stocks`, `/api/kr-investor/005930` | 4,318개(11-09 기준), PER/EPS 값, 수급 5일치 |
| 차트 | `/api/chart/AAPL`, `/api/stock-analysis/AAPL` | 첫 봉에 `_dummy` 없음(있으면 가짜 데이터) |
| 뉴스 | `/api/news` | `market` 필드 US/KR 분리 |
| Brief | `/api/daily-signals`, `/api/heatmap-perf?period=1w` | 서버 시작 후 240초 지나야 채워짐 |

- `/api/voice-briefing`은 Claude API·Google TTS **유료 호출**과 연결되므로 사용자가 요청할 때만 확인한다.
- 한글이 섞인 JSON을 Python으로 출력할 땐 `PYTHONIOENCODING=utf-8` 지정 (Windows 콘솔 cp949 깨짐 방지)

## 3. 화면 확인 (Playwright)

**서버 PC(기본)** — 설치된 Playwright 1.49 + 한글 글꼴:
```bash
node ~/.local/share/sv-playwright/shot.js http://127.0.0.1:5001/ <스크래치패드>/home.png [탭이름]   # 오류 건수도 출력
```
버튼을 누르거나 스크롤한 화면은 `require(process.env.HOME+"/.local/share/sv-playwright/node_modules/playwright")`로 짧은 스크립트를 써서 찍는다.

`playwright` MCP 도구가 있으면:
1. `browser_navigate` → `http://127.0.0.1:5001`
2. 탭 전환: `button.nav-btn[data-view="<탭>"]` 클릭 (11-23부터 데스크톱은 오른쪽 아이콘 막대, 760px 이하는 아래 탭 막대 — 휴대폰 폭에선 히트맵·브리핑·실적발표·포트폴리오가 `#nav-more-btn`(더보기) 안에 숨어 있어 직접 클릭 불가 → `switchView('<탭>')` 호출 또는 더보기를 먼저 누름)
   (home / screener / heatmap / chart / news / brief / earnings / watchlist / portfolio)
3. 데이터 로딩을 위해 3~6초 대기 후 `browser_take_screenshot`
4. `browser_console_messages`로 JS 에러 확인 — 에러가 있으면 보고서에 그대로 적는다
5. 변경한 UI 요소를 직접 클릭해 동작 확인 (예: 기간 버튼, 필터, 모달)

노트북에서 MCP 도구가 없으면 CLI 대체(스크린샷만 가능):
```bash
npx -y playwright@1.65.0-alpha-2026-10-30 screenshot --browser chromium \
  --viewport-size "1400,900" --wait-for-timeout 6000 http://127.0.0.1:5001 <스크래치패드>/home.png
```
찍은 PNG는 Read 도구로 열어 눈으로 확인한다.

## 4. 보고

- 결과보고서 "테스트 결과"에 API 실측값과 화면 확인 결과를 분리해서 적는다
- 장 마감·주말이면 1D 수치가 안 바뀌는 게 정상임을 명시
- 스크린샷은 스크래치패드에 두고, 경로는 전체 절대경로로 안내
