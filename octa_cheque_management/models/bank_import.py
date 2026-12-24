# -*- coding: utf-8 -*-
"""استيراد نتائج التحصيل من ملف البنك: معاينة ← مطابقة ← اعتماد.

* لا تكامل بنكي (API) ولا بيانات اعتماد: الملف يُحمَّل يدويًا (CSV / XLSX / لصق من Excel).
* المعاينة لا تغيّر أي شيك. الاعتماد يمر على نفس دوال التحصيل / الرفض التي تحرسها مصفوفة الانتقالات والصلاحيات.
* لا يُؤكَّد صف بالاعتماد على رقم الشيك وحده: يلزم رقم + قيمة + تقديم قائم لدى نفس البنك (ودفتر الحساب إن حُدد)، وحساب
  الساحب إن توافر في الملف وفي الشيك. الصفوف الملتبسة أو المتعارضة تبقى «غير مطابقة» لتُراجع يدويًا.
* لا إعادة تطبيق: (١) نفس الملف لنفس البنك مرفوض (بصمة SHA-256)، (٢) نفس الواقعة (رقم + قيمة + نتيجة + تاريخ + مرجع)
  لا تُطبَّق مرتين حتى لو جاءت في ملف آخر، (٣) الشيك المحصَّل أو المرفوض لم يعد «قيد التحصيل» فيُرفض صف التكرار.
"""
import base64
import hashlib

from odoo import api, fields, models, Command, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare

from .common import norm_number, engine, in_engine, join_list, field_labels
from .fileparse import (
    MAX_ROWS, norm_header, to_text, parse_amount, parse_date, csv_rows, read_file_rows,
)

BANK_HEADERS = {
    'cheque_number': ('رقم الشيك', 'رقم', 'chequenumber', 'chequeno', 'number', 'no', 'checknumber'),
    'amount': ('القيمة', 'المبلغ', 'قيمة الشيك', 'amount', 'value'),
    'result': ('النتيجة', 'الحالة', 'حالة الشيك', 'status', 'result'),
    'result_date': ('تاريخ النتيجة', 'تاريخ التحصيل', 'تاريخ التسوية', 'تاريخ', 'date', 'value date', 'result date'),
    'bank_ref': ('مرجع البنك', 'المرجع', 'رقم العملية', 'reference', 'ref', 'bank ref'),
    'reason': ('السبب', 'سبب الرفض', 'سبب الارتداد', 'reason', 'remarks'),
    'account': ('حساب الساحب', 'رقم حساب الساحب', 'الحساب', 'account', 'drawer account'),
    'fees': ('مصاريف', 'المصاريف', 'عمولة', 'العمولة', 'fees', 'charges'),
}
BANK_LOOKUP = {}
for _key, _aliases in BANK_HEADERS.items():
    for _alias in _aliases:
        BANK_LOOKUP[norm_header(_alias)] = _key
BANK_REQUIRED = ('cheque_number', 'amount', 'result', 'result_date')
BANK_DEFAULT_ORDER = ['cheque_number', 'amount', 'result', 'result_date', 'bank_ref', 'reason', 'account', 'fees']

COLLECTED_WORDS = {norm_header(w) for w in (
    'محصل', 'محصّل', 'تم التحصيل', 'تحصيل', 'مدفوع', 'تم الدفع', 'paid', 'collected', 'cleared', 'honoured', 'honored')}
REJECTED_WORDS = {norm_header(w) for w in (
    'مرتد', 'مرتجع', 'مرفوض', 'رفض', 'ارتداد', 'returned', 'rejected', 'bounced', 'unpaid', 'dishonoured',
    'dishonored')}

LINE_STATUS = [
    ('matched', 'Matched'), ('ambiguous', 'Ambiguous'), ('conflict', 'Conflicting'), ('unmatched', 'Unmatched'),
    ('error', 'Error'), ('applied', 'Approved'), ('duplicate', 'Duplicate'), ('skipped', 'Excluded'),
]


def _strip_zeros(number):
    return norm_number(number).lstrip('0')


