# -*- coding: utf-8 -*-
"""معالجات محضر الاستلام: اقتراح أوراق من الأقساط + استيراد CSV/XLSX/لصق بمعاينة.

لا ينشئ أي منهما شيكات؛ الاثنان يضيفان سطورًا للمحضر فقط. الشيك الفعلي يُنشأ عند «تأكيد الاستلام».
"""
import base64
import csv
import hashlib
import io
import json
import re
from datetime import date, datetime

from odoo import api, fields, models, Command, _
from odoo.exceptions import UserError

from ..models.common import join_list

from ..models.fileparse import (
    MAX_FILE_BYTES, MAX_ROWS, norm_header as _norm_header, to_text as _to_text, parse_amount as _parse_amount,
    parse_date as _parse_date, csv_rows as _csv_rows_fn, xlsx_rows as _xlsx_rows_fn, decode_text as _decode_text,
)

# عنوان العمود (بعد التطبيع) ← المفتاح القياسي
HEADERS = {
    'cheque_number': ('رقم الشيك', 'رقم', 'chequenumber', 'chequeno', 'number', 'no', 'checknumber'),
    'cheque_date': ('تاريخ الشيك', 'تاريخ', 'chequedate', 'date', 'تاريخالاستحقاقالمكتوب'),
    'amount': ('القيمة', 'المبلغ', 'قيمةالشيك', 'amount', 'value'),
    'bank': ('البنك', 'البنكالمسحوبعليه', 'bank', 'draweebank'),
    'branch': ('الفرع', 'branch'),
    'account': ('حسابالساحب', 'رقمحسابالساحب', 'الحساب', 'account', 'drawerAccountNo'.lower(), 'draweraccount'),
    'drawer': ('الساحب', 'اسمالساحب', 'drawer', 'drawername'),
    'payee': ('المستفيد', 'المستفيدالمكتوب', 'payee'),
    'agreed_date': ('موعدالتقديم', 'موعدالتقديمالمتفقعليه', 'agreeddate'),
    'purpose': ('الغرض', 'purpose'),
    'payment_kind': ('نوع الشيك', 'النوع', 'paymentkind', 'chequekind', 'kind'),
    'guarantee_note': ('بيانالضمان', 'سببالضمان', 'guaranteenote'),
    'obligation': ('الالتزام', 'رقمالالتزام', 'القسط', 'obligation', 'obligationid'),
    'alloc_amount': ('مبلغالتخصيص', 'allocamount', 'allocationamount'),
    'note': ('ملاحظات', 'ملاحظة', 'note', 'notes'),
}
DEFAULT_ORDER = ['cheque_number', 'cheque_date', 'amount', 'bank', 'account', 'drawer', 'obligation', 'alloc_amount']
REQUIRED = ('cheque_number', 'cheque_date', 'amount')

HEADER_LOOKUP = {}
for _key, _aliases in HEADERS.items():
    for _a in _aliases:
        HEADER_LOOKUP[_norm_header(_a)] = _key


