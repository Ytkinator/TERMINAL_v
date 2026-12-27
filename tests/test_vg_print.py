import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

os.environ['TERMINAL_SKIP_ENV'] = '1'
import vg_print
from vg_payment import Checkout

SERVER = SimpleNamespace(TERMINAL_CODE='test-key', BACKEND_API_BASE_URL='https://vg-admin.eskimos.ski')


LINK = SERVER.BACKEND_API_BASE_URL + '/api/v1/public/receipts/' + 'a'*720 + '/view?signature=' + 'b'*64


class PrintTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / 'print.sqlite3'
        self.request = {'request_id': str(uuid4())}
        self.start = dict(self.request, mode='qr', provider='tinkoff', kind='tickets', amount=1600,
                          visit_date='2026-12-29', tickets=[dict(tariff_id=1, quantity=2, unit_price=800,
                                                               requires_visit_date=True, validity_days=0)])
        self.quote = dict(state='ready', mode='qr', provider='tinkoff', amount=1600, reference=123, remaining=179,
                          url=SERVER.BACKEND_API_BASE_URL+'/api/v1/terminal-checkout#123.'+'a'*64)
        self.pages = [dict(title='Проезд', code=c*16) for c in ('A', 'B')]
        self.response = dict(self.quote, delivery=self.pages, state='fulfilled')
        self.jobs = []
        self.queue = Mock()
        self.queue.send.side_effect = self.spool
        self.printer = vg_print.GuestPrinter(self.queue, self.path)
        self.service = Checkout(SERVER, printer=self.printer)
        self.post = Mock(side_effect=lambda url, *args: dict(self.quote if url.endswith('/start') else self.response))
        post = patch('vg_sync.post', self.post)
        post.start()
        self.addCleanup(post.stop)

    def spool(self, job, pages, accepted):
        for page in pages:
            with closing(sqlite3.connect(self.path)) as db:
                self.assertEqual(db.execute('SELECT sent FROM guest_print').fetchone()[0], len(self.jobs))
            self.jobs.append(page.get('code') or page['receipt_url'])
            accepted()

    def ready(self):
        self.assertEqual(self.service.request('start', self.start)['state'], 'ready')
        self.assertEqual(self.service.request('print', self.request), {'print_state': 'unavailable'})
        response = self.service.request('status', self.request)
        self.assertNotIn('delivery', response)
        self.assertTrue(response['print_available'])

    def test_one_private_summary_after_all_tickets_even_before_fiscalization(self):
        self.response.update(purchase_print=True, purchase=dict(kind='tickets', paid_at='27.12.2026 10:25',
                                                               receipt_url=LINK, pending=True))
        self.ready()
        self.assertNotIn('purchase', self.service.request('status', self.request))
        result = self.service.request('print', self.request)
        self.assertEqual(result, dict(print_state='queued', sent=3, receipt_pending=True))
        self.service.request('print', self.request)
        self.assertEqual(self.jobs, ['A'*16, 'B'*16, LINK])
        self.assertNotIn(LINK.encode(), self.path.read_bytes())
        self.queue.send.assert_called_once()

    def test_wrong_receipt_host_does_not_replace_or_block_tickets(self):
        self.response.update(purchase_print=True, purchase=dict(kind='tickets', paid_at='27.12.2026 10:25',
                             receipt_url=LINK.replace('vg-admin.eskimos.ski', 'example.invalid')))
        self.ready()
        self.assertEqual(self.service.request('print', self.request)['print_state'], 'check')
        self.assertEqual(self.jobs, ['A'*16, 'B'*16])

    def test_local_topup_requires_approved_matching_debit_and_never_charges_again(self):
        bank = Mock(processor='sber', requires_scan=False)
        bank.debit.return_value = ('approved', '000123456789', None)
        service = Checkout(SERVER, bank, self.path.parent/'bank.sqlite3', 'k'*32, self.printer)
        start = dict(self.request, amount=1600, kind='wallet', mode='acquiring', provider=None, card_number='000AB123')
        self.quote.update(mode='acquiring', provider=None, pinpad_verified=True)
        self.response = dict(self.quote, state='fulfilled', purchase_print=True,
                             purchase=dict(kind='wallet', paid_at='27.12.2026 10:25', receipt_url=LINK, pending=False))
        result = service.request('start', start)
        self.assertTrue(result['print_available'])
        self.assertNotIn('purchase', result)
        self.assertEqual(service.request('print', dict(self.request, receipt_url=LINK))['print_state'], 'unavailable')
        with patch.dict(self.response['purchase'], kind='rent'):
            self.assertEqual(service.request('print', self.request)['print_state'], 'unavailable')
        self.assertEqual(service.request('print', self.request), dict(print_state='queued', sent=1, receipt_pending=False))
        service.request('print', self.request)
        bank.debit.assert_called_once()
        self.assertEqual(self.jobs, [LINK])

    def test_only_local_fulfilled_order_can_print_no_payload_from_browser(self):
        self.ready()
        for request in (dict(self.request, delivery=self.pages), dict(self.request, pdf='fake'), dict(request_id=str(uuid4()))):
            self.assertEqual(self.service.request('print', request)['print_state'], 'unavailable')
        self.assertNotIn('delivery', self.service.request('status', dict(self.request, print_delivery=True)))
        self.assertEqual(self.jobs, [])
        self.assertEqual(self.service.request('print', self.request), {'print_state': 'queued', 'sent': 2})
        self.assertEqual(self.post.call_args.args[1], dict(self.request, print_delivery=True))
        self.assertEqual(self.jobs, ['A'*16, 'B'*16])
        self.assertNotIn(b'A'*16, self.path.read_bytes())

    def test_concurrent_clicks_and_restart_never_replay_gdi(self):
        self.ready()
        other = Checkout(SERVER, printer=vg_print.GuestPrinter(self.queue, self.path))
        other.request('start', self.start)
        other.request('status', self.request)
        calls = [threading.Thread(target=service.request, args=('print', self.request))
                 for service in (self.service, other, self.service)]
        for thread in calls:
            thread.start()
        for thread in calls:
            thread.join()
        self.assertEqual(self.jobs, ['A'*16, 'B'*16])
        self.queue.send.assert_called_once()
        self.assertEqual(other.request('print', self.request)['print_state'], 'queued')
        restarted = Checkout(SERVER, printer=vg_print.GuestPrinter(self.queue, self.path))
        self.assertNotIn('print_available', restarted.request('status', self.request))
        self.assertEqual(restarted.request('print', self.request)['print_state'], 'unavailable')

    def test_out_of_paper_after_first_ticket_is_not_a_retry(self):
        self.ready()
        def partial(job, pages, accepted):
            self.spool(job, pages[:1], accepted)
            raise OSError()
        self.queue.send.side_effect = partial
        self.assertEqual(self.service.request('print', self.request)['print_state'], 'check')
        self.assertEqual(self.service.request('print', self.request), {'print_state': 'check', 'sent': 1})
        self.assertEqual(self.jobs, ['A'*16])
        self.queue.send.assert_called_once()

    def test_expiry_unconfirmed_mismatch_duplicate_partial_and_injection_do_not_print(self):
        self.ready()
        for changes in (dict(amount=1), dict(reference=10), dict(state='processing'), dict(provider='yookassa'),
                        dict(delivery=self.pages[:1]), dict(delivery=self.pages[:1]*2),
                        dict(delivery=[self.pages[0], dict(title='x', code='https://example.test/')])):
            with patch.dict(self.response, changes):
                self.assertNotEqual(self.service.request('print', self.request)['print_state'], 'queued')
        with patch('vg_print.time.monotonic', return_value=self.printer.job['expires']+1):
            self.assertEqual(self.service.request('print', self.request)['print_state'], 'unavailable')
        self.queue.send.assert_not_called()

    def test_printer_failure_stops_sber_before_reservation_and_bank(self):
        bank = Mock(processor='sber')
        service = Checkout(SERVER, bank, self.path.parent/'bank.sqlite3', 'k'*32, self.printer)
        self.queue.check.side_effect = OSError()
        self.assertEqual(service.request('start', dict(self.start, mode='acquiring', provider=None))['state'],
                         'printer_unavailable')
        self.post.assert_not_called()
        bank.check.assert_not_called()
        bank.debit.assert_not_called()