class OctaChequeBankImport(models.Model):
    _name = 'octa.cheque.bank.import'
    _description = 'Import Collection Results from the Bank'
    _inherit = ['mail.thread']
    _order = 'id desc'
    _check_company_auto = True

    name = fields.Char(string='Number', default='/', readonly=True, copy=False, index=True)
    company_id = fields.Many2one('res.company', string='Company', required=True, index=True,
                                 default=lambda s: s.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id', string='Currency')
    bank_id = fields.Many2one('res.bank', string='Collecting Bank', required=True, tracking=True)
    journal_id = fields.Many2one('account.journal', string='Company Account (optional)', check_company=True,
                                 domain="[('type', '=', 'bank')]",
                                 help='If set, matching is limited to the presentations made on this account.')
    source = fields.Selection([('file', 'CSV / XLSX File'), ('paste', 'Paste from Excel')], string='Source',
                              default='file', required=True)
    file = fields.Binary(string='File', attachment=True, copy=False)
    filename = fields.Char(string='File Name', copy=False)
    pasted_text = fields.Text(string='Paste the rows here', copy=False,
                              help='The first row holds the column titles: cheque number, amount, result (collected / bounced), '
                                   'result date, bank reference, reason, drawer account, charges.')
    file_hash = fields.Char(string='Content Fingerprint', readonly=True, copy=False, index=True)
    state = fields.Selection([('draft', 'New'), ('previewed', 'Preview Ready'), ('applied', 'Approved'),
                              ('cancelled', 'Cancelled')], string='Status', default='draft', required=True,
                             tracking=True, index=True)
    line_ids = fields.One2many('octa.cheque.bank.import.line', 'import_id', string='Rows')
    note = fields.Text(string='Notes')
    summary = fields.Text(string='Preview Summary', readonly=True, copy=False)
    applied_by_id = fields.Many2one('res.users', string='Approved by', readonly=True, copy=False)
    applied_date = fields.Datetime(string='Approval Date', readonly=True, copy=False)
    n_total = fields.Integer(string='Number of Rows', compute='_compute_counts')
    n_matched = fields.Integer(string='Matched', compute='_compute_counts')
    n_problem = fields.Integer(string='Unmatched / ambiguous / conflicting / error', compute='_compute_counts')
    n_applied = fields.Integer(string='Approved', compute='_compute_counts')
    n_duplicate = fields.Integer(string='Duplicate', compute='_compute_counts')

    _unique_file = models.UniqueIndex(
        "(company_id, bank_id, file_hash) WHERE state <> 'cancelled' AND file_hash IS NOT NULL",
        'This file was already imported for the same bank.')

    @api.depends('line_ids.status')
    def _compute_counts(self):
        for rec in self:
            lines = rec.line_ids
            rec.n_total = len(lines)
            rec.n_matched = len(lines.filtered(lambda l: l.status == 'matched'))
            rec.n_problem = len(lines.filtered(lambda l: l.status in ('ambiguous', 'conflict', 'unmatched', 'error')))
            rec.n_applied = len(lines.filtered(lambda l: l.status == 'applied'))
            rec.n_duplicate = len(lines.filtered(lambda l: l.status == 'duplicate'))

    # ── CRUD ─────────────────────────────────────────────────────────
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals.get('name') == '/':
                company = self.env['res.company'].browse(vals.get('company_id') or self.env.company.id)
                vals['name'] = self.env['octa.cheque.settings']._sequence_for(
                    'octa.cheque.bank.import', company).next_by_id()
        return super().create(vals_list)

    def write(self, vals):
        if not in_engine():
            locked = {'bank_id', 'journal_id', 'company_id', 'file', 'filename', 'pasted_text', 'source'}
            if 'state' in vals or 'file_hash' in vals:
                raise UserError(_('The status and the fingerprint change with the action buttons only.'))
            for rec in self:
                if rec.state in ('applied', 'cancelled') and locked & set(vals):
                    raise UserError(_('An import cannot be changed after it is approved or cancelled.'))
        return super().write(vals)

    def unlink(self):
        for rec in self:
            if rec.state not in ('draft', 'cancelled'):
                raise UserError(_('An import cannot be deleted after the preview / approval; it is cancelled.'))
        return super().unlink()

    # ── مساعدات ──────────────────────────────────────────────────────
    def _lock_row(self):
        import psycopg2.errors
        try:
            with self.env.cr.savepoint(flush=False):
                self.env.cr.execute('SELECT id FROM octa_cheque_bank_import WHERE id IN %s FOR UPDATE NOWAIT',
                                    (tuple(self.ids),))
        except psycopg2.errors.LockNotAvailable:
            raise UserError(_('The import is being processed by another operation. Try again in a moment.'))
        self.invalidate_recordset()

    def _raw_rows(self):
        self.ensure_one()
        if self.source == 'paste':
            text = (self.pasted_text or '').strip('\n')
            if not text.strip():
                raise UserError(_('Paste the rows first.'))
            return csv_rows(text), text.encode('utf-8')
        if not self.file:
            raise UserError(_('Choose a CSV or XLSX file.'))
        data = base64.b64decode(self.file)
        return read_file_rows(data, self.filename), data

    def _header_map(self, rows):
        first = rows[0]
        mapping = {}
        for idx, cell in enumerate(first):
            key = BANK_LOOKUP.get(norm_header(cell))
            if key and key not in mapping.values():
                mapping[idx] = key
        if len(mapping) >= 2 and all(k in mapping.values() for k in BANK_REQUIRED):
            unknown = [str(c) for i, c in enumerate(first) if i not in mapping and str(c or '').strip()]
            return mapping, 1, ([_('Unknown columns were ignored: %s', join_list(self.env, unknown))] if unknown else [])
        if len(mapping) >= 2:
            missing = [k for k in BANK_REQUIRED if k not in mapping.values()]
            raise UserError(_('Missing required columns: %s', join_list(self.env, missing)))
        return {i: k for i, k in enumerate(BANK_DEFAULT_ORDER) if i < len(first)}, 0, [
            _('No title row was detected; the default order of the columns was used.')]

    @staticmethod
    def _result_of(text):
        key = norm_header(text)
        if key in COLLECTED_WORDS:
            return 'collected'
        if key in REJECTED_WORDS:
            return 'rejected'
        return None

    @staticmethod
    def _event_key(company, bank, number, amount, result, result_date, bank_ref):
        raw = '|'.join([str(company.id), str(bank.id), _strip_zeros(number), '%.2f' % (amount or 0.0), result or '',
                        str(result_date or ''), (bank_ref or '').strip().upper()])
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()

    # ── المطابقة ─────────────────────────────────────────────────────
    def _presented_here(self, cheque):
        """التقديم القائم لدى نفس البنك (ودفتر الحساب إن حُدد)؛ وإلا فارغ."""
        self.ensure_one()
        if cheque.state != 'open' or cheque.custody_type != 'bank' or cheque.bank_position != 'presented':
            return self.env['octa.cheque.attempt']
        att = cheque.attempt_ids.filtered(lambda a: a.state == 'presented')[:1]
        if not att or att.collecting_bank_id != self.bank_id:
            return self.env['octa.cheque.attempt']
        if self.journal_id and att.journal_id != self.journal_id:
            return self.env['octa.cheque.attempt']
        return att

    def _match(self, number, amount, account, result=None, result_date=None):
        """يرجع dict(status, message, cheque, attempt). لا يكتب شيئًا."""
        self.ensure_one()
        out = {'status': 'unmatched', 'message': '', 'cheque': self.env['octa.cheque'], 'attempt': self.env['octa.cheque.attempt']}
        stripped = _strip_zeros(number)
        if not stripped:
            out.update(status='error', message=_('The cheque number is empty.'))
            return out
        found = self.env['octa.cheque'].search([
            ('company_id', '=', self.company_id.id), ('direction', '=', 'in'), ('state', '!=', 'cancelled'),
            ('cheque_number', 'ilike', stripped)]).filtered(lambda c: _strip_zeros(c.cheque_number) == stripped)
        if not found:
            out['message'] = _('There is no incoming cheque with this number.')
            return out
        presented = found.filtered(lambda c: self._presented_here(c))
        if not presented:
            ch = found[:1]
            out['message'] = _('Cheque %(n)s exists but has no open presentation at %(b)s (status: %(s)s, location: %(p)s).',
                               n=ch.name, b=self.bank_id.name, s=dict(ch._fields['state']._description_selection(self.env)).get(ch.state),
                               p=ch.place_text)
            return out
        exact_num = presented.filtered(lambda c: norm_number(c.cheque_number) == norm_number(number))
        pool = exact_num or presented
        by_amount = pool.filtered(lambda c: float_compare(c.amount, amount or 0.0,
                                                          precision_rounding=c.currency_id.rounding) == 0)
        acc = norm_number(account)
        by_account = by_amount
        if acc:
            by_account = by_amount.filtered(
                lambda c: not norm_number(c.sudo().drawer_account_no) or norm_number(c.sudo().drawer_account_no) == acc)
        if not by_account:
            ch = pool[:1]
            if by_amount:
                out.update(status='conflict', message=_('The drawer account in the file (%s) differs from the cheque.', account))
            else:
                out.update(status='conflict', message=_(
                    'The amount of cheque %(n)s is %(a)s in the system and %(f)s in the file.', n=ch.name,
                    a=ch.currency_id.format(ch.amount), f=ch.currency_id.format(amount or 0.0)))
            return out
        if len(by_account) > 1:
            out.update(status='ambiguous', message=_('More than one cheque matches: %s. Choose the cheque manually.',
                                                     join_list(self.env, by_account.mapped('name'))))
            return out
        ch = by_account
        att = self._presented_here(ch)
        notes = []
        if not exact_num:
            notes.append(_('Ignoring leading zeros'))
        if acc and not norm_number(ch.sudo().drawer_account_no):
            notes.append(_('The drawer account is not recorded on the cheque, so it cannot be compared'))
        if not acc:
            notes.append(_('The file has no drawer account'))
        if result == 'collected' and result_date and att.presented_date and result_date < att.presented_date:
            out.update(status='error', cheque=ch, attempt=att,
                       message=_('The collection date (%(d)s) is before the presentation date (%(p)s).', d=result_date,
                                 p=att.presented_date))
            return out
        out.update(status='matched', cheque=ch, attempt=att, message=join_list(self.env, notes))
        return out

    # ── المعاينة ─────────────────────────────────────────────────────
    def action_preview(self):
        self.env['octa.cheque']._require_group('accountant')
        for rec in self:
            if rec.state not in ('draft', 'previewed'):
                raise UserError(_('An approved or cancelled import cannot be previewed again.'))
            rec._lock_row()
            rows, content = rec._raw_rows()
            if not rows:
                raise UserError(_('The file is empty.'))
            if len(rows) > MAX_ROWS:
                raise UserError(_('The number of rows exceeds the limit (%s).', MAX_ROWS))
            digest = hashlib.sha256(content).hexdigest()
            same = self.sudo().search([('company_id', '=', rec.company_id.id), ('bank_id', '=', rec.bank_id.id),
                                       ('file_hash', '=', digest), ('state', '!=', 'cancelled'),
                                       ('id', '!=', rec.id)], limit=1)
            if same:
                raise UserError(_('This file was already imported for the same bank (%s); it will not be applied again.', same.name))
            mapping, start, notes = rec._header_map(rows)
            today = fields.Date.context_today(rec)
            seen_keys = {}
            cmds = [Command.clear()]
            for n, row in enumerate(rows[start:], start=start + 1):
                raw = {key: (row[idx] if idx < len(row) else None) for idx, key in mapping.items()}
                vals = rec._line_vals(n, raw, today, seen_keys)
                cmds.append(Command.create(vals))
            with engine():
                rec.sudo().write({'line_ids': cmds, 'state': 'previewed', 'file_hash': digest,
                                  'summary': '\n'.join(notes)})
            rec.invalidate_recordset(['line_ids'])
        return True

    def _line_vals(self, row_no, raw, today, seen_keys):
        self.ensure_one()
        number = to_text(raw.get('cheque_number'))
        amount = parse_amount(raw.get('amount'))
        result = self._result_of(raw.get('result'))
        result_date = parse_date(raw.get('result_date'))
        fees = parse_amount(raw.get('fees')) if to_text(raw.get('fees')) else 0.0
        bank_ref = to_text(raw.get('bank_ref'))
        vals = {
            'row_no': row_no, 'cheque_number': number, 'amount': amount or 0.0, 'result': result,
            'result_text': to_text(raw.get('result')), 'result_date': result_date, 'bank_ref': bank_ref,
            'reason': to_text(raw.get('reason')), 'account_no': to_text(raw.get('account')), 'fees': fees or 0.0,
        }
        errors = []
        if not number:
            errors.append(_('The cheque number is empty.'))
        if not amount or amount <= 0:
            errors.append(_('Invalid amount.'))
        if not result:
            errors.append(_('Result "%s" is unknown (accepted: collected / bounced).', to_text(raw.get('result'))))
        if not result_date:
            errors.append(_('Invalid result date.'))
        elif result_date > today:
            errors.append(_('The result date is in the future.'))
        if fees and fees < 0:
            errors.append(_('The charges cannot be negative.'))
        if errors:
            vals.update(status='error', message=' '.join(errors), selected=False)
            return vals
        key = self._event_key(self.company_id, self.bank_id, number, amount, result, result_date, bank_ref)
        vals['event_key'] = key
        if key in seen_keys:
            vals.update(status='duplicate', selected=False,
                        message=_('The same event is repeated in the file (row %s).', seen_keys[key]))
            return vals
        seen_keys[key] = row_no
        already = self.env['octa.cheque.bank.import.line'].sudo().search_count([
            ('company_id', '=', self.company_id.id), ('event_key', '=', key), ('status', '=', 'applied')])
        if already:
            vals.update(status='duplicate', selected=False,
                        message=_('This event was applied from an earlier import; it will not be repeated.'))
            return vals
        res = self._match(number, amount, vals['account_no'], result, result_date)
        vals.update(status=res['status'], message=res['message'], cheque_id=res['cheque'].id or False,
                    attempt_id=res['attempt'].id or False, selected=res['status'] == 'matched')
        return vals

    # ── الاعتماد ─────────────────────────────────────────────────────
    def action_apply(self):
        self.env['octa.cheque']._require_group('accountant')
        for rec in self:
            rec._lock_row()
            if rec.state not in ('previewed', 'applied'):
                raise UserError(_('Preview the file first.'))
            todo = rec.line_ids.filtered(lambda l: l.selected and l.status in ('matched', 'error'))
            if not todo:
                raise UserError(_('There are no selected rows that can be approved.'))
            for line in todo.sorted('row_no'):
                line._apply_one()
            with engine():
                rec.sudo().write({'state': 'applied', 'applied_by_id': self.env.user.id,
                                  'applied_date': fields.Datetime.now()})
            rec.message_post(body=_('%(a)s of %(t)s rows approved.', a=rec.n_applied, t=rec.n_total))
        return True

    def action_download_template(self):
        return {'type': 'ir.actions.act_url', 'target': 'self',
                'url': '/octa_cheque_management/static/src/bank_import_template%s.csv'
                       % ('_ar' if (self.env.lang or '').startswith('ar') else '')}

    def action_rematch(self):
        """إعادة مطابقة الصفوف غير المعتمدة بموقف الشيكات الحالي (بعد تصحيح موقف شيك، كإعادة تقديمه).

        لا تمس الصفوف المعتمدة أو المكررة ولا أخطاء الملف نفسه (قيمة / نتيجة / تاريخ غير صالح)."""
        self.env['octa.cheque']._require_group('accountant')
        Line = self.env['octa.cheque.bank.import.line'].sudo()
        for rec in self:
            rec._lock_row()
            if rec.state not in ('previewed', 'applied'):
                raise UserError(_('Matching again is possible after the preview only.'))
            todo = rec.line_ids.filtered(
                lambda l: l.event_key and l.status in ('error', 'unmatched', 'conflict', 'ambiguous'))
            if not todo:
                raise UserError(_('There are no rows to match again.'))
            for line in todo.sorted('row_no'):
                dup = Line.search([('company_id', '=', rec.company_id.id), ('event_key', '=', line.event_key),
                                   ('status', '=', 'applied'), ('id', '!=', line.id)], limit=1)
                if dup:
                    line._mark('duplicate', _('This event was applied from an earlier import (%s).', dup.import_id.name),
                               selected=False)
                    continue
                res = rec._match(line.cheque_number, line.amount, line.account_no, line.result, line.result_date)
                with engine():
                    super(OctaChequeBankImportLine, line.sudo()).write({
                        'status': res['status'], 'message': (res['message'] or '')[:500],
                        'cheque_id': res['cheque'].id or False, 'attempt_id': res['attempt'].id or False,
                        'selected': res['status'] == 'matched', 'match_kind': 'auto'})
        return True

    def action_cancel(self):
        self.env['octa.cheque']._require_group('accountant')
        for rec in self:
            if rec.state == 'applied':
                raise UserError(_('An approved import cannot be cancelled; its effects on the cheques are documented by their events.'))
            with engine():
                rec.sudo().write({'state': 'cancelled'})
        return True


class OctaChequeBankImportLine(models.Model):
    _name = 'octa.cheque.bank.import.line'
    _description = 'Bank Result Row'
    _order = 'import_id, row_no'
    _check_company_auto = True

    import_id = fields.Many2one('octa.cheque.bank.import', required=True, ondelete='cascade', index=True, string='Import')
    company_id = fields.Many2one(related='import_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='import_id.currency_id', string='Currency')
    row_no = fields.Integer(string='Row')
    cheque_number = fields.Char(string='Cheque Number (file)')
    amount = fields.Monetary(string='Amount (file)', currency_field='currency_id')
    account_no = fields.Char(string='Drawer Account (file)')
    result = fields.Selection([('collected', 'Collected'), ('rejected', 'Bounced')], string='Result')
    result_text = fields.Char(string='Result as Received')
    result_date = fields.Date(string='Result Date')
    bank_ref = fields.Char(string='Bank Reference')
    reason = fields.Char(string='Reason')
    fees = fields.Monetary(string='Charges', currency_field='currency_id')
    status = fields.Selection(LINE_STATUS, string='Status', default='unmatched', required=True, index=True)
    message = fields.Char(string='Matching Note')
    cheque_id = fields.Many2one('octa.cheque', string='Matched Cheque', check_company=True, ondelete='restrict')
    attempt_id = fields.Many2one('octa.cheque.attempt', string='Presentation', ondelete='restrict')
    selected = fields.Boolean(string='Approve', default=False)
    match_kind = fields.Selection([('auto', 'Automatic'), ('manual', 'Manual')], string='Match Type', default='auto')
    event_key = fields.Char(string='Event Key', index=True, copy=False)
    cheque_amount = fields.Monetary(related='cheque_id.amount', string='Cheque Amount', currency_field='currency_id')
    cheque_place = fields.Char(related='cheque_id.place_text', string='Location of Original')

    @api.model_create_multi
    def create(self, vals_list):
        return super().create(vals_list)

    def write(self, vals):
        if not in_engine():
            allowed = {'selected', 'cheque_id'}
            if set(vals) - allowed:
                raise UserError(_('Import rows cannot be changed except to select them for approval or to choose the matching cheque manually.'))
            for rec in self:
                if rec.status in ('applied', 'duplicate') or rec.import_id.state in ('cancelled',):
                    raise UserError(_('A row that was approved or repeated cannot be changed.'))
            if 'cheque_id' in vals:
                return self._manual_match(vals)
            if vals.get('selected'):
                for rec in self:
                    if rec.status != 'matched':
                        raise UserError(_('Only a matched row can be selected for approval.'))
        return super().write(vals)

    def unlink(self):
        if not in_engine():
            raise UserError(_('Import rows cannot be deleted.'))
        return super().unlink()

    def _manual_match(self, vals):
        """اختيار شيك يدويًا لصف ملتبس / غير مطابق: يخضع لنفس الشروط الصارمة (قيمة + تقديم لدى نفس البنك)."""
        self.env['octa.cheque']._require_group('accountant')
        cheque = self.env['octa.cheque'].browse(vals['cheque_id']) if vals.get('cheque_id') else None
        for rec in self:
            imp = rec.import_id
            if imp.state != 'previewed':
                raise UserError(_('Manual matching is possible before the approval only.'))
            if rec.status not in ('ambiguous', 'conflict', 'unmatched', 'matched'):
                raise UserError(_('The match of a row in status "%s" cannot be changed.', field_labels(self.env, self._name, 'status').get(rec.status)))
            if not cheque:
                new = {'cheque_id': False, 'attempt_id': False, 'status': 'unmatched', 'selected': False,
                       'match_kind': 'auto', 'message': _('The manual match was removed.')}
            else:
                att = imp._presented_here(cheque)
                if cheque.company_id != imp.company_id or cheque.direction != 'in':
                    raise UserError(_('The cheque belongs to another company or is not incoming.'))
                if not att:
                    raise UserError(_('Cheque %s has no open presentation at this bank.', cheque.name))
                if float_compare(cheque.amount, rec.amount, precision_rounding=cheque.currency_id.rounding) != 0:
                    raise UserError(_('The cheque amount %(a)s is not equal to the row amount %(r)s.',
                                      a=cheque.currency_id.format(cheque.amount),
                                      r=cheque.currency_id.format(rec.amount)))
                acc = norm_number(rec.account_no)
                if acc and norm_number(cheque.sudo().drawer_account_no) and norm_number(cheque.sudo().drawer_account_no) != acc:
                    raise UserError(_('The drawer account in the file differs from the cheque.'))
                if rec.result == 'collected' and rec.result_date and att.presented_date \
                        and rec.result_date < att.presented_date:
                    raise UserError(_('The collection date is before the presentation date.'))
                new = {'cheque_id': cheque.id, 'attempt_id': att.id, 'status': 'matched', 'selected': True,
                       'match_kind': 'manual', 'message': _('Manual match with a matching amount and presentation.')}
            with engine():
                super(OctaChequeBankImportLine, rec.sudo()).write(new)
        return True

    def _apply_one(self):
        """يطبّق صفًا واحدًا بإعادة التحقق من موقف الشيك الحالي؛ الفشل يوقف هذا الصف فقط."""
        self.ensure_one()
        imp = self.import_id
        dup = self.sudo().search([('company_id', '=', self.company_id.id), ('event_key', '=', self.event_key),
                                  ('status', '=', 'applied'), ('id', '!=', self.id)], limit=1)
        if dup:
            self._mark('duplicate', _('This event was applied from an earlier import (%s).', dup.import_id.name), selected=False)
            return
        cheque = self.cheque_id
        if not cheque:
            self._mark('error', _('There is no matching cheque.'), selected=False)
            return
        cheque.invalidate_recordset()
        att = imp._presented_here(cheque)
        if not att:
            self._mark('error', _('The position of cheque %s changed since the preview: it is no longer under collection at this bank.', cheque.name),
                       selected=False)
            return
        try:
            with self.env.cr.savepoint():
                if self.result == 'collected':
                    cheque._do_collect(date=self.result_date, ref=self.bank_ref or '', fees=self.fees or 0.0,
                                       fee_note=_('From bank file %s', imp.name) if self.fees else '')
                else:
                    cheque._do_reject(date=self.result_date, ref=self.bank_ref or '',
                                      reason_text=self.reason or _('As received in the bank file'), fees=self.fees or 0.0,
                                      fee_note=_('From bank file %s', imp.name) if self.fees else '')
        except (UserError, ValidationError) as exc:
            self._mark('error', str(exc), selected=False)
            return
        self._mark('applied', _('Applied to %s.', cheque.name), selected=False)

    def _mark(self, status, message, selected=None):
        vals = {'status': status, 'message': (message or '')[:500]}
        if selected is not None:
            vals['selected'] = selected
        with engine():
            super(OctaChequeBankImportLine, self.sudo()).write(vals)
