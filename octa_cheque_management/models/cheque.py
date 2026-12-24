# -*- coding: utf-8 -*-
import psycopg2.errors

from datetime import timedelta

from odoo import api, fields, models, Command, _
from odoo.exceptions import UserError, ValidationError, AccessError
from odoo.tools import float_compare

from .common import (
    join_list, field_labels,
    engine, in_engine, is_sod_done, add_business_days, norm_number, bool_search, ACTION_MATRIX,
    DIRECTIONS, PURPOSES, STATES, CUSTODY_TYPES, BANK_POSITIONS, FOLLOW_UP, OUT_STAGES, FINAL_STATES,
    PAYMENT_KINDS, NO_ALLOCATION_KINDS,
)

# حقول الهوية: لا تُعدَّل بعد الاعتماد إلا بإجراء تصحيح معتمد
IDENTITY_FIELDS = {
    'direction', 'purpose', 'amount', 'currency_id', 'company_id', 'cheque_number', 'cheque_date',
    'partner_id', 'drawer_id', 'drawer_name', 'payee_name', 'drawee_bank_id', 'drawee_branch',
    'drawer_account_no', 'leaf_id', 'book_id',
    # نوع الشيك (سداد التزامات / دفعة مقدمة / سحب نقدي / مباشر) يحدد الأثر المحاسبي كله؛ لا يتغير بعد الاعتماد
    'payment_kind', 'direct_label', 'direct_account_id',
}
# حقول الحالة والأبعاد: لا تُكتب إلا من داخل المحرك
STATE_FIELDS = {
    'state', 'custody_type', 'location_id', 'holder_id', 'custody_bank_id', 'custody_partner_id',
    'bank_position', 'withdrawal_state', 'stop_state', 'out_stage', 'follow_up', 'name',
    'custody_since', 'is_opening', 'approved_by_id', 'approved_date', 'prev_state',
    'acc_recorded_previously', 'prior_move_id', 'opening_note',
    # علامة مراجعة التكرار تُوضَع من معالج «مراجعة التكرار» فقط (سبب إلزامي + حدث في السجل)
    'duplicate_reviewed', 'duplicate_note',
    # الدفعة المقدمة والسحب النقدي: حالة الترحيل المعلّق واستلام النقدية بالخزنة يكتبها المحرك وحده
    'adv_pending', 'adv_note', 'adv_closed', 'adv_close_note', 'adv_closed_date', 'adv_auto',
    'cash_state', 'cash_received_date', 'cash_received_amount', 'cash_shortage',
    'cash_journal_id', 'cash_receiver_id',
}


