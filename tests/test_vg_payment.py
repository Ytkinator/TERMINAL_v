import io
import os
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

os.environ['TERMINAL_SKIP_ENV'] = '1'
import payment_service as bank
from vg_payment import Checkout, profile

SERVER = SimpleNamespace(TERMINAL_CODE='test-key', BACKEND_API_BASE_URL='https://vg-admin.eskimos.ski')
LINK = SERVER.BACKEND_API_BASE_URL + '/api/v1/terminal-checkout#127.' + 'a' * 64


class PaymentTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'journal'
        self.data = {'kind': 'wallet', 'request_id': str(uuid4()), 'mode': 'acquiring',
                     'provider': None, 'amount': 1500, 'card_number': '000AB123'}
        self.reply = {'state': 'ready', 'amount': 1500, 'mode': 'acquiring',
                      'provider': None, 'remaining': 180, 'reference': 127}
        self.calls = []
        self.failure = False
        for scope in (patch('vg_sync.post', side_effect=self.remote),
                      patch.object(bank, 'TERMINAL_ID', '12345678')):
            scope.start()
            self.addCleanup(scope.stop)
        self.xml = ('<response><field id="39">00</field><field id="27">12345678</field>'
                    '<field id="25">1</field><field id="04">643</field><field id="00">150000</field>'
                    '<field id="52">123456789123</field></response>')
        scope = patch.object(bank, 'send_to_dc', return_value=self.xml)
        self.dc = scope.start()
        self.addCleanup(scope.stop)

    def remote(self, url, data, headers):
        action = url.split('/')[-1]
        self.assertEqual(headers['X-Terminal-Key'], 'test-key')
        if self.reply['mode'] == 'acquiring' and action != 'status':
            self.assertEqual(len(headers['X-Pinpad-Signature']), 64)
        self.calls.append((action, data))
        if action == 'acquiring':
            if self.failure:
                raise TimeoutError()
            self.reply['state'] = {'approved': 'fulfilled', 'declined': 'cancelled', 'uncertain': 'review'}[data['outcome']]
        return {**self.reply, 'api_key': 'must not leak'}

    def bridge(self):
        return Checkout(SERVER, bank, self.path, 'k' * 32)

    def test_no_access_by_default_or_when_stale(self):
        view = {'catalog': {'data': {'payment_mode': 'acquiring', 'payment_provider': None}, 'stale': False}}
        for service in (None, Checkout(SERVER)):
            self.assertEqual('disabled', profile(view, service)['catalog']['data']['payment_mode'])
        self.assertEqual('acquiring', profile(view, self.bridge())['catalog']['data']['payment_mode'])
        view['catalog']['stale'] = True
        self.assertEqual('disabled', profile(view, self.bridge())['catalog']['data']['payment_mode'])
        self.assertEqual(Checkout(SERVER).request('start', self.data)['state'], 'unavailable')
        self.assertFalse(self.calls)
        self.dc.assert_not_called()

    def test_cable_checkout_is_qr_only_and_checks_the_cart_before_forwarding(self):
        service = self.bridge()
        line = dict(tariff_id=1, quantity=2, unit_price=750, requires_visit_date=True, validity_days=0)
        data = dict(kind='tickets', mode='qr', provider='tinkoff', request_id=str(uuid4()),
                    amount=1500, visit_date='2026-12-20', tickets=[line])
        self.reply.update(mode='qr', provider='tinkoff', url=LINK)
        for change in (dict(mode='acquiring', provider=None), dict(amount=1), dict(visit_date='2026-02-31'),
                       dict(tickets=[line, line], amount=3000), dict(tickets=[dict(line, quantity=True)], amount=750)):
            self.assertEqual(service.request('start', dict(data, **change))['state'], 'unavailable')
        self.assertEqual(service.request('preview', data)['state'], 'unavailable')
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(service.request('start', data), self.reply)
        self.assertEqual(len(self.calls), 1)
        self.dc.assert_not_called()

    def test_qr_never_calls_bank_and_only_returns_the_expected_origin(self):
        service = self.bridge()
        data = dict(self.data, mode='qr', provider='tinkoff')
        self.reply.update(mode='qr', provider='tinkoff', url=LINK)
        self.assertEqual(service.request('start', data), self.reply)
        for link in ['http://example.test', LINK.replace('.ski/', '.ski.example.test/'), LINK+'?x']:
            self.reply['url'] = link
            self.assertEqual(service.request('start', data)['state'], 'unavailable')
        self.dc.assert_not_called()

    def test_only_confirmed_card_expiry_is_forwarded_before_payment(self):
        service = Checkout(SERVER)
        data = dict(self.data, mode='qr', provider='tinkoff')
        expired = b'{"state":"changed","reason":"card_expired","details":"private"}'
        for body, expected in [(expired, {'state': 'changed', 'reason': 'card_expired'}),
                               (b'{"state":"changed"}', {'state': 'changed'}),
                               (b'{"reason":"card_expired"}', {'state': 'changed'}),
                               (b'{"state":"changed","reason":"unexpected"}', {'state': 'changed'}),
                               (b'bad json', {'state': 'changed'})]:
            with patch('vg_sync.post', side_effect=urllib.error.HTTPError('test', 422, '', {}, io.BytesIO(body))):
                self.assertEqual(service.request('start', data), expected)
        with patch('vg_sync.post', side_effect=urllib.error.HTTPError('test', 422, '', {}, io.BytesIO(expired))):
            self.assertEqual(service.request('start', dict(data, kind='skipass', tariff_id=26)), {'state': 'changed', 'reason': 'card_expired'})
        self.dc.assert_not_called()

    def test_renewal_needs_fresh_reader_and_matching_preview(self):
        service = Checkout(SERVER)
        data = dict(self.data, mode='qr', provider='tinkoff')
        offer = '1799000000.' + 'a' * 64
        reply = {'state': 'renewal', 'offer': offer, 'until': '2027-12-15'}
        token = service.remember(data['card_number'])
        with patch('vg_sync.post', return_value=reply) as remote:
            self.assertEqual(service.request('preview', dict(data, scan_id='fake'))['state'], 'unavailable')
            remote.assert_not_called()
            self.assertEqual(service.request('preview', dict(data, scan_id=token)), reply)
            self.assertEqual(service.request('start', dict(data, offer=offer, amount=data['amount']+1))['state'], 'unavailable')
            service.remember(data['card_number'])
            self.assertEqual(service.request('start', dict(data, offer=offer))['state'], 'unavailable')
            self.assertEqual(remote.call_count, 1)
        self.dc.assert_not_called()

    def test_conversion_is_bound_to_the_scan_and_server_controls_the_rule(self):
        service = Checkout(SERVER)
        data = dict(self.data, mode='qr', provider='tinkoff')
        offer = '1799000000.' + 'b' * 64
        reply = dict(state='rule_change', target_rule='New', offer=offer, until='2027-12-15', extend=True)
        token = service.remember(data['card_number'])
        with patch('vg_sync.post', return_value=reply) as remote:
            self.assertEqual(service.request('preview', dict(data, scan_id=token)), reply)
            self.assertEqual(service.request('start', dict(data, offer=offer, target_rule='Other'))['state'], 'unavailable')
            self.assertEqual(remote.call_count, 1)
        self.dc.assert_not_called()

    def test_browser_cannot_report_success_or_override_credentials(self):
        service = self.bridge()
        for action, extra in [('status', {'outcome': 'approved'}), ('acquiring', {}), ('start', {'terminal_code': 'other'}),
                              ('start', {'amount': -1}), ('start', {'amount': True}), ('start', {'outcome': 'approved'})]:
            self.assertEqual(service.request(action, {**self.data, **extra})['state'], 'unavailable')
        self.assertFalse(self.calls)
        self.dc.assert_not_called()

    def test_once_even_when_crm_times_out_after_approval(self):
        self.failure = True
        self.assertEqual(self.bridge().request('start', self.data)['state'], 'unavailable')
        self.failure = False
        restarted = self.bridge()
        self.assertEqual(restarted.request('status', {'request_id': self.data['request_id']})['state'], 'fulfilled')
        self.assertEqual(restarted.request('start', self.data)['state'], 'fulfilled')
        self.assertEqual(self.calls[1], self.calls[2])
        self.assertEqual(self.calls[2][1]['reference'], '123456789123')
        self.dc.assert_called_once()
        self.assertIn('150000', self.dc.call_args.args[0])

    def test_pinpad_serialized_even_for_different_requests(self):
        entered, release = threading.Event(), threading.Event()

        def debit(*args, **kwargs):
            entered.set()
            release.wait(3)
            return self.xml

        self.dc.side_effect = debit
        service = self.bridge()
        t = threading.Thread(target=service.request, args=('start', self.data))
        t.start()
        try:
            self.assertTrue(entered.wait(2))
            self.assertEqual(service.request('start', dict(self.data, request_id=str(uuid4())))['state'], 'review')
        finally:
            release.set()
            t.join()
        self.dc.assert_called_once()

    def test_ambiguous_pinpad_blocks_another_debit_across_restart(self):
        self.dc.side_effect = TimeoutError()
        self.assertEqual(self.bridge().request('start', self.data)['state'], 'review')
        self.assertEqual(self.bridge().request('start', dict(self.data, request_id=str(uuid4())))['state'], 'review')
        self.dc.assert_called_once()

    def test_mismatch_and_decline(self):
        service = self.bridge()
        self.reply['amount'] = 1
        self.assertEqual(service.request('start', self.data)['state'], 'unavailable')
        self.dc.assert_not_called()
        self.reply['amount'] = 1500
        self.dc.return_value = self.xml.replace('>00<', '>05<')
        self.assertEqual(service.request('start', self.data)['state'], 'cancelled')
        for wrong in ('12345678', '150000', '643', '123456789123'):
            self.dc.return_value = self.xml.replace(wrong, '0')
            self.assertEqual(service.debit(150000), ('uncertain', None))
