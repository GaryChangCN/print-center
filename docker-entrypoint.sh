#!/bin/bash
# Run the print/web role. Discovery is a separate, unprivileged host-network
# process using this same image; no multicast or host D-Bus is mounted here.
set -Eeuo pipefail
umask 027
if (( $# )); then exec "$@"; fi

PRINTER_NAME="${PRINTER_NAME:-Brother_DCP-1618W}"
[[ "$PRINTER_NAME" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,126}$ ]] || { echo 'Invalid PRINTER_NAME' >&2; exit 1; }
export PRINTER_NAME
# The Node app expects an HTTP URL; CUPS CLI expects host:port or a socket.
export CUPS_SERVER="${CUPS_SERVER:-http://127.0.0.1:631}"
CUPS_LOCAL=127.0.0.1:631
mkdir -p /run/cups /run/print-center /var/spool/cups /var/log/cups /etc/cups/ppd
chmod 700 /run/print-center
if [[ ! -e /etc/cups/cups-files.conf ]]; then
  cp /opt/print-center/cups-defaults/cups-files.conf /etc/cups/cups-files.conf
fi
# Keep old cupsd.conf, printers.conf and PPDs on disk. Generated listener/policy
# lives under /run and is recreated on every start, so old volumes migrate safely.
cp /opt/print-center/cupsd.conf /run/print-center/cupsd.conf
# -c in /run changes CUPS' inferred ServerRoot. Pin it explicitly so queues
# and PPDs still come from the persistent /etc/cups volume after restart.
sed '/^[[:space:]]*ServerRoot[[:space:]]/d' /etc/cups/cups-files.conf > /run/print-center/cups-files.conf
printf '\nServerRoot /etc/cups\n' >> /run/print-center/cups-files.conf
/usr/sbin/cupsd -t -c /run/print-center/cupsd.conf -s /run/print-center/cups-files.conf

cups_pid=''; app_pid=''
cleanup() {
  trap - EXIT TERM INT
  for pid in "$app_pid" "$cups_pid"; do
    if [[ -n "$pid" ]]; then kill -TERM "$pid" 2>/dev/null || true; fi
  done
  wait 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 0' TERM INT
/usr/sbin/cupsd -f -c /run/print-center/cupsd.conf -s /run/print-center/cups-files.conf &
cups_pid=$!
ready=false
for (( n=0; n<60; n++ )); do
  kill -0 "$cups_pid" 2>/dev/null || { echo '[cups] exited before ready' >&2; exit 1; }
  if lpstat -h "$CUPS_LOCAL" -r >/dev/null 2>&1; then ready=true; break; fi
  sleep 0.5
 done
$ready || { echo '[cups] scheduler startup timed out' >&2; exit 1; }

if lpstat -h "$CUPS_LOCAL" -p "$PRINTER_NAME" >/dev/null 2>&1; then
  echo '[cups] preserving existing queue, driver, device URI and defaults'
else
  echo '[cups] configured queue not present; checking USB devices'
  # Do not log device URIs: USB URIs may include device serial numbers.
  uri="${PRINTER_DEVICE_URI:-}"
  if [[ -z "$uri" ]]; then
    uri=$(lpinfo -h "$CUPS_LOCAL" -v 2>/dev/null | awk 'tolower($0) ~ /usb:\/\/brother\// {print $2; exit}' || true)
  fi
  model="${PRINTER_DRIVER:-}"
  if [[ -z "$model" ]]; then
    model=$(lpinfo -h "$CUPS_LOCAL" -m 2>/dev/null | awk 'tolower($0) ~ /brlaser/ && tolower($0) ~ /dcp-1610/ {print $1; exit}' || true)
  fi
  if [[ -n "$uri" && -n "$model" ]]; then
    lpadmin -h "$CUPS_LOCAL" -p "$PRINTER_NAME" -E -v "$uri" -m "$model" -o media=A4
    lpadmin -h "$CUPS_LOCAL" -d "$PRINTER_NAME"
    echo '[cups] created configured queue'
  else
    echo '[cups] no usable USB queue/driver; configure a queue before discovery can advertise it' >&2
  fi
fi
if lpstat -h "$CUPS_LOCAL" -p "$PRINTER_NAME" >/dev/null 2>&1; then
  # Sharing flag only: never reset PPD/device/options or force-enable a user-paused queue.
  lpadmin -h "$CUPS_LOCAL" -p "$PRINTER_NAME" -o printer-is-shared=true
fi

# Preserve the existing scanner support; discovery is not a second USB owner.
if [[ "${SKIP_SCANNER_SETUP:-false}" != true ]]; then
  if [[ $(uname -m) == x86_64 ]] && command -v brsaneconfig4 >/dev/null; then
    timeout 15 brsaneconfig4 -a name=DCP-1618W model=DCP-1618W >/dev/null 2>&1 || true
  elif command -v qemu-x86_64-static >/dev/null; then
    timeout 15 qemu-x86_64-static /usr/bin/brsaneconfig4 -a name=DCP-1618W model=DCP-1618W >/dev/null 2>&1 || true
  fi
fi

node /app/dist/server/index.js &
app_pid=$!
# PID 1 does not report healthy if either managed foreground service exits.
set +e
wait -n "$cups_pid" "$app_pid"
status=$?
set -e
echo '[supervisor] CUPS or Web server exited; stopping the pair for restart' >&2
(( status != 0 )) || status=1
exit "$status"