class OctaCheque(models.Model):
    _name = 'octa.cheque'
    _description = 'Cheque'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'cheque_date desc, id desc'
    _check_company_auto = True
    _rec_names_search = ['name', 'cheque_number', 'partner_id', 'drawer_name']

    # ── الهوية ───────────────────────────────────────────────────────
    name = fields.Char(string='Internal Number', readonly=True, copy=False, default='/', index=True)
    direction = fields.Selection(DIRECTIONS, string='Direction', required=True, index=True, tracking=True,
                                 default=lambda s: s.env.context.get('default_direction', 'in'))
    purpose = fields.Selection(PURPOSES, string='Purpose', required=True, default='payment', tracking=True)
    payment_kind = fields.Selection(
        PAYMENT_KINDS, string='Cheque Type', required=True, default='obligation', tracking=True, copy=False,
        index=True,
        help='• Obligation settlement: the usual behaviour (allocated to installments / dues).\n• Advance '
             'payment: a cheque from a customer or to a vendor without an open obligation; it is booked when '
             'collected / cashed in the advance payments account and allocated later to the invoice when it '
             'exists.\n• Cash withdrawal: an outgoing cheque in the name of a bearer (employee), who cashes '
             'it at the bank and hands the cash over to the company safe.\n• Direct receipt / payment: it has '
             'no obligation and will not have one (expense, tax, loan installment, refund, capital, other '
             'income): it is booked when collected / cashed directly on the "Counterpart Account" and leaves '
             'no balance to follow up.\nThe type is set before the approval; afterwards it changes only with '
             'the approved "Change Cheque Type" action.')
    direct_label = fields.Char(
        string='Direct Receipt / Payment Description', copy=False, tracking=True,
        help='Why this cheque has no obligation: electricity expense, tax, loan installment, customer refund, capital increase ...')
    direct_account_id = fields.Many2one(
        'account.account', string='Counterpart Account', copy=False, tracking=True, check_company=True,
        ondelete='restrict',
        domain="[('account_type', 'not in', ('asset_cash', 'liability_credit_card', 'off_balance'))]",
        help='The account on which a direct cheque is booked against the bank when collected / cashed (with '
             'posting enabled). Incoming: from the bank account to this account. Outgoing: from this account '
             'to the bank account. Not needed with the "Record only" policy.')
    company_id = fields.Many2one('res.company', string='Company', required=True, index=True,
                                 default=lambda s: s.env.company)
    currency_id = fields.Many2one('res.currency', string='Currency', required=True,
                                  default=lambda s: s.env.company.currency_id)
    amount = fields.Monetary(string='Amount', currency_field='currency_id', required=True, tracking=True)
    cheque_number = fields.Char(string='Cheque Number', index=True, tracking=True,
                                help='Kept as text with its leading zeros, as written on the cheque. For an outgoing cheque it comes from the cheque book leaf on approval.')
    cheque_date = fields.Date(string='Cheque Date (written)', required=True, tracking=True, index=True)
    receipt_date = fields.Date(string='Receipt / Delivery Date', tracking=True)
    agreed_date = fields.Date(string='Agreed Presentation Date', tracking=True)
    due_date_eff = fields.Date(string='Required Actual Presentation Date', compute='_compute_due_date_eff',
                               store=True, index=True)
    partner_id = fields.Many2one('res.partner', string='Customer / Vendor', required=True, index=True,
                                 tracking=True, check_company=True)
    partner_commercial_id = fields.Many2one('res.partner', related='partner_id.commercial_partner_id',
                                            string='Customer / Vendor (commercial entity)')
    drawer_id = fields.Many2one('res.partner', string='Actual Drawer (third party)', check_company=True)
    drawer_name = fields.Char(string='Drawer Name (text)')
    payee_name = fields.Char(string='Payee Written on the Cheque')
    drawee_bank_id = fields.Many2one('res.bank', string='Drawee Bank')
    drawee_branch = fields.Char(string='Branch')
    drawer_account_no = fields.Char(string='Drawer Account Number', copy=False,
                                    groups='octa_cheque_management.group_cheque_accountant,'
                                           'octa_cheque_management.group_cheque_custodian')
    drawer_account_key = fields.Char(string='Account Key', compute='_compute_account_key', store=True,
                                     index=True, groups='octa_cheque_management.group_cheque_accountant,'
                                                        'octa_cheque_management.group_cheque_custodian')
    collecting_bank_id = fields.Many2one('res.bank', string='Collection Bank')
    journal_id = fields.Many2one('account.journal', string='Company Bank Account', check_company=True,
                                 domain="[('type', '=', 'bank')]")
    book_id = fields.Many2one('octa.cheque.book', string='Cheque Book', check_company=True, copy=False)
    leaf_id = fields.Many2one('octa.cheque.leaf', string='Cheque Leaf', copy=False, ondelete='restrict')
    image_front = fields.Image(string='Front Image', max_width=1600, max_height=1600, attachment=True,
                               groups='octa_cheque_management.group_cheque_accountant,'
                                      'octa_cheque_management.group_cheque_custodian')
    image_back = fields.Image(string='Back Image', max_width=1600, max_height=1600, attachment=True,
                              groups='octa_cheque_management.group_cheque_accountant,'
                                     'octa_cheque_management.group_cheque_custodian')
    notes = fields.Text(string='Notes')
    payee_restricted = fields.Boolean(
        string='Restricted / First Payee Only', tracking=True,
        help='Blocks the endorsement until a financial approver reviews the restriction and records the decision.')
    prev_state = fields.Char(string='Status before Loss', copy=False)
    receipt_batch_id = fields.Many2one('octa.cheque.receipt.batch', string='Receipt', copy=False,
                                       ondelete='restrict', index=True)
    is_opening = fields.Boolean(string='Opening Balance', copy=False, readonly=True)
    opening_note = fields.Char(string='Opening Balance Document', copy=False)
    acc_recorded_previously = fields.Boolean(string='Accounting entry already recorded', copy=False)
    prior_move_id = fields.Many2one('account.move', string='Earlier Entry (receipt / issue)', copy=False,
                                    check_company=True, index='btree_not_null')

    # ── الحالة والأبعاد ──────────────────────────────────────────────
    state = fields.Selection(STATES, string='Status', default='draft', required=True, copy=False,
                             tracking=True, index=True)
    out_stage = fields.Selection(OUT_STAGES, string='Issue Stage', copy=False, tracking=True)
    custody_type = fields.Selection(CUSTODY_TYPES, string='Location of Original', default='company', copy=False,
                                    required=True, tracking=True, index=True)
    location_id = fields.Many2one('octa.cheque.location', string='Custody Location', copy=False, tracking=True,
                                  check_company=True)
    holder_id = fields.Many2one('res.users', string='Custodian', copy=False, tracking=True)
    custody_bank_id = fields.Many2one('res.bank', string='Holding Bank', copy=False)
    custody_partner_id = fields.Many2one('res.partner', string='Holder (vendor / customer)', copy=False)
    custody_since = fields.Datetime(string='In Custody Since', copy=False)
    bank_position = fields.Selection(BANK_POSITIONS, string='Bank Position', default='none', copy=False,
                                     required=True, tracking=True)
    withdrawal_state = fields.Selection([('none', 'None'), ('requested', 'Withdrawal Requested')],
                                        string='Withdrawal Request', default='none', copy=False, required=True,
                                        tracking=True)
    stop_state = fields.Selection([
        ('none', 'None'), ('requested', 'Stop requested (awaiting the bank reply)'),
        ('confirmed', 'The Bank Confirmed the Stop'), ('denied', 'The Bank Refused / Could Not Stop'),
    ], string='Stop Request', default='none', copy=False, required=True, tracking=True)
    follow_up = fields.Selection(FOLLOW_UP, string='Follow-up', default='none', copy=False, required=True,
                                 tracking=True, index=True)
    follow_up_note = fields.Char(string='Follow-up Description', copy=False)
    approved_by_id = fields.Many2one('res.users', string='Approved by', copy=False, readonly=True)
    approved_date = fields.Datetime(string='Approval Date', copy=False, readonly=True)
    endorsement_id = fields.Many2one('octa.cheque.endorsement', string='Current Endorsement', copy=False,
                                     compute='_compute_endorsement', store=True)
    endorsement_state = fields.Selection([
        ('none', 'None'), ('active', 'Endorsed — awaiting the vendor result'), ('collected', 'Collected by the vendor'),
    ], string='Endorsement Position', compute='_compute_endorsement', store=True)
    endorsee_id = fields.Many2one('res.partner', string='Endorsed to Vendor', compute='_compute_endorsement',
                                  store=True)

    # ── الدفعة المقدمة (بدون التزام) ─────────────────────────────────
    adv_pending = fields.Boolean(string='Booking of the advance / cash withdrawal is pending', copy=False, index=True, readonly=True,
                                 help='An accounting step of the cheque itself (not of a specific allocation) was not carried out: an '
                                      'account is not set in the settings or the period is locked. The operational event is recorded '
                                      'and the posting is waiting to be handled.')
    adv_note = fields.Char(string='Reason for Pending Posting', copy=False, readonly=True)
    advance_posted_amount = fields.Monetary(string='Booked as Advance', currency_field='currency_id',
                                            compute='_compute_advance', store=True)
    advance_applied_amount = fields.Monetary(string='Allocated from the Advance', currency_field='currency_id',
                                             compute='_compute_advance', store=True)
    advance_open_amount = fields.Monetary(
        string='Advance Payment Balance in Books', currency_field='currency_id', compute='_compute_advance', store=True,
        help='What is booked in the advance payments account and not allocated to an invoice yet (from the cheque entries, not from the general account).')
    adv_state = fields.Selection([
        ('none', 'Not Applicable'), ('pending', 'Pending Booking'), ('open', 'Open Advance Payment'),
        ('applied', 'Fully Allocated'), ('closed', 'Its balance was closed (refund / settlement)'),
    ], string='Advance Payment Position', compute='_compute_adv_state', store=True, index=True)
    adv_closed = fields.Boolean(
        string='The advance balance was closed', copy=False, readonly=True,
        help='The unallocated remainder of the advance was refunded to the customer / recovered from the '
             'vendor or settled outside the cheques, so it is no longer available for allocation. Closing is '
             'a documented operational decision; the refund or settlement entry is recorded in accounting '
             'and reconciled with the advance line.')
    adv_close_note = fields.Char(string='Advance Balance Closing Reason', copy=False, readonly=True)
    adv_closed_date = fields.Date(string='Advance Balance Closing Date', copy=False, readonly=True)
    adv_auto = fields.Boolean(
        string='Automatic Advance Payment', copy=False, readonly=True,
        help='The cheque was recorded as "Obligation settlement" and had an unallocated amount when its '
             'collection / payment was confirmed, so the remainder was treated as an advance payment '
             'automatically. The mark is removed if the confirmation is undone (the type goes back to what '
             'it was) or the type is changed manually.')

    # ── السحب النقدي لتغذية الخزنة ───────────────────────────────────
    cash_state = fields.Selection([
        ('none', 'Not Applicable'), ('pending', 'Cash in transit (not handed over to the safe)'),
        ('received', 'Received in the safe'), ('short', 'Received with a shortage'),
    ], string='Withdrawn Cash Position', default='none', copy=False, required=True, index=True, tracking=True)
    cash_received_date = fields.Date(string='Cash Receipt Date in the Safe', copy=False)
    cash_received_amount = fields.Monetary(string='Actually Received in the Safe', currency_field='currency_id', copy=False)
    cash_shortage = fields.Monetary(string='Withdrawal Shortage', currency_field='currency_id', copy=False)
    cash_journal_id = fields.Many2one('account.journal', string='Receiving Safe', copy=False, check_company=True,
                                      domain="[('type', '=', 'cash')]")
    cash_receiver_id = fields.Many2one('res.users', string='Received in the safe by', copy=False)
    cash_overdue = fields.Boolean(string='Cash Not Handed over in Time', compute='_compute_cash_overdue',
                                  search='_search_cash_overdue')

    # ── العلاقات ─────────────────────────────────────────────────────
    allocation_ids = fields.One2many('octa.cheque.allocation', 'cheque_id', string='Allocations')
    event_ids = fields.One2many('octa.cheque.event', 'cheque_id', string='Events')
    attempt_ids = fields.One2many('octa.cheque.attempt', 'cheque_id', string='Collection Attempts')
    entry_ids = fields.One2many('octa.cheque.entry', 'cheque_id', string='Accounting Entry')
    endorsement_ids = fields.One2many('octa.cheque.endorsement', 'cheque_id', string='Endorsements')
    alt_settlement_ids = fields.One2many('octa.cheque.alt.settlement', 'cheque_id', string='Substitute Settlements')
    portfolio_line_ids = fields.One2many('octa.cheque.portfolio.line', 'cheque_id', string='Slip Lines')
    replaced_by_ids = fields.Many2many('octa.cheque', 'octa_cheque_replacement_rel', 'old_id', 'new_id',
                                       string='Replaced by', copy=False)
    replaces_ids = fields.Many2many('octa.cheque', 'octa_cheque_replacement_rel', 'new_id', 'old_id',
                                    string='Replaces', copy=False)

    # ── أرقام وتجميعات ──────────────────────────────────────────────
    allocated_amount = fields.Monetary(string='Allocated (customer/payee side)', currency_field='currency_id',
                                       compute='_compute_allocated', store=True)
    endorsed_allocated = fields.Monetary(string='Allocated to Vendor Payables (endorsement)', currency_field='currency_id',
                                         compute='_compute_allocated', store=True)
    unallocated_amount = fields.Monetary(string='Unallocated', currency_field='currency_id',
                                         compute='_compute_allocated', store=True)
    alt_settled_total = fields.Monetary(string='Settled by Substitute', currency_field='currency_id',
                                        compute='_compute_alt', store=True)
    economic_remaining = fields.Monetary(string='Related Economic Balance', currency_field='currency_id',
                                         compute='_compute_alt', store=True)
    excess_collected = fields.Monetary(string='Over-collection after Substitute Settlement', currency_field='currency_id',
                                       copy=False)
    collected_date = fields.Date(string='Collection / Payment Date', copy=False, index=True)
    expected_collection_date = fields.Date(string='Expected Collection', compute='_compute_expected', store=True,
                                           index=True)
    forecast_in = fields.Monetary(string='Expected Incoming Flow', currency_field='currency_id',
                                  compute='_compute_expected', store=True)
    forecast_out = fields.Monetary(string='Expected Outgoing Flow', currency_field='currency_id',
                                   compute='_compute_expected', store=True)
    days_to_due = fields.Integer(string='Days to Due Date', compute='_compute_due_flags')
    is_due_soon = fields.Boolean(string='Due Soon', compute='_compute_due_flags', search='_search_due_soon')
    is_stale = fields.Boolean(string='Stale', compute='_compute_due_flags')
    event_count = fields.Integer(compute='_compute_counts', string='Number of Events')
    attempt_count = fields.Integer(compute='_compute_counts', string='Number of Attempts')
    allocation_count = fields.Integer(compute='_compute_counts', string='Number of Allocations')
    entry_count = fields.Integer(compute='_compute_counts', string='Number of Entries')
    place_text = fields.Char(string='Location of Original (text)', compute='_compute_place_text')
    duplicate_state = fields.Selection([
        ('none', 'None'), ('possible', 'Possible duplicate (missing data)'), ('blocked', 'Duplicate'),
    ], string='Duplicate Detection', compute='_compute_duplicate')
    duplicate_reviewed = fields.Boolean(string='Duplicate Reviewed', copy=False)
    duplicate_note = fields.Char(string='Duplicate Review Result', copy=False)
    guarantee_note = fields.Char(string='Guarantee Document / Reason', copy=False)
    open_attempt_id = fields.Many2one('octa.cheque.attempt', string='Open Presentation', compute='_compute_counts')
    obligation_ids = fields.Many2many('octa.cheque.obligation', string='Obligations', compute='_compute_obligations')

    # ── قيود قاعدة البيانات ─────────────────────────────────────────
    _amount_positive = models.Constraint('CHECK(amount > 0)', 'The cheque amount must be greater than zero.')
    _leaf_unique = models.Constraint('UNIQUE(leaf_id)', 'This leaf is linked to another cheque.')
    _no_confirmed_duplicate = models.UniqueIndex(
        "(company_id, drawee_bank_id, drawer_account_key, cheque_number) "
        "WHERE state <> 'cancelled' AND direction = 'in' AND drawee_bank_id IS NOT NULL "
        "AND drawer_account_key IS NOT NULL AND drawer_account_key <> ''",
        'Duplicate cheque: the same drawee bank, drawer account and number already exist.')
    _no_duplicate_out = models.UniqueIndex(
        "(company_id, journal_id, cheque_number) "
        "WHERE state <> 'cancelled' AND direction = 'out' AND journal_id IS NOT NULL "
        "AND cheque_number IS NOT NULL AND cheque_number <> ''",
        'The number of the outgoing cheque is repeated on the same bank account of the company.')

    # ── Computes ─────────────────────────────────────────────────────
    @api.depends('drawer_account_no')
    def _compute_account_key(self):
        for rec in self.sudo():
            rec.drawer_account_key = norm_number(rec.drawer_account_no)

    @api.depends('cheque_date', 'agreed_date')
    def _compute_due_date_eff(self):
        for rec in self:
            rec.due_date_eff = rec.agreed_date or rec.cheque_date

    @api.depends('endorsement_ids.state', 'endorsement_ids.supplier_id')
    def _compute_endorsement(self):
        for rec in self:
            active = rec.endorsement_ids.filtered(lambda e: e.state in ('delivered', 'collected'))[:1]
            rec.endorsement_id = active
            rec.endorsee_id = active.supplier_id
            rec.endorsement_state = {'delivered': 'active', 'collected': 'collected'}.get(active.state, 'none')

    @api.depends('allocation_ids.amount', 'allocation_ids.state', 'allocation_ids.direction', 'amount')
    def _compute_allocated(self):
        for rec in self:
            act = rec.allocation_ids.filtered(lambda a: a.state == 'active')
            rec.allocated_amount = sum(act.filtered(lambda a: a.direction == (
                'receivable' if rec.direction == 'in' else 'payable')).mapped('amount'))
            rec.endorsed_allocated = sum(act.filtered(
                lambda a: rec.direction == 'in' and a.direction == 'payable').mapped('amount'))
            rec.unallocated_amount = max(rec.amount - rec.allocated_amount, 0.0)

    @api.depends('entry_ids.kind', 'entry_ids.amount', 'entry_ids.reversed')
    def _compute_advance(self):
        for rec in self:
            live = rec.entry_ids.filtered(lambda e: not e.reversed)
            posted = sum(live.filtered(lambda e: e.kind == 'adv_post').mapped('amount'))
            applied = sum(live.filtered(lambda e: e.kind == 'adv_apply').mapped('amount'))
            rec.advance_posted_amount = posted
            rec.advance_applied_amount = applied
            rec.advance_open_amount = posted - applied

    @api.depends('payment_kind', 'state', 'unallocated_amount', 'adv_pending', 'adv_closed')
    def _compute_adv_state(self):
        """موقف الدفعة المقدمة تشغيليًا (يصلح في كل السياسات): الباقي غير المخصَّص بعد التحصيل / الصرف."""
        for rec in self:
            if rec.payment_kind != 'advance' or rec.state not in ('collected', 'cashed'):
                rec.adv_state = 'none'
            elif rec.adv_pending:
                rec.adv_state = 'pending'
            elif rec.currency_id.compare_amounts(rec.unallocated_amount, 0.0) <= 0:
                rec.adv_state = 'applied'
            elif rec.adv_closed:
                rec.adv_state = 'closed'
            else:
                rec.adv_state = 'open'

    def _cash_alert_days(self, company=None):
        st = self.env['octa.cheque.settings'].sudo().search(
            [('company_id', '=', (company or self.env.company).id)], limit=1)
        return st.cash_transit_alert_days if st else 2

    @api.depends('payment_kind', 'cash_state', 'collected_date')
    def _compute_cash_overdue(self):
        today = fields.Date.context_today(self)
        days = {}
        for rec in self:
            if rec.payment_kind != 'cash_withdrawal' or rec.cash_state != 'pending' or not rec.collected_date:
                rec.cash_overdue = False
                continue
            if rec.company_id.id not in days:
                days[rec.company_id.id] = rec._cash_alert_days(rec.company_id)
            rec.cash_overdue = (today - rec.collected_date).days > days[rec.company_id.id]

    def _search_cash_overdue(self, operator, value):
        today = fields.Date.context_today(self)
        positive = [('payment_kind', '=', 'cash_withdrawal'), ('cash_state', '=', 'pending'),
                    ('collected_date', '<', today - timedelta(days=self._cash_alert_days()))]
        return bool_search(operator, value, positive)

    @api.depends('allocation_ids.alt_settled_amount', 'allocation_ids.state', 'allocation_ids.amount', 'state')
    def _compute_alt(self):
        for rec in self:
            act = rec.allocation_ids.filtered(lambda a: a.state == 'active' and a.direction == (
                'receivable' if rec.direction == 'in' else 'payable'))
            rec.alt_settled_total = sum(act.mapped('alt_settled_amount'))
            if rec.state in ('collected', 'cashed', 'returned', 'cancelled', 'replaced', 'draft'):
                rec.economic_remaining = 0.0
            else:
                rec.economic_remaining = max(sum(act.mapped('amount')) - rec.alt_settled_total, 0.0)

    @api.depends('direction', 'state', 'purpose', 'cheque_date', 'agreed_date', 'amount', 'custody_type',
                 'collecting_bank_id', 'journal_id', 'attempt_ids.state', 'attempt_ids.expected_date',
                 'company_id', 'endorsement_state', 'stop_state')
    def _compute_expected(self):
        Settings = self.env['octa.cheque.settings']
        cache = {}
        for rec in self:
            key = rec.company_id.id
            if key not in cache:
                st = Settings.sudo().search([('company_id', '=', key)], limit=1)
                cache[key] = (st.default_clearing_days if st else 3,
                              st.weekend_days() if st else (4, 5),
                              st.holiday_dates() if st else set())
            default_days, weekend, holidays = cache[key]
            rec.expected_collection_date = False
            rec.forecast_in = rec.forecast_out = 0.0
            base = rec.agreed_date or rec.cheque_date
            if not base:
                continue
            open_att = rec.attempt_ids.filtered(lambda a: a.state == 'presented')[:1]
            if open_att and open_att.expected_date:
                expected = open_att.expected_date
            else:
                policy = self.env['octa.cheque.bank.policy'].sudo().lookup(
                    rec.company_id, rec.collecting_bank_id, rec.journal_id)
                days = policy.clearing_days if policy else default_days
                expected = add_business_days(base, days, weekend, holidays)
            rec.expected_collection_date = expected
            if rec.purpose == 'payment' and rec.state == 'open':
                if rec.direction == 'in' and rec.endorsement_state == 'none':
                    rec.forecast_in = rec.amount
                elif rec.direction == 'out':
                    rec.forecast_out = rec.amount

    @api.depends('due_date_eff', 'state', 'cheque_date')
    def _compute_due_flags(self):
        today = fields.Date.context_today(self)
        Settings = self.env['octa.cheque.settings']
        cache = {}
        for rec in self:
            key = rec.company_id.id
            if key not in cache:
                st = Settings.sudo().search([('company_id', '=', key)], limit=1)
                cache[key] = (st.alert_days if st else 7, st.validity_days if st else 0)
            alert_days, validity = cache[key]
            rec.days_to_due = (rec.due_date_eff - today).days if rec.due_date_eff else 0
            rec.is_due_soon = bool(rec.due_date_eff and rec.state == 'open'
                                   and 0 <= (rec.due_date_eff - today).days <= alert_days)
            rec.is_stale = bool(validity and rec.cheque_date and rec.state in ('open', 'rejected')
                                and (today - rec.cheque_date).days > validity)

    def _search_due_soon(self, operator, value):
        today = fields.Date.context_today(self)
        st = self.env['octa.cheque.settings'].sudo().search([('company_id', '=', self.env.company.id)], limit=1)
        days = st.alert_days if st else 7
        positive = [('state', '=', 'open'), ('due_date_eff', '>=', today),
                    ('due_date_eff', '<=', today + timedelta(days=days))]
        return bool_search(operator, value, positive)

    def _compute_counts(self):
        for rec in self:
            rec.event_count = len(rec.event_ids)
            rec.attempt_count = len(rec.attempt_ids)
            rec.allocation_count = len(rec.allocation_ids)
            rec.entry_count = len(rec.entry_ids)
            rec.open_attempt_id = rec.attempt_ids.filtered(lambda a: a.state == 'presented')[:1]

    def _compute_obligations(self):
        for rec in self:
            rec.obligation_ids = rec.allocation_ids.obligation_id

    @api.depends('custody_type', 'location_id', 'holder_id', 'custody_bank_id', 'custody_partner_id',
                 'bank_position', 'withdrawal_state', 'state')
    @api.depends_context('lang')
    def _compute_place_text(self):
        labels = self._place_labels()
        for rec in self:
            rec.place_text = rec._place_text(labels)

    @api.model
    def _place_labels(self):
        """Labels of the codes used in the place of a cheque, in the user's language."""
        labels = {'@%s' % key: label for key, label in field_labels(self.env, 'octa.cheque', 'custody_type').items()}
        labels.update({'#%s' % key: label
                       for key, label in field_labels(self.env, 'octa.cheque', 'bank_position').items()})
        labels.update({'@requested': _('(withdrawal requested)'), '@bearer': _('With the Bearer')})
        return labels

    def _place_code(self):
        self.ensure_one()
        parts = ['@%s' % self.custody_type if self.custody_type else '']
        if self.custody_type == 'company':
            parts += [self.location_id.name or '', self.holder_id.name or '']
        elif self.custody_type == 'bank':
            parts += [self.custody_bank_id.name or '', '#%s' % self.bank_position if self.bank_position else '']
            if self.withdrawal_state == 'requested':
                parts.append('@requested')
        elif self.custody_type in ('supplier', 'customer'):
            if self.payment_kind == 'cash_withdrawal':
                parts[0] = '@bearer'
            parts.append(self.custody_partner_id.name or '')
        return ' / '.join(p for p in parts if p)

    def _place_text(self, labels=None):
        labels = labels or self._place_labels()
        return ' / '.join(labels.get(part, part) for part in self._place_code().split(' / '))

    def _compute_duplicate(self):
        """كشف التكرار بالشركة + الرقم + البنك + حساب الساحب عند توافرها.
        * مكرر مؤكد: نفس الرقم والبنك وحساب الساحب (كلها متوافرة ومتطابقة).
        * تكرار محتمل: نفس الرقم دون تعارض في البيانات المتوافرة لكن ينقص بنك/حساب لأحد الطرفين.
        * بنك مختلف أو حساب مختلف (عند توافرهما) = شيك مختلف ولو تشابه الرقم."""
        for rec in self:
            rec.duplicate_state = 'none'
            rid = rec._origin.id or (rec.id if isinstance(rec.id, int) else False)
            if not rec.cheque_number or rec.direction != 'in':
                continue
            base = [('company_id', '=', rec.company_id.id), ('direction', '=', 'in'),
                    ('cheque_number', '=', rec.cheque_number), ('state', '!=', 'cancelled')]
            if rid:
                base.append(('id', '!=', rid))
            others = self.sudo().search(base)
            key = norm_number(rec.sudo().drawer_account_no)
            confirmed = possible = False
            for other in others:
                okey = norm_number(other.drawer_account_no)
                if other.drawee_bank_id and rec.drawee_bank_id and other.drawee_bank_id != rec.drawee_bank_id:
                    continue
                if key and okey and key != okey:
                    continue
                if other.drawee_bank_id and rec.drawee_bank_id and key and okey:
                    confirmed = True
                else:
                    possible = True
            rec.duplicate_state = 'blocked' if confirmed else ('possible' if possible else 'none')

    # ── القيود البرمجية ──────────────────────────────────────────────
    @api.constrains('cheque_number', 'direction', 'state')
    def _check_number_required(self):
        for rec in self:
            if (rec.direction == 'in' or rec.state not in ('draft', 'cancelled')) \
                    and not (rec.cheque_number or '').strip():
                raise ValidationError(_('The cheque number is required.'))

    @api.constrains('direction', 'partner_id', 'drawer_id')
    def _check_partners(self):
        for rec in self:
            if rec.drawer_id and rec.direction == 'out':
                raise ValidationError(_('The actual drawer (third party) is for incoming cheques only.'))

    @api.constrains('payment_kind', 'direction', 'purpose')
    def _check_payment_kind(self):
        for rec in self:
            if rec.payment_kind == 'cash_withdrawal' and (rec.direction != 'out' or rec.purpose != 'payment'):
                raise ValidationError(_('A cash withdrawal is an outgoing cheque with the "Settlement" purpose only.'))
            if rec.payment_kind == 'advance' and rec.purpose != 'payment':
                raise ValidationError(_('The purpose of an advance payment is "Settlement"; a guarantee cheque cannot be an advance payment.'))
            if rec.payment_kind == 'direct' and rec.purpose != 'payment':
                raise ValidationError(_('The purpose of a direct receipt / payment is "Settlement"; a guarantee cheque has its own cycle.'))

    def _adv_auto_applicable(self):
        """هل يُعامل غير المخصص من هذا الشيك كدفعة مقدمة تلقائيًا عند تأكيد تحصيله / صرفه؟ (إعداد الشركة)"""
        self.ensure_one()
        return bool(
            self.payment_kind == 'obligation' and self.purpose == 'payment' and self.endorsement_state == 'none'
            and self.currency_id.compare_amounts(self.unallocated_amount, 0.0) > 0
            and self._settings().advance_auto_unallocated and self._acc_mode() != 'notes')

    def _adv_auto_kind(self):
        """عند تأكيد التحصيل / الصرف: شيك «سداد التزامات» بقي منه مبلغ غير مخصص يُعامل كدفعة مقدمة بهذا الباقي، فيُثبَّت
        (مع الترحيل) في حساب الدفعات المقدمة ويبقى متاحًا للتخصيص على فاتورة لاحقًا، بدل أن يدخل البنك بلا قيد ولا مسار.
        يرجع نصًّا يُضاف لحدث التحصيل / الصرف، أو نصًّا فارغًا إن لم ينطبق."""
        self.ensure_one()
        if not self._adv_auto_applicable():
            return ''
        amount = self.unallocated_amount
        self._engine_write({'payment_kind': 'advance', 'adv_auto': True})
        return _('The unallocated %s is treated as an advance payment and stays available to be allocated to an invoice.', self.currency_id.format(amount))

    def _check_kind_ready(self):
        """شروط نوع الشيك عند الاعتماد. الدفعات المقدمة والسحب النقدي تعمل بسياسة «سجل فقط» (تشغيليًا) وبسياسة
        «ترحيل عند التحصيل / الصرف»؛ أما «أوراق القبض والدفع» فلا تدعمها في هذا الإصدار وتُرفض برسالة واضحة بدل قيد خاطئ."""
        for rec in self:
            if rec.payment_kind == 'obligation':
                continue
            if rec._acc_mode() == 'notes':
                raise UserError(_(
                    'Cheque type "%(k)s" is not supported by the "Notes receivable and notes payable" policy in '
                    'this version. Use the "Post on collection / payment" or the "Record only" policy.', k=field_labels(self.env, 'octa.cheque', 'payment_kind').get(rec.payment_kind)))
            if rec.payment_kind == 'cash_withdrawal':
                rec._check_cash_withdrawal()
            if rec.payment_kind == 'direct':
                rec._check_direct()

    def _check_direct(self):
        """ضوابط القبض / الصرف المباشر: بلا تخصيص، ببيان مكتوب، ومع الترحيل المفعّل بحساب مقابل محدد."""
        self.ensure_one()
        if self.allocation_ids.filtered(lambda a: a.state == 'active'):
            raise UserError(_('A direct cheque is not allocated to obligations; remove the allocations or choose "Obligation settlement".'))
        if not (self.direct_label or '').strip():
            raise UserError(_('Fill in "Direct receipt / payment description": why is there a cheque without an obligation?'))
        if self._acc_mode() == 'on_collect' and not self.direct_account_id:
            raise UserError(_('Accounting posting is enabled: set the "Counterpart Account" on which this cheque is booked at %s.',
                              _('Collected on') if self.direction == 'in' else _('Cashed on')))

    def _check_cash_withdrawal(self):
        """ضوابط السحب النقدي: لا تخصيص، حامل مصرَّح له، سقف، واعتماد مالي ما لم يقع المبلغ تحت حد اعتماد المحاسب."""
        self.ensure_one()
        st = self._settings()
        rounding = self.currency_id.rounding
        if self.allocation_ids.filtered(lambda a: a.state == 'active'):
            raise UserError(_('A cash withdrawal cheque is not allocated to obligations; remove the allocations first.'))
        if st.cash_carrier_ids and self.partner_id not in st.cash_carrier_ids:
            raise UserError(_(
                '"%s" is not one of the bearers allowed to withdraw cash (list in the settings).', self.partner_id.display_name))
        if st.cash_withdrawal_max and float_compare(self.amount, st.cash_withdrawal_max, precision_rounding=rounding) > 0:
            raise UserError(_('The cash withdrawal exceeds the maximum of a single cheque (%s).',
                              self.currency_id.format(st.cash_withdrawal_max)))
        if st.segregation_of_duties and not self.env.su \
                and self.partner_id.commercial_partner_id == self.env.user.partner_id.commercial_partner_id:
            raise UserError(_('Separation of duties: the bearer cannot approve a cash withdrawal cheque written in their own name.'))
        limit = st.cash_withdrawal_auto_limit
        if not limit or float_compare(self.amount, limit, precision_rounding=rounding) > 0:
            self._require_group('approver')

    # ── CRUD ─────────────────────────────────────────────────────────
    # حقول يتحكم بها المحرك وحده: تُرفض القيم غير المحايدة عند الإنشاء من خارجه
    ENGINE_CREATE_FIELDS = (
        'bank_position', 'withdrawal_state', 'stop_state', 'out_stage', 'follow_up', 'custody_bank_id',
        'custody_partner_id', 'custody_since', 'approved_by_id', 'approved_date', 'is_opening',
        'acc_recorded_previously', 'prior_move_id', 'opening_note', 'duplicate_reviewed', 'duplicate_note',
        'adv_pending', 'adv_note', 'adv_closed', 'adv_close_note', 'adv_closed_date', 'adv_auto',
        'cash_state', 'cash_received_date', 'cash_received_amount', 'cash_shortage',
        'cash_journal_id', 'cash_receiver_id',
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not in_engine():
            # الواجهة ترسل كل حقول النموذج عند الإنشاء بقيمها الافتراضية الفارغة (مثل bank_position='none')،
            # فالمرفوض هو القيمة غير المحايدة (غير الفارغة وغير الافتراضية) وليس وجود المفتاح.
            neutral = self.default_get(list(self.ENGINE_CREATE_FIELDS))
            for vals in vals_list:
                vals.pop('name', None)
                touched = [f for f in self.ENGINE_CREATE_FIELDS
                           if f in vals and vals[f] and vals[f] != neutral.get(f)]
                if vals.get('state', 'draft') != 'draft' or touched:
                    raise UserError(_('The cheque is created as a draft; its status and custody change with the actions only.'))
        recs = super().create(vals_list)
        for rec in recs:
            with engine():
                rec._assign_name()
                if rec.direction == 'in' and rec.state == 'draft':
                    st = self.env['octa.cheque.settings'].for_company(rec.company_id)
                    updates = {}
                    if not rec.receipt_date:
                        updates['receipt_date'] = fields.Date.context_today(rec)
                    if not rec.location_id and st.default_location_id:
                        updates['location_id'] = st.default_location_id.id
                    if updates:
                        rec.sudo().write(updates)
            rec._log('created', '')
        return recs

    def _assign_name(self):
        self.ensure_one()
        if self.name and self.name != '/':
            return
        code = 'octa.cheque.in' if self.direction == 'in' else 'octa.cheque.out'
        seq = self.env['octa.cheque.settings']._sequence_for(code, self.company_id)
        self.sudo().write({'name': seq.next_by_id()})

    def write(self, vals):
        if not in_engine():
            protected_state = set(vals) & STATE_FIELDS
            # موقع الحفظ وأمين العهدة يُحددان على مسودة الاستلام قبل الاعتماد؛ بعده تتحرك العهدة بإجراءاتها فقط
            if protected_state <= {'location_id', 'holder_id'} \
                    and all(rec.state == 'draft' and rec.direction == 'in' for rec in self):
                protected_state = set()
            if protected_state:
                raise UserError(_('The status and custody fields change with the action buttons only, not by direct editing (%s).',
                                  join_list(self.env, sorted(protected_state))))
            ident = set(vals) & IDENTITY_FIELDS
            if ident:
                for rec in self:
                    if rec.state != 'draft':
                        raise UserError(_(
                            'The identity data cannot be changed after cheque %(n)s is approved (%(f)s). Use the approved '
                            '"Correct Data" action or the replacement.', n=rec.name, f=join_list(self.env, sorted(ident))))
        return super().write(vals)

    def unlink(self):
        for rec in self:
            if rec.state != 'draft' or len(rec.event_ids) > 1 or rec.entry_ids or rec.attempt_ids:
                raise UserError(_('Cheque %s cannot be deleted after it is approved or has a movement. Use the cancellation.', rec.name))
        leaves = self.leaf_id
        with engine():
            res = super().unlink()
            leaves._release_if_unused()
        return res

    def copy(self, default=None):
        raise UserError(_('A cheque cannot be duplicated (to avoid repetition). Create a new one.'))

    # ── أدوات المحرك ─────────────────────────────────────────────────
    def _engine_write(self, vals):
        """كتابة حقول يتحكم بها المحرك فقط. الـ sudo محدود بهذه الكتابة بعد التحقق من الصلاحية والحراسة."""
        with engine():
            return self.sudo().write(vals)

    def _require_group(self, *names):
        user = self.env.user
        for name in names:
            if user.has_group('octa_cheque_management.group_cheque_%s' % name):
                return True
        labels = {'accountant': _('Accountant'), 'custodian': _('Custodian'), 'approver': _('Financial Approver'),
                  'manager': _('Settings Manager')}
        raise AccessError(_('This action needs the access right: %s.', _(' or ').join(labels[n] for n in names)))

    def _lock(self):
        ids = tuple(self.ids)
        if not ids:
            return
        try:
            with self.env.cr.savepoint(flush=False):
                self.env.cr.execute(
                    'SELECT id FROM octa_cheque WHERE id IN %s ORDER BY id FOR UPDATE NOWAIT', (ids,))
        except psycopg2.errors.LockNotAvailable:
            raise UserError(_('The cheque is being processed by another operation. Try again in a moment.'))
        self.invalidate_recordset()

    def _guard(self, action, require=None):
        """حراسة السيرفر: قفل الصف + مصفوفة الانتقالات. ``require`` شروط إضافية على الأبعاد."""
        spec = ACTION_MATRIX[action]
        self._lock()
        labels = field_labels(self.env, 'octa.cheque', 'state')
        for rec in self:
            if rec.direction not in spec['dirs']:
                raise UserError(_('The action is not available for this direction (%s).', rec.name))
            if rec.state not in spec['states']:
                raise UserError(_(
                    'The action is not available: cheque %(n)s is in state "%(s)s".', n=rec.name, s=labels.get(rec.state)))
            for field, allowed in (require or {}).items():
                value = rec[field]
                if value not in allowed:
                    raise UserError(_(
                        'The action is not available for cheque %(n)s: its current %(f)s is "%(v)s".',
                        n=rec.name, f=rec._fields[field]._description_string(self.env), v=dict(rec._fields[field]._description_selection(self.env)).get(value, value)))
        return True

    def _snapshot(self):
        self.ensure_one()
        return {'state': self.state, 'place': self._place_code()}

    def _log(self, event_type, reason='', *, before=None, note='', ref='', attempt=None, obligation=None,
             attachments=None, correction_of=None, date=None):
        """يسجل حدثًا غير قابل للتعديل. sudo محدود بإنشاء سطر الحدث فقط (لا يملك المستخدم صلاحية إنشائه مباشرة)."""
        self.ensure_one()
        before = before or {}
        vals = {
            'cheque_id': self.id,
            'event_type': event_type,
            'reason': reason or '',
            'note': note or '',
            'ref': ref or '',
            'user_id': self.env.user.id,
            'from_state': before.get('state'),
            'to_state': self.state,
            'from_place_code': before.get('place'),
            'to_place_code': self._place_code(),
            'attempt_id': attempt.id if attempt else False,
            'obligation_id': obligation.id if obligation else False,
            'correction_of_id': correction_of.id if correction_of else False,
        }
        if date:
            vals['event_date'] = date
        if attachments:
            vals['attachment_ids'] = [Command.set(attachments.ids)]
        return self.env['octa.cheque.event'].sudo().create(vals)

    def _settings(self):
        self.ensure_one()
        return self.env['octa.cheque.settings'].for_company(self.company_id)

    def _check_approval(self, label):
        """حد الاعتماد المالي وفصل المهام."""
        for rec in self:
            st = rec._settings()
            if st.approval_threshold:
                amount = rec.currency_id._convert(rec.amount, rec.company_id.currency_id, rec.company_id,
                                                  rec.cheque_date or fields.Date.today())
                if amount >= st.approval_threshold:
                    rec._require_group('approver')
            if st.segregation_of_duties and rec.create_uid == self.env.user and not self.env.su \
                    and not is_sod_done():
                raise UserError(_('Separation of duties: you cannot %s a record you created yourself.', label))

    # ── تخصيص على شيك معتمد ──────────────────────────────────────────
    def _check_late_allocation(self, obligation, amount, endorsement=None):
        """تخصيص من رصيد دفعة مقدمة بعد التحصيل / الصرف: يُسمح لنوع «دفعة مقدمة» فقط وبما لا يتجاوز رصيدها
        ولا المتبقي المستحق للالتزام. يُقفل الالتزام أولًا حتى لا يتجاوز تخصيصان متزامنان مستحقه."""
        self.ensure_one()
        self._lock()        # تخصيصان متزامنان من رصيد الدفعة نفسها: الثاني يُرفض بدل أن يتجاوزا الرصيد معًا
        if self.payment_kind != 'advance':
            raise UserError(_('Allocation after collection / payment is allowed for an "Advance payment" cheque only.'))
        if endorsement:
            raise UserError(_('An advance payment cannot be endorsed.'))
        if self.adv_closed:
            raise UserError(_('The balance of this advance is closed (%s). Reopen it with an approved action before allocating from it.', self.adv_close_note or ''))
        rounding = self.currency_id.rounding
        side = 'receivable' if self.direction == 'in' else 'payable'
        if obligation.direction != side:
            raise UserError(_('The advance payment %(d)s is allocated to %(s)s dues only.',
                              d=_('incoming') if self.direction == 'in' else _('outgoing'),
                              s=_('Customer') if self.direction == 'in' else _('Vendor')))
        if float_compare(amount, 0.0, precision_rounding=rounding) <= 0:
            raise UserError(_('The amount must be greater than zero.'))
        obligation._serialize_coverage()
        obligation.invalidate_recordset()
        self.invalidate_recordset(['allocation_ids', 'allocated_amount', 'unallocated_amount'])
        if float_compare(amount, self.unallocated_amount, precision_rounding=rounding) > 0:
            raise UserError(_('The amount (%(a)s) exceeds the advance balance available for allocation (%(r)s).',
                              a=self.currency_id.format(amount), r=self.currency_id.format(self.unallocated_amount)))
        if obligation.state == 'cancelled':
            raise UserError(_('Obligation "%s" is cancelled.', obligation.name))
        # نفس قاعدة الشيك القائم: المغطى بشيكات قائمة أخرى + هذا التخصيص ≤ المتبقي المستحق
        others = sum(obligation.allocation_ids.filtered(
            lambda a: a.state == 'active' and a.cheque_id.state in ('draft', 'open')).mapped('amount'))
        if float_compare(others + amount, obligation.amount_open, precision_rounding=rounding) > 0:
            raise UserError(_(
                'The amount (%(a)s) exceeds the uncovered part of obligation "%(o)s": still due %(r)s, covered by open cheques %(c)s.',
                a=self.currency_id.format(amount), o=obligation.name,
                r=self.currency_id.format(obligation.amount_open), c=self.currency_id.format(others)))

    def _add_allocation(self, obligation, amount, endorsement=None):
        self.ensure_one()
        late = self.state in ('collected', 'cashed')
        if self.payment_kind in NO_ALLOCATION_KINDS:
            raise UserError(_('A "%s" cheque is not allocated to obligations.', field_labels(self.env, 'octa.cheque', 'payment_kind').get(self.payment_kind)))
        if late:
            self._check_late_allocation(obligation, amount, endorsement)
        with engine():
            alloc = self.env['octa.cheque.allocation'].sudo().create({
                'cheque_id': self.id, 'obligation_id': obligation.id, 'amount': amount,
                'endorsement_id': endorsement.id if endorsement else False, 'is_late': late,
            })
        self._log('allocation_added', '', obligation=obligation,
                  note=_('Amount %s', self.currency_id.format(amount)) + (
                      ' — ' + _('Allocated from the advance balance after collection / payment') if late else ''))
        self._acc_sync()
        return alloc

    def action_add_allocation(self):
        self.ensure_one()
        self._require_group('accountant')
        late = self.state in ('collected', 'cashed')
        ctx = {'default_cheque_id': self.id, 'default_action_key': 'allocate'}
        # الدخول من التزام بعينه («دفعات مقدمة مفتوحة» على الالتزام): يُقترح الالتزام والمبلغ الممكن
        ob = self.env['octa.cheque.obligation'].browse(self.env.context.get('octa_apply_obligation_id')).exists()
        side = 'receivable' if self.direction == 'in' else 'payable'
        if ob and ob.state == 'open' and ob.direction == side and ob.company_id == self.company_id \
                and ob.partner_id.commercial_partner_id == self.partner_id.commercial_partner_id:
            ctx.update(default_obligation_id=ob.id,
                       default_amount=min(ob.amount_uncovered, self.unallocated_amount))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Allocate the advance payment to an invoice') if late else _('Add Allocation'),
            'res_model': 'octa.cheque.action.wizard', 'view_mode': 'form', 'target': 'new',
            'context': ctx,
        }

    # ── أزرار ذكية ───────────────────────────────────────────────────
    def _open_related(self, model, name, domain, view_mode='list,form'):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': name, 'res_model': model, 'view_mode': view_mode,
                'domain': domain, 'context': {'default_cheque_id': self.id}}

    def action_open_events(self):
        return self._open_related('octa.cheque.event', _('Event Log'), [('cheque_id', '=', self.id)])

    def action_open_attempts(self):
        return self._open_related('octa.cheque.attempt', _('Collection Attempts'), [('cheque_id', '=', self.id)])

    def action_open_entries(self):
        return self._open_related('octa.cheque.entry', _('Accounting Entry'), [('cheque_id', '=', self.id)])

    def action_open_obligations(self):
        return self._open_related('octa.cheque.obligation', _('Obligations'),
                                  [('id', 'in', self.allocation_ids.obligation_id.ids)])

    def action_open_cheque_action(self, key, title):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': title,
            'res_model': 'octa.cheque.action.wizard', 'view_mode': 'form', 'target': 'new',
            'context': {'default_cheque_id': self.id, 'default_action_key': key},
        }
