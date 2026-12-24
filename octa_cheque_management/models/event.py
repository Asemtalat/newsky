# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError

from .common import EVENT_TYPES, STATES, field_labels


class OctaChequeEvent(models.Model):
    """سجل أحداث منظّم وغير قابل للتعديل أو الحذف. التصحيح بحدث جديد يشير للحدث الأصلي."""
    _name = 'octa.cheque.event'
    _description = 'Cheque Event'
    _order = 'event_date desc, id desc'

    cheque_id = fields.Many2one('octa.cheque', string='Cheque', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='cheque_id.company_id', store=True, index=True)
    event_type = fields.Selection(EVENT_TYPES, string='Action', required=True, index=True)
    event_date = fields.Datetime(string='Timing', default=fields.Datetime.now, required=True, index=True)
    user_id = fields.Many2one('res.users', string='Done by', default=lambda s: s.env.user, required=True)
    reason = fields.Text(string='Reason / Details')
    note = fields.Char(string='Note')
    ref = fields.Char(string='Reference (bank / document)')
    from_state = fields.Selection(STATES, string='Previous Status')
    to_state = fields.Selection(STATES, string='New Status')
    # the place is stored without language ('@company / Safe / Holder') and shown in the one of the reader
    from_place_code = fields.Char()
    to_place_code = fields.Char()
    from_place = fields.Char(string='Previous Location', compute='_compute_places')
    to_place = fields.Char(string='New Location', compute='_compute_places')
    attempt_id = fields.Many2one('octa.cheque.attempt', string='Attempt', ondelete='restrict')
    obligation_id = fields.Many2one('octa.cheque.obligation', string='Obligation', ondelete='restrict')
    correction_of_id = fields.Many2one('octa.cheque.event', string='Corrects the event', ondelete='restrict')
    entry_ids = fields.One2many('octa.cheque.entry', 'event_id', string='Related Entries')
    attachment_ids = fields.Many2many('ir.attachment', 'octa_cheque_event_attachment_rel', 'event_id',
                                      'attachment_id', string='Attachments')

    @api.depends('event_type', 'cheque_id')
    def _compute_display_name(self):
        labels = field_labels(self.env, 'octa.cheque.event', 'event_type')
        for rec in self:
            rec.display_name = '%s — %s' % (labels.get(rec.event_type, rec.event_type), rec.cheque_id.name or '')

    @api.depends('from_place_code', 'to_place_code')
    @api.depends_context('lang')
    def _compute_places(self):
        labels = self.env['octa.cheque']._place_labels()
        for rec in self:
            for fname in ('from_place', 'to_place'):
                parts = (rec[fname + '_code'] or '').split(' / ')
                rec[fname] = ' / '.join(labels.get(part, part) for part in parts) or False

    def write(self, vals):
        raise UserError(_('The event log cannot be changed. To correct it, create a correction event that refers to the original one.'))

    def unlink(self):
        raise UserError(_('The event log cannot be deleted.'))


