"""Cloudflare 외부 접속 설정 (11-29, 결정 010) — 다시 실행해도 같은 결과(이미 있으면 고쳐 씀).

만드는 것: 로그인 방법(이메일 코드) · 정책 owner-only(관리자) / family(관리자+손님, 명단 api/access-users.txt — 11-29) · 터널 2개와 주소
  stockview-home: <도메인> → 집 서버 127.0.0.1:5001
  stockview-dev : dev.<도메인> → 개발 CT 127.0.0.1:5001, term.<도메인> → 개발 CT SSH(브라우저 터미널·짧은 수명 인증서)
· 로그인 문 3개(유지: 앱·개발 화면 30일, 터미널 12시간) · 로그인 화면 꾸밈 · 앱 설정 api/access-config.json. 터널 열쇠는 api/cf-tunnel-home.env·cf-tunnel-dev.env(권한 600)에.
읽는 파일(git 제외): api/cloudflare.txt — 1줄 설정용 API 토큰(7일짜리), 2줄 도메인, 3줄 허용 이메일, 4줄 계정 ID.
토큰 권한: 계정 Cloudflare Tunnel·Access: Apps and Policies·Access: Organizations… 편집, 영역 DNS 편집·Zone 읽기.
토큰·이메일·터널 열쇠는 출력하지 않는다. 사용: python3 scripts/cf_setup.py [--both]  (루트에서, --both = 이메일 코드도 함께)
"""
import json, os, sys, urllib.request, urllib.error
API = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "api")
L = [l.strip() for l in open(f"{API}/cloudflare.txt", encoding="utf-8").read().splitlines()] + [""] * 4   # strip: 윈도 줄바꿈(\\r)도 제거
TOK, DOM, EMAIL, ACCT = L[0], L[1], L[2], L[3]
def cf(method, path, body=None):
    req = urllib.request.Request("https://api.cloudflare.com/client/v4" + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + TOK, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r: d = json.loads(r.read())
    except urllib.error.HTTPError as e:
        d = json.loads(e.read() or b"{}")
    if not d.get("success"):
        raise SystemExit(f"❌ {method} {path.split('?')[0]}: " + "; ".join(x.get("message", "") for x in d.get("errors") or []))
    return d["result"]
A = f"/accounts/{ACCT}"
zid = cf("GET", f"/zones?name={DOM}")[0]["id"]

# 1) 로그인 방법: 이메일 코드(One-time PIN)
idps = cf("GET", f"{A}/access/identity_providers")
otp = next((x for x in idps if x["type"] == "onetimepin"), None) or cf("POST", f"{A}/access/identity_providers", {"name": "이메일 코드", "type": "onetimepin", "config": {}})
print("✅ 로그인 방법: 이메일 코드")

# 2) 사람 명단 → 정책 2개. 관리자(EMAIL, 첫 글자 대문자 표기 포함 — 휴대폰 자판 대비)와 손님(api/access-users.txt).
#    owner-only = 관리자만(개발 화면·터미널), family = 관리자+손님(앱). 손님 명단은 Access 그룹 stockview-family로.
def variants(e):
    lo = e.strip().lower(); loc, dom = lo.split("@")
    return sorted({lo, loc[:1].upper() + loc[1:] + "@" + dom})
OWNERS = variants(EMAIL)
UF = f"{API}/access-users.txt"
if not os.path.exists(UF):
    with open(UF, "w", encoding="utf-8") as f:
        f.write("# StockView 손님 명단 (git 제외) — 한 줄에 '이메일 이름'. 고친 뒤 python3 scripts/cf_setup.py → 집 서버 반영\n"
                "# 예: friend@naver.com 친구이름\n")
    os.chmod(UF, 0o600)
GUESTS = []
for line in open(UF, encoding="utf-8"):
    w = line.strip().split()
    if w and not w[0].startswith("#") and "@" in w[0]:
        GUESTS += [v for v in variants(w[0]) if v not in OWNERS]
GUESTS = sorted(set(GUESTS))
def upsert(kind, name, body):
    cur = next((x for x in cf("GET", f"{A}/access/{kind}") if x["name"] == name), None)
    return cf("PUT", f"{A}/access/{kind}/{cur['id']}", body) if cur else cf("POST", f"{A}/access/{kind}", body)
grp = upsert("groups", "stockview-family", {"name": "stockview-family", "include": [{"email": {"email": e}} for e in OWNERS + GUESTS]})
pol = upsert("policies", "owner-only", {"name": "owner-only", "decision": "allow", "include": [{"email": {"email": e}} for e in OWNERS]})
fam = upsert("policies", "family", {"name": "family", "decision": "allow", "include": [{"group": {"id": grp["id"]}}]})
print(f"✅ 정책 owner-only(관리자) · family(관리자+손님 {len({g.lower() for g in GUESTS})}명)")

# 3) 터널 2개 (집 서버 / 개발 CT) + 주소 연결
def tunnel(name, ingress, keyfile):
    t = next(iter(cf("GET", f"{A}/cfd_tunnel?name={name}&is_deleted=false")), None) or cf("POST", f"{A}/cfd_tunnel", {"name": name, "config_src": "cloudflare"})
    cf("PUT", f"{A}/cfd_tunnel/{t['id']}/configurations", {"config": {"ingress": ingress + [{"service": "http_status:404"}]}})
    tok = cf("GET", f"{A}/cfd_tunnel/{t['id']}/token")
    with open(keyfile, "w") as f: f.write(f"TUNNEL_TOKEN={tok}\n")
    os.chmod(keyfile, 0o600)
    for ing in ingress:
        host = ing["hostname"]
        recs = cf("GET", f"/zones/{zid}/dns_records?name={host}")
        body = {"type": "CNAME", "name": host, "content": f"{t['id']}.cfargotunnel.com", "proxied": True, "comment": "stockview tunnel"}
        if recs: cf("PUT", f"/zones/{zid}/dns_records/{recs[0]['id']}", body)
        else: cf("POST", f"/zones/{zid}/dns_records", body)
    print(f"✅ 터널 {name}: 주소 {len(ingress)}개 연결, 열쇠 → api/{os.path.basename(keyfile)}")
tunnel("stockview-home", [{"hostname": f"login.{DOM}", "service": "http://127.0.0.1:9091"},   # StockView 로그인 페이지(Authelia, 결정 011) — 로그인 문 없음
                          {"hostname": DOM, "service": "http://127.0.0.1:5001"}], f"{API}/cf-tunnel-home.env")
tunnel("stockview-dev", [{"hostname": f"dev.{DOM}", "service": "http://127.0.0.1:5001"},
                         {"hostname": f"term.{DOM}", "service": "ssh://127.0.0.1:22"}], f"{API}/cf-tunnel-dev.env")

# 4) 로그인 문(Access 앱) — 앱 30일(관리자+손님), 개발 화면 30일·터미널 12시간(관리자만)
apps = cf("GET", f"{A}/access/apps")
AUD = {}
def app(name, domain, hours, policy, kind="self_hosted"):
    body = {"name": name, "domain": domain, "type": kind, "session_duration": f"{hours}h",
            "allowed_idps": [x["id"] for x in idps_use], "auto_redirect_to_identity": len(idps_use) == 1, "app_launcher_visible": False,
            "same_site_cookie_attribute": "lax", "http_only_cookie_attribute": True,
            "policies": [{"id": policy["id"], "precedence": 1}]}
    cur = next((x for x in apps if x.get("domain") == domain), None)
    r = cf("PUT", f"{A}/access/apps/{cur['id']}", body) if cur else cf("POST", f"{A}/access/apps", body)
    AUD[domain] = r["aud"]
    return r
    print(f"✅ 로그인 문 {name}: 유지 {hours}시간 · {policy['name']}")
# 로그인 방법: StockView 로그인(Authelia, api/authelia-oidc.txt가 있으면) 하나로 바로 이동. --both면 이메일 코드도 함께(선택 화면) — 시험·비상용
oidc_secret = open(f"{API}/authelia-oidc.txt", encoding="utf-8").read().split()[0] if os.path.exists(f"{API}/authelia-oidc.txt") else None
if oidc_secret:
    lg = f"https://login.{DOM}"
    body = {"name": "StockView 로그인", "type": "oidc", "config": {
        "client_id": "cloudflare-access", "client_secret": oidc_secret, "auth_url": f"{lg}/api/oidc/authorization",
        "token_url": f"{lg}/api/oidc/token", "certs_url": f"{lg}/jwks.json", "scopes": ["openid", "email", "profile", "groups"],
        "claims": ["groups", "name", "preferred_username"], "email_claim_name": "email", "pkce_enabled": False}}
    cur = next((x for x in cf("GET", f"{A}/access/identity_providers") if x["name"] == "StockView 로그인"), None)
    cf("PUT", f"{A}/access/identity_providers/{cur['id']}", body) if cur else cf("POST", f"{A}/access/identity_providers", body)
    print("✅ 로그인 방법: StockView 로그인(아이디·비밀번호)" + (" + 이메일 코드(--both)" if "--both" in sys.argv else ""))
all_idps = cf("GET", f"{A}/access/identity_providers")
idps_use = [x for x in all_idps if x["name"] == "StockView 로그인"] if oidc_secret else []
if not idps_use or "--both" in sys.argv:
    idps_use += [x for x in all_idps if x["type"] in ("onetimepin", "google")]
app("StockView", DOM, 720, fam)
app("StockView 개발 화면", f"dev.{DOM}", 720, pol)
term = app("StockView 터미널", f"term.{DOM}", 12, pol, kind="ssh")   # ssh = 브라우저 안에서 터미널을 그림(Cloudflare 브라우저 SSH)
# 터미널은 비밀번호 대신 짧은 수명 인증서로 들어간다 — 이 로그인 문의 인증서 CA 공개키를 개발 CT /etc/ssh/ca.pub에 넣는다(결정 010).
# 서버 사용자 이름 = 로그인 이메일의 @ 앞부분이어야 한다(Cloudflare 규칙).
try:
    ca = cf("GET", f"{A}/access/apps/{term['id']}/ca")
except SystemExit:
    ca = cf("POST", f"{A}/access/apps/{term['id']}/ca")
with open(f"{API}/term-ca.pub", "w", encoding="utf-8") as f:
    f.write(ca["public_key"].strip() + "\n")
print("✅ 터미널 인증서 CA → api/term-ca.pub (개발 CT /etc/ssh/ca.pub와 같아야 함)")

# 5) 로그인 화면 꾸미기 + 앱이 읽는 설정(api/access-config.json → 집 서버·개발 CT의 api/에 복사)
o = cf("GET", f"{A}/access/organizations")
cf("PUT", f"{A}/access/organizations", {"name": "StockView", "auth_domain": o["auth_domain"], "login_design": {
    "background_color": "#0d1117", "text_color": "#e6edf3", "header_text": "📈 StockView — 내 주식 분석",
    "footer_text": "허용된 이메일만 들어올 수 있습니다 · 남의 PC에서는 시크릿 창으로 쓰고 🚪 로그아웃"}})
cfgp = f"{API}/access-config.json"
with open(cfgp, "w", encoding="utf-8") as f:
    json.dump({"team": "https://" + o["auth_domain"], "aud": [AUD[DOM], AUD[f"dev.{DOM}"]], "owners": OWNERS}, f, indent=1)
os.chmod(cfgp, 0o600)
print("✅ 로그인 화면 꾸밈 · 앱 설정 → api/access-config.json (집 서버 api/에 복사해야 적용)")
