# -*- coding: utf-8 -*-
"""محضر استلام شيكات من عميل (مجموعة).

* السطر «مقترح» لا ينشئ شيكًا؛ يصير «مُدخَل» عند كتابة بيانات الورقة الفعلية (رقم + تاريخ + قيمة)،
  ولا يتحول لشيك إلا عند «تأكيد الاستلام».
* يدعم: شيك لقسط، عدة شيكات لقسط، شيك لعدة أقساط، أكثر من عقد لنفس المدين (نفس الشركة والعملة)،
  بنوك وأرقام غير متتابعة، ساحب طرف ثالث بإثبات تسليم، استلام جزئي واستكمال لاحق.
* لا يعدّل تاريخ القسط أبدًا؛ كشف الفروق يعرض التواريخ والقيم والنواقص والتغطية الزائدة كما هي.
"""
import psycopg2.errors
from markupsafe import Markup, escape

from odoo import api, fields, models, Command, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare, float_is_zero

from .common import engine, in_engine, sod_done, norm_number, join_list


class OctaChequeReceiptBatch(models.Model):
    _name = 'octa.cheque.receipt.batch'
    _description = 'Cheque Receipt'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'date desc, id desc'
    _check_company_auto = True

    name = fields.Char(string='Receipt No.', readonly=True, copy=False, default='/', index=True)
    company_id = fields.Many2one('res.company', string='Company', required=True, index=True,
                                 default=lambda s: s.env.company)
    currency_id = fields.Many2one('res.currency', string='Currency', required=True,
                                  default=lambda s: s.env.company.currency_id)
    partner_id = fields.Many2one('res.partner', string='Customer (debtor)', required=True, index=True,
                                 tracking=True, check_company=True)
    date = fields.Date(string='Receipt Date', required=True, default=fields.Date.context_today, tracking=True)
    delivered_by = fields.Char(string='Deliverer (name)')
    delivery_note = fields.Char(
        string='Proof of Delivery / Delivered by',
        help='Required when a cheque has a third-party drawer: who delivered the cheques, and in what capacity or with what document.')
    location_id = fields.Many2one('octa.cheque.location', string='Cheques Location', check_company=True)
    received_by_id = fields.Many2one('res.users', string='Receiver', default=lambda s: s.env.user)
    cancelled = fields.Boolean(string='Cancelled', copy=False, readonly=True)
    state = fields.Selection([
        ('draft', 'Draft'), ('partial', 'Partial Receipt'), ('done', 'Complete'), ('cancelled', 'Cancelled'),
    ], string='Status', compute='_compute_state', store=True, index=True, tracking=True)
    note = fields.Text(string='Notes')
    attachment_ids = fields.Many2many('ir.attachment', 'octa_cheque_batch_attachment_rel', 'batch_id',
                                      'attachment_id', string='Signed Receipt / Attachments')
    line_ids = fields.One2many('octa.cheque.receipt.batch.line', 'batch_id', string='Cheques')
    scope_obligation_ids = fields.Many2many(
        'octa.cheque.obligation', 'octa_cheque_batch_scope_rel', 'batch_id', 'obligation_id',
        string='Scope of Obligations to Cover', copy=False,
        help='Obligations chosen to be covered by this receipt (from the suggestion). Used in the differences statement.')
    cheque_ids = fields.One2many('octa.cheque', 'receipt_batch_id', string='Received Cheques')
    import_hashes = fields.Text(string='Fingerprints of Imported Files', copy=False, readonly=True)

    line_count = fields.Integer(compute='_compute_totals', store=True, string='Number of Cheques')
    received_count = fields.Integer(string='Actually Received', compute='_compute_totals', store=True)
    pending_count = fields.Integer(string='Awaiting Receipt', compute='_compute_totals', store=True)
    entered_count = fields.Integer(string='Entered, awaiting confirmation', compute='_compute_totals', store=True)
    suggested_count = fields.Integer(string='Suggested, cheque not arrived', compute='_compute_totals', store=True)
    received_total = fields.Monetary(string='Total Received', currency_field='currency_id',
                                     compute='_compute_totals', store=True)
    planned_total = fields.Monetary(string='Total expected (suggested + entered)', currency_field='currency_id',
                                    compute='_compute_totals', store=True)
    allocated_total = fields.Monetary(string='Allocated', currency_field='currency_id',
                                      compute='_compute_totals', store=True)
    diff_html = fields.Html(string='Differences Statement', compute='_compute_diff_html', sanitize=False)
    cheque_count = fields.Integer(compute='_compute_cheque_count', string='Number of Cheques')

    # ── computes ─────────────────────────────────────────────────────
    @api.depends('line_ids.state', 'cancelled')
    def _compute_state(self):
        for rec in self:
            lines = rec.line_ids
            if rec.cancelled:
                rec.state = 'cancelled'
            elif not lines.filtered(lambda l: l.state == 'received'):
                rec.state = 'draft'
            elif lines.filtered(lambda l: l.state in ('suggested', 'entered')):
                rec.state = 'partial'
            else:
                rec.state = 'done'

    @api.depends('line_ids.state', 'line_ids.amount', 'line_ids.allocated_amount')
    def _compute_totals(self):
        for rec in self:
            live = rec.line_ids.filtered(lambda l: l.state != 'cancelled')
            received = live.filtered(lambda l: l.state == 'received')
            rec.line_count = len(live)
            rec.received_count = len(received)
            rec.pending_count = len(live) - len(received)
            rec.entered_count = len(live.filtered(lambda l: l.state == 'entered'))
            rec.suggested_count = len(live.filtered(lambda l: l.state == 'suggested'))
            rec.received_total = sum(received.mapped('amount'))
            rec.planned_total = sum(live.mapped('amount'))
            rec.allocated_total = sum(live.mapped('allocated_amount'))

    def _compute_cheque_count(self):
        data = self.env['octa.cheque']._read_group(
            [('receipt_batch_id', 'in', self.ids)], ['receipt_batch_id'], ['__count'])
        counts = {b.id: c for b, c in data}
        for rec in self:
            rec.cheque_count = counts.get(rec.id, 0)

    # ── CRUD ─────────────────────────────────────────────────────────
    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        for rec in recs:
            if rec.name in (False, '/'):
                seq = self.env['octa.cheque.settings']._sequence_for('octa.cheque.receipt.batch', rec.company_id)
                rec.name = seq.next_by_id()
            if not rec.location_id:
                st = self.env['octa.cheque.settings'].for_company(rec.company_id)
                rec.location_id = st.default_location_id
        return recs

    def write(self, vals):
        if 'cancelled' in vals and not in_engine():
            raise UserError(_('A receipt is cancelled with the "Cancel Receipt" button only.'))
        locked = {'partner_id', 'company_id', 'currency_id'}
        if locked & set(vals):
            for rec in self:
                if rec.line_ids.filtered(lambda l: l.state == 'received'):
                    raise UserError(_('The customer, the company or the currency cannot be changed after cheques are received in the receipt.'))
        return super().write(vals)

    def unlink(self):
        for rec in self:
            if rec.line_ids.filtered(lambda l: l.cheque_id) or rec.cheque_ids:
                raise UserError(_('A receipt whose cheques were received cannot be deleted.'))
        return super().unlink()

    @api.constrains('partner_id', 'currency_id', 'company_id')
    def _check_partner_company(self):
        for rec in self:
            if rec.partner_id.company_id and rec.partner_id.company_id != rec.company_id:
                raise ValidationError(_('The customer belongs to another company.'))

    # ── أدوات ────────────────────────────────────────────────────────
    def _lock_rows(self):
        if not self.ids:
            return
        try:
            with self.env.cr.savepoint(flush=False):
                self.env.cr.execute(
                    'SELECT id FROM octa_cheque_receipt_batch WHERE id IN %s ORDER BY id FOR UPDATE NOWAIT',
                    (tuple(self.ids),))
        except psycopg2.errors.LockNotAvailable:
            raise UserError(_('The receipt is being processed by another operation. Try again in a moment.'))
        self.invalidate_recordset()

    def _check_editable(self):
        for rec in self:
            if rec.state == 'cancelled':
                raise UserError(_('Receipt %s is cancelled.', rec.name))

    def _settings(self):
        self.ensure_one()
        return self.env['octa.cheque.settings'].for_company(self.company_id)

    # ── إجراءات ──────────────────────────────────────────────────────
    def action_receive(self):
        """تأكيد استلام السطور المُدخَلة (ببيانات الورقة الفعلية) وتحويلها إلى شيكات معتمدة في العهدة."""
        Cheque = self.env['octa.cheque']
        Cheque._require_group('accountant', 'custodian')
        self._lock_rows()
        for batch in self:
            batch._check_editable()
            st = batch._settings()
            if st.segregation_of_duties and batch.create_uid == self.env.user and not self.env.su:
                raise UserError(_('Separation of duties: you cannot confirm a receipt whose data you entered yourself.'))
            lines = batch.line_ids.filtered(lambda l: l.state == 'entered').sorted(lambda l: (l.sequence, l.id))
            if not lines:
                raise UserError(_('There are no completed lines to receive. Enter the number, date and amount of the cheque really received.'))
            errors, warnings = batch._collect_issues(lines)
            if errors:
                raise UserError('\n'.join(errors))
            created = Cheque
            for line in lines:
                cheque = Cheque.create(line._cheque_vals())
                if line.dup_ack:
                    # علامة المراجعة لا تُكتب إلا من المحرك، وبحدث في السجل كما في معالج «مراجعة التكرار»
                    note = _('Duplicate reviewed from receipt line %s', batch.name)
                    cheque._engine_write({'duplicate_reviewed': True, 'duplicate_note': note})
                    cheque._log('note', note)
                with sod_done():       # فصل المهام طُبّق على المحضر نفسه أعلاه
                    cheque.action_approve_receipt()
                with engine():
                    line.sudo().write({'cheque_id': cheque.id})
                cheque._log('note', _('Received in receipt %s', batch.name))
                created |= cheque
            batch.message_post(body=Markup('<p>%s</p><ul>%s</ul>') % (
                _('%(n)s cheques received, total %(t)s', n=len(created),
                  t=batch.currency_id.format(sum(created.mapped('amount')))),
                Markup('').join(Markup('<li>%s — %s</li>') % (c.name, c.cheque_number) for c in created)))
        return True

    def action_close_remaining(self):
        """إغلاق المحضر على ما استُلم: تُلغى السطور المقترحة التي لم تصل ورقتها."""
        Cheque = self.env['octa.cheque']
        Cheque._require_group('accountant', 'custodian')
        for batch in self:
            batch._check_editable()
            if batch.line_ids.filtered(lambda l: l.state == 'entered'):
                raise UserError(_('Some entered lines are not confirmed as received; confirm or delete them first.'))
            pending = batch.line_ids.filtered(lambda l: l.state == 'suggested')
            if not pending:
                raise UserError(_('There are no suggested lines left.'))
            with engine():
                pending.sudo().write({'cancelled': True})
            batch.message_post(body=_('The receipt was closed with what was received; %s suggested lines were cancelled because their cheques did not arrive.', len(pending)))
        return True

    def action_cancel(self):
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        for batch in self:
            if batch.line_ids.filtered(lambda l: l.state == 'received'):
                raise UserError(_('A receipt whose cheques were received cannot be cancelled. Cancel the cheques or return them to the customer with their actions.'))
            with engine():
                batch.line_ids.sudo().write({'cancelled': True})
                batch.sudo().write({'cancelled': True})
            batch.message_post(body=_('The receipt was cancelled.'))
        return True

    def action_open_cheques(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Receipt Cheques'), 'res_model': 'octa.cheque',
                'view_mode': 'list,form', 'domain': [('receipt_batch_id', '=', self.id)]}

    def action_open_suggest(self):
        self.ensure_one()
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        self._check_editable()
        # يُنشأ المعالج على السيرفر فتُحفظ سطور الاقتراح معه: الواجهة لا ترسل الحقول المقروءة فقط
        # (obligation_id) لسطور وُلدت في المتصفح، فكان التنفيذ ينهار بخطأ «حقل مطلوب».
        wiz = self.env['octa.cheque.receipt.suggest'].with_context(default_batch_id=self.id).create(
            {'batch_id': self.id})
        return {'type': 'ir.actions.act_window', 'name': _('Suggest Cheques from Installments'),
                'res_model': 'octa.cheque.receipt.suggest', 'res_id': wiz.id, 'view_mode': 'form', 'target': 'new'}

    def action_open_import(self):
        self.ensure_one()
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        self._check_editable()
        return {'type': 'ir.actions.act_window', 'name': _('Import Cheques from a File'),
                'res_model': 'octa.cheque.receipt.import', 'view_mode': 'form', 'target': 'new',
                'context': {'default_batch_id': self.id}}

    def action_print(self):
        self.ensure_one()
        # config=False: المطبوع يستعمل تخطيطه الخاص، فلا داعي لمعالج «تهيئة تخطيط المستندات» الخاص بأودو
        return self.env.ref('octa_cheque_management.action_report_receipt_batch').report_action(self, config=False)

    # ── فحص السطور ───────────────────────────────────────────────────
    def _collect_issues(self, lines):
        """يرجع (أخطاء مانعة، تنبيهات). كل رسالة تذكر رقم السطر والشيك."""
        self.ensure_one()
        errors, warnings = [], []
        st = self._settings()
        Cheque = self.env['octa.cheque']
        seen = {}
        if not (self.location_id or st.default_location_id):
            errors.append(_('Set the location where the cheques are kept in the receipt (or a default location in the settings).'))
        third_party = False
        for idx, line in enumerate(lines, 1):
            tag = _('Line %(i)s (cheque %(n)s)', i=line.sequence // 10 if line.sequence else idx, n=line.cheque_number)
            if line.purpose == 'guarantee':
                if not line.guarantee_note:
                    errors.append(_('%s: a guarantee cheque needs the reason/document of the guarantee.', tag))
                if line.alloc_ids:
                    errors.append(_('%s: a guarantee cheque cannot be allocated to obligations.', tag))
            total = sum(line.alloc_ids.mapped('amount'))
            if float_compare(total, line.amount, precision_rounding=self.currency_id.rounding) > 0:
                errors.append(_('%(t)s: the allocations total %(a)s, more than the cheque amount %(c)s.', t=tag,
                                a=self.currency_id.format(total), c=self.currency_id.format(line.amount)))
            elif line.purpose == 'payment' and line.payment_kind != 'advance' and float_compare(
                    total, line.amount, precision_rounding=self.currency_id.rounding) < 0:
                warnings.append(_(
                    '%(t)s: %(a)s of the cheque amount is not allocated. If it is an advance payment without an '
                    'obligation, choose the cheque type "Advance payment" so it is booked when collected.', t=tag, a=self.currency_id.format(line.amount - total)))
            for al in line.alloc_ids:
                ob = al.obligation_id
                if ob.direction != 'receivable':
                    errors.append(_('%(t)s: obligation "%(o)s" is not a receivable.', t=tag, o=ob.name))
                if ob.partner_id.commercial_partner_id != self.partner_id.commercial_partner_id:
                    errors.append(_('%(t)s: obligation "%(o)s" belongs to "%(p)s", not to the debtor of this receipt.', t=tag, o=ob.name,
                                    p=ob.partner_id.display_name))
                if ob.company_id != self.company_id or ob.currency_id != self.currency_id:
                    errors.append(_('%(t)s: the company/currency of obligation "%(o)s" does not match this receipt.', t=tag, o=ob.name))
                if ob.state != 'open':
                    errors.append(_('%(t)s: obligation "%(o)s" is not open.', t=tag, o=ob.name))
                if line.cheque_date and ob.due_date and line.cheque_date != ob.due_date:
                    gap = (line.cheque_date - ob.due_date).days
                    warnings.append(_(
                        '%(t)s: the cheque date %(d1)s is %(rel)s the installment due date %(d2)s by %(g)s days (the installment will not be changed).',
                        t=tag, d1=line.cheque_date, d2=ob.due_date, g=abs(gap),
                        rel=_('after') if gap > 0 else _('before')))
            # تكرار داخل المحضر نفسه
            key = (line.drawee_bank_id.id, norm_number(line.sudo().drawer_account_no), norm_number(line.cheque_number))
            if key in seen and key[0] and key[1]:
                errors.append(_('%s: duplicated in the same receipt (same bank, drawer account and number).', tag))
            elif any(k[2] == key[2] for k in seen):
                warnings.append(_('%s: the cheque number is repeated in this receipt with a different bank/account.', tag))
            seen[key] = line
            if not line.drawee_bank_id or not line.sudo().drawer_account_no:
                warnings.append(_('%s: bank/account details are missing, so duplicate detection is weaker.', tag))
            # تكرار مع شيكات قائمة
            probe = Cheque.new({
                'direction': 'in', 'company_id': self.company_id.id, 'cheque_number': line.cheque_number,
                'drawee_bank_id': line.drawee_bank_id.id, 'drawer_account_no': line.sudo().drawer_account_no,
            })
            dup = probe.duplicate_state
            if dup == 'blocked':
                errors.append(_('%s: duplicate of an existing cheque (same bank, drawer account and number).', tag))
            elif dup == 'possible' and not line.dup_ack:
                errors.append(_(
                    '%s: possible duplicate (same number, bank/account details missing). Check it, then tick "Duplicate reviewed" on the line.',
                    tag))
            if line.is_third_party:
                third_party = True
        if third_party and not (self.delivery_note or '').strip():
            errors.append(_('A cheque has a third-party drawer: write the proof of delivery (who delivered the cheques and in what capacity) in the receipt.'))
        # تجاوز تغطية الالتزامات بين أسطر المحضر نفسها وغيرها
        per_ob = {}
        for line in lines:
            for al in line.alloc_ids:
                per_ob[al.obligation_id] = per_ob.get(al.obligation_id, 0.0) + al.amount
        for ob, amount in per_ob.items():
            available = ob.amount_open - ob.coverage_active
            if float_compare(amount, available, precision_rounding=self.currency_id.rounding) > 0:
                errors.append(_(
                    'Obligation "%(o)s": %(a)s to be covered but only %(m)s is available (%(op)s remaining, %(cv)s covered by active cheques).',
                    o=ob.name, a=self.currency_id.format(amount), m=self.currency_id.format(max(available, 0.0)),
                    op=self.currency_id.format(ob.amount_open), cv=self.currency_id.format(ob.coverage_active)))
        return errors, warnings

    # ── كشف الفروق ───────────────────────────────────────────────────
    @api.depends('line_ids.state', 'line_ids.amount', 'line_ids.alloc_ids.amount', 'line_ids.cheque_date',
                 'scope_obligation_ids')
    def _compute_diff_html(self):
        for rec in self:
            rec.diff_html = rec._build_diff_html()

    def _build_diff_html(self):
        self.ensure_one()
        cur = self.currency_id
        fmt = cur.format
        live = self.line_ids.filtered(lambda l: l.state != 'cancelled')
        label_state = dict(self.line_ids._fields['state'].selection)

        def table(title, head, rows, empty):
            if not rows:
                return Markup('<h5>%s</h5><p class="text-muted">%s</p>') % (title, empty)
            th = Markup('').join(Markup('<th>%s</th>') % h for h in head)
            body = Markup('').join(
                Markup('<tr>%s</tr>') % Markup('').join(Markup('<td>%s</td>') % escape(c) for c in r) for r in rows)
            return Markup('<h5>%s</h5><table class="table table-sm o_octa_diff"><thead><tr>%s</tr></thead>'
                          '<tbody>%s</tbody></table>') % (title, th, body)

        # 1) القيمة: غير المخصص
        rows = []
        for l in live:
            if l.purpose == 'payment' and not cur.is_zero(l.amount - l.allocated_amount):
                rows.append([l.cheque_number or _('(suggested)'), fmt(l.amount), fmt(l.allocated_amount),
                             fmt(l.amount - l.allocated_amount), label_state.get(l.state)])
        part1 = table(_('Amount differences (cheque against allocation)'),
                      [_('Cheque'), _('Cheque Amount'), _('Allocated'), _('Difference'), _('Status')], rows,
                      _('All the cheques are fully allocated.'))
        # 2) التواريخ
        rows = []
        for l in live:
            for al in l.alloc_ids:
                due = al.obligation_id.due_date
                if l.cheque_date and due and l.cheque_date != due:
                    gap = (l.cheque_date - due).days
                    rows.append([l.cheque_number or _('(suggested)'), str(l.cheque_date), al.obligation_id.name,
                                 str(due), ('+%s' if gap > 0 else '%s') % gap])
        part2 = table(_('Date differences (cheque date against installment due date) — the installment is not changed'),
                      [_('Cheque'), _('Cheque Date'), _('Obligation'), _('Its Due Date'), _('Difference in Days')], rows,
                      _('The cheque dates match the due dates.'))
        # 3) النواقص
        scope = self.scope_obligation_ids | live.alloc_ids.obligation_id
        pending_per_ob, received_per_ob = {}, {}
        for l in live:
            tgt = received_per_ob if l.state == 'received' else pending_per_ob
            for al in l.alloc_ids:
                tgt[al.obligation_id.id] = tgt.get(al.obligation_id.id, 0.0) + al.amount
        rows, over = [], []
        for ob in scope:
            if ob.state != 'open':
                continue
            pending = pending_per_ob.get(ob.id, 0.0)
            # المغطى من ورق هذا المحضر المستلم محسوب فعلًا ضمن coverage_active
            uncovered_after = ob.amount_uncovered - pending
            if uncovered_after > 0 and not cur.is_zero(uncovered_after):
                note = _('Awaiting a Suggested Cheque') if pending else _('There is no cheque in the receipt')
                rows.append([ob.name, str(ob.due_date or ''), fmt(ob.amount_open), fmt(ob.coverage_active + pending),
                             fmt(uncovered_after), note])
            total_cov = ob.coverage_active + pending
            if float_compare(total_cov, ob.amount_open, precision_rounding=cur.rounding) > 0:
                over.append([ob.name, fmt(ob.amount_open), fmt(total_cov), fmt(total_cov - ob.amount_open)])
        part3 = table(_('Incomplete installments (not fully covered)'),
                      [_('Obligation'), _('Due Date'), _('Remaining'), _('Covered'), _('Uncovered'), _('Note')],
                      rows, _('All the installments of the scope are covered.'))
        part4 = table(_('Excess Coverage'), [_('Obligation'), _('Remaining'), _('Total Coverage'), _('Excess')], over,
                      _('There is no excess coverage.'))
        # 5) الشيكات المقترحة التي لم تصل
        rows = [[l.sequence // 10 or l.id, str(l.cheque_date or ''), fmt(l.amount), l.alloc_summary or '']
                for l in live if l.state == 'suggested']
        part5 = table(_('Suggested cheques not arrived yet'), [_('#'), _('Suggested Date'), _('Amount'), _('Installments')], rows,
                      _('There are no pending suggested cheques.'))
        return Markup('').join([part1, part2, part3, part4, part5])


class OctaChequeReceiptBatchLine(models.Model):
    _name = 'octa.cheque.receipt.batch.line'
    _description = 'Cheque Receipt Line'
    _order = 'sequence, id'

    batch_id = fields.Many2one('octa.cheque.receipt.batch', required=True, ondelete='cascade', index=True, string='Receipt')
    sequence = fields.Integer(default=10, string='Sequence')
    company_id = fields.Many2one(related='batch_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='batch_id.currency_id', store=True)
    partner_id = fields.Many2one(related='batch_id.partner_id', store=True)
    batch_state = fields.Selection(related='batch_id.state', string='Receipt Status')
    state = fields.Selection([
        ('suggested', 'Suggested'), ('entered', 'Entered — awaiting receipt confirmation'), ('received', 'Received'),
        ('cancelled', 'Cancelled'),
    ], string='Status', compute='_compute_state', store=True, index=True)
    cancelled = fields.Boolean(copy=False, string='Cancelled')
    cheque_id = fields.Many2one('octa.cheque', string='Cheque', readonly=True, copy=False, ondelete='restrict')

    purpose = fields.Selection([('payment', 'Settlement'), ('guarantee', 'Guarantee')], string='Purpose', default='payment',
                               required=True)
    payment_kind = fields.Selection(
        [('obligation', 'Obligation Settlement'), ('advance', 'Advance payment (no obligation)')], string='Cheque Type',
        default='obligation', required=True,
        help='"Advance payment": a cheque received before there is an obligation (such as a booking deposit '
             'before the contract is confirmed). Its unallocated part is booked in the advance payments '
             'account when collected, then allocated to the invoice later.')
    guarantee_note = fields.Char(string='Guarantee Reason / Document')
    cheque_number = fields.Char(string='Cheque Number')
    cheque_date = fields.Date(string='Cheque Date')
    amount = fields.Monetary(string='Amount', currency_field='currency_id')
    agreed_date = fields.Date(string='Agreed Presentation Date')
    drawee_bank_id = fields.Many2one('res.bank', string='Drawee Bank')
    drawee_branch = fields.Char(string='Branch')
    drawer_account_no = fields.Char(string='Drawer Account', copy=False,
                                    groups='octa_cheque_management.group_cheque_accountant,'
                                           'octa_cheque_management.group_cheque_custodian')
    drawer_id = fields.Many2one('res.partner', string='Drawer (partner)')
    drawer_name = fields.Char(string='Drawer Name')
    payee_name = fields.Char(string='Written Payee')
    note = fields.Char(string='Note')
    dup_ack = fields.Boolean(string='Review Duplicate', help='I confirm that this cheque is different from the similar one.')

    alloc_ids = fields.One2many('octa.cheque.receipt.batch.alloc', 'line_id', string='Allocations')
    allocated_amount = fields.Monetary(string='Allocated', currency_field='currency_id',
                                       compute='_compute_alloc', store=True)
    difference = fields.Monetary(string='Unallocated', currency_field='currency_id', compute='_compute_alloc',
                                 store=True)
    alloc_summary = fields.Char(string='Installments', compute='_compute_alloc_summary')
    is_third_party = fields.Boolean(string='Third Party', compute='_compute_third_party')

    @api.depends('cheque_id', 'cancelled', 'cheque_number', 'cheque_date', 'amount')
    def _compute_state(self):
        for rec in self:
            if rec.cheque_id:
                rec.state = 'received'
            elif rec.cancelled:
                rec.state = 'cancelled'
            elif (rec.cheque_number or '').strip() and rec.cheque_date and rec.amount > 0:
                rec.state = 'entered'
            else:
                rec.state = 'suggested'

    @api.depends('alloc_ids.amount', 'amount', 'purpose')
    def _compute_alloc(self):
        for rec in self:
            total = sum(rec.alloc_ids.mapped('amount'))
            rec.allocated_amount = total
            rec.difference = rec.amount - total if rec.purpose == 'payment' else 0.0

    @api.depends('alloc_ids.amount', 'alloc_ids.obligation_id')
    def _compute_alloc_summary(self):
        for rec in self:
            rec.alloc_summary = join_list(
                self.env, ['%s: %s' % (a.obligation_id.display_name, a.amount) for a in rec.alloc_ids])[:250]

    @api.depends('drawer_id', 'drawer_name', 'batch_id.partner_id')
    def _compute_third_party(self):
        for rec in self:
            partner = rec.batch_id.partner_id
            other_partner = bool(rec.drawer_id and rec.drawer_id.commercial_partner_id != partner.commercial_partner_id)
            other_name = bool((rec.drawer_name or '').strip()
                              and (rec.drawer_name or '').strip() != (partner.name or '').strip())
            rec.is_third_party = other_partner or other_name

    # ── CRUD ─────────────────────────────────────────────────────────
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            batch = self.env['octa.cheque.receipt.batch'].browse(vals.get('batch_id'))
            if batch and batch.state == 'cancelled':
                raise UserError(_('The receipt is cancelled; lines cannot be added.'))
            if not vals.get('sequence'):
                last = max(batch.line_ids.mapped('sequence') or [0]) if batch else 0
                vals['sequence'] = last + 10
        return super().create(vals_list)

    def write(self, vals):
        if not in_engine():
            for rec in self:
                if rec.cheque_id and set(vals) - {'note', 'sequence'}:
                    raise UserError(_('The line was received and became a cheque; it cannot be changed. Correct the cheque itself with the approved correction action.'))
            if 'cancelled' in vals or 'cheque_id' in vals:
                raise UserError(_('The status of the line changes with the receipt actions only.'))
        return super().write(vals)

    def unlink(self):
        for rec in self:
            if rec.cheque_id:
                raise UserError(_('A line that was received and became a cheque cannot be deleted.'))
        return super().unlink()

    @api.constrains('amount')
    def _check_amount(self):
        for rec in self:
            if rec.amount < 0:
                raise ValidationError(_('The cheque amount cannot be negative.'))

    @api.onchange('drawer_id')
    def _onchange_drawer(self):
        if self.drawer_id and not self.drawer_name:
            self.drawer_name = self.drawer_id.name

    def _cheque_vals(self):
        self.ensure_one()
        b = self.batch_id
        st = b._settings()
        vals = {
            'direction': 'in', 'purpose': self.purpose, 'company_id': b.company_id.id,
            'payment_kind': self.payment_kind if self.purpose == 'payment' else 'obligation',
            'currency_id': b.currency_id.id, 'partner_id': b.partner_id.id, 'amount': self.amount,
            'cheque_number': self.cheque_number.strip(), 'cheque_date': self.cheque_date, 'receipt_date': b.date,
            'agreed_date': self.agreed_date or False, 'drawee_bank_id': self.drawee_bank_id.id or False,
            'drawee_branch': self.drawee_branch or False, 'drawer_account_no': self.sudo().drawer_account_no or False,
            'drawer_id': self.drawer_id.id or False, 'drawer_name': self.drawer_name or False,
            'payee_name': self.payee_name or False, 'location_id': (b.location_id or st.default_location_id).id,
            'receipt_batch_id': b.id, 'notes': self.note or False,
            'guarantee_note': self.guarantee_note or False,
        }
        if self.purpose == 'payment' and self.alloc_ids:
            vals['allocation_ids'] = [Command.create({'obligation_id': a.obligation_id.id, 'amount': a.amount})
                                      for a in self.alloc_ids]
        return vals

    def action_open_line(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Cheque Allocation to Installments'),
                'res_model': self._name, 'res_id': self.id, 'view_mode': 'form', 'target': 'new'}

    def action_cancel_line(self):
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        for rec in self:
            if rec.cheque_id:
                raise UserError(_('The line was received and became a cheque.'))
            with engine():
                rec.sudo().write({'cancelled': True})
        return True


class OctaChequeReceiptBatchAlloc(models.Model):
    _name = 'octa.cheque.receipt.batch.alloc'
    _description = 'Receipt Line Allocation'
    _order = 'line_id, id'

    line_id = fields.Many2one('octa.cheque.receipt.batch.line', required=True, ondelete='cascade', index=True, string='Line')
    batch_id = fields.Many2one(related='line_id.batch_id', store=True, index=True, string='Receipt')
    currency_id = fields.Many2one(related='line_id.currency_id')
    batch_commercial_id = fields.Many2one(related='line_id.batch_id.partner_id.commercial_partner_id', string='Customer (commercial entity)')
    obligation_id = fields.Many2one(
        'octa.cheque.obligation', string='Obligation', required=True, ondelete='restrict',
        domain="[('direction', '=', 'receivable'), ('state', '=', 'open'), "
               "('partner_id.commercial_partner_id', '=', batch_commercial_id)]")
    due_date = fields.Date(related='obligation_id.due_date')
    obligation_open = fields.Monetary(related='obligation_id.amount_open', currency_field='currency_id',
                                      string='Remaining')
    obligation_uncovered = fields.Monetary(related='obligation_id.amount_uncovered', currency_field='currency_id',
                                           string='Uncovered')
    amount = fields.Monetary(string='Allocated Amount', currency_field='currency_id', required=True)
    suggested = fields.Boolean(string='From the Suggestion', default=False)

    _amount_positive = models.Constraint('CHECK(amount > 0)', 'The allocation amount must be greater than zero.')
    _unique_pair = models.Constraint('UNIQUE(line_id, obligation_id)',
                                     'The obligation is allocated twice to the same cheque; change the amount instead of repeating the line.')

    @api.onchange('obligation_id')
    def _onchange_obligation(self):
        ob = self.obligation_id
        if ob and not self.amount:
            line = self.line_id
            rest = (line.amount or 0.0) - sum((line.alloc_ids - self).mapped('amount'))
            available = max(ob.amount_uncovered, 0.0)
            self.amount = max(min(rest if rest > 0 else available, available), 0.0) or available

    @api.constrains('obligation_id', 'line_id')
    def _check_ob(self):
        for rec in self:
            b = rec.line_id.batch_id
            ob = rec.obligation_id
            if ob.company_id != b.company_id or ob.currency_id != b.currency_id:
                raise ValidationError(_('The company/currency of the obligation does not match the receipt.'))
            if ob.partner_id.commercial_partner_id != b.partner_id.commercial_partner_id:
                raise ValidationError(_('The obligation belongs to a customer other than the debtor of the receipt.'))
            if ob.direction != 'receivable':
                raise ValidationError(_('The obligation is not a receivable.'))
