"""VG guest documents. The local service owns the payload and the Windows queue."""
from contextlib import closing, contextmanager
from datetime import date
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time

from vg_diagnostics import failure


PURCHASE_TITLES = {'tickets': 'Канатная дорога', 'rent': 'Прокат оборудования',
                   'wallet': 'Пополнение локеров', 'skipass': 'Пополнение скипасса'}
RECEIPT_URL = re.compile(r'https://vg-admin\.eskimos\.ski/api/v1/public/receipts/[a-zA-Z0-9_-]{32,1400}/view\?signature=[a-f0-9]{64}')


def purchase_page(job, result):
    """Only the authenticated CRM print response can supply the private link."""
    info = result.get('purchase')
    if (not isinstance(info, dict) or info.get('kind') != job['kind']
            or not isinstance(info.get('receipt_url'), str) or not RECEIPT_URL.fullmatch(info['receipt_url'])
            or not isinstance(info.get('paid_at'), str)
            or not re.fullmatch(r'[0-9]{2}\.[0-9]{2}\.[0-9]{4} [0-9]{2}:[0-9]{2}', info['paid_at'])):
        return None
    return {'receipt_url': info['receipt_url'], 'paid_at': info['paid_at']}


def render_purchase(job, page, width=576, fonts=None):
    """One summary per paid basket. This link is neither a gate code nor a fiscal QR."""
    from PIL import Image, ImageDraw, ImageFont
    import qrcode

    if fonts is None:
        home = Path(os.environ['WINDIR']) / 'Fonts'
        fonts = (home / 'arial.ttf', home / 'arialbd.ttf')
    px = lambda n: round(n * width / 576)
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=4)
    qr.add_data(page['receipt_url'], optimize=0)
    qr.make(fit=True)
    qr.box_size = width // (qr.modules_count + 8)
    if qr.box_size < 3:
        raise ValueError('Receipt link too dense for this printer')
    code = qr.make_image().get_image().convert('L')
    image = Image.new('L', (width, px(390) + code.height), 255)
    draw = ImageDraw.Draw(image)

    def label(y, text, size, bold=False):
        font = ImageFont.truetype(str(fonts[int(bold)]), px(size))
        draw.text((width//2, px(y)), text, font=font, anchor='mm', fill=0)

    label(42, 'ДАННЫЕ ПОКУПКИ', 33, True)
    reference = '' if job['kind'] == 'rent' else '   ·   Заказ № ' + str(job['reference'])
    label(89, page['paid_at'] + reference, 23)
    draw.line((px(25), px(124), width-px(25), px(124)), fill=0, width=px(2))
    title = PURCHASE_TITLES[job['kind']]
    if job['kind'] == 'tickets':
        title += ' · ' + str(job['count']) + ' шт.'
    label(161, title, 30, True)
    label(218, 'Оплачено  ' + format(job['amount'], ',').replace(',', ' ') + ' руб.', 36, True)
    label(277, 'Открыть кассовый чек', 29, True)
    image.paste(code, ((width-code.width)//2, px(306)))
    draw.text((width//2, image.height-px(43)), 'Сохраните QR-код до получения чека',
              font=ImageFont.truetype(str(fonts[0]), px(24)), anchor='mm', fill=0)
    return image.point(lambda value: 255 if value >= 154 else 0, mode='1')


def valid_pages(kind, count, pages):
    if kind not in ('tickets', 'rent') or not isinstance(pages, list) or not 1 <= count <= 50 or len(pages) != count:
        return False
    pattern = r'[A-Z0-9]{16}' if kind == 'tickets' else r'rent_order:RNT-[A-Z0-9]{20}'
    return ((kind != 'rent' or count == 1) and
            all(isinstance(p, dict) and isinstance(p.get('title'), str) and isinstance(p.get('code'), str)
                and re.fullmatch(pattern, p['code']) for p in pages) and len({p['code'] for p in pages}) == count)


def render_page(kind, order, day, page, index, count, width=576, fonts=None, sample=False):
    """Render at the printer's dot pitch. No raster resizing or intermediate PDF."""
    from PIL import Image, ImageDraw, ImageFont
    import qrcode

    if fonts is None:
        home = Path(os.environ['WINDIR']) / 'Fonts'
        fonts = (home / 'arial.ttf', home / 'arialbd.ttf')
    scale = width / 576
    px = lambda n: round(n * scale)
    pad = px(25)
    center = width // 2
    image = Image.new('L', (width, px(1000)), 255)
    draw = ImageDraw.Draw(image)

    def font(size, bold=True):
        return ImageFont.truetype(str(fonts[int(bold)]), px(size))

    def label(x, y, text, size, anchor='mm', bold=True, ink=0):
        draw.text((x, px(y)), text, font=font(size, bold), anchor=anchor, fill=ink)

    def line(y):
        draw.line((pad, px(y), width-pad, px(y)), fill=0, width=max(1, px(2)))

    rent = kind == 'rent'
    # Rental titles from CRM contain the order number. Only the machine-readable QR
    # may carry the pickup credential. No human-readable rental or checkout ID.
    title = '' if rent else ' '.join(page['title'][:160].split()) or 'Билет'
    draw.rounded_rectangle((pad, px(22), pad+px(65), px(76)), radius=px(9), fill=0)
    label(pad+px(32), 49, 'ВГ', 29, ink=255)
    label(pad+px(80), 49, 'ВОРОБЬЁВЫ ГОРЫ', 24, 'lm')
    if sample or not rent:
        label(width-pad, 49, 'ТЕСТ' if sample else f'{index} / {count}', 25, 'rm')
    line(98)
    label(center, 143, 'Выдача проката' if rent else 'Канатная дорога', 41)
    # Wrap even a long unbroken tariff name. Never let text overlap the QR quiet zone.
    face = font(27)
    y = 176 if rent else 198
    for i in range(3):
        if not title:
            break
        n = len(title)
        while n > 1 and draw.textlength(title[:n], font=face) > width-2*pad:
            n -= 1
        if n < len(title):
            n = title.rfind(' ', 0, n+1) if ' ' in title[:n+1] else n
        text = title[:n].strip()
        title = title[n:].strip()
        if i == 2 and title:
            while text and draw.textlength(text+'…', font=face) > width-2*pad:
                text = text[:-1]
            text += '…'
        label(center, y, text, 27)
        y += 34
    y += 17
    line(y)
    label(pad, y+36, 'Дата получения' if rent else 'Дата поездки', 24, 'lm', False)
    label(width-pad, y+36, date.fromisoformat(day).strftime('%d.%m.%Y'), 26, 'rm')
    if not rent:
        label(pad, y+77, 'Заказ киоска', 24, 'lm', False)
        label(width-pad, y+77, '№ '+str(order), 26, 'rm')
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=4)
    qr.add_data(page['code'], optimize=0)
    qr.make(fit=True)
    qr.box_size = max(4, px(296) // qr.modules_count)
    code = qr.make_image().get_image().convert('L')
    top = px(y+(69 if rent else 107))
    image.paste(code, ((width-code.width)//2, top))
    y = round((top+code.height)/scale)+9
    if rent:
        y -= 36
    else:
        label(center, y, page['code'], 24)
    line(y+38)
    label(center, y+75, 'Образец для проверки принтера' if sample else
          ('Покажите код сотруднику проката' if rent else 'Поднесите код к сканеру турникета'), 24)
    return image.crop((0, 0, width, px(y+122))).point(lambda v: 255 if v >= 154 else 0, mode='1')


def sample_page(width, fonts=None):
    return render_page('tickets', 0, date.today().isoformat(),
                       {'title': 'Тест печати · без права прохода', 'code': 'VG-PRINTER-TEST'},
                       1, 1, width, fonts, sample=True)


class WindowsQueue:
    """Separate GDI jobs so the POS80 driver can cut after each document."""
    def __init__(self, name):
        self.name = name

    @contextmanager
    def device(self):
        if sys.platform != 'win32' or not self.name:
            raise OSError('Printer is not configured')
        import win32print
        import win32ui

        printer = win32print.OpenPrinter(self.name)
        try:
            info = win32print.GetPrinter(printer, 2)
            # Allow activity on the same queue (e.g. the bank slip). Reject errors and unknown flags.
            allowed = 0x100 | 0x200 | 0x400 | 0x2000 | 0x4000 | 0x1000000
            if (info['Status'] & ~allowed or info['Attributes'] & 0x400
                    or info['pPortName'].upper() in ('FILE:', 'PORTPROMPT:')):
                raise OSError('Check receipt printer')
        finally:
            win32print.ClosePrinter(printer)
        dc = win32ui.CreateDC()
        try:
            dc.CreatePrinterDC(self.name)
            width, height = dc.GetDeviceCaps(8), dc.GetDeviceCaps(10)  # HORZRES, VERTRES (printable dots)
            if not 360 <= width <= 960 or height < width:
                raise OSError('Check roll size')
            yield dc, width, height
        finally:
            dc.DeleteDC()

    def check(self, test=False):
        with self.device() as (dc, width, height):
            image = sample_page(width)
            if image.height > height:
                raise OSError('Paper length too short')
            if test:
                self.submit(dc, image)

    @staticmethod
    def submit(dc, image):
        from PIL import ImageWin
        # Match the existing ticket-service.js orientation at the kiosk outlet.
        dib = ImageWin.Dib(image.rotate(180).convert('RGB'))
        dc.StartDoc('VG guest document')
        try:
            dc.StartPage()
            dib.draw(dc.GetHandleOutput(), (0, 0, image.width, image.height))
            dc.EndPage()
            dc.EndDoc()
        except Exception:
            if hasattr(dc, 'AbortDoc'):
                dc.AbortDoc()
            raise

    def send(self, job, pages, accepted):
        with self.device() as (dc, width, height):
            images = [render_page(job['kind'], job['reference'], job['day'], page, i, job['count'], width)
                      for i, page in enumerate(pages[:job['count']], 1)]
            if any(image.height > height for image in images):
                raise OSError('Paper length too short')
            for image in images:
                self.submit(dc, image)
                accepted()
            # A short roll setting or a dense receipt must not suppress valid tickets.
            if len(pages) > job['count']:
                summary = render_purchase(job, pages[-1], width)
                if summary.height > height:
                    raise OSError('Paper length too short for purchase')
                self.submit(dc, summary)
                accepted()


class GuestPrinter:
    """One current guest. Persist the claim before GDI, never the contacts or codes."""
    def __init__(self, queue, journal):
        self.queue = queue
        self.journal = journal
        self.lock = threading.Lock()
        self.job = None
        with closing(sqlite3.connect(journal)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS guest_print (request TEXT PRIMARY KEY, '
                       'checkout_id INTEGER UNIQUE NOT NULL, total INTEGER NOT NULL, sent INTEGER NOT NULL DEFAULT 0, '
                       'created TEXT DEFAULT CURRENT_TIMESTAMP)')

    def ready(self):
        try:
            self.queue.check()
            return True
        except Exception:
            return False

    def remember(self, data, result):
        # Register only fresh, server-validated baskets. Do not retain other request fields.
        with self.lock:
            self.job = None
            kind = data['kind']
            if (kind not in PURCHASE_TITLES or result['state'] != 'ready'
                    or type(result.get('reference')) is not int or result['reference'] <= 0
                    or (data['mode'] == 'qr' and data.get('provider') != 'tinkoff')):
                return
            count = 1 if kind == 'rent' else sum(line['quantity'] for line in data.get('tickets', []))
            if count > 50 or (kind == 'tickets' and not count):
                return
            self.job = dict(request=data['request_id'], reference=result['reference'], amount=data['amount'],
                            mode=data['mode'], provider=data.get('provider'), kind=kind, count=count,
                            day=data.get('pickup_date' if kind == 'rent' else 'visit_date'),
                            expires=time.monotonic()+410, fulfilled=False)

    def observe(self, request, result):
        with self.lock:
            job = self.job
            if not job or job['request'] != request or time.monotonic() >= job['expires']:
                return
            if result.get('state') in ('review', 'failed', 'cancelled', 'expired'):
                self.job = None
            elif result.get('state') == 'fulfilled' and self.matches(job, result):
                job['purchase'] = result.get('purchase_print') is True
                if not job['count'] and not job['purchase']:
                    job['fulfilled'] = False
                    return
                job['expires'] = min(job['expires'], time.monotonic()+90)
                job['fulfilled'] = True
                result['print_available'] = True

    @staticmethod
    def matches(job, result):
        return (type(result.get('reference')) is int and result['state'] == 'fulfilled'
                and all(result.get(field) == job[field] for field in ('reference', 'mode', 'provider', 'amount')))

    def print_order(self, request, lookup):
        with self.lock:
            job = self.job
            if not job or job['request'] != request or not job['fulfilled'] or time.monotonic() >= job['expires']:
                return {'print_state': 'unavailable'}
            try:
                with closing(sqlite3.connect(self.journal)) as db:
                    old = db.execute('SELECT sent,total FROM guest_print WHERE request=? AND checkout_id=?',
                                     (request, job['reference'])).fetchone()
                    if old:
                        return {'print_state': 'queued' if old[0] == old[1] else 'check', 'sent': old[0]}
                    # Read only status. A print request can never create a checkout or run a bank command.
                    result = lookup(job['mode'], job['purchase'])
                    pages = result.get('delivery', [])
                    if (not self.matches(job, result) or time.monotonic() >= job['expires']
                            or (job['count'] and not valid_pages(job['kind'], job['count'], pages))
                            or (not job['count'] and pages != [])):
                        return {'print_state': 'unavailable'}
                    # Never discard valid gate or pickup codes because the purchase link is unavailable.
                    summary = purchase_page(job, result) if job['purchase'] else None
                    if summary:
                        pages = [*pages, summary]
                    if not pages:
                        return {'print_state': 'unavailable'}
                    with db:
                        db.execute('INSERT INTO guest_print (request,checkout_id,total) VALUES (?,?,?)',
                                   (request, job['reference'], job['count'] + int(job['purchase'])))

                    def accepted():
                        with db:
                            db.execute('UPDATE guest_print SET sent=sent+1 WHERE request=?', (request,))

                    self.queue.send(job, pages, accepted)
                    sent = db.execute('SELECT sent FROM guest_print WHERE request=?', (request,)).fetchone()[0]
                    response = {'print_state': 'queued' if sent == len(pages) else 'check', 'sent': sent}
                    if job['purchase'] and not summary:
                        response['print_state'] = 'check'
                    if summary:
                        response['receipt_pending'] = result['purchase'].get('pending') is True
                    return response
            except Exception as error:
                failure('print', 'print_failed', {'request_id': request}, error)
                # The driver may already have taken one or more pages. Do not resubmit.
                return {'print_state': 'check'}
