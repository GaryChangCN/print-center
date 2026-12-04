#!/usr/bin/env python3
"""Verify Print Center DNS-SD advertisement and IPP capabilities.

Runs as its own container on the same Docker network as the main container:

  python3 verify_dns_sd.py --name "Print Center Smoke" --ip 172.20.0.2 \
      --port 631 --queue Test_Printer --timeout 60 [--watch-removal --ready-file /tmp/ready]

Checks (read-only, never prints):
  * the instance is browsable as both _ipp._tcp and _universal._sub._ipp._tcp
    (strict by default: a missing subtype fails the run, never a warning)
  * SRV port and A record point at the expected IP/port
  * TXT carries rp=printers/<queue>, pdl with PDF/URF/PWG, and a real URF list
  * IPP Get-Printer-Attributes over that URI reports PDF/URF/PWG-Raster and IPP 2.0
  * with --watch-removal: waits for the DNS-SD goodbye after the advertiser stops
"""
from __future__ import annotations

import argparse
import socket
import struct
import sys
import threading
import time

from zeroconf import ServiceBrowser, ServiceInfo, ServiceListener, Zeroconf

IPP_TYPES = ("_ipp._tcp.local.", "_universal._sub._ipp._tcp.local.")
REQUIRED_FORMATS = ("application/pdf", "image/urf", "image/pwg-raster")


def log(message: str) -> None:
    print(f"[verify] {message}", flush=True)


def fail(message: str) -> "None":
    print(f"[verify] FAIL: {message}", file=sys.stderr, flush=True)
    raise SystemExit(1)


def _txt(info: ServiceInfo) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw_key, raw_value in (info.properties or {}).items():
        key = raw_key.decode("utf-8", "replace") if isinstance(raw_key, bytes) else str(raw_key)
        if raw_value is None:
            out[key] = ""
        else:
            out[key] = raw_value.decode("utf-8", "replace") if isinstance(raw_value, bytes) else str(raw_value)
    return out


def _addresses(info: ServiceInfo) -> list[str]:
    parsed = getattr(info, "parsed_scoped_addresses", None)
    if callable(parsed):
        try:
            return [a.split("%", 1)[0] for a in parsed()]
        except Exception:  # pragma: no cover - depends on zeroconf version
            pass
    out = []
    for raw in getattr(info, "addresses", []) or []:
        try:
            out.append(socket.inet_ntoa(raw))
        except OSError:
            continue
    return out


class Collector(ServiceListener):
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.found: dict[str, set[str]] = {t: set() for t in IPP_TYPES}
        self.removed: set[str] = set()

    def add_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        with self.lock:
            self.found.setdefault(type_, set()).add(name)

    def update_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        self.add_service(zc, type_, name)

    def remove_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        with self.lock:
            self.removed.add(name)

    def names(self) -> set[str]:
        with self.lock:
            out: set[str] = set()
            for values in self.found.values():
                out |= {n for n in values if n not in self.removed}
            return out


def wait_for_service(zc: Zeroconf, collector: Collector, expected: str, timeout: float) -> ServiceInfo:
    deadline = time.monotonic() + timeout
    last_error = "not seen yet"
    while time.monotonic() < deadline:
        for name in sorted(collector.names()):
            info = zc.get_service_info("_ipp._tcp.local.", name, timeout=2000)
            if info is None:
                last_error = f"could not resolve {name}"
                continue
            if expected and not name.startswith(expected):
                continue
            return info
        time.sleep(0.5)
    fail(f"DNS-SD service {expected!r} not discovered within {timeout:.0f}s ({last_error})")
    raise SystemExit(1)


