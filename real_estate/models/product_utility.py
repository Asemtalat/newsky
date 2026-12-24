# -*- coding: utf-8 -*-

from odoo import models, fields, api, _,exceptions
import datetime
from dateutil.relativedelta import relativedelta
from odoo.exceptions import ValidationError, UserError
from odoo.exceptions import ValidationError, UserError

class ProductUtility(models.Model):
    _name = 'product.utility'
    _description = 'Product Utility'

    name = fields.Many2one('utility.utility',string='Utility', required=True)
    percent = fields.Float('Percent(%)')
    price = fields.Float(string='Price', required=True, compute='_compute_price', store=True, readonly=False)
    included_price = fields.Boolean(string='Included In Total Price')
    payment_plan_id = fields.Many2one('payment.plan', string='Payment Plan')
    product_id = fields.Many2one('product.template')

    @api.onchange('name')
    def onchange_name(self):
        for rec in self:
            for line in self.product_id.re_project_id.project_utility_ids:
                if rec.name.id == line.utility_id.id:
                    if line.type == 'percent':
                        rec.percent = line.percent
                    elif line.type == 'amount':
                        rec.price = line.percent

    @api.depends('percent', 'product_id.list_price', 'product_id.price_before_discount')
    def _compute_price(self):
        """Percentage utilities follow the unit price, fixed ones keep the amount entered."""
        for rec in self:
            if rec.percent:
                rec.price = rec.percent / 100 * (rec.product_id.price_before_discount or rec.product_id.list_price)
            else:
                rec.price = rec.price
