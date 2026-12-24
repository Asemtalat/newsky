# -*- coding: utf-8 -*-
"""تظهير شيك عميل إلى مورد.

التظهير نقل لنفس الورقة (نفس الشيك) إلى عهدة المورد وليس شيكًا جديدًا ولا تقسيمًا للورقة. يُغطي الشيك
مستحقات المورد بتخصيصات من جهة «الدفع»، ويبقى ارتباطه بمستحقات العميل (جهة «القبض») قائمًا حتى
يؤكد المورد التحصيل. النتائج المحتملة: المورد حصّل / رده قبل التقديم / رفضه البنك بعد التقديم.
"""
from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare

from .common import engine, in_engine


class OctaChequeEndorsement(models.Model):
    _name = 'octa.cheque.endorsement'
    _description = 'Endorse a cheque to a vendor'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'date desc, id desc'
    _check_company_auto = True

    name = fields.Char(string='Endorsement No.', default='/', readonly=True, copy=False, index=True)
    company_id = fields.Many2one('res.company', string='Company', required=True, index=True,
                                 default=lambda s: s.env.company)
    cheque_id = fields.Many2one('octa.cheque', string='Cheque', required=True, ondelete='restrict', index=True,
                                check_company=True, tracking=True,
                                domain="[('direction', '=', 'in'), ('state', '=', 'open'), "
                                       "('custody_type', '=', 'company'), ('purpose', '=', 'payment'), "
                                       "('payment_kind', '=', 'obligation')]")
    cheque_number = fields.Char(related='cheque_id.cheque_number', string='Cheque Number')
    cheque_date = fields.Date(related='cheque_id.cheque_date', string='Cheque Date')
    cheque_amount = fields.Monetary(related='cheque_id.amount', currency_field='currency_id', string='Cheque Amount')
    drawer_partner_id = fields.Many2one(related='cheque_id.partner_id', string='Customer (cheque drawer)')
    currency_id = fields.Many2one(related='cheque_id.currency_id', store=True)
    supplier_id = fields.Many2one('res.partner', string='Endorsed to Vendor', required=True, tracking=True,
                                  check_company=True)
    date = fields.Date(string='Delivery Date to the Vendor', required=True, default=fields.Date.context_today,
                       tracking=True)
    state = fields.Selection([
        ('draft', 'Draft'), ('delivered', 'Delivered to Vendor'), ('collected', 'Collected by the vendor'),
        ('returned', 'Returned by the vendor'), ('bounced', 'Rejected after Endorsement'), ('cancelled', 'Cancelled'),
    ], string='Status', default='draft', required=True, tracking=True, index=True)
    line_ids = fields.One2many('octa.cheque.endorsement.line', 'endorsement_id', string='Covered Vendor Payables')
    allocation_ids = fields.One2many('octa.cheque.allocation', 'endorsement_id', string='Allocations')
    covered_amount = fields.Monetary(string='Covered of the Vendor Due', currency_field='currency_id',
                                     compute='_compute_amounts', store=True)
    excess_amount = fields.Monetary(string='Cheque amount above the vendor due', currency_field='currency_id',
                                    compute='_compute_amounts', store=True)
    excess_note = fields.Char(string='Excess Decision', tracking=True)
    restricted_note = fields.Char(string='Review decision of a restricted cheque')
    supplier_ref = fields.Char(string='Vendor Confirmation Reference')
    result_date = fields.Date(string='Result Date', copy=False)
    reject_text = fields.Text(string='Rejection Reason', copy=False)
    paper_back_date = fields.Date(string='Original Receipt Date', copy=False)
    due_date_eff = fields.Date(related='cheque_id.due_date_eff', string='Expected Presentation Date')
    receivable_allocated = fields.Monetary(related='cheque_id.allocated_amount', currency_field='currency_id',
                                           string='Allocated to Customer Receivables')
    note = fields.Text(string='Notes')

    _delivered_unique = models.UniqueIndex(
        "(cheque_id) WHERE state IN ('delivered', 'collected')",
        'The cheque is currently endorsed to a vendor; end the open endorsement first.')

    @api.depends('line_ids.amount', 'cheque_amount')
    def _compute_amounts(self):
        for rec in self:
            rec.covered_amount = sum(rec.line_ids.mapped('amount'))
            rec.excess_amount = max(rec.cheque_amount - rec.covered_amount, 0.0)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals.get('name') == '/':
                company = self.env['res.company'].browse(vals.get('company_id') or self.env.company.id)
                vals['name'] = self.env['octa.cheque.settings']._sequence_for(
                    'octa.cheque.endorsement', company).next_by_id()
        return super().create(vals_list)

    def write(self, vals):
        if not in_engine():
            protected = {'state', 'cheque_id', 'supplier_id', 'result_date', 'paper_back_date'}
            if protected & set(vals):
                for rec in self:
                    if rec.state != 'draft' or 'state' in vals:
                        raise UserError(_('The endorsement changes with its buttons only and cannot be edited after the delivery.'))
        return super().write(vals)

    def unlink(self):
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('An endorsement cannot be deleted after its delivery; its statuses are recorded with their events.'))
        return super().unlink()

    @api.constrains('supplier_id', 'cheque_id')
    def _check_supplier(self):
        for rec in self:
            if rec.supplier_id.commercial_partner_id == rec.cheque_id.partner_id.commercial_partner_id:
                raise ValidationError(_('A cheque cannot be endorsed to its own drawer; use "Return to Customer".'))

    # ── التسليم (التظهير الفعلي) ─────────────────────────────────────
    def _validate_deliver(self):
        self.ensure_one()
        ch = self.cheque_id
        st = ch._settings()
        if ch.direction != 'in' or ch.purpose != 'payment':
            raise UserError(_('Only incoming "Settlement" cheques can be endorsed.'))
        if ch.payment_kind != 'obligation':
            raise UserError(_('Only an "Obligation settlement" cheque is endorsed to a vendor. An "Advance payment" cheque is '
                              'collected, then allocated to the customer invoice, and a direct cheque is collected on its '
                              'account.'))
        if not self.line_ids:
            raise UserError(_('Set the vendor payables covered by the cheque.'))
        total = sum(self.line_ids.mapped('amount'))
        rounding = ch.currency_id.rounding
        if float_compare(total, ch.amount, precision_rounding=rounding) > 0:
            raise UserError(_('The total of the vendor payables (%(t)s) exceeds the cheque amount (%(a)s). A cheque cannot be split partially.',
                              t=ch.currency_id.format(total), a=ch.currency_id.format(ch.amount)))
        if float_compare(total, ch.amount, precision_rounding=rounding) < 0:
            if st.endorsement_excess_policy == 'block':
                raise UserError(_(
                    'The cheque amount (%(a)s) is greater than the selected vendor due (%(t)s), and the company '
                    'settings do not allow endorsing above the due. Choose payables that cover the full amount or '
                    'change the policy by an approved decision.',
                    a=ch.currency_id.format(ch.amount), t=ch.currency_id.format(total)))
            if not self.excess_note:
                raise UserError(_('Record the decision on the excess (credit balance with the vendor / advance ...).'))
            ch._require_group('approver')
        if ch.payee_restricted:
            if not self.restricted_note:
                raise UserError(_('The cheque is restricted: record the review decision before the endorsement.'))
            ch._require_group('approver')
        for line in self.line_ids:
            ob = line.obligation_id
            if ob.direction != 'payable':
                raise UserError(_('Obligation %s is not a vendor payable.', ob.name))
            if ob.partner_id.commercial_partner_id != self.supplier_id.commercial_partner_id:
                raise UserError(_('Obligation %(o)s belongs to "%(p)s", not to the vendor of the endorsement.',
                                  o=ob.name, p=ob.partner_id.display_name))
        if st.effective_mode != 'register':
            if ch.currency_id != ch.company_id.currency_id:
                raise UserError(_('Accounting posting supports the company currency only in this version.'))
            recv = ch.allocation_ids.filtered(lambda a: a.state == 'active' and a.direction == 'receivable')
            if float_compare(sum(recv.mapped('amount')), ch.amount, precision_rounding=rounding) != 0:
                raise UserError(_(
                    'With accounting posting enabled, the full cheque amount must be allocated to the customer '
                    'receivables before the endorsement (currently %(r)s of %(a)s allocated).',
                    r=ch.currency_id.format(sum(recv.mapped('amount'))), a=ch.currency_id.format(ch.amount)))

    def action_deliver(self):
        self.env['octa.cheque']._require_group('accountant')
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('The endorsement is not a draft.'))
            rec.cheque_id._lock()
            rec._validate_deliver()
            ch = rec.cheque_id
            ch._check_approval(_('Approve'))
            for line in rec.line_ids:
                ch._add_allocation(line.obligation_id, line.amount, endorsement=rec)
            with engine():
                rec.sudo().write({'state': 'delivered'})
            ch._do_endorse(rec)
        return True

    def action_cancel_draft(self):
        self.env['octa.cheque']._require_group('accountant')
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('Only a draft endorsement can be cancelled here.'))
            with engine():
                rec.write({'state': 'cancelled'})

    # ── نتائج التظهير: تُنفَّذ عبر محرك الشيك (قفل + مصفوفة انتقالات + أحداث + محاسبة) ──
    def action_open_cheque(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'octa.cheque', 'res_id': self.cheque_id.id,
                'view_mode': 'form'}

    def action_wizard(self):
        """يفتح نموذج نتيجة التظهير (يحدد المفتاح من السياق): collect / return / bounce / paper_back."""
        self.ensure_one()
        key = self.env.context.get('wiz_key')
        titles = {'endorse_collect': _('Confirm Vendor Collection'), 'endorse_return': _('Cheque returned by the vendor before presentation'),
                  'endorse_bounce': _('Bank rejection after endorsement'), 'endorse_paper_back': _('Original received from the vendor')}
        if key not in titles:
            raise UserError(_('Unknown action.'))
        return self.cheque_id.action_open_wizard_key(key, titles[key])


