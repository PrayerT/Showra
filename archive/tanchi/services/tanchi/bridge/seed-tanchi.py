#!/usr/bin/env python3
"""通过 tanchi API 完成 seed：sign-up → complete onboarding → 直写 product_data。"""
import json
import subprocess
import urllib.request
import urllib.error
from http.cookiejar import CookieJar
from pathlib import Path

API = "http://localhost:3100/api/v1"
_TANCHI_ROOT = Path(__file__).resolve().parent.parent
SEED = json.load(open(_TANCHI_ROOT / "showra-seed.json", encoding="utf-8"))

opener = urllib.request.build_opener(
    urllib.request.HTTPCookieProcessor(CookieJar())
)


def post(path, body):
    req = urllib.request.Request(
        f"{API}{path}",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        resp = opener.open(req, timeout=30)
        return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


# 1. sign-up
status, body = post("/onboarding/sign-up", {
    "email": "demo@showra.local",
    "password": "showra-demo-2026",
    "firstName": "Demo",
    "lastName": "Owner",
    "company": SEED["organization"]["company_name"],
})
print("sign-up:", status)
if status not in (200, 201):
    print(body)
    raise SystemExit(1)
org_id = body["organization"]["id"]
print("org_id:", org_id)

# 2. complete onboarding
icp = SEED["icp"]
status, body = post("/onboarding/complete", {
    "companyName": SEED["organization"]["company_name"],
    "website": SEED["organization"]["website"],
    "productPageUrl": SEED["product"]["product_page_url"],
    "salesDeckUrl": None,
    "companyProfile": SEED["organization"]["company_profile"],
    "icps": [{
        "name": icp["name"],
        "archetype": icp["archetype"],
        "description": icp["description"],
        "perceivedValue": icp["perceived_value"],
        "angle": icp["angle"],
        "goldenRule": icp["golden_rule"],
    }],
})
print("complete:", status, body)

# 3. direct SQL: write product_data into organization_profile
product_data = {
    "name": SEED["product"]["name"],
    "sellingPoints": SEED["product"]["selling_points"],
    "applicationScenarios": SEED["product"]["application_scenarios"],
    "parameters": SEED["product"]["parameters"],
    "images": SEED["product"]["images"],
}
product_json = json.dumps(product_data, ensure_ascii=False)
# 通过 docker postgres 直写（showra-postgres-1 容器）
sql = (
    "UPDATE organization_profile SET product_data = '%s'::jsonb "
    "WHERE organization_id = '%s';"
) % (product_json.replace("'", "''"), org_id)
r = subprocess.run(
    ["docker", "exec", "showra-postgres-1", "psql", "-U", "showra", "-d", "tanchi", "-c", sql],
    capture_output=True, text=True,
)
print("product_data write:", r.returncode, (r.stdout or r.stderr).strip())

# 4. verify
r = subprocess.run(
    ["docker", "exec", "showra-postgres-1", "psql", "-U", "showra", "-d", "tanchi", "-tAc",
     "select product_data is not null from organization_profile where organization_id='%s'" % org_id],
    capture_output=True, text=True,
)
print("product_data present:", (r.stdout or r.stderr).strip())

print("ORG_ID=" + org_id)
