"""Kiosk checkout + real UPOS decision logic, synthetic driver and CRM only."""
from contextlib import closing
import ctypes as ct
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

os.environ['TERMINAL_SKIP_ENV'] = '1'
import sber_upos as sber
from vg_payment import Checkout

SERVER = SimpleNamespace(TERMINAL_CODE='test-key', BACKEND_API_BASE_URL='https://vg-admin.eskimos.ski')


class RetryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'checkout.sqlite3'
        self.bank = sber.SberPinpad('fake', 'python.exe', '12345678', 'test-printer')
        self.bank.invoke = self.invoke
        self.driver = Mock()
        self.driver._TestPinpad.return_value = 0
        self.driver._GetMerchantIdTerminalId.side_effect = self.identify
        self.driver._card_authorize13.side_effect = self.buy
        self.lookup = self.driver._GetOperationStatusByRequestId
        self.lookup.return_value = 4311
        self.code, self.rc = 2002, b'99'
        self.orders = {}
        self.reports = []
        self.pending = False
        self.ids = []
        remote = patch('vg_sync.post', side_effect=self.remote)
        remote.start()
        self.addCleanup(remote.stop)
        self.restart()

    def restart(self):
        self.checkout = Checkout(SERVER, self.bank, self.path, 'k' * 32)

    @staticmethod
    def identify(pointer):
        ct.cast(pointer, ct.POINTER(sber.Identity)).contents.terminal = b'12345678'
        return 0

    def buy(self, _, pointer):
        answer = ct.cast(pointer, ct.POINTER(sber.Answer13)).contents
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT outcome,reported,amount FROM operations WHERE upos_id=?",
                             (answer.request_id,)).fetchone()
            self.assertEqual(row, ('uncertain', 0, answer.amount // 100))
        self.assertNotIn(answer.request_id, self.ids)
        self.ids.append(answer.request_id)
        answer.rcode, answer.error = self.rc, self.code
        if not self.code:
            answer.rrn = b'123456789012'
        return self.code

    def invoke(self, action, minor=None, upos_id=None):
        request = dict(action=action, terminal=self.bank.terminal, printer=self.bank.printer, minor=minor, upos_id=upos_id)
        return sber.execute(self.driver, Mock(), request, Mock())

    def remote(self, url, data, headers):
        step = url.rsplit('/', 1)[1]
        request = data['request_id']
        if step == 'preview':
            return {'state': 'unchanged'}
        if step == 'start':
            self.assertNotIn(request, self.orders)
            self.orders[request] = dict(state='ready', mode='acquiring', amount=data['amount'], provider=None,
                                        reference=len(self.orders) + 1, remaining=180, pinpad_verified=True)
        quote = self.orders[request]
        if step == 'acquiring':
            self.assertEqual(set(data), {'request_id', 'outcome', 'reference'})
            self.reports.append(data.copy())
            if self.pending:
                raise TimeoutError()
            if quote['state'] == 'ready':
                quote['state'] = {'declined': 'cancelled', 'approved': 'fulfilled', 'uncertain': 'review'}[data['outcome']]
        return quote.copy()

    @staticmethod
    def order(card='E000111122223333', kind='skipass'):
        data = dict(mode='acquiring', kind=kind, amount=3000, card_number=card, provider=None, request_id=str(uuid4()))
        if kind == 'skipass':
            data['tariff_id'] = 1
        return data

    def preview(self, data):
        scan = self.checkout.remember(data['card_number'])
        return self.checkout.request('preview', dict(data, scan_id=scan))

    def pay(self, data):
        self.assertEqual(self.preview(data), {'state': 'unchanged'})
        return self.checkout.request('start', data)

    def test_denial_then_fresh_order_on_same_pass_one_debit_per_attempt(self):
        cases = [(2002, b'99', 'card_timeout'), (2000, b'99', 'cancelled'), (4334, b'99', 'card_timeout'),
                 (4451, b'51', 'insufficient_funds'), (4405, b'05', 'declined'), (4455, b'55', 'wrong_pin'),
                 (4465, b'65', 'limit'), (4454, b'54', 'expired_card')]
        for self.code, self.rc, reason in cases:
            with self.subTest(reason=reason):
                data = self.order()
                answer = self.pay(data)
                self.assertEqual((answer['state'], answer['reason']), ('cancelled', reason))
                self.assertEqual(self.checkout.request('start', data)['reason'], reason)
                self.restart()
                status = dict(request_id=data['request_id'])
                self.assertEqual(self.checkout.request('status', status)['reason'], reason)
                with patch.dict(self.orders[data['request_id']], reference=999):
                    self.assertNotIn('reason', self.checkout.request('status', status))
        self.code, self.rc = 0, b'00'
        self.assertEqual(self.pay(self.order())['state'], 'fulfilled')
        self.assertEqual(len(self.ids), len(cases) + 1)
        self.assertEqual(len(self.reports), len(self.ids))
        self.lookup.assert_called_once()

    def test_lost_refusal_report_and_restart_replay_only_original_decision(self):
        self.pending = True
        self.assertEqual(self.pay(self.order())['state'], 'unavailable')
        self.restart()
        self.assertEqual(self.preview(self.order())['reason'], 'payment_pending')
        self.pending = False
        self.assertEqual(self.checkout.retry_saved()['state'], 'cancelled')
        self.assertEqual(self.reports, [self.reports[0]] * 2)
        self.assertEqual(self.preview(self.order())['state'], 'unchanged')
        self.assertEqual(len(self.ids), 1)

    def test_unknown_status_keeps_both_products_for_one_pass_under_review_across_restart(self):
        self.lookup.return_value = 4316
        data = self.order()
        self.assertEqual(self.pay(data)['state'], 'review')
        self.restart()
        for kind in ('wallet', 'skipass'):
            same = self.order(kind=kind)
            self.assertEqual(self.preview(same)['reason'], 'payment_review')
            self.assertEqual(self.checkout.request('start', same)['state'], 'review')
        self.assertNotIn(data['card_number'].encode(), self.path.read_bytes())
        other = self.order('E000222233334444')
        self.assertEqual(self.preview(dict(other, request_id=data['request_id']))['reason'], 'payment_review')
        self.code, self.rc = 0, b'00'
        self.assertEqual(self.pay(other)['state'], 'fulfilled')
        self.assertEqual([r['outcome'] for r in self.reports], ['uncertain', 'approved'])
        self.assertEqual(self.orders[data['request_id']]['state'], 'review')
        self.assertEqual(len(self.ids), 2)

    def test_unknown_report_needs_matching_ack_before_isolation(self):
        self.lookup.return_value = 0  # Found is not proof of either success or failure.
        self.pending = True
        self.assertEqual(self.pay(self.order())['state'], 'unavailable')
        self.restart()
        other = self.order('E000222233334444')
        self.assertEqual(self.preview(other)['reason'], 'payment_pending')
        self.pending = False
        self.assertEqual(self.checkout.retry_saved()['state'], 'review')
        self.assertEqual(self.reports, [self.reports[0]] * 2)
        self.assertEqual(self.preview(other)['state'], 'unchanged')
        self.assertEqual(self.preview(self.order())['reason'], 'payment_review')
        self.assertEqual(len(self.ids), 1)
        self.lookup.assert_called_once()

    def test_anonymous_review_cannot_be_scoped_by_amount(self):
        self.code = 2004
        item = dict(tariff_id=12, unit_price=3000, quantity=1, requires_visit_date=True, validity_days=0)
        data = dict(mode='acquiring', kind='tickets', request_id=str(uuid4()), amount=3000,
                    provider=None, visit_date='2026-12-26', tickets=[item])
        self.assertEqual(self.checkout.request('start', data)['state'], 'review')
        self.restart()
        self.assertEqual(self.checkout.request('start', dict(data, request_id=str(uuid4())))['state'], 'payment_pending')
        self.assertEqual(self.preview(self.order())['state'], 'unavailable')
        self.assertEqual(len(self.ids), 1)

    def test_device_communication_failure_keeps_global_hold(self):
        self.lookup.return_value = 99
        self.assertEqual(self.pay(self.order())['state'], 'review')
        self.restart()
        other = self.order('E000222233334444')
        self.assertEqual(self.preview(other)['reason'], 'payment_pending')
        self.assertEqual(self.checkout.request('start', other)['state'], 'payment_pending')
        self.assertEqual(len(self.ids), 1)

    def test_new_id_after_collision_and_no_second_debit_while_busy(self):
        data = self.order()
        with patch('vg_payment.secrets.randbelow', side_effect=[10, 10, 11]):
            self.assertEqual(self.pay(data)['state'], 'cancelled')
            with self.checkout.lock:
                self.assertEqual(self.preview(self.order())['reason'], 'payment_pending')
                self.assertEqual(self.checkout.request('start', self.order())['state'], 'payment_pending')
            self.assertEqual(self.pay(self.order())['state'], 'cancelled')
        self.assertEqual(self.ids, [11, 12])
