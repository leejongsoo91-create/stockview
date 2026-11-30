#!/usr/bin/env bash
# 개발 CT 부팅 뒤 작업 공간 자동 준비 (11-30, 결정 010) — systemd sv-dev-autostart.service가 부른다.
#   ⓪ herdr 서버가 없으면 띄움 — 작업 PC herdr의 🛠 개발 서버 연결이 먼저 붙으면 그쪽이 띄우므로 따로 서비스로 두지 않는다(겹치면 실패 반복)
#   ① herdr 작업 공간 "stockview"에 🤖 Claude · 🖥 개발 서버 기록 · 🔧 명령 창이 있게 (없으면 만듦)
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
pane() {  # $1=창 이름 → pane_id
  herdr pane list --workspace "$WS" | json "print(next((p['pane_id'] for p in d['result']['panes'] if p.get('label')==sys.argv[1]),''))" "$1"
}

C="$(pane '🤖 Claude')"
if [ -z "$C" ]; then   # 이름 붙은 창이 없으면 첫 창을 Claude 창으로
  C="$(herdr pane list --workspace "$WS" | json "print(d['result']['panes'][0]['pane_id'])")"
  herdr pane rename "$C" "🤖 Claude" >/dev/null
fi
S="$(pane '🖥 개발 서버 기록')"
if [ -z "$S" ]; then
  S="$(herdr pane split "$C" --direction right --ratio 0.62 --cwd "$DIR" --no-focus | json "print(d['result']['pane']['pane_id'])")"
  herdr pane rename "$S" "🖥 개발 서버 기록" >/dev/null
fi
M="$(pane '🔧 명령')"
if [ -z "$M" ]; then
  M="$(herdr pane split "$S" --direction down --ratio 0.5 --cwd "$DIR" --no-focus | json "print(d['result']['pane']['pane_id'])")"
  herdr pane rename "$M" "🔧 명령" >/dev/null
fi

if ! pgrep -u "$(id -u)" -f "journalctl -fu stockview" >/dev/null; then
  herdr pane run "$S" "journalctl -fu stockview -o short-iso --no-hostname -n 30" >/dev/null && log "🖥 서버 기록 시작"
fi
# 켜져 있는 Claude는 부팅 직후(10분 안)에만 끈다 — 손으로 돌리면 대화 중인 Claude를 끌 수 있어서(11-30 실제로 겪음)
RUN=1
if pgrep -u "$(id -u)" -x claude >/dev/null; then
  if awk "{exit !(\$1<600)}" /proc/uptime; then
    pkill -u "$(id -u)" -x claude
    for _ in $(seq 1 15); do pgrep -u "$(id -u)" -x claude >/dev/null || break; sleep 1; done
    if pgrep -u "$(id -u)" -x claude >/dev/null; then RUN=0; log "⚠️ 되살아난 Claude가 안 꺼져서 건드리지 않음"; else log "🤖 herdr가 되살린 Claude를 끔 (원격 연결이 안 살아나서)"; fi
  else
    RUN=0; log "켜져 있는 Claude가 있어 메인 창은 그대로 둠"
  fi
fi
# 메인과 QA가 같은 폴더라 --continue는 QA 대화를 이을 수 있음 → QA 대화 번호를 빼고 가장 최근 것을 --resume
QAID="$(cat logs/qa_session_id 2>/dev/null)"
PROJ="$HOME/.claude/projects/$(echo "$DIR" | sed 's#[^A-Za-z0-9]#-#g')"
MAIN="$(ls -t "$PROJ"/*.jsonl 2>/dev/null | grep -vF "${QAID:-없음}" | head -1)"; MAIN="$(basename "${MAIN:-}" .jsonl)"
[ $RUN = 1 ] && herdr pane run "$C" "cd $DIR && (claude ${MAIN:+--resume $MAIN} --remote-control \"$RC_NAME\" || [ \$? -gt 128 ] || claude --remote-control \"$RC_NAME\")" >/dev/null \
  && log "🤖 Claude 시작 — 직전 대화(${MAIN:-새 대화}) 이어서, Remote Control: $RC_NAME"

if [ -n "$QAID" ] && ! pgrep -u "$(id -u)" -f -- "$QAID" >/dev/null; then   # 🔍 QA 창(따로 탭) — logs/qa_session_id가 있을 때만
  Q="$(pane '🔍 QA')"
  if [ -z "$Q" ]; then
    herdr tab create --workspace "$WS" --cwd "$DIR" --label QA >/dev/null
    T="$(herdr tab list | json "print(next((t['tab_id'] for t in d['result']['tabs'] if t.get('label')=='QA' and t['workspace_id']==sys.argv[1]),''))" "$WS")"
    Q="$(herdr pane list --workspace "$WS" | json "print(next((p['pane_id'] for p in d['result']['panes'] if p.get('tab_id')==sys.argv[1]),''))" "$T")"
    [ -n "$Q" ] && herdr pane rename "$Q" "🔍 QA" >/dev/null
  fi
  if [ -f "$PROJ/$QAID.jsonl" ]; then QC="STOCKVIEW_PANE=QA claude --resume $QAID --remote-control 'StockView QA'"; else QC="QA_SESSION=$QAID bash scripts/qa_agent.sh"; fi
  [ -n "$Q" ] && herdr pane run "$Q" "cd $DIR && $QC" >/dev/null && log "🔍 QA 시작 ($QAID)"
fi
