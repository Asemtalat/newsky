# -*- coding: utf-8 -*-
"""السداد البديل: تسوية جزء أو كل قيمة شيك (مرفوض أو متداول) بنقد / تحويل / مقاصة بدل التحصيل من الورقة.

مثال: شيك 100,000 مرفوض + 60,000 نقدًا ← المتبقي اقتصاديًا 40,000. السداد البديل يُسجَّل على مستوى
التخصيص (القسط) ويخفض متبقي الالتزام، ويبقى الشيك الأصلي في حالته (مرفوض / متداول) حتى يُعالج بالاستبدال أو
الرد أو التحصيل. إن حُصّل الأصل بعد السداد البديل ظهر «تحصيل زائد» كاستثناء يحتاج معالجة.
"""
from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare

from .common import engine, in_engine


class OctaChequeAltSettlement(models.Model):
    _name = 'octa.cheque.alt.settlement'
    _description = 'Substitute Settlement of a Cheque'
    _inherit = ['mail.thread']
    _order = 'date desc, id desc'
    _check_company_auto = True

    name = fields.Char(string='Substitute Settlement No.', default='/', readonly=True, copy=False, index=True)
    company_id = fields.Many2one('res.company', string='Company', required=True, index=True,
                                 default=lambda s: s.env.company)
    cheque_id = fields.Many2one('octa.cheque', string='Cheque', required=True, ondelete='restrict', index=True,
                                check_company=True, tracking=True,
                                domain="[('state', 'in', ('open', 'rejected')), ('purpose', '=', 'payment')]")
    cheque_direction = fields.Selection(related='cheque_id.direction', string='Cheque Direction')
    cheque_state = fields.Selection(related='cheque_id.state', string='Cheque Status')
    cheque_place = fields.Char(related='cheque_id.place_text', string='Location of Original')
    partner_id = fields.Many2one(related='cheque_id.partner_id', store=True, string='Party')
    currency_id = fields.Many2one(related='cheque_id.currency_id', store=True)
    date = fields.Date(string='Settlement Date', required=True, default=fields.Date.context_today, tracking=True)
    kind = fields.Selection([
        ('cash', 'In Cash'), ('transfer', 'Bank Transfer'), ('offset', 'Clearing / Notice'),
        ('tripartite', 'Direct three-party settlement (the customer pays the vendor)'), ('other', 'Other (no automatic entry)'),
    ], string='Settlement Method', required=True, default='cash', tracking=True)
    journal_id = fields.Many2one('account.journal', string='Settlement Journal (cash / bank)', check_company=True,
                                 domain="[('type', 'in', ('bank', 'cash'))]")
    payment_id = fields.Many2one('account.payment', string='Link a recorded payment', check_company=True, copy=False,
                                 index='btree_not_null',
                                 help='Link a payment that was really recorded, to avoid counting it twice. Linking does not create a new payment.')
    payment_pending = fields.Boolean(
        string='The payment is not recorded yet (I will link it later)',
        help='Used when there is no recorded payment at the time of confirmation. The settlement appears in the "Without a Linked Payment" list until it is linked.')
    memo = fields.Char(string='Settlement / Receipt Reference')
    state = fields.Selection([('draft', 'Draft'), ('done', 'Confirmed'), ('cancelled', 'Cancelled')], string='Status',
                             default='draft', required=True, tracking=True, index=True)
    line_ids = fields.One2many('octa.cheque.alt.settlement.line', 'settlement_id', string='Split over Installments')
    amount = fields.Monetary(string='Total Settled', currency_field='currency_id', compute='_compute_amount',
                             store=True)
    circulating = fields.Boolean(string='Original in circulation', compute='_compute_circulating', store=True)
    link_state = fields.Selection([('na', 'Not Applicable'), ('linked', 'Linked to a Payment'), ('unlinked', 'Without a Linked Payment')],
                                  string='Link the Payment', compute='_compute_link_state', store=True)
    note = fields.Text(string='Notes / Settlement Document')
    attachment_ids = fields.Many2many('ir.attachment', 'octa_cheque_alt_attachment_rel', 'alt_id',
                                      'attachment_id', string='Attachments')

    @api.depends('line_ids.amount', 'line_ids.state')
    def _compute_amount(self):
        for rec in self:
            rec.amount = sum(rec.line_ids.filtered(lambda l: l.state != 'cancelled').mapped('amount'))

    @api.depends('cheque_id.state', 'cheque_id.custody_type', 'state')
    def _compute_circulating(self):
        for rec in self:
            ch = rec.cheque_id
            rec.circulating = bool(rec.state == 'done' and ch.state in ('open', 'rejected')
                                   and ch.custody_type in ('bank', 'supplier', 'transit'))

    @api.depends('state', 'line_ids.payment_id', 'kind')
    def _compute_link_state(self):
        for rec in self:
            if rec.state != 'done' or rec.kind not in ('cash', 'transfer'):
                rec.link_state = 'na'
            else:
                lines = rec.line_ids.filtered(lambda l: l.state == 'done')
                rec.link_state = 'linked' if lines and all(l.payment_id for l in lines) else 'unlinked'

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals.get('name') == '/':
                company = self.env['res.company'].browse(vals.get('company_id') or self.env.company.id)
                vals['name'] = self.env['octa.cheque.settings']._sequence_for(
                    'octa.cheque.alt.settlement', company).next_by_id()
        return super().create(vals_list)

    def write(self, vals):
        if not in_engine():
            for rec in self:
                if rec.state != 'draft' and set(vals) - {'note', 'attachment_ids', 'memo', 'payment_id',
                                                        'payment_pending'}:
                    raise UserError(_('A confirmed substitute settlement cannot be changed; cancel it and create another one.'))
                if 'state' in vals:
                    raise UserError(_('The status changes with the action buttons only.'))
        return super().write(vals)

    def unlink(self):
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('A confirmed substitute settlement cannot be deleted; it is cancelled.'))
        return super().unlink()

    # ── التحقق ───────────────────────────────────────────────────────
    def _validate_confirm(self):
        self.ensure_one()
        ch = self.cheque_id
        st = ch._settings()
        if ch.purpose != 'payment':
            raise UserError(_('A guarantee cheque cannot be settled by substitute.'))
        if ch.state not in ('open', 'rejected'):
            raise UserError(_('A substitute settlement is for an open or rejected cheque only (the cheque is "%s").',
                              dict(ch._fields['state']._description_selection(self.env)).get(ch.state)))
        lines = self.line_ids.filtered(lambda l: l.state == 'draft')
        if not lines:
            raise UserError(_('Distribute the settlement amount over the installments.'))
        rounding = ch.currency_id.rounding
        by_alloc = {}
        for line in lines:
            al = line.allocation_id
            if al.cheque_id != ch or al.state != 'active':
                raise UserError(_('Allocation %s does not belong to this cheque or is stopped.', al.display_name))
            if line.amount <= 0:
                raise UserError(_('The line amount must be greater than zero.'))
            by_alloc[al] = by_alloc.get(al, 0.0) + line.amount
        for al, total in by_alloc.items():
            remaining = al.amount - al.alt_settled_amount
            if float_compare(total, remaining, precision_rounding=rounding) > 0:
                raise UserError(_('The settlement on "%(o)s" (%(t)s) exceeds the unsettled part of its allocation (%(r)s).',
                                  o=al.obligation_id.name, t=ch.currency_id.format(total),
                                  r=ch.currency_id.format(remaining)))
        if self.kind in ('cash', 'transfer'):
            if st.effective_mode == 'register':
                if not (self.payment_id or self.payment_pending):
                    raise UserError(_('Link a recorded payment, or acknowledge that the payment is not recorded yet (to avoid counting it twice).'))
            elif not (self.payment_id or self.journal_id):
                raise UserError(_('Set the settlement journal (cash / bank) to create the payment entry, or link a recorded payment.'))
            if self.payment_id:
                self._check_payment(self.payment_id, lines)
        elif self.kind == 'tripartite':
            if ch.direction != 'in':
                raise UserError(_('A three-party settlement is for an incoming cheque endorsed to a vendor.'))
            for line in lines:
                ca = line.counter_allocation_id
                if not ca or ca.cheque_id != ch or ca.state != 'active' or ca.direction == line.allocation_id.direction:
                    raise UserError(_('A three-party settlement needs a matching allocation (vendor side) on the same cheque for each line.'))
                if float_compare(line.amount, ca.amount - ca.alt_settled_amount, precision_rounding=rounding) > 0:
                    raise UserError(_('The line amount exceeds the unsettled part of the matching allocation.'))
            # دفع العميل للمورد مباشرة يحدث خارج حسابات الشركة؛ لا يُقرّ إلا بوثيقة تثبته (§10، §20-13).
            if not ((self.memo or '').strip() or (self.note or '').strip() or self.attachment_ids):
                raise UserError(_('A direct three-party settlement needs a document proving that the customer paid the vendor: '
                                  'write the receipt or transfer reference in "Settlement Reference", or attach the document.'))
        else:
            if not (self.note or '').strip():
                raise UserError(_('Write the settlement document in the notes.'))
        if st.effective_mode != 'register' and ch.currency_id != ch.company_id.currency_id:
            raise UserError(_('Accounting posting supports the company currency only in this version.'))

    def _check_payment(self, payment, lines):
        ch = self.cheque_id
        if payment.state in ('draft', 'canceled'):
            raise UserError(_('The linked payment must be posted.'))
        if payment.octa_cheque_id and payment.octa_cheque_id != ch:
            raise UserError(_('The payment is linked to another cheque.'))
        if payment.partner_id.commercial_partner_id != lines[:1].allocation_id.partner_id.commercial_partner_id:
            raise UserError(_('The payment belongs to another partner.'))
        if payment.currency_id != ch.currency_id:
            raise UserError(_('The currency of the payment is different from the currency of the cheque.'))
        want = 'inbound' if lines[:1].allocation_id.direction == 'receivable' else 'outbound'
        if payment.payment_type != want:
            raise UserError(_('The direction of the payment does not match the type of the obligation.'))
        if float_compare(payment.amount, sum(lines.mapped('amount')), precision_rounding=ch.currency_id.rounding) != 0:
            raise UserError(_('The payment amount (%(p)s) must be equal to the settlement total (%(s)s).',
                              p=ch.currency_id.format(payment.amount),
                              s=ch.currency_id.format(sum(lines.mapped('amount')))))

    # ── الإجراءات ───────────────────────────────────────────────────
    def action_confirm(self):
        self.env['octa.cheque']._require_group('accountant')
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('The substitute settlement is not a draft.'))
            ch = rec.cheque_id
            ch._lock()
            rec._validate_confirm()
            st = ch._settings()
            if st.approval_threshold:
                converted = rec.currency_id._convert(rec.amount, rec.company_id.currency_id, rec.company_id, rec.date)
                if converted >= st.approval_threshold:
                    ch._require_group('approver')
            if st.segregation_of_duties and rec.create_uid == self.env.user and not self.env.su:
                raise UserError(_('Separation of duties: you cannot confirm a settlement you created yourself.'))
            lines = rec.line_ids.filtered(lambda l: l.state == 'draft')
            before = ch._snapshot()
            with engine():
                lines.sudo().write({'state': 'done'})
                rec.sudo().write({'state': 'done'})
            ch.allocation_ids.invalidate_recordset(['alt_settled_amount'])
            rec._acc_alt_post()
            ev = ch._log('alt_settled', rec.note or '', before=before, ref=rec.name,
                         note=_('%(k)s for %(a)s', k=dict(rec._fields['kind']._description_selection(self.env))[rec.kind],
                                a=ch.currency_id.format(rec.amount)),
                         attachments=rec.attachment_ids, date=None)
            ch._refresh_follow_up()
        return True

    def action_cancel(self):
        self.env['octa.cheque']._require_group('accountant')
        for rec in self:
            if rec.state == 'cancelled':
                continue
            if rec.state == 'done':
                rec.cheque_id._require_group('approver')
                rec.cheque_id._lock()
                rec._acc_alt_unpost()
                with engine():
                    rec.line_ids.sudo().write({'state': 'cancelled'})
                    rec.sudo().write({'state': 'cancelled'})
                rec.cheque_id._log('alt_cancelled', '', ref=rec.name)
                rec.cheque_id._refresh_follow_up()
            else:
                with engine():
                    rec.line_ids.sudo().write({'state': 'cancelled'})
                    rec.sudo().write({'state': 'cancelled'})

    def action_link_payment(self):
        """ربط دفعة بسداد بديل مُقَرّ لم تُربط دفعته (تُعلَّم الدفعة لمنع العدّ المزدوج)."""
        self.env['octa.cheque']._require_group('accountant')
        for rec in self:
            if rec.state != 'done' or rec.link_state != 'unlinked':
                raise UserError(_('There is nothing to link.'))
            if not rec.payment_id:
                raise UserError(_('Choose the payment first.'))
            lines = rec.line_ids.filtered(lambda l: l.state == 'done')
            rec._check_payment(rec.payment_id, lines)
            rec._acc_alt_link(rec.payment_id, lines)
            rec.cheque_id._log('note', _('Payment %s linked to the substitute settlement', rec.payment_id.name), ref=rec.name)

    def action_open_payment(self):
        self.ensure_one()
        pay = self.line_ids.payment_id[:1] or self.payment_id
        if not pay:
            raise UserError(_('There is no linked payment.'))
        return {'type': 'ir.actions.act_window', 'res_model': 'account.payment', 'res_id': pay.id,
                'view_mode': 'form'}