def check_two_types(collector: Collector, expected: str, timeout: float,
                    require_subtype: bool = True) -> None:
    deadline = time.monotonic() + timeout
    ok_ipp = ok_sub = False
    while time.monotonic() < deadline:
        with collector.lock:
            standard_name = expected + '._ipp._tcp.local.'
            ok_ipp = standard_name in collector.found.get(IPP_TYPES[0], set())
            ok_sub = standard_name in collector.found.get(IPP_TYPES[1], set())
        if ok_ipp and ok_sub:
            log("browsable as _ipp._tcp and _universal._sub._ipp._tcp")
            return
        if ok_ipp and not require_subtype:
            break
        time.sleep(0.5)
    if ok_ipp and not ok_sub:
        message = ("advertised without the _universal subtype; "
                   "AirPrint 2 browsing would be incomplete")
        if require_subtype:
            fail(message)
        log(f"DEGRADED (explicitly allowed by --allow-missing-subtype): {message}")
        return
    with collector.lock:
        seen = {t: sorted(v) for t, v in collector.found.items()}
    fail(f"missing one of the advertised types: {seen}")


def check_txt(info: ServiceInfo, queue: str, ip: str, port: int) -> None:
    txt = _txt(info)
    if int(info.port or 0) != port:
        fail(f"SRV port is {info.port}, expected {port}")
    addrs = _addresses(info)
    if ip not in addrs:
        fail(f"A record {addrs} does not contain {ip}")
    rp = txt.get("rp", "")
    if rp != f"printers/{queue}":
        fail(f"TXT rp={rp!r}, expected printers/{queue}")
    pdl = {p.strip().lower() for p in txt.get("pdl", "").split(",") if p.strip()}
    for fmt in REQUIRED_FORMATS:
        if fmt not in pdl:
            fail(f"TXT pdl lacks {fmt} (has {sorted(pdl)})")
    urf = [u for u in txt.get("URF", "").split(",") if u.strip()]
    if not urf:
        fail("TXT URF is empty")
    if txt.get("txtvers") not in {"1", "2"}:
        fail(f"TXT txtvers={txt.get('txtvers')!r}")
    log(f"TXT ok: rp={rp} pdl={len(pdl)} formats urf={','.join(urf)}")


