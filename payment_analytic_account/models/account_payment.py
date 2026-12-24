from odoo import models, fields


class AccountPayment(models.Model):
    _inherit = 'account.payment'

    analytic_tag_ids = fields.Many2many('account.account.tag', string='Analytic Tags')
    analytic_account_id = fields.Many2one(
        'account.analytic.account', string="Analytic Account", copy=False,
        help="Analytic account (project / unit) this payment belongs to. "
             "It is set at 100% on every line of the payment's journal entry.")

    def _apply_analytic_account(self):
        """Write the payment's analytic account on its journal items."""
        for payment in self:
            if payment.analytic_account_id and payment.move_id:
                payment.move_id.line_ids.write({
                    'analytic_distribution': {str(payment.analytic_account_id.id): 100},
                })

    def action_post(self):
        res = super().action_post()
        self._apply_analytic_account()
        return res
