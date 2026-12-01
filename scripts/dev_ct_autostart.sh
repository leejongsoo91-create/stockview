#!/usr/bin/env bash
# 개발 CT 부팅 뒤 작업 공간 자동 준비 (11-30, 결정 010) — systemd sv-dev-autostart.service가 부른다.
#   ⓪ herdr 서버가 없으면 띄움 — 작업 PC herdr의 🛠 개발 서버 연결이 먼저 붙으면 그쪽이 띄우므로 따로 서비스로 두지 않는다(겹치면 실패 반복)
#   ① herdr 작업 공간 "stockview"에 메인(🤖 Claude) · QA(🔍 QA · 🔧 명령) · 서버(🖥 개발 서버 기록 · 📋 집서버 오류) 탭, "홈서버" 공간이 있게 (없는 것만 만듦)
#   ② 🖥 창: 개발 서버(stockview.service) 기록을 실시간으로
#   ③ 🤖 창: Claude를 직전 대화를 이어서(--continue, 없으면 새로) Remote Control로 켬 → 휴대폰 Claude 앱에서 바로 붙음.
#      (켜져 있는 Claude는 건드리지 않음 · 공간이 닫혀 창만 없어졌으면 창을 만들고 돌던 Claude에 다시 붙음 · 🔍 QA 창은 logs/qa_session_id 대화)
#      herdr가 재부팅 전 Claude를 되살려 놓았으면(--resume) 끄고 새로 켠다 — 되살린 Claude는 이전 원격 연결을 잇다가 실패(code 4090)하고
#      /remote-control을 보내도 준비 전이면 사라져서(11-30 재부팅 시험 3번). 부팅 직후라 대화 중인 Claude는 없다
#   herdr는 부팅 뒤 창을 스스로 복원한다 — 복원이 끝난 뒤(창 수가 멈춘 뒤) 없는 창만 만든다(11-30 재부팅 시험에서 겹쳐 생김)
# 손으로 다시 하려면: bash scripts/dev_ct_autostart.sh   기록: logs/dev_ct_autostart.log
# 개발 CT 전용 — 작업 PC는 scripts/herdr_autostart.sh
cd "$(dirname "$0")/.." || exit 1
DIR="$PWD"
mkdir -p logs
LOG="${SV_AUTOSTART_LOG:-$DIR/logs/dev_ct_autostart.log}"   # SV_LAYOUT_ONLY=1 이면 창만 맞추고 끝 (분리된 herdr에서 시험할 때)
log() { echo "$(date '+%m-%d %H:%M:%S') $*" >>"$LOG"; }
export HERDR_SOCKET_PATH="${HERDR_SOCKET_PATH:-$HOME/.config/herdr/herdr.sock}"
export PATH="$HOME/.local/bin:/usr/local/bin:$PATH"
RC_NAME="StockView 개발"

# 창 이름들 — 배치 (11-30 사용자 확정). 🔍 QA는 logs/qa_session_id가 있을 때만
QAID="$(cat logs/qa_session_id 2>/dev/null)"
WANT=('🤖 Claude' '🔧 명령 — 개발 CT 입력' '🖥 개발 서버 기록' '📋 집서버 오류' '📊 집서버감시' '📜 집서버 로그')
[ -n "$QAID" ] && WANT+=('🔍 QA')

# herdr가 꺼질 때 창이 먼저 닫히면 줄어든 배치가 저장된다 (12-02 01:32 재부팅: 7개 중 4개만 복원, 분리된 herdr로 재현)
#   → 켜기 전에 저장된 배치를 보고, 창이 빠졌으면 다 있는 가장 최근 사본(session-snapshots)으로 되돌린다. 원본은 session.json.short로 남김
restore_layout() {
  python3 - "${XDG_CONFIG_HOME:-$HOME/.config}/herdr" "${WANT[@]}" <<'PY'
import glob,json,os,shutil,sys
d,want=sys.argv[1],set(sys.argv[2:])
def miss(f):
    try: return want-{p.get('label') for w in json.load(open(f))['workspaces'] for t in w['tabs'] for p in t['panes'].values()}
    except Exception: return want
cur=os.path.join(d,'session.json')
if not os.path.exists(cur) or not miss(cur): sys.exit(0)
for f in sorted(glob.glob(os.path.join(d,'session-snapshots','*.json')),key=os.path.getmtime,reverse=True):
    if not miss(f):
        lost=' / '.join(sorted(miss(cur)))
        shutil.copy2(cur,cur+'.short'); shutil.copy2(f,cur+'.new'); os.replace(cur+'.new',cur)
        print('저장된 배치에 빠진 창이 있어('+lost+') 사본으로 되돌림: '+os.path.basename(f)); break
else: print('저장된 배치에 빠진 창이 있지만 다 있는 사본이 없음 — 켠 뒤 만듦')
PY
}
if ! herdr workspace list >/dev/null 2>&1; then
  M="$(restore_layout 2>&1)"; [ -n "$M" ] && log "$M"
  (cd "$DIR" && setsid env -u KEEP_NAME herdr server >/dev/null 2>&1 &) && log "herdr 서버 띄움"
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
  P="$(echo "$R" | json "print(d['result']['root_pane']['pane_id'])")"
  herdr pane rename "$P" "🤖 Claude" >/dev/null; herdr tab rename "$(echo "$R" | json "print(d['result']['root_pane']['tab_id'])")" 메인 >/dev/null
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
# 이름 붙은 메인 창이 없으면 '메인' 탭에 새로 만든다 — 첫 창을 메인으로 삼지 않는다 (12-02 QA 창이 메인이 된 일)
C="$(ensure '🤖 Claude' 메인 right)"
Q=""; [ -n "$QAID" ] && Q="$(ensure '🔍 QA' '🔍 QA (StockView QA)' right)"   # logs/qa_session_id가 있을 때만
ensure '🔧 명령 — 개발 CT 입력' '🔍 QA (StockView QA)' right >/dev/null
S="$(ensure '🖥 개발 서버 기록' '🖥 서버 기록·집서버 오류' down)"
E="$(ensure '📋 집서버 오류' '🖥 서버 기록·집서버 오류' down)"

