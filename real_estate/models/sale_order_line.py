from odoo import _, api, fields, models
from odoo.exceptions import UserError


class SaleOrderLine(models.Model):
    """Lines of an order linked to a unit are the installments of its payment plan.

    Orders without a unit keep the standard Odoo behaviour (price, quantity, taxes).
    """
    _inherit = "sale.order.line"
    _order = 'order_id, start_date, sequence, id'

    amount_percentage = fields.Float('Interest Amount', help="Interest included in this line (all its installments).")
    interset = fields.Float('Interest', digits=(16, 8), default=0.0)
    recerv_unit = fields.Boolean(default=False)
    stop_per = fields.Boolean(default=False)
    install_seq = fields.Char("Installment Sequence")
    readonly = fields.Boolean(default=False)
    product_utility_ids = fields.Many2one('product.utility', string='Property Utility')
    unit_price = fields.Float('Installment Price', default=0.0, digits=(16, 6))
    price_unit = fields.Float(digits=(16, 6))
    pay_type = fields.Selection(
        [('contracting', 'DownPayment'), ('delivery', 'Delivery'), ('maintenance', 'Maintenance'), ('eoi', 'EOI'),
         ('installment', 'Installment'), ('reservation', 'Reservation')], default='contracting', string='Type')
    duration = fields.Selection(selection=[('monthly', 'Monthly'), ('quarterly', 'Quarterly'),
                                           ('mid', 'Half-yearly'), ('annual', 'Yearly')])
    product_id = fields.Many2one(
        compute='_compute_unit_product_id', store=True, readonly=False, precompute=True)
    start_date = fields.Date(string="Start Date")
    no_of_installements = fields.Integer('# Installments', default=1)
    value = fields.Integer('Value')
    percentage = fields.Float('Percentage (%)', digits=(16, 6))
    schedule_period = fields.Selection([('day', 'Day'), ('month', 'Month')], default='day', string='Period Unit')
    install_inv_id = fields.Many2one('account.move', string="Installment Invoice", copy=False)

    @api.depends('order_id.unit_id')
    def _compute_unit_product_id(self):
        for line in self:
            if line.order_id.unit_id and not line.display_type:
                line.product_id = line.order_id.unit_id.product_variant_id
            else:
                line.product_id = line.product_id

    def _is_unit_line(self):
        self.ensure_one()
        return bool(self.order_id.unit_id) and not self.display_type

    @api.depends('no_of_installements', 'order_id.unit_id')
    def _compute_product_uom_qty(self):
        unit_lines = self.filtered(lambda l: l._is_unit_line())
        super(SaleOrderLine, self - unit_lines)._compute_product_uom_qty()
        for line in unit_lines:
            line.product_uom_qty = line.no_of_installements

    @api.depends('unit_price', 'order_id.unit_id')
    def _compute_price_unit(self):
        unit_lines = self.filtered(lambda l: l._is_unit_line())
        super(SaleOrderLine, self - unit_lines)._compute_price_unit()
        for line in unit_lines:
            line.price_unit = line.unit_price
            line.technical_price_unit = line.unit_price

    @api.depends('order_id.unit_id')
    def _compute_tax_ids(self):
        # installments of a unit are not taxed
        unit_lines = self.filtered(lambda l: l._is_unit_line())
        super(SaleOrderLine, self - unit_lines)._compute_tax_ids()
        unit_lines.tax_ids = False

    @api.depends('order_id.unit_id')
    def _compute_discount(self):
        unit_lines = self.filtered(lambda l: l._is_unit_line())
        super(SaleOrderLine, self - unit_lines)._compute_discount()
        unit_lines.discount = 0.0

    @api.onchange('duration')
    def onchange_duration(self):
        months = {'monthly': 1, 'quarterly': 3, 'mid': 6, 'annual': 12}.get(self.duration)
        if months:
            self.value = months
            self.schedule_period = 'month'

    def _plan_base_amount(self):
        """Amount the percentage applies on: the utility price or the unit price after discount."""
        self.ensure_one()
        return self.product_utility_ids.price if self.product_utility_ids else self.order_id.total_amount

    @api.onchange('product_utility_ids', 'percentage', 'no_of_installements', 'interset')
    def _onchange_plan_percentage(self):
        for line in self.filtered(lambda l: l._is_unit_line() and not l.stop_per):
            if line.no_of_installements > 0:
                amount = line.percentage * line._plan_base_amount() / 100
                line.amount_percentage = amount * line.interset / 100
                line.unit_price = (amount + line.amount_percentage) / line.no_of_installements

    @api.onchange('unit_price')
    def _onchange_unit_price(self):
        for line in self.filtered(lambda l: l._is_unit_line() and not l.stop_per):
            base = line._plan_base_amount()
            if base and line.unit_price > 0:
                total = line.unit_price * line.no_of_installements
                amount = total / (1 + line.interset / 100)
                line.amount_percentage = total - amount
                line.percentage = amount / base * 100

    def _get_invoiced_installments(self):
        return self.filtered(lambda l: l._is_unit_line() and l.sudo().install_inv_id.state in (
            'draft', 'waiting_approval', 'approved', 'posted'))

    def write(self, vals):
        # the invoice would keep the old amount, date or type
        fnames = [name for name in ('unit_price', 'price_unit', 'start_date', 'pay_type', 'no_of_installements',
                                    'percentage', 'amount_percentage', 'product_utility_ids') if name in vals]
        for line in self._get_invoiced_installments() if fnames else ():
            for name in fnames:
                field = self._fields[name]
                new, old = field.convert_to_cache(vals[name], line), field.convert_to_cache(line[name], line)
                if abs(new - old) > 0.005 if field.type == 'float' else new != old:
                    raise UserError(_('This installment is already invoiced, it can no longer be changed.'))
        return super().write(vals)

    def unlink(self):
        if not self.env.context.get('real_estate_replan') and self._get_invoiced_installments():
            raise UserError(_('This installment is already invoiced, it can no longer be deleted.'))
        return super().unlink()
