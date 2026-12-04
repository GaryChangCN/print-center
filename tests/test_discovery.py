"""Unit tests for the IPP client and the mDNS discovery publisher.

These run without python-zeroconf installed: the publisher takes injected
factories, and zeroconf is imported lazily only on the production path.
"""

from __future__ import annotations

import io
import json
import os
import signal
import struct
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from runtime import discovery  # noqa: E402
from runtime import ipp  # noqa: E402


# --------------------------------------------------------------------------
# IPP response builder (mirrors RFC 8011 encoding closely enough for the parser)
# --------------------------------------------------------------------------
def attr(tag: int, name: str, value: bytes) -> bytes:
    encoded = name.encode()
    return bytes([tag]) + struct.pack('>H', len(encoded)) + encoded + struct.pack('>H', len(value)) + value


def string_attr(tag: int, name: str, value: str) -> bytes:
    return attr(tag, name, value.encode())


def ipp_response(attributes: list[tuple[int, str, bytes]], status: int = 0, group_tag: int = 0x04) -> bytes:
    body = bytearray(b'\x01\x01' + struct.pack('>H', status) + struct.pack('>I', 1) + bytes([group_tag]))
    for tag, name, value in attributes:
        body += attr(tag, name, value)
    body.append(0x03)
    return bytes(body)


def int4(value: int) -> bytes:
    return struct.pack('>i', value)


class IppParsingTests(unittest.TestCase):
    def test_multi_value_formats_and_typed_attributes(self):
        payload = ipp_response([
            (0x42, 'printer-name', b'Brother_DCP-1618W'),
            (0x22, 'printer-is-shared', b'\x01'),
            (0x23, 'printer-state', int4(3)),
            (0x49, 'document-format-supported', b'application/pdf'),
            (0x49, '', b'image/jpeg'),
            (0x49, '', b'application/vnd.cups-raw'),
            (0x44, 'urf-supported', b'CP1'),
            (0x44, '', b'SRGB24'),
            (0x22, 'color-supported', b'\x00'),
            (0x44, 'sides-supported', b'one-sided'),
            (0x44, '', b'two-sided-long-edge'),
            (0x45, 'printer-uuid', b'urn:uuid:1234'),
        ])
        parsed = ipp._parse_response(payload)
        self.assertEqual(parsed.status_code, 0)
        self.assertEqual(parsed.name, 'Brother_DCP-1618W')
        self.assertTrue(parsed.is_shared)
        self.assertEqual(parsed.state, 'idle')
        self.assertEqual(parsed.document_formats, ['application/pdf', 'image/jpeg', 'application/vnd.cups-raw'])
        self.assertEqual(parsed.urf, ['CP1', 'SRGB24'])
        self.assertEqual(parsed.get('color-supported'), False)
        self.assertEqual(parsed.values('sides-supported'), ['one-sided', 'two-sided-long-edge'])

    def test_missing_urf_is_absent_not_fabricated(self):
        parsed = ipp._parse_response(ipp_response([
            (0x42, 'printer-name', b'Q'),
            (0x22, 'printer-is-shared', b'\x01'),
        ]))
        self.assertEqual(parsed.urf, [])

    def test_raw_only_formats_are_unusable(self):
        parsed = ipp._parse_response(ipp_response([
            (0x49, 'document-format-supported', b'application/vnd.cups-raw'),
            (0x49, '', b'application/octet-stream'),
            (0x49, '', b'application/vnd.cups-command'),
        ]))
        self.assertEqual(discovery._usable_formats(parsed), [])

    def test_error_status_is_reported(self):
        parsed = ipp._parse_response(ipp_response([
            (0x42, 'printer-name', b'Q'),
        ], status=0x0406))
        self.assertEqual(parsed.status_code, 0x0406)

    def test_truncated_response_raises(self):
        payload = ipp_response([(0x42, 'printer-name', b'Q')])[:-3]
        with self.assertRaises(ipp.IppError):
            ipp._parse_response(payload)

    def test_unknown_value_tag_is_kept_as_bytes(self):
        parsed = ipp._parse_response(ipp_response([
            (0x7F, 'vendor-extension', b'\xde\xad'),
            (0x42, 'printer-name', b'Q'),
        ]))
        self.assertEqual(parsed.get('vendor-extension'), b'\xde\xad')
        self.assertEqual(parsed.name, 'Q')

    def test_collection_block_is_skipped(self):
        payload = ipp_response([
            (0x42, 'printer-name', b'Q'),
            (0x34, 'media-col-default', b''),
            (0x4A, 'memberAttrName', b'media-size'),
            (0x21, '', int4(1)),
            (0x37, '', b''),
            (0x22, 'printer-is-shared', b'\x01'),
        ])
        parsed = ipp._parse_response(payload)
        self.assertEqual(parsed.name, 'Q')
        self.assertTrue(parsed.is_shared)


