"""StockView 로그인 페이지(Authelia) 설정·아이디 관리 (11-29, 결정 011) — 작업 PC에서 실행, 집 서버에 SSH로 적용.

  python3 scripts/auth_setup.py config        집 서버 /etc/authelia 설정·비밀값(없을 때만 새로) + Cloudflare용 OIDC 열쇠(api/authelia-oidc.txt)
  python3 scripts/auth_setup.py users         명단 → Authelia 아이디 맞추기 (새 사람은 첫 비밀번호 만들어 api/auth-passwords.txt에, 명단에서 빠진 사람은 삭제)
  python3 scripts/auth_setup.py reset <아이디>  비밀번호 다시 만들기 (api/auth-passwords.txt에)
  python3 scripts/auth_setup.py apply         api/auth-passwords.txt에서 사용자가 고친 비밀번호 적용 (아이디마다 마지막 줄)

아이디 = 이메일 @ 앞부분(소문자). 로그인 때 이메일로도 됨. 관리자(api/cloudflare.txt 3줄)는 그룹 admins → 비밀번호 + 인증 앱(TOTP),
손님(api/access-users.txt)은 guests → 비밀번호만. 비밀번호는 화면에 출력하지 않고 집 서버엔 argon2 해시로만 저장.
집 서버 SSH 주소: 환경 변수 SV_HOME_SSH 또는 api/home-server-ssh.txt.
⚠️ 12-20(보고서10)부터 메일 발송·로고·계정 변경은 집 서버 sv-auth(scripts/ops/sv_auth.py)로 — `config`를 다시 돌리면 그 설정이 지워진다.
"""
import json, os, secrets, string, subprocess, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API = os.path.join(ROOT, "api")
CF = [l.strip() for l in open(f"{API}/cloudflare.txt", encoding="utf-8").read().splitlines()] + [""] * 4
DOM, OWNER = CF[1], CF[2].lower()
HOST = os.environ.get("SV_HOME_SSH") or open(f"{API}/home-server-ssh.txt", encoding="utf-8").readline().strip()
ACC = json.load(open(f"{API}/access-config.json", encoding="utf-8"))          # cf_setup.py가 만든 것 (team 주소)
LOGIN = f"login.{DOM}"
PWFILE = f"{API}/auth-passwords.txt"


def ssh(cmd: str, stdin: str | None = None) -> str:
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", HOST, cmd], input=stdin, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise SystemExit(f"❌ 집 서버 명령 실패: {r.stderr.strip()[:300]}")
    return r.stdout


def rand_pw(n=14) -> str:
    a = string.ascii_letters + string.digits
    while True:
        p = "".join(secrets.choice(a) for _ in range(n))
        if any(c.isdigit() for c in p) and any(c.isupper() for c in p) and any(c.islower() for c in p):
            return p


def hash_on_home(kind: str, pw: str) -> str:
    """집 서버 authelia 명령으로 해시 (비밀번호는 표준 입력으로만 건넴)."""
    out = ssh(f'authelia crypto hash generate {kind} --password "$(cat)"', stdin=pw)
    return next(l.split("Digest: ", 1)[1].strip() for l in out.splitlines() if "Digest: " in l)


def save_pw(user: str, pw: str, note: str):
    new = not os.path.exists(PWFILE)
    with open(PWFILE, "a", encoding="utf-8") as f:
        if new:
            f.write("# StockView 로그인 첫 비밀번호 (git 제외, 나만 읽음) — 전달한 뒤엔 이 줄을 지워도 됩니다\n")
        f.write(f"{time.strftime('%Y-%m-%d %H:%M')}  아이디 {user}  비밀번호 {pw}  ({note})\n")
    os.chmod(PWFILE, 0o600)


