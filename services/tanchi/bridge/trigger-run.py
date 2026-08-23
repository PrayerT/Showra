#!/usr/bin/env python3
"""登录并触发 tanchi 引擎 run。"""
import json
import urllib.request
import urllib.error
from http.cookiejar import CookieJar

API = "http://localhost:3100/api/v1"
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
        return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


status, body = post("/auth/sign-in/email", {
    "email": "demo@showra.local",
    "password": "showra-demo-2026",
})
print("sign-in:", status)

status, body = post("/engine/run", {})
print("engine/run:", status, body)
