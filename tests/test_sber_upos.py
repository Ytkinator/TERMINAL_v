import ctypes as ct
from contextlib import closing, redirect_stdout
import io
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

os.environ['TERMINAL_SKIP_ENV'] = '1'
import sber_upos as sber
import vg_kiosk
from vg_payment import Checkout, profile

SERVER = SimpleNamespace(TERMINAL_CODE='test-key', BACKEND_API_BASE_URL=vg_kiosk.CRM)
REFERENCE = '000123456789'


def device():
    return sber.SberPinpad('fake-upos', 'python.exe', '12345678', 'test-printer')


class DriverTests(unittest.TestCase):
    def setUp(self):
        self.driver = Mock()
        self.driver._TestPinpad.return_value = 0
        self.driver._GetMerchantIdTerminalId.side_effect = self.identify
        self.driver._card_authorize13.side_effect = self.approve
        self.kernel = Mock()
        self.printer = Mock()
        self.request = dict(action='purchase', terminal='12345678', minor=150000, printer='test-printer')

    def identify(self, pointer):
        ct.cast(pointer, ct.POINTER(sber.Identity)).contents.terminal = b'12345678'
        return 0

    def approve(self, track, pointer):
        self.assertIsNone(track)
        reply = ct.cast(pointer, ct.POINTER(sber.Answer13)).contents
        self.assertEqual(bytes(reply), bytes(sber.Answer13(operation=1, amount=150000, currency=643)))
        reply.rcode = b'00'
        reply.rrn = REFERENCE.encode()
        reply.card_id = b'sensitive'
        reply.check = 42
        return 0

    def run_worker(self, **changes):
        return sber.execute(self.driver, self.kernel, {**self.request, **changes}, lambda _: self.printer)

    def test_windows_x86_layout_from_pilot_header(self):
        self.assertEqual(ct.sizeof(sber.Identity), 25)
        a = sber.Answer13
        self.assertEqual((ct.sizeof(a), a.check.offset, a.error.offset, a.rrn.offset, a.currency.offset),
                         (464, 31, 67, 252, 265))

    def test_diagnostics_and_preconditions_never_debit(self):
        self.assertEqual(self.run_worker(action='check', minor=None), {'stage': 'ready'})
        self.assertEqual(self.run_worker(terminal='87654321'), {'stage': 'identity'})
        self.driver._TestPinpad.return_value = 13
        self.assertEqual(self.run_worker(), {'stage': 'pinpad'})
        self.driver._TestPinpad.return_value = 0
        self.assertEqual(sber.execute(self.driver, self.kernel, self.request, Mock(side_effect=OSError())),
                         {'stage': 'printer'})
        for params in [dict(action='refund'), dict(minor=True), dict(minor=-1), dict(minor=1_000_000_001)]:
            with self.assertRaises(ValueError):
                self.run_worker(**params)
        self.driver._card_authorize13.assert_not_called()
        self.printer.send.assert_not_called()

    def test_slip_is_private_and_always_released_even_when_printing_fails(self):
        for failure in (False, True):
            with self.subTest(failure=failure), patch('sber_upos.ct.string_at', return_value=b'slip\0padding'):
                self.kernel.GlobalSize.return_value = 12
                self.printer.send.side_effect = OSError() if failure else None
                reply = self.run_worker()
                self.assertEqual(reply, dict(outcome='approved', reference=REFERENCE, minor=150000,
                                             stage='completed', slip='failed' if failure else 'queued'))
                self.printer.send.assert_called_with(b'slip')
                self.kernel.GlobalFree.assert_called_with(42)
        self.assertEqual(self.kernel.GlobalFree.call_count, 2)
        self.assertEqual(self.driver._card_authorize13.call_count, 2)

    def test_only_matching_success_or_definite_refusal_is_final(self):
        good = dict(operation=1, amount=150000, currency=643, rcode=b'00', rrn=REFERENCE.encode())
        def decision(code=0, **changes):
            return sber.decision(code, sber.Answer13(**{**good, **changes}), 150000)
        self.assertEqual(decision(), ('approved', REFERENCE))
        for params in [dict(operation=3), dict(amount=149999), dict(currency=840), dict(error=4451),
                       dict(rcode=b'99'), dict(rrn=b'000000000000'), dict(rrn=b'1234'), dict(rrn=b'12345678900X'),
                       dict(code=2002, error=2002, rcode=b'99'), dict(code=4494, error=4494, rcode=b'94'),
                       dict(code=4451, error=4405, rcode=b'51'), dict(code=4451, error=4451, rcode=b'00')]:
            self.assertEqual(decision(**params), ('uncertain', None))
        for code, rcode in [(2000, b'99'), (4405, b'05'), (4451, b'51')]:
            self.assertEqual(decision(code, rcode=rcode, error=code, rrn=b''), ('declined', None))

    @patch('sber_upos.subprocess.run')
    def test_worker_boundary(self, run):
        bank = device()
        with patch.dict(os.environ, {'TERMINAL_CODE': 'sensitive', 'TERMINAL_PINPAD_SECRET': 'sensitive'}):
            run.return_value.stdout = b'{"stage":"ready","card":"sensitive"}'
            self.assertEqual(bank.check(), {'connected': True, 'printer_ready': True, 'stage': 'ready'})
            args, kw = run.call_args
            self.assertNotIn('sensitive', str((args, kw)))
            self.assertNotIn(bank.terminal, str(args))
            self.assertEqual(kw['cwd'], bank.directory)
            self.assertEqual(json.loads(kw['input'])['action'], 'check')
            self.assertIsNone(json.loads(kw['input'])['minor'])
        run.return_value.stdout = b'{"stage":"completed","outcome":"approved","minor":10,"reference":"invalid"}'
        self.assertEqual(bank.debit(10), ('uncertain', None))
        run.return_value.stdout = b'not-json'
        self.assertEqual(bank.debit(10), ('uncertain', None))
        run.side_effect = subprocess.TimeoutExpired('worker', 125)
        self.assertEqual(bank.debit(10), ('uncertain', None))
        self.assertEqual(run.call_count, 4)

    def test_cli_selects_only_the_requested_diagnostic(self):
        output = io.StringIO()
        with patch('sys.argv', ['vg_kiosk.py', '--check-bank', 'sber']), patch('vg_kiosk.check_bank') as dc, \
                patch('sber_upos.SberPinpad.configured') as config, patch('os.chdir'), redirect_stdout(output):
            config.return_value.check.return_value = {'connected': False, 'stage': 'identity'}
            with self.assertRaises(SystemExit) as exit_code:
                vg_kiosk.main()
            self.assertEqual(exit_code.exception.code, 2)
            self.assertEqual(json.loads(output.getvalue())['stage'], 'identity')
            dc.assert_not_called()
            config.return_value.debit.assert_not_called()


class CheckoutTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'checkout.sqlite3'
        self.data = dict(mode='acquiring', kind='wallet', request_id=str(uuid4()),
                         card_number='000AB123', amount=1500, provider=None)
        self.quote = dict(state='ready', mode='acquiring', amount=1500, provider=None, reference=45, remaining=180,
                          pinpad_verified=True)
        self.bank = device()
        self.bank.check = Mock(return_value={'stage': 'ready'})
        self.bank.invoke = Mock(side_effect=self.worker)
        self.reports = []
        self.failure = False
        patcher = patch('vg_sync.post', side_effect=self.remote)
        patcher.start()
        self.addCleanup(patcher.stop)

    def bridge(self):
        return Checkout(SERVER, self.bank, self.path, 'k' * 32)

    def remote(self, url, data, headers):
        step = url.rsplit('/', 1)[1]
        if step != 'status' and data.get('mode') != 'qr':
            self.assertEqual(len(headers['X-Pinpad-Signature']), 64)
        if step == 'preview':
            self.assertNotIn('scan_id', data)
            return {'state': 'unchanged'}
        if step == 'acquiring':
            self.reports.append(data)
            if self.failure:
                raise TimeoutError()
            self.quote['state'] = {'approved': 'fulfilled', 'declined': 'cancelled', 'uncertain': 'review'}[data['outcome']]
        return self.quote.copy()

    def preview(self, service):
        token = service.remember(self.data['card_number'])
        self.assertEqual(service.request('preview', dict(self.data, scan_id=token)), {'state': 'unchanged'})

    def worker(self, action, minor):
        self.assertEqual((action, minor), ('purchase', 150000))
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute('SELECT outcome,reported,checkout_id,amount FROM operations').fetchone()
            self.assertEqual(row, ('uncertain', 0, 45, 1500))
        return dict(stage='completed', minor=minor, outcome='approved', reference=REFERENCE)

    def test_tickets_without_scan_match_one_approved_payment(self):
        service = self.bridge()
        line = dict(tariff_id=12, unit_price=750, quantity=2, requires_visit_date=True, validity_days=0)
        data = dict(mode='acquiring', kind='tickets', request_id=str(uuid4()), amount=1500,
                    provider=None, visit_date='2026-12-26', tickets=[line])
        self.bank.check.return_value = {'stage': 'pinpad'}
        self.assertEqual(service.request('start', data)['state'], 'pinpad_unavailable')
        self.bank.check.return_value = {'stage': 'ready'}
        with patch.dict(self.quote, pinpad_verified=False):
            self.assertEqual(service.request('start', data)['state'], 'review')
        self.bank.invoke.assert_not_called()
        self.quote['delivery'] = [dict(title='Проезд', code=str(i) * 16) for i in [1, 2]]
        for _ in range(2):
            self.assertEqual(service.request('start', data)['delivery'], self.quote['delivery'])
        self.assertEqual(service.request('status', dict(request_id=str(uuid4())))['state'], 'review')
        self.bank.invoke.assert_called_once()

    def test_rent_without_scan_requires_contact_does_not_store_or_return_it(self):
        service = self.bridge()
        data = dict(mode='acquiring', kind='rent', request_id=str(uuid4()), amount=1500,
                    provider=None, pickup_date='2026-12-26', duration_minutes=60, name='Анна', phone='+79000000000',
                    selection=[dict(kind='category', id=2, quantity=1)])
        for changes in (dict(phone='bad'), dict(name=''), dict(name='!'), dict(card_number='000AB123')):
            self.assertEqual(service.request('start', dict(data, **changes))['state'], 'unavailable')
        self.bank.check.assert_not_called()
        code = dict(title='Прокат', code='rent_order:RNT-'+'A'*20)
        self.quote.update(delivery=[dict(code, phone=data['phone'])])
        self.assertEqual(service.request('start', data)['delivery'], [code])
        self.assertNotIn(data['phone'].encode(), self.path.read_bytes())
        self.bank.invoke.assert_called_once()

    def test_one_scan_one_purchase_then_retry_only_the_report(self):
        service = self.bridge()
        self.assertEqual(service.request('start', self.data)['state'], 'unavailable')
        self.preview(service)
        for changes in (dict(amount=500), dict(request_id=str(uuid4())), dict(card_number='00012345')):
            self.assertEqual(service.request('start', dict(self.data, **changes))['state'], 'unavailable')
        self.bank.invoke.assert_not_called()
        self.failure = True
        self.assertEqual(service.request('start', self.data)['state'], 'unavailable')
        self.failure = False
        restarted = self.bridge()
        self.assertEqual(restarted.request('status', {'request_id': self.data['request_id']}), self.quote)
        self.assertEqual(restarted.request('start', self.data)['state'], 'fulfilled')
        self.assertEqual(self.reports, [dict(request_id=self.data['request_id'], outcome='approved',
                                             reference=REFERENCE)] * 2)
        self.assertEqual(restarted.request('start', dict(self.data, request_id=str(uuid4())))['state'], 'unavailable')
        self.bank.invoke.assert_called_once()

    def test_no_debit_without_positive_order_and_remaining_time(self):
        service = self.bridge()
        for field in ('remaining', 'reference'):
            for value in (0, True, None, '1'):
                self.preview(service)
                with patch.dict(self.quote, {field: value}):
                    self.assertEqual(service.request('start', self.data)['state'], 'review')
        self.bank.invoke.assert_not_called()

    def test_legacy_crm_cannot_authorize_sber(self):
        del self.quote['pinpad_verified']
        service = self.bridge()
        self.preview(service)
        self.assertEqual(service.request('start', self.data)['state'], 'review')
        self.bank.invoke.assert_not_called()

    def test_qr_never_probes_or_arms_sber_even_with_an_old_dual_catalog(self):
        service = self.bridge()
        catalog = dict(payment_mode='qr', payment_provider='tinkoff', pinpad_enabled=True)
        view = profile({'catalog': dict(data=catalog, stale=False)}, service)['catalog']['data']
        self.assertEqual(view, dict(catalog, pinpad_enabled=False))
        qr = dict(self.data, mode='qr', provider='tinkoff', scan_id=service.remember(self.data['card_number']))
        self.assertEqual(service.request('preview', qr), {'state': 'unchanged'})
        self.assertEqual(service.request('start', self.data)['state'], 'unavailable')
        self.bank.check.assert_not_called()
        self.bank.invoke.assert_not_called()

    def test_unavailable_sber_is_not_replaced_by_qr(self):
        service = self.bridge()
        self.bank.check.return_value = {'stage': 'pinpad'}
        request = dict(self.data, scan_id=service.remember(self.data['card_number']))
        self.assertEqual(service.request('preview', request), {'state': 'unavailable', 'reason': 'pinpad'})
        self.assertEqual(service.request('start', self.data)['state'], 'unavailable')
        self.bank.invoke.assert_not_called()

    def test_background_recovers_known_decisions_without_guest_or_another_debit(self):
        for outcome, expected in [('approved', 'fulfilled'), ('declined', 'cancelled')]:
            with self.subTest(outcome=outcome):
                self.data['request_id'] = str(uuid4())
                self.quote.update(state='ready')
                self.bank.invoke.reset_mock()
                self.bank.invoke.side_effect = lambda action, minor: dict(
                    stage='completed', minor=minor, outcome=outcome,
                    reference=REFERENCE if outcome == 'approved' else None)
                service = self.bridge()
                self.assertIsNone(service.retry_saved())
                self.preview(service)
                self.failure = True
                self.assertEqual(service.request('start', self.data)['state'], 'unavailable')
                original = self.reports[-1].copy()
                stop = Mock()
                delays = []
                def tick(seconds):
                    delays.append(seconds)
                    self.failure = len(delays) == 1
                    return len(delays) > 3
                stop.wait.side_effect = tick
                service.recover_reports(stop)
                self.assertEqual(delays, [15, 30, 15, 15])
                self.assertEqual(self.reports[-3:], [original] * 3)
                self.assertEqual(self.quote['state'], expected)
                self.assertTrue(service.pinpad_ready())
                self.bank.invoke.assert_called_once()

    def test_recovery_rechecks_after_interrupted_status_and_refuses_mismatched_order(self):
        service = self.bridge()
        self.preview(service)
        self.failure = True
        self.assertEqual(service.request('start', self.data)['state'], 'unavailable')
        self.failure = False
        with patch('vg_sync.post', side_effect=IncompleteRead(b'')):
            self.assertEqual(service.retry_saved()['state'], 'unavailable')
        with patch.dict(self.quote, reference=46):
            self.assertEqual(service.retry_saved()['state'], 'review')
        self.assertEqual(len(self.reports), 1)
        self.assertFalse(service.pinpad_ready())
        self.assertEqual(service.retry_saved()['state'], 'fulfilled')
        self.bank.invoke.assert_called_once()

    def test_background_never_resolves_unknown_bank_outcome(self):
        service = self.bridge()
        self.preview(service)
        self.bank.invoke.side_effect = None
        self.bank.invoke.return_value = {}
        self.assertEqual(service.request('start', self.data)['state'], 'review')
        stop = Mock()
        stop.wait.side_effect = [False, False, True]
        with patch('vg_sync.post') as post:
            service.recover_reports(stop)
            post.assert_not_called()
        self.assertFalse(service.pinpad_ready())
        self.bank.invoke.assert_called_once()

    def test_restart_after_lost_report_rechecks_order_before_delivery(self):
        service = self.bridge()
        self.preview(service)
        self.failure = True
        self.assertEqual(service.request('start', self.data)['state'], 'unavailable')
        self.failure = False
        for field in ('amount', 'reference'):
            with patch.dict(self.quote, {field: 10}):
                self.assertEqual(self.bridge().retry_saved(), {'state': 'review'})
        self.assertEqual(len(self.reports), 1)
        self.assertEqual(self.bridge().retry_saved()['state'], 'fulfilled')
        self.assertIsNone(self.bridge().retry_saved())
        self.assertEqual(len(self.reports), 2)
        self.bank.invoke.assert_called_once()

    def test_lost_worker_or_wrong_crm_ack_blocks_further_sales(self):
        service = self.bridge()
        self.preview(service)
        self.bank.invoke.side_effect = None
        self.bank.invoke.return_value = {}
        self.assertEqual(service.request('start', self.data)['state'], 'review')
        self.assertEqual(self.reports[0]['outcome'], 'uncertain')
        self.assertIsNone(self.bridge().retry_saved())
        self.data['request_id'] = str(uuid4())
        restarted = self.bridge()
        scan = restarted.remember(self.data['card_number'])
        self.assertEqual(restarted.request('preview', dict(self.data, scan_id=scan))['state'], 'unavailable')
        self.assertEqual(restarted.request('start', self.data)['state'], 'review')
        self.bank.invoke.assert_called_once()

    def test_mismatched_crm_acknowledgement_is_not_marked_reported(self):
        service = self.bridge()
        self.preview(service)
        def wrong_ack(*args):
            result = self.worker(*args)
            self.quote.update(reference=46)
            return result
        self.bank.invoke.side_effect = wrong_ack
        self.assertEqual(service.request('start', self.data)['state'], 'review')
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT reported FROM operations').fetchone(), (0,))
        self.quote.update(reference=45)
        self.assertEqual(self.bridge().request('status', {'request_id': self.data['request_id']})['state'], 'fulfilled')
        self.bank.invoke.assert_called_once()

    def test_existing_unresolved_inpas_journal_blocks_sber(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE operations (request TEXT PRIMARY KEY, outcome TEXT, reference TEXT, reported INTEGER DEFAULT 0)')
            db.execute("INSERT INTO operations VALUES ('old','uncertain',NULL,1)")
        service = self.bridge()
        scan = service.remember(self.data['card_number'])
        self.assertEqual(service.request('preview', dict(self.data, scan_id=scan))['state'], 'unavailable')
        self.assertEqual(service.request('start', self.data)['state'], 'review')
        self.bank.invoke.assert_not_called()