class OctaChequeEndorsementLine(models.Model):
    _name = 'octa.cheque.endorsement.line'
    _description = 'Vendor Payable Line of an Endorsement'
    _check_company_auto = True

    endorsement_id = fields.Many2one('octa.cheque.endorsement', required=True, ondelete='cascade', index=True, string='Endorsement')
    company_id = fields.Many2one(related='endorsement_id.company_id', store=True)
    supplier_id = fields.Many2one(related='endorsement_id.supplier_id')
    currency_id = fields.Many2one(related='endorsement_id.currency_id')
    obligation_id = fields.Many2one(
        'octa.cheque.obligation', string='Vendor Due', required=True, check_company=True,
        domain="[('direction', '=', 'payable'), ('state', '=', 'open'), ('partner_id', '=', supplier_id)]")
    due_date = fields.Date(related='obligation_id.due_date', string='Due Date')
    obligation_open = fields.Monetary(related='obligation_id.amount_open', currency_field='currency_id',
                                      string='Still Due')
    obligation_uncovered = fields.Monetary(related='obligation_id.amount_uncovered', currency_field='currency_id',
                                           string='Uncovered')
    amount = fields.Monetary(string='Covered Amount', currency_field='currency_id', required=True)

    _amount_positive = models.Constraint('CHECK(amount > 0)', 'The amount must be greater than zero.')

    @api.onchange('obligation_id')
    def _onchange_obligation(self):
        if not self.obligation_id or self.amount:
            return
        others = self.endorsement_id.line_ids - self
        left = self.endorsement_id.cheque_amount - sum(others.mapped('amount'))
        want = self.obligation_id.amount_uncovered or self.obligation_id.amount_open
        self.amount = max(min(want, left), 0.0)


