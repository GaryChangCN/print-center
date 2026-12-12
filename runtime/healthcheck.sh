#!/bin/sh
set -eu
LC_ALL=C lpstat -h 127.0.0.1:631 -r 2>/dev/null | grep -Fqi 'scheduler is running'
curl -fsS --max-time 4 "http://127.0.0.1:${PORT:-3000}/api/version" >/dev/null
