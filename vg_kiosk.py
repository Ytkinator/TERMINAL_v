"""Start the VG kiosk locally. Default to an isolated equipment-free rehearsal."""
import argparse
import base64
import http.server
import io
import json
import os
import re
from pathlib import Path
import shutil
import sqlite3
import subprocess
from contextlib import ExitStack, closing
import threading
import sys

if not {'--live', '--catalog', '--checkout', '--check-bank', '--check-printer', '--test-print'}.intersection(sys.argv):
    os.environ['TERMINAL_SKIP_ENV'] = '1'

import server
import vg_public
import vg_payment
import vg_print
from vg_diagnostics import failure, recording
from vg_sync import Snapshot
from vg_reader import Reader
import payment_service as bank

ROOT = Path(__file__).resolve().parent
CRM = 'https://vg-admin.eskimos.ski'
LIVE_ORIGIN = 'http://localhost:9999'
TEST_ORIGIN = 'http://localhost:19999'
CATALOG_ORIGIN = 'http://localhost:19998'
PUBLIC = {'index.html', 'styles.css', 'lucide.min.js', 'qrcode.min.js',
          'i18n.js', 'ticket-service.js', 'app.js'}
ASSETS = {'images', 'fonts', 'lang'}
EXTENSIONS = {'.png', '.jpeg', '.jpg', '.webp', '.svg', '.otf', '.woff2', '.json'}


class LocalOnly:
    def parse_request(self):
        if not super().parse_request():
            return False
        host = self.headers.get('Host')
        origin = self.headers.get('Origin')
        if (host != f'localhost:{self.server.server_port}' or
                (origin is not None and origin != self.server.origin) or
                (self.command == 'POST' and origin != self.server.origin)):
            self.send_error(403)
            return False
        return True

    def end_headers(self):
        self.send_header('Access-Control-Allow-Origin', self.server.origin)
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if self.server.rehearsal or getattr(self.server, 'catalog_only', False):
            self.send_header('Content-Security-Policy',
                             "connect-src 'self'; img-src 'self' data: blob:")
        http.server.BaseHTTPRequestHandler.end_headers(self)

    def log_message(self, fmt, *args):
        # Do not log request paths containing order identifiers.
        pass


def catalog_page():
    """Deliver one complete local startup document, including script dependencies in order."""
    html = (ROOT / 'vg-home.html').read_bytes()
    # Edge can keep a failed image request for the entire kiosk session.
    # Deliver the menu photos with the document, even on a cold start.
    for name in ('centenary-skipass.webp', 'centenary-lockers.webp', 'centenary-rent.webp',
                 'cableway-vg.webp', 'tariffs.webp'):
        path = 'images/vg/' + name
        try:
            image = (ROOT / path).read_bytes()
        except OSError:
            # Keep the menu usable and let the browser retry the original URL.
            continue
        html = html.replace(f'src="/{path}"'.encode(),
                            b'src="data:image/webp;base64,' + base64.b64encode(image) + b'"')
    for name in ('lucide.min.js', 'qrcode.min.js', 'vg-payment.js', 'vg-rent.js', 'vg-pass.js', 'vg-home.js'):
        tag = f'<script defer src="/{name}"></script>'.encode()
        source = (ROOT / name).read_bytes()
        if html.count(tag) != 1 or b'</script' in source.lower():
            raise ValueError('Unexpected kiosk startup asset')
        html = html.replace(tag, b'<script>\n' + source + b'\n</script>')
    return html


