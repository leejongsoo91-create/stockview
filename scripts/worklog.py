#!/usr/bin/env python3
"""StockView 작업 기록을 대시보드 개발 관리 보드(/api/dev-log)로 전송하는 CLI.

표준 라이브러리만 사용하며, 기록 실패가 본 작업을 막지 않도록 exit 0을 유지한다.
(잘못된 칸·번호 등 사용 오류만 exit 2.)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "api" / "stock-log-secret.txt"
DEFAULT_LOG_DIR = REPO_ROOT / "logs"

KST = timezone(timedelta(hours=9))
REQUEST_TIMEOUT_SEC = 5

VALID_SECTIONS = (
    "아이디어",
    "결정 대기",
    "할 일",
    "진행 중",
    "확인 대기",
    "완료",
    "보류",
)
VALID_PRIORITIES = ("높음", "보통", "낮음")
VALID_AGENTS = ("lead", "review", "qa", "devops")
VALID_KINDS = ("plan", "edit", "test", "review", "commit", "deploy", "check")
VALID_LOG_STATUSES = ("running", "pass", "fail", "info")

WORK_KEY_RE = re.compile(r"^(?:보고서\d+(?:-\d+)?|수정-\d{8}-\d+)$")
CARD_KEY_RE = re.compile(r"^(?:보고서\d+(?:-\d+)?|수정-\d{8}-\d+|주식-\d+|new)$")

SECRET_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9_-])"
    r"(?:sk-|ghp_|gho_|ghu_|ghs_|ghr_|github_pat_|xox[baprs]-|AIza|AKIA)"
    r"[A-Za-z0-9_-]{4,}"
)
LONG_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9]{41,}(?![A-Za-z0-9])")

SECURITY_KEYWORDS = ("auth", "access", "login", "secret")
CONFIG_FILES = {"CLAUDE.md", ".gitignore", "requirements.txt"}
REJECT_STATUS_CODES = {400, 401, 403}


def now_kst_iso() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


def get_config_path() -> Path | None:
    if "STOCK_LOG_FILE" in os.environ:
        raw = os.environ["STOCK_LOG_FILE"].strip()
        return Path(raw) if raw else None
    return DEFAULT_CONFIG_PATH


def get_log_dir() -> Path:
    raw = os.environ.get("STOCK_LOG_DIR", "").strip()
    if raw:
        return Path(raw)
    return DEFAULT_LOG_DIR


def load_config() -> tuple[str, str] | None:
    """설정 파일에서 (secret, url)을 읽는다. 없거나 비어 있으면 None."""
    path = get_config_path()
    if path is None or not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    secret, url = lines[0], lines[1]
    if not secret or not url:
        return None
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return secret, url


def mask_secrets(text: str, secret: str = "") -> str:
    """비밀처럼 보이는 문자열과 설정 비밀 값을 [가림]으로 치환한다."""
    out = text
    if secret:
        out = out.replace(secret, "[가림]")
    out = SECRET_PREFIX_RE.sub("[가림]", out)
    out = LONG_TOKEN_RE.sub("[가림]", out)
    return out


def sanitize_message(text: str, secret: str = "") -> str:
    """출력·로그용 메시지에서 비밀 값과 줄바꿈을 제거한다."""
    cleaned = " ".join(text.split())
    if secret:
        cleaned = cleaned.replace(secret, "[가림]")
    cleaned = SECRET_PREFIX_RE.sub("[가림]", cleaned)
    cleaned = LONG_TOKEN_RE.sub("[가림]", cleaned)
    return cleaned[:200]


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def record_pending(log_dir: Path, body: dict[str, Any]) -> None:
    append_jsonl(
        log_dir / "worklog-pending.jsonl",
        {"ts": now_kst_iso(), "body": body},
    )


def record_rejected(
    log_dir: Path, body: dict[str, Any], status: int, error: str
) -> None:
    append_jsonl(
        log_dir / "worklog-rejected.jsonl",
        {"ts": now_kst_iso(), "body": body, "status": status, "error": error},
    )


def validate_work_key(value: str) -> str:
    if not WORK_KEY_RE.match(value):
        print(
            f"오류: 잘못된 작업 번호 형식입니다: {value!r} "
            "(예: 보고서3, 보고서3-1, 수정-20261218-1)",
            file=sys.stderr,
        )
        sys.exit(2)
    return value


def validate_card_key(value: str) -> str:
    if not CARD_KEY_RE.match(value):
        print(
            f"오류: 잘못된 카드 번호 형식입니다: {value!r} "
            "(예: 보고서3, 주식-3, 수정-20261218-1, new)",
            file=sys.stderr,
        )
        sys.exit(2)
    return value


def validate_section(value: str) -> str:
    if value not in VALID_SECTIONS:
        allowed = " · ".join(VALID_SECTIONS)
        print(
            f"오류: 잘못된 칸 이름입니다: {value!r} (허용: {allowed})",
            file=sys.stderr,
        )
        sys.exit(2)
    return value


def extract_dest_path(path: str) -> str:
    """git numstat의 rename 표기({a => b}, a => b)에서 최종 경로를 추출한다."""
    if " => " not in path:
        return path
    m = re.search(r"\{[^{}]* => ([^{}]*)\}", path)
    if m:
        replaced = re.sub(r"\{[^{}]* => ([^{}]*)\}", m.group(1), path)
        return replaced.replace("//", "/").lstrip("/")
    return path.split(" => ")[-1].strip()


def classify_areas(paths: list[str]) -> list[str]:
    areas: list[str] = []

    def add(area: str) -> None:
        if area not in areas:
            areas.append(area)

    for raw_path in paths:
        p = extract_dest_path(raw_path).lstrip("/")
        while p.startswith("./"):
            p = p[2:]
        if p in CONFIG_FILES or p.startswith(".claude/"):
            add("설정")
        else:
            if p.startswith("static/") or p.startswith("templates/"):
                add("화면")
            if p.startswith("data/"):
                add("데이터")
            if p.startswith("docs/") or p.endswith(".md"):
                add("문서")
            if p.startswith("scripts/"):
                add("개발도구")
            if "/" not in p and p.endswith(".py"):
                add("데이터")

        lower_p = p.lower()
        if any(kw in lower_p for kw in SECURITY_KEYWORDS):
            add("보안")

    return areas


def run_git(args: list[str]) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", *args],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout
    except (subprocess.CalledProcessError, OSError):
        return None


def build_commit_payload(work_key: str, rev: str) -> dict[str, Any] | None:
    full_hash_out = run_git(["rev-parse", "--verify", f"{rev}^{{commit}}"])
    if not full_hash_out:
        print(f"경고: 커밋을 찾을 수 없습니다 ({rev}) — 건너뜀", file=sys.stderr)
        return None
    full_hash = full_hash_out.strip()

    numstat_out = run_git(["show", "--numstat", "--format=", full_hash])
    if numstat_out is None:
        print(f"경고: 커밋 파일 목록 조회 실패 ({rev}) — 건너뜀", file=sys.stderr)
        return None

    files: list[dict[str, Any]] = []
    paths: list[str] = []
    for line in numstat_out.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        added_s, removed_s, path = parts
        added = 0 if added_s == "-" else int(added_s)
        removed = 0 if removed_s == "-" else int(removed_s)
        files.append({"path": path, "added": added, "removed": removed})
        paths.append(path)

    body_out = run_git(["show", "-s", "--format=%b", full_hash]) or ""
    change_lines = [
        line.strip()
        for line in body_out.splitlines()
        if line.lstrip().startswith("- ")
    ]

    return {
        "type": "work",
        "work_key": work_key,
        "commits": [full_hash],
        "files": files,
        "areas": classify_areas(paths),
        "changes": "\n".join(change_lines),
    }


def parse_error_detail(raw_bytes: bytes, secret: str) -> str:
    text = raw_bytes.decode("utf-8", errors="replace").strip()
    if not text:
        return ""
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            err = obj.get("error") or obj.get("message") or obj.get("code")
            if isinstance(err, str) and err.strip():
                return sanitize_message(err, secret)
    except json.JSONDecodeError:
        pass
    return sanitize_message(text, secret)


def post_payload(
    url: str, secret: str, body: dict[str, Any]
) -> tuple[str, int | None, str]:
    """POST 전송을 시도한다.

    반환: (outcome, status_code, detail)
      outcome: "ok" | "rejected" | "pending"
    """
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "x-dev-log-secret": secret,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SEC) as resp:
            status = getattr(resp, "status", 200)
            _ = resp.read()
            return ("ok", status, "OK")
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            raw = exc.read()
        except OSError:
            raw = b""
        detail = parse_error_detail(raw, secret)
        if status in REJECT_STATUS_CODES:
            return ("rejected", status, detail)
        return ("pending", status, detail)
    except (TimeoutError, socket.timeout):
        return ("pending", None, f"시간 초과 ({REQUEST_TIMEOUT_SEC}초)")
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return ("pending", None, f"시간 초과 ({REQUEST_TIMEOUT_SEC}초)")
        return ("pending", None, "연결 실패")
    except OSError:
        return ("pending", None, "연결 실패")


def format_status_line(outcome: str, status: int | None, detail: str) -> str:
    if outcome == "ok":
        return f"OK ({status or 200})"
    if status == 400:
        msg = detail or "잘못된 요청"
        return f"경고: 400 ({msg}) — rejected에 기록"
    if status == 401:
        return "경고: 401 (비밀 틀림) — rejected에 기록"
    if status == 403:
        if "project-locked" in detail:
            msg = "project-locked"
        elif "card-not-owned" in detail:
            msg = "card-not-owned"
        else:
            msg = detail or "권한 없음"
        return f"경고: 403 ({msg}) — rejected에 기록"
    if status == 500:
        if "need-sql" in detail:
            return "경고: 500 (need-sql — 대시보드 SQL 준비 전) — pending에 쌓음"
        msg = detail or "서버 오류"
        return f"경고: 500 ({msg}) — pending에 쌓음"
    if status is not None:
        msg = detail or "요청 실패"
        return f"경고: {status} ({msg}) — pending에 쌓음"
    return f"경고: {detail or '연결 실패'} — pending에 쌓음"


def send_or_queue(bodies: list[dict[str, Any]]) -> int:
    log_dir = get_log_dir()
    cfg = load_config()
    if cfg is None:
        for body in bodies:
            record_pending(log_dir, body)
        print("설정 없음 — 쌓아 둠")
        return 0

    secret, url = cfg
    for body in bodies:
        outcome, status, detail = post_payload(url, secret, body)
        if outcome == "ok":
            print(format_status_line(outcome, status, detail))
        elif outcome == "rejected":
            err_for_log = detail or (
                "비밀 틀림" if status == 401 else f"HTTP {status}"
            )
            record_rejected(log_dir, body, status or 400, err_for_log)
            print(format_status_line(outcome, status, detail))
        else:
            record_pending(log_dir, body)
            print(format_status_line(outcome, status, detail))
    return 0


def cmd_flush() -> int:
    log_dir = get_log_dir()
    pending_path = log_dir / "worklog-pending.jsonl"
    if not pending_path.is_file():
        print("대기 기록 없음")
        return 0

    try:
        raw_lines = pending_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        print("경고: pending 파일 읽기 실패")
        return 0

    non_empty = [line for line in raw_lines if line.strip()]
    if not non_empty:
        try:
            pending_path.unlink()
        except OSError:
            pass
        print("대기 기록 없음")
        return 0

    cfg = load_config()
    if cfg is None:
        print("설정 없음 — 쌓아 둠")
        return 0

    secret, url = cfg
    sent = 0
    rejected = 0
    remaining: list[str] = []

    for line in non_empty:
        try:
            entry = json.loads(line)
            body = entry.get("body") if isinstance(entry, dict) else None
            if not isinstance(body, dict):
                remaining.append(line)
                continue
        except json.JSONDecodeError:
            remaining.append(line)
            continue

        outcome, status, detail = post_payload(url, secret, body)
        if outcome == "ok":
            sent += 1
        elif outcome == "rejected":
            rejected += 1
            err_for_log = detail or (
                "비밀 틀림" if status == 401 else f"HTTP {status}"
            )
            record_rejected(log_dir, body, status or 400, err_for_log)
        else:
            remaining.append(line)

    if remaining:
        tmp_path = log_dir / "worklog-pending.jsonl.tmp"
        tmp_path.write_text("\n".join(remaining) + "\n", encoding="utf-8")
        os.replace(tmp_path, pending_path)
    else:
        try:
            pending_path.unlink()
        except OSError:
            pass

    print(f"flush 완료: 전송 {sent}건, 거절 {rejected}건, 남음 {len(remaining)}건")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="worklog.py",
        description="StockView 작업 기록을 대시보드 개발 관리 보드로 전송합니다.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # card
    p_card = sub.add_parser("card", help="보드 카드 생성/수정")
    p_card.add_argument("card", help="보고서<N>|수정-YYYYMMDD-N|주식-<N>|new")
    p_card.add_argument("--title", required=True, help="카드 제목")
    p_card.add_argument("--section", required=True, help="보드 칸 이름")
    p_card.add_argument("--priority", choices=VALID_PRIORITIES, help="우선순위")
    p_card.add_argument("--memo", help="메모")
    p_card.add_argument("--reason", help="사유")
    p_card.add_argument("--report", help="보고서 https 주소")

    # start
    p_start = sub.add_parser("start", help="작업 시작 기록")
    p_start.add_argument("work_key", help="작업 번호 (예: 보고서3-1)")
    p_start.add_argument("title", help="작업 제목")
    p_start.add_argument("--reason", required=True, help="작업 이유")
    p_start.add_argument("--report", help="보고서 주소")

    # commit
    p_commit = sub.add_parser("commit", help="커밋 기록 전송")
    p_commit.add_argument("work_key", help="작업 번호")
    p_commit.add_argument("commits", nargs="*", help="커밋 해시(생략 시 HEAD)")

    # done
    p_done = sub.add_parser("done", help="작업 완료 기록")
    p_done.add_argument("work_key", help="작업 번호")

    # revert
    p_revert = sub.add_parser("revert", help="작업 되돌림 기록")
    p_revert.add_argument("work_key", help="작업 번호")

    # log
    p_log = sub.add_parser("log", help="단건 작업 로그 전송")
    p_log.add_argument("agent", choices=VALID_AGENTS, help="담당 에이전트")
    p_log.add_argument("kind", choices=VALID_KINDS, help="기록 종류")
    p_log.add_argument("status", choices=VALID_LOG_STATUSES, help="상태")
    p_log.add_argument("summary", help="한 줄 요약 (최대 300자)")
    p_log.add_argument("--work", help="연결할 작업 번호")
    p_log.add_argument("--ref", help="커밋 해시 또는 https 주소")

    # flush
    sub.add_parser("flush", help="pending에 쌓인 기록 다시 보내기")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "flush":
        return cmd_flush()

    cfg = load_config()
    secret_for_mask = cfg[0] if cfg else ""

    if args.command == "card":
        card_key = validate_card_key(args.card)
        section = validate_section(args.section)
        body: dict[str, Any] = {
            "type": "card",
            "card": card_key,
            "title": args.title,
            "section": section,
        }
        if args.priority is not None:
            body["priority"] = args.priority
        if args.memo is not None:
            body["memo"] = mask_secrets(args.memo, secret_for_mask)
        if args.reason is not None:
            body["reason"] = mask_secrets(args.reason, secret_for_mask)
        if args.report is not None:
            body["report_url"] = args.report
        return send_or_queue([body])

    if args.command == "start":
        work_key = validate_work_key(args.work_key)
        body = {
            "type": "work",
            "work_key": work_key,
            "title": args.title,
            "status": "진행 중",
            "reason": mask_secrets(args.reason, secret_for_mask),
        }
        if args.report is not None:
            body["report_url"] = args.report
        return send_or_queue([body])

    if args.command == "commit":
        work_key = validate_work_key(args.work_key)
        revs = args.commits if args.commits else ["HEAD"]
        bodies: list[dict[str, Any]] = []
        for rev in revs:
            payload = build_commit_payload(work_key, rev)
            if payload is not None:
                bodies.append(payload)
        if not bodies:
            return 0
        return send_or_queue(bodies)

    if args.command == "done":
        work_key = validate_work_key(args.work_key)
        body = {
            "type": "work",
            "work_key": work_key,
            "status": "완료",
            "finished_at": now_kst_iso(),
        }
        return send_or_queue([body])

    if args.command == "revert":
        work_key = validate_work_key(args.work_key)
        body = {
            "type": "work",
            "work_key": work_key,
            "status": "되돌림",
            "finished_at": now_kst_iso(),
        }
        return send_or_queue([body])

    if args.command == "log":
        work_key = validate_work_key(args.work) if args.work is not None else None
        masked_summary = mask_secrets(args.summary, secret_for_mask)[:300]
        body = {
            "agent": args.agent,
            "kind": args.kind,
            "status": args.status,
            "summary": masked_summary,
        }
        if args.ref is not None:
            body["ref"] = args.ref
        if work_key is not None:
            body["work"] = work_key
        return send_or_queue([body])

    return 2


if __name__ == "__main__":
    # 기록 실패는 작업을 막지 않는다 — 사용 오류(exit 2)만 실패 코드, 그 밖의 뜻밖의 오류도 한 줄 경고 후 0
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"worklog 경고: 뜻밖의 오류 {type(exc).__name__} — 기록만 건너뜀", file=sys.stderr)
        sys.exit(0)