def config():
    """설정 파일·비밀값. 비밀값 파일이 이미 있으면 그대로 둔다(다시 실행해도 로그인 유지)."""
    cfile = f"{API}/authelia-oidc.txt"
    if os.path.exists(cfile):
        client_secret = open(cfile, encoding="utf-8").read().split()[0]
    else:
        client_secret = secrets.token_urlsafe(48)
        with open(cfile, "w", encoding="utf-8") as f:
            f.write(client_secret + "\n")
        os.chmod(cfile, 0o600)
    digest = hash_on_home("pbkdf2 --variant sha512", client_secret)
    ssh("""set -e
install -d -m 700 -o authelia -g authelia /etc/authelia/secrets /var/lib/authelia
cd /etc/authelia/secrets
for s in session storage jwt hmac; do [ -s $s ] || (head -c 64 /dev/urandom | base64 -w0 > $s); done
[ -s oidc.pem ] || openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out oidc.pem 2>/dev/null
chown authelia:authelia * && chmod 600 *
[ -f /etc/authelia/users.yml ] || (echo '{"users": {}}' > /etc/authelia/users.yml)
chown authelia:authelia /etc/authelia/users.yml && chmod 600 /etc/authelia/users.yml""")
    pem = ssh("cat /etc/authelia/secrets/oidc.pem")
    key = "\n".join("          " + l for l in pem.strip().splitlines())
    cfg = f"""# StockView 로그인 페이지 (scripts/auth_setup.py config가 만듦 — 직접 고치지 말 것, 결정 011)
theme: 'dark'
default_2fa_method: 'totp'
server:
  address: 'tcp://127.0.0.1:9091/'
log:
  level: 'info'
totp:
  issuer: 'StockView'
authentication_backend:
  password_reset:
    disable: true
  file:
    path: '/etc/authelia/users.yml'
    watch: true
    search:
      email: true
      case_insensitive: true
    password:
      algorithm: 'argon2'
access_control:
  default_policy: 'two_factor'   # 이 앞문(forward auth)은 안 씀 — 규칙이 없으면 deny 불가라 가장 엄격한 값
session:
  cookies:
    - domain: '{DOM}'
      authelia_url: 'https://{LOGIN}'
      inactivity: '1d'
      expiration: '7d'
      remember_me: '30d'
regulation:
  max_retries: 5
  find_time: '10m'
  ban_time: '30m'
storage:
  local:
    path: '/var/lib/authelia/db.sqlite3'
notifier:
  filesystem:
    filename: '/var/lib/authelia/notification.txt'
identity_providers:
  oidc:
    jwks:
      - key_id: 'main'
        algorithm: 'RS256'
        use: 'sig'
        key: |
{key}
    claims_policies:
      cloudflare:   # Cloudflare는 이메일을 ID 토큰에서 읽음 — 4.39 기본은 ID 토큰에 이메일을 안 넣음 (11-29 확인)
        id_token: ['email', 'email_verified', 'name', 'preferred_username', 'groups']
    authorization_policies:
      stockview:
        default_policy: 'one_factor'
        rules:
          - policy: 'two_factor'
            subject: 'group:admins'
    clients:
      - client_id: 'cloudflare-access'
        client_name: 'StockView'
        client_secret: '{digest}'
        public: false
        authorization_policy: 'stockview'
        claims_policy: 'cloudflare'
        consent_mode: 'implicit'
        require_pkce: false
        redirect_uris:
          - '{ACC["team"].rstrip("/")}/cdn-cgi/access/callback'
        scopes: ['openid', 'email', 'profile', 'groups']
        response_types: ['code']
        grant_types: ['authorization_code']
        userinfo_signed_response_alg: 'none'
        token_endpoint_auth_method: 'client_secret_basic'   # Cloudflare Access는 basic으로 보냄 (11-29 확인)
"""
    ssh("""set -e
cat > /etc/authelia/configuration.yml && chown authelia:authelia /etc/authelia/configuration.yml && chmod 600 /etc/authelia/configuration.yml
mkdir -p /etc/systemd/system/authelia.service.d
cat > /etc/systemd/system/authelia.service.d/secrets.conf <<'EOF'
[Service]
Environment=AUTHELIA_SESSION_SECRET_FILE=/etc/authelia/secrets/session
Environment=AUTHELIA_STORAGE_ENCRYPTION_KEY_FILE=/etc/authelia/secrets/storage
Environment=AUTHELIA_IDENTITY_VALIDATION_RESET_PASSWORD_JWT_SECRET_FILE=/etc/authelia/secrets/jwt
Environment=AUTHELIA_IDENTITY_PROVIDERS_OIDC_HMAC_SECRET_FILE=/etc/authelia/secrets/hmac
EOF
systemctl daemon-reload""", stdin=cfg)
    out = ssh("cd /tmp && sudo -u authelia env AUTHELIA_SESSION_SECRET_FILE=/etc/authelia/secrets/session "
              "AUTHELIA_STORAGE_ENCRYPTION_KEY_FILE=/etc/authelia/secrets/storage "
              "AUTHELIA_IDENTITY_VALIDATION_RESET_PASSWORD_JWT_SECRET_FILE=/etc/authelia/secrets/jwt "
              "AUTHELIA_IDENTITY_PROVIDERS_OIDC_HMAC_SECRET_FILE=/etc/authelia/secrets/hmac "
              "authelia validate-config --config /etc/authelia/configuration.yml 2>&1 || true")
    print("설정 검사:", out.strip()[:600])