class Kiosk(LocalOnly, server.TerminalHandler):
    # The Windows MIME registry can omit WebP.
    extensions_map = {**server.TerminalHandler.extensions_map, '.webp': 'image/webp'}

    def send_head(self):
        # SimpleHTTPRequestHandler would also publish .env, source and saved tickets.
        path = Path(self.translate_path(self.path)).resolve()
        catalog_only = getattr(self.server, 'catalog_only', False)
        if catalog_only and path in (ROOT, ROOT / 'index.html'):
            page = catalog_page()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(page)))
            self.end_headers()
            return io.BytesIO(page)
        if self.server.rehearsal and path in (ROOT, ROOT / 'index.html'):
            page = (ROOT / 'index.html').read_bytes().replace(b'<body>', (
                '<body data-rehearsal="true"><div style="position:fixed;top:0;left:0;right:0;'
                'z-index:2147483647;text-align:center;background:#ffca28;color:#111;'
                'font:bold 20px/38px sans-serif;pointer-events:none">ВГ · ТЕСТ · Без списания и печати</div>'
            ).encode(), 1)
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(page)))
            self.end_headers()
            return io.BytesIO(page)
        if path == ROOT:
            self.path = '/index.html'
        else:
            if not path.is_relative_to(ROOT) or not path.is_file():
                return self.send_error(404)
            rel = path.relative_to(ROOT)
            if catalog_only and rel.as_posix() in ('vg-home.css', 'vg-home.js', 'vg-payment.js', 'vg-pass.js', 'vg-rent.js', 'vg-rates.json'):
                return super().send_head()
            if rel.as_posix() not in PUBLIC and not (
                (rel.parts[0] in ASSETS or
                 (not self.server.rehearsal and rel.parts[:2] == ('cache', 'assets')))
                and rel.suffix.lower() in EXTENSIONS
            ):
                return self.send_error(404)
        return super().send_head()

    def do_GET(self):
        if getattr(self.server, 'catalog_only', False) and self.path == '/api/vg/snapshot?only=resort':
            return self.reply({'resort': self.server.snapshot.view().get('resort')})
        if getattr(self.server, 'catalog_only', False) and self.path == '/api/vg/snapshot':
            return self.reply(vg_payment.profile(self.server.snapshot.view(), getattr(self.server, 'checkout', None)))
        if getattr(self.server, 'catalog_only', False) and self.path in vg_public.SOURCES:
            return self.reply(vg_public.get(self.path))
        if self.server.rehearsal and self.path == '/api/version':
            return self.reply({'version': server.read_system_version(), 'terminal_name': 'ВГ · ТЕСТ'})
        super().do_GET()

    def reply(self, body):
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_POST(self):
        if getattr(self.server, 'catalog_only', False):
            if self.path in ('/api/vg/checkout/start', '/api/vg/checkout/preview', '/api/vg/checkout/status',
                             '/api/vg/checkout/print') and getattr(self.server, 'checkout', None):
                action = self.path.rsplit('/', 1)[1]
                try:
                    size = int(self.headers.get('Content-Length', 0))
                    if not 0 < size <= 8192 or self.headers.get_content_type() != 'application/json':
                        raise ValueError()
                    request = json.loads(self.rfile.read(size))
                except (ValueError, RecursionError):
                    failure(action, 'invalid_request')
                    return self.send_error(400)
                checkout = self.server.checkout
                if action in ('start', 'preview') and isinstance(request, dict):
                    view = vg_payment.profile(self.server.snapshot.view(), checkout)
                    catalog = view.get('catalog', {}).get('data', {})
                    if (catalog.get('payment_mode') != request.get('mode')
                            or catalog.get('payment_provider') != request.get('provider')):
                        failure(action, 'profile_conflict', request)
                        return self.reply({'state': 'conflict'})
                return self.reply(checkout.request(action, request))
            if self.path == '/api/vg/reader':
                try:
                    size = int(self.headers.get('Content-Length', 0))
                    if not 0 < size <= 160 or self.headers.get_content_type() != 'application/json':
                        raise ValueError()
                    request = json.loads(self.rfile.read(size))
                    action, token = request['action'], request['token']
                    if action not in ('start', 'poll', 'cancel') or not re.fullmatch(r'[0-9a-f-]{36}', token):
                        raise ValueError()
                except (ValueError, KeyError, TypeError):
                    failure('reader', 'invalid_request')
                    return self.send_error(400)
                result = self.server.reader.request(action, token)
                checkout = getattr(self.server, 'checkout', None)
                if checkout and result.get('state') == 'read':
                    result = {**result, 'scan_id': checkout.remember(result['card_number'])}
                return self.reply(result)
            if self.path != '/api/categories':
                return self.send_error(403)
            return self._handle_api_proxy()
        if not self.server.rehearsal:
            return super().do_POST()
        # Isolated from all CRM, receipt delivery and printer paths.
        if self.path == '/api/pay':
            self.rfile.read(int(self.headers['Content-Length']))
            return self.reply({'success': True, 'message': 'ТЕСТ'})
        if self.path == '/api/categories':
            return self.reply(json.loads((ROOT / 'tests' / 'vg_catalog.json').read_text(encoding='utf-8')))
        if self.path == '/api/tickets/create':
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            tickets = [{'ticket_code': f'TEST-{n}'} for n, _ in enumerate(body['transaction']['tickets'])]
            return self.reply({'transaction': {'tickets': tickets}})
        if self.path == '/print':
            self.rfile.read(int(self.headers['Content-Length']))
            return self.reply({'success': True})
        self.send_error(403)


