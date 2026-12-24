from odoo import models


class AccountPaymentRegister(models.TransientModel):
    _inherit = "account.payment.register"

    def _add_contract_vals(self, vals, moves):
        """Link the payment to the contract / installment it collects."""
        moves = moves.filtered('sale_order')
        order = moves.sale_order
        if len(order) == 1:
            vals.update({
                'so_id': order.id,
                'offer_id': order.id,
                'install_id': moves.id if len(moves) == 1 else False,
                'pay_type': moves.pay_type if len(moves) == 1 and moves.pay_type not in ('waiver', 'penalties') else False,
                'analytic_account_id': order.unit_id.analytic_account_id.id,
            })
        return vals

    def _create_payment_vals_from_wizard(self, batch_result):
        vals = super()._create_payment_vals_from_wizard(batch_result)
        return self._add_contract_vals(vals, batch_result['lines'].move_id)

    def _create_payment_vals_from_batch(self, batch_result):
        vals = super()._create_payment_vals_from_batch(batch_result)
        return self._add_contract_vals(vals, batch_result['lines'].move_id)
