# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError

from .common import engine, join_list

WEEKDAYS = [
    ('0', 'Monday'), ('1', 'Tuesday'), ('2', 'Wednesday'), ('3', 'Thursday'),
    ('4', 'Friday'), ('5', 'Saturday'), ('6', 'Sunday'), ('x', 'None'),
]

ACCOUNTING_MODES = [
    ('register', 'Record and follow up only (no entries)'),
    ('on_collect', 'Post on actual collection / payment'),
    ('notes', 'Notes receivable and notes payable (on receipt / delivery)'),
]


class OctaChequeSettings(models.Model):
    """إعدادات الشيكات لكل شركة. تفعيل الترحيل المحاسبي متوقف على اكتمال الإعدادات."""
    _name = 'octa.cheque.settings'
    _description = 'Cheque Settings'
    _inherit = ['mail.thread']
    _rec_name = 'company_id'

    company_id = fields.Many2one('res.company', string='Company', required=True,
                                 default=lambda s: s.env.company, index=True, ondelete='cascade')
    currency_id = fields.Many2one(related='company_id.currency_id', string='Currency')

    # ── السياسة المحاسبية ────────────────────────────────────────────
    accounting_mode = fields.Selection(
        ACCOUNTING_MODES, string='Accounting Policy', default='register', required=True, tracking=True,
        help='The default creates no entries. Change it only after the accountant approves it and tries it on a test database.')
    posting_enabled = fields.Boolean(
        string='Enable Accounting Posting', default=False, tracking=True,
        help='It can be enabled only after the accounts and the journal required by the chosen policy are complete.')
    effective_mode = fields.Selection(
        ACCOUNTING_MODES, string='Policy in Force', compute='_compute_effective_mode')
    config_status = fields.Text(string='Settings Completion', compute='_compute_effective_mode')

    notes_receivable_account_id = fields.Many2one(
        'account.account', string='Notes Receivable Account', check_company=True, tracking=True,
        domain="[('reconcile', '=', True)]")
    under_collection_account_id = fields.Many2one(
        'account.account', string='Cheques under Collection Account (optional)', check_company=True, tracking=True,
        domain="[('reconcile', '=', True)]")
    notes_payable_account_id = fields.Many2one(
        'account.account', string='Notes Payable Account', check_company=True, tracking=True,
        domain="[('reconcile', '=', True)]")
    journal_id = fields.Many2one(
        'account.journal', string='Cheque Entries Journal (miscellaneous)', check_company=True, tracking=True,
        domain="[('type', '=', 'general')]")

    # ── الدفعات المقدمة (شيك بلا التزام قائم) ─────────────────────────
    customer_advance_account_id = fields.Many2one(
        'account.account', string='Advances from Customers Account', check_company=True, tracking=True,
        domain="[('reconcile', '=', True)]",
        help='Liability of the company. A customer "Advance payment" cheque is booked when collected: from '
             'the bank account to this account, then closed when it is allocated to the invoice. It must '
             'allow reconciliation. If left empty, the booking of incoming advance payments stays pending '
             '(the event is recorded and the posting waits).')
    supplier_advance_account_id = fields.Many2one(
        'account.account', string='Advances to Vendors Account', check_company=True, tracking=True,
        domain="[('reconcile', '=', True)]",
        help='Asset of the company. A vendor "Advance payment" cheque is booked when cashed: from this '
             'account to the bank account, then closed when it is allocated to the vendor bill. It must '
             'allow reconciliation.')

    advance_auto_unallocated = fields.Boolean(
        string='Treat the Unallocated Part as Advance on Collection / Payment', default=True, tracking=True,
        help='An "Obligation settlement" cheque that still has an unallocated amount when its collection or '
             'payment is confirmed: the remainder is treated as an advance payment automatically, so it is '
             'booked (with posting) in the advance payments account and stays available for a later invoice, '
             'instead of entering the bank with no entry and no path. When disabled, the old behaviour '
             'stays: no entry for the unallocated part and no allocation after collection / payment except '
             'for a cheque whose type is explicitly "Advance payment". It does not cover guarantee cheques '
             'or the "Notes receivable and notes payable" policy.')

    # ── السحب النقدي لتغذية الخزنة ───────────────────────────────────
    cash_transit_account_id = fields.Many2one(
        'account.account', string='Cash in Transit Account (cash withdrawal)', check_company=True, tracking=True,
        domain="[('reconcile', '=', True)]",
        help='An intermediate account between the bank and the safe: charged when the bank pays the '
             'withdrawal cheque (in the name of the bearer) and closed when the cash is handed over to the '
             'safe. Its balance at any time = cash that left the bank and did not enter the safe. If left '
             'empty, the internal transfer account of the company is used.')
    cash_difference_account_id = fields.Many2one(
        'account.account', string='Cash Withdrawal Shortage Account', check_company=True, tracking=True,
        help='Charged with the difference when the bearer hands over less than the cheque amount (custody / debt on the bearer or a shortage account).')
    cash_default_journal_id = fields.Many2one(
        'account.journal', string='Default Safe for Withdrawn Cash', check_company=True,
        domain="[('type', '=', 'cash')]")
    cash_carrier_ids = fields.Many2many(
        'res.partner', 'octa_cheque_settings_carrier_rel', 'settings_id', 'partner_id',
        string='Bearers Allowed to Withdraw Cash', check_company=True,
        help='Those in whose name a cash withdrawal cheque can be written. Empty = any partner (not recommended).')
    cash_withdrawal_max = fields.Monetary(
        string='Maximum Cash Withdrawal Cheque', currency_field='currency_id', tracking=True,
        help='A cash withdrawal cheque above this amount cannot be approved. Zero = no limit.')
    cash_withdrawal_auto_limit = fields.Monetary(
        string='Accountant Approval Limit for Cash Withdrawal', currency_field='currency_id', tracking=True,
        help='Withdrawals up to this amount are approved by the accountant; above it a "Financial Approver" is needed. Zero = every cash withdrawal needs a financial approver.')
    cash_transit_alert_days = fields.Integer(
        string='Deadline to Hand Withdrawn Cash over to the Safe (days)', default=2,
        help='After that, the withdrawal appears in "Cash not handed over in time".')

    # ── الضبط التشغيلي ───────────────────────────────────────────────
    approval_threshold = fields.Monetary(
        string='Financial Approval Limit', currency_field='currency_id', tracking=True,
        help='Cheques equal to or above this limit need a "Financial Approver". Zero = no limit.')
    segregation_of_duties = fields.Boolean(
        string='Separation of Duties', default=False, tracking=True,
        help='No self-approval: whoever creates the record does not approve it.')
    validity_days = fields.Integer(
        string='Cheque Validity in Days', default=0,
        help='For warning only, when the period from the cheque date has passed. Zero = no warning. Check the legal rules before enabling it.')
    default_clearing_days = fields.Integer(string='Expected Collection Days (default)', default=3)
    alert_days = fields.Integer(string='"Due Soon" Window in Days', default=7)
    weekend_day_1 = fields.Selection(WEEKDAYS, string='Weekly Day Off 1', default='4')
    weekend_day_2 = fields.Selection(WEEKDAYS, string='Weekly Day Off 2', default='5')
    holiday_ids = fields.One2many('octa.cheque.holiday', 'settings_id', string='Public Holidays')
    default_location_id = fields.Many2one(
        'octa.cheque.location', string='Default Custody Location', check_company=True)
    require_front_image = fields.Boolean(string='Require an image of the front of the cheque on approval', default=False)
    require_book_for_outgoing = fields.Boolean(
        string='Require a leaf from the company cheque book for outgoing cheques', default=True)
    require_sign_before_delivery = fields.Boolean(
        string='Require writing and signing before an outgoing cheque is delivered', default=True)
    post_existing_live_cheques = fields.Boolean(
        string='I acknowledge that the cheques currently open will be posted with what they lack at their first event',
        tracking=True,
        help='When posting is enabled for the first time there are usually open cheques that were already '
             'booked. There are two options: either "mark them as already recorded" (a button in the '
             'settings), so no entry is ever created for them, or acknowledge this option, so they are '
             'posted with what they lack at their first event. Enabling without one of them is not allowed, '
             'to avoid double entries.')
    endorsement_excess_policy = fields.Selection([
        ('block', 'Do not allow an endorsement when the cheque is above the vendor due'),
        ('allow', 'Allow an unallocated difference by an approved decision'),
    ], string='Policy for a Cheque above the Vendor Due', default='block', required=True)

    _company_unique = models.Constraint('UNIQUE(company_id)', 'Each company has only one settings record.')

    # ── helpers ─────────────────────────────────────────────────────
    @api.model
    def for_company(self, company=None):
        company = company or self.env.company
        rec = self.search([('company_id', '=', company.id)], limit=1)
        if not rec:
            # إنشاء سجل الإعدادات الافتراضي: sudo محدود بهذا النموذج فقط (المستخدم قد لا يملك صلاحية الإنشاء)
            rec = self.sudo().create({'company_id': company.id})
        return rec

    @api.model
    def action_open_settings(self):
        """يفتح نموذج إعدادات الشركة الحالية مباشرة (سجل واحد لكل شركة)."""
        self.env['octa.cheque']._require_group('manager')
        rec = self.for_company()
        return {
            'type': 'ir.actions.act_window', 'name': _('Cheque Settings'),
            'res_model': 'octa.cheque.settings', 'res_id': rec.id,
            'view_mode': 'form', 'views': [(False, 'form')], 'target': 'current',
        }

    @api.model
    def _sequence_for(self, code, company):
        """تسلسل خاص بالشركة لكل نوع مستند (يُنشأ عند أول استخدام)."""
        seq = self.env['ir.sequence'].sudo().search([('code', '=', code), ('company_id', '=', company.id)], limit=1)
        if not seq:
            prefixes = {
                'octa.cheque.in': (_('Incoming Cheque'), 'CHI/%(year)s/', 5),
                'octa.cheque.out': (_('Outgoing Cheque'), 'CHO/%(year)s/', 5),
                'octa.cheque.receipt.batch': (_('Cheque Receipt'), 'RCB/%(year)s/', 5),
                'octa.cheque.portfolio': (_('Bank Slip'), 'PFL/%(year)s/', 5),
                'octa.cheque.transfer': (_('Custody Transfer'), 'TRF/%(year)s/', 5),
                'octa.cheque.endorsement': (_('Endorsement'), 'END/%(year)s/', 5),
                'octa.cheque.replacement': (_('Replace'), 'RPL/%(year)s/', 5),
                'octa.cheque.alt.settlement': (_('Substitute Settlement'), 'ALT/%(year)s/', 5),
                'octa.cheque.bank.import': (_('Bank Results Import'), 'BIM/%(year)s/', 5),
                'octa.cheque.inventory': (_('Custody Count'), 'INV/%(year)s/', 5),
            }
            name, prefix, padding = prefixes.get(code, (code, code.upper() + '/', 5))
            seq = self.env['ir.sequence'].sudo().create({
                'name': '%s — %s' % (name, company.name), 'code': code, 'prefix': prefix,
                'padding': padding, 'company_id': company.id,
            })
        return seq

    def weekend_days(self):
        self.ensure_one()
        return tuple(int(d) for d in (self.weekend_day_1, self.weekend_day_2) if d and d != 'x')

    def holiday_dates(self):
        self.ensure_one()
        return set(self.holiday_ids.mapped('date'))

    def _missing_config(self):
        """يرجع قائمة بالنواقص للسياسة المختارة."""
        self.ensure_one()
        missing = []
        mode = self.accounting_mode
        if mode == 'register':
            return missing
        if not self.journal_id:
            missing.append(_('Cheque Entries Journal (miscellaneous)'))
        if mode == 'notes':
            if not self.notes_receivable_account_id:
                missing.append(_('Notes Receivable Account'))
            if not self.notes_payable_account_id:
                missing.append(_('Notes Payable Account'))
        for acc, label in ((self.notes_receivable_account_id, _('Notes Receivable')),
                           (self.under_collection_account_id, _('Cheques Under Collection')),
                           (self.notes_payable_account_id, _('Notes Payable')),
                           (self.customer_advance_account_id, _('Advances from Customers')),
                           (self.supplier_advance_account_id, _('Advances to Vendors')),
                           (self.cash_transit_account_id, _('Cash in Transit'))):
            if acc and not acc.reconcile:
                missing.append(_('the %s account must allow reconciliation', label))
        return missing

    def _cash_transit_account(self):
        """حساب النقدية بالطريق الساري: المحدد في الإعدادات وإلا حساب التحويلات الداخلية للشركة."""
        self.ensure_one()
        return self.cash_transit_account_id or self.company_id.transfer_account_id

    def _optional_config_notes(self):
        """تنبيهات غير مانعة: حسابات اختيارية يتوقف عليها ترحيل الدفعات المقدمة والسحب النقدي فقط."""
        self.ensure_one()
        notes = []
        if self.accounting_mode == 'register':
            return notes
        if self.accounting_mode == 'notes':
            notes.append(_('"Advance payment" and "cash withdrawal" cheques are not supported by the notes receivable / '
                           'payable policy in this version (their approval is refused with a clear message).'))
            return notes
        if not self.customer_advance_account_id:
            notes.append(_('The customer advances account is not set: the entry of customer "advance payment" cheques will stay pending on collection.'))
        if not self.supplier_advance_account_id:
            notes.append(_('The vendor advances account is not set: the entry of vendor "advance payment" cheques will stay pending on cashing.'))
        transit = self._cash_transit_account()
        if not transit:
            notes.append(_('The cash in transit account is not set and the company has no internal transfer account: the posting of cash withdrawals will stay pending.'))
        elif not self.cash_transit_account_id:
            notes.append(_('Cash withdrawals use the internal transfer account of the company (%s) as cash in transit account.',
                           transit.display_name))
        if not self.cash_difference_account_id:
            notes.append(_('The cash withdrawal shortage account is not set: the posting of cash received short will stay pending.'))
        return notes

    @api.depends('accounting_mode', 'posting_enabled', 'notes_receivable_account_id',
                 'notes_payable_account_id', 'under_collection_account_id', 'journal_id',
                 'customer_advance_account_id', 'supplier_advance_account_id', 'cash_transit_account_id',
                 'cash_difference_account_id', 'company_id.transfer_account_id')
    def _compute_effective_mode(self):
        for rec in self:
            missing = rec._missing_config()
            if rec.accounting_mode == 'register':
                rec.config_status = _('Current policy: record and follow-up only — no entries are created.')
            elif missing:
                rec.config_status = _('Missing settings: %s', join_list(self.env, missing))
            else:
                rec.config_status = _('The settings are complete for the selected policy.')
            extra = rec._optional_config_notes()
            if extra:
                rec.config_status += '\n' + '\n'.join('• ' + n for n in extra)
            if rec.accounting_mode != 'register' and rec.posting_enabled and not missing:
                rec.effective_mode = rec.accounting_mode
            else:
                rec.effective_mode = 'register'

    @api.constrains('accounting_mode', 'posting_enabled', 'notes_receivable_account_id',
                    'notes_payable_account_id', 'under_collection_account_id', 'journal_id',
                    'customer_advance_account_id', 'supplier_advance_account_id', 'cash_transit_account_id')
    def _check_posting_config(self):
        for rec in self:
            if rec.posting_enabled and rec.accounting_mode != 'register':
                missing = rec._missing_config()
                if missing:
                    raise ValidationError(_(
                        'Accounting posting cannot be enabled before the settings are complete: %s', join_list(self.env, missing)))

    @api.constrains('default_clearing_days', 'alert_days', 'validity_days', 'cash_transit_alert_days')
    def _check_days(self):
        for rec in self:
            if min(rec.default_clearing_days, rec.alert_days, rec.validity_days, rec.cash_transit_alert_days) < 0:
                raise ValidationError(_('Values in days cannot be negative.'))

    @api.constrains('cash_withdrawal_max', 'cash_withdrawal_auto_limit')
    def _check_cash_limits(self):
        for rec in self:
            if min(rec.cash_withdrawal_max, rec.cash_withdrawal_auto_limit) < 0:
                raise ValidationError(_('The cash withdrawal limits cannot be negative.'))
            if rec.cash_withdrawal_max and rec.cash_withdrawal_auto_limit > rec.cash_withdrawal_max:
                raise ValidationError(_('The accountant approval limit for cash withdrawal cannot exceed the maximum of the cheque.'))

    def write(self, vals):
        sensitive = {'accounting_mode', 'notes_receivable_account_id', 'under_collection_account_id',
                     'notes_payable_account_id', 'journal_id', 'posting_enabled', 'post_existing_live_cheques'}
        touched = bool(sensitive & set(vals))
        before = {rec.id: rec.effective_mode for rec in self} if touched else {}
        if touched:
            for rec in self:
                rec._check_no_live_entries(vals)
        res = super().write(vals)
        if touched:
            for rec in self:
                if before[rec.id] == 'register' and rec.effective_mode != 'register':
                    rec._check_live_cheques_before_activation()
        return res

    def _live_unrecorded_domain(self):
        self.ensure_one()
        return [('company_id', '=', self.company_id.id), ('state', 'in', ('open', 'rejected', 'lost')),
                ('purpose', '=', 'payment'), ('acc_recorded_previously', '=', False)]

    def _check_live_cheques_before_activation(self):
        """منع تحويل الترحيل من «سجل فقط» إلى فعلي بينما توجد شيكات قائمة لم يُحدَّد مصيرها المحاسبي."""
        self.ensure_one()
        if self.post_existing_live_cheques:
            return
        n = self.env['octa.cheque'].sudo().search_count(self._live_unrecorded_domain())
        if n:
            raise UserError(_(
                'There are %s open cheques (open / rejected / lost) whose accounting treatment is not decided. '
                'Before enabling posting choose one of two solutions: (1) the "Mark the open cheques as already '
                'recorded" button, so no entry is created for them, or (2) tick the acknowledgement "the open '
                'cheques will be posted with what they lack", then enable again.', n))

    def action_mark_live_as_recorded(self):
        """يعلّم الشيكات القائمة كمسجّلة سابقًا (لا قيود لها أبدًا). قرار مدير الإعدادات ويُسجَّل على كل شيك."""
        self.env['octa.cheque']._require_group('manager')
        total = 0
        for rec in self:
            if rec.post_existing_live_cheques:
                raise UserError(_('Untick the acknowledgement to post the open cheques first; the two options cannot be combined.'))
            cheques = self.env['octa.cheque'].sudo().search(rec._live_unrecorded_domain())
            with engine():
                cheques.write({'acc_recorded_previously': True})
            for ch in cheques:
                ch._log('note', _('Marked as already recorded by the settings manager when accounting posting was enabled.'))
            total += len(cheques)
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'title': _('Done'), 'message': _('%s open cheques marked as already recorded.', total), 'type': 'success'}}

    def _check_no_live_entries(self, vals):
        """منع تغيير الحسابات/السياسة بأثر رجعي على شيكات قائمة لها قيود."""
        self.ensure_one()
        changing = False
        for fname in ('accounting_mode', 'notes_receivable_account_id', 'under_collection_account_id',
                      'notes_payable_account_id', 'journal_id'):
            if fname in vals:
                old = self[fname]
                new = vals[fname]
                old_id = old.id if hasattr(old, 'id') else old
                if (old_id or False) != (new or False):
                    changing = True
        if not changing:
            return
        live = self.env['octa.cheque.entry'].sudo().search_count([
            ('company_id', '=', self.company_id.id),
            ('cheque_id.state', 'in', ('open', 'rejected', 'lost')),
            ('move_id', '!=', False),
            ('reversed', '=', False),
        ])
        if live:
            raise UserError(_(
                'The accounting policy or the accounts cannot be changed while there are %s entries of open '
                '(unfinished) cheques. Finish handling these cheques or create a new company/period for the new '
                'policy.', live))