class Card(LocalOnly, bank.PaymentHandler):
    purchase = threading.Lock()

    def _handle_pay(self):
        params = self._read_json()
        order = params.get('order_id')
        amount = params.get('amount')
        if not isinstance(order, str) or not 1 <= len(order) <= 64 or type(amount) is not int or amount <= 0:
            return self._send_json(400, {'success': False, 'error': 'Invalid order'})
        if not self.purchase.acquire(blocking=False):
            return self._send_json(409, {'success': False, 'error': 'Оплата уже выполняется'})
        try:
            # Commit the reference before contacting the bank. Never replay a
            # purchase after an unclear result, even if the kiosk restarts.
            with closing(sqlite3.connect(self.server.journal)) as db, db:
                db.execute('CREATE TABLE IF NOT EXISTS attempts (order_id TEXT PRIMARY KEY)')
                inserted = db.execute('INSERT OR IGNORE INTO attempts VALUES (?)', (order,)).rowcount
            if not inserted:
                return self._send_json(409, {'success': False, 'uncertain': True})
            super()._handle_pay(params)
        finally:
            self.purchase.release()

    def _make_response(self, fields):
        return {'message': fields.get(bank.F_MESSAGE, ''),
                'uncertain': ('errorcode' in fields or '_parse_error' in fields or
                              not fields.get(bank.F_RESPONSE, '').strip())}

    def do_GET(self):
        self.send_error(404)

    def do_POST(self):
        if self.path != '/api/pay':
            return self.send_error(404)
        super().do_POST()