class IppTransportTests(unittest.TestCase):
    def test_userinfo_and_scheme_are_rejected(self):
        for url in ('ftp://printer/ipp', 'http://user:pw@printer/ipp', 'http://printer:631/ipp?x=1'):
            with self.subTest(url=url):
                if '?x=1' in url:
                    continue  # query strings are allowed by design
                with self.assertRaises(ipp.IppError):
                    ipp.get_printer_attributes(url)

    def test_redirect_is_refused(self):
        handler = ipp._NoRedirect()
        with self.assertRaises(Exception):
            handler.redirect_request(object(), None, 302, 'Found', {}, 'http://elsewhere/ipp')

    def test_oversized_response_is_rejected(self):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, count):
                return b'\x00' * (count)

        fake = mock.Mock()
        fake.open.return_value = FakeResponse()
        with mock.patch.object(ipp.urllib.request, 'build_opener', return_value=fake):
            with self.assertRaises(ipp.IppError):
                ipp.get_printer_attributes('http://127.0.0.1:631/printers/Q', max_bytes=16)

    def test_nonzero_status_raises(self):
        payload = ipp_response([(0x42, 'printer-name', b'Q')], status=0x0401)

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, count):
                return payload

        fake = mock.Mock()
        fake.open.return_value = FakeResponse()
        with mock.patch.object(ipp.urllib.request, 'build_opener', return_value=fake):
            with self.assertRaises(ipp.IppError) as caught:
                ipp.get_printer_attributes('http://127.0.0.1:631/printers/Q')
        self.assertEqual(caught.exception.status_code, 0x0401)


def shared_attributes(**overrides) -> ipp.PrinterAttributes:
    base = ipp.PrinterAttributes(status_code=0)
    base.group.update({
        'printer-name': 'Brother_DCP-1618W',
        'printer-is-shared': True,
        'printer-state': 3,
        'printer-make-and-model': 'Brother DCP-1618W',
        'document-format-supported': ['application/pdf', 'image/jpeg', 'application/vnd.cups-raw'],
        'urf-supported': ['CP1', 'SRGB24'],
        'color-supported': False,
        'sides-supported': ['one-sided', 'two-sided-long-edge'],
        'printer-uuid': 'urn:uuid:abc',
    })
    base.group.update(overrides)
    return base


class ZcSink:
    """Aggregates what the publisher did across every Zeroconf instance."""

    def __init__(self):
        self.instances = []
        self.registered = []
        self.updated = []
        self.unregistered = []


class FakeZeroconf:
    def __init__(self, ip, sink):
        self.ip = ip
        self.sink = sink
        self.closed = False
        sink.instances.append(self)

    def register_service(self, info):
        self.sink.registered.append((info.name, dict(info.properties), info.type, id(self)))

    def update_service(self, info):
        self.sink.updated.append((info.name, dict(info.properties), info.type, id(self)))

    def unregister_service(self, info):
        self.sink.unregistered.append((info.name, id(self)))

    def close(self):
        self.closed = True


def fake_service_info(settings, txt, spec=('_ipp._tcp.local.', 'Print Center Printer._ipp._tcp.local.')):
    type_, name = spec
    return types.SimpleNamespace(type=type_, name=name, server=settings.hostname,
                                 properties=dict(txt), port=settings.port)


