from odoo import _, api, fields, models
from odoo.exceptions import UserError


def pay_type_labels(env):
    _ = env._
    return {
        'contracting': _('Contracting Payment'),
        'installment': _('Installment'),
        'delivery': _('Delivery Payment'),
        'maintenance': _('Maintenance'),
        'reservation': _('Reservation Payment'),
        'eoi': _('Expression of Interest'),
    }


class OctaChequeObligation(models.Model):
    """One obligation per installment (order line) of a unit contract.

    Amount, due date and invoice always come from the installment itself; nothing is copied.
    """
    _inherit = 'octa.cheque.obligation'

    source_kind = fields.Selection(
        selection_add=[('re_installment', 'Unit Contract Installment')], ondelete={'re_installment': 'cascade'})
    re_line_id = fields.Many2one(
        'sale.order.line', string='Contract Installment', ondelete='restrict', index='btree_not_null', copy=False, readonly=True)
    re_order_id = fields.Many2one(
        'sale.order', string='Contract', related='re_line_id.order_id', store=True, index='btree_not_null')
    re_unit_id = fields.Many2one(
        'product.template', string='Unit', related='re_order_id.unit_id', store=True, index='btree_not_null')
    re_project_id = fields.Many2one(
        'real.estate.project', string='Project', related='re_unit_id.re_project_id', store=True, index='btree_not_null')
    re_pay_type = fields.Selection(related='re_line_id.pay_type', string='Payment Type', store=True)
    re_source_live = fields.Boolean(
        string='Installment Open?', compute='_compute_re_source_live', store=True,
        help='The contract of the installment is active. Cancelling or replacing the contract makes the obligation "Cancelled" and keeps the history of its cheques.')

    _re_line_unique = models.Constraint('UNIQUE(re_line_id)', 'This installment can have one cheque obligation only.')
    _re_source_consistent = models.Constraint(
        "CHECK((source_kind = 're_installment') = (re_line_id IS NOT NULL))",
        'The type of the obligation does not match the contract installment linked to it.')

    @api.depends('re_line_id', 're_order_id.state', 're_order_id.inv_calc_payment')
    def _compute_re_source_live(self):
        for obligation in self:
            obligation.re_source_live = obligation.re_line_id._is_cheque_installment()

    # ---- hooks of the cheque module
    def _source_amount(self):
        self.ensure_one()
        return self.re_line_id.price_total if self.re_line_id else super()._source_amount()

    def _source_due_date(self):
        self.ensure_one()
        line = self.re_line_id
        return (line.install_inv_id.invoice_date_due or line.start_date) if line else super()._source_due_date()

    def _source_invoice(self):
        self.ensure_one()
        return self.re_line_id.install_inv_id if self.re_line_id else super()._source_invoice()

    def _source_active(self):
        self.ensure_one()
        return self.re_source_live if self.re_line_id else super()._source_active()

    def _source_label(self):
        self.ensure_one()
        line = self.re_line_id
        if not line:
            return super()._source_label()
        return ' '.join(filter(None, [
            pay_type_labels(self.env).get(line.pay_type), line.install_seq, line.product_utility_ids.name.name]))

    def _source_group(self):
        self.ensure_one()
        if not self.re_line_id:
            return super()._source_group()
        return ' - '.join(filter(None, [self.re_order_id.name, self.re_unit_id.name]))

    @api.depends('re_line_id.pay_type', 're_line_id.install_seq', 're_line_id.product_utility_ids')
    def _compute_name(self):
        super()._compute_name()

    @api.depends('re_order_id.name', 're_unit_id.name')
    def _compute_source_group(self):
        super()._compute_source_group()

    @api.depends('re_line_id.start_date', 're_line_id.install_inv_id.invoice_date_due')
    def _compute_due_date(self):
        super()._compute_due_date()

    @api.depends('re_line_id.price_total')
    def _compute_amount_scheduled(self):
        super()._compute_amount_scheduled()

    @api.depends('re_line_id.install_inv_id')
    def _compute_source_invoice(self):
        super()._compute_source_invoice()

    @api.depends('re_source_live')
    def _compute_open(self):
        super()._compute_open()

    # ---- guards
    def write(self, vals):
        if {'re_line_id', 'source_kind'} & set(vals) and any(
                obligation.source_kind == 're_installment' for obligation in self):
            raise UserError(_('The link between the obligation and the contract installment cannot change after creation.'))
        return super().write(vals)

    @api.model
    def _re_sync_lines(self, lines):
        """Create the missing obligations of the installments; safe to call any number of times.

        sudo: the obligation is a consequence of the contract, confirmed by people without cheque rights.
        """
        Obligation = self.sudo().with_context(tracking_disable=True, mail_create_nolog=True)
        lines = lines.sudo().filtered(lambda l: l._is_cheque_installment())
        done = Obligation.search([('re_line_id', 'in', lines.ids)]).re_line_id
        return Obligation.create([{
            'source_kind': 're_installment',
            're_line_id': line.id,
            'direction': 'receivable',
            'company_id': line.order_id.company_id.id,
            'partner_id': line.order_id.partner_id.id,
            'currency_id': line.order_id.currency_id.id,
        } for line in lines - done])
