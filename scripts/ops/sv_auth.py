"""[집 서버에 root 소유로 설치 — 결정 011·보고서10] 로그인(Authelia) 제한 관리 명령 sv-auth.

개발 CT는 `ssh sv-home auth-<명령>`으로 아래 네 가지만 부탁할 수 있다(sv-gate가 명령 전체가 정확히 같을 때만 이 파일을 부름).
값은 인자가 아니라 표준 입력 JSON으로만 받는다.

  auth-backup   /etc/authelia + /var/lib/authelia 백업(최근 10개)
  auth-status   계정 목록(아이디·이메일·이름·그룹·막힘) + 최근 30일 로그인 성공·실패 — 비밀번호 해시는 절대 출력 안 함
  auth-user     {"op": "add"|"remove"|"groups"|"reset"|"disable"|"enable", "user": 아이디, "email", "name", "groups": [...]}
  auth-config   {"op": "logo", "png_b64": ...} | {"op": "alert", "token", "chat_id"}

콘솔 전용(sv-gate에 연결하지 않음 — 집 서버 콘솔에서 root가 직접):
  python3 /usr/local/lib/sv-ops/sv_auth.py smtp-console   보내기 전용 Gmail·앱 비밀번호를 입력받아 메일 발송 + 비밀번호 잊음 켜기
  (QA70 S1: 앱 비밀번호는 그 Gmail 전체를 읽을 수 있어, 개발 CT를 거치면 개발 CT가 뚫렸을 때 보낸편지함의 재설정 링크로
   관리자 계정까지 위험 → 앱 비밀번호와 비밀번호 잊음 켜기는 콘솔에서만)
알려진 한계(QA70 S8): 메일 발송 전에는 auth-user의 return_password로 손님·가족 첫 비밀번호를 개발 CT가 받는다(관리자 것은 불가).

지키는 것
- 관리자(그룹 admins) 계정은 어떤 명령으로도 바꾸거나 지울 수 없고, 누구도 admins로 만들 수 없다. 그룹은 family·guests만.
- 설정은 지금 설정 파일에 정해진 몇 군데만 고친다(틀에 없는 곳은 못 고침 — 2단계 인증·잠금·OIDC는 손대지 않음).
- 바꾸기 전 자동 백업 → 새 파일 검사 → 통째로 교체 → 로그인 서버 상태 확인, 실패면 자동으로 되돌림.
- 계정 변경은 하루 10번까지. 변경마다 관리자 텔레그램으로 알림(알림 설정은 한 번만 쓸 수 있음 — 개발 CT가 알림을 끌 수 없게).
- 모든 호출을 /var/lib/sv-auth/log.jsonl에 남김(비밀값 제외).
시험(개발 CT): SV_AUTH_ROOT=<빈 폴더> SV_AUTH_FAKE=1 python3 scripts/ops/sv_auth.py status
"""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.parse
import urllib.request

R = os.environ.get("SV_AUTH_ROOT", "")          # 시험용 가짜 루트(설치본에선 비어 있음)
FAKE = os.environ.get("SV_AUTH_FAKE") == "1"
if (R or FAKE) and (os.geteuid() == 0 or os.path.abspath(__file__).startswith("/usr/local/lib/")):
    print(json.dumps({"ok": False, "why": "설치본에서는 시험용 환경 변수를 쓸 수 없음"}, ensure_ascii=False))   # QA70 S5
    sys.exit(2)
ETC = f"{R}/etc/authelia"
VAR = f"{R}/var/lib/authelia"
USERS = f"{ETC}/users.yml"
CONF = f"{ETC}/configuration.yml"
SECRETS = f"{ETC}/secrets"
ASSETS = f"{ETC}/assets"
DROPIN = f"{R}/etc/systemd/system/authelia.service.d/secrets.conf"
STATE = f"{R}/var/lib/sv-auth"
BACKUPS = f"{R}/root/sv-auth-backups"
ALERT = f"{STATE}/alert.json"
ALLOWED_GROUPS = {"family", "guests"}
MAX_CHANGES_PER_DAY = 10
ENV = {"AUTHELIA_SESSION_SECRET_FILE": f"{SECRETS}/session",
       "AUTHELIA_STORAGE_ENCRYPTION_KEY_FILE": f"{SECRETS}/storage",
       "AUTHELIA_IDENTITY_VALIDATION_RESET_PASSWORD_JWT_SECRET_FILE": f"{SECRETS}/jwt",
       "AUTHELIA_IDENTITY_PROVIDERS_OIDC_HMAC_SECRET_FILE": f"{SECRETS}/hmac"}