class SettingsTests(unittest.TestCase):
    def test_defaults_and_hostname(self):
        settings = discovery.load_settings({'ADVERTISE_IP': '192.0.2.10'})
        self.assertEqual(settings.advertise_ip, '192.0.2.10')
        self.assertEqual(settings.hostname, 'print-center-192-0-2-10.local.')
        self.assertEqual(settings.cups_url, 'http://127.0.0.1:631')
        self.assertEqual(settings.printer_name, 'Brother_DCP-1618W')
        self.assertEqual(settings.poll_seconds, 7)

    def test_missing_ip_is_fatal(self):
        with self.assertRaises(ValueError):
            discovery.load_settings({})

    def test_invalid_ip_rejected(self):
        with self.assertRaises(ValueError):
            discovery.load_settings({'ADVERTISE_IP': 'printer.local'})

    def test_poll_is_clamped(self):
        self.assertEqual(discovery.load_settings({'ADVERTISE_IP': '192.0.2.10', 'DISCOVERY_POLL_SECONDS': '1'}).poll_seconds, 5)
        self.assertEqual(discovery.load_settings({'ADVERTISE_IP': '192.0.2.10', 'DISCOVERY_POLL_SECONDS': '99'}).poll_seconds, 10)

    def test_hostname_sanitized(self):
        self.assertEqual(discovery.sanitize_hostname('My Printer!'), 'my-printer.local.')
        self.assertEqual(discovery.sanitize_hostname('...'), 'print-center.local.')


