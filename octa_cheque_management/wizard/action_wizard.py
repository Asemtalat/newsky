# -*- coding: utf-8 -*-
"""نموذج موحَّد لإجراءات الشيك التي تحتاج بيانات إضافية (تاريخ، مرجع بنك، سبب ...).

لا يحتوي منطقًا أعمالًا: كل إجراء يستدعي دالة ``_do_*`` في الشيك التي تُعيد التحقق من الصلاحية والحالة
والأبعاد على السيرفر. الواجهة تخفي الأزرار غير المناسبة، لكن الحماية الفعلية في السيرفر.
"""
from odoo import api, fields, models, _
from odoo.exceptions import UserError

from ..models.common import field_labels, join_list


KEYS = {
    'allocate': 'Add an allocation to an approved cheque',
    'alloc_release': 'Stop an allocation of an open cheque (correction)',
    'dup_review': 'Review a Possible Duplicate',
    'bank_keep': 'Deliver to Bank for Safekeeping',
    'present': 'Present for Collection',
    'withdraw_request': 'Request Withdrawal from Bank',
    'withdraw_confirm': 'Confirm the recovery of the original from the bank',
    'withdraw_cancel': 'Cancel Withdrawal Request',
    'collect': 'Confirm Collection',
    'reject': 'Record Bank Rejection',
    'return_customer': 'Return the cheque to the customer',
    'guarantee_release': 'Return a Guarantee Cheque',
    'guarantee_convert': 'Convert Guarantee to Settlement',
    'lost': 'Record Loss / Damage',
    'found': 'Original Found',
    'follow_up': 'Record Follow-up',
    'correct': 'Correct Cheque Data',
    'correct_amount': 'Correct the cheque amount (entry mistake)',
    'cancel_draft': 'Cancel Draft',
    'write_out': 'Write the Cheque',
    'sign_out': 'Sign the Cheque',
    'deliver_out': 'Deliver to Vendor',
    'cash_out': 'Confirm the payment of a company cheque',
    'supplier_return': 'Returned by Vendor',
    'bank_reject_out': 'Bank rejection of a company cheque',
    'stop_request': 'Request Stop Payment',
    'stop_reply': 'Bank reply to the stop request',
    'void_stopped': 'Void a cheque with stopped payment',
    'cancel_before_delivery': 'Cancelled before delivery',
    'endorse_collect': 'Confirm Vendor Collection',
    'endorse_return': 'Cheque returned by the vendor before presentation',
    'endorse_bounce': 'Bank rejection after endorsement',
    'endorse_paper_back': 'Original received from the vendor',
    'approve_opening': 'Approve Opening Balance',
    'acc_retry': 'Retry Accounting Posting',
    'cash_receive': 'Hand the withdrawn cash over to the safe',
    'cash_receive_undo': 'Undo withdrawn cash handover (correction)',
    'confirm_undo': 'Undo collection / payment confirmation (correction)',
    'set_kind': 'Change the cheque type',
    'direct_account': 'Set the counterpart account (direct cheque)',
    'adv_unapply': 'Cancel an allocation from an advance balance',
    'adv_close': 'Close an advance balance (refund / settlement)',
    'adv_reopen': 'Reopen an advance balance',
}

