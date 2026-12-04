"""Advertise an existing shared CUPS queue over mDNS so AirPrint clients see it.

This process only publishes; it never accepts print jobs and never talks to the
NAS host. Capabilities come from a live IPP Get-Printer-Attributes query, and the
record is withdrawn as soon as the queue is missing, unshared or unreachable.

Environment:
  ADVERTISE_IP          IPv4 address to advertise and to bind the mDNS socket to (required)
  CUPS_DISCOVERY_URL    IPP base URL (default http://127.0.0.1:631)
  PRINTER_NAME          CUPS queue name (default Brother_DCP-1618W)
  MDNS_HOSTNAME         service host name (default print-center-<ip without dots>.local.)
  DISCOVERY_POLL_SECONDS  poll interval, clamped to 5-10 (default 7)
  DISCOVERY_HEALTH_FILE health JSON path (default /run/print-center/discovery-health.json)

CLI:
  discovery.py            run until SIGTERM/SIGINT
  discovery.py --once     print a capability summary and exit (no publishing)
  discovery.py --check    verify the health file is fresh and published
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import signal
import socket
import sys
import tempfile
import time
from dataclasses import dataclass
from typing import Any, Callable

try:  # package import when loaded as runtime.discovery
    from .ipp import IppError, PrinterAttributes, get_printer_attributes
except ImportError:  # direct execution: python3 /opt/print-center/discovery.py
    from ipp import IppError, PrinterAttributes, get_printer_attributes  # type: ignore

SERVICE_TYPE = '_ipp._tcp.local.'
SUBTYPE = '_universal._sub._ipp._tcp.local.'
DEFAULT_PORT = 631
MIN_POLL, MAX_POLL = 5, 10
DEFAULT_SERVICE_NAME = 'Print Center Printer'

# DNS-SD TXT strings are limited to 255 bytes each; advertise only well-known
# AirPrint/Mopria renderable formats, in preference order.
PREFERRED_PDL = (
    'application/pdf',
    'image/urf',
    'image/pwg-raster',
    'image/jpeg',
    'image/png',
    'image/tiff',
    'application/postscript',
    'text/plain',
)
TXT_STRING_LIMIT = 255
UUID_PREFIX = 'urn:uuid:'

# Formats that must never be advertised as printable by a phone.
_UNUSABLE_FORMATS = {
    'application/octet-stream',
    'application/vnd.cups-command',
    'application/vnd.cups-raw',
    'raw',
    'command',
    'unknown',
}


class DiscoveryFatal(RuntimeError):
    """Unrecoverable condition (mDNS bind or name conflict): stop, do not loop."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def instance_name(attributes: PrinterAttributes | None, settings: Settings) -> str:
    """Stable DNS-SD instance label, deliberately distinct from a stale record."""
    del attributes  # naming must not depend on a transient IPP response
    return settings.service_name or DEFAULT_SERVICE_NAME


@dataclass(frozen=True)
class Settings:
    advertise_ip: str
    cups_url: str = 'http://127.0.0.1:631'
    printer_name: str = 'Brother_DCP-1618W'
    hostname: str = ''
    poll_seconds: int = 7
    health_file: str = '/run/print-center/discovery-health.json'
    port: int = DEFAULT_PORT
    service_name: str = ''

    @property
    def queue_uri(self) -> str:
        return f'{self.cups_url.rstrip("/")}/printers/{self.printer_name}'


def default_hostname(ip: str) -> str:
    return 'print-center-' + ip.replace('.', '-') + '.local.'


def sanitize_hostname(value: str) -> str:
    candidate = value.strip().lower()
    for suffix in ('.local.', '.local'):
        if candidate.endswith(suffix):
            candidate = candidate[: -len(suffix)]
            break
    label = re.sub(r'[^A-Za-z0-9-]', '-', candidate).strip('-') or 'print-center'
    return label + '.local.'


