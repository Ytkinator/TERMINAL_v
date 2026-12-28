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
SHORT_LINK = SERVER.BACKEND_API_BASE_URL + '/api/s/TestOnlyNoRealOrder_01'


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

    def rental(self):
        self.start = dict(self.request, amount=1600, kind='rent', mode='qr', provider='tinkoff',
                          pickup_date='2026-12-29', duration_minutes=60, selection=[dict(kind='kit', id=7, quantity=1)])
        self.pickup = 'rent_order:RNT-'+'TEST'*5
        self.response.update(delivery=[dict(code=self.pickup, title='Прокат № 123', receipt_url='untrusted')],
                             purchase_print=True, purchase=dict(kind='rent', paid_at='27.12.2026 10:25',
                                                               terminal_id=1, receipt_url=LINK, pending=True))
        self.ready()

    def test_rental_claims_one_sheet_and_never_reprints_either_qr(self):
        self.rental()
        self.assertEqual(self.service.request('print', self.request),
                         dict(print_state='queued', sent=1, receipt_pending=True))
        self.assertEqual(self.queue.send.call_args.args[1], [
            dict(code=self.pickup, title='', paid_at='27.12.2026 10:25', terminal_id=1, receipt_url=LINK)])
        self.assertEqual(self.service.request('print', self.request), dict(print_state='queued', sent=1))
        self.queue.send.assert_called_once()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT sent,total FROM guest_print').fetchone(), (1, 1))
        for value in (self.pickup, LINK):
            self.assertNotIn(value.encode(), self.path.read_bytes())

    def test_short_receipt_link_stays_private_and_only_replaces_the_receipt_qr(self):
        self.rental()
        self.response['purchase']['receipt_short_url'] = SHORT_LINK
        self.assertNotIn('purchase', self.service.request('status', self.request))
        for _ in range(2):
            self.assertEqual(self.service.request('print', self.request)['sent'], 1)
        self.queue.send.assert_called_once()
        self.assertEqual(self.queue.send.call_args.args[1], [
            dict(code=self.pickup, title='', paid_at='27.12.2026 10:25', terminal_id=1, receipt_url=SHORT_LINK)])
        self.assertNotIn(SHORT_LINK.encode(), self.path.read_bytes())

    def test_invalid_short_link_falls_back_to_signed_link_only(self):
        self.rental()
        info = self.response['purchase']
        for alias in (None, 42, SHORT_LINK[:-1], SHORT_LINK + '?next=bad', SHORT_LINK + '/view',
                      SHORT_LINK.replace('vg-admin.eskimos.ski', 'example.invalid')):
            info['receipt_short_url'] = alias
            self.assertEqual(vg_print.purchase_page(self.printer.job, self.response)['receipt_url'], LINK)
        info.update(receipt_url='https://example.invalid/', receipt_short_url=SHORT_LINK)
        self.assertIsNone(vg_print.purchase_page(self.printer.job, self.response))

    def test_sber_rental_submits_one_gdi_document_for_two_print_requests(self):
        try:
            import qrcode
            from PIL import ImageWin
        except ImportError:
            self.skipTest('Install requirements-vg-print.txt for GDI tests')
        bank = Mock(processor='sber', requires_scan=True)
        bank.check.return_value = {'stage': 'ready'}
        bank.debit.return_value = ('approved', '000123456789', None, None)
        queue = vg_print.WindowsQueue('test')
        self.printer.queue = queue
        service = Checkout(SERVER, bank, self.path.parent/'bank.sqlite3', 'k'*32, self.printer)
        start = dict(self.request, amount=1600, kind='rent', mode='acquiring', provider=None,
                     pickup_date='2026-12-29', duration_minutes=60, selection=[dict(kind='kit', id=7, quantity=1)],
                     name='Тест', phone='+79000000000')
        self.quote.update(mode='acquiring', provider=None, pinpad_verified=True)
        self.response = dict(self.quote, state='fulfilled', purchase_print=True,
                             delivery=[dict(title='Выдача проката', code='rent_order:RNT-'+'TEST'*5)],
                             purchase=dict(kind='rent', paid_at='27.12.2026 10:25', terminal_id=1,
                                           receipt_url=LINK, receipt_short_url=SHORT_LINK, pending=True))
        dc = Mock()
        render = vg_print.render_purchase
        fonts = LayoutTests.fonts()
        with patch.object(queue, 'device') as device, patch.object(ImageWin, 'Dib') as dib, \
                patch('vg_print.sample_page', return_value=Mock(height=800)), \
                patch('vg_print.render_purchase', side_effect=lambda *a, **kw: render(*a, fonts=fonts, **kw)):
            device.return_value.__enter__.return_value = (dc, 576, 970)
            result = service.request('start', start)
            self.assertTrue(result['print_available'])
            self.assertNotIn('purchase', result)
            for _ in range(2):
                result = service.request('print', self.request)
                self.assertEqual((result['print_state'], result['sent']), ('queued', 1))
            bank.debit.assert_called_once()
            dc.StartDoc.assert_called_once()
            dc.EndDoc.assert_called_once()
            dib.return_value.draw.assert_called_once()
            self.assertEqual(dib.call_args.args[0].size, (576, 670))

    def test_invalid_rental_link_preserves_pickup_without_trusting_delivery_url(self):
        self.rental()
        self.response['purchase']['receipt_url'] = 'https://example.invalid/'
        for _ in range(2):
            self.assertEqual(self.service.request('print', self.request), dict(print_state='check', sent=1))
        self.assertEqual(self.queue.send.call_args.args[1], [dict(code=self.pickup, title='')])
        self.queue.send.assert_called_once()

    def test_short_driver_page_preserves_pickup_and_remembers_incomplete_print(self):
        self.rental()
        queue = vg_print.WindowsQueue('test')
        self.printer.queue = queue
        with patch.object(queue, 'device') as device, patch.object(queue, 'submit') as submit, \
                patch('vg_print.render_purchase', side_effect=ValueError()), patch('vg_print.render_page') as pickup:
            device.return_value.__enter__.return_value = (None, 576, 800)
            pickup.return_value.height = 727
            for _ in range(2):
                self.assertEqual(self.service.request('print', self.request), dict(print_state='check', sent=1))
            submit.assert_called_once_with(None, pickup.return_value)
            self.assertEqual(pickup.call_args.args[3]['code'], self.pickup)

    def test_skipass_uses_local_number_and_print_only_sale_details(self):
        card = '0002080A01234567'
        self.start = dict(self.request, amount=1600, kind='skipass', mode='qr', provider='tinkoff',
                          card_number=card, tariff_id=48)
        self.response = dict(self.quote, state='fulfilled', purchase_print=True,
                             purchase=dict(kind='skipass', paid_at='27.12.2026 10:25', terminal_id=4,
                                           tariff_name='  Дневной  \n  6 часов ', card_number='FFFFFFFF',
                                           receipt_url=LINK, pending=True))
        self.ready()
        self.assertNotIn('purchase', self.service.request('status', self.request))
        self.assertEqual(self.service.request('print', dict(self.request, card_number='FFFFFFFF')),
                         dict(print_state='unavailable'))
        self.assertEqual(self.service.request('print', self.request),
                         dict(print_state='queued', sent=1, receipt_pending=True))
        self.assertEqual(self.queue.send.call_args.args[1], [
            dict(card_number=card, paid_at='27.12.2026 10:25', terminal_id=4,
                 tariff_name='Дневной 6 часов', receipt_url=LINK)])
        self.assertNotIn('card_number', self.printer.job)
        self.assertNotIn(card.encode(), self.path.read_bytes())
        self.service.request('print', self.request)
        self.queue.send.assert_called_once()

    def test_local_topup_requires_approved_matching_debit_and_never_charges_again(self):
        bank = Mock(processor='sber', requires_scan=False)
        bank.debit.return_value = ('approved', '000123456789', None, None)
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
        self.assertEqual(self.queue.send.call_args.args[1][0]['card_number'], '000AB123')

    def test_pinpad_topups_wait_for_ertel_and_send_one_purchase_to_windows(self):
        try:
            import qrcode
            from PIL import ImageDraw
        except ImportError:
            self.skipTest('Install requirements-vg-print.txt for render tests')
        render_purchase = vg_print.render_purchase
        fonts = LayoutTests.fonts()
        for kind in ('wallet', 'skipass'):
            with self.subTest(kind=kind):
                request = {'request_id': str(uuid4())}
                bank = Mock(processor='sber', requires_scan=True)
                bank.check.return_value = {'stage': 'ready'}
                bank.debit.return_value = ('approved', '000123456789', None, None)
                queue = vg_print.WindowsQueue('test')
                printer = vg_print.GuestPrinter(queue, self.path)
                service = Checkout(SERVER, bank, self.path.parent/'bank.sqlite3', 'k'*32, printer)
                start = dict(request, amount=1600, kind=kind, mode='acquiring', provider=None, card_number='E000123456789ABC')
                if kind == 'skipass':
                    start['tariff_id'] = 48
                self.quote.update(mode='acquiring', provider=None, pinpad_verified=True, receipt_phone_saved=True,
                                  reference=123 if kind == 'wallet' else 124)
                self.response = dict(state='unchanged')
                preview = dict(start, scan_id=service.remember(start['card_number']))
                self.assertEqual(service.request('preview', preview), {'state': 'unchanged'})
                self.response = dict(self.quote, state='processing')
                with patch.object(queue, 'device') as device, patch.object(queue, 'submit') as submit, \
                        patch('vg_print.sample_page', return_value=Mock(height=800)), \
                        patch('vg_print.render_purchase', side_effect=lambda *a, **kw: render_purchase(*a, fonts=fonts, **kw)) as render:
                    device.return_value.__enter__.return_value = (None, 576, 970)
                    self.assertEqual(service.request('start', dict(start, receipt_phone='+79000000000'))['state'], 'processing')
                    self.assertEqual(service.request('status', request)['state'], 'processing')
                    self.assertEqual(service.request('print', request)['print_state'], 'unavailable')
                    submit.assert_not_called()
                    self.response.update(state='fulfilled', purchase_print=True,
                                         purchase=dict(kind=kind, paid_at='27.12.2026 10:25', terminal_id=2,
                                                       receipt_url=LINK, receipt_short_url=SHORT_LINK, pending=True))
                    self.assertTrue(service.request('status', request)['print_available'])
                    self.assertEqual(service.request('print', request), dict(print_state='queued', sent=1, receipt_pending=True))
                    self.assertEqual(service.request('print', request)['sent'], 1)
                    bank.debit.assert_called_once()
                    submit.assert_called_once()
                    self.assertLessEqual(submit.call_args.args[1].height, 970)
                    self.assertEqual(render.call_args.args[1]['receipt_url'], SHORT_LINK)
                    self.assertEqual(render.call_args.args[1]['card_number'], start['card_number'])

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
        for kind in ('wallet', 'skipass'):
            data = dict(self.request, amount=100, kind=kind, mode='acquiring', provider=None, card_number='000AB123')
            if kind == 'skipass':
                data['tariff_id'] = 48
            self.assertEqual(service.request('start', data)['state'], 'printer_unavailable')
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

    def test_skipass_fields_fit_and_long_service_wraps_above_receipt_code(self):
        try:
            import qrcode
            from PIL import ImageDraw
        except ImportError:
            self.skipTest('Install requirements-vg-print.txt for render tests')
        labels = []
        draw_text = ImageDraw.ImageDraw.text

        def record_text(draw, xy, text, fill=None, font=None, anchor=None, *args, **kwargs):
            left, _, right, _ = draw.textbbox(xy, text, font=font, anchor=anchor)
            self.assertTrue(0 <= left < right <= width, text)
            labels.append(text)
            return draw_text(draw, xy, text, fill, font, anchor, *args, **kwargs)

        job = dict(kind='skipass', reference=12345678, count=0, amount=1200)
        info = dict(receipt_url=LINK, paid_at='27.12.2026 10:25', terminal_id=1,
                    card_number='00'+'F'*18, tariff_name='Дневной '+('А'*42)+' по будням')
        for width in (360, 384, 576, 960):
            labels.clear()
            with patch.object(ImageDraw.ImageDraw, 'text', record_text):
                image = vg_print.render_purchase(job, info, width, self.fonts(), max_height=970 if width == 576 else None)
            if width == 576:
                self.assertLessEqual(image.height, 970)
            for text in ('Терминал № 01', 'Заказ № 12345678', info['paid_at'], info['card_number'], '1 200 руб.', 'ЧЕК'):
                self.assertIn(text, labels)
            lines = labels[labels.index('Услуга')+1:labels.index('Оплачено')]
            self.assertEqual(''.join(lines).replace(' ', ''), info['tariff_name'].replace(' ', ''))
            self.assertNotIn(LINK, labels)

    def test_short_receipt_fits_one_compact_rental_page_at_roll_widths(self):
        try:
            import qrcode
            from PIL import Image
        except ImportError:
            self.skipTest('Install requirements-vg-print.txt for render tests')
        job = dict(kind='rent', reference=12345678, day='2026-12-29', count=1, amount=600)
        page = dict(receipt_url=SHORT_LINK, paid_at='28.12.2026 12:00', terminal_id=1,
                    code='rent_order:RNT-'+'TEST'*5)
        for width in (360, 384, 512, 576, 640, 960):
            with self.subTest(width=width):
                image = vg_print.render_purchase(job, page, width, self.fonts())
                self.assertLessEqual(image.height, round(690 * width / 576))
                if width == 576:
                    self.assertEqual(image.height, 412 + 205 + 53)
                try:
                    import zxingcpp
                except ImportError:
                    continue
                for orientation in (image, image.rotate(180)):
                    codes = zxingcpp.read_barcodes(orientation.convert('L'))
                    self.assertCountEqual([c.text for c in codes], [page['code'], SHORT_LINK])

    def test_combined_rental_on_one_driver_page(self):
        try:
            import qrcode
            from PIL import ImageDraw
        except ImportError:
            self.skipTest('Install requirements-vg-print.txt for render tests')
        job = dict(kind='rent', reference=12345678, day='2026-12-29', count=1, amount=1800)
        page = dict(receipt_url=LINK, paid_at='27.12.2026 10:25', terminal_id=1,
                    code='rent_order:RNT-'+'TEST'*5, title='Прокат № 12345678')
        queue = vg_print.WindowsQueue('test')
        accepted = Mock()
        labels = []
        draw_text = ImageDraw.ImageDraw.text

        def record_text(draw, xy, text, *args, **kwargs):
            labels.append(text)
            return draw_text(draw, xy, text, *args, **kwargs)

        render = vg_print.render_purchase
        with patch.object(queue, 'device') as device, patch.object(queue, 'submit') as submit, \
                patch.object(ImageDraw.ImageDraw, 'text', record_text), \
                patch('vg_print.purchase_qr', wraps=vg_print.purchase_qr) as qr, \
                patch('vg_print.render_purchase', side_effect=lambda *a, **kw: render(*a, fonts=self.fonts(), **kw)):
            device.return_value.__enter__.return_value = (None, 576, 970)
            queue.send(job, [page], accepted)
            submit.assert_called_once()
            self.assertLessEqual(submit.call_args.args[1].height, 970)
            accepted.assert_called_once_with(missing_receipt=False)
            self.assertEqual([call.args[0] for call in qr.call_args_list], [page['code'], LINK])
        for label in ('Терминал № 01', 'Выдача проката', '29.12.2026', '1 800 руб.', 'ЧЕК'):
            self.assertIn(label, labels)
        self.assertIn(page['paid_at'], ' '.join(labels))
        self.assertEqual(labels[labels.index('ЧЕК')+1:], ['Сканируйте, чтобы открыть чек'])
        self.assertNotRegex(' '.join(labels), 'RNT-|TEST|12345678|Заказ|https:')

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
