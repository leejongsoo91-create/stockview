#!/usr/bin/env bash
# Claude를 herdr 창과 떼어 놓고(dtach) 실행한다 (12-01) — 공간·탭·창을 실수로 닫아도 Claude는 계속 돈다.
#   12-01 02:02에 herdr 공간이 닫히며 메인·QA Claude가 같이 꺼진 일 때문. dev_ct_autostart.sh가 부른다.
# 사용: bash scripts/keep_claude.sh <이름> '<명령>'   이름이 이미 돌고 있으면 명령은 무시하고 그 화면에 붙는다
#       bash scripts/keep_claude.sh --alive <이름>    돌고 있으면 0
# - 붙는 프로그램 이름을 claude로 보이게 한다(바로 가기) — herdr는 창의 앞 프로그램 이름으로 Claude를 알아봄
# - 다시 붙을 때 화면을 새로 그리게 Ctrl+L을 보낸다(-r ctrl_l, winch는 크기가 같으면 안 그려짐 — 12-01 시험)
# - dtach가 없으면 예전처럼 창에서 바로 실행
# 안의 Claude가 끝나면(/exit) dtach도 끝나고 창은 셸로 돌아온다. 떼는 키(Ctrl+\)는 꺼 둠
RUN="${KEEP_DIR:-$HOME/.local/state/sv-dtach}"
LINK="$HOME/.local/lib/sv-dtach/claude"
alive() {  # 소켓에 실제로 붙는가 (파일만 남은 것은 죽은 것)
  [ -S "$RUN/$1.sock" ] && python3 -I -c "import socket,sys;s=socket.socket(socket.AF_UNIX);s.settimeout(3);s.connect(sys.argv[1])" "$RUN/$1.sock" 2>/dev/null
}
if [ "$1" = --alive ]; then alive "$2"; exit; fi
NAME="$1"; CMD="$2"
[[ "$NAME" =~ ^[a-z0-9_-]+$ ]] && [ -n "$CMD" ] || { echo "사용: bash scripts/keep_claude.sh <이름> '<명령>'"; exit 2; }
command -v dtach >/dev/null || { echo "dtach가 없어 창에서 바로 실행합니다"; exec bash -c "$CMD"; }
mkdir -p -m 700 "$RUN" && mkdir -p "$(dirname "$LINK")" && ln -sfn "$(command -v dtach)" "$LINK"
if ! alive "$NAME"; then
  rm -f "$RUN/$NAME.sock"
  KEEP_NAME="$NAME" dtach -n "$RUN/$NAME.sock" -E -r ctrl_l bash -c "$CMD" || exit 1
  for _ in 1 2 3 4 5; do alive "$NAME" && break; sleep 0.2; done
fi
# Ctrl+Z를 눌러도 화면이 멈추지 않게 (12-02 — 멈춘 메인 뒤에서 claude가 새로 켜져 대화가 둘이 된 일)
#   dtach의 -z는 Ctrl+Z를 Claude에게 넘겨 Claude가 멈출 수 있어 안 씀. TSTP를 무시하면 Claude에 닿지 않고 화면만 다시 그린다
#   붙는 쪽에만 건다 (위에서 켠 Claude는 그대로)
trap '' TSTP
exec "$LINK" -a "$RUN/$NAME.sock" -E -r ctrl_l