class OctaChequeAltSettlementLine(models.Model):
    _name = 'octa.cheque.alt.settlement.line'
    _description = 'Substitute Settlement Line'
    _check_company_auto = True

    settlement_id = fields.Many2one('octa.cheque.alt.settlement', required=True, ondelete='cascade', index=True, string='Substitute Settlement')
    company_id = fields.Many2one(related='settlement_id.company_id', store=True)
    cheque_id = fields.Many2one(related='settlement_id.cheque_id', store=True, index=True)
    currency_id = fields.Many2one(related='settlement_id.currency_id', store=True)
    allocation_id = fields.Many2one(
        'octa.cheque.allocation', string='Installment / Allocation', required=True, ondelete='restrict', index=True,
        domain="[('cheque_id', '=', cheque_id), ('state', '=', 'active')]")
    counter_allocation_id = fields.Many2one(
        'octa.cheque.allocation', string='Matching Allocation (three-party settlement)', ondelete='restrict',
        domain="[('cheque_id', '=', cheque_id), ('state', '=', 'active')]")
    obligation_id = fields.Many2one(related='allocation_id.obligation_id', string='Obligation', store=True)
    allocation_amount = fields.Monetary(related='allocation_id.amount', currency_field='currency_id',
                                        string='Allocation Amount')
    allocation_settled = fields.Monetary(related='allocation_id.alt_settled_amount', currency_field='currency_id',
                                         string='Previously Settled by Substitute')
    amount = fields.Monetary(string='Amount', currency_field='currency_id', required=True)
    state = fields.Selection([('draft', 'Draft'), ('done', 'Confirmed'), ('cancelled', 'Cancelled')], default='draft',
                             required=True, index=True, string='Status')
    payment_id = fields.Many2one('account.payment', string='Payment', copy=False, ondelete='restrict',
                                 index='btree_not_null')
    move_id = fields.Many2one('account.move', string='Clearing Entry', copy=False, ondelete='restrict',
                              index='btree_not_null')

    _amount_positive = models.Constraint('CHECK(amount > 0)', 'The settlement amount must be greater than zero.')

    @api.onchange('allocation_id')
    def _onchange_allocation(self):
        if self.allocation_id and not self.amount:
            self.amount = max(self.allocation_id.amount - self.allocation_id.alt_settled_amount, 0.0)

    def write(self, vals):
        if not in_engine():
            for rec in self:
                if rec.state != 'draft' or 'state' in vals:
                    raise UserError(_('A line of a confirmed substitute settlement cannot be changed.'))
        return super().write(vals)

    def unlink(self):
        for rec in self:
            if rec.state != 'draft' and not in_engine():
                raise UserError(_('A line of a confirmed substitute settlement cannot be deleted.'))
        return super().unlink()