class LayoutTests(unittest.TestCase):
    @staticmethod
    def fonts():
        if sys.platform == 'win32':
            return None
        for path, regular, bold in [('/System/Library/Fonts/Supplemental', 'Arial.ttf', 'Arial Bold.ttf'),
                                    ('/usr/share/fonts/truetype/dejavu', 'DejaVuSans.ttf', 'DejaVuSans-Bold.ttf')]:
            if (Path(path)/regular).exists():
                return Path(path)/regular, Path(path)/bold
        raise unittest.SkipTest('Cyrillic font required for layout tests')

    def test_summary_is_readable_at_roll_widths_and_omits_rental_reference(self):
        try:
            import qrcode
            from PIL import ImageDraw
        except ImportError:
            self.skipTest('Install requirements-vg-print.txt for render tests')
        info = dict(receipt_url=LINK, paid_at='27.12.2026 10:25')
        job = dict(kind='rent', reference=12345678, count=1, amount=1600)
        for width in (360, 384, 576, 960):
            image = vg_print.render_purchase(job, info, width, self.fonts())
            self.assertEqual(image.width, width)
            self.assertEqual(image.tobytes(), vg_print.render_purchase(dict(job, reference=1), info, width, self.fonts()).tobytes())
            self.assertNotEqual(image.tobytes(), vg_print.render_purchase(job, dict(info, receipt_url=LINK[:-1]+'1'), width, self.fonts()).tobytes())

    def test_rental_has_no_printed_number_but_preserves_the_pickup_qr(self):
        try:
            import qrcode
            from PIL import ImageDraw
        except ImportError:
            self.skipTest('Install requirements-vg-print.txt for render tests')
        labels = []
        draw_text = ImageDraw.ImageDraw.text
        def record_text(draw, xy, text, *args, **kwargs):
            labels.append(text)
            return draw_text(draw, xy, text, *args, **kwargs)
        def render(number, code):
            return vg_print.render_page('rent', number, '2026-12-29', dict(title=f'Прокат № {number}', code=code),
                                        1, 1, 576, self.fonts()).tobytes()
        code = 'rent_order:RNT-'+'TEST'*5
        with patch.object(ImageDraw.ImageDraw, 'text', record_text):
            image = render(123456, code)
            self.assertEqual(image, render(654321, code))
            self.assertNotEqual(image, render(123456, 'rent_order:RNT-'+'DEMO'*5))
        self.assertIn('29.12.2026', labels)
        self.assertNotRegex(' '.join(labels), '№|RNT-|TEST|DEMO|123456|654321|Заказ')

    def test_offline_paperout_paused_and_file_queues_block_submission(self):
        driver = Mock()
        ui = Mock()
        with patch.dict(sys.modules, win32print=driver, win32ui=ui), patch('vg_print.sys.platform', 'win32'):
            for status, port in [(128, 'USB'), (16, 'USB'), (1, 'USB'), (0, 'FILE:'), (0, 'PORTPROMPT:')]:
                driver.GetPrinter.return_value = dict(Status=status, Attributes=0, pPortName=port)
                with self.assertRaises(OSError):
                    vg_print.WindowsQueue('test').check()
            ui.CreateDC.assert_not_called()
            self.assertEqual(driver.ClosePrinter.call_count, 5)

    def test_diagnostic_never_starts_job_until_explicit_test_print(self):
        queue = vg_print.WindowsQueue('test')
        dc = Mock()
        with patch.object(queue, 'device') as device, patch('vg_print.sample_page', return_value=Mock(height=800)), \
                patch.object(queue, 'submit') as submit:
            device.return_value.__enter__.return_value = (dc, 576, 1000)
            queue.check()
            submit.assert_not_called()
            queue.check(test=True)
            submit.assert_called_once()

    def test_ticket_prints_before_an_oversized_purchase_summary(self):
        queue = vg_print.WindowsQueue('test')
        ticket = Mock(height=650)
        accepted = Mock()
        job = dict(kind='tickets', reference=123, day='2026-12-29', count=1)
        with patch.object(queue, 'device') as device, patch('vg_print.render_page', return_value=ticket), \
                patch('vg_print.render_purchase', return_value=Mock(height=850)), patch.object(queue, 'submit') as submit:
            dc = Mock()
            device.return_value.__enter__.return_value = (dc, 576, 800)
            with self.assertRaises(OSError):
                queue.send(job, [{}, {'receipt_url': LINK}], accepted)
            submit.assert_called_once_with(dc, ticket)
            accepted.assert_called_once()

    def test_driver_submits_one_job_per_page_and_stops_on_error(self):
        try:
            from PIL import ImageWin
        except ImportError:
            self.skipTest('Install requirements-vg-print.txt for GDI tests')
        queue = vg_print.WindowsQueue('test')
        dc = Mock()
        dc.EndPage.side_effect = [None, OSError()]
        accepted = Mock()
        image = Mock(height=800, width=576)
        job = dict(kind='tickets', reference=123, day='2026-12-29', count=3)
        with patch.object(queue, 'device') as device, patch('vg_print.render_page', return_value=image), \
                patch.object(ImageWin, 'Dib') as dib:
            device.return_value.__enter__.return_value = (dc, 576, 1000)
            with self.assertRaises(OSError):
                queue.send(job, [{}, {}, {}], accepted)
            self.assertEqual(dc.StartDoc.call_count, 2)
            self.assertEqual(dib.return_value.draw.call_count, 2)
            dc.EndDoc.assert_called_once()
            dc.AbortDoc.assert_called_once()
            accepted.assert_called_once()