class TxtTests(unittest.TestCase):
    def setUp(self):
        self.settings = discovery.load_settings({'ADVERTISE_IP': '192.0.2.10'})

    def test_txt_is_built_from_real_attributes(self):
        txt = discovery.build_txt(shared_attributes(), self.settings, 'http://192.0.2.10:631/printers/Q')
        self.assertEqual(txt['txtvers'], '1')
        self.assertEqual(txt['qtotal'], '1')
        self.assertEqual(txt['priority'], '0')
        self.assertEqual(txt['rp'], 'printers/Brother_DCP-1618W')
        self.assertEqual(txt['ty'], 'Brother DCP-1618W')
        self.assertEqual(txt['product'], '(Brother DCP-1618W)')
        self.assertEqual(txt['pdl'], 'application/pdf,image/jpeg')
        self.assertNotIn('cups-raw', txt['pdl'])
        self.assertEqual(txt['URF'], 'CP1,SRGB24')
        self.assertEqual(txt['Color'], 'F')
        self.assertEqual(txt['Duplex'], 'T')
        self.assertEqual(txt['UUID'], 'abc')
        self.assertEqual(txt['adminurl'], 'http://192.0.2.10:631/printers/Q')

    def test_no_fabricated_capabilities(self):
        attributes = ipp.PrinterAttributes(status_code=0)
        attributes.group.update({'printer-name': 'Q', 'printer-is-shared': True})
        txt = discovery.build_txt(attributes, self.settings, 'http://192.0.2.10:631/printers/Q')
        for key in ('pdl', 'URF', 'Color', 'Duplex', 'UUID', 'ty'):
            self.assertNotIn(key, txt)
        self.assertEqual(txt['rp'], 'printers/Q')

    def test_urf_none_is_dropped(self):
        txt = discovery.build_txt(shared_attributes(**{'urf-supported': 'none'}), self.settings, 'u')
        self.assertNotIn('URF', txt)

    def test_color_and_duplex_only_when_real(self):
        attributes = shared_attributes()
        attributes.group.pop('color-supported')
        attributes.group.pop('sides-supported')
        txt = discovery.build_txt(attributes, self.settings, 'u')
        self.assertNotIn('Color', txt)
        self.assertNotIn('Duplex', txt)


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.settings = discovery.load_settings({'ADVERTISE_IP': '192.0.2.10', 'DISCOVERY_POLL_SECONDS': '5'})
        self.zc = ZcSink()

    def publisher(self, attributes=None, error=None):
        def client(_url):
            if error is not None:
                raise error
            return attributes

        return discovery.Publisher(
            self.settings,
            client=client,
            zeroconf_factory=lambda ip: FakeZeroconf(ip, self.zc),
            service_info_factory=fake_service_info,
            log=lambda _m: None,
        )

    def test_publishes_shared_queue(self):
        result = self.publisher(shared_attributes()).poll_once()
        self.assertTrue(result['ok'])
        self.assertTrue(result['published'])
        self.assertEqual(len(self.zc.instances), 2, 'base and subtype need separate Zeroconf instances')
        self.assertEqual(len(self.zc.registered), 2)
        names = {entry[0] for entry in self.zc.registered}
        types_ = [entry[2] for entry in self.zc.registered]
        clients = [entry[3] for entry in self.zc.registered]
        self.assertEqual(names, {'Print Center Printer._ipp._tcp.local.'})
        self.assertEqual(types_, ['_ipp._tcp.local.', '_universal._sub._ipp._tcp.local.'])
        self.assertEqual(len(set(clients)), 2, 'each record goes through its own registry')
        txt = self.zc.registered[0][1]
        self.assertEqual(txt['rp'], 'printers/Brother_DCP-1618W')
        self.assertIn('URF', txt)

    def test_unshared_queue_is_not_published(self):
        result = self.publisher(shared_attributes(**{'printer-is-shared': False})).poll_once()
        self.assertFalse(result['published'])
        self.assertEqual(result['state'], 'not-shared')
        self.assertEqual(self.zc.registered, [])

    def test_unreachable_cups_withdraws_previous_record(self):
        publisher = self.publisher(shared_attributes())
        publisher.poll_once()
        self.assertEqual(len(self.zc.registered), 2)
        failing = discovery.Publisher(
            self.settings,
            client=lambda _u: (_ for _ in ()).throw(ipp.IppError('down')),
            zeroconf_factory=lambda ip: FakeZeroconf(ip, self.zc),
            service_info_factory=fake_service_info,
            log=lambda _m: None,
        )
        # Same service info identity is not preserved across instances, so use one instance.
        publisher._client = lambda _u: (_ for _ in ()).throw(ipp.IppError('down'))
        result = publisher.poll_once()
        self.assertFalse(result['published'])
        self.assertEqual(result['state'], 'unreachable')
        self.assertEqual(len(self.zc.unregistered), 2)

    def test_stopped_printer_is_withdrawn(self):
        publisher = self.publisher(shared_attributes())
        publisher.poll_once()
        publisher._client = lambda _u: shared_attributes(**{'printer-state': 5})
        result = publisher.poll_once()
        self.assertEqual(result['state'], 'stopped')
        self.assertEqual(len(self.zc.unregistered), 2)

    def test_queue_mismatch_is_withdrawn(self):
        publisher = self.publisher(shared_attributes(**{'printer-name': 'Other'}))
        result = publisher.poll_once()
        self.assertEqual(result['state'], 'queue-mismatch')
        self.assertFalse(result['published'])

    def test_txt_change_updates_service(self):
        publisher = self.publisher(shared_attributes())
        publisher.poll_once()
        publisher._client = lambda _u: shared_attributes(**{'printer-info': 'desk'})
        publisher.poll_once()
        self.assertEqual(len(self.zc.updated), 2)
        self.assertEqual(self.zc.updated[0][1]['note'], 'desk')

    def test_publish_failure_is_fatal(self):
        class Boom:
            def register_service(self, info):
                raise RuntimeError('boom')

            def close(self):
                pass

        publisher = discovery.Publisher(
            self.settings,
            client=lambda _u: shared_attributes(),
            zeroconf_factory=lambda ip: Boom(),
            service_info_factory=fake_service_info,
            log=lambda _m: None,
        )
        with self.assertRaises(discovery.DiscoveryFatal) as caught:
            publisher.poll_once()
        self.assertEqual(caught.exception.code, 'publish-failed')


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.settings = discovery.load_settings({'ADVERTISE_IP': '192.0.2.10'})
        self.tempdir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tempdir.name, 'health.json')
        self.settings = discovery.Settings(**{**self.settings.__dict__, 'health_file': self.path,
                                              'poll_seconds': 5})
        self.zc = ZcSink()

    def tearDown(self):
        self.tempdir.cleanup()

    def test_health_file_has_no_device_identifiers(self):
        publisher = discovery.Publisher(
            self.settings, client=lambda _u: shared_attributes(),
            zeroconf_factory=lambda ip: FakeZeroconf(ip, self.zc), service_info_factory=fake_service_info,
            log=lambda _m: None,
        )
        result = publisher.poll_once()
        discovery.write_health(self.path, discovery._health_payload(self.settings, result))
        raw = Path(self.path).read_text(encoding='utf-8')
        payload = json.loads(raw)
        self.assertTrue(payload['ok'])
        self.assertTrue(payload['published'])
        self.assertNotIn('192.0.2.10', raw)
        self.assertNotIn('urn:uuid', raw)
        self.assertEqual(payload['queue'], 'Brother_DCP-1618W')
        if os.name == 'posix':
            self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_check_health_fresh_and_stale(self):
        discovery.write_health(self.path, {'ok': True, 'published': True, 'state': 'idle',
                                           'updatedAt': 0})
        with mock.patch('sys.stdout', new_callable=io.StringIO) as sink:
            self.assertEqual(discovery.check_health(self.path, 5), 1)  # stale
            self.assertIn('"fresh": false', sink.getvalue())
        discovery.write_health(self.path, {'ok': True, 'published': True, 'state': 'idle',
                                           'updatedAt': int(__import__('time').time())})
        with mock.patch('sys.stdout', new_callable=io.StringIO) as sink:
            self.assertEqual(discovery.check_health(self.path, 5), 0)
            self.assertIn('"fresh": true', sink.getvalue())

    def test_run_loop_stops_and_closes(self):
        publisher = discovery.Publisher(
            self.settings, client=lambda _u: shared_attributes(),
            zeroconf_factory=lambda ip: FakeZeroconf(ip, self.zc), service_info_factory=fake_service_info,
            log=lambda _m: None,
        )
        ticks = {'n': 0}
        captured = {}
        real_signal = discovery.signal.signal

        def capture(signum, handler):
            captured[signum] = handler
            return real_signal(signum, signal.SIG_IGN)

        def sleep(_seconds):
            ticks['n'] += 1
            if ticks['n'] >= 3:
                captured[discovery.signal.SIGTERM](None, None)

        with mock.patch.object(discovery.signal, 'signal', side_effect=capture):
            code = discovery.run(self.settings, publisher, sleep=sleep)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.zc.instances), 2)
        self.assertTrue(all(instance.closed for instance in self.zc.instances))
        self.assertTrue(Path(self.path).exists())