class OctaChequeReceiptSuggest(models.TransientModel):
    _name = 'octa.cheque.receipt.suggest'
    _description = 'Suggest Cheques from Installments'

    batch_id = fields.Many2one('octa.cheque.receipt.batch', required=True, ondelete='cascade', string='Receipt')
    company_id = fields.Many2one(related='batch_id.company_id')
    currency_id = fields.Many2one(related='batch_id.currency_id')
    partner_id = fields.Many2one(related='batch_id.partner_id')
    source_kind = fields.Selection(selection='_selection_source_kind', string='Obligation Type')
    group_filter = fields.Char(string='Contract / Reference Contains')
    date_from = fields.Date(string='Due From')
    date_to = fields.Date(string='Due To')
    only_uncovered = fields.Boolean(string='Not Covered by Cheques Only', default=True)
    grouping = fields.Selection([
        ('per_obligation', 'A suggested cheque for each installment'),
        ('single', 'One cheque covering all the selected installments'),
    ], string='Suggestion Method', default='per_obligation', required=True)
    single_date = fields.Date(string='Date of the Single Cheque', help='If left empty, the latest due date of the selected installments is suggested.')
    line_ids = fields.One2many('octa.cheque.receipt.suggest.line', 'wizard_id', string='Candidate Installments',
                               compute='_compute_lines', store=True, readonly=False)

    @api.model
    def _selection_source_kind(self):
        return self.env['octa.cheque.obligation']._fields['source_kind']._description_selection(self.env)

    def _candidate_domain(self):
        b = self.batch_id
        dom = [('company_id', '=', b.company_id.id), ('currency_id', '=', b.currency_id.id),
               ('direction', '=', 'receivable'), ('state', '=', 'open'),
               ('partner_id.commercial_partner_id', '=', b.partner_id.commercial_partner_id.id)]
        if self.source_kind:
            dom.append(('source_kind', '=', self.source_kind))
        if self.date_from:
            dom.append(('due_date', '>=', self.date_from))
        if self.date_to:
            dom.append(('due_date', '<=', self.date_to))
        if self.group_filter:
            dom.append(('source_group', 'ilike', self.group_filter))
        if self.only_uncovered:
            dom.append(('amount_uncovered', '>', 0))
        return dom

    @api.depends('batch_id', 'source_kind', 'group_filter', 'date_from', 'date_to', 'only_uncovered')
    def _compute_lines(self):
        Ob = self.env['octa.cheque.obligation']
        for rec in self:
            cmds = [Command.clear()]
            if rec.batch_id:
                pending = {}
                for l in rec.batch_id.line_ids.filtered(lambda x: x.state in ('suggested', 'entered')):
                    for al in l.alloc_ids:
                        pending[al.obligation_id.id] = pending.get(al.obligation_id.id, 0.0) + al.amount
                for ob in Ob.search(rec._candidate_domain(), order='due_date, id', limit=500):
                    base = ob.amount_uncovered if rec.only_uncovered else ob.amount_open
                    rest = base - pending.get(ob.id, 0.0)
                    if rest <= 0:
                        continue
                    cmds.append(Command.create({
                        'obligation_id': ob.id, 'selected': True, 'amount': rest, 'cheque_date': ob.due_date,
                    }))
            rec.line_ids = cmds

    def action_add(self):
        self.ensure_one()
        batch = self.batch_id
        batch._check_editable()
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        sel = self.line_ids.filtered(lambda l: l.selected and l.amount > 0)
        if not sel:
            raise UserError(_('Select at least one installment with an amount greater than zero.'))
        for l in sel:
            if l.amount > max(l.obligation_id.amount_open, 0.0) + 1e-9:
                raise UserError(_('The suggested amount of installment "%s" exceeds what is still due.', l.obligation_id.name))
        Line = self.env['octa.cheque.receipt.batch.line']
        vals_list = []
        if self.grouping == 'single':
            dates = [l.cheque_date or l.obligation_id.due_date for l in sel if (l.cheque_date or l.obligation_id.due_date)]
            vals_list.append({
                'batch_id': batch.id, 'amount': sum(sel.mapped('amount')),
                'cheque_date': self.single_date or (max(dates) if dates else False),
                'alloc_ids': [Command.create({'obligation_id': l.obligation_id.id, 'amount': l.amount,
                                              'suggested': True}) for l in sel],
            })
        else:
            for l in sel:
                vals_list.append({
                    'batch_id': batch.id, 'amount': l.amount,
                    'cheque_date': l.cheque_date or l.obligation_id.due_date,
                    'alloc_ids': [Command.create({'obligation_id': l.obligation_id.id, 'amount': l.amount,
                                                  'suggested': True})],
                })
        Line.create(vals_list)
        batch.scope_obligation_ids = [Command.link(o.id) for o in sel.obligation_id]
        return {'type': 'ir.actions.act_window_close'}


class OctaChequeReceiptSuggestLine(models.TransientModel):
    _name = 'octa.cheque.receipt.suggest.line'
    _description = 'Installment Candidate for the Suggestion'
    _order = 'due_date, id'

    wizard_id = fields.Many2one('octa.cheque.receipt.suggest', required=True, ondelete='cascade', string='Wizard')
    currency_id = fields.Many2one(related='wizard_id.currency_id')
    obligation_id = fields.Many2one('octa.cheque.obligation', string='Obligation', required=True, ondelete='cascade')
    source_kind = fields.Selection(related='obligation_id.source_kind', string='Type')
    source_group = fields.Char(related='obligation_id.source_group', string='Contract / Group')
    due_date = fields.Date(related='obligation_id.due_date', string='Due Date')
    open_amount = fields.Monetary(related='obligation_id.amount_open', currency_field='currency_id',
                                  string='Remaining')
    uncovered = fields.Monetary(related='obligation_id.amount_uncovered', currency_field='currency_id',
                                string='Uncovered')
    selected = fields.Boolean(string='Selection', default=True)
    amount = fields.Monetary(string='Suggested Cheque Amount', currency_field='currency_id')
    cheque_date = fields.Date(string='Suggested Cheque Date')