# المجموعة الدنيا لفتح كل إجراء. تطابق ما تفرضه دالة _do_* في المحرك (أي مجموعة من القائمة تكفي، والمجموعات الأعلى
# تشمل الأدنى). الواجهة تخفي الزر بها، والسيرفر يرفض الفتح بها قبل عرض النموذج، والاختبارات تتحقق من تطابق الثلاثة.
# «follow_up»: الملاحظة والنزاع للمحاسب، و«المتابعة القانونية» تُفحص عند التنفيذ (معتمد مالي).
KEY_GROUPS = {
    'allocate': ('accountant',),
    'alloc_release': ('accountant',),
    'dup_review': ('accountant',),
    'bank_keep': ('accountant', 'custodian'),
    'present': ('accountant', 'custodian'),
    'withdraw_request': ('accountant', 'custodian'),
    'withdraw_confirm': ('accountant', 'custodian'),
    'withdraw_cancel': ('accountant', 'custodian'),
    'collect': ('accountant',),
    'reject': ('accountant',),
    'return_customer': ('accountant', 'custodian'),
    'guarantee_release': ('accountant', 'custodian'),
    'guarantee_convert': ('approver',),
    'lost': ('accountant',),
    'found': ('accountant',),
    'follow_up': ('accountant',),
    'correct': ('approver',),
    'correct_amount': ('approver',),
    'cancel_draft': ('accountant',),
    'write_out': ('accountant', 'custodian'),
    'sign_out': ('approver',),
    'deliver_out': ('accountant', 'custodian'),
    'cash_out': ('accountant',),
    'supplier_return': ('accountant', 'custodian'),
    'bank_reject_out': ('accountant',),
    'stop_request': ('accountant',),
    'stop_reply': ('accountant',),
    'void_stopped': ('approver',),
    'cancel_before_delivery': ('accountant',),
    'endorse_collect': ('accountant',),
    'endorse_return': ('accountant', 'custodian'),
    'endorse_bounce': ('accountant',),
    'endorse_paper_back': ('accountant', 'custodian'),
    'approve_opening': ('approver',),
    'acc_retry': ('accountant',),
    'cash_receive': ('accountant', 'custodian'),
    'cash_receive_undo': ('approver',),
    'confirm_undo': ('approver',),
    'set_kind': ('approver',),
    'direct_account': ('accountant',),
    'adv_unapply': ('accountant',),
    'adv_close': ('approver',),
    'adv_reopen': ('approver',),
}
assert set(KEY_GROUPS) == set(KEYS), set(KEYS) ^ set(KEY_GROUPS)


