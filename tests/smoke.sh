#!/usr/bin/env bash
# Real-Docker smoke test for Print Center: CUPS queue, IPP capabilities,
# web status, queue persistence, and DNS-SD discovery.
#
# Requirements: Linux with Docker; TEST_IMAGE pointing at a built image.
# No production mounts, no USB device, no real print jobs.
set -Eeuo pipefail

IMAGE="${TEST_IMAGE:?Set TEST_IMAGE to the built print-center image}"
RUN_ID="$$"
NET="pc-smoke-net-${RUN_ID}"
MAIN="pc-smoke-main-${RUN_ID}"
DISC="pc-smoke-disc-${RUN_ID}"
VERIFY="pc-smoke-verify-${RUN_ID}"
WATCH="pc-smoke-watch-${RUN_ID}"
WEB_PORT="${WEB_PORT:-16310}"
IPP_PORT="${IPP_PORT:-16631}"
QUEUE="Test_Printer"
SERVICE_NAME="Print Center Smoke ${RUN_ID}"
READY_DIR="$(mktemp -d "${TMPDIR:-/tmp}/pc-smoke-ready-XXXXXX")"
chmod 0777 "$READY_DIR"
READY_IN_CONTAINER="/watch/ready"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

log() { printf '[smoke] %s\n' "$*"; }
fail() { printf '[smoke] FAIL: %s\n' "$*" >&2; exit 1; }

sanitize() {
  sed -E \
    -e 's/(serial=)[^&" ]+/\1<redacted>/g' \
    -e 's#(/volume[0-9][^" ]*)#<redacted>#g' \
    -e 's/(token=)[^&" ]+/\1<redacted>/g'
}

dump_logs() {
  local name
  for name in "$MAIN" "$DISC" "$VERIFY" "$WATCH"; do
    if docker inspect "$name" >/dev/null 2>&1; then
      printf '\n--- %s logs (sanitized) ---\n' "$name" >&2
      docker logs --tail 60 "$name" 2>&1 | sanitize >&2 || true
    fi
  done
}

cleanup() {
  local status=$?
  trap - EXIT
  if (( status != 0 )); then
    dump_logs
  fi
  docker rm -f "$WATCH" "$VERIFY" "$DISC" "$MAIN" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
  case "$READY_DIR" in
    "${TMPDIR:-/tmp}"/pc-smoke-ready-*) rm -rf "$READY_DIR" ;;
  esac
  exit "$status"
}
trap cleanup EXIT

wait_healthy() {
  local name="$1" deadline=$(( SECONDS + ${2:-240} ))
  while (( SECONDS < deadline )); do
    local state
    state="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$name" 2>/dev/null || true)"
    case "$state" in
      healthy|running) return 0 ;;
      exited|dead) fail "container $name stopped before becoming healthy" ;;
    esac
    sleep 3
  done
  fail "container $name did not become healthy in time"
}

log "creating network $NET"
docker network create "$NET" >/dev/null

log "starting main container"
docker run -d --name "$MAIN" --network "$NET" --network-alias cups \
  -p "127.0.0.1:${WEB_PORT}:3000" -p "127.0.0.1:${IPP_PORT}:631" \
  --tmpfs /app/data --tmpfs /run/print-center \
  --mount "type=bind,src=$SCRIPT_DIR,dst=/app/tests,readonly" \
  -e PRINTER_NAME="$QUEUE" \
  -e SKIP_SCANNER_SETUP=true \
  -e MOCK_MODE=false \
  "$IMAGE" >/dev/null

wait_healthy "$MAIN" 240
log "main container healthy"

MAIN_IP="$(docker inspect -f "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}" "$MAIN")"
[[ -n "$MAIN_IP" ]] || fail "could not resolve main container IP"

log "locating brlaser 1610 PPD"
PPD="$(docker exec "$MAIN" sh -c "lpinfo -h 127.0.0.1:631 -m 2>/dev/null | grep -i brlaser | grep -iE 'DCP-(1600|1610)' | head -n1 | awk '{print \$1}'" || true)"
if [[ -z "$PPD" ]]; then
  docker exec "$MAIN" sh -c 'lpinfo -h 127.0.0.1:631 -m 2>/dev/null | head -n 20' >&2 || true
  fail "no brlaser 1610 PPD available in image"
