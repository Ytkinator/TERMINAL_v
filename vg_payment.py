"""Private payment bridge for the VG browser. No bank credentials or outcomes from JS."""
from contextlib import closing
from datetime import date
import hashlib
import hmac
from http.client import HTTPException
import json
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import uuid

import vg_sync
from sber_upos import valid_refund_id
from vg_diagnostics import _dpapi, failure

QR = re.compile(r'https://vg-admin\.eskimos\.ski/api/v1/terminal-checkout#[1-9][0-9]{0,17}\.[a-f0-9]{64}')
STATES = {'ready', 'pending', 'processing', 'review', 'fulfilled', 'cancelled', 'failed', 'expired'}
SAVED_REPORT = ("processor='sber' AND reported=0 AND (outcome IN ('approved','declined') OR "
                "(outcome='uncertain' AND reason='review' AND carrier_tag IS NOT NULL))")
FIELDS = {'skipass': {'card_number', 'tariff_id'}, 'wallet': {'card_number'},
          'tickets': {'visit_date', 'tickets'},
          'rent': {'pickup_date', 'duration_minutes', 'selection'}}


def valid_tickets(data):
    rows = data['tickets']
    if (date.fromisoformat(data['visit_date']).isoformat() != data['visit_date']
            or not isinstance(rows, list) or not 1 <= len(rows) <= 50):
        return False
    seen = set()
    total = 0
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {'tariff_id', 'quantity', 'unit_price', 'requires_visit_date', 'validity_days'}
                or any(type(row[k]) is not int for k in ('tariff_id', 'quantity', 'unit_price', 'validity_days'))
                or type(row['requires_visit_date']) is not bool or not 1 <= row['quantity'] <= 50
                or row['unit_price'] < 1 or row['validity_days'] < 0 or row['tariff_id'] <= 0 or row['tariff_id'] in seen):
            return False
        seen.add(row['tariff_id'])
        total += row['unit_price'] * row['quantity']
    return (total == data['amount'] <= 10000000
            and (data['mode'] == 'qr' or sum(row['quantity'] for row in rows) <= 50))


def profile(view, checkout):
    """The persisted catalog never grants the local process extra capabilities."""
    if 'catalog' not in view:
        return view
    catalog = view['catalog']
    data = dict(catalog['data'])
    sber = bool(checkout and getattr(checkout.bank, 'requires_scan', False))
    selected = data.get('pinpad_enabled') is True
    data['pinpad_enabled'] = sber and selected and not catalog['stale'] and data.get('payment_mode') == 'acquiring'
    if checkout and checkout.printer and (data['pinpad_enabled'] or data.get('payment_provider') == 'tinkoff'):
        data['guest_printer'] = True
    if (not checkout or catalog['stale'] or
            (data.get('payment_mode') == 'acquiring' and sber != selected) or
            not checkout.permitted(data.get('payment_mode'), data.get('payment_provider'))):
        data.update(payment_mode='disabled', payment_provider=None)
    return {**view, 'catalog': {**catalog, 'data': data}}


class InvalidScan(ValueError):
    """The local one-shot scan is absent, expired, changed or already consumed."""