if __name__ == '__main__':
    unittest.main()


class InstanceNameTests(unittest.TestCase):
    def setUp(self):
        self.base = {'ADVERTISE_IP': '192.0.2.10'}

    def test_default_is_print_center_printer(self):
        settings = discovery.load_settings(self.base)
        self.assertEqual(discovery.instance_name(shared_attributes(), settings), 'Print Center Printer')

    def test_default_independent_of_transient_attributes(self):
        settings = discovery.load_settings(self.base)
        self.assertEqual(discovery.instance_name(ipp.PrinterAttributes(status_code=0), settings),
                         'Print Center Printer')

    def test_env_override_wins(self):
        settings = discovery.load_settings({**self.base, 'MDNS_SERVICE_NAME': 'Office Printer'})
        self.assertEqual(discovery.instance_name(shared_attributes(), settings), 'Office Printer')

    def test_published_name_differs_from_stale_brother_record(self):
        settings = discovery.load_settings(self.base)
        zc = ZcSink()
        publisher = discovery.Publisher(settings, client=lambda _u: shared_attributes(),
                                        zeroconf_factory=lambda ip: FakeZeroconf(ip, zc),
                                        service_info_factory=fake_service_info, log=lambda _m: None)
        publisher.poll_once()
        self.assertEqual({entry[0] for entry in zc.registered},
                         {'Print Center Printer._ipp._tcp.local.'})
        types_ = [entry[2] for entry in zc.registered]
        self.assertEqual(types_, ['_ipp._tcp.local.', '_universal._sub._ipp._tcp.local.'])


