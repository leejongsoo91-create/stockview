#!/usr/bin/env python3
"""shot_hook.py — 메시지에 노트북 캡처 경로(C:\\...png·jpg)가 있으면 Claude가 읽기 전에 받아 온다 (12-07)

Claude Code UserPromptSubmit 훅(.claude/settings.json)이 메시지마다 부른다. 표준 입력 = 훅 JSON({"prompt": ...}).
경로가 없으면 아무것도 출력하지 않는다. 있으면 ~/.local/bin/laptop-shot으로 그 그림만 받아 logs/shots/에 두고
「📷 캡처 받음: <서버 경로>」 또는 「📷 못 받음: <이유>」를 출력 → Claude에게 메시지와 함께 전달된다.
이유: 메모만으로는 받아 오기를 깜빡해 사용자에게 여러 번 되물음(12-07).
"""
import json
import os
import re
import subprocess
import sys

TOOL = os.path.expanduser("~/.local/bin/laptop-shot")
# "C:\Users\...\스크린샷 2026-12-07 084403.png" — 따옴표 있든 없든, 이름에 띄어쓰기 허용
PAT = re.compile(r'[A-Za-z]:\\[^"\n<>|?*]*?\.(?:png|jpe?g)', re.I)


def main() -> None:
    try:
        prompt = json.load(sys.stdin).get("prompt") or ""
    except Exception:
        return
    paths = list(dict.fromkeys(m.group(0).strip() for m in PAT.finditer(prompt)))[:4]
    if not paths or not os.path.exists(TOOL):
        return
    out = []
    for p in paths:
        try:
            r = subprocess.run([TOOL, p], capture_output=True, text=True, timeout=30)
            line = (r.stdout.strip().splitlines() or [""])[-1]
            if r.returncode == 0 and line:
                out.append(f"📷 캡처 받음: {line.rsplit(' ', 1)[0]} — 바로 Read로 열어 볼 것")
            else:
                why = (r.stderr.strip().splitlines() or ["알 수 없음"])[-1]
                out.append(f"📷 못 받음 ({p}): {why} — 사용자에게 「이미지를 대화창에 붙여 주세요」 한 줄만 안내")
        except Exception as e:
            out.append(f"📷 못 받음 ({p}): {type(e).__name__} — 이미지를 대화창에 붙여 달라고 한 줄만 안내")
    print("\n".join(out))


if __name__ == "__main__":
    main()