class OctaChequeReceiptImport(models.TransientModel):
    _name = 'octa.cheque.receipt.import'
    _description = 'Import cheques into a receipt'

    batch_id = fields.Many2one('octa.cheque.receipt.batch', required=True, ondelete='cascade', string='Receipt')
    company_id = fields.Many2one(related='batch_id.company_id')
    currency_id = fields.Many2one(related='batch_id.currency_id')
    partner_id = fields.Many2one(related='batch_id.partner_id')
    source = fields.Selection([('file', 'CSV / XLSX File'), ('paste', 'Paste from Excel')], string='Source',
                              default='file', required=True)
    file = fields.Binary(string='File', attachment=False)
    filename = fields.Char(string='File Name')
    pasted_text = fields.Text(string='Paste the rows here',
                              help='The first row holds the column titles (or none, in this order: cheque number, date, amount, '
                                   'bank, drawer account, drawer, obligation, allocation amount).')
    state = fields.Selection([('upload', 'Source Selection'), ('preview', 'Preview')], default='upload', required=True, string='Status')
    skip_errors = fields.Boolean(string='Import the correct rows only and skip the wrong ones')
    content_hash = fields.Char(readonly=True, string='Content Fingerprint')
    line_ids = fields.One2many('octa.cheque.receipt.import.line', 'wizard_id', string='Preview')
    ok_count = fields.Integer(compute='_compute_counts', string='Correct')
    warn_count = fields.Integer(compute='_compute_counts', string='Warnings')
    error_count = fields.Integer(compute='_compute_counts', string='Errors')
    summary = fields.Text(readonly=True, string='Summary')

    @api.depends('line_ids.status')
    def _compute_counts(self):
        for rec in self:
            rec.ok_count = len(rec.line_ids.filtered(lambda l: l.status == 'ok'))
            rec.warn_count = len(rec.line_ids.filtered(lambda l: l.status == 'warn'))
            rec.error_count = len(rec.line_ids.filtered(lambda l: l.status == 'error'))

    def action_download_template(self):
        return {'type': 'ir.actions.act_url', 'target': 'self',
                'url': '/octa_cheque_management/static/src/receipt_import_template%s.csv'
                       % ('_ar' if (self.env.lang or '').startswith('ar') else '')}

    # ── قراءة المصدر ─────────────────────────────────────────────────
    def _raw_rows(self):
        """يرجع (rows, content_bytes) حيث rows قائمة قوائم قيم."""
        self.ensure_one()
        if self.source == 'paste':
            text = (self.pasted_text or '').strip('\n')
            if not text.strip():
                raise UserError(_('Paste the rows first.'))
            return self._csv_rows(text), text.encode('utf-8')
        if not self.file:
            raise UserError(_('Choose a CSV or XLSX file.'))
        data = base64.b64decode(self.file)
        if len(data) > MAX_FILE_BYTES:
            raise UserError(_('The file is larger than the allowed limit (%s MB).', MAX_FILE_BYTES // (1024 * 1024)))
        name = (self.filename or '').lower()
        if name.endswith('.xlsx') or data[:2] == b'PK':
            return self._xlsx_rows(data), data
        if name.endswith('.xls'):
            raise UserError(_('The old xls format is not supported; save the file as xlsx or csv.'))
        return self._csv_rows(_decode_text(data)), data

    @staticmethod
    def _csv_rows(text):
        return _csv_rows_fn(text)

    @staticmethod
    def _xlsx_rows(data):
        return _xlsx_rows_fn(data, MAX_ROWS)

    def _header_map(self, rows):
        """يرجع (map: index->key, start_row, warnings)."""
        first = rows[0]
        mapping = {}
        for idx, cell in enumerate(first):
            key = HEADER_LOOKUP.get(_norm_header(cell))
            if key and key not in mapping.values():
                mapping[idx] = key
        if len(mapping) >= 2 and all(k in mapping.values() for k in REQUIRED):
            unknown = [str(c) for i, c in enumerate(first) if i not in mapping and str(c or '').strip()]
            return mapping, 1, ([_('Unknown columns were ignored: %s', join_list(self.env, unknown))] if unknown else [])
        if len(mapping) >= 2:
            missing = [k for k in REQUIRED if k not in mapping.values()]
            raise UserError(_('Missing required columns: %s', join_list(self.env, missing)))
        return {i: k for i, k in enumerate(DEFAULT_ORDER) if i < len(first)}, 0, [
            _('No title row was detected; the default order of the columns was used.')]

    # ── المعاينة ─────────────────────────────────────────────────────
    def action_preview(self):
        self.ensure_one()
        batch = self.batch_id
        batch._check_editable()
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        rows, content = self._raw_rows()
        if len(rows) > MAX_ROWS:
            raise UserError(_('The number of rows exceeds the limit (%s).', MAX_ROWS))
        digest = hashlib.sha256(content).hexdigest()
        if digest in (batch.import_hashes or '').split():
            raise UserError(_('This file/text was already imported in this receipt; it will not be applied again.'))
        mapping, start, notes = self._header_map(rows)
        parsed = []
        for n, row in enumerate(rows[start:], start=start + 1):
            rec = {'row': n}
            for idx, key in mapping.items():
                rec[key] = row[idx] if idx < len(row) else None
            parsed.append(rec)
        groups = self._group_rows(parsed)
        cmds = [Command.clear()]
        for g in groups:
            cmds.append(Command.create(self._evaluate_group(g)))
        self.write({'line_ids': cmds, 'state': 'preview', 'content_hash': digest,
                    'summary': '\n'.join(notes)})
        return self._reopen()

    def _reopen(self):
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id, 'view_mode': 'form',
                'target': 'new', 'name': _('Import Cheques from a File')}

    def action_back(self):
        self.write({'state': 'upload', 'line_ids': [Command.clear()]})
        return self._reopen()

    @staticmethod
    def _group_key(rec):
        num = _to_text(rec.get('cheque_number')).replace(' ', '').upper()
        return (num, _to_text(rec.get('bank')).lower(), _to_text(rec.get('account')).replace(' ', ''))

    def _group_rows(self, parsed):
        groups, order = {}, []
        for rec in parsed:
            key = self._group_key(rec)
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(rec)
        return [groups[k] for k in order]

    def _resolve_bank(self, text):
        text = _to_text(text)
        if not text:
            return self.env['res.bank'], None
        Bank = self.env['res.bank']
        bank = Bank.search([('name', '=ilike', text)], limit=2)
        if not bank:
            bank = Bank.search(['|', ('bic', '=ilike', text), ('name', 'ilike', text)], limit=2)
        if len(bank) == 1:
            return bank, None
        return Bank, _('Bank "%s" is unknown or matches several banks (it will be left empty and the value kept in the note)', text)

    def _resolve_drawer(self, text):
        text = _to_text(text)
        if not text:
            return self.env['res.partner'], ''
        partner = self.env['res.partner'].search([('name', '=ilike', text), ('company_id', 'in', (False, self.company_id.id))], limit=2)
        if len(partner) == 1:
            return partner, partner.name
        return self.env['res.partner'], text

    def _resolve_obligation(self, text, candidates):
        text = _to_text(text)
        if not text:
            return None, None
        if text.isdigit():
            ob = candidates.filtered(lambda o: o.id == int(text))
            if ob:
                return ob, None
        exact = candidates.filtered(lambda o: (o.name or '').lower() == text.lower())
        if len(exact) == 1:
            return exact, None
        part = candidates.filtered(lambda o: text.lower() in (o.name or '').lower()
                                   or text.lower() in (o.source_group or '').lower())
        if len(part) == 1:
            return part, None
        if not part and not exact:
            return None, _('Obligation "%s" is not one of the open installments of the customer', text)
        return None, _('Obligation "%s" matches more than one installment; use the obligation number', text)

    def _evaluate_group(self, group):
        """يحوّل مجموعة صفوف (شيك واحد) إلى سطر معاينة بحالة ورسالة وحمولة JSON."""
        batch = self.batch_id
        first = group[0]
        errors, warns = [], []
        rows_txt = join_list(self.env, [str(g['row']) for g in group])
        number = _to_text(first.get('cheque_number'))
        cdate = _parse_date(first.get('cheque_date'))
        amount = _parse_amount(first.get('amount'))
        if not number:
            errors.append(_('Empty cheque number'))
        if isinstance(first.get('cheque_number'), (int, float)):
            warns.append(_('The cheque number is numeric in the file and may lose its leading zeros; make the column text'))
        if not cdate:
            errors.append(_('Invalid cheque date'))
        if not amount or amount <= 0:
            errors.append(_('Invalid amount'))
        purpose_txt = _to_text(first.get('purpose')).lower()
        purpose = 'guarantee' if purpose_txt in ('ضمان', 'guarantee') else 'payment'
        if purpose_txt and purpose_txt not in ('ضمان', 'guarantee', 'سداد', 'payment'):
            errors.append(_('Purpose "%s" is unknown (settlement / guarantee)', purpose_txt))
        kind_txt = _to_text(first.get('payment_kind')).lower()
        kind = 'advance' if kind_txt in ('دفعة مقدمة', 'دفعه مقدمه', 'مقدمة', 'مقدم', 'advance', 'advance payment') else 'obligation'
        if kind_txt and kind == 'obligation' and kind_txt not in ('سداد التزامات', 'التزامات', 'التزام', 'obligation', 'obligation settlement'):
            errors.append(_('Cheque type "%s" is unknown (obligation settlement / advance payment)', kind_txt))
        if kind == 'advance' and purpose == 'guarantee':
            errors.append(_('A guarantee cheque cannot be an advance payment'))
        bank, bank_warn = self._resolve_bank(first.get('bank'))
        if bank_warn:
            warns.append(bank_warn)
        drawer, drawer_name = self._resolve_drawer(first.get('drawer'))
        agreed = _parse_date(first.get('agreed_date')) if first.get('agreed_date') else None
        # تعارض بين صفوف نفس الشيك
        for other in group[1:]:
            for key in ('cheque_date', 'amount'):
                a, b = first.get(key), other.get(key)
                if b not in (None, '') and _to_text(a) != _to_text(b):
                    if key == 'cheque_date' and _parse_date(a) == _parse_date(b):
                        continue
                    if key == 'amount' and _parse_amount(a) == _parse_amount(b):
                        continue
                    errors.append(_('The cheque data conflicts between rows (%s)', key))
        # التخصيصات
        cands = self.env['octa.cheque.obligation'].search([
            ('company_id', '=', batch.company_id.id), ('currency_id', '=', batch.currency_id.id),
            ('direction', '=', 'receivable'), ('state', '=', 'open'),
            ('partner_id.commercial_partner_id', '=', batch.partner_id.commercial_partner_id.id)])
        allocs, allocated = [], 0.0
        for g in group:
            if not _to_text(g.get('obligation')):
                continue
            ob, ob_err = self._resolve_obligation(g.get('obligation'), cands)
            if ob_err:
                errors.append(ob_err)
                continue
            if purpose == 'guarantee':
                errors.append(_('A guarantee cheque is not allocated to obligations'))
                continue
            amt = _parse_amount(g.get('alloc_amount')) if _to_text(g.get('alloc_amount')) else None
            if amt is None:
                amt = min((amount or 0.0) - allocated, max(ob.amount_uncovered, 0.0))
            if amt <= 0:
                errors.append(_('Obligation "%s" does not need coverage, or nothing is left of the cheque to allocate to it', ob.name))
                continue
            allocated += amt
            allocs.append([ob.id, amt])
        if amount and allocated > amount + 1e-9:
            errors.append(_('The allocations total exceeds the cheque amount'))
        if purpose == 'payment' and kind != 'advance' and amount and not allocs:
            warns.append(_('Not allocated to installments (it will stay unallocated)'))
        elif purpose == 'payment' and kind != 'advance' and amount and allocated < amount - 1e-9:
            warns.append(_('%s of the cheque amount is not allocated', amount - allocated))
        # تكرار مع سطور المحضر الحالية
        key = (number.upper(), bank.id, _to_text(first.get('account')).replace(' ', '').upper())
        for ex in batch.line_ids.filtered(lambda l: l.state != 'cancelled'):
            if (ex.cheque_number or '').strip().upper() == key[0] and ex.drawee_bank_id.id == key[1] \
                    and (ex.sudo().drawer_account_no or '').replace(' ', '').upper() == key[2]:
                errors.append(_('The cheque is already in the lines of the receipt'))
                break
        payload = {
            'purpose': purpose, 'payment_kind': kind, 'guarantee_note': _to_text(first.get('guarantee_note')),
            'cheque_number': number, 'cheque_date': fields.Date.to_string(cdate) if cdate else False,
            'amount': amount or 0.0, 'agreed_date': fields.Date.to_string(agreed) if agreed else False,
            'bank_id': bank.id or False, 'branch': _to_text(first.get('branch')),
            'account': _to_text(first.get('account')), 'drawer_id': drawer.id or False, 'drawer_name': drawer_name,
            'payee': _to_text(first.get('payee')),
            'note': ' | '.join(filter(None, [
                _to_text(first.get('note')),
                (_('Bank in the file: %s', _to_text(first.get('bank'))) if bank_warn else '')])),
            'allocs': allocs,
        }
        status = 'error' if errors else ('warn' if warns else 'ok')
        return {
            'row_ref': rows_txt, 'status': status, 'message': join_list(self.env, errors + warns, ';'),
            'cheque_number': number, 'cheque_date': cdate, 'amount': amount or 0.0,
            'bank_text': bank.name or _to_text(first.get('bank')),
            'alloc_text': join_list(self.env, [
                '%s: %s' % (self.env['octa.cheque.obligation'].browse(a[0]).display_name, a[1]) for a in allocs]),
            'payload': json.dumps(payload, ensure_ascii=False),
        }

    # ── التطبيق ──────────────────────────────────────────────────────
    def action_apply(self):
        self.ensure_one()
        batch = self.batch_id
        batch._check_editable()
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        batch._lock_rows()
        if self.state != 'preview':
            raise UserError(_('Preview the file first.'))
        if self.content_hash and self.content_hash in (batch.import_hashes or '').split():
            raise UserError(_('This file was already imported in this receipt.'))
        if self.error_count and not self.skip_errors:
            raise UserError(_('There are %s rows/groups with errors. Correct the file and preview again, or tick "Import the correct rows only".',
                              self.error_count))
        good = self.line_ids.filtered(lambda l: l.status in ('ok', 'warn'))
        if not good:
            raise UserError(_('There are no correct rows to import.'))
        vals_list = []
        for l in good:
            p = json.loads(l.payload)
            vals_list.append({
                'batch_id': batch.id, 'purpose': p['purpose'], 'guarantee_note': p['guarantee_note'] or False,
                'payment_kind': p.get('payment_kind') or 'obligation',
                'cheque_number': p['cheque_number'], 'cheque_date': p['cheque_date'], 'amount': p['amount'],
                'agreed_date': p['agreed_date'] or False, 'drawee_bank_id': p['bank_id'] or False,
                'drawee_branch': p['branch'] or False, 'drawer_account_no': p['account'] or False,
                'drawer_id': p['drawer_id'] or False, 'drawer_name': p['drawer_name'] or False,
                'payee_name': p['payee'] or False, 'note': p['note'] or False,
                'alloc_ids': [Command.create({'obligation_id': a[0], 'amount': a[1]}) for a in p['allocs']],
            })
        lines = self.env['octa.cheque.receipt.batch.line'].create(vals_list)
        batch.scope_obligation_ids = [Command.link(a.obligation_id.id) for a in lines.alloc_ids]
        batch.sudo().write({'import_hashes': ((batch.import_hashes or '') + '\n' + (self.content_hash or '')).strip()})
        batch.message_post(body=_('%(n)s cheques imported from %(src)s%(sk)s.', n=len(lines),
                                  src=self.filename or _('Pasted Text'),
                                  sk=(_(' (%s wrong rows were skipped)', self.error_count) if self.error_count else '')))
        return {'type': 'ir.actions.act_window_close'}


class OctaChequeReceiptImportLine(models.TransientModel):
    _name = 'octa.cheque.receipt.import.line'
    _description = 'Import Preview Line'
    _order = 'id'

    wizard_id = fields.Many2one('octa.cheque.receipt.import', required=True, ondelete='cascade', string='Wizard')
    currency_id = fields.Many2one(related='wizard_id.currency_id')
    row_ref = fields.Char(string='Rows')
    status = fields.Selection([('ok', 'Correct'), ('warn', 'Warning'), ('error', 'Error')], string='Result')
    message = fields.Text(string='Notes')
    cheque_number = fields.Char(string='Cheque Number')
    cheque_date = fields.Date(string='Date')
    amount = fields.Monetary(string='Amount', currency_field='currency_id')
    bank_text = fields.Char(string='Bank')
    alloc_text = fields.Char(string='Allocation')
    payload = fields.Text(string='Data')