class FailLoudTests(unittest.TestCase):
    def setUp(self):
        self.settings = discovery.load_settings({'ADVERTISE_IP': '192.0.2.10', 'DISCOVERY_POLL_SECONDS': '5'})

    def test_bind_failure_is_fatal(self):
        def factory(_ip):
            raise OSError('address in use')

        publisher = discovery.Publisher(self.settings, client=lambda _u: shared_attributes(),
                                        zeroconf_factory=factory,
                                        service_info_factory=fake_service_info, log=lambda _m: None)
        with self.assertRaises(discovery.DiscoveryFatal) as caught:
            publisher.poll_once()
        self.assertEqual(caught.exception.code, 'bind-failed')

    def test_name_conflict_is_fatal(self):
        class Conflict(Exception):
            pass
        Conflict.__name__ = 'NonUniqueNameException'

        class Zc:
            def register_service(self, info):
                raise Conflict('taken')

            def close(self):
                pass

        publisher = discovery.Publisher(self.settings, client=lambda _u: shared_attributes(),
                                        zeroconf_factory=lambda ip: Zc(),
                                        service_info_factory=fake_service_info, log=lambda _m: None)
        with self.assertRaises(discovery.DiscoveryFatal) as caught:
            publisher.poll_once()
        self.assertEqual(caught.exception.code, 'name-conflict')

    def test_run_reports_fatal_and_exits_nonzero(self):
        class Zc:
            def register_service(self, info):
                raise OSError('bind down')

            def close(self):
                pass

        publisher = discovery.Publisher(self.settings, client=lambda _u: shared_attributes(),
                                        zeroconf_factory=lambda ip: Zc(),
                                        service_info_factory=fake_service_info, log=lambda _m: None)
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'health.json')
            settings = discovery.Settings(**{**self.settings.__dict__, 'health_file': path})
            with mock.patch('sys.stderr', new_callable=io.StringIO):
                code = discovery.run(settings, publisher, sleep=lambda _s: None)
            self.assertEqual(code, 1)
            payload = json.loads(Path(path).read_text(encoding='utf-8'))
            self.assertFalse(payload['ok'])
            self.assertEqual(payload['state'], 'publish-failed')


class MultiValueTests(unittest.TestCase):
    def test_repeated_values_with_empty_name_are_all_kept(self):
        payload = ipp_response([
            (0x49, 'document-format-supported', b'application/pdf'),
            (0x49, '', b'image/jpeg'),
            (0x49, '', b'image/png'),
            (0x44, 'urf-supported', b'V1.4'),
            (0x44, '', b'CP1'),
            (0x44, '', b'SRGB24'),
        ])
        parsed = ipp._parse_response(payload)
        self.assertEqual(parsed.document_formats, ['application/pdf', 'image/jpeg', 'image/png'])
        self.assertEqual(parsed.urf, ['V1.4', 'CP1', 'SRGB24'])

    def test_single_urf_value_is_preserved_verbatim(self):
        parsed = ipp._parse_response(ipp_response([(0x44, 'urf-supported', b'V1.4')]))
        self.assertEqual(parsed.urf, ['V1.4'])

    def test_no_urf_attribute_stays_empty(self):
        parsed = ipp._parse_response(ipp_response([(0x49, 'document-format-supported', b'application/pdf')]))
        self.assertEqual(parsed.urf, [])