class OctaChequeEndorseMixin(models.Model):
    _inherit = 'octa.cheque'

    def action_new_endorsement(self):
        self.ensure_one()
        self._require_group('accountant')
        if self.state != 'open' or self.custody_type != 'company' or self.direction != 'in':
            raise UserError(_('Only an open incoming cheque that is in the custody of the company can be endorsed.'))
        return {
            'type': 'ir.actions.act_window', 'name': _('Endorse to Vendor'), 'res_model': 'octa.cheque.endorsement',
            'view_mode': 'form', 'target': 'current',
            'context': {'default_cheque_id': self.id, 'default_company_id': self.company_id.id},
        }

    def _do_endorse(self, endorsement):
        self._require_group('accountant')
        self._guard('endorse', require={'custody_type': ('company',), 'withdrawal_state': ('none',)})
        for rec in self:
            if rec.open_attempt_id:
                raise UserError(_('Cheque %s is under collection.', rec.name))
            before = rec._snapshot()
            rec._engine_write({
                'custody_type': 'supplier', 'custody_partner_id': endorsement.supplier_id.id,
                'location_id': False, 'holder_id': False, 'custody_since': fields.Datetime.now(),
            })
            ev = rec._log('endorsed', '', before=before, ref=endorsement.name,
                          note=_('To %s', endorsement.supplier_id.name))
            rec._acc_event('endorse', event=ev, date=endorsement.date)

    def _endorsement_active(self):
        self.ensure_one()
        end = self.endorsement_ids.filtered(lambda e: e.state == 'delivered')[:1]
        if not end:
            raise UserError(_('There is no open endorsement of cheque %s.', self.name))
        return end

    def _do_endorsement_collected(self, *, date, ref='', fees=0.0, attachments=None, acc_date=None):
        """المورد أكد أنه حصّل قيمة الشيك."""
        self._require_group('accountant')
        self._guard('endorse_collect', require={'custody_type': ('supplier',)})
        # تأكيد المورد للتحصيل يستلزم دليلًا ومصدرًا للتأكيد، ولا يُعدّ إيداعًا في بنك الشركة (§10).
        if not ((ref or '').strip() or attachments):
            raise UserError(_('Confirming the vendor collection needs evidence and a source: write the reference/receipt of '
                              'the vendor or attach the document that proves the collection.'))
        for rec in self:
            end = rec._endorsement_active()
            if date < end.date:
                raise UserError(_('The collection date cannot be before the delivery to the vendor.'))
            before = rec._snapshot()
            alt_total = sum(rec.allocation_ids.filtered(
                lambda a: a.state == 'active' and a.direction == 'receivable').mapped('alt_settled_amount'))
            with engine():
                att = self.env['octa.cheque.attempt'].sudo().create({
                    'cheque_id': rec.id, 'attempt_no': rec._next_attempt_no(), 'kind': 'supplier',
                    'state': 'collected', 'presented_date': date, 'result_date': date, 'bank_ref': ref,
                    'fees': fees,
                })
                end.sudo().write({'state': 'collected', 'result_date': date, 'supplier_ref': ref or end.supplier_ref})
            rec._engine_write({'state': 'collected', 'collected_date': date, 'excess_collected': alt_total})
            note = ''
            if alt_total:
                note = _('Exception: collected after a substitute settlement of %s — the extra balance needs handling.',
                         rec.currency_id.format(alt_total))
            ev = rec._log('endorsement_collected', note, before=before, ref=ref, attempt=att,
                          attachments=attachments)
            rec._acc_event('endorse_collect', event=ev, date=date, acc_date=acc_date)

    def _do_endorsement_returned(self, *, date, location, reason='', attachments=None):
        """المورد رد الشيك قبل تقديمه: يعود الأصل للشركة والشيك قائم."""
        self._require_group('accountant', 'custodian')
        self._guard('endorse_return', require={'custody_type': ('supplier',)})
        for rec in self:
            end = rec._endorsement_active()
            if not location:
                raise UserError(_('Set the custody location where the original will be kept.'))
            before = rec._snapshot()
            rec.allocation_ids.filtered(lambda a: a.state == 'active' and a.endorsement_id == end)\
                ._release_unsettled(reason=_('Cheque returned by the vendor before presentation'))
            with engine():
                end.sudo().write({'state': 'returned', 'result_date': date})
            rec._engine_write({
                'custody_type': 'company', 'custody_partner_id': False, 'location_id': location.id,
                'holder_id': (location.responsible_id or self.env.user).id,
                'custody_since': fields.Datetime.now(),
            })
            ev = rec._log('endorsement_returned', reason, before=before, attachments=attachments)
            rec._acc_event('endorse_return', event=ev, date=date)
            rec._refresh_follow_up()

    def _do_endorsement_bounced(self, *, date, reason_id=None, reason_text='', ref='', fees=0.0, attachments=None):
        """بنك المورد رفض الشيك بعد التقديم. الأصل يبقى لدى المورد حتى يُسترد."""
        self._require_group('accountant')
        self._guard('endorse_bounce', require={'custody_type': ('supplier',)})
        for rec in self:
            end = rec._endorsement_active()
            if not reason_text:
                raise UserError(_('Enter the original rejection reason.'))
            before = rec._snapshot()
            with engine():
                att = self.env['octa.cheque.attempt'].sudo().create({
                    'cheque_id': rec.id, 'attempt_no': rec._next_attempt_no(), 'kind': 'supplier',
                    'state': 'rejected', 'presented_date': date, 'result_date': date, 'bank_ref': ref,
                    'fees': fees, 'reject_reason_id': reason_id.id if reason_id else False,
                    'reject_text': reason_text,
                })
                end.sudo().write({'state': 'bounced', 'result_date': date, 'reject_text': reason_text})
            rec._engine_write({'state': 'rejected', 'follow_up': 'recovery',
                               'follow_up_note': _('The original is with vendor %s after the bank rejection and must be recovered.',
                                                  end.supplier_id.name)[:200]})
            ev = rec._log('rejected', reason_text, before=before, ref=ref, attempt=att, attachments=attachments)
            rec._acc_event('endorse_bounce', event=ev, attempt=att, date=date)

    def _do_endorsement_paper_back(self, *, date, location, reason='', attachments=None):
        """استلام الأصل المرفوض من المورد: تُوقف تخصيصات مستحقات المورد ويبقى الشيك مرفوضًا لدى الشركة."""
        self._require_group('accountant', 'custodian')
        self._guard('endorse_paper_back', require={'custody_type': ('supplier',)})
        for rec in self:
            end = rec.endorsement_ids.filtered(lambda e: e.state == 'bounced')[:1]
            if not end:
                raise UserError(_('There is no rejected endorsement of this cheque.'))
            if not location:
                raise UserError(_('Set the custody location.'))
            before = rec._snapshot()
            rec.allocation_ids.filtered(lambda a: a.state == 'active' and a.endorsement_id == end)\
                ._release_unsettled(reason=_('Rejected after Endorsement, Original Returned'))
            with engine():
                end.sudo().write({'paper_back_date': date})
            rec._engine_write({
                'custody_type': 'company', 'custody_partner_id': False, 'location_id': location.id,
                'holder_id': (location.responsible_id or self.env.user).id,
                'custody_since': fields.Datetime.now(),
            })
            rec._log('endorsement_bounced', reason, before=before, attachments=attachments)
            rec._acc_event('endorse_paper_back', date=date)
            rec._refresh_follow_up()
