#!/usr/bin/env bash
# 개발 CT 부팅 뒤 작업 공간 자동 준비 (11-30, 결정 010) — systemd sv-dev-autostart.service가 부른다.
#   ⓪ herdr 서버가 없으면 띄움 — 작업 PC herdr의 🛠 개발 서버 연결이 먼저 붙으면 그쪽이 띄우므로 따로 서비스로 두지 않는다(겹치면 실패 반복)
#   ① herdr 작업 공간 "stockview"에 메인(🤖 Claude) · QA(🔍 QA · 🔧 명령) · 서버(🖥 개발 서버 기록 · 📋 집서버 오류) 탭, "홈서버" 공간이 있게 (없는 것만 만듦)
#   ② 🖥 창: 개발 서버(stockview.service) 기록을 실시간으로
#   ③ 🤖 창: Claude를 직전 대화를 이어서(--continue, 없으면 새로) Remote Control로 켬 → 휴대폰 Claude 앱에서 바로 붙음.
#      (부팅 10분 뒤에 손으로 돌리면 켜져 있는 Claude는 건드리지 않음 · 🔍 QA 창은 logs/qa_session_id 대화를 이어감)
#      herdr가 재부팅 전 Claude를 되살려 놓았으면(--resume) 끄고 새로 켠다 — 되살린 Claude는 이전 원격 연결을 잇다가 실패(code 4090)하고
#      /remote-control을 보내도 준비 전이면 사라져서(11-30 재부팅 시험 3번). 부팅 직후라 대화 중인 Claude는 없다
#   herdr는 부팅 뒤 창을 스스로 복원한다 — 복원이 끝난 뒤(창 수가 멈춘 뒤) 없는 창만 만든다(11-30 재부팅 시험에서 겹쳐 생김)
# 손으로 다시 하려면: bash scripts/dev_ct_autostart.sh   기록: logs/dev_ct_autostart.log
# 개발 CT 전용 — 작업 PC는 scripts/herdr_autostart.sh
cd "$(dirname "$0")/.." || exit 1
DIR="$PWD"
mkdir -p logs
LOG="$DIR/logs/dev_ct_autostart.log"
log() { echo "$(date '+%m-%d %H:%M:%S') $*" >>"$LOG"; }
export HERDR_SOCKET_PATH="${HERDR_SOCKET_PATH:-$HOME/.config/herdr/herdr.sock}"
export PATH="$HOME/.local/bin:/usr/local/bin:$PATH"
RC_NAME="StockView 개발"

if ! herdr workspace list >/dev/null 2>&1; then
  (cd "$DIR" && setsid herdr server >/dev/null 2>&1 &) && log "herdr 서버 띄움"
fi
for _ in $(seq 1 30); do herdr workspace list >/dev/null 2>&1 && break; sleep 2; done   # 서버가 응답할 때까지
herdr workspace list >/dev/null 2>&1 || { log "herdr 서버에 연결 못 함 — 중단"; exit 1; }
prev=-1; same=0
for _ in $(seq 1 30); do   # 창 복원이 끝날 때까지 (창 수가 3번 연속 같으면 끝난 것으로)
  n="$(herdr pane list 2>/dev/null | python3 -c "import json,sys;print(len(json.load(sys.stdin)['result']['panes']))" 2>/dev/null || echo 0)"
  if [ "$n" = "$prev" ] && [ "$n" != 0 ]; then same=$((same+1)); [ $same -ge 3 ] && break; else same=0; fi
  prev="$n"; sleep 2
done
sleep 3

json() { local c="$1"; shift; python3 -c "import json,sys;d=json.load(sys.stdin);$c" "$@"; }   # 뒤 인자는 sys.argv[1:]로
WS="$(herdr workspace list | json "print(next((w['workspace_id'] for w in d['result']['workspaces'] if w.get('label')=='stockview'),''))")"
if [ -z "$WS" ]; then
  R="$(herdr workspace create --label stockview --cwd "$DIR")"
  WS="$(echo "$R" | json "print(d['result']['workspace']['workspace_id'])")"
  log "작업 공간 stockview 새로 만듦 ($WS)"