class TxtLimitTests(unittest.TestCase):
    def setUp(self):
        self.settings = discovery.load_settings({'ADVERTISE_IP': '192.0.2.10'})

    def test_pdl_is_intersection_in_preference_order(self):
        attributes = shared_attributes(**{
            'document-format-supported': [
                'application/vnd.cups-raw',
                'application/vnd.cups-command',
                'application/postscript',
                'application/pdf',
                'image/jpeg',
                'image/urf',
                'application/octet-stream',
                'application/vnd.brother.custom',
            ],
        })
        txt = discovery.build_txt(attributes, self.settings, 'u')
        self.assertEqual(txt['pdl'], 'application/pdf,image/urf,image/jpeg,application/postscript')
        self.assertNotIn('cups-raw', txt['pdl'])
        self.assertNotIn('vnd.brother', txt['pdl'])

    def test_pdl_absent_when_only_unprintable_formats(self):
        attributes = shared_attributes(**{'document-format-supported': [
            'application/vnd.cups-raw', 'application/octet-stream']})
        txt = discovery.build_txt(attributes, self.settings, 'u')
        self.assertNotIn('pdl', txt)

    def test_long_format_list_is_not_advertised_as_pdl(self):
        many = [f'application/vnd.example.format-{index:03d}' for index in range(40)]
        attributes = shared_attributes(**{'document-format-supported': many + ['application/pdf']})
        txt = discovery.build_txt(attributes, self.settings, 'u')
        self.assertEqual(txt['pdl'], 'application/pdf')
        self.assertLessEqual(len(('pdl=' + txt['pdl']).encode()), 255)

    def test_long_note_is_clipped_on_utf8_boundary(self):
        note = '打印机位置：' * 40  # multi-byte characters
        txt = discovery.build_txt(shared_attributes(**{'printer-info': note}), self.settings, 'u')
        raw = ('note=' + txt['note']).encode('utf-8')
        self.assertLessEqual(len(raw), 255)
        self.assertFalse(txt['note'].encode('utf-8').decode('utf-8').endswith('\ufffd'))
        self.assertTrue(txt['note'].startswith('打印机位置'))

    def test_long_ty_and_product_are_clipped(self):
        model = 'Brother DCP-1618W ' * 30
        txt = discovery.build_txt(shared_attributes(**{'printer-make-and-model': model}), self.settings, 'u')
        self.assertLessEqual(len(('ty=' + txt['ty']).encode()), 255)
        self.assertLessEqual(len(('product=' + txt['product']).encode()), 255)
        self.assertTrue(txt['product'].startswith('(Brother DCP-1618W'))

    def test_uuid_prefix_is_removed(self):
        txt = discovery.build_txt(shared_attributes(**{'printer-uuid': 'urn:uuid:1234-5678'}), self.settings, 'u')
        self.assertEqual(txt['UUID'], '1234-5678')

    def test_uuid_without_prefix_is_kept(self):
        txt = discovery.build_txt(shared_attributes(**{'printer-uuid': 'ABCDEF'}), self.settings, 'u')
        self.assertEqual(txt['UUID'], 'ABCDEF')

    def test_every_txt_string_fits_dns_limit(self):
        attributes = shared_attributes(**{
            'printer-info': 'x' * 400,
            'printer-make-and-model': 'y' * 400,
            'document-format-supported': ['application/pdf', 'image/urf'],
        })
        txt = discovery.build_txt(attributes, self.settings, 'http://192.0.2.10:631/printers/Q')
        for key, value in txt.items():
            self.assertLessEqual(len((key + '=' + value).encode('utf-8')), 255, key)