def users(reset: str | None = None):
    cur = json.loads(ssh("cat /etc/authelia/users.yml") or '{"users": {}}').get("users", {})
    want = {OWNER.split("@")[0]: {"email": OWNER, "displayname": "관리자", "groups": ["admins"]}}
    for line in open(f"{API}/access-users.txt", encoding="utf-8"):
        w = line.strip().split()
        if w and not w[0].startswith("#") and "@" in w[0]:
            e = w[0].lower()
            if e != OWNER:
                want[e.split("@")[0]] = {"email": e, "displayname": " ".join(w[1:]) or e.split("@")[0], "groups": ["guests"]}
    out, made = {}, []
    for u, info in want.items():
        old = cur.get(u)
        if old and u != reset:
            out[u] = {**info, "password": old["password"]}
        else:
            pw = rand_pw()
            out[u] = {**info, "password": hash_on_home("argon2", pw)}
            save_pw(u, pw, "비밀번호 다시 만듦" if old else "새 아이디")
            made.append(u)
    gone = [u for u in cur if u not in out]
    ssh("cat > /etc/authelia/users.yml.new && chown authelia:authelia /etc/authelia/users.yml.new && chmod 600 /etc/authelia/users.yml.new"
        " && mv /etc/authelia/users.yml.new /etc/authelia/users.yml", stdin=json.dumps({"users": out}, ensure_ascii=False, indent=1))
    print(f"✅ 아이디 {len(out)}개 (관리자 1 · 손님 {len(out) - 1}) | 새 비밀번호 {len(made)}개 → api/auth-passwords.txt | 삭제 {len(gone)}개")


def apply_file():
    """api/auth-passwords.txt에서 사용자가 고친 비밀번호를 적용 (아이디마다 마지막 줄). 8자 미만은 건너뜀. 적용 뒤 해시로 다시 확인."""
    import re
    latest = {}
    for line in open(PWFILE, encoding="utf-8"):
        m = re.search(r"아이디\s+(\S+)\s+비밀번호\s+(\S+)", line)
        if m and not line.strip().startswith("#"):
            latest[m.group(1).lower()] = m.group(2)
    d = json.loads(ssh("cat /etc/authelia/users.yml"))
    done = []
    for u, pw in latest.items():
        if u not in d["users"]:
            print(f"⚠️ {u[:3]}***: 아이디가 없어 건너뜀"); continue
        if len(pw) < 8:
            print(f"⚠️ {u[:3]}***: 8자 미만이라 건너뜀"); continue
        d["users"][u]["password"] = hash_on_home("argon2", pw)
        done.append(u)
    ssh("cat > /etc/authelia/users.yml.new && chown authelia:authelia /etc/authelia/users.yml.new && chmod 600 /etc/authelia/users.yml.new"
        " && mv /etc/authelia/users.yml.new /etc/authelia/users.yml", stdin=json.dumps(d, ensure_ascii=False, indent=1))
    for u in done:   # 저장된 해시가 파일의 비밀번호와 맞는지
        h = json.loads(ssh("cat /etc/authelia/users.yml"))["users"][u]["password"]
        out = ssh(f"authelia crypto hash validate --password \"$(cat)\" -- '{h}' 2>&1 || true", stdin=latest[u])
        print(f"{'✅' if 'matches the digest' in out.lower() else '❌'} {u[:3]}***: 비밀번호 적용 {'확인' if 'matches the digest' in out.lower() else '— ' + out.strip()[:120]}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "config":
        config()
    elif cmd == "users":
        users()
    elif cmd == "apply":
        apply_file()
    elif cmd == "reset" and len(sys.argv) > 2:
        users(reset=sys.argv[2].lower())
    else:
        print(__doc__)