run() { [ -n "$SV_LAYOUT_ONLY" ] || start "$@"; }
run "$S" "journalctl -fu stockview -o short-iso --no-hostname -n 30" "🖥 서버 기록 시작"
run "$E" "python3 scripts/home_view.py errors" "📋 집서버 오류 시작"

HW="$(herdr workspace list | json "print(next((w['workspace_id'] for w in d['result']['workspaces'] if w.get('label')=='홈서버'),''))")"
if [ -z "$HW" ]; then
  R="$(herdr workspace create --label 홈서버 --cwd "$DIR" --no-focus)"
  HW="$(echo "$R" | json "print(d['result']['workspace']['workspace_id'])")"
  herdr pane rename "$(echo "$R" | json "print(d['result']['root_pane']['pane_id'])")" "📊 집서버감시" >/dev/null
  log "작업 공간 홈서버 새로 만듦 ($HW)"
fi
for L in '📊 집서버감시' '📜 집서버 로그'; do   # 둘 중 하나만 없어도 남은 창 옆에 만든다
  [ -n "$(pane "$L" "$HW")" ] && continue
  B="$(herdr pane list --workspace "$HW" | json "print(d['result']['panes'][0]['pane_id'])")"
  N="$(herdr pane split --pane "$B" --direction right --cwd "$DIR" --no-focus | json "print(d['result']['pane']['pane_id'])")"
  [ -n "$N" ] && herdr pane rename "$N" "$L" >/dev/null && log "창 만듦: $L ($N, 홈서버)"
done
# 창 검사 — 빠진 것이 있으면 기록에 ⚠️
HAVE="$(herdr pane list | json "print('\n'.join(p.get('label') or '' for p in d['result']['panes']))")"; MISS=""
for L in "${WANT[@]}"; do [ "$(grep -cxF -- "$L" <<<"$HAVE")" = 1 ] || MISS="$MISS [$L]"; done
if [ -z "$MISS" ]; then log "✅ 창 검사 ${#WANT[@]}/${#WANT[@]}"; else log "⚠️ 창 검사 — 없거나 겹침:$MISS"; fi
run "$(pane '📊 집서버감시' "$HW")" "python3 scripts/home_view.py status" "📊 집서버감시 시작"
run "$(pane '📜 집서버 로그' "$HW")" "python3 scripts/home_view.py logs" "📜 집서버 로그 시작"
[ -n "$SV_LAYOUT_ONLY" ] && exit 0

# Claude는 keep_claude.sh(dtach)로 창과 떼어 실행한다 — 공간을 닫아도 계속 돌고, 다시 돌리면 그 화면에 붙는다 (12-01)
on() { # $1=명령줄에 든 글자 → 그 Claude가 도는가 (붙는 화면인 dtach와 셸은 빼고)
  local d; for d in /proc/[0-9]*; do
    [ "$(cat "$d/comm" 2>/dev/null)" = claude ] && [ "$(basename "$(readlink "$d/exe" 2>/dev/null)")" != dtach ] &&
      tr '\0' ' ' <"$d/cmdline" 2>/dev/null | LC_ALL=C grep -qF -- "$1" && return 0
  done; return 1
}
keep() { # $1=이름 $2=창 $3=알아볼 글자 $4=명령 $5=기록
  if bash scripts/keep_claude.sh --alive "$1"; then start "$2" "cd $DIR && bash scripts/keep_claude.sh $1 -" "$5 — 돌고 있는 Claude에 다시 붙음"
  elif on "$3"; then log "그대로 둠(이미 켜져 있음): $5"   # dtach 없이 켜진 것
  else start "$2" "cd $DIR && bash scripts/keep_claude.sh $1 $(printf %q "$4")" "$5" 20; fi
}
# herdr가 재부팅 전 Claude를 되살렸으면 끈다 — 원격 연결이 안 살아남(11-30). herdr 설정 resume_agents_on_restore=false면 할 일 없음.
#   부팅 10분 안 · Claude가 부른 것이 아닐 때 · dtach로 돌고 있는 것이 없을 때만 (켜져 있는 대화를 끄지 않게)
if [ -z "$CLAUDECODE" ] && awk "{exit !(\$1<600)}" /proc/uptime && ! pgrep -u "$(id -u)" -x dtach >/dev/null && pgrep -u "$(id -u)" -x claude >/dev/null; then
  pkill -u "$(id -u)" -x claude
  for _ in $(seq 1 15); do pgrep -u "$(id -u)" -x claude >/dev/null || break; sleep 1; done
  log "🤖 herdr가 되살린 Claude를 끔 (원격 연결이 안 살아나서)"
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
keep main "$C" "--remote-control $RC_NAME" \
  "claude ${MAIN:+--resume $MAIN} --remote-control \"$RC_NAME\" || [ \$? -gt 128 ] || claude --remote-control \"$RC_NAME\"" \
  "🤖 Claude 시작 — 직전 대화(${MAIN:-새 대화}) 이어서, Remote Control: $RC_NAME"

if [ -n "$Q" ]; then
  if [ -f "$PROJ/$QAID.jsonl" ]; then QC="STOCKVIEW_PANE=QA claude --resume $QAID --remote-control 'StockView QA'"; else QC="QA_SESSION=$QAID bash scripts/qa_agent.sh"; fi
  keep qa "$Q" "$QAID" "$QC" "🔍 QA 시작 ($QAID)"
fi
