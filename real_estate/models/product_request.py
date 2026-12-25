# -*- coding: utf-8 -*-

from odoo import models, fields, api, _
from dateutil.relativedelta import relativedelta
from odoo.exceptions import AccessError, UserError, ValidationError

from .states import HOLDING_STATES


class ProductRequest(models.Model):
    _name = 'product.request'
    _description = 'Product Request'
    _inherit = ['mail.thread', 'mail.activity.mixin']

    hold_type = fields.Selection([
        ('manual', 'Manual'),
        ('automatic', 'Automatic'),
    ], tracking=True, default='automatic')
    active = fields.Boolean(default=True)
    product_id = fields.Many2one('product.template', string='Property Name', tracking=True, required=True,
                                 readonly=True,
                                 )
    customer_id = fields.Many2one('res.partner', string='Customer', tracking=True, )
    sales_person_id = fields.Many2one('res.users', string='Sales Person',
                                      tracking=True, readonly=True, default=lambda self: self.env.user)
    hold_reason = fields.Text(string='Hold Reason', required=True, )
    header_inv = fields.Boolean(default=False)
    hold_days = fields.Integer(string='Hold Days', default=2)
    name = fields.Char('Hold Request', required=True, index=True, copy=False, default='New')
    state = fields.Selection([('request', 'Request'),
                              ('approve', 'Approve'),
                              ('reject', 'Reject')], default='request')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', 'New') == 'New':
                vals['name'] = self.env['ir.sequence'].next_by_code('product.request') or '/'
        return super().create(vals_list)

    @api.constrains('hold_days')
    def _check_hold_days(self):
        if any(request.hold_days <= 0 for request in self):
            raise ValidationError(_('A hold lasts one day at least.'))

    def _check_hold_rights(self, *groups):
        if not self.env.su and not any(self.env.user.has_group(group) for group in groups):
            raise AccessError(_('You are not allowed to do this step. Ask the person in charge of it.'))

    def action_approve_request(self):
        self.ensure_one()
        self._check_hold_rights('real_estate.group_unit_hold_request', 'real_estate_security.group_manager')
        if self.state != 'request':
            raise UserError(_('This hold request was already answered.'))
        if self.product_id.state != 'sale':
            raise UserError(_('Only a unit that is for sale can be put on hold.'))
        # sudo: whoever may hold a unit does not need the right to edit it
        self.product_id.sudo().write({
            'state': 'hold',
            'customer_id': self.customer_id.id,
            'requset_id': self.id,
            'hold_date': fields.Date.context_today(self),
        })
        self.state = 'approve'
        history_line_ids = self.env['product.history'].create({
            'product_id': self.product_id.id,
            'state': 'hold_approve',
            'confirm_date': fields.Datetime.now(),
        })

        requests_list = self.env['product.request'].sudo().search([('id', '!=', self.id),('product_id', '=', self.product_id.id)])
        if requests_list:
            for request in requests_list:
                request.action_reject_request()
                request.active = False

    def action_reject_request(self):
        self._check_hold_rights('real_estate_security.group_manager')
        self.state = 'reject'
        history_line_ids = self.env['product.history'].create({
            'product_id': self.product_id.id,
            'state': 'hold_rejected',
            'confirm_date': fields.Datetime.now(),
        })

    @api.model
    def _release_expired_holds(self):
        """A hold ends after its days: the unit is for sale again. Called every hour."""
        today = fields.Date.context_today(self)
        units = self.env['product.template'].sudo().search([
            ('state', '=', 'hold'), ('requset_id', '!=', False), ('hold_date', '!=', False)])
        for unit in units:
            request = unit.requset_id
            if unit.hold_date + relativedelta(days=max(request.hold_days, 1)) > today:
                continue
            if self.env['sale.order'].sudo().search_count([
                    ('unit_id', '=', unit.id), ('state', 'in', HOLDING_STATES)], limit=1):
                continue
            request.message_post(body=_('The hold ended after %s days: the unit is for sale again.', request.hold_days))
            unit.action_back_to_sale_product()

    def close_dialog(self):
        history_line_ids = self.env['product.history'].create({
            'product_id': self.product_id.id,
            'state': 'hold',
            'confirm_date': fields.Datetime.now(),
        })
        users = self.env.ref('real_estate.group_unit_hold_request').all_user_ids
        if users:
            self.message_post(
                subject='New Request',
                body='%s Creates New Request For Unit %s' % (self.sales_person_id.name, self.product_id.name),
                partner_ids=users.partner_id.ids,
            )
            self.action_approve_request()