def ipp_get_attributes(ip: str, port: int, queue: str, timeout: float = 10.0) -> dict[str, list[object]]:
    def attr(tag: int, name: str, values: list[str]) -> bytes:
        out = b""
        for index, value in enumerate(values):
            n = (name if index == 0 else "").encode()
            v = value.encode()
            out += struct.pack(">BH", tag, len(n)) + n + struct.pack(">H", len(v)) + v
        return out

    wanted = [
        "document-format-supported", "document-format-preferred", "urf-supported",
        "ipp-versions-supported", "printer-is-shared", "printer-state",
        "pwg-raster-document-resolution-supported", "printer-uri-supported",
    ]
    body = struct.pack(">BBHI", 1, 1, 11, 1) + b"\x01"
    body += attr(0x47, "attributes-charset", ["utf-8"])
    body += attr(0x48, "attributes-natural-language", ["en"])
    body += attr(0x45, "printer-uri", [f"ipp://{ip}:{port}/printers/{queue}"])
    body += attr(0x42, "requesting-user-name", ["readonly-verify"])
    body += attr(0x44, "requested-attributes", wanted)
    body += b"\x03"
    path = f"/printers/{queue}"
    request = (
        f"POST {path} HTTP/1.1\r\nHost: {ip}:{port}\r\nContent-Type: application/ipp\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    ).encode() + body

    sock = socket.create_connection((ip, port), timeout=timeout)
    try:
        sock.sendall(request)
        chunks = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        sock.close()
    raw = b"".join(chunks)
    head, _, payload = raw.partition(b"\r\n\r\n")
    status = head.split(b"\r\n", 1)[0].decode("latin1")
    if "200" not in status:
        fail(f"IPP Get-Printer-Attributes returned {status}")

    tags = {0x21: "integer", 0x23: "enum", 0x22: "boolean", 0x36: "resolution", 0x33: "range"}
    attrs: dict[str, list[object]] = {}
    current = ""
    index = 8
    while index < len(payload):
        tag = payload[index]
        index += 1
        if tag == 0x03:
            break
        if tag < 0x10:
            continue
        name_len = struct.unpack(">H", payload[index:index + 2])[0]
        index += 2
        name = payload[index:index + name_len].decode("utf-8", "replace")
        index += name_len
        value_len = struct.unpack(">H", payload[index:index + 2])[0]
        index += 2
        value = payload[index:index + value_len]
        index += value_len
        # A zero-length name means "another value of the previous attribute".
        if name:
            current = name
        kind = tags.get(tag)
        if kind in ("integer", "enum"):
            parsed: object = struct.unpack(">i", value)[0]
        elif kind == "boolean":
            parsed = bool(value[0])
        else:
            parsed = value.decode("utf-8", "replace")
        attrs.setdefault(current, []).append(parsed)
    return attrs


def check_ipp(ip: str, port: int, queue: str) -> None:
    attrs = ipp_get_attributes(ip, port, queue)
    formats = {str(v).lower() for v in attrs.get("document-format-supported", [])}
    for fmt in REQUIRED_FORMATS:
        if fmt not in formats:
            fail(f"IPP document-format-supported lacks {fmt}")
    preferred = str((attrs.get("document-format-preferred") or [""])[0]).lower()
    if preferred and preferred != "application/pdf":
        log(f"note: preferred format is {preferred}")
    urf = [str(v) for v in attrs.get("urf-supported", []) if str(v).strip()]
    if not urf:
        fail("IPP urf-supported is empty")
    versions = {str(v) for v in attrs.get("ipp-versions-supported", [])}
    if "2.0" not in versions:
        fail(f"IPP lacks version 2.0 ({sorted(versions)})")
    shared = attrs.get("printer-is-shared", [])
    if not shared or shared[0] is not True:
        fail("printer-is-shared is not true")
    log(f"IPP ok: formats={len(formats)} urf={','.join(urf)[:60]} versions={','.join(sorted(versions))}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True, help="DNS-SD instance label prefix")
    parser.add_argument("--ip", required=True, help="expected advertised IPv4")
    parser.add_argument("--port", type=int, default=631)
    parser.add_argument("--queue", required=True, help="CUPS queue name (rp=printers/<queue>)")
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--allow-missing-subtype", action="store_true",
                        help="debugging only: continue when the _universal subtype is "
                             "missing (default is to fail)")
    parser.add_argument("--watch-removal", action="store_true",
                        help="after discovery, wait for the DNS-SD goodbye")
    parser.add_argument("--ready-file", default="",
                        help="marker file written once discovery succeeded (removal mode)")
    args = parser.parse_args()

    zeroconf = Zeroconf()
    collector = Collector()
    browsers = [ServiceBrowser(zeroconf, service_type, collector) for service_type in IPP_TYPES]
    try:
        info = wait_for_service(zeroconf, collector, args.name, args.timeout)
        check_two_types(collector, args.name, min(args.timeout, 20.0),
                        require_subtype=not args.allow_missing_subtype)
        check_txt(info, args.queue, args.ip, args.port)
        check_ipp(args.ip, args.port, args.queue)
        if not args.watch_removal:
            log("PASS: DNS-SD advertisement and IPP capabilities verified")
            return 0

        if args.ready_file:
            with open(args.ready_file, "w", encoding="utf-8") as stream:
                stream.write(str(time.time()))
        log("waiting for DNS-SD goodbye after the advertiser stops")
        deadline = time.monotonic() + args.timeout
        while time.monotonic() < deadline:
            with collector.lock:
                if any(n.startswith(args.name) for n in collector.removed):
                    log("PASS: DNS-SD goodbye observed")
                    return 0
            time.sleep(0.5)
        fail("DNS-SD record was not withdrawn within the timeout")
    finally:
        for browser in browsers:
            browser.cancel()
        zeroconf.close()
    return 1


if __name__ == "__main__":
    sys.exit(main())
