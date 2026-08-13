#!/usr/bin/env python

import urllib.request

urllib.request.urlopen("http://127.0.0.1:8000/api/", timeout=5).read()
