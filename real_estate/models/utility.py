# -*- coding: utf-8 -*-
from odoo import models, fields, api, exceptions, _
from datetime import date, datetime, time, timedelta
from odoo.fields import Date, Datetime

class Utility(models.Model):
    _name = "utility.utility"
    _description = 'Utility Utility'
    name = fields.Char('Name')
    code = fields.Char('Code')
    account_id = fields.Many2one('account.account','Account')
    percent = fields.Float('Percent(%)')
    receivable_account_id = fields.Many2one('account.account', string='Receivable Account',
                                            domain=[('account_type', '=', 'asset_receivable')],
                                            default=lambda
                                                self: self.env.company.account_default_pos_receivable_account_id)

    company_id = fields.Many2one(comodel_name="res.company", string="Company",
                                 default=lambda self: self.env.company,
                                 )
    journal_id = fields.Many2one(comodel_name="account.journal", string="Journal", domain=[('type', '=', 'sale')], )

    def copy_data(self, default=None):
        return [dict(vals, name=_("%s (copy)", utility.name))
                for utility, vals in zip(self, super().copy_data(default=default))]

    _name_uniq = models.Constraint(
        'unique (name)',
        'Name must be unique!',
    )