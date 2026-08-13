#!/usr/bin/env python

import urllib.request

request = urllib.request.Request(
    "http://127.0.0.1:8001/api/v1/growth/health/ready",
    headers={"X-Forwarded-Proto": "https"},
)
urllib.request.urlopen(request, timeout=5).read()
