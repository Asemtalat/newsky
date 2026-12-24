from odoo import _, models


class OctaChequeAllocation(models.Model):
    _inherit = 'octa.cheque.allocation'

    def _re_paper_status(self):
        """(label, can the coverage be released now?, what to do otherwise).

        Only papers in the company's safe are released from the contract; papers that left it
        (bank, supplier, rejected, lost...) are closed first with the actions of the cheque itself.
        """
        self.ensure_one()
        cheque = self.cheque_id
        if cheque.state == 'lost':
            return _('Lost / Damaged'), False, _('Record that the original was found, or close the loss file first.')
        if cheque.state == 'rejected':
            return _('Rejected'), False, _('Settle the rejection first: substitute settlement, replacement or return to the customer.')
        if self.alt_settled_amount:
            return _('Has a Substitute Settlement'), False, _('End the effect of the substitute settlement with its actions first.')
        if cheque.endorsement_state == 'active' or cheque.custody_type == 'supplier':
            return _('With a vendor (endorsed)'), False, _('Wait for the result of the vendor collection or record the return of the cheque.')
        if cheque.withdrawal_state == 'requested' or cheque.bank_position != 'none' or cheque.custody_type == 'bank':
            return _('With the Bank'), False, _('Request the withdrawal of the cheque from the bank, then confirm the recovery of the original.')
        if cheque.custody_type in ('customer', 'transit'):
            return _('Outside the Company Custody'), False, _('Confirm that the original reached the custody of the company first.')
        if cheque.state == 'draft':
            return _('Draft (not approved)'), True, ''
        return _('In the Company Custody'), True, ''