class OctaChequeHoliday(models.Model):
    _name = 'octa.cheque.holiday'
    _description = 'Public Holiday (for cheques)'
    _order = 'date'

    settings_id = fields.Many2one('octa.cheque.settings', required=True, ondelete='cascade', string='Settings')
    company_id = fields.Many2one(related='settings_id.company_id', store=True)
    date = fields.Date(string='Date', required=True)
    name = fields.Char(string='Occasion', required=True)

    _date_unique = models.Constraint('UNIQUE(settings_id, date)', 'This date is already recorded as a holiday.')


class OctaChequeLocation(models.Model):
    """مكان عهدة: خزنة / فرع / مكتب."""
    _name = 'octa.cheque.location'
    _description = 'Cheque Custody Location'
    _order = 'name'

    name = fields.Char(string='Name', required=True)
    company_id = fields.Many2one('res.company', string='Company', required=True,
                                 default=lambda s: s.env.company)
    kind = fields.Selection([
        ('safe', 'Safe'), ('branch', 'Branch'), ('office', 'Office'), ('other', 'Other'),
    ], string='Type', default='safe', required=True)
    responsible_id = fields.Many2one('res.users', string='Custodian', check_company=True)
    active = fields.Boolean(default=True, string='Active')
    note = fields.Char(string='Note')
    cheque_count = fields.Integer(string='Number of Cheques', compute='_compute_cheque_count')

    def _compute_cheque_count(self):
        data = self.env['octa.cheque']._read_group(
            [('location_id', 'in', self.ids), ('custody_type', '=', 'company'),
             ('state', 'in', ('open', 'rejected'))],
            ['location_id'], ['__count'])
        counts = {loc.id: cnt for loc, cnt in data}
        for rec in self:
            rec.cheque_count = counts.get(rec.id, 0)

    def action_open_cheques(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Cheques %s', self.name),
            'res_model': 'octa.cheque', 'view_mode': 'list,form',
            'domain': [('location_id', '=', self.id), ('custody_type', '=', 'company'),
                       ('state', 'in', ('open', 'rejected'))],
        }