def done(obj, code=0):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(code)


def refuse(why):
    log({"refused": why})
    done({"ok": False, "why": why}, 1)


def log(entry):
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    entry = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "cmd": CMD, **entry}
    with open(f"{STATE}/log.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def read_input():
    raw = sys.stdin.read(500_000)   # PNG 300KB의 base64(약 400KB)가 들어가게
    try:
        d = json.loads(raw)
    except Exception:
        refuse("입력이 JSON이 아님")
    if not isinstance(d, dict):
        refuse("입력이 JSON 객체가 아님")
    return d


def own_authelia(path, mode=0o600):
    os.chmod(path, mode)
    if not FAKE:
        shutil.chown(path, "authelia", "authelia")


def write_atomic(path, text, mode=0o600):
    tmp = path + ".sv-new"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    own_authelia(tmp, mode)
    os.replace(tmp, path)


def healthy(wait=25):
    if FAKE:
        return True
    for _ in range(wait):
        try:
            with urllib.request.urlopen("http://127.0.0.1:9091/api/health", timeout=3) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(1)
    return False


def backup(tag="manual"):
    os.makedirs(BACKUPS, mode=0o700, exist_ok=True)
    name = f"{BACKUPS}/authelia-{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 1000000:06d}-{tag}.tgz"
    with tarfile.open(name, "w:gz") as t:
        for p in (ETC, VAR):
            if os.path.exists(p):
                t.add(p)
    os.chmod(name, 0o600)
    old = sorted(f for f in os.listdir(BACKUPS) if f.startswith("authelia-"))
    for f in old[:-10]:
        os.remove(f"{BACKUPS}/{f}")
    return os.path.basename(name)


def alert(text):
    """관리자 텔레그램 알림. 설정이 없거나 실패해도 작업은 막지 않는다(기록만)."""
    try:
        a = json.load(open(ALERT, encoding="utf-8"))
        data = urllib.parse.urlencode({"chat_id": a["chat_id"], "text": text}).encode()
        if not FAKE:
            urllib.request.urlopen(f"https://api.telegram.org/bot{a['token']}/sendMessage", data=data, timeout=15)
        return True
    except Exception as e:
        log({"alert_fail": type(e).__name__})
        return False


def load_users():
    return json.load(open(USERS, encoding="utf-8"))


def is_admin(info):
    return "admins" in (info.get("groups") or [])


def hash_random():
    """authelia가 만든 무작위 비밀번호와 해시. 비밀번호는 어디에도 저장하지 않는다."""
    if FAKE:
        return "Fake" + os.urandom(6).hex(), "$argon2id$fake"
    out = subprocess.run(["authelia", "crypto", "hash", "generate", "argon2", "--random", "--random.length", "16"],
                         capture_output=True, text=True, timeout=60).stdout
    try:
        pw = next(l.split(":", 1)[1].strip() for l in out.splitlines() if l.startswith("Random Password:"))
        dg = next(l.split(":", 1)[1].strip() for l in out.splitlines() if l.startswith("Digest:"))
    except StopIteration:
        refuse("비밀번호 해시 만들기 실패")
    if not dg.startswith("$argon2"):
        refuse("해시 모양이 이상함")
    return pw, dg


def changes_today():
    n, day = 0, time.strftime("%Y-%m-%d")
    try:
        for line in open(f"{STATE}/log.jsonl", encoding="utf-8"):
            e = json.loads(line)
            if e.get("t", "").startswith(day) and e.get("changed"):
                n += 1
    except FileNotFoundError:
        pass
    return n


# ── auth-status ──
def cmd_status():
    users = load_users().get("users", {})
    last, fails = {}, {}
    db = f"{VAR}/db.sqlite3"
    if os.path.exists(db):
        import sqlite3
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        since = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - 30 * 86400))
        try:
            for u, ok, t in con.execute("SELECT username, successful, time FROM authentication_logs WHERE time > ? ORDER BY time", (since,)):
                u = (u or "").lower()
                if ok:
                    last[u] = str(t)[:16]
                else:
                    fails[u] = fails.get(u, 0) + 1
        except sqlite3.Error as e:
            log({"db": str(e)[:80]})
    out = []
    for uid, info in sorted(users.items()):
        keys = {uid, (info.get("email") or "").lower()}
        out.append({"user": uid, "email": info.get("email"), "name": info.get("displayname"),
                    "groups": info.get("groups") or [], "disabled": bool(info.get("disabled")),
                    "last_login": max((last[k] for k in keys if k in last), default=None),
                    "fails_30d": sum(fails.get(k, 0) for k in keys)})
    done({"ok": True, "users": out, "smtp": "smtp:" in open(CONF, encoding="utf-8").read() if os.path.exists(CONF) else False,
          "alert": os.path.exists(ALERT)})