fi
pane() {  # $1=창 이름 $2=공간(기본 stockview) → pane_id
  herdr pane list --workspace "${2:-$WS}" | json "print(next((p['pane_id'] for p in d['result']['panes'] if p.get('label')==sys.argv[1]),''))" "$1"
}
tab_id() { herdr tab list | json "print(next((t['tab_id'] for t in d['result']['tabs'] if t.get('label')==sys.argv[1] and t['workspace_id']==sys.argv[2]),''))" "$1" "$WS"; }
last_pane() { herdr pane list --workspace "$WS" | json "print(next((p['pane_id'] for p in reversed(d['result']['panes']) if p.get('tab_id')==sys.argv[1]),''))" "$1"; }
ensure() {  # $1=창 이름 $2=탭 이름 $3=나눌 방향 → pane_id (있으면 그대로, 없으면 그 탭에 나눠 만들고 탭도 없으면 탭부터)
  local p t
  p="$(pane "$1")"
  if [ -z "$p" ]; then
    t="$(tab_id "$2")"
    if [ -n "$t" ]; then
      p="$(herdr pane split --pane "$(last_pane "$t")" --direction "$3" --cwd "$DIR" --no-focus | json "print(d['result']['pane']['pane_id'])")"
    else
      herdr tab create --workspace "$WS" --cwd "$DIR" --label "$2" --no-focus >/dev/null
      p="$(last_pane "$(tab_id "$2")")"
    fi
    [ -n "$p" ] && herdr pane rename "$p" "$1" >/dev/null && log "창 만듦: $1 ($p, 탭 $2)"
  fi
  echo "$p"
}
idle() {  # 셸만 떠 있는 창인가 — 프로그램이 도는 창에는 명령을 넣지 않는다 (11-30 켜진 Claude에 글자로 들어간 일)
  [ -n "$1" ] && herdr pane process-info --pane "$1" 2>/dev/null | json "i=d['result']['process_info'];f=i['foreground_processes'];sys.exit(0 if f and all(x['pid']==i['shell_pid'] and x['name'] in ('bash','sh') for x in f) else 1)" 2>/dev/null
}
start() {  # $1=창 $2=명령 $3=기록 $4=기다릴 초(기본 0) — 쉬는 창에서만
  local i; for i in $(seq 1 "${4:-0}"); do idle "$1" && break; sleep 1; done   # 끈 직후 셸로 돌아오는 시간
  if idle "$1"; then herdr pane run "$1" "$2" >/dev/null && log "$3"; else log "건너뜀(이미 도는 중이거나 창 없음): $3"; fi
}

# 배치 (11-30 사용자 확정): 메인(🤖) / QA(🔍 · 🔧) / 서버(🖥 · 📋) + 홈서버 공간(📊 · 📜)
C="$(pane '🤖 Claude')"
if [ -z "$C" ]; then   # 이름 붙은 창이 없으면 첫 창을 Claude 창으로
  C="$(herdr pane list --workspace "$WS" | json "print(d['result']['panes'][0]['pane_id'])")"
  herdr pane rename "$C" "🤖 Claude" >/dev/null
fi
QAID="$(cat logs/qa_session_id 2>/dev/null)"
Q=""; [ -n "$QAID" ] && Q="$(ensure '🔍 QA' '🔍 QA (StockView QA)' right)"   # logs/qa_session_id가 있을 때만
ensure '🔧 명령 — 개발 CT 입력' '🔍 QA (StockView QA)' right >/dev/null
S="$(ensure '🖥 개발 서버 기록' '🖥 서버 기록·집서버 오류' down)"
E="$(ensure '📋 집서버 오류' '🖥 서버 기록·집서버 오류' down)"

start "$S" "journalctl -fu stockview -o short-iso --no-hostname -n 30" "🖥 서버 기록 시작"
start "$E" "python3 scripts/home_view.py errors" "📋 집서버 오류 시작"