fi
log "using PPD $PPD"

log "configuring queue $QUEUE"
docker exec "$MAIN" lpadmin -h 127.0.0.1:631 -p "$QUEUE" -E \
  -v socket://127.0.0.1:9 -m "$PPD" -o printer-is-shared=true >/dev/null
docker exec "$MAIN" cupsaccept -h 127.0.0.1:631 "$QUEUE" >/dev/null 2>&1 || true
docker exec "$MAIN" cupsenable -h 127.0.0.1:631 "$QUEUE" >/dev/null 2>&1 || true

log "checking CUPS scheduler and queue"
docker exec "$MAIN" lpstat -h 127.0.0.1:631 -r | grep -qi 'scheduler is running' \
  || fail "CUPS scheduler is not running"
docker exec "$MAIN" lpstat -h 127.0.0.1:631 -p "$QUEUE" | grep -q "$QUEUE" \
  || fail "queue $QUEUE missing from lpstat"

log "probing IPP capabilities (ipptool, IPP 2.0)"
IPPTOOL_OUT="$(docker exec "$MAIN" ipptool -tv -V 2.0 \
  "ipp://127.0.0.1:631/printers/$QUEUE" \
  /usr/share/cups/ipptool/get-printer-attributes.test 2>&1)"
grep -q '\[PASS\]' <<<"$IPPTOOL_OUT" || fail "Get-Printer-Attributes did not pass"
FORMATS_LINE="$(grep -m1 'document-format-supported' <<<"$IPPTOOL_OUT" || true)"
for want in application/pdf image/urf image/pwg-raster; do
  grep -q "$want" <<<"$FORMATS_LINE" || fail "document-format-supported lacks $want"
done
URF_LINE="$(grep -m1 'urf-supported' <<<"$IPPTOOL_OUT" || true)"
grep -qE 'urf-supported .*=' <<<"$URF_LINE" || fail "urf-supported missing"
VERSIONS_LINE="$(grep -m1 'ipp-versions-supported' <<<"$IPPTOOL_OUT" || true)"
grep -q '2.0' <<<"$VERSIONS_LINE" || fail "ipp-versions-supported lacks 2.0"
grep -q 'printer-is-shared (boolean) = true' <<<"$IPPTOOL_OUT" \
  || fail "queue is not shared"

log "validating jobs (no printing)"
docker exec -i "$MAIN" sh -c 'cat > /tmp/smoke-validate.test' <<'TEST'
{
  NAME "Validate job without printing"
  OPERATION Validate-Job
  GROUP operation-attributes-tag
  ATTR charset attributes-charset utf-8
  ATTR language attributes-natural-language en
  ATTR uri printer-uri $uri
  ATTR name requesting-user-name smoke
  ATTR name job-name smoke-validate
  ATTR mimeMediaType document-format $docformat
  STATUS successful-ok
}
TEST
for docformat in application/pdf image/urf image/pwg-raster; do
  out="$(docker exec "$MAIN" ipptool -tv -V 2.0 -d "docformat=$docformat" \
    "ipp://127.0.0.1:631/printers/$QUEUE" /tmp/smoke-validate.test 2>&1)" \
    || fail "Validate-Job failed for $docformat"
  grep -q '\[PASS\]' <<<"$out" || fail "Validate-Job did not pass for $docformat"
done
docker exec "$MAIN" sh -c 'rm -f /tmp/smoke-validate.test'

log "checking web status endpoint"
curl -fsS --max-time 10 "http://127.0.0.1:${WEB_PORT}/api/version" >/dev/null \
  || fail "web /api/version not reachable"
curl -fsS --max-time 10 "http://127.0.0.1:${WEB_PORT}/api/status" >/dev/null \
  || fail "web /api/status not reachable"

log "testing Web page selection against a local IPP capture server (no printer)"
# node:test also runs when invoked as a normal main script. Avoid the Node22
# subprocess reporter IPC path, which can corrupt mixed Unicode application logs;
# all assertions and the nonzero-on-failure test harness remain enabled.
docker exec -e PRINT_SELECTION_TEST_ONLY=1 "$MAIN" node /app/tests/print-selection.integration.cjs

