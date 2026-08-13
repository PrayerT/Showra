#!/usr/bin/env python

import urllib.request

request = urllib.request.Request(
    "http://127.0.0.1:8000/api/v1/health",
    headers={"X-Forwarded-Proto": "https"},
)
urllib.request.urlopen(request, timeout=5).read()
