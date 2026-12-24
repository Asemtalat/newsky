# -*- coding: utf-8 -*-
from odoo import models, fields, api, exceptions, _
from datetime import date, datetime, time, timedelta
from odoo.fields import Date, Datetime
from odoo.tools import float_compare


class CRMTeam(models.Model):
    _inherit = 'crm.team'

    product_ids = fields.Many2many('product.template')
    sales_manager_id = fields.Many2one(comodel_name='res.users', string="Sales Manager")
    sales_director_id = fields.Many2one(comodel_name='res.users', string="Sales Director")
    project_ids = fields.Many2many(comodel_name="project.project", relation="project_id_team_id_rel", column1="team_id",
                                   column2="project_id", string="Projects")