HW="$(herdr workspace list | json "print(next((w['workspace_id'] for w in d['result']['workspaces'] if w.get('label')=='홈서버'),''))")"
if [ -z "$HW" ]; then
  R="$(herdr workspace create --label 홈서버 --cwd "$DIR" --no-focus)"
  HW="$(echo "$R" | json "print(d['result']['workspace']['workspace_id'])")"
  H1="$(echo "$R" | json "print(d['result']['root_pane']['pane_id'])")"
  H2="$(herdr pane split --pane "$H1" --direction right --cwd "$DIR" --no-focus | json "print(d['result']['pane']['pane_id'])")"
  herdr pane rename "$H1" "📊 집서버감시" >/dev/null; herdr pane rename "$H2" "📜 집서버 로그" >/dev/null
  log "작업 공간 홈서버 새로 만듦 ($HW)"
fi
start "$(pane '📊 집서버감시' "$HW")" "python3 scripts/home_view.py status" "📊 집서버감시 시작"
start "$(pane '📜 집서버 로그' "$HW")" "python3 scripts/home_view.py logs" "📜 집서버 로그 시작"

# 켜져 있는 Claude는 부팅 직후(10분 안)에만 끈다 — 손으로 돌리면 대화 중인 Claude를 끌 수 있어서(11-30 실제로 겪음)
RUN=1
if pgrep -u "$(id -u)" -x claude >/dev/null; then
  if [ -z "$CLAUDECODE" ] && awk "{exit !(\$1<600)}" /proc/uptime; then   # Claude가 직접 부른 것이면 끄지 않음(자기 자신을 끄게 됨)
    pkill -u "$(id -u)" -x claude
    for _ in $(seq 1 15); do pgrep -u "$(id -u)" -x claude >/dev/null || break; sleep 1; done
    if pgrep -u "$(id -u)" -x claude >/dev/null; then RUN=0; log "⚠️ 되살아난 Claude가 안 꺼져서 건드리지 않음"; else log "🤖 herdr가 되살린 Claude를 끔 (원격 연결이 안 살아나서)"; fi
  else
    RUN=0; log "켜져 있는 Claude가 있어 메인 창은 그대로 둠"
  fi
fi
# 메인 창이 마지막으로 쓴 대화(logs/main_session_id — main_session.sh 훅이 메시지마다 적음)를 --resume.
#   파일 시각으로 고르면 herdr가 부팅 때 되살린 예전 대화가 '가장 최근'이 됨(11-30 재부팅 시험).
#   번호·대화 파일이 없을 때만 QA 대화를 빼고 가장 최근 것 (메인과 QA가 같은 폴더라 --continue는 안 씀)
PROJ="$HOME/.claude/projects/$(echo "$DIR" | sed 's#[^A-Za-z0-9]#-#g')"
MAIN="$(cat logs/main_session_id 2>/dev/null)"
if [ -z "$MAIN" ] || [ "$MAIN" = "$QAID" ] || [ ! -f "$PROJ/$MAIN.jsonl" ]; then
  log "⚠️ 적어 둔 메인 대화 번호를 못 씀(${MAIN:-없음}) — 가장 최근 대화로"
  MAIN="$(ls -t "$PROJ"/*.jsonl 2>/dev/null | grep -vF "${QAID:-없음}" | head -1)"; MAIN="$(basename "${MAIN:-}" .jsonl)"
fi
[ $RUN = 1 ] && start "$C" "cd $DIR && (claude ${MAIN:+--resume $MAIN} --remote-control \"$RC_NAME\" || [ \$? -gt 128 ] || claude --remote-control \"$RC_NAME\")" \
  "🤖 Claude 시작 — 직전 대화(${MAIN:-새 대화}) 이어서, Remote Control: $RC_NAME" 20

if [ -n "$Q" ] && ! pgrep -u "$(id -u)" -f -- "$QAID" >/dev/null; then
  if [ -f "$PROJ/$QAID.jsonl" ]; then QC="STOCKVIEW_PANE=QA claude --resume $QAID --remote-control 'StockView QA'"; else QC="QA_SESSION=$QAID bash scripts/qa_agent.sh"; fi
  start "$Q" "cd $DIR && $QC" "🔍 QA 시작 ($QAID)" 20
fi