class OctaChequeActionWizard(models.TransientModel):
    _name = 'octa.cheque.action.wizard'
    _description = 'Cheque Action'

    cheque_id = fields.Many2one('octa.cheque', string='Cheque', required=True, ondelete='cascade')
    action_key = fields.Selection(list(KEYS.items()), string='Action', required=True)
    action_title = fields.Char(compute='_compute_title', string='Action Title')
    obligation_direction = fields.Char(compute='_compute_title', string='Obligation Direction')
    partner_commercial_id = fields.Many2one('res.partner', related='cheque_id.partner_id.commercial_partner_id',
                                            string='Customer / Vendor (commercial entity)')
    company_id = fields.Many2one(related='cheque_id.company_id')
    direction = fields.Selection(related='cheque_id.direction')
    currency_id = fields.Many2one(related='cheque_id.currency_id')
    cheque_amount = fields.Monetary(related='cheque_id.amount', currency_field='currency_id', string='Cheque Amount')
    place_text = fields.Char(related='cheque_id.place_text', string='Location of Original')

    date = fields.Date(string='Date', default=fields.Date.context_today)
    acc_date = fields.Date(string='Accounting Entry Date (optional)',
                           help='Used only when posting is enabled; leave it empty to use the event date. It must be changed if '
                                'the event date is in a locked period.')
    reference = fields.Char(string='Reference (bank / document / receipt)')
    bank_ref = fields.Char(string='Bank Reference')
    reason = fields.Text(string='Reason / Note')
    note = fields.Text(string='Description')
    receiver = fields.Char(string='Receiver Name')
    signatory = fields.Char(string='Signatory')
    payee_name = fields.Char(string='Written Payee')
    bank_id = fields.Many2one('res.bank', string='Bank')
    journal_id = fields.Many2one('account.journal', string='Company Bank Account',
                                 domain="[('type', '=', 'bank'), ('company_id', '=', company_id)]")
    location_id = fields.Many2one('octa.cheque.location', string='Custody Location',
                                  domain="[('company_id', '=', company_id)]")
    holder_id = fields.Many2one('res.users', string='Custodian')
    fees = fields.Monetary(string='Bank Charges', currency_field='currency_id')
    fee_note = fields.Char(string='Charges Description')
    reason_id = fields.Many2one('octa.cheque.reject.reason', string='Rejection Reason Category')
    reason_text = fields.Text(string='Rejection Reason as Received from the Bank')
    payment_id = fields.Many2one('account.payment', string='Link a recorded payment ("Record only" policy)',
                                 domain="[('state', 'not in', ('draft', 'canceled')), ('company_id', '=', company_id)]")
    leaf_state = fields.Selection([('cancelled', 'Cancelled'), ('damaged', 'Damaged')], string='Leaf Status',
                                  default='cancelled')
    stop_result = fields.Selection([('confirmed', 'The Bank Confirmed the Stop'), ('denied', 'Could Not Stop')],
                                   string='Bank Reply', default='confirmed')
    follow_kind = fields.Selection([('note', 'Follow-up Note'), ('dispute', 'Dispute'), ('recovery', 'Urgent Recovery'),
                                    ('legal', 'Recorded Legal Follow-up'), ('none', 'End Follow-up')],
                                   string='Follow-up Type', default='note')
    attachment_ids = fields.Many2many('ir.attachment', 'octa_cheque_wiz_attachment_rel', 'wiz_id', 'attachment_id',
                                      string='Supporting Attachments')
    # تخصيص
    obligation_id = fields.Many2one('octa.cheque.obligation', string='Obligation', check_company=True)
    amount = fields.Monetary(string='Amount', currency_field='currency_id')
    # دفعة مقدمة / سحب نقدي
    cheque_state = fields.Selection(related='cheque_id.state', string='Cheque Status')
    payment_kind = fields.Selection(related='cheque_id.payment_kind', string='Current Cheque Type')
    advance_available = fields.Monetary(related='cheque_id.unallocated_amount', currency_field='currency_id',
                                        string='Advance Balance Available for Allocation')
    allocation_id = fields.Many2one(
        'octa.cheque.allocation', string='Allocation to Cancel',
        domain="[('cheque_id', '=', cheque_id), ('is_late', '=', True), ('state', '=', 'active')]")
    release_allocation_id = fields.Many2one(
        'octa.cheque.allocation', string='Allocation to Stop',
        domain="[('cheque_id', '=', cheque_id), ('state', '=', 'active'), ('is_late', '=', False), "
               "('endorsement_id', '=', False)]")
    new_payment_kind = fields.Selection(
        [('obligation', 'Obligation Settlement'), ('advance', 'Advance payment (no obligation)'),
         ('direct', 'Direct receipt on an account')], string='New Type')
    new_payment_kind_out = fields.Selection(
        [('obligation', 'Obligation Settlement'), ('advance', 'Advance payment (no obligation)'),
         ('cash_withdrawal', 'Cash Withdrawal to Fund the Safe'), ('direct', 'Direct payment on an account')],
        string='New Type (outgoing)')
    direct_account_id = fields.Many2one(
        'account.account', string='Counterpart Account', check_company=True,
        domain="[('account_type', 'not in', ('asset_cash', 'liability_credit_card', 'off_balance'))]")
    auto_advance = fields.Boolean(compute='_compute_auto_advance')
    cash_journal_id = fields.Many2one('account.journal', string='Receiving Safe',
                                      domain="[('type', '=', 'cash'), ('company_id', '=', company_id)]")
    received_amount = fields.Monetary(string='Amount Actually Received in the Safe', currency_field='currency_id')
    # تصحيح
    new_cheque_number = fields.Char(string='Cheque Number')
    new_amount = fields.Monetary(string='Correct Amount (as on the cheque)', currency_field='currency_id')
    current_amount = fields.Monetary(related='cheque_id.amount', string='Amount Recorded Now',
                                     currency_field='currency_id')
    new_cheque_date = fields.Date(string='Cheque Date')
    new_drawee_bank_id = fields.Many2one('res.bank', string='Drawee Bank')
    new_drawee_branch = fields.Char(string='Branch')
    new_drawer_account_no = fields.Char(string='Drawer Account Number')
    new_drawer_name = fields.Char(string='Drawer Name')
    new_payee_name = fields.Char(string='Written Payee (new)')
    new_drawer_id = fields.Many2one('res.partner', string='Actual Drawer (third party)')
    # رصيد افتتاحي
    open_custody = fields.Selection([
        ('company', 'With the Company'), ('bank_keep', 'Kept at the Bank'), ('bank_presented', 'Presented for Collection'),
        ('supplier', 'With the vendor (issued and delivered)'),
    ], string='Cheque Location at Opening', default='company')
    open_date = fields.Date(string='Opening Date', default=fields.Date.context_today)
    acc_previous = fields.Boolean(string='Accounting entry already recorded', default=True,
                                  help='The system creates no entry for this cheque during its whole life. Keep it enabled for any cheque that was already booked.')
    prior_move_id = fields.Many2one('account.move', string='Earlier Entry', domain="[('company_id', '=', company_id)]")
    opening_note = fields.Char(string='Opening Balance Document')

    @api.depends('action_key', 'cheque_id')
    def _compute_auto_advance(self):
        """تنبيه في معالج التحصيل / الصرف: على الشيك مبلغ غير مخصص سيُعامل كدفعة مقدمة عند التأكيد."""
        for rec in self:
            rec.auto_advance = bool(rec.action_key in ('collect', 'cash_out') and rec.cheque_id
                                    and rec.cheque_id._adv_auto_applicable())

    @api.depends('action_key', 'cheque_id.direction')
    def _compute_title(self):
        titles = self._action_titles()
        for rec in self:
            rec.action_title = titles.get(rec.action_key, '')
            rec.obligation_direction = 'receivable' if rec.cheque_id.direction == 'in' else 'payable'

    @api.model
    def _action_titles(self):
        return field_labels(self.env, self._name, 'action_key')

    # ── القيم الافتراضية ─────────────────────────────────────────────
    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        cheque = self.env['octa.cheque'].browse(res.get('cheque_id') or self.env.context.get('default_cheque_id'))
        if cheque:
            st = cheque._settings()
            res.setdefault('bank_id', (cheque.collecting_bank_id or cheque.custody_bank_id).id or False)
            res.setdefault('journal_id', cheque.journal_id.id or False)
            res.setdefault('location_id', st.default_location_id.id or cheque.location_id.id or False)
            res.setdefault('payee_name', cheque.payee_name)
            res.setdefault('new_cheque_number', cheque.cheque_number)
            res.setdefault('new_amount', cheque.amount)
            res.setdefault('new_cheque_date', cheque.cheque_date)
            res.setdefault('new_drawee_bank_id', cheque.drawee_bank_id.id or False)
            res.setdefault('new_drawee_branch', cheque.drawee_branch)
            res.setdefault('new_drawer_name', cheque.drawer_name)
            res.setdefault('new_payee_name', cheque.payee_name)
            res.setdefault('new_drawer_id', cheque.drawer_id.id or False)
            res.setdefault('new_drawer_account_no', cheque.sudo().drawer_account_no)
            key = res.get('action_key') or self.env.context.get('default_action_key')
            if key == 'cash_receive':
                res.setdefault('cash_journal_id', st.cash_default_journal_id.id or False)
                res.setdefault('received_amount', cheque.amount)
            elif key == 'set_kind':
                target = 'advance' if cheque.payment_kind == 'obligation' else 'obligation'
                res.setdefault('new_payment_kind', target)
                res.setdefault('new_payment_kind_out', target)
            if key in ('set_kind', 'direct_account'):
                res.setdefault('direct_account_id', cheque.direct_account_id.id or False)
            elif key == 'adv_unapply':
                late = cheque.allocation_ids.filtered(lambda a: a.is_late and a.state == 'active')
                if len(late) == 1:
                    res.setdefault('allocation_id', late.id)
            elif key == 'alloc_release':
                live = cheque.allocation_ids.filtered(
                    lambda a: a.state == 'active' and not a.is_late and not a.endorsement_id)
                if len(live) == 1:
                    res.setdefault('release_allocation_id', live.id)
        return res

    # ── التنفيذ ──────────────────────────────────────────────────────
    def _need(self, *names):
        labels = {f: self._fields[f]._description_string(self.env) for f in names}
        missing = [labels[n] for n in names if not self[n]]
        if missing:
            raise UserError(_('Required data: %s', join_list(self.env, missing)))

    def action_confirm(self):
        self.ensure_one()
        cheque = self.cheque_id
        handler = getattr(self, '_run_%s' % self.action_key, None)
        if not handler:
            raise UserError(_('Unknown action.'))
        atts = self.attachment_ids
        if self.acc_date:
            cheque = cheque.with_context(octa_acc_date=self.acc_date)
        result = handler(cheque, atts)
        if atts:
            atts.sudo().write({'res_model': 'octa.cheque', 'res_id': cheque.id})
        return result or {'type': 'ir.actions.act_window_close'}

    def _run_allocate(self, ch, atts):
        ch._require_group('accountant')
        self._need('obligation_id', 'amount')
        if ch.state in ('collected', 'cashed'):
            # بعد التحصيل / الصرف: تخصيص من رصيد «دفعة مقدمة» فقط (قيد تحويل، لا قيد بنك جديد)
            if ch.payment_kind != 'advance':
                raise UserError(_('Allocation after collection / payment is available for an "Advance payment" cheque only.'))
        elif ch.state not in ('open', 'rejected'):
            raise UserError(_('An allocation is added to an open or rejected cheque (a draft is allocated directly in the form).'))
        if ch.purpose == 'guarantee':
            raise UserError(_('A guarantee cheque is not allocated.'))
        if ch.payment_kind in ('cash_withdrawal', 'direct'):
            raise UserError(_('A "%s" cheque is not allocated to obligations.',
                              dict(ch._fields['payment_kind']._description_selection(self.env)).get(ch.payment_kind)))
        ch._lock()
        if ch.direction == 'in' and self.obligation_id.direction != 'receivable':
            raise UserError(_('Allocation is for customer receivables; vendor payables are covered by endorsement.'))
        if ch.direction == 'out' and self.obligation_id.direction != 'payable':
            raise UserError(_('An outgoing cheque is allocated to vendor payables.'))
        ch._add_allocation(self.obligation_id, self.amount)

    def _run_dup_review(self, ch, atts):
        ch._require_group('accountant')
        self._need('reason')
        if ch.state != 'draft':
            raise UserError(_('Review the duplicate before approving.'))
        ch._lock()
        if ch.duplicate_state == 'blocked':
            raise UserError(_('The cheque is a confirmed duplicate and cannot be overridden.'))
        ch._engine_write({'duplicate_reviewed': True, 'duplicate_note': (self.reason or '')[:200]})
        ch._log('note', _('Duplicate review: %s', self.reason))

    def _run_bank_keep(self, ch, atts):
        self._need('bank_id', 'journal_id')
        ch._do_bank_keep(bank=self.bank_id, journal=self.journal_id, ref=self.reference or '',
                         date=self.date, attachments=atts)

    def _run_present(self, ch, atts):
        self._need('bank_id', 'journal_id', 'date')
        ch._do_present(bank=self.bank_id, journal=self.journal_id, date=self.date, ref=self.reference or '',
                       attachments=atts)

    def _run_withdraw_request(self, ch, atts):
        self._need('reason')
        ch._do_withdraw_request(reason=self.reason, date=self.date)

    def _run_withdraw_confirm(self, ch, atts):
        self._need('location_id')
        ch._do_withdraw_confirm(location=self.location_id, holder=self.holder_id, ref=self.reference or '',
                                reason=self.reason or '', attachments=atts)

    def _run_withdraw_cancel(self, ch, atts):
        ch._do_withdraw_cancel(reason=self.reason or '')

    def _run_collect(self, ch, atts):
        self._need('date')
        ch._do_collect(date=self.date, ref=self.reference or '', fees=self.fees, fee_note=self.fee_note or '',
                       payment=self.payment_id or None, acc_date=self.acc_date, attachments=atts)

    def _run_reject(self, ch, atts):
        self._need('date', 'reason_text')
        ch._do_reject(date=self.date, ref=self.reference or '', reason_id=self.reason_id,
                      reason_text=self.reason_text, fees=self.fees, fee_note=self.fee_note or '', attachments=atts)

    def _run_return_customer(self, ch, atts):
        self._need('date')
        ch._do_return_customer(date=self.date, receiver=self.receiver or '', reason=self.reason or '',
                               ref=self.reference or '', attachments=atts)

    def _run_guarantee_release(self, ch, atts):
        self._need('date')
        ch._do_guarantee_release(date=self.date, receiver=self.receiver or '', reason=self.reason or '',
                                 attachments=atts)

    def _run_guarantee_convert(self, ch, atts):
        self._need('reason')
        ch._do_guarantee_convert(reason=self.reason, attachments=atts)

    def _run_lost(self, ch, atts):
        self._need('reason')
        ch._do_mark_lost(reason=self.reason, date=self.date, attachments=atts)

    def _run_found(self, ch, atts):
        ch._do_found(reason=self.reason or '')

    def _run_follow_up(self, ch, atts):
        self._need('follow_kind', 'note')
        ch._do_follow_up(kind=self.follow_kind, note=self.note, attachments=atts)

    def _run_correct(self, ch, atts):
        self._need('reason')
        vals = {}
        mapping = {
            'cheque_number': 'new_cheque_number', 'cheque_date': 'new_cheque_date',
            'drawee_branch': 'new_drawee_branch', 'drawer_account_no': 'new_drawer_account_no',
            'drawer_name': 'new_drawer_name', 'payee_name': 'new_payee_name',
        }
        for target, src in mapping.items():
            new = self[src]
            old = ch.sudo()[target]
            if (new or False) != (old or False):
                vals[target] = new
        for target, src in (('drawee_bank_id', 'new_drawee_bank_id'), ('drawer_id', 'new_drawer_id')):
            new = self[src]
            if new.id != ch[target].id:
                vals[target] = new.id or False
        if not vals:
            raise UserError(_('You did not change anything.'))
        ch._do_correct(vals=vals, reason=self.reason, attachments=atts)

    def _run_correct_amount(self, ch, atts):
        self._need('new_amount', 'reason')
        ch._do_correct_amount(amount=self.new_amount, reason=self.reason, attachments=atts)

    def _run_cancel_draft(self, ch, atts):
        ch._do_cancel_draft(reason=self.reason or '')

    def _run_write_out(self, ch, atts):
        ch._do_write_out(date=self.date, payee_name=self.payee_name or '')

    def _run_sign_out(self, ch, atts):
        ch._do_sign_out(signatory=self.signatory or '', date=self.date)

    def _run_deliver_out(self, ch, atts):
        self._need('date')
        ch._do_deliver_out(date=self.date, receiver=self.receiver or '', ref=self.reference or '', attachments=atts)

    def _run_cash_out(self, ch, atts):
        self._need('date')
        ch._do_cash_out(date=self.date, ref=self.reference or '', bank_ref=self.bank_ref or '',
                        payment=self.payment_id or None, acc_date=self.acc_date, attachments=atts)

    def _run_supplier_return(self, ch, atts):
        self._need('date')
        ch._do_supplier_return(date=self.date, reason=self.reason or '', receiver=self.receiver or '',
                               location=self.location_id, leaf_state=self.leaf_state, attachments=atts)

    def _run_bank_reject_out(self, ch, atts):
        self._need('date', 'reason_text')
        ch._do_bank_reject_out(date=self.date, reason_id=self.reason_id, reason_text=self.reason_text,
                               ref=self.reference or '', fees=self.fees, fee_note=self.fee_note or '',
                               attachments=atts)

    def _run_stop_request(self, ch, atts):
        self._need('date', 'reason')
        ch._do_stop_request(date=self.date, reason=self.reason, ref=self.reference or '', attachments=atts)

    def _run_stop_reply(self, ch, atts):
        self._need('date', 'stop_result')
        ch._do_stop_reply(confirmed=self.stop_result == 'confirmed', date=self.date, ref=self.reference or '',
                          note=self.note or '', attachments=atts)

    def _run_void_stopped(self, ch, atts):
        self._need('date')
        ch._do_void_stopped(date=self.date, reason=self.reason or '', location=self.location_id,
                            receiver=self.receiver or '', leaf_state=self.leaf_state)

    def _run_cancel_before_delivery(self, ch, atts):
        self._need('reason')
        ch._do_cancel_before_delivery(reason=self.reason, leaf_state=self.leaf_state)

    def _run_endorse_collect(self, ch, atts):
        self._need('date')
        ch._do_endorsement_collected(date=self.date, ref=self.reference or '', fees=self.fees,
                                     attachments=atts, acc_date=self.acc_date)

    def _run_endorse_return(self, ch, atts):
        self._need('date', 'location_id')
        ch._do_endorsement_returned(date=self.date, location=self.location_id, reason=self.reason or '',
                                    attachments=atts)

    def _run_endorse_bounce(self, ch, atts):
        self._need('date', 'reason_text')
        ch._do_endorsement_bounced(date=self.date, reason_id=self.reason_id, reason_text=self.reason_text,
                                   ref=self.reference or '', fees=self.fees, attachments=atts)

    def _run_endorse_paper_back(self, ch, atts):
        self._need('date', 'location_id')
        ch._do_endorsement_paper_back(date=self.date, location=self.location_id, reason=self.reason or '',
                                      attachments=atts)

    def _run_acc_retry(self, ch, atts):
        ch._do_acc_retry(acc_date=self.acc_date)

    def _run_cash_receive(self, ch, atts):
        self._need('date')
        ch._do_cash_receive(date=self.date, journal=self.cash_journal_id or None, amount=self.received_amount,
                            note=self.reason or '', acc_date=self.acc_date, attachments=atts)

    def _run_cash_receive_undo(self, ch, atts):
        self._need('reason')
        ch._do_cash_receive_undo(reason=self.reason, acc_date=self.acc_date)

    def _run_alloc_release(self, ch, atts):
        self._need('release_allocation_id', 'reason')
        if self.release_allocation_id.cheque_id != ch:
            raise UserError(_('The chosen allocation does not belong to this cheque.'))
        self.release_allocation_id.action_release_manual(reason=self.reason)

    def _run_confirm_undo(self, ch, atts):
        self._need('reason')
        ch._do_confirm_undo(reason=self.reason, attachments=atts)

    def _run_set_kind(self, ch, atts):
        field = 'new_payment_kind_out' if ch.direction == 'out' else 'new_payment_kind'
        self._need(field, 'reason')
        ch._do_set_kind(kind=self[field], reason=self.reason,
                        account=self.direct_account_id if self[field] == 'direct' else None)

    def _run_direct_account(self, ch, atts):
        self._need('direct_account_id')
        ch._do_set_direct_account(account=self.direct_account_id, reason=self.reason or '')

    def _run_adv_unapply(self, ch, atts):
        self._need('allocation_id', 'reason')
        if self.allocation_id.cheque_id != ch:
            raise UserError(_('The chosen allocation does not belong to this cheque.'))
        self.allocation_id.with_context(ch.env.context).action_unapply_advance(reason=self.reason)

    def _run_adv_close(self, ch, atts):
        self._need('reason', 'date')
        ch._do_adv_close(reason=self.reason, date=self.date)

    def _run_adv_reopen(self, ch, atts):
        self._need('reason')
        ch._do_adv_reopen(reason=self.reason)

    def _run_approve_opening(self, ch, atts):
        self._need('open_date', 'open_custody', 'opening_note')
        ch._do_approve_opening(
            custody=self.open_custody, open_date=self.open_date, bank=self.bank_id, journal=self.journal_id,
            location=self.location_id, acc_previous=self.acc_previous, prior_move=self.prior_move_id,
            note=self.opening_note, attachments=atts, presented_date=self.date)