def load_settings(env: dict[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env
    raw_ip = (env.get('ADVERTISE_IP') or '').strip()
    if not raw_ip:
        raise ValueError('ADVERTISE_IP is required')
    ip = str(ipaddress.IPv4Address(raw_ip))
    try:
        poll = int(env.get('DISCOVERY_POLL_SECONDS', '7'))
    except ValueError:
        poll = 7
    poll = min(MAX_POLL, max(MIN_POLL, poll))
    hostname = env.get('MDNS_HOSTNAME') or default_hostname(ip)
    service_name = (env.get('MDNS_SERVICE_NAME') or '').strip()
    return Settings(
        advertise_ip=ip,
        cups_url=(env.get('CUPS_DISCOVERY_URL') or 'http://127.0.0.1:631').strip(),
        printer_name=(env.get('PRINTER_NAME') or 'Brother_DCP-1618W').strip(),
        hostname=sanitize_hostname(hostname),
        poll_seconds=poll,
        health_file=env.get('DISCOVERY_HEALTH_FILE') or '/run/print-center/discovery-health.json',
        service_name=service_name,
    )


def _clip(key: str, value: str, limit: int = TXT_STRING_LIMIT) -> str:
    """Trim a TXT value so `key=value` fits the 255-byte DNS-SD limit."""
    budget = limit - len(key.encode('utf-8')) - 1
    if budget <= 0:
        return ''
    encoded = value.encode('utf-8')
    if len(encoded) <= budget:
        return value
    return encoded[:budget].decode('utf-8', 'ignore')


def _usable_formats(attributes: PrinterAttributes) -> list[str]:
    """Intersect the printer's real formats with the AirPrint-renderable list."""
    supported = {value.strip() for value in attributes.document_formats}
    return [fmt for fmt in PREFERRED_PDL if fmt in supported]


def _urf(attributes: PrinterAttributes) -> list[str]:
    values: list[str] = []
    for value in attributes.urf:
        item = value.strip()
        if not item or item.lower() == 'none':
            continue
        if item not in values:
            values.append(item)
    return values


def _tri_state(attributes: PrinterAttributes) -> str | None:
    value = attributes.get('color-supported')
    if isinstance(value, bool):
        return 'T' if value else 'F'
    return None


def _duplex(attributes: PrinterAttributes) -> str | None:
    sides = [value for value in attributes.values('sides-supported') if isinstance(value, str)]
    if not sides:
        return None
    return 'T' if any('two-sided' in value for value in sides) else 'F'


def build_txt(attributes: PrinterAttributes, settings: Settings, admin_url: str) -> dict[str, str]:
    """Build DNS-SD TXT records strictly from live printer attributes."""
    txt: dict[str, str] = {'txtvers': '1', 'qtotal': '1', 'priority': '0'}
    queue = attributes.name or settings.printer_name
    txt['rp'] = _clip('rp', f'printers/{queue}')
    make_and_model = attributes.get('printer-make-and-model')
    if isinstance(make_and_model, str) and make_and_model:
        txt['ty'] = _clip('ty', make_and_model)
        txt['product'] = _clip('product', f'({make_and_model})')
    txt['adminurl'] = _clip('adminurl', admin_url)
    note = attributes.get('printer-info') or attributes.get('printer-location')
    if isinstance(note, str) and note:
        clipped = _clip('note', note)
        if clipped:
            txt['note'] = clipped
    formats = _usable_formats(attributes)
    if formats:
        pdl = _clip('pdl', ','.join(formats))
        if pdl:
            txt['pdl'] = pdl
    urf = _urf(attributes)
    if urf:
        clipped = _clip('URF', ','.join(urf))
        if clipped:
            txt['URF'] = clipped
    color = _tri_state(attributes)
    if color is not None:
        txt['Color'] = color
    duplex = _duplex(attributes)
    if duplex is not None:
        txt['Duplex'] = duplex
    uuid = attributes.get('printer-uuid')
    if isinstance(uuid, str) and uuid:
        trimmed = uuid[len(UUID_PREFIX):] if uuid.lower().startswith(UUID_PREFIX) else uuid
        if trimmed:
            txt['UUID'] = _clip('UUID', trimmed)
    return txt


def describe(attributes: PrinterAttributes, settings: Settings) -> dict[str, Any]:
    """Non-sensitive capability summary for logs and `--once`."""
    admin_url = f'http://{settings.advertise_ip}:{settings.port}/printers/{attributes.name or settings.printer_name}'
    txt = build_txt(attributes, settings, admin_url)
    return {
        'service': instance_name(attributes, settings),
        'queue': attributes.name or settings.printer_name,
        'shared': attributes.is_shared,
        'state': attributes.state,
        'formats': _usable_formats(attributes),
        'urf': _urf(attributes),
        'color': txt.get('Color'),
        'duplex': txt.get('Duplex'),
        'txtKeys': sorted(txt),
    }


def write_health(path: str, payload: dict[str, Any]) -> None:
    directory = os.path.dirname(path) or '/run/print-center'
    os.makedirs(directory, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix='.discovery-health-', dir=directory)
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as stream:
            json.dump(payload, stream, ensure_ascii=False)
            stream.write('\n')
        try:  # POSIX-only hardening; Windows has no fchmod/chmod semantics here.
            os.chmod(temp, 0o600)
        except OSError:
            pass
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


class Publisher:
    """Polls CUPS and keeps the mDNS record in sync with reality."""

    def __init__(
        self,
        settings: Settings,
        client: Callable[[str], PrinterAttributes] | None = None,
        zeroconf_factory: Callable[[str], Any] | None = None,
        service_info_factory: Callable[[Settings, dict[str, str]], Any] | None = None,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.settings = settings
        self._client = client or (lambda url: get_printer_attributes(url, timeout=5.0))
        self._zeroconf_factory = zeroconf_factory
        self._service_info_factory = service_info_factory
        self._log = log or (lambda message: print(message, flush=True))
        self._zeroconf: Any = None      # base type
        self._sub_zeroconf: Any = None  # AirPrint subtype
        self._infos: list[Any] = []
        self._published_key: tuple | None = None
        self._instance: str = settings.service_name or ''

    # -- zeroconf plumbing -------------------------------------------------
    def _new_zeroconf(self) -> Any:
        """One Zeroconf instance (its own registry and socket).

        The subtype needs a second instance because a single registry is keyed
        by instance name: base and subtype records share the same name (that is
        what makes the subtype PTR a proper alias), so they cannot live in one
        registry. Both bind the same IPv4; python-zeroconf uses SO_REUSEADDR and
        joins multicast, which coexists with a host Avahi.
        """
        if self._zeroconf_factory is not None:
            try:
                return self._zeroconf_factory(self.settings.advertise_ip)
            except Exception as error:
                raise DiscoveryFatal('bind-failed') from error
        from zeroconf import IPVersion, Zeroconf  # lazy: unit tests never need it

        try:
            return Zeroconf(interfaces=[self.settings.advertise_ip], ip_version=IPVersion.V4Only)
        except Exception as error:
            raise DiscoveryFatal('bind-failed') from error

    def _service_specs(self, instance: str) -> list[tuple[str, str]]:
        """Two records sharing one instance name, differing only in service type.

        base:    <Instance>._ipp._tcp.local.             type _ipp._tcp.local.
        subtype: <Instance>._ipp._tcp.local.             type _universal._sub._ipp._tcp.local.

        Registering the same name in two separate Zeroconf registries publishes
        two PTRs whose target is the base instance name, which is the standard
        DNS-SD subtype alias. python-zeroconf has no `subtypes` keyword, and a
        single registry would reject the duplicate name.
        """
        name = f'{instance}.{SERVICE_TYPE}'
        return [(SERVICE_TYPE, name), (SUBTYPE, name)]

    def _service_infos(self, txt: dict[str, str], instance: str) -> list[Any]:
        specs = self._service_specs(instance)
        if self._service_info_factory is not None:
            try:
                return [self._service_info_factory(self.settings, txt, spec) for spec in specs]
            except Exception as error:
                raise DiscoveryFatal('subtype-unsupported') from error
        from zeroconf import ServiceInfo  # lazy

        infos = []
        for type_, name in specs:
            try:
                infos.append(ServiceInfo(
                    type_=type_,
                    name=name,
                    addresses=[socket.inet_aton(self.settings.advertise_ip)],
                    port=self.settings.port,
                    properties=txt,
                    server=self.settings.hostname,
                ))
            except Exception as error:  # BadTypeInNameException and friends
                raise DiscoveryFatal('subtype-unsupported') from error
        return infos

    def _publish(self, txt: dict[str, str], instance: str) -> None:
        key = (instance, self.settings.hostname, self.settings.advertise_ip, self.settings.port,
               tuple(sorted(txt.items())))
        if key == self._published_key and self._infos:
            return
        infos = self._service_infos(txt, instance)
        if not self._infos:
            base = self._new_zeroconf()
            try:
                subtype = self._new_zeroconf()
            except Exception:
                base.close()
                raise
            registered: list[tuple[Any, Any]] = []
            try:
                base.register_service(infos[0])
                registered.append((base, infos[0]))
                subtype.register_service(infos[1])
                registered.append((subtype, infos[1]))
            except Exception as error:
                for client, info in reversed(registered):
                    try:
                        client.unregister_service(info)
                    except Exception:
                        pass
                for client in (base, subtype):
                    try:
                        client.close()
                    except Exception:
                        pass
                name = type(error).__name__
                raise DiscoveryFatal('name-conflict' if 'NonUnique' in name else 'publish-failed') from error
            self._zeroconf, self._sub_zeroconf = base, subtype
            self._infos = infos
            self._log(f'discovery: advertised {instance} (base + subtype)')
        else:
            for client, old, new in zip((self._zeroconf, self._sub_zeroconf), self._infos, infos):
                if hasattr(new, 'name') and hasattr(old, 'name'):
                    new.name = old.name
                if hasattr(new, 'server') and hasattr(old, 'server'):
                    new.server = old.server
                client.update_service(new)
            self._infos = infos
            self._log(f'discovery: updated {instance}')
        self._published_key = key

    def _withdraw(self) -> None:
        if not self._infos:
            return
        try:
            for client, info in zip((self._sub_zeroconf, self._zeroconf), reversed(self._infos)):
                if client is None:
                    continue
                try:
                    client.unregister_service(info)
                except Exception:
                    pass
            self._log('discovery: withdrawn')
        finally:
            self._infos = []
            self._published_key = None
            # Re-advertising after an outage must not leak the old listeners.
            for attribute in ('_sub_zeroconf', '_zeroconf'):
                client = getattr(self, attribute, None)
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
                    setattr(self, attribute, None)

    # -- one poll ----------------------------------------------------------
    def poll_once(self) -> dict[str, Any]:
        try:
            attributes = self._client(self.settings.queue_uri)
        except IppError as error:
            self._withdraw()
            return {'ok': False, 'published': False, 'state': 'unreachable', 'reason': str(error)}
        if attributes.name and attributes.name != self.settings.printer_name:
            self._withdraw()
            return {'ok': False, 'published': False, 'state': 'queue-mismatch', 'reason': 'CUPS returned a different queue'}
        if not attributes.is_shared:
            self._withdraw()
            return {'ok': False, 'published': False, 'state': 'not-shared', 'reason': 'printer-is-shared is not true'}
        if attributes.state == 'stopped':
            self._withdraw()
            return {'ok': False, 'published': False, 'state': 'stopped', 'reason': 'printer-state is stopped'}
        admin_url = f'http://{self.settings.advertise_ip}:{self.settings.port}/printers/{attributes.name or self.settings.printer_name}'
        txt = build_txt(attributes, self.settings, admin_url)
        instance = self._instance or instance_name(attributes, self.settings)
        self._instance = instance
        try:
            self._publish(txt, instance)
        except DiscoveryFatal:
            raise
        except Exception as error:  # transient zeroconf failure: retry next poll
            self._withdraw()
            return {'ok': False, 'published': False, 'state': 'publish-failed', 'reason': type(error).__name__}
        return {'ok': True, 'published': True, 'state': attributes.state or 'idle', 'reason': None, 'txt': txt}

    def close(self) -> None:
        self._withdraw()
        for attribute in ('_sub_zeroconf', '_zeroconf'):
            client = getattr(self, attribute, None)
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
                setattr(self, attribute, None)


def _health_payload(settings: Settings, result: dict[str, Any]) -> dict[str, Any]:
    # Deliberately no IP, username, serial or service URLs containing them.
    return {
        'ok': bool(result.get('ok')),
        'published': bool(result.get('published')),
        'state': result.get('state'),
        'reason': result.get('reason'),
        'queue': settings.printer_name,
        'pollSeconds': settings.poll_seconds,
        'updatedAt': int(time.time()),
    }


def run(settings: Settings, publisher: Publisher, sleep: Callable[[float], None] = time.sleep) -> int:
    stop = {'value': False}

    def request_stop(signum, _frame):  # noqa: ANN001 - signal handler
        stop['value'] = True

    for name in ('SIGTERM', 'SIGINT'):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), request_stop)
    try:
        while not stop['value']:
            try:
                result = publisher.poll_once()
            except DiscoveryFatal as error:
                write_health(settings.health_file, {
                    **_health_payload(settings, {'ok': False, 'published': False}),
                    'state': error.code, 'reason': error.code,
                })
                print(f'discovery: fatal {error.code}', file=sys.stderr, flush=True)
                return 1
            write_health(settings.health_file, _health_payload(settings, result))
            for _ in range(settings.poll_seconds * 10):
                if stop['value']:
                    break
                sleep(0.1)
    finally:
        publisher.close()
    return 0


def check_health(path: str, poll_seconds: int = 7) -> int:
    try:
        with open(path, encoding='utf-8') as stream:
            payload = json.load(stream)
    except (OSError, ValueError):
        print(json.dumps({'ok': False, 'reason': 'health file unreadable'}), flush=True)
        return 1
    fresh = int(time.time()) - int(payload.get('updatedAt', 0)) <= max(30, poll_seconds * 3)
    ok = bool(payload.get('ok')) and bool(payload.get('published')) and fresh
    print(json.dumps({**payload, 'fresh': fresh, 'ok': ok}, ensure_ascii=False), flush=True)
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='AirPrint/mDNS discovery publisher')
    parser.add_argument('--once', action='store_true', help='print capability summary and exit')
    parser.add_argument('--check', '--checkhealth', dest='check', action='store_true',
                        help='verify the health file')
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
    except ValueError as error:
        print(json.dumps({'ok': False, 'reason': str(error)}), flush=True)
        return 2
    if args.check:
        return check_health(settings.health_file, settings.poll_seconds)
    if args.once:
        try:
            attributes = get_printer_attributes(settings.queue_uri, timeout=5.0)
        except IppError as error:
            print(json.dumps({'ok': False, 'reason': str(error)}), flush=True)
            return 1
        summary = describe(attributes, settings)
        print(json.dumps(summary, ensure_ascii=False), flush=True)
        return 0 if attributes.is_shared else 1
    publisher = Publisher(settings)
    try:
        return run(settings, publisher)
    except Exception as error:  # last-resort: report and stop
        write_health(settings.health_file, {
            'ok': False, 'published': False, 'state': 'fatal',
            'reason': type(error).__name__, 'queue': settings.printer_name,
            'pollSeconds': settings.poll_seconds, 'updatedAt': int(time.time()),
        })
        print(f'discovery: fatal {type(error).__name__}', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
