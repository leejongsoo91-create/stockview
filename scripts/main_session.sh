#!/usr/bin/env bash
# 메인(🤖 Claude) 창이 지금 쓰는 대화 번호를 logs/main_session_id에 적는다 (11-30) — 재부팅 뒤 dev_ct_autostart.sh가 그 대화를 이어감.
#   UserPromptSubmit 훅(.claude/settings.json)이 메시지마다 부른다. SessionStart에는 걸지 않는다 —
#   부팅 때 herdr가 예전 대화를 잠깐 되살리는데, 그때 적으면 예전 번호로 덮이기 때문(11-30 재부팅 시험에서 예전 대화로 열림).
#   적지 않는 경우: herdr 밖 · 창 이름이 🤖 Claude가 아님(QA·보조) · STOCKVIEW_PANE 있음 · 보조 에이전트 · Claude 안에서 부른 Claude
# 훅 출력은 대화에 들어가므로 아무것도 출력하지 않고, 실패해도 대화를 막지 않는다(항상 0).
exec >/dev/null 2>&1
IN="$(cat)"
[ -z "$STOCKVIEW_PANE" ] && [ -n "$HERDR_PANE_ID$KEEP_NAME" ] || exit 0
OUT="${MAIN_SESSION_FILE:-$(cd "$(dirname "$0")/.." && pwd)/logs/main_session_id}"
export PYTHONUTF8=1
ID="$(printf '%s' "$IN" | python3 -c "
import json,re,sys
d=json.load(sys.stdin); i=d.get('session_id','')
print(i if not d.get('agent_id') and re.fullmatch(r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}',i) else '')")"
[ -n "$ID" ] || exit 0
n=0; p=$$   # 윗 프로세스에 claude가 둘 이상이면 Claude 안에서 부른 Claude
while [ "${p:-0}" -gt 1 ]; do
  [ "$(cat "/proc/$p/comm")" = claude ] && n=$((n+1))
  p="$(awk '/^PPid:/{print $2}' "/proc/$p/status")"
done
[ "$n" -le 1 ] || exit 0
if [ -n "$KEEP_NAME" ]; then [ "$KEEP_NAME" = main ] || exit 0   # keep_claude.sh로 켠 것 — 창을 다시 만들면 HERDR_PANE_ID가 옛 번호라 이름으로 본다 (12-01)
else
  LABEL="$(timeout 3 herdr pane get "$HERDR_PANE_ID" | python3 -c "import json,sys;print(json.load(sys.stdin)['result']['pane'].get('label',''))")"
  [ "$LABEL" = "🤖 Claude" ] || exit 0
fi
mkdir -p "$(dirname "$OUT")"
[ "$(cat "$OUT")" = "$ID" ] || { echo "$ID" >"$OUT.tmp.$$" && mv -f "$OUT.tmp.$$" "$OUT"; }
exit 0