class SubtypeRecordTests(unittest.TestCase):
    def setUp(self):
        self.settings = discovery.load_settings({'ADVERTISE_IP': '192.0.2.10'})
        self.zc = ZcSink()

    def test_subtype_alias_targets_base_instance_name(self):
        publisher = discovery.Publisher(self.settings, client=lambda _u: shared_attributes(),
                                        zeroconf_factory=lambda ip: FakeZeroconf(ip, self.zc),
                                        service_info_factory=fake_service_info, log=lambda _m: None)
        publisher.poll_once()
        types_ = [entry[2] for entry in self.zc.registered]
        self.assertEqual(types_, ['_ipp._tcp.local.', '_universal._sub._ipp._tcp.local.'])

    def test_specs_share_one_name_and_differ_only_by_type(self):
        # Same instance name in two independent registries avoids the
        # name-keyed ServiceRegistry collision while still yielding the
        # standard subtype PTR alias (target == base instance name).
        publisher = discovery.Publisher(self.settings, client=lambda _u: shared_attributes(),
                                        zeroconf_factory=lambda ip: FakeZeroconf(ip, self.zc),
                                        service_info_factory=fake_service_info, log=lambda _m: None)
        specs = publisher._service_specs('Print Center Printer')
        self.assertEqual([type_ for type_, _name in specs],
                         ['_ipp._tcp.local.', '_universal._sub._ipp._tcp.local.'])
        self.assertEqual(len({name for _type, name in specs}), 1)
        self.assertEqual(specs[1][1], 'Print Center Printer._ipp._tcp.local.')

    def test_subtype_construction_failure_is_fatal(self):
        def factory(settings, txt, spec):
            if spec[0] == discovery.SUBTYPE:
                raise ValueError('bad type')
            return fake_service_info(settings, txt, spec)

        publisher = discovery.Publisher(self.settings, client=lambda _u: shared_attributes(),
                                        zeroconf_factory=lambda ip: FakeZeroconf(ip, self.zc),
                                        service_info_factory=factory, log=lambda _m: None)
        with self.assertRaises(discovery.DiscoveryFatal) as caught:
            publisher.poll_once()
        self.assertEqual(caught.exception.code, 'subtype-unsupported')

    def test_withdraw_removes_both_records(self):
        publisher = discovery.Publisher(self.settings, client=lambda _u: shared_attributes(),
                                        zeroconf_factory=lambda ip: FakeZeroconf(ip, self.zc),
                                        service_info_factory=fake_service_info, log=lambda _m: None)
        publisher.poll_once()
        publisher.close()
        self.assertEqual(len(self.zc.unregistered), 2)
        self.assertEqual({entry[1] for entry in self.zc.unregistered},
                         {id(instance) for instance in self.zc.instances})
        self.assertTrue(all(instance.closed for instance in self.zc.instances))


class IppRequestTests(unittest.TestCase):
    def test_request_uses_required_operation_attributes(self):
        payload = ipp.build_get_printer_attributes('http://127.0.0.1:631/printers/Q')
        self.assertIn(b'attributes-charset', payload)
        self.assertIn(b'attributes-natural-language', payload)
        self.assertIn(b'printer-uri', payload)
        # 0x47/0x48 are charset/naturalLanguage tags; the name length must match
        # the corrected attribute names exactly (0x12 and 0x1b).
        self.assertIn(b'G\x00\x12attributes-charset', payload)
        self.assertIn(b'H\x00\x1battributes-natural-language', payload)

    def test_ipp_21_and_22_responses_are_accepted(self):
        for major, minor in ((1, 0), (1, 1), (2, 0), (2, 1), (2, 2)):
            payload = bytes([major, minor]) + b'\x00\x00' + b'\x00\x00\x00\x01' + b'\x04' + b'\x03'
            with self.subTest(version=f'{major}.{minor}'):
                parsed = ipp._parse_response(payload)
                self.assertEqual(parsed.status_code, 0)

    def test_unsupported_major_version_is_rejected(self):
        payload = bytes([3, 0]) + b'\x00\x00' + b'\x00\x00\x00\x01' + b'\x04\x03'
        with self.assertRaises(ipp.IppError):
            ipp._parse_response(payload)

    def test_query_string_is_tolerated(self):
        self.assertEqual(ipp._validate_url('http://127.0.0.1:631/printers/Q?x=1'),
                         'http://127.0.0.1:631/printers/Q?x=1')

    def test_invalid_port_is_rejected(self):
        for url in ('http://127.0.0.1:99999/printers/Q', 'http://127.0.0.1:abc/printers/Q'):
            with self.subTest(url=url):
                with self.assertRaises(ipp.IppError):
                    ipp._validate_url(url)


if __name__ == "__main__":
    unittest.main()