class Checkout:
    def __init__(self, server, bank=None, journal=None, signing_key=None, printer=None):
        self.api = vg_sync.terminal_api(server) + 'checkout/'
        self.credentials = {'X-Terminal-Key': server.TERMINAL_CODE}
        self.bank = bank
        self.printer = printer
        self.journal = journal
        self.signing_key = signing_key
        self.lock = threading.Lock()
        self.recovery_needed = threading.Event()
        self.recovery_needed.set()  # Check the persistent journal on startup.
        self.scan_lock = threading.Lock()
        self.scan = self.proposal = None
        if bank:
            if not signing_key or len(signing_key) < 32:
                raise ValueError('Missing pinpad signing key')
            self.debit = getattr(bank, 'debit', self.debit_inpas)
            with closing(sqlite3.connect(journal)) as db, db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('CREATE TABLE IF NOT EXISTS operations (request TEXT PRIMARY KEY, '
                           'outcome TEXT, reference TEXT, reported INTEGER DEFAULT 0)')
                # Keep the existing INPAS journal (including unresolved attempts).
                columns = {row[1] for row in db.execute('PRAGMA table_info(operations)')}
                for field in ('amount', 'checkout_id'):
                    if field not in columns:
                        db.execute(f'ALTER TABLE operations ADD COLUMN {field} INTEGER')
                if 'processor' not in columns:
                    db.execute('ALTER TABLE operations ADD COLUMN processor TEXT')
                if 'refund_source' not in columns:
                    db.execute('ALTER TABLE operations ADD COLUMN refund_source BLOB')
                if 'upos_id' not in columns:
                    db.execute('ALTER TABLE operations ADD COLUMN upos_id INTEGER')
                db.execute('CREATE UNIQUE INDEX IF NOT EXISTS operations_upos_id ON operations(upos_id)')
                for field in ('reason', 'carrier_tag'):
                    if field not in columns:
                        db.execute(f'ALTER TABLE operations ADD COLUMN {field} TEXT')

    def remember(self, card):
        with self.scan_lock:
            token = str(uuid.uuid4())
            self.scan = (token, card, time.monotonic() + 100)
            self.proposal = None
            return token

    def preview(self, data, token):
        with self.scan_lock:
            scan = self.scan
            if not scan or scan[:2] != (token, data['card_number']) or scan[2] <= time.monotonic():
                raise InvalidScan()
        if self.requires_scan(data):
            issue = self.pinpad_issue(data)
            if issue:
                return {'state': 'unavailable', 'reason': issue}
        result = self.remote('preview', data)
        if result['state'] in ('renewal', 'rule_change') or self.requires_scan(data):
            with self.scan_lock:
                if self.scan != scan:
                    raise InvalidScan()
                self.proposal = (data.copy(), result.get('offer'))
        return result

    def pinpad_ready(self):
        return self.pinpad_issue(None) is None

    def pinpad_issue(self, data):
        if not self.lock.acquire(False):
            return 'payment_pending'
        try:
            with closing(sqlite3.connect(self.journal)) as db:
                issue = self.blocked(db, data)
            if issue:
                return issue
            if self.bank.check()['stage'] != 'ready':
                return 'pinpad'
        finally:
            self.lock.release()

    def carrier_tag(self, data):
        # Never store a pass UID in the payment journal. Both top-up products
        # share a restriction, even when the new tariff or amount differs.
        return hmac.new(self.signing_key.encode(), ('vg-carrier|' + data['card_number'].upper()).encode(),
                        hashlib.sha256).hexdigest()

    def blocked(self, db, data):
        # Only a completed worker call, acknowledged by CRM as review for a
        # reserved pass, may be isolated. Lost workers, anonymous orders,
        # legacy rows and pending reports cannot prove the same boundary.
        for request, processor, reported, tag in db.execute(
                "SELECT request,processor,reported,carrier_tag FROM operations WHERE reported=0 OR outcome='uncertain'"):
            if not reported:
                return 'payment_pending'
            if data and request == data['request_id']:
                return 'payment_review'
            if (not data or processor != 'sber' or getattr(self.bank, 'processor', None) != 'sber'
                    or not tag or not re.fullmatch('[a-f0-9]{64}', tag)):
                return 'payment_pending'
            if self.requires_scan(data) and hmac.compare_digest(self.carrier_tag(data), tag):
                return 'payment_review'

    @staticmethod
    def next_upos_id(db):
        # The named driver mutex serializes UPOS. BEGIN IMMEDIATE serializes
        # allocation, including after a worker crash or a service restart.
        while True:
            candidate = secrets.randbelow(0xfffffffe) + 1
            if not db.execute('SELECT 1 FROM operations WHERE upos_id=?', (candidate,)).fetchone():
                return candidate

    def requires_scan(self, data):
        return (data.get('mode') == 'acquiring' and data['kind'] in ('skipass', 'wallet')
                and getattr(self.bank, 'requires_scan', False))

    def consume_scan(self, data, offer):
        with self.scan_lock:
            # The guest enters the receipt phone after the scan and price preview.
            basket = {k: v for k, v in data.items() if k != 'receipt_phone'}
            if not self.scan or self.scan[2] <= time.monotonic() or self.proposal != (basket, offer):
                raise InvalidScan()
            self.scan = self.proposal = None
        if offer is not None:
            data['offer'] = offer

    def permitted(self, mode, provider):
        return ((mode == 'qr' and provider in ('tinkoff', 'yookassa')) or
                (mode == 'acquiring' and self.bank is not None and provider is None))

    def remote(self, action, data):
        headers = self.credentials.copy()
        if action == 'acquiring' or data.get('mode') == 'acquiring':
            fields = ('start', str(data['amount'])) if action in ('start', 'preview') else (data['outcome'], data.get('reference') or '')
            if action == 'start' and 'receipt_phone' in data:
                fields += (data['receipt_phone'],)
            if action == 'acquiring' and 'universal_id' in data:
                fields += (data['universal_id'],)
            message = '|'.join([headers['X-Terminal-Key'], data['request_id'], *fields])
            headers['X-Pinpad-Signature'] = hmac.new(self.signing_key.encode(), message.encode(),
                                                     hashlib.sha256).hexdigest()
        result = vg_sync.post(self.api + action, data, headers)
        if action == 'preview':
            if result.get('state') == 'unchanged':
                return {'state': 'unchanged'}
            if (result.get('state') in ('renewal', 'rule_change') and re.fullmatch(r'\d{10}\.[0-9a-f]{64}', result.get('offer', ''))
                    and re.fullmatch(r'\d{4}-\d{2}-\d{2}', result.get('until', ''))):
                fields = ('state', 'offer', 'until')
                if result['state'] == 'rule_change':
                    if (type(result.get('extend')) is not bool or not isinstance(result.get('target_rule'), str)
                            or not result['target_rule'].strip() or len(result['target_rule']) > 160):
                        raise ValueError()
                    fields += ('target_rule', 'extend')
                return {key: result[key] for key in fields}
            raise ValueError()
        if result.get('state') not in STATES or type(result.get('amount')) is not int:
            raise ValueError('Invalid checkout response')
        if (action == 'start' and 'receipt_phone' in data and result['state'] == 'ready'
                and result.get('receipt_phone_saved') is not True):
            raise ValueError('Receipt destination not accepted')
        if result.get('mode') == 'qr' and result['state'] == 'ready':
            if not QR.fullmatch(result['url']):
                raise ValueError('Invalid checkout link')
        else:
            result.pop('url', None)
        clean = {key: result[key] for key in ('state', 'amount', 'provider', 'mode', 'remaining', 'reference', 'url', 'pinpad_verified')
                 if key in result}
        if action == 'start' and result.get('supports_refund_reference') is True:
            clean['supports_refund_reference'] = True
        if (action == 'status' and result['state'] == 'cancelled' and result.get('mode') == 'acquiring'
                and result.get('provider') is None and type(result.get('reference')) is int
                and getattr(self.bank, 'processor', None) == 'sber'):
            # The browser can lose the response after the CRM already acknowledged it.
            with closing(sqlite3.connect(self.journal)) as db:
                row = db.execute("SELECT reason FROM operations WHERE request=? AND processor='sber' "
                                 "AND outcome='declined' AND reported=1 AND amount=? AND checkout_id=?",
                                 (data['request_id'], result['amount'], result['reference'])).fetchone()
                if row and row[0]:
                    clean['reason'] = row[0]
        if (result['state'] == 'fulfilled' and result.get('purchase_print') is True and self.printer
                and ((result.get('mode') == 'acquiring' and getattr(self.bank, 'processor', None) == 'sber')
                     or (result.get('mode') == 'qr' and result.get('provider') == 'tinkoff'))):
            clean['purchase_print'] = True
            if action == 'status' and data.get('print_delivery') is True:
                clean['purchase'] = result.get('purchase')
        if (action == 'status' and data.get('print_delivery') is True and result['state'] == 'fulfilled'
                and result.get('mode') == 'qr' and result.get('provider') == 'tinkoff' and 'delivery' in result):
            # Only the internal print lookup may receive the phone order's QR credentials.
            clean['delivery'] = result.get('delivery')
        if (result['state'] == 'fulfilled' and result.get('mode') == 'acquiring'
                and result.get('provider') is None and ('delivery' in result or 'purchase' in clean)):
            # Only the local machine with the matching approved debit may present credentials.
            rows = result.get('delivery', [])
            if (getattr(self.bank, 'processor', None) != 'sber' or type(result.get('reference')) is not int
                    or not isinstance(rows, list) or len(rows) > 50 or (not rows and 'delivery' in result)):
                return {'state': 'review'}
            with closing(sqlite3.connect(self.journal)) as db:
                if not db.execute("SELECT 1 FROM operations WHERE request=? AND processor='sber' AND outcome='approved' "
                                  "AND amount=? AND checkout_id=?",
                                  (data['request_id'], result['amount'], result['reference'])).fetchone():
                    return {'state': 'review'}
            clean['delivery'] = []
            for row in rows:
                if (not isinstance(row, dict) or not isinstance(row.get('title'), str)
                        or not isinstance(row.get('code'), str)
                        or not re.fullmatch(r'[A-Z0-9]{16}|rent_order:RNT-[A-Z0-9]{20}', row['code'])):
                    return {'state': 'review'}
                clean['delivery'].append({'title': row['title'][:160], 'code': row['code']})
        return clean

    def request(self, action, data):
        try:
            result = self._request(action, data)
            if self.printer and action in ('status', 'start') and isinstance(data, dict):
                self.printer.observe(data.get('request_id'), result)
        except Exception as error:
            failure(action, 'unexpected', data, error)
            raise
        state = result.get('state')
        if state in ('review', 'failed', 'expired', 'printer_unavailable', 'pinpad_unavailable'):
            failure(action, state, data)
        elif result.get('reason') == 'pinpad':
            failure(action, 'pinpad_unavailable', data)
        elif result.get('reason') in ('payment_review', 'payment_pending') or state == 'payment_pending':
            failure(action, result.get('reason') or state, data)
        elif result.get('print_state') == 'unavailable':
            failure(action, 'print_unavailable', data)
        return result

    def _request(self, action, data):
        try:
            if not isinstance(data, dict) or str(uuid.UUID(str(data['request_id']))) != data['request_id']:
                raise ValueError()
            if action == 'print':
                if not self.printer or set(data) != {'request_id'}:
                    return {'print_state': 'unavailable'}
                request = data['request_id']
                return self.printer.print_order(request, lambda mode, purchase: self.remote('status',
                    {'request_id': request, **({'print_delivery': True} if mode == 'qr' or purchase else {})}))
            if action == 'status' and set(data) <= {'request_id', 'cancel'}:
                if self.bank:
                    result = self.reconcile(data['request_id'])
                    if result:
                        return result
                return self.remote(action, data)
            data = data.copy()
            scan = data.pop('scan_id', None) if action == 'preview' else None
            offer = data.pop('offer', None) if action == 'start' else None
            fields = FIELDS[data['kind']]
            if 'receipt_phone' in data:
                if (action != 'start' or data['mode'] != 'acquiring' or getattr(self.bank, 'processor', None) != 'sber'
                        or data['kind'] not in ('wallet', 'skipass', 'rent')
                        or not re.fullmatch(r'\+7[0-9]{10}', data['receipt_phone'])
                        or (data['kind'] == 'rent' and data['receipt_phone'] != data.get('phone'))
                        or (data['kind'] != 'rent' and not data['receipt_phone'].startswith('+79'))):
                    raise ValueError()
                fields = fields | {'receipt_phone'}
            if data['kind'] in ('tickets', 'rent'):
                if action != 'start' or offer is not None:
                    raise ValueError()
                if data['mode'] == 'acquiring':
                    if getattr(self.bank, 'processor', None) != 'sber':
                        raise ValueError()
                    if data['kind'] == 'rent':
                        fields = fields | {'name', 'phone'}
                        name = data['name']
                        if (not re.fullmatch(r'\+7[0-9]{10}', data['phone']) or not 1 <= len(name) <= 100
                                or not name[0].isalpha() or not all(c.isalpha() or c in " ’'-" for c in name)):
                            raise ValueError()
            if (action not in ('start', 'preview') or not self.permitted(data['mode'], data.get('provider')) or
                    type(data['amount']) is not int or not 1 <= data['amount'] <= 10_000_000 or
                    set(data) - {'request_id', 'kind', 'mode', 'provider', 'amount'} != fields):
                raise ValueError()
            if data['kind'] == 'tickets' and not valid_tickets(data):
                raise ValueError()
            if action == 'preview':
                return self.preview(data, scan)
            if data['mode'] == 'acquiring':
                if not self.lock.acquire(False):
                    return {'state': 'payment_pending' if getattr(self.bank, 'processor', None) == 'sber' else 'review'}
                try:
                    return self.purchase(data, offer)
                finally:
                    self.lock.release()
            if offer is not None:
                self.consume_scan(data, offer)
            return self.start(data)
        except urllib.error.HTTPError as error:
            failure(action, 'crm_http', data, error)
            if error.code == 422 and action in ('start', 'preview') and data.get('kind') in ('wallet', 'skipass'):
                # Pass only the documented refusal, never provider text or card data.
                try:
                    refusal = json.loads(error.read(4096))
                except (OSError, ValueError):
                    refusal = None
                if (isinstance(refusal, dict) and refusal.get('state') == 'changed'
                        and refusal.get('reason') == 'card_expired'):
                    return {'state': 'changed', 'reason': 'card_expired'}
            return {'state': {409: 'conflict', 422: 'changed', 410: 'expired'}.get(error.code, 'unavailable')}
        except (ValueError, KeyError, TypeError, AttributeError, OSError, HTTPException, sqlite3.Error) as error:
            failure(action, 'invalid_scan' if isinstance(error, InvalidScan) else 'checkout_error', data, error)
            return {'state': 'unavailable'}

    def start(self, data):
        result = self.remote('start', data)
        if any(result.get(key) != data.get(key) for key in ('mode', 'provider', 'amount')):
            raise ValueError('Quote changed')
        if self.printer:
            self.printer.remember(data, result)
        return result

    def purchase(self, data, offer):
        request = data['request_id']
        with closing(sqlite3.connect(self.journal)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            issue = self.blocked(db, data)
            if issue == 'payment_pending' and getattr(self.bank, 'processor', None) == 'sber':
                return {'state': 'payment_pending'}
            if issue:
                return {'state': 'review'}
            if db.execute('SELECT 1 FROM operations WHERE request=?', (request,)).fetchone():
                return self.remote('status', {'request_id': request})
            if self.printer and getattr(self.bank, 'processor', None) == 'sber' and not self.printer.ready():
                return {'state': 'printer_unavailable'}
            if data['kind'] in ('tickets', 'rent'):
                if self.bank.check()['stage'] != 'ready':
                    return {'state': 'pinpad_unavailable'}
            if offer is not None or self.requires_scan(data):
                self.consume_scan(data, offer)
            quote = self.start(data)
            if quote['state'] != 'ready':
                return quote
            if getattr(self.bank, 'processor', None) == 'sber' and quote.get('pinpad_verified') is not True:
                # Never charge against a legacy CRM that has no verified delivery plan.
                return {'state': 'review'}
            if (type(quote.get('remaining')) is not int or quote['remaining'] <= 0
                    or type(quote.get('reference')) is not int or quote['reference'] <= 0):
                return {'state': 'review'}
            processor = getattr(self.bank, 'processor', None)
            upos_id = self.next_upos_id(db) if processor == 'sber' else None
            # A crash at any point past this commit requires reconciliation, never another debit.
            db.execute("INSERT INTO operations (request,outcome,amount,checkout_id,processor,upos_id) "
                       "VALUES (?, 'uncertain',?,?,?,?)", (request, data['amount'], quote['reference'], processor, upos_id))
        reason = tag = sealed = None
        if processor == 'sber':
            outcome, reference, reason, source = self.debit(data['amount'] * 100, upos_id)
            if (outcome == 'approved' and quote.get('supports_refund_reference') is True
                    and valid_refund_id(source, reference)):
                try:
                    sealed = _dpapi(f'{request}|{source}'.encode('ascii'))
                except (OSError, AttributeError):
                    # Keep reporting the approval via the legacy RRN contract on every retry.
                    print('[UPOS] Refund reference protection unavailable', flush=True)
            if outcome == 'uncertain' and reason == 'review' and self.requires_scan(data):
                tag = self.carrier_tag(data)
        else:
            outcome, reference = self.debit(data['amount'] * 100)
        with closing(sqlite3.connect(self.journal)) as db, db:
            db.execute('UPDATE operations SET outcome=?,reference=?,reason=?,carrier_tag=?,refund_source=? WHERE request=?',
                       (outcome, reference, reason, tag, sealed, request))
        if processor == 'sber' and (outcome in ('approved', 'declined') or tag):
            self.recovery_needed.set()
        if outcome in ('declined', 'uncertain'):
            failure('acquiring', outcome, data)
        return self.report(request, outcome, reference, data['amount'], quote['reference'], reason, sealed)

    def debit_inpas(self, minor):
        bank = self.bank
        try:
            xml = bank.build_xml(bank.OP_PURCHASE, amount=minor, timeout_sec=bank.DC_TIMEOUT)
            reply = bank.parse_response(bank.send_to_dc(xml, timeout=bank.DC_TIMEOUT))
            if (reply.get(bank.F_TERMINAL, '').strip() == bank.TERMINAL_ID and
                    reply.get(bank.F_OPERATION, '').strip() == bank.OP_PURCHASE and
                    reply.get(bank.F_CURRENCY, '').strip() == '643' and int(reply.get(bank.F_AMOUNT, 0)) == minor):
                ref = reply.get(bank.F_RRN, '').strip()
                if bank.is_success(reply) and re.fullmatch('[A-Za-z0-9_-]{6,48}', ref):
                    return 'approved', ref
                if reply.get(bank.F_RESPONSE, '').strip() == '05' and 'errorcode' not in reply:
                    return 'declined', None
        except (OSError, RuntimeError, TypeError, ValueError, AttributeError):
            pass
        return 'uncertain', None

    def report(self, request, outcome, reference, amount, checkout_id, reason=None, sealed=None):
        data = {'request_id': request, 'outcome': outcome, 'reference': reference}
        if sealed is not None:
            try:
                owner, source = _dpapi(sealed, decrypt=True).decode('ascii').split('|', 1)
            except (OSError, AttributeError, ValueError, TypeError):
                return {'state': 'review'}
            if owner != request or outcome != 'approved' or not valid_refund_id(source, reference):
                return {'state': 'review'}
            data['universal_id'] = source
        try:
            result = self.remote('acquiring', data)
        except urllib.error.HTTPError as error:
            failure('acquiring', 'crm_http', {'request_id': request}, error)
            # Even 409/422 here is after a possible debit. Never suggest a new purchase.
            return {'state': 'unavailable'}
        if (result.get('mode') != 'acquiring' or result.get('provider') is not None
                or (amount is not None and result['amount'] != amount)
                or (checkout_id is not None and (type(result.get('reference')) is not int
                                                 or result['reference'] != checkout_id))):
            return {'state': 'review'}
        if result['state'] not in {
                'approved': {'processing', 'fulfilled', 'review'},
                'declined': {'cancelled'}, 'uncertain': {'review'}}[outcome]:
            return {'state': 'review'}
        with closing(sqlite3.connect(self.journal)) as db, db:
            db.execute('UPDATE operations SET reported=1,refund_source=NULL WHERE request=?', (request,))
            more = db.execute(f"SELECT 1 FROM operations WHERE {SAVED_REPORT} LIMIT 1").fetchone()
        if not more:
            self.recovery_needed.clear()
        if outcome == 'declined' and reason:
            return {**result, 'reason': reason}
        return result

    def reconcile(self, request):
        # A retry may only forward an existing bank result.
        with self.lock, closing(sqlite3.connect(self.journal)) as db:
            row = db.execute('SELECT outcome,reference,amount,checkout_id,reason,refund_source FROM operations WHERE request=? AND reported=0',
                             (request,)).fetchone()
            if row:
                return self.report(request, *row)

    def recover_reports(self, stop):
        """Resume forwarding a known result even if the guest already left the screen."""
        delay = 15
        while not stop.wait(delay):
            if not self.recovery_needed.is_set():
                continue
            result = self.retry_saved()
            delay = min(delay * 2, 120) if result and result['state'] in ('unavailable', 'review') else 15

    def retry_saved(self):
        """Recover after losing the browser session. Never call a payment driver here."""
        request = None
        try:
            with self.lock, closing(sqlite3.connect(self.journal)) as db:
                row = db.execute("SELECT request,outcome,reference,amount,checkout_id,reason,refund_source FROM operations "
                                 f"WHERE {SAVED_REPORT} LIMIT 1").fetchone()
                if not row:
                    self.recovery_needed.clear()
                    return
                request, outcome, reference, amount, checkout_id, reason, sealed = row
                if (type(amount) is not int or amount <= 0 or type(checkout_id) is not int or checkout_id <= 0
                        or (outcome == 'approved' and not re.fullmatch(r'(?!0{12})[0-9]{12}', reference or ''))
                        or (outcome != 'approved' and reference is not None)):
                    return {'state': 'review'}
                status = self.remote('status', {'request_id': request})
                if (status['mode'] != 'acquiring' or status.get('provider') is not None
                        or status['amount'] != amount or type(status.get('reference')) is not int
                        or status['reference'] != checkout_id):
                    return {'state': 'review'}
                return self.report(request, outcome, reference, amount, checkout_id, reason, sealed)
        except (ValueError, KeyError, TypeError, AttributeError, OSError, HTTPException, sqlite3.Error) as error:
            failure('recovery', 'recovery_error', {'request_id': request}, error)
            return {'state': 'unavailable'}
