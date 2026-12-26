import base64
import http.client
import http.server
import io
import json
import os
import re
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import urllib.error
from uuid import uuid4
import tempfile
from contextlib import closing

os.environ['TERMINAL_SKIP_ENV'] = '1'
import vg_kiosk as vg


class KioskTests(unittest.TestCase):
    @patch.object(vg.bank, 'TERMINAL_ID', '12345678')
    @patch.object(vg.bank.urllib.request, 'urlopen')
    def test_device_exchange(self, http):
        good = '<field id="39">00</field><field id="27">12345678</field>'
        for reply, confirmed in [
                (good, True), (good.replace('12345678', '00000000'), False),
                ('<errorcode>13</errorcode>', False),
                (good + '<errorcode>13</errorcode>', False),
                (good + '<field id="25">1</field>', False),
                (good + '<field id="39">05</field>', False),
                ('<field id="19">OK</field>', False), ('<bad', False)]:
            http.return_value.__enter__.return_value.read.return_value = (
                '<response>' + reply + '</response>').encode()
            result = vg.check_bank()
            self.assertEqual(result['connected'], confirmed)
            self.assertNotIn('12345678', json.dumps(result))
            if 'errorcode' in reply:
                self.assertEqual(result['dc_error'], '13')
            req = http.call_args.args[0]
            self.assertEqual(req.full_url, 'http://127.0.0.1:9015/')
            self.assertEqual(req.get_header('Accept'), 'text/xml')
            self.assertIn(b'<field id="25">26</field>', req.data)
            self.assertNotIn(b'id="00"', req.data)
        http.side_effect = TimeoutError()
        self.assertFalse(vg.check_bank()['connected'])

    def start_server(self, handler, rehearsal=False):
        self.httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
        self.httpd.origin = vg.TEST_ORIGIN if rehearsal else vg.LIVE_ORIGIN
        self.httpd.rehearsal = rehearsal
        threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': .02}, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def request(self, method, path, body=None, origin=None):
        with closing(http.client.HTTPConnection('localhost', self.httpd.server_port, timeout=3)) as client:
            headers = {'Content-Type': 'application/json'}
            if origin:
                headers['Origin'] = origin
            client.request(method, path, json.dumps(body) if body else None, headers)
            response = client.getresponse()
            return response.status, response.read()

    def test_local_files(self):
        self.start_server(vg.Kiosk, True)
        self.assertIn(b'data-rehearsal', self.request('GET', '/')[1])
        for path in ['/.env', '/.git/config', '/server.py', '/prints/', '/cache/', '/tests/vg_catalog.json']:
            for method in ('GET', 'HEAD'):
                self.assertEqual(self.request(method, path)[0], 404)

    def test_menu_photos_are_in_the_startup_document(self):
        self.start_server(vg.Kiosk)
        self.httpd.catalog_only = True
        status, html = self.request('GET', '/')
        self.assertEqual(status, 200)
        cards = dict(re.findall(rb'<button data-action="(\w+)"><img src="data:image/webp;base64,([^"]+)"', html))
        expected = {b'pass': 'centenary-skipass', b'storage': 'centenary-lockers',
                    b'rent': 'centenary-rent', b'tickets': 'cableway-vg', b'rates': 'tariffs'}
        self.assertEqual(cards.keys(), expected.keys())
        for action, name in expected.items():
            path = f'images/vg/{name}.webp'
            self.assertNotIn(f'href="/{path}"'.encode(), html)
            self.assertEqual(base64.b64decode(cards[action], validate=True), (vg.ROOT / path).read_bytes())
        with closing(http.client.HTTPConnection('localhost', self.httpd.server_port, timeout=3)) as client:
            client.request('HEAD', '/images/vg/centenary-rent.webp')
            self.assertEqual(client.getresponse().getheader('Content-Type'), 'image/webp')

    @patch.object(vg.server.urllib.request, 'urlopen', side_effect=AssertionError)
    @patch.object(vg.bank, 'send_to_dc', side_effect=AssertionError)
    def test_rehearsal(self, dc, crm):
        self.start_server(vg.Kiosk, True)
        for endpoint in ['/api/tickets/email', '/api/visits/pay', '/api/rental/orders']:
            self.assertEqual(self.request('POST', endpoint, {}, vg.TEST_ORIGIN)[0], 403)
        self.assertEqual(self.request('POST', '/api/pay', {'amount': 100}, vg.TEST_ORIGIN)[0], 200)
        dc.assert_not_called()
        crm.assert_not_called()

    @patch.object(vg.server.urllib.request, 'urlopen')
    @patch.object(vg.bank, 'send_to_dc', side_effect=AssertionError)
    def test_catalog_only(self, dc, crm):
        self.start_server(vg.Kiosk)
        self.httpd.catalog_only = True
        self.httpd.origin = vg.CATALOG_ORIGIN
        html = self.request('GET', '/')[1]
        self.assertIn(b'data-catalog-only', html)
        self.assertNotIn(b'<script defer src=', html)
        self.assertIn(b'dataset.kioskReady', html)
        self.assertIn(b'function refreshMapStatus()', html)
        self.assertIn(b'const skipass = ', html)
        for path in ['/api/vg/checkout/start', '/api/vg/checkout/status', '/api/vg/checkout/acquiring',
                     '/api/pay', '/print', '/api/skipass-topup/create', '/api/tickets/create',
                     '/api/tickets/email', '/api/rental/orders', '/api/visits/holds']:
            self.assertEqual(self.request('POST', path, {}, vg.CATALOG_ORIGIN)[0], 403)
        self.assertEqual(self.request('POST', '/api/categories', {}, vg.TEST_ORIGIN)[0], 403)
        dc.assert_not_called()
        crm.assert_not_called()
        crm.return_value.__enter__.return_value.read.return_value = b'{"categories":[]}'
        self.assertEqual(self.request('POST', '/api/categories', {}, vg.CATALOG_ORIGIN)[0], 200)
        crm.assert_called_once()
        self.assertTrue(crm.call_args.args[0].full_url.endswith('/api/v1/tickets/terminal/categories'))

    @patch('vg_sync.post')
    def test_failed_skipass_preview_is_traceable_through_the_local_api(self, post):
        self.start_server(vg.Kiosk)
        self.httpd.catalog_only = True
        self.httpd.origin = vg.CATALOG_ORIGIN
        self.httpd.checkout = vg.vg_payment.Checkout(SimpleNamespace(BACKEND_API_BASE_URL=vg.CRM, TERMINAL_CODE='private'))
        self.httpd.snapshot = Mock()
        self.httpd.snapshot.view.return_value = {'catalog': {'data': {'payment_mode': 'qr', 'payment_provider': 'tinkoff'},
                                                            'stale': False}}
        self.httpd.reader = Mock()
        card = 'E002000000000022'
        self.httpd.reader.request.return_value = {'state': 'read', 'card_number': card}
        with tempfile.TemporaryDirectory() as directory, vg.recording(directory):
            token = str(uuid4())
            _, read = self.request('POST', '/api/vg/reader', {'action': 'poll', 'token': token}, vg.CATALOG_ORIGIN)
            scan = json.loads(read)['scan_id']
            attempt = dict(request_id=str(uuid4()), scan_id=scan, card_number=card, kind='skipass',
                           mode='qr', provider='tinkoff', tariff_id=34, amount=3000)
            post.side_effect = urllib.error.HTTPError('private', 422, '', {}, io.BytesIO(b'{"state":"changed"}'))
            status, body = self.request('POST', '/api/vg/checkout/preview', attempt, vg.CATALOG_ORIGIN)
            self.assertEqual((status, json.loads(body)), (200, {'state': 'changed'}))
            post.assert_called_once()
            self.assertTrue(post.call_args.args[0].endswith('/checkout/preview'))
            self.assertNotIn('scan_id', post.call_args.args[1])
            text = (Path(directory) / 'diagnostics.jsonl').read_text(encoding='utf-8')
            event = json.loads(text)
            self.assertEqual(event['request_id'], post.call_args.args[1]['request_id'])
            self.assertEqual(event['http_status'], 422)
            self.assertFalse(any(value in text for value in (card, token, scan, 'private')))
            self.assertEqual(self.request('GET', '/diagnostics.jsonl')[0], 404)
            self.assertEqual(self.request('GET', '/vg_diagnostics.py')[0], 404)

    def test_catalog_reader_scoped(self):
        self.start_server(vg.Kiosk)
        self.httpd.catalog_only = True
        self.httpd.origin = vg.CATALOG_ORIGIN
        self.httpd.reader = vg.Reader()
        path = '/api/vg/reader'
        body = {'token':'00000000-0000-4000-8000-000000000001', 'action':'poll'}
        self.assertEqual(self.request('GET', '/vg_reader.py')[0], 404)
        self.assertEqual(self.request('GET', '/z2_usb_reader.py')[0], 404)
        self.assertEqual(self.request('GET', path)[0], 404)
        for origin in [None, vg.TEST_ORIGIN, 'https://other.invalid']:
            self.assertEqual(self.request('POST', path, body, origin)[0], 403)
        status, response = self.request('POST', path, body, vg.CATALOG_ORIGIN)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(response), {'state':'expired'})
        with unittest.mock.patch.object(self.httpd.reader, 'request', return_value={'state':'read','card_number':'00001234'}) as scan:
            status, response = self.request('POST', path, body, vg.CATALOG_ORIGIN)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(response), {'state':'read','card_number':'00001234'})
            scan.assert_called_once_with('poll', body['token'])
        for patch in [{'token':'bad'}, {'action':'pay'}]:
            self.assertEqual(self.request('POST', path, {**body, **patch}, vg.CATALOG_ORIGIN)[0], 400)

    @patch.object(vg.bank, 'send_to_dc')
    def test_card(self, dc):
        self.start_server(vg.Card)
        for origin in [None, 'https://example.test', vg.TEST_ORIGIN]:
            self.assertEqual(self.request('POST', '/api/pay', {'amount': 100}, origin)[0], 403)
        for endpoint in ['/api/settlement', '/api/refund', '/api/cancel', '/api/test']:
            self.assertEqual(self.request('POST', endpoint, {}, vg.LIVE_ORIGIN)[0], 404)
        dc.assert_not_called()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.httpd.journal = os.path.join(tmp.name, 'attempts.sqlite3')
        for code, text, approved in [('05', 'НЕ ОДОБРЕНО', False), ('', 'ОДОБРЕНО', False),
                                     ('00', 'ОДОБРЕНО', True), ('1', '', True)]:
            dc.return_value = f'<response><field id="39">{code}</field><field id="19">{text}</field></response>'
            order = {'amount': 100, 'order_id': 'test-' + code}
            status, body = self.request('POST', '/api/pay', order, vg.LIVE_ORIGIN)
            self.assertEqual(status, 200)
            self.assertIs(json.loads(body)['success'], approved)
            self.assertEqual(self.request('POST', '/api/pay', order, vg.LIVE_ORIGIN)[0], 409)
        self.assertEqual(dc.call_count, 4)
        with vg.Card.purchase:
            self.assertEqual(self.request('POST', '/api/pay', {'amount': 100, 'order_id': 'busy'}, vg.LIVE_ORIGIN)[0], 409)
        self.assertEqual(dc.call_count, 4)

    @patch.object(vg.server, 'TERMINAL_ID', '42')
    @patch.object(vg.server.urllib.request, 'urlopen')
    def test_ticket_identity(self, crm):
        self.start_server(vg.Kiosk)
        crm.return_value.__enter__.return_value.read.return_value = b'{}'
        body = {'transaction': {'tickets': [{'terminal_id': '1'}, {}]}}
        self.assertEqual(self.request('POST', '/api/tickets/create', body, vg.LIVE_ORIGIN)[0], 200)
        transaction = json.loads(crm.call_args.args[0].data)['transaction']
        self.assertEqual(transaction['terminal_id'], '42')
        self.assertEqual([x['terminal_id'] for x in transaction['tickets']], ['42', '42'])

    def test_no_printer_is_not_a_success(self):
        self.start_server(vg.Kiosk)
        with tempfile.TemporaryDirectory() as tmp, patch.object(vg.server, 'PRINTS_DIR', tmp), \
                patch.object(vg.server.sys, 'platform', 'win32'), patch.object(vg.server, 'PRINTER_NAME', None):
            status, body = self.request('POST', '/print', {'pdf': 'JVBERg=='}, vg.LIVE_ORIGIN)
            self.assertEqual(status, 500)
            self.assertFalse(json.loads(body)['success'])


if __name__ == '__main__':
    unittest.main()