# ── auth-user ──
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,31}$")
EMAIL_RE = re.compile(r"^[a-z0-9._%+-]{1,64}@[a-z0-9.-]{1,190}\.[a-z]{2,24}$")


def cmd_user():
    d = read_input()
    op, uid = d.get("op"), str(d.get("user", "")).strip().lower()
    if op not in ("add", "remove", "groups", "reset", "disable", "enable"):
        refuse("op는 add·remove·groups·reset·disable·enable만")
    if not ID_RE.match(uid):
        refuse("아이디 형식(영소문자·숫자·._- 2~32자)")
    if changes_today() >= MAX_CHANGES_PER_DAY:
        refuse(f"오늘 계정 변경 {MAX_CHANGES_PER_DAY}번을 넘음")
    data = load_users()
    users = data.setdefault("users", {})
    same = [k for k in users if k.lower() == uid]          # QA70 S2: Authelia는 아이디 대소문자를 안 가림
    if any(is_admin(users[k]) for k in same):
        refuse("관리자 계정은 바꿀 수 없음")
    if len(same) > 1:
        refuse("대소문자만 다른 아이디가 여러 개 — 콘솔에서 정리 필요")
    if same and same[0] != uid:
        uid = same[0]
    cur = users.get(uid)
    groups = None
    if op in ("add", "groups"):
        groups = sorted({str(g) for g in (d.get("groups") or [])})
        if not groups or not set(groups) <= ALLOWED_GROUPS:
            refuse("그룹은 family·guests 중에서만(하나 이상)")
    extra = {}
    if op == "add":
        if cur or same:
            refuse("이미 있는 아이디")
        email = str(d.get("email", "")).strip().lower()
        name = str(d.get("name", "")).strip()[:40] or uid
        if not EMAIL_RE.match(email):
            refuse("이메일 형식")
        if any((u.get("email") or "").lower() == email for u in users.values()):
            refuse("이미 쓰는 이메일")
        if any(c in name for c in "\n\r\t\"\\"):
            refuse("이름에 쓸 수 없는 글자")
        pw, dg = hash_random()
        users[uid] = {"displayname": name, "email": email, "groups": groups, "password": dg}
        extra = {"password": pw} if d.get("return_password") else {}
    elif not cur:
        refuse("없는 아이디")
    elif op == "remove":
        del users[uid]
    elif op == "groups":
        cur["groups"] = groups
    elif op == "reset":
        pw, dg = hash_random()
        cur["password"] = dg
        extra = {"password": pw} if d.get("return_password") else {}
    elif op == "disable":
        cur["disabled"] = True
    elif op == "enable":
        cur.pop("disabled", None)
    # 관리자 줄이 그대로인지 한 번 더 (어떤 경로로도 바뀌면 안 됨)
    before = {k: v for k, v in load_users().get("users", {}).items() if is_admin(v)}
    after = {k: v for k, v in users.items() if is_admin(v)}
    if before != after:
        refuse("관리자 계정이 바뀌는 변경 — 거절")
    bk = backup(f"user-{op}")
    old_text = open(USERS, encoding="utf-8").read()
    write_atomic(USERS, json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    time.sleep(0 if FAKE else 2)               # users.yml은 watch로 자동 다시 읽음
    if not healthy():
        write_atomic(USERS, old_text)
        log({"op": op, "user": uid, "rolled_back": True})
        done({"ok": False, "why": "변경 뒤 로그인 서버 이상 — 되돌림", "backup": bk}, 1)
    who = users.get(uid, cur or {})
    log({"op": op, "user": uid, "groups": who.get("groups"), "changed": True})
    alert(f"🔐 StockView 로그인 계정 변경: {op} {uid} ({','.join(who.get('groups') or [])}) — 내가 한 게 아니면 바로 확인")
    done({"ok": True, "op": op, "user": uid, "backup": bk, **extra})


# ── auth-config ──
def apply_config(new_text, dropin_text=None):
    old_conf = open(CONF, encoding="utf-8").read()
    old_drop = open(DROPIN, encoding="utf-8").read() if os.path.exists(DROPIN) else None
    bk = backup("config")
    write_atomic(CONF, new_text)
    if dropin_text is not None:
        os.makedirs(os.path.dirname(DROPIN), exist_ok=True)
        with open(DROPIN, "w", encoding="utf-8") as f:
            f.write(dropin_text)
    if not FAKE:
        chk = subprocess.run(["sudo", "-u", "authelia", "env", *[f"{k}={v}" for k, v in ENV.items()],
                              *( [f"AUTHELIA_NOTIFIER_SMTP_PASSWORD_FILE={SECRETS}/smtp"] if os.path.exists(f"{SECRETS}/smtp") else []),
                              "authelia", "validate-config", "--config", CONF], capture_output=True, text=True, timeout=60, cwd="/tmp")
        bad = chk.returncode != 0 or "loaded successfully without errors" not in (chk.stdout + chk.stderr)   # QA70 S9
        if not bad:
            subprocess.run(["systemctl", "daemon-reload"], timeout=60)
            subprocess.run(["systemctl", "restart", "authelia"], timeout=120)
        if bad or not healthy(40):
            write_atomic(CONF, old_conf)
            if old_drop is not None:
                with open(DROPIN, "w", encoding="utf-8") as f:
                    f.write(old_drop)
            elif dropin_text is not None and os.path.exists(DROPIN):
                os.remove(DROPIN)                  # QA70 S4: 새로 만든 drop-in도 지움
            subprocess.run(["systemctl", "daemon-reload"], timeout=60)
            subprocess.run(["systemctl", "restart", "authelia"], timeout=120)
            log({"config_rolled_back": True, "validate": (chk.stdout + chk.stderr)[-300:]})
            done({"ok": False, "why": "설정 검사·재시작 실패 — 되돌림", "detail": (chk.stdout + chk.stderr)[-300:], "backup": bk}, 1)
    return bk


def replace_once(text, old, new, what):
    if text.count(old) != 1:
        refuse(f"설정 파일 모양이 예상과 다름({what}) — 손대지 않음")
    return text.replace(old, new)


def cmd_config():
    d = read_input()
    op = d.get("op")
    conf = open(CONF, encoding="utf-8").read()
    if op == "logo":
        try:
            png = base64.b64decode(str(d.get("png_b64", "")), validate=True)
        except Exception:
            refuse("png_b64가 base64가 아님")
        if not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) > 300_000:
            refuse("PNG(300KB 이하)만")
        os.makedirs(ASSETS, exist_ok=True)
        for fn in ("logo.png", "favicon.ico"):          # Authelia는 favicon.ico 이름으로 PNG도 받음
            with open(f"{ASSETS}/{fn}", "wb") as f:
                f.write(png)
            own_authelia(f"{ASSETS}/{fn}", 0o644)
        if "  asset_path:" not in conf:
            conf = replace_once(conf, "server:\n  address: 'tcp://127.0.0.1:9091/'\n",
                                f"server:\n  address: 'tcp://127.0.0.1:9091/'\n  asset_path: '{ASSETS}/'\n", "server")
            bk = apply_config(conf)
        else:
            bk = backup("logo")
        log({"op": "logo", "bytes": len(png), "changed": True})
        done({"ok": True, "op": "logo", "backup": bk})
    elif op == "alert":
        if os.path.exists(ALERT):
            refuse("알림 설정은 이미 있음 — 바꾸려면 집 서버 콘솔에서 파일을 지운 뒤")
        tok, chat = str(d.get("token", "")), str(d.get("chat_id", ""))
        if not re.match(r"^\d{5,15}:[A-Za-z0-9_-]{30,50}$", tok) or not re.match(r"^-?\d{3,20}$", chat):
            refuse("텔레그램 값 형식")
        os.makedirs(STATE, mode=0o700, exist_ok=True)
        with open(ALERT, "w", encoding="utf-8") as f:
            json.dump({"token": tok, "chat_id": chat}, f)
        os.chmod(ALERT, 0o600)
        ok = alert("🔐 StockView 로그인 변경 알림이 켜졌습니다. 앞으로 계정 추가·빼기·설정 변경 때마다 여기로 옵니다.")
        log({"op": "alert", "changed": False, "sent": ok})
        done({"ok": True, "op": "alert", "sent": ok})
    else:
        refuse("op는 logo·alert만(메일 발송은 콘솔에서 smtp-console)")


