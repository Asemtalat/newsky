# -*- coding: utf-8 -*-
"""أسماء العرض للنماذج الوسيطة (تخصيصات، محاولات، سطور) حتى لا تظهر في الواجهة كـ «model,id»."""
from odoo import _, api, models


class OctaChequeDisplay(models.Model):
    _inherit = 'octa.cheque'

    @api.depends('name', 'cheque_number')
    def _compute_display_name(self):
        """الرقم الداخلي + رقم الورقة المكتوب عليها: المستخدم يبحث ويتعرّف على الشيك برقمه الورقي لا بترقيم النظام."""
        for rec in self:
            rec.display_name = '%s · %s' % (rec.name, rec.cheque_number) if rec.cheque_number else (rec.name or '')


class OctaChequeAllocationDisplay(models.Model):
    _inherit = 'octa.cheque.allocation'

    @api.depends('obligation_id.display_name', 'amount', 'currency_id')
    def _compute_display_name(self):
        for rec in self:
            amount = rec.currency_id.format(rec.amount) if rec.currency_id else rec.amount
            rec.display_name = '%s — %s' % (rec.obligation_id.display_name or '', amount)


class OctaChequeAttemptDisplay(models.Model):
    _inherit = 'octa.cheque.attempt'

    @api.depends('cheque_id.name', 'attempt_no')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = _('%s / Attempt %s', rec.cheque_id.name or '', rec.attempt_no or '')


class OctaChequeEntryDisplay(models.Model):
    _inherit = 'octa.cheque.entry'

    @api.depends('cheque_id.name', 'move_id.name', 'payment_id.name', 'kind')
    def _compute_display_name(self):
        labels = dict(self._fields['kind']._description_selection(self.env))
        for rec in self:
            ref = rec.move_id.name or rec.payment_id.name or ''
            rec.display_name = ' / '.join(x for x in (rec.cheque_id.name, labels.get(rec.kind, rec.kind), ref) if x)


class OctaChequePortfolioLineDisplay(models.Model):
    _inherit = 'octa.cheque.portfolio.line'

    @api.depends('portfolio_id.name', 'cheque_id.name')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = '%s / %s' % (rec.portfolio_id.name or '', rec.cheque_id.name or '')


class OctaChequeBatchLineDisplay(models.Model):
    _inherit = 'octa.cheque.receipt.batch.line'

    @api.depends('batch_id.name', 'cheque_number')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = '%s / %s' % (rec.batch_id.name or '', rec.cheque_number or '#%s' % (rec.id or ''))


class OctaChequeReplacementNewDisplay(models.Model):
    _inherit = 'octa.cheque.replacement.new'

    @api.depends('replacement_id.name', 'cheque_number', 'cheque_id.name')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = '%s / %s' % (
                rec.replacement_id.name or '', rec.cheque_number or rec.cheque_id.name or '#%s' % (rec.id or ''))


class OctaChequeTransferLineDisplay(models.Model):
    _inherit = 'octa.cheque.transfer.line'

    @api.depends('transfer_id.name', 'cheque_id.name')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = '%s / %s' % (rec.transfer_id.name or '', rec.cheque_id.name or '')
