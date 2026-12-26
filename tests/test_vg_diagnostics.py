import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import urllib.error
from uuid import uuid4

import vg_diagnostics as diagnostics
from vg_payment import Checkout
from vg_reader import Reader
from vg_sync import Snapshot


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / 'diagnostics.jsonl'
        self.server = SimpleNamespace(TERMINAL_CODE='private-key', TERMINAL_ID='1', TERMINAL_NAME='demo',
                                      BACKEND_API_BASE_URL='https://vg-admin.eskimos.ski')
        self.checkout = Checkout(self.server)
        self.cart = dict(request_id=str(uuid4()), kind='skipass', tariff_id=34, amount=3000, mode='qr',
                         provider='tinkoff', card_number='E002000000000022')
        self.cart['scan_id'] = self.checkout.remember(self.cart['card_number'])

    def events(self):
        contents = self.path.read_text(encoding='utf-8')
        for sensitive in ('private', self.cart['card_number'], self.cart['scan_id'], 'http://', 'https://'):
            self.assertNotIn(sensitive, contents)
        return [json.loads(line) for line in contents.splitlines()]

    @patch('vg_sync.post')
    def test_preview_keeps_request_id_without_storing_provider_data_or_starting_payment(self, post):
        with diagnostics.recording(self.root):
            post.return_value = {'state': 'unchanged'}
            self.assertEqual(self.checkout.request('preview', self.cart), {'state': 'unchanged'})
            self.assertFalse(self.path.exists())
            post.side_effect = urllib.error.HTTPError('https://private', 422, 'private-provider', {},
                                                       io.BytesIO(b'{"state":"changed","details":"private"}'))
            self.assertEqual(self.checkout.request('preview', self.cart), {'state': 'changed'})
        self.assertTrue(all(call.args[0].endswith('/preview') for call in post.call_args_list))
        event, = self.events()
        self.assertEqual(event['request_id'], post.call_args.args[1]['request_id'])
        self.assertEqual(event['http_status'], 422)
        self.assertEqual((event['action'], event['reason']), ('preview', 'crm_http'))
        self.assertEqual((event['kind'], event['tariff_id']), ('skipass', 34))
        self.assertTrue(event['time'].endswith('+00:00'))

    @patch('vg_sync.post', side_effect=urllib.error.URLError(TimeoutError('private')))
    def test_local_refusal_network_failure_and_malformed_input(self, post):
        with diagnostics.recording(self.root):
            for cart in [dict(self.cart, scan_id='private'), self.cart,
                         dict(self.cart, request_id='private', kind='private', tariff_id='private')]:
                self.assertEqual(self.checkout.request('preview', cart), {'state': 'unavailable'})
        post.assert_called_once()
        scan, network, invalid = self.events()
        self.assertEqual(scan['reason'], 'invalid_scan')
        self.assertEqual(network['error'], 'timeout')
        self.assertEqual(network['request_id'], scan['request_id'])
        self.assertTrue(invalid['source'].startswith('vg_payment.py:'))
        self.assertFalse(set(invalid).intersection({'request_id', 'tariff_id', 'kind'}))

    @patch('vg_sync.post', side_effect=TimeoutError('private'))
    def test_offline_card_lookup_requires_service_profile_and_matching_request(self, post):
        crypto = Mock(return_value=b'sealed')
        uid = self.cart['card_number']
        request = self.cart['request_id']
        with patch.object(diagnostics, '_dpapi', crypto), diagnostics.recording(self.root):
            self.assertEqual(self.checkout.request('preview', self.cart), {'state': 'unavailable'})
            event, = self.events()
            self.assertIn('card_dpapi', event)
            payload = crypto.call_args.args[0]
            self.assertEqual(payload, (request + '|' + uid).encode())
        self.path.rename(self.root / 'diagnostics.jsonl.1')
        with patch.object(diagnostics, '_dpapi', crypto), diagnostics.recording(self.root):
            crypto.return_value = payload
            result, = diagnostics.lookup(self.root, request)
            self.assertEqual((result['card_number'], result['printed_number']), (uid, uid[2:]))
            self.assertEqual(result['error'], 'timeout')
            self.assertEqual(list(diagnostics.lookup(self.root, str(uuid4()))), [])
            crypto.assert_called_with(b'sealed', decrypt=True)
            crypto.return_value = b'other|' + uid.encode()
            self.assertTrue(next(diagnostics.lookup(self.root, request))['card_decryption_failed'])
            crypto.side_effect = OSError('private')
            self.assertEqual(self.checkout.request('preview', self.cart), {'state': 'unavailable'})
            event, = self.events()
            self.assertTrue(event['card_protection_failed'])
            self.assertNotIn('card_dpapi', event)

    def test_bad_reader_frame_has_specific_reason_and_never_uses_last_card(self):
        from vg_reader import read_frame
        stream = Mock()
        with patch.dict(sys.modules, z2_usb_reader=Mock()), diagnostics.recording(self.root):
            sys.modules['z2_usb_reader'].parse_card_line.return_value = None
            for packet in [b'private\r', b'x' * 1025]:
                stream.read.return_value = packet
                self.assertEqual(read_frame(stream, lambda: True, lambda: None), {'state': 'invalid'})
        self.assertEqual(['invalid_frame', 'frame_overflow'], [e['reason'] for e in self.events()])
        self.assertTrue(all('card_dpapi' not in e and 'request_id' not in e for e in self.events()))

    def test_reader_and_catalog_do_not_log_each_poll_or_retry(self):
        def offline():
            raise OSError('private-device')

        reader = Reader(offline)
        snapshot = Snapshot(self.server, self.root)
        with diagnostics.recording(self.root):
            reader.request('start', 'private')
            reader.worker.join(timeout=2)
            for _ in range(3):
                self.assertEqual(reader.request('poll', 'private'), {'state': 'unavailable'})
            waits = []

            def wait(seconds):
                waits.append(seconds)
                if len(waits) == 3:
                    snapshot.stop.set()

            with patch.object(snapshot, 'refresh', side_effect=TimeoutError('private')), \
                    patch.object(snapshot.stop, 'wait', wait):
                snapshot.run('catalog')
        self.assertEqual([('reader', 'open_failed'), ('catalog', 'refresh_failed')],
                         [(row['action'], row['reason']) for row in self.events()])

    def test_rotation_and_unavailable_disk_do_not_change_results(self):
        with diagnostics.recording(self.root):
            with patch.object(diagnostics._LocalFile, '_open', side_effect=OSError('private')):
                self.assertEqual(self.checkout.request('preview', {}), {'state': 'unavailable'})
            with patch.object(diagnostics._LocalFile, 'shouldRollover', return_value=True):
                for _ in range(7):
                    self.assertEqual(self.checkout.request('preview', {}), {'state': 'unavailable'})
        self.assertEqual(4, len(list(self.root.glob('diagnostics.jsonl*'))))
        self.assertEqual(1, len(self.events()))
        with diagnostics.recording(self.path / 'not-a-directory'):
            self.assertEqual(self.checkout.request('preview', {}), {'state': 'unavailable'})