def cmd_smtp_console():
    """집 서버 콘솔 전용 — 앱 비밀번호를 화면에 안 보이게 입력받아 메일 발송·비밀번호 잊음을 켠다(QA70 S1)."""
    import getpass
    if not sys.stdin.isatty():
        refuse("콘솔(터미널)에서 직접 실행해야 함")
    user = input("보내기 전용 Gmail 주소: ").strip().lower()
    pw = re.sub(r"\s+", "", getpass.getpass("앱 비밀번호 16자리(화면에 안 보임): "))
    name = "StockView"
    if not re.match(r"^[a-z0-9._%+-]+@gmail\.com$", user):
        refuse("보내는 주소는 Gmail만")
    if not re.match(r"^[a-z]{16}$", pw):
        refuse("앱 비밀번호는 영소문자 16자리")
    lock()                                     # 입력을 다 받은 뒤에 잠금(기다리는 동안 개발 CT 요청을 막지 않게)
    conf = open(CONF, encoding="utf-8").read()
    notifier_new = ("notifier:\n  smtp:\n    address: 'submission://smtp.gmail.com:587'\n"
                    f"    username: '{user}'\n    sender: '{name} <{user}>'\n    subject: '[StockView] {{title}}'\n")
    if "notifier:\n  filesystem:\n    filename: '/var/lib/authelia/notification.txt'\n" in conf:
        conf = replace_once(conf, "notifier:\n  filesystem:\n    filename: '/var/lib/authelia/notification.txt'\n", notifier_new, "notifier")
    elif conf.count("notifier:\n  smtp:\n") == 1:
        conf = re.sub(r"notifier:\n  smtp:\n(?:    .*\n)+", notifier_new, conf, count=1)
    else:
        refuse("설정 파일 모양이 예상과 다름(notifier)")
    if "  password_reset:\n    disable: true\n" in conf:
        conf = replace_once(conf, "  password_reset:\n    disable: true\n", "  password_reset:\n    disable: false\n", "password_reset")
    sec = f"{SECRETS}/smtp"
    old_sec = open(sec, encoding="utf-8").read() if os.path.exists(sec) else None
    os.makedirs(SECRETS, exist_ok=True)
    with open(sec + ".sv-new", "w", encoding="utf-8") as f:
        f.write(pw)
    own_authelia(sec + ".sv-new")
    os.replace(sec + ".sv-new", sec)
    drop = open(DROPIN, encoding="utf-8").read() if os.path.exists(DROPIN) else "[Service]\n"
    line = f"Environment=AUTHELIA_NOTIFIER_SMTP_PASSWORD_FILE={sec}\n"
    if line not in drop:
        drop = drop.rstrip("\n") + "\n" + line
    try:
        bk = apply_config(conf, drop)
    except BaseException:
        # QA70 S4 (Ctrl-C 포함): 설정이 되돌려졌으면 비밀값도 되돌림 — 남으면 다음 설정 검사가 계속 실패할 수 있음
        if old_sec is None:
            os.remove(sec)
        else:
            with open(sec, "w", encoding="utf-8") as f:
                f.write(old_sec)
            own_authelia(sec)
        raise
    log({"op": "smtp", "user": user, "changed": True})
    alert(f"🔐 StockView 로그인 설정: 메일 발송 켬({user}) — 콘솔에서")
    done({"ok": True, "op": "smtp", "backup": bk})


_LOCK = None


def lock():
    """QA70 S3: 동시에 온 요청을 한 줄로 — 유실·하루 제한 우회 막기."""
    global _LOCK
    import fcntl
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    _LOCK = open(f"{STATE}/lock", "w")
    fcntl.flock(_LOCK, fcntl.LOCK_EX)


CMD = sys.argv[1] if len(sys.argv) > 1 else ""
if __name__ == "__main__":
    if CMD != "smtp-console":
        lock()
    if CMD == "smtp-console":
        cmd_smtp_console()
    elif CMD == "backup":
        n = backup()
        log({"backup": n})
        done({"ok": True, "backup": n})
    elif CMD == "status":
        cmd_status()
    elif CMD == "user":
        cmd_user()
    elif CMD == "config":
        cmd_config()
    else:
        done({"ok": False, "why": "명령은 backup·status·user·config만"}, 2)
