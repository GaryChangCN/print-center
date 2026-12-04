"""Minimal, dependency-free IPP client used only for printer capability discovery.

Only Get-Printer-Attributes (0x000B) is implemented. No job submission, no
redirects, no credentials in URLs, bounded response size, bounded timeout.
"""

from __future__ import annotations

import socket
import struct
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

MAX_RESPONSE_BYTES = 1024 * 1024
DEFAULT_TIMEOUT = 5.0

# Delimiter tags (RFC 8011 3.5.1).
_TAG_OPERATION_ATTRIBUTES = 0x01
_TAG_JOB_ATTRIBUTES = 0x02
_TAG_END_OF_ATTRIBUTES = 0x03
_TAG_PRINTER_ATTRIBUTES = 0x04
_TAG_UNSUPPORTED_ATTRIBUTES = 0x05

# Value tags we decode explicitly; everything else is kept as bytes.
_TAG_INTEGER = 0x21
_TAG_BOOLEAN = 0x22
_TAG_ENUM = 0x23
_TAG_DATE_TIME = 0x31
_TAG_RESOLUTION = 0x32
_TAG_RANGE_OF_INTEGER = 0x33
_TAG_BEGIN_COLLECTION = 0x34
_TAG_END_COLLECTION = 0x37
_TEXT_TAGS = frozenset({0x41, 0x42, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49})

OP_GET_PRINTER_ATTRIBUTES = 0x000B

_REQUESTED_ATTRIBUTES = (
    'printer-name',
    'printer-is-shared',
    'printer-state',
    'printer-state-reasons',
    'printer-make-and-model',
    'printer-info',
    'printer-location',
    'printer-uuid',
    'document-format-supported',
    'urf-supported',
    'color-supported',
    'sides-supported',
    'media-supported',
    'print-color-mode-supported',
    'queued-job-count',
)

_PRINTER_STATES = {3: 'idle', 4: 'processing', 5: 'stopped'}


