# -*- coding: utf-8 -*-

from odoo import models, fields, api, _
from odoo.exceptions import ValidationError, UserError
from datetime import datetime
from datetime import date, datetime
from dateutil.relativedelta import relativedelta
import datetime
import calendar
from datetime import timedelta

class RealEstateProject(models.Model):
    _name = "real.estate.project"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _description = "Real Estate Project"
    # _inherit = ["project.project"]
    name = fields.Char()
    code = fields.Char()
    penalty_percentage = fields.Float(string='Penalty Percentage')
    property_account_receivable_id = fields.Many2one('account.account', string='Receivable Account',store=True,readonly=False,
                                                     related='analytic_account_id.property_account_receivable_id',
                                                     domain=[])
    sale_line_id = fields.Many2one(
        'sale.order.line', 'Sales Order Item', copy=False, index='btree_not_null')
    credit_account_id = fields.Many2one('account.account', 'Credit Account', company_dependent=True)
    journal_id = fields.Many2one('account.journal', 'Journal', company_dependent=True)
    currency_id = fields.Many2one(comodel_name="res.currency", string="Currency",
                                  default=lambda self: self.env.user.company_id.currency_id)
    eoi_amount = fields.Monetary(string='EOI Amount', currency_field='currency_id')
    eoi_account_id = fields.Many2one('account.account', 'EOI Account', company_dependent=True)
    cost_credit_account_id = fields.Many2one('account.account', 'Costing Account', company_dependent=True)
    cost_debit_account_id = fields.Many2one('account.account', 'Project Under Construction', company_dependent=True)
    cost_journal_id = fields.Many2one('account.journal', 'Costing Journal', company_dependent=True)
    property_stock_valuation_account_id = fields.Many2one('account.account', 'Valuation Account', company_dependent=True)
    analytic_account_id = fields.Many2one('account.analytic.account', 'Analytic Account', copy=False)
    company_id = fields.Many2one('res.company', string='Company', default=lambda self: self.env.company)
    image_128 = fields.Image('Image', readonly=False)
    image_ids = fields.One2many('project.image', 'project_id', string='Project Images')
    docs_ids = fields.Many2many('ir.attachment', 'project_attach_rel','project_id','attach_id', string='Other Materials')
    # docs_ids = fields.one2many('project.other.attachment', 'project_id', string='Other Attachments')
    map_url = fields.Char('Map URL')
    sale_order_id = fields.Many2one(comodel_name="sale.order", string='Offer')
    # locked = fields.Boolean(default=False, copy=False, help="Locked orders cannot be modified.")
    # authorized_transaction_ids = fields.Many2many(
    #     comodel_name='payment.transaction',
    #     string="Authorized Transactions",
    #     compute='_compute_authorized_transaction_ids',
    #     copy=False,
    #     compute_sudo=True)
    @api.model_create_multi
    def create(self, vals_list):
        projects = super().create(vals_list)
        plan = self.env.ref('analytic.analytic_plan_projects', raise_if_not_found=False) \
            or self.env['account.analytic.plan'].search([], limit=1)
        for project, vals in zip(projects, vals_list):
            if not project.analytic_account_id:
                project.analytic_account_id = self.env['account.analytic.account'].create({
                    'name': project.name,
                    'code': project.code,
                    'plan_id': plan.id,
                    'company_id': project.company_id.id,
                })
            # stored on the analytic account, which did not exist yet while creating the project
            if vals.get('property_account_receivable_id'):
                project.property_account_receivable_id = vals['property_account_receivable_id']
        return projects

    def action_image_preview(self):
        images_ids = self.env['project.image'].search([('project_id', '=', self.id)])
        compose_form = self.env.ref('realestate_project.real_image_preview_form')
        if not images_ids:
            raise ValidationError("There Is No Images To View")
        else:
            return {
                'name': 'Image Preview',
                'view_mode': 'form',
                'res_model': 'project.image.preview',
                'type': 'ir.actions.act_window',
                'views': [(compose_form.id, 'form')],
                'view_id': compose_form.id,
                'context': {
                    'default_project_id': self.id,
                    'default_image_id': images_ids[0].id,
                    'default_image_ids': [(6, 0, self.image_ids.ids)],
                    'default_image_preview': images_ids[0].image,
                },
                'target': 'current',
            }

    def open_project_units(self):
        views = [
            (self.env.ref('product.product_template_kanban_view').id, 'kanban'),
            (self.env.ref('real_estate.product_template_tree_view_inherit').id, 'list'),
            (self.env.ref('product.product_template_only_form_view').id, 'form'),
        ]
        return {
            'name': 'Units',
            'view_mode': 'kanban,list,form',
            'res_model': 'product.template',
            'views': views,
            'type': 'ir.actions.act_window',
            'context': {
                'default_re_project_id': self.id,
            },
            'domain':[('re_project_id','=',self.id)],
            'target': 'current',
        }