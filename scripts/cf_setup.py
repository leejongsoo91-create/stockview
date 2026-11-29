"""Cloudflare 외부 접속 설정 (11-29, 결정 010) — 다시 실행해도 같은 결과(이미 있으면 고쳐 씀).

만드는 것: 로그인 방법(이메일 코드) · 정책 owner-only(허용 이메일 1개) · 터널 2개와 주소
  stockview-home: <도메인> → 집 서버 127.0.0.1:5001
  stockview-dev : dev.<도메인> → 개발 CT 127.0.0.1:5001, term.<도메인> → 개발 CT SSH
· 로그인 문 3개(유지: 앱·개발 화면 30일, 터미널 12시간). 터널 열쇠는 api/cf-tunnel-home.env·cf-tunnel-dev.env(권한 600)에.
읽는 파일(git 제외): api/cloudflare.txt — 1줄 설정용 API 토큰(7일짜리), 2줄 도메인, 3줄 허용 이메일, 4줄 계정 ID.
토큰 권한: 계정 Cloudflare Tunnel·Access: Apps and Policies·Access: Organizations… 편집, 영역 DNS 편집·Zone 읽기.
토큰·이메일·터널 열쇠는 출력하지 않는다. 사용: python3 scripts/cf_setup.py  (루트에서)
"""
import json, os, urllib.request, urllib.error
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

# 2) 재사용 정책: 허용 이메일 하나만
pols = cf("GET", f"{A}/access/policies")
pol = next((x for x in pols if x["name"] == "owner-only"), None) or cf("POST", f"{A}/access/policies",
      {"name": "owner-only", "decision": "allow", "include": [{"email": {"email": EMAIL}}]})
print("✅ 정책 owner-only: 허용 이메일 1개")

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
tunnel("stockview-home", [{"hostname": DOM, "service": "http://127.0.0.1:5001"}], f"{API}/cf-tunnel-home.env")
tunnel("stockview-dev", [{"hostname": f"dev.{DOM}", "service": "http://127.0.0.1:5001"},
                         {"hostname": f"term.{DOM}", "service": "ssh://127.0.0.1:22"}], f"{API}/cf-tunnel-dev.env")

# 4) 로그인 문(Access 앱) — 앱 30일, 개발 화면 30일, 터미널 12시간
apps = cf("GET", f"{A}/access/apps")
def app(name, domain, hours, extra=None):
    body = {"name": name, "domain": domain, "type": "self_hosted", "session_duration": f"{hours}h",
            "allowed_idps": [otp["id"]], "auto_redirect_to_identity": True, "app_launcher_visible": False,
            "same_site_cookie_attribute": "lax", "http_only_cookie_attribute": True,
            "policies": [{"id": pol["id"], "precedence": 1}]}
    body.update(extra or {})
    cur = next((x for x in apps if x.get("domain") == domain), None)
    if cur: cf("PUT", f"{A}/access/apps/{cur['id']}", body)
    else: cf("POST", f"{A}/access/apps", body)
    print(f"✅ 로그인 문 {name}: 유지 {hours}시간")
app("StockView", DOM, 720)
app("StockView 개발 화면", f"dev.{DOM}", 720)
app("StockView 터미널", f"term.{DOM}", 12)