class OctaChequeRejectReason(models.Model):
    _name = 'octa.cheque.reject.reason'
    _description = 'Rejection Reason Category'
    _order = 'sequence, id'

    name = fields.Char(string='Classification', required=True, translate=False)
    code = fields.Char(string='Code')
    sequence = fields.Integer(default=10, string='Sequence')
    active = fields.Boolean(default=True, string='Active')
    note = fields.Char(string='Note',
                       help='An internal, configurable category; not an official list of bank codes.')


class OctaChequeBankPolicy(models.Model):
    """مدد التحصيل والسحب والعمولات حسب البنك / الحساب / الاتفاقية (قابلة للتهيئة)."""
    _name = 'octa.cheque.bank.policy'
    _description = 'Bank Policy for Cheques'
    _order = 'bank_id'

    name = fields.Char(string='Name', compute='_compute_name', store=True)
    company_id = fields.Many2one('res.company', string='Company', required=True,
                                 default=lambda s: s.env.company)
    bank_id = fields.Many2one('res.bank', string='Collecting Bank', required=True)
    journal_id = fields.Many2one('account.journal', string='Company Account (optional)', check_company=True,
                                 domain="[('type', '=', 'bank')]")
    clearing_days = fields.Integer(
        string='Expected Collection Working Days', default=3,
        help='Used to compute the "Expected Collection" of a presentation through this bank/account, with '
             'the weekly days off and public holidays in the settings. For estimation and follow-up only; it '
             'posts nothing and collects no cheque.')
    withdrawal_notice_days = fields.Integer(
        string='Withdrawal Request Deadline (working days — reference)', default=1,
        help='Information from the bank agreement, kept for reference. The system does not block, alert or compute a date from it automatically.')
    collection_fee_pct = fields.Float(
        string='Collection Commission % (reference)', digits=(6, 3),
        help='Information from the bank agreement, kept for reference. The actual charges are recorded on the result when they occur and are not computed from it.')
    collection_fee_min = fields.Monetary(
        string='Minimum Commission (reference)', currency_field='currency_id',
        help='Information from the bank agreement, kept for reference; nothing is computed from it automatically.')
    reject_fee = fields.Monetary(
        string='Rejection Charges (reference)', currency_field='currency_id',
        help='Information from the bank agreement, kept for reference. The actual charges are recorded on the rejection and are not computed from it.')
    currency_id = fields.Many2one(related='company_id.currency_id', string='Currency')
    note = fields.Text(string='Agreement Notes')
    active = fields.Boolean(default=True, string='Active')

    @api.depends('bank_id', 'journal_id')
    def _compute_name(self):
        for rec in self:
            rec.name = ' / '.join(filter(None, [rec.bank_id.name, rec.journal_id.name]))

    @api.constrains('clearing_days', 'withdrawal_notice_days')
    def _check_days(self):
        for rec in self:
            if rec.clearing_days < 0 or rec.withdrawal_notice_days < 0:
                raise ValidationError(_('The days cannot be negative.'))

    @api.model
    def lookup(self, company, bank, journal=False):
        domain = [('company_id', '=', company.id), ('bank_id', '=', bank.id)] if bank else None
        if not domain:
            return self.browse()
        recs = self.search(domain)
        if journal:
            exact = recs.filtered(lambda p: p.journal_id == journal)
            if exact:
                return exact[:1]
        return recs.filtered(lambda p: not p.journal_id)[:1] or recs[:1]