def check_bank():
    """Run only the INPAS communication test from an operator console."""
    xml = bank.build_xml(bank.OP_TEST, timeout_sec=30)
    try:
        fields = bank.parse_response(bank.send_to_dc(xml, timeout=40))
    except (OSError, RuntimeError):
        return {'success': False, 'connected': False, 'error': 'DC unavailable'}
    return bank.link_status(fields)


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    drivers = dict(nargs='?', const='inpas', choices=('inpas', 'sber'))
    mode.add_argument('--check-bank', **drivers, help='Check a pinpad without charging (default INPAS)')
    mode.add_argument('--check-printer', action='store_true', help='Check the guest printer without printing or charging')
    mode.add_argument('--test-print', action='store_true', help='Print one invalid sample without a bank or CRM call')
    mode.add_argument('--catalog', action='store_true', help='VG catalog only, no orders, payments or printing')
    mode.add_argument('--checkout', action='store_true', help='VG checkout using CRM payment settings')
    parser.add_argument('--pinpad', **drivers, help='Permit local purchases in checkout mode (default INPAS)')
    mode.add_argument('--live', action='store_true', help='Enable CRM, printing and INPAS')
    parser.add_argument('--browser', action='store_true', help='Launch a dedicated Chrome profile')
    args = parser.parse_args()
    os.chdir(ROOT)
    if args.pinpad and not args.checkout:
        parser.error('--pinpad requires --checkout')
    queue_name = os.getenv('VG_RECEIPT_PRINTER', '').strip()
    if args.check_printer or args.test_print:
        queue = vg_print.WindowsQueue(queue_name or os.getenv('SBER_SLIP_PRINTER', '').strip())
        try:
            queue.check(test=args.test_print)
        except Exception:
            print('Printer unavailable. Check the Windows queue, paper size, dependencies and service account.')
            raise SystemExit(2)
        print('Test page queued' if args.test_print else 'Printer ready. No job submitted.')
        return
    catalog_ui = args.catalog or args.checkout
    if args.live or catalog_ui:
        if server.BACKEND_API_BASE_URL != CRM or not server.TERMINAL_CODE or not all(
                os.environ.get(key) for key in ('TERMINAL_NAME', 'TERMINAL_ID')):
            parser.error('Check VG CRM URL and terminal credentials')
    pinpad = bank
    if args.check_bank == 'sber' or args.pinpad == 'sber':
        from sber_upos import SberPinpad
        try:
            pinpad = SberPinpad.configured(diagnostic=bool(args.check_bank))
        except ValueError as error:
            parser.error(str(error))
        if args.check_bank:
            result = pinpad.check()
            print(json.dumps(result), flush=True)
            raise SystemExit(0 if result['stage'] == 'ready' else 2)
    elif args.live or args.check_bank or args.pinpad:
        if bank.DC_HOST != '127.0.0.1' or bank.DC_PORT != 9015:
            parser.error('Check local DualConnector address')
        tid = os.environ.get('DC_TERMINAL_ID', '')
        if not tid.isascii() or not tid.isdigit() or not 6 <= len(tid) <= 14:
            parser.error('Check DC_TERMINAL_ID')
        bank.TERMINAL_ID = tid
        if args.check_bank:
            result = check_bank()
            print(json.dumps(result), flush=True)
            raise SystemExit(0 if result['connected'] else 2)
    if args.live:
        server.init_printer()
        if not server.PRINTER_NAME:
            parser.error('Default Windows printer unavailable')
    origin = LIVE_ORIGIN if args.live else CATALOG_ORIGIN if catalog_ui else TEST_ORIGIN
    with ExitStack() as stack:
        web = stack.enter_context(http.server.ThreadingHTTPServer(
            ('127.0.0.1', int(origin.rsplit(':', 1)[1])), Kiosk))
        web.catalog_only = catalog_ui
        if catalog_ui and os.getenv('LOCALAPPDATA'):
            stack.enter_context(recording(Path(os.environ['LOCALAPPDATA']) / 'VG-Kiosk'))
        if args.checkout:
            if args.pinpad == 'sber' and not queue_name:
                queue_name = pinpad.printer
            printer = None
            if args.pinpad or queue_name:
                state = Path(os.environ['LOCALAPPDATA']) / 'VG-Kiosk'
                state.mkdir(exist_ok=True)
                if queue_name:
                    printer = vg_print.GuestPrinter(vg_print.WindowsQueue(queue_name), state / 'guest-print.sqlite3')
            if args.pinpad:
                web.checkout = vg_payment.Checkout(server, pinpad, state / 'checkout.sqlite3',
                                                  os.environ.get('TERMINAL_PINPAD_SECRET'), printer)
                if args.pinpad == 'sber':
                    recovered = web.checkout.retry_saved()
                    if recovered:
                        print('[UPOS] Saved payment report:', recovered['state'], flush=True)
                    stop_reports = threading.Event()
                    reporter = threading.Thread(target=web.checkout.recover_reports, args=(stop_reports,),
                                                name='vg-payment-recovery', daemon=True)
                    reporter.start()
                    stack.callback(reporter.join, 2)
                    stack.callback(stop_reports.set)
            else:
                web.checkout = vg_payment.Checkout(server, printer=printer)
        if catalog_ui:
            web.reader = Reader()
            web.snapshot = Snapshot(server, ROOT / 'cache' / 'catalog')
            web.snapshot.start()
            stack.callback(web.snapshot.stop.set)
        web.rehearsal = not (args.live or catalog_ui)
        web.origin = origin
        if args.live:
            card = stack.enter_context(http.server.ThreadingHTTPServer(('127.0.0.1', 5050), Card))
            state = Path(os.environ['LOCALAPPDATA']) / 'VG-Kiosk'
            state.mkdir(exist_ok=True)
            card.journal = state / 'attempts.sqlite3'
            card.rehearsal = False
            card.origin = origin
            threading.Thread(target=card.serve_forever, daemon=True).start()
            stack.callback(card.shutdown)
        print('LIVE' if args.live else 'CHECKOUT' if args.checkout else 'CATALOG ONLY' if args.catalog else 'TEST (no bank, CRM or printer)', origin, flush=True)
        if args.browser:
            chrome = shutil.which('chrome') or os.path.join(
                os.environ['ProgramFiles'], 'Google', 'Chrome', 'Application', 'chrome.exe')
            profile = Path(os.environ['LOCALAPPDATA']) / ('VG-Live' if args.live else 'VG-Catalog' if catalog_ui else 'VG-Test')
            subprocess.Popen([chrome, f'--user-data-dir={profile}', '--no-first-run',
                              '--kiosk', '--kiosk-printing', origin], env={
                k: v for k, v in os.environ.items() if not k.startswith('SBER_')
                and k not in ('TERMINAL_CODE', 'DC_TERMINAL_ID', 'TERMINAL_PINPAD_SECRET')
            })
        try:
            web.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
