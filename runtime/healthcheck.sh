#!/bin/sh
set -eu
lpstat -h 127.0.0.1:631 -r >/dev/null 2>&1
curl -fsS --max-time 4 "http://127.0.0.1:${PORT:-3000}/api/version" >/dev/null