class IppError(Exception):
    """Transport, protocol or non-success IPP status."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class PrinterAttributes:
    """Decoded printer attributes plus the raw status code."""

    status_code: int = 0
    group: dict[str, Any] = field(default_factory=dict)

    def get(self, name: str) -> Any:
        return self.group.get(name)

    def values(self, name: str) -> list[Any]:
        value = self.group.get(name)
        if value is None:
            return []
        return value if isinstance(value, list) else [value]

    @property
    def state(self) -> str | None:
        state = self.get('printer-state')
        return _PRINTER_STATES.get(state, None) if isinstance(state, int) else None

    @property
    def is_shared(self) -> bool:
        return self.get('printer-is-shared') is True

    @property
    def name(self) -> str | None:
        value = self.get('printer-name')
        return value if isinstance(value, str) else None

    @property
    def document_formats(self) -> list[str]:
        return [value for value in self.values('document-format-supported') if isinstance(value, str)]

    @property
    def urf(self) -> list[str]:
        return [value for value in self.values('urf-supported') if isinstance(value, str)]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: a printer URL must not be silently rewritten."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401 - urllib hook
        raise urllib.error.HTTPError(req.full_url, code, 'redirect refused', headers, fp)


def _encode_attribute(tag: int, name: str, value: bytes) -> bytes:
    encoded_name = name.encode('utf-8')
    return bytes([tag]) + struct.pack('>H', len(encoded_name)) + encoded_name + struct.pack('>H', len(value)) + value


def _encode_string(tag: int, name: str, value: str) -> bytes:
    return _encode_attribute(tag, name, value.encode('utf-8'))


def build_get_printer_attributes(printer_url: str, request_id: int = 1) -> bytes:
    """Serialize a Get-Printer-Attributes request."""
    body = bytearray(b'\x01\x01' + struct.pack('>H', OP_GET_PRINTER_ATTRIBUTES) + struct.pack('>I', request_id))
    body.append(_TAG_OPERATION_ATTRIBUTES)
    body += _encode_string(0x47, 'attributes-charset', 'utf-8')  # charset
    body += _encode_string(0x48, 'attributes-natural-language', 'en')  # naturalLanguage
    body += _encode_string(0x45, 'printer-uri', printer_url)  # uri
    for index, name in enumerate(_REQUESTED_ATTRIBUTES):
        body += _encode_string(0x44, 'requested-attributes' if index == 0 else '', name)
    body.append(_TAG_END_OF_ATTRIBUTES)
    return bytes(body)


def _validate_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ('http', 'https'):
        raise IppError('printer URL must use http or https')
    if not parts.hostname:
        raise IppError('printer URL has no host')
    if parts.username is not None or parts.password is not None:
        raise IppError('printer URL must not embed credentials')
    try:
        # Accessing .port raises ValueError for "host:99999" or non-numeric ports.
        parts.port
    except ValueError:
        raise IppError('printer URL has an invalid port') from None
    return url


def _decode_value(tag: int, value: bytes) -> Any:
    if tag in (_TAG_INTEGER, _TAG_ENUM):
        if len(value) == 4:
            return struct.unpack('>i', value)[0]
        return value
    if tag == _TAG_BOOLEAN:
        return value == b'\x01' if len(value) == 1 else value
    if tag in _TEXT_TAGS:
        return value.rstrip(b'\x00').decode('utf-8', 'replace')
    if tag == _TAG_RESOLUTION and len(value) == 9:
        x, y, units = struct.unpack('>iiB', value)
        return {'x': x, 'y': y, 'units': 'dpi' if units == 3 else units}
    if tag == _TAG_RANGE_OF_INTEGER and len(value) == 8:
        lower, upper = struct.unpack('>ii', value)
        return [lower, upper]
    if tag == _TAG_DATE_TIME and len(value) == 11:
        return value.hex()
    return value


def _parse_response(payload: bytes) -> PrinterAttributes:
    if len(payload) < 8:
        raise IppError('short IPP response')
    major, minor, status_code, _request_id = struct.unpack('>BBHI', payload[:8])
    if (major, minor) not in ((1, 0), (1, 1), (2, 0), (2, 1), (2, 2)):
        raise IppError(f'unsupported IPP version {major}.{minor}')
    result = PrinterAttributes(status_code=status_code)
    offset = 8
    current: dict[str, Any] = result.group
    last_name: str | None = None

    def need(count: int) -> None:
        if offset + count > len(payload):
            raise IppError('truncated IPP response')

    while offset < len(payload):
        tag = payload[offset]
        offset += 1
        if tag == _TAG_END_OF_ATTRIBUTES:
            break
        if tag < 0x10:  # delimiter: switch group
            last_name = None
            if tag == _TAG_PRINTER_ATTRIBUTES:
                current = result.group
            elif tag in (_TAG_OPERATION_ATTRIBUTES, _TAG_JOB_ATTRIBUTES, _TAG_UNSUPPORTED_ATTRIBUTES):
                current = {}
            continue
        need(2)
        name_len = struct.unpack('>H', payload[offset:offset + 2])[0]
        offset += 2
        need(name_len + 2)
        name = payload[offset:offset + name_len].decode('utf-8', 'replace')
        offset += name_len
        value_len = struct.unpack('>H', payload[offset:offset + 2])[0]
        offset += 2
        need(value_len)
        raw = payload[offset:offset + value_len]
        offset += value_len

        if tag == _TAG_BEGIN_COLLECTION:
            depth = 1
            while depth > 0 and offset < len(payload):
                inner = payload[offset]
                offset += 1
                if inner == _TAG_END_OF_ATTRIBUTES:
                    depth = 0
                    break
                if inner < 0x10:
                    continue
                need(2)
                inner_name_len = struct.unpack('>H', payload[offset:offset + 2])[0]
                offset += 2 + inner_name_len
                need(2)
                inner_value_len = struct.unpack('>H', payload[offset:offset + 2])[0]
                offset += 2 + inner_value_len
                if inner == _TAG_BEGIN_COLLECTION:
                    depth += 1
                elif inner == _TAG_END_COLLECTION:
                    depth -= 1
            last_name = None
            continue

        if name == '' and last_name is not None:
            name = last_name
        else:
            last_name = name or None
        if not name:
            continue
        decoded = _decode_value(tag, raw)
        if name in current:
            existing = current[name]
            current[name] = existing + [decoded] if isinstance(existing, list) else [existing, decoded]
        else:
            current[name] = decoded

    return result


def get_printer_attributes(
    printer_url: str,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> PrinterAttributes:
    """Fetch printer attributes; raises IppError on failure or non-success status."""
    _validate_url(printer_url)
    payload = build_get_printer_attributes(printer_url)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    request = urllib.request.Request(
        printer_url,
        data=payload,
        method='POST',
        headers={'Content-Type': 'application/ipp', 'Accept': 'application/ipp'},
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read(max_bytes + 1)
    except urllib.error.HTTPError as error:
        raise IppError(f'IPP HTTP error {error.code}') from None
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as error:
        raise IppError(f'IPP transport error: {type(error).__name__}') from None
    if len(body) > max_bytes:
        raise IppError('IPP response too large')
    result = _parse_response(body)
    if result.status_code != 0:
        raise IppError(f'IPP status 0x{result.status_code:04x}', status_code=result.status_code)
    return result
