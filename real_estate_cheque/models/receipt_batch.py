from odoo import api, fields, models


class OctaChequeReceiptBatch(models.Model):
    _inherit = 'octa.cheque.receipt.batch'

    re_order_id = fields.Many2one(
        'sale.order', string='Contract', copy=False, index='btree_not_null', ondelete='restrict', readonly=True,
        help='The contract from which the receipt was opened; its installments are suggested first.')


class OctaChequeReceiptSuggest(models.TransientModel):
    _inherit = 'octa.cheque.receipt.suggest'

    re_order_id = fields.Many2one(
        'sale.order', string='Contract', default=lambda self: self._default_re_order_id(),
        help='Leave it empty to show the installments of all the contracts of the customer.')

    @api.model
    def _default_re_order_id(self):
        return self.env['octa.cheque.receipt.batch'].browse(self.env.context.get('default_batch_id')).re_order_id

    def _candidate_domain(self):
        domain = super()._candidate_domain()
        return domain + [('re_order_id', '=', self.re_order_id.id)] if self.re_order_id else domain

    @api.depends('re_order_id')
    def _compute_lines(self):
        super()._compute_lines()