class OctaChequeAttempt(models.Model):
    """محاولة تقديم للتحصيل ونتيجتها."""
    _name = 'octa.cheque.attempt'
    _description = 'Collection Attempt'
    _order = 'cheque_id, attempt_no'
    _check_company_auto = True

    cheque_id = fields.Many2one('octa.cheque', string='Cheque', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='cheque_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='cheque_id.currency_id', store=True)
    attempt_no = fields.Integer(string='Attempt No.', readonly=True)
    kind = fields.Selection([('company', 'Presented by Company'), ('supplier', 'Presented by Vendor')],
                            string='Presented by', default='company', required=True)
    state = fields.Selection([
        ('presented', 'Collection Entry'), ('collected', 'Collected'), ('rejected', 'Rejected'),
        ('withdrawn', 'Withdrawn'), ('cancelled', 'Cancelled'),
    ], string='Result', default='presented', required=True, index=True)
    collecting_bank_id = fields.Many2one('res.bank', string='Collecting Bank')
    journal_id = fields.Many2one('account.journal', string='Company Account', check_company=True,
                                 domain="[('type', '=', 'bank')]")
    portfolio_line_id = fields.Many2one('octa.cheque.portfolio.line', string='Slip Line', ondelete='set null')
    presented_date = fields.Date(string='Actual Presentation Date')
    expected_date = fields.Date(string='Expected Collection')
    result_date = fields.Date(string='Result Date (bank)')
    bank_ref = fields.Char(string='Bank / Clearing Reference')
    reject_reason_id = fields.Many2one('octa.cheque.reject.reason', string='Rejection Category')
    reject_text = fields.Text(string='Original Rejection Reason')
    fees = fields.Monetary(string='Bank Charges', currency_field='currency_id')
    fee_note = fields.Char(string='Charges Description')
    payment_id = fields.Many2one('account.payment', string='Collection Payment', ondelete='restrict', copy=False,
                                 index='btree_not_null')
    notes = fields.Text(string='Notes')
    legacy_import_key = fields.Char(string='Import Key', copy=False, index=True)

    _one_open_attempt = models.UniqueIndex(
        '(cheque_id) WHERE state = \'presented\'',
        'This cheque already has an open presentation; record its result before a new one.')

    @api.model_create_multi
    def create(self, vals_list):
        self.flush_model()      # حتى لا يسبق INSERT تحديثًا مؤجلًا لمحاولة سابقة فيخالف الفهرس الفريد
        return super().create(vals_list)

    def write(self, vals):
        from .common import in_engine
        if not in_engine():
            raise UserError(_('Collection attempts are recorded from the cheque actions only.'))
        return super().write(vals)

    def unlink(self):
        raise UserError(_('Collection attempts cannot be deleted.'))


class OctaChequeEntry(models.Model):
    """دفتر الأثر المحاسبي لكل شيك: يربط الحدث بالقيد/الدفعة، ويمنع الترحيل المزدوج بمفتاح فريد."""
    _name = 'octa.cheque.entry'
    _description = 'Accounting entry of a cheque'
    _order = 'cheque_id, id'

    cheque_id = fields.Many2one('octa.cheque', string='Cheque', required=True, ondelete='restrict', index=True)
    company_id = fields.Many2one(related='cheque_id.company_id', store=True, index=True)
    kind = fields.Selection([
        ('receipt', 'Receipt (notes receivable)'),
        ('deposit', 'Deposit (cheques under collection)'),
        ('deposit_reverse', 'Reverse the deposit (withdraw from collection)'),
        ('collection', 'Collection'),
        ('bounce', 'Reject / Reverse Receipt'),
        ('endorse', 'Endorse to Vendor'),
        ('endorse_reverse', 'Reverse an Endorsement'),
        ('clearing', 'Customer / Vendor Clearing'),
        ('issue', 'Delivery of an outgoing cheque (notes payable)'),
        ('issue_reverse', 'Reverse an Outgoing Cheque'),
        ('cash', 'Payment of an outgoing cheque'),
        ('reclass', 'Redistribute an allocation'),
        ('alt_payment', 'Substitute Settlement'),
        ('external', 'Linked Earlier Entry'),
        ('adv_post', 'Advance payment booking (collection / payment without obligation)'),
        ('adv_apply', 'Allocate an advance payment to an invoice'),
        ('adv_unapply', 'Reverse an advance payment allocation'),
        ('cw_post', 'Cash withdrawal: from the bank to cash in transit'),
        ('cw_receive', 'Cash withdrawal: cash handed over to the safe'),
        ('cw_unreceive', 'Cash withdrawal: reverse the cash handover (correction)'),
        ('dx_post', 'Direct receipt / payment: booked on the counterpart account'),
    ], string='Type', required=True)
    event_id = fields.Many2one('octa.cheque.event', string='Event', ondelete='restrict')
    move_id = fields.Many2one('account.move', string='Entry', ondelete='restrict', index=True)
    payment_id = fields.Many2one('account.payment', string='Payment', ondelete='restrict', index=True)
    allocation_id = fields.Many2one('octa.cheque.allocation', string='Allocation', ondelete='restrict')
    amount = fields.Monetary(string='Amount', currency_field='currency_id')
    currency_id = fields.Many2one(related='cheque_id.currency_id', store=True)
    date = fields.Date(string='Entry Date')
    reversed = fields.Boolean(string='Reversed', default=False)
    reverses_entry_id = fields.Many2one('octa.cheque.entry', string='Reverses', ondelete='restrict')
    idem_key = fields.Char(string='Duplicate Prevention Key', required=True)
    note = fields.Char(string='Note')

    _idem_unique = models.Constraint('UNIQUE(cheque_id, idem_key)',
                                     'This accounting entry is already recorded for this cheque (double posting is prevented).')

    def write(self, vals):
        from .common import in_engine
        if not in_engine():
            raise UserError(_('The accounting entry is managed from the cheque actions only.'))
        return super().write(vals)

    def unlink(self):
        raise UserError(_('The log of the accounting entries cannot be deleted.'))
