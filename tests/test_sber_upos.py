import ctypes as ct
from contextlib import closing, redirect_stdout
import hmac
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
SOURCE = 'CN:427600******1234;RN:42;RRN:000123456789;AC:A1B2C3'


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
        self.request = dict(action='purchase', terminal='12345678', minor=150000, printer='test-printer',
                            upos_id=0xFFFFFFFE)

    def identify(self, pointer):
        ct.cast(pointer, ct.POINTER(sber.Identity)).contents.terminal = b'12345678'
        return 0

    def approve(self, track, pointer):
        self.assertIsNone(track)
        reply = ct.cast(pointer, ct.POINTER(sber.Answer13)).contents
        self.assertEqual(bytes(reply), bytes(sber.Answer13(operation=1, amount=150000, currency=643,
                                                           request_id=self.request['upos_id'])))
        reply.rcode = b'00'
        reply.rrn = REFERENCE.encode()
        reply.card_id = b'sensitive'
        reply.check = 42
        return 0

    def run_worker(self, **changes):
        return sber.execute(self.driver, self.kernel, {**self.request, **changes}, lambda _: self.printer)

    def bank_answer(self, code, rcode=b'99', **fields):
        def respond(track, pointer):
            self.assertIsNone(track)
            answer = ct.cast(pointer, ct.POINTER(sber.Answer13)).contents
            self.assertEqual((answer.operation, answer.amount, answer.currency, answer.request_id),
                             (1, 150000, 643, self.request['upos_id']))
            answer.error = code
            answer.rcode = rcode
            for name, value in fields.items():
                setattr(answer, name, value)
            return code
        self.driver._card_authorize13.side_effect = respond

    def test_approved_purchase_only_exports_a_complete_masked_reference(self):
        fields = dict(rrn=REFERENCE.encode(), auth_code=b'A1B2C3', card_id=b'427600******1234', number=42)
        self.bank_answer(0, b'00', **fields)
        self.assertEqual(self.run_worker()['universal_id'], SOURCE)
        self.bank_answer(0, b'00', **{**fields, 'card_id': b'************1234'})
        self.assertEqual(self.run_worker()['universal_id'], SOURCE.replace('427600', '******'))
        for changes in (dict(card_id=b'4276001234561234'), dict(card_id=b'wrong'), dict(number=0),
                        dict(auth_code=b''), dict(auth_code=b';AC:7'), dict(request_id=13)):
            self.bank_answer(0, b'00', **{**fields, **changes})
            self.assertNotIn('universal_id', self.run_worker())
        self.bank_answer(4451, b'51', **fields)
        self.assertNotIn('universal_id', self.run_worker())

    def test_windows_x86_layout_from_pilot_header(self):
        self.assertEqual(ct.sizeof(sber.Identity), 25)
        a = sber.Answer13
        self.assertEqual((ct.sizeof(a), a.check.offset, a.error.offset, a.request_id.offset,
                          a.rrn.offset, a.currency.offset, a.entry.offset), (464, 31, 67, 244, 252, 265, 269))
        self.assertEqual((ct.sizeof(sber.StatusQuery), sber.StatusQuery.request_id.offset), (8, 4))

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
        self.driver._GetOperationStatusByRequestId.assert_not_called()
        self.printer.send.assert_not_called()

    def test_reserved_or_invalid_request_id_never_reaches_the_bank(self):
        bank = device()
        bank.invoke = Mock()
        for value in (None, True, 0, -1, 0xFFFFFFFF, 0x100000000, '1', 1.0):
            with self.subTest(value=value):
                self.assertEqual(bank.debit(150000, value), ('uncertain', None, None, None))
                with self.assertRaises(ValueError):
                    self.run_worker(upos_id=value)
        bank.invoke.assert_not_called()
        self.driver._card_authorize13.assert_not_called()
        self.driver._GetOperationStatusByRequestId.assert_not_called()

    def test_shared_guest_queue_releases_slip_without_reading_or_printing_raw_bytes(self):
        for guest in ('', ' test-PRINTER ', 'dedicated-guest'):
            with self.subTest(guest=guest), patch.dict(os.environ, VG_RECEIPT_PRINTER=guest), \
                    patch('sber_upos.subprocess.run') as run:
                run.return_value.stdout = b'{}'
                device().invoke('purchase', 150000, self.request['upos_id'])
                request = json.loads(run.call_args.kwargs['input'])
                self.assertEqual(request['print_slip'], guest == 'dedicated-guest')
                if not request['print_slip']:
                    result = self.run_worker(**request)
                    self.assertEqual((result['outcome'], result['slip']), ('approved', 'skipped'))
        self.kernel.GlobalSize.assert_not_called()
        self.kernel.GlobalFree.assert_called_with(42)
        self.assertEqual(self.kernel.GlobalFree.call_count, 2)
        self.printer.send.assert_not_called()

    def test_slip_is_private_and_always_released_even_when_printing_fails(self):
        for failure in (False, True):
            with self.subTest(failure=failure), patch('sber_upos.ct.string_at', return_value=b'slip\0padding'):
                self.kernel.GlobalSize.return_value = 12
                self.printer.send.side_effect = OSError() if failure else None
                reply = self.run_worker(print_slip=True)
                self.assertEqual(reply, dict(outcome='approved', reference=REFERENCE, minor=150000,
                                             upos_id=self.request['upos_id'],
                                             stage='completed', slip='failed' if failure else 'queued'))
                self.printer.send.assert_called_with(b'slip')
                self.kernel.GlobalFree.assert_called_with(42)
        self.assertEqual(self.kernel.GlobalFree.call_count, 2)
        self.assertEqual(self.driver._card_authorize13.call_count, 2)
        self.driver._GetOperationStatusByRequestId.assert_not_called()

    def test_single_zero_needs_all_other_approval_fields(self):
        for fields in (dict(), dict(operation=2), dict(amount=1), dict(currency=840),
                       dict(request_id=1), dict(rrn=b''), dict(rrn=b'000000000000'),
                       dict(rrn=b'1234'), dict(rrn=b'12345678901X')):
            with self.subTest(fields=fields):
                self.bank_answer(0, b'0', **{'rrn': REFERENCE.encode(), **fields})
                result = self.run_worker()
                expected = ('uncertain', None) if fields else ('approved', REFERENCE)
                self.assertEqual((result['outcome'], result['reference']), expected)
        for rc in (b'', b' 0', b'0 ', b'000', b'0X', b'99'):
            with self.subTest(rc=rc):
                self.bank_answer(0, rc, rrn=REFERENCE.encode())
                self.assertEqual(self.run_worker()['outcome'], 'uncertain')
        self.driver._GetOperationStatusByRequestId.assert_not_called()

    def test_only_matching_success_or_definite_refusal_is_final(self):
        good = dict(operation=1, amount=150000, currency=643, rcode=b'00', rrn=REFERENCE.encode())
        def decision(code=0, **changes):
            return sber.decision(code, sber.Answer13(**{**good, **changes}), 150000)
        self.assertEqual(decision(), ('approved', REFERENCE))
        for params in [dict(operation=3), dict(amount=149999), dict(currency=840), dict(error=4451),
                       dict(rcode=b'99'), dict(rrn=b'000000000000'), dict(rrn=b'1234'), dict(rrn=b'12345678900X'),
                       dict(rcode=b'0', error=1), dict(rcode=b'0', code=1), dict(rcode=b'0', code=4451, error=4451),
                       dict(code=2002, error=2002, rcode=b'99'), dict(code=4494, error=4494, rcode=b'94'),
                       dict(code=4451, error=4405, rcode=b'51'), dict(code=4451, error=4451, rcode=b'00')]:
            self.assertEqual(decision(**params), ('uncertain', None))
        for code, rcode in [(2000, b'99'), (4405, b'05'), (4451, b'51')]:
            self.assertEqual(decision(code, rcode=rcode, error=code, rrn=b''), ('declined', None))

    def test_timeout_checks_only_the_original_request_and_only_4311_confirms_no_debit(self):
        self.bank_answer(2002)
        lookup = self.driver._GetOperationStatusByRequestId
        for status in (4311, 0, 4316, 2004, 99, 4338, 12):
            with self.subTest(status=status):
                self.driver.reset_mock()
                def check_request(pointer, result):
                    self.driver._card_authorize13.assert_called_once()
                    query = ct.cast(pointer, ct.POINTER(sber.StatusQuery)).contents
                    self.assertEqual((query.size, query.request_id), (8, self.request['upos_id']))
                    self.assertIsNone(result)
                    return status
                lookup.side_effect = check_request
                reply = self.run_worker()
                expected = dict(stage='completed', minor=150000, upos_id=self.request['upos_id'],
                                outcome='uncertain', reference=None, slip='none')
                if status == 4311:
                    expected.update(outcome='declined', reason='card_timeout')
                elif status in (0, 4316):
                    expected.update(reason='review')
                self.assertEqual(reply, expected)
                self.driver._card_authorize13.assert_called_once()
                lookup.assert_called_once()
        self.printer.send.assert_not_called()

    def test_status_not_found_cannot_override_contradictory_payment_evidence(self):
        self.driver._GetOperationStatusByRequestId.return_value = 4311
        for fields in [dict(card_id=b'synthetic'), dict(entry=b'E'), dict(card_hash=b'synthetic'),
                       dict(aid=b'synthetic'), dict(rrn=REFERENCE.encode()),
                       dict(auth_code=b'test'), dict(rcode=b'00'), dict(rcode=b''), dict(request_id=1),
                       dict(operation=3), dict(amount=10), dict(currency=840), dict(error=2004)]:
            with self.subTest(fields=fields):
                self.driver.reset_mock()
                self.bank_answer(2002, **fields)
                reply = self.run_worker()
                self.assertEqual(reply['outcome'], 'uncertain')
                self.assertEqual(reply['upos_id'], fields.get('request_id', self.request['upos_id']))
                self.driver._card_authorize13.assert_called_once()
                self.driver._GetOperationStatusByRequestId.assert_not_called()

    def test_interrupted_status_lookup_releases_the_slip_without_retrying_purchase(self):
        self.bank_answer(2002, check=42)
        self.kernel.GlobalSize.return_value = 0
        self.driver._GetOperationStatusByRequestId.side_effect = OSError('lookup failed')
        with self.assertRaises(OSError):
            self.run_worker()
        self.kernel.GlobalFree.assert_called_once_with(42)
        self.printer.close.assert_called_once_with(self.printer.handle)
        self.driver._card_authorize13.assert_called_once()
        self.driver._GetOperationStatusByRequestId.assert_called_once()

    def test_transport_failures_duplicates_and_conflicting_replies_cannot_decline(self):
        for code, fields in [(2004, {}), (4338, {}), (12, {}), (99, {}), (4316, {}), (4311, {}),
                             (4494, dict(rcode=b'94')), (4451, dict(rcode=b'05')), (2000, dict(rcode=b'51')),
                             (2000, dict(rrn=REFERENCE.encode())), (4451, dict(rcode=b'51', auth_code=b'test')),
                             (0, dict(rcode=b'00', rrn=REFERENCE.encode(), request_id=1))]:
            with self.subTest(code=code, fields=fields):
                self.bank_answer(code, **fields)
                reply = self.run_worker()
                self.assertEqual((reply['outcome'], reply['reference']), ('uncertain', None))
        self.driver._GetOperationStatusByRequestId.assert_not_called()

    def test_definite_refusals_return_only_safe_reasons(self):
        for code, rcode, reason in [(2000, b'99', 'cancelled'), (4117, b'', 'cancelled'),
                                    (4134, b'99', 'not_started'), (4334, b'99', 'card_timeout'),
                                    (4405, b'05', 'declined'), (4451, b'51', 'insufficient_funds'),
                                    (4454, b'54', 'expired_card'), (4455, b'55', 'wrong_pin'),
                                    (4461, b'61', 'limit'), (4465, b'65', 'limit')]:
            with self.subTest(code=code):
                self.bank_answer(code, rcode, error_text=b'sensitive')
                self.assertEqual(self.run_worker(), dict(stage='completed', minor=150000, outcome='declined',
                                                        reference=None, reason=reason, slip='none',
                                                        upos_id=self.request['upos_id']))
        self.driver._GetOperationStatusByRequestId.assert_not_called()

    def test_only_preflight_failures_are_reported_as_not_started(self):
        bank = device()
        with patch.object(bank, 'invoke') as invoke, redirect_stdout(io.StringIO()):
            for stage in ('runtime', 'busy', 'driver', 'pinpad', 'identity', 'printer'):
                invoke.return_value = dict(stage=stage)
                self.assertEqual(bank.debit(10, 1), ('declined', None, 'not_started', None))
            for stage in ('worker', 'ready', 'unknown'):
                invoke.return_value = dict(stage=stage)
                self.assertEqual(bank.debit(10, 1), ('uncertain', None, None, None))

    def test_worker_must_confirm_the_same_id_and_amount_and_return_a_known_reason(self):
        bank = device()
        completed = dict(stage='completed', outcome='declined', minor=10, upos_id=1, reference=None,
                         reason='insufficient_funds')
        with patch.object(bank, 'invoke') as invoke:
            for changes, expected in [
                ({}, ('declined', None, 'insufficient_funds')),
                (dict(reason='sensitive'), ('declined', None, 'declined')),
                (dict(outcome='approved', reference=REFERENCE), ('approved', REFERENCE, None)),
                (dict(outcome='uncertain'), ('uncertain', None, None)),
                (dict(outcome='uncertain', reason='review'), ('uncertain', None, 'review')),
                (dict(reference=REFERENCE), ('uncertain', None, None)),
                (dict(minor=11), ('uncertain', None, None)),
                (dict(upos_id=True), ('uncertain', None, None)),
                (dict(upos_id=2), ('uncertain', None, None)),
                (dict(upos_id=None), ('uncertain', None, None)),
            ]:
                with self.subTest(changes=changes):
                    invoke.return_value = {**completed, **changes}
                    self.assertEqual(bank.debit(10, 1), (*expected, None))
                    invoke.assert_called_with('purchase', 10, 1)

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
        run.return_value.stdout = b'{"stage":"completed","outcome":"approved","minor":10,"upos_id":23,"reference":"invalid"}'
        self.assertEqual(bank.debit(10, 23), ('uncertain', None, None, None))
        self.assertEqual(json.loads(run.call_args.kwargs['input'])['upos_id'], 23)
        run.return_value.stdout = b'not-json'
        self.assertEqual(bank.debit(10, 23), ('uncertain', None, None, None))
        run.side_effect = subprocess.TimeoutExpired('worker', 155)
        self.assertEqual(bank.debit(10, 23), ('uncertain', None, None, None))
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
            if 'universal_id' in data:
                message = f"test-key|{self.data['request_id']}|approved|{REFERENCE}|{SOURCE}"
                self.assertEqual(headers['X-Pinpad-Signature'], hmac.digest(b'k' * 32, message.encode(), 'sha256').hex())
            self.reports.append(data)
            if self.failure:
                raise TimeoutError()
            self.quote['state'] = {'approved': 'fulfilled', 'declined': 'cancelled', 'uncertain': 'review'}[data['outcome']]
        return self.quote.copy()

    def preview(self, service):
        token = service.remember(self.data['card_number'])
        self.assertEqual(service.request('preview', dict(self.data, scan_id=token)), {'state': 'unchanged'})

    def worker(self, action, minor, upos_id):
        self.assertEqual((action, minor), ('purchase', 150000))
        self.assertIs(type(upos_id), int)
        self.assertTrue(1 <= upos_id <= 0xFFFFFFFE)
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute('SELECT outcome,reported,checkout_id,amount,upos_id FROM operations').fetchone()
            self.assertEqual(row, ('uncertain', 0, 45, 1500, upos_id))
        return dict(stage='completed', minor=minor, upos_id=upos_id, outcome='approved', reference=REFERENCE)

    @patch('vg_payment._dpapi', side_effect=lambda payload, **kw: payload[::-1])
    def test_refund_reference_is_signed_replayed_then_removed(self, protect):
        self.quote['supports_refund_reference'] = True
        self.bank.invoke.side_effect = lambda *args: dict(self.worker(*args), universal_id=SOURCE)
        service = self.bridge()
        self.preview(service)
        self.failure = True
        self.assertEqual(service.request('start', self.data)['state'], 'unavailable')
        self.assertEqual(self.reports[0]['universal_id'], SOURCE)
        with closing(sqlite3.connect(self.path)) as db:
            sealed, = db.execute('SELECT refund_source FROM operations').fetchone()
            self.assertNotIn(SOURCE.encode(), sealed)
            self.failure = False
            result = self.bridge().retry_saved()
            self.assertEqual(result['state'], 'fulfilled')
            self.assertNotIn(SOURCE, json.dumps(result))
            self.assertEqual(db.execute('SELECT reported,refund_source FROM operations').fetchone(), (1, None))
        self.assertEqual(self.reports, [self.reports[0]] * 2)
        self.bank.invoke.assert_called_once()

    @patch('vg_payment._dpapi', side_effect=lambda payload, **kw: payload[::-1])
    def test_refund_reference_cannot_be_replayed_for_another_purchase(self, protect):
        self.quote['supports_refund_reference'] = True
        self.bank.invoke.side_effect = lambda *args: dict(self.worker(*args), universal_id=SOURCE)
        service = self.bridge()
        self.preview(service)
        self.failure = True
        self.assertEqual(service.request('start', self.data)['state'], 'unavailable')
        self.failure = False
        for invalid in [b'broken', f'{uuid4()}|{SOURCE}'.encode()[::-1]]:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute('UPDATE operations SET refund_source=?', (invalid,))
            self.assertEqual(service.request('status', dict(request_id=self.data['request_id']))['state'], 'review')
            self.assertEqual(self.bridge().retry_saved()['state'], 'review')
        self.assertEqual(len(self.reports), 1)
        self.bank.invoke.assert_called_once()

    @patch('vg_payment._dpapi', side_effect=OSError())
    def test_unavailable_protection_still_reports_approval_by_rrn(self, protect):
        self.quote['supports_refund_reference'] = True
        self.bank.invoke.side_effect = lambda *args: dict(self.worker(*args), universal_id=SOURCE)
        service = self.bridge()
        self.preview(service)
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(service.request('start', self.data)['state'], 'fulfilled')
        self.assertNotIn(SOURCE, output.getvalue())
        self.assertEqual(self.reports, [dict(request_id=self.data['request_id'], outcome='approved', reference=REFERENCE)])
        self.assertNotIn(SOURCE.encode(), self.path.read_bytes())

    def test_legacy_backend_gets_only_rrn(self):
        self.bank.invoke.side_effect = lambda *args: dict(self.worker(*args), universal_id=SOURCE)
        service = self.bridge()
        self.preview(service)
        self.assertEqual(service.request('start', self.data)['state'], 'fulfilled')
        self.assertNotIn('universal_id', self.reports[0])

    def test_mismatched_refund_id_does_not_change_approval(self):
        self.quote['supports_refund_reference'] = True
        self.bank.invoke.side_effect = lambda *args: dict(self.worker(*args), universal_id=SOURCE.replace('000123', '111123'))
        service = self.bridge()
        self.preview(service)
        self.assertEqual(service.request('start', self.data)['state'], 'fulfilled')
        self.assertNotIn('universal_id', self.reports[0])

    def test_wallet_receipt_phone_only_after_preview_requires_confirmation_before_debit(self):
        service = self.bridge()
        data = dict(self.data, receipt_phone='+79000000000')
        self.preview(service)
        self.assertEqual(service.request('start', dict(data, receipt_phone='123'))['state'], 'unavailable')
        self.assertEqual(service.request('start', dict(data, amount=1501))['state'], 'unavailable')
        self.assertEqual(service.request('start', data)['state'], 'unavailable')
        self.bank.invoke.assert_not_called()
        self.quote['receipt_phone_saved'] = True
        self.preview(service)
        for _ in range(2):
            reply = service.request('start', data)
            self.assertEqual(reply['state'], 'fulfilled')
            self.assertNotIn(data['receipt_phone'], str(reply))
        self.bank.invoke.assert_called_once()
        self.assertNotIn(data['receipt_phone'].encode(), self.path.read_bytes())
        self.assertNotIn(data['receipt_phone'], str(self.reports))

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

    def test_rental_single_zero_retries_report_only_after_lost_response(self):
        def purchase(action, minor, upos_id):
            self.assertEqual((action, minor), ('purchase', 860000))
            answer = sber.Answer13(operation=1, amount=minor, currency=643, request_id=upos_id,
                                   rcode=b'0', rrn=REFERENCE.encode())
            outcome, reference = sber.decision(0, answer, minor)
            return dict(stage='completed', outcome=outcome, reference=reference, minor=minor, upos_id=upos_id)

        self.bank.invoke.side_effect = purchase
        self.quote.update(amount=8600, delivery=[dict(title='Прокат', code='rent_order:RNT-'+'A'*20)])
        data = dict(mode='acquiring', kind='rent', request_id=str(uuid4()), amount=8600,
                    provider=None, pickup_date='2026-12-27', duration_minutes=120, name='Тест', phone='+79000000000',
                    selection=[dict(kind='kit', id=3, quantity=2)])
        self.failure = True
        self.assertEqual(self.bridge().request('start', data)['state'], 'unavailable')
        self.failure = False
        service = self.bridge()
        self.assertEqual(service.request('status', {'request_id': data['request_id']})['state'], 'fulfilled')
        self.assertEqual(service.request('start', data)['delivery'], self.quote['delivery'])
        self.bank.invoke.assert_called_once()
        self.assertEqual(self.reports, [dict(request_id=data['request_id'], outcome='approved',
                                             reference=REFERENCE)] * 2)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT outcome,reference,reported FROM operations').fetchall(),
                             [('approved', REFERENCE, 1)])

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
                self.bank.invoke.side_effect = lambda action, minor, upos_id: dict(
                    stage='completed', minor=minor, upos_id=upos_id, outcome=outcome,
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
        self.assertEqual(restarted.request('start', self.data)['state'], 'payment_pending')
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
        self.assertEqual(service.request('start', self.data)['state'], 'payment_pending')
        self.bank.invoke.assert_not_called()
