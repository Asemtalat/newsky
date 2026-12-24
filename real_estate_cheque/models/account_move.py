from odoo import _, models
from odoo.exceptions import UserError
from odoo.addons.octa_cheque_management.models.common import join_list

from .sale_order import CLOSED_CHEQUE_STATES


class AccountMove(models.Model):
    _inherit = 'account.move'

    def _get_installment_obligations(self):
        invoices = self.filtered(lambda m: m.move_type == 'out_invoice' and m.unit_id)
        if not invoices:
            return self.env['octa.cheque.obligation'].sudo()
        return self.env['octa.cheque.obligation'].sudo().search([
            ('source_kind', '=', 're_installment'), ('effective_invoice_id', 'in', invoices.ids)])

    def _post(self, soft=True):
        posted = super()._post(soft=soft)
        # cheques received or collected while the installment was a draft get their entries now
        posted._get_installment_obligations()._after_invoice_linked()
        return posted

    def button_draft(self):
        booked = self._get_installment_obligations().allocation_ids.filtered(
            lambda a: a.state == 'active' and a.acc_status != 'none')
        if booked:
            raise UserError(_(
                'The installment invoice has cheque entries (%s); it cannot be reset to draft. Use the cheque actions first.',
                join_list(self.env, booked.cheque_id.mapped('name'))))
        return super().button_draft()

    def button_cancel(self):
        held = self._get_installment_obligations().allocation_ids.filtered(
            lambda a: a.state == 'active' and a.cheque_id.state not in CLOSED_CHEQUE_STATES)
        if held:
            raise UserError(_(
                'The installment is covered by a cheque that is not closed (%s); stop its coverage before cancelling the invoice.',
                join_list(self.env, held.cheque_id.mapped('name'))))
        return super().button_cancel()