log "restarting main container to prove queue persistence"
docker restart "$MAIN" >/dev/null
wait_healthy "$MAIN" 240
docker exec "$MAIN" lpstat -h 127.0.0.1:631 -p "$QUEUE" | grep -q "$QUEUE" \
  || fail "queue did not survive container restart"
curl -fsS --max-time 10 "http://127.0.0.1:${WEB_PORT}/api/version" >/dev/null \
  || fail "web did not recover after restart"

log "starting discovery advertiser (shares main network namespace)"
docker run -d --name "$DISC" --network "container:$MAIN" \
  --user 65534:65534 --read-only --cap-drop ALL \
  --security-opt no-new-privileges \
  --tmpfs /run/print-center:mode=1777 \
  --tmpfs /tmp:mode=1777 \
  --health-cmd "python3 /opt/print-center/discovery.py --check" \
  --health-interval 10s --health-timeout 5s --health-retries 3 --health-start-period 10s \
  -e PYTHONDONTWRITEBYTECODE=1 \
  -e ADVERTISE_IP="$MAIN_IP" \
  -e CUPS_DISCOVERY_URL=http://127.0.0.1:631 \
  -e PRINTER_NAME="$QUEUE" \
  -e MDNS_SERVICE_NAME="$SERVICE_NAME" \
  -e DISCOVERY_POLL_SECONDS=2 \
  "$IMAGE" python3 /opt/print-center/discovery.py >/dev/null

deadline=$(( SECONDS + 60 ))
until docker exec "$DISC" python3 /opt/print-center/discovery.py --check >/dev/null 2>&1; do
  (( SECONDS < deadline )) || fail "discovery publisher never became healthy"
  sleep 2
done
log "discovery publisher healthy"

log "verifying DNS-SD and IPP from a separate container"
docker run --rm --name "$VERIFY" --network "$NET" \
  -v "$SCRIPT_DIR/verify_dns_sd.py:/tests/verify_dns_sd.py:ro" \
  -e MDNS_NAME="$SERVICE_NAME" -e EXPECT_IP="$MAIN_IP" \
  -e EXPECT_PORT=631 -e QUEUE="$QUEUE" \
  "$IMAGE" python3 /tests/verify_dns_sd.py \
    --name "$SERVICE_NAME" --ip "$MAIN_IP" --port 631 --queue "$QUEUE" \
    --timeout 60 $( [[ "${REQUIRE_SUBTYPE:-1}" == "0" ]] && printf %s --allow-missing-subtype )

if [[ "${SKIP_REMOVAL_CHECK:-0}" != "1" ]]; then
  log "checking goodbye/withdrawal after stopping the advertiser"
  docker run -d --name "$WATCH" --network "$NET" \
    -v "$SCRIPT_DIR/verify_dns_sd.py:/tests/verify_dns_sd.py:ro" \
    -v "$READY_DIR:/watch" \
    "$IMAGE" python3 /tests/verify_dns_sd.py \
      --name "$SERVICE_NAME" --ip "$MAIN_IP" --port 631 --queue "$QUEUE" \
      --timeout 60 --watch-removal --ready-file "$READY_IN_CONTAINER" >/dev/null
  deadline=$(( SECONDS + 60 ))
  until [[ -s "$READY_DIR/ready" ]]; do
    if [[ "$(docker inspect -f '{{.State.Running}}' "$WATCH" 2>/dev/null || echo false)" != "true" ]]; then
      fail "verifier exited before discovering the service (see sanitized logs)"
    fi
    (( SECONDS < deadline )) || fail "verifier never discovered the service for removal"
    sleep 1
  done
  grep -qE '^[0-9]+(\.[0-9]+)?$' "$READY_DIR/ready" \
    || fail "verifier ready marker is not a valid timestamp"
  docker stop "$DISC" >/dev/null
  exit_code="$(docker wait "$WATCH" 2>/dev/null | tail -n1)"
  [[ -n "$exit_code" ]] || exit_code="$(docker inspect -f '{{.State.ExitCode}}' "$WATCH" 2>/dev/null || echo 1)"
  docker rm -f "$WATCH" >/dev/null 2>&1 || true
  [[ "$exit_code" == "0" ]] || fail "DNS-SD withdrawal was not observed (exit $exit_code)"
fi

log "PASS: queue, IPP 2.0 capabilities, web status, restart persistence and DNS-SD discovery"
