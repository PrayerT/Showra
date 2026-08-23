#!/usr/bin/env python3
"""云端 tanchi seed / 触发脚本（走公网 API，不直连 RDS）。

子命令:
  seed  —— sign-up（已存在则 sign-in）+ complete-onboarding，打印 ORG_ID
  run   —— sign-in + POST /engine/run，触发一轮引擎
"""
import json
import sys
import urllib.request
import urllib.error
from http.cookiejar import CookieJar
from pathlib import Path

API = "https://tanchi-api.yisuitec.com/api/v1"
_TANCHI_ROOT = Path(__file__).resolve().parent.parent
SEED = json.load(open(_TANCHI_ROOT / "showra-seed.json", encoding="utf-8"))

EMAIL = "demo@showra.local"
PASSWORD = "showra-demo-2026"

opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))


def post(path, body):
    req = urllib.request.Request(
        f"{API}{path}",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        resp = opener.open(req, timeout=30)
        raw = resp.read().decode("utf-8")
        try:
            return resp.status, json.loads(raw)
        except ValueError:
            return resp.status, raw
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def sign_in():
    status, body = post("/auth/sign-in/email", {"email": EMAIL, "password": PASSWORD})
    print("sign-in:", status)
    return status in (200, 201)


def do_seed():
    icp = SEED["icp"]
    org = SEED["organization"]
    prod = SEED["product"]

    status, body = post("/onboarding/sign-up", {
        "email": EMAIL,
        "password": PASSWORD,
        "firstName": "Demo",
        "lastName": "Owner",
        "company": org["company_name"],
    })
    print("sign-up:", status)
    if status == 403:
        print("signup disabled:", body)
        sys.exit(2)
    if status == 409:
        print("email exists, signing in instead")
        if not sign_in():
            sys.exit(1)
    elif status not in (200, 201):
        print(body)
        sys.exit(1)
    else:
        org_id = body["organization"]["id"]
        print("org_id:", org_id)

    status, body = post("/onboarding/complete", {
        "companyName": org["company_name"],
        "website": org["website"],
        "productPageUrl": prod["product_page_url"],
        "salesDeckUrl": None,
        "companyProfile": org["company_profile"],
        "icps": [{
            "name": icp["name"],
            "archetype": icp["archetype"],
            "description": icp["description"],
            "perceivedValue": icp["perceived_value"],
            "angle": icp["angle"],
            "goldenRule": icp["golden_rule"],
        }],
    })
    print("complete:", status, body if status not in (200, 201) else "")

    if status not in (200, 201):
        sys.exit(1)

    # 打印 org_id 供 SQL 直改使用（complete 后 session 可能已更新，重新登录取 org）
    status, body = post("/auth/sign-in/email", {"email": EMAIL, "password": PASSWORD})
    print("re-sign-in:", status)
    print("ORG_ID=" + (body.get("user", {}).get("id", "") if isinstance(body, dict) else ""))
    print("SEED_DONE")


def do_run():
    if not sign_in():
        sys.exit(1)
    status, body = post("/engine/run", {})
    print("engine/run:", status, body)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "seed"
    if cmd == "seed":
        do_seed()
    elif cmd == "run":
        do_run()
    else:
        print(__doc__)
        sys.exit(1)
