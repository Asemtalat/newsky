# -*- coding: utf-8 -*-

from odoo import models, fields, api, _, exceptions
from odoo.exceptions import AccessError, UserError, ValidationError
import logging

from .states import HOLDING_STATES

_logger = logging.getLogger(__name__)

class FinishingType(models.Model):
    _name = 'finishing.type'
    _description = 'Finishing Type'

    name = fields.Char()

class ProductTemplateInherited(models.Model):
    _inherit = 'product.template'

    product_last_state_date = fields.Datetime(string='Last State', compute='get_product_last_state_date', store=True)
    can_user_edit = fields.Boolean(string='Can User Edit', default=False, compute='get_can_user_edit')

    def write(self, vals):
        if not self.env.su and any(field in vals for field in ('total_Area', 'meter_price', 'list_price')):
            if not self.env.user.has_group('real_estate.sales_group_update_price'):
                raise UserError(_('You are not allowed to update prices.'))
        return super().write(vals)

    @api.depends('name', 'is_residential')
    def get_can_user_edit(self):
        for rec in self:
            if rec.is_residential:
                if self.env.user.has_group('real_estate.group_unit_create_edit'):
                    rec.can_user_edit = True
                else:
                    rec.can_user_edit = False
            else:
                rec.can_user_edit = True

    @api.depends('product_history_ids')
    def get_product_last_state_date(self):
        for rec in self:
            last = False
            if rec.product_history_ids:
                history = rec.env['product.history'].search([('product_id', '=', rec.id)], limit=1,
                                                            order='create_date desc')
                last = history.confirm_date

            rec.product_last_state_date = last

    @api.depends('is_residential')
    def _compute_display_name(self):
        units = self.filtered(lambda t: t.is_residential or t.is_land)
        super(ProductTemplateInherited, self - units)._compute_display_name()
        for unit in units:
            unit.display_name = unit.name

    @api.constrains('company_id')
    def _check_sale_product_company(self):
        # units may be moved between companies even if they were offered before
        return super(ProductTemplateInherited, self.filtered(lambda t: not t.is_residential))._check_sale_product_company()

    @api.depends('re_project_id')
    def compute_filter_privilege_id(self):
        for rec in self:
            rec.filter_privilege_id = rec.re_project_id.project_singularity_ids.mapped('privilege_id').ids

    def product_activity_notifications(self, users, res_id, summary):
        for user in users:
            user_obj = self.env['res.users'].sudo().browse(user)
            allowed_company_ids = user_obj.company_ids.ids
            current_company_id = self.env['product.template'].browse(res_id).company_id.id

            if current_company_id in allowed_company_ids:
                self.env['mail.activity'].sudo().create({
                    'activity_type_id': self.env.ref('mail.mail_activity_data_email').id,
                    'user_id': user,
                    'res_id': res_id,
                    'type': 'request',
                    'summary': summary,
                    'res_model_id': self.env['ir.model'].sudo().search([('model', '=', 'product.template')],
                                                                       limit=1).id,
                    'company_id': current_company_id,
                })

    state_value = fields.Char(compute='get_state_value')

    def get_state_value(self):
        for rec in self:

            dura = dict(self._fields['state'].selection)
            if dura[rec.state]:
                rec.state_value = dura[rec.state]
            else:
                rec.state_value = False

    @api.onchange('re_project_id')
    def onchange_project_id(self):
        for rec in self:
            rec.unit_type_id = False
            rec.map_url = rec.re_project_id.map_url
            rec.payment_plan_id = rec.re_project_id.payment_plan_ids.ids
            if rec.is_composite:
                rec.composite_unit_ids = False

    def reset_payment_plan_id(self):
        for rec in self:
            rec.payment_plan_id = rec.re_project_id.payment_plan_ids

    @api.onchange('re_project_id')
    @api.constrains('re_project_id')
    def onchange_project_set_carspot(self):
        for rec in self:
            if not rec.is_composite:
                rec.car_spot = rec.re_project_id.car_spot
                rec.car_spot_price = rec.re_project_id.car_spot_price
                rec.parking_code = rec.re_project_id.parking_code

    @api.onchange('composite_unit_ids')
    def onchange_composite_unit_ids(self):
        for rec in self:
            rec.total_Area = sum(rec.composite_unit_ids.mapped('total_Area'))
            rec.list_price = sum(rec.composite_unit_ids.mapped('list_price'))
            rec.min_deposit_amount = sum(rec.composite_unit_ids.mapped('min_deposit_amount'))
            rec.car_spot = any(f.car_spot for f in rec.composite_unit_ids)
            rec.car_spot_price = sum(rec.composite_unit_ids.mapped('car_spot_price'))

    _parking_code_unique = models.Constraint(
        'unique(parking_code, re_project_id)',
        'Parking Code Unique per project',
    )

    filter_privilege_id = fields.Many2many(comodel_name="privilege.privilege", compute="compute_filter_privilege_id")
    unit_type_id = fields.Many2one(comodel_name="unit.type", string='Unit Type')
    unit_category_id = fields.Many2one(comodel_name="project.category", )
    attached_area_ids = fields.One2many(comodel_name="attached.area.line", inverse_name='product_id')
    total_attached_area = fields.Float(compute="compute_total_attached_area", store=True)
    total_utilities = fields.Float(compute="compute_total_utilities", store=True)
    car_spot = fields.Boolean(string="", )
    car_spot_price = fields.Float(tracking=True)
    maintenance_deposit = fields.Boolean(string='Utilities Delivery', tracking=True, )
    unit_deleivery = fields.Boolean(string='Unit Delivery', tracking=True, )
    building_deleivery = fields.Boolean(string='Building Delivery', tracking=True, )
    key_deleivery = fields.Boolean(string='Key Delivery', tracking=True, )
    electricity_deleivery = fields.Boolean(string='Electric Delivery', tracking=True, )
    planet = fields.Boolean(string='Planet Area', tracking=True, )
    planet_date = fields.Date(string="Date", required=False, )
    analytic_account_id = fields.Many2one('account.analytic.account', string="Analytic Account", copy=False,
                                          readonly=False,
                                          ondelete='cascade', store=True,
                                          help="Link this project to an analytic account if you need financial management on projects. "
                                               "It enables you to connect projects with budgets, planning, cost and revenue analysis, timesheets on projects, etc.")
    total_amout = fields.Float(compute='_compute_total_amount', store=True)
    remain_amount = fields.Float(string='Remaining Amount', compute='_compute_remain_amount')
    remain_amount_with_interest = fields.Float(string='Remaining Amount With Interest',
                                               compute='_compute_remain_amount_with_interest')
    booked_date = fields.Date(string='Booked Date')
    hold_date = fields.Date(string='Hold Date')
    image_ids = fields.One2many('product.image', 'product_id', string='Product Images')
    purchase_ok = fields.Boolean('Can be Purchased', default=False, tracking=True, )
    is_residential = fields.Boolean('Is Unit', default=False, tracking=True, )
    is_composite = fields.Boolean('Is Composite', default=False, tracking=True, )
    composite_unit_ids = fields.Many2many('product.template', 'product_tmpl_rel', 'ptid', 'cptid', string="Units")
    is_land = fields.Boolean('Is Land', default=False, tracking=True, )
    is_interest = fields.Boolean('Is Interest', default=False, tracking=True, )
    is_penalty = fields.Boolean('Is Penalty', default=False, tracking=True, )
    payment_plan_id = fields.Many2many('payment.plan', 'payment_table1', 'merge1', 'plan_table1',
                                       tracking=True, string='Payment Plan')
    product_room_ids = fields.One2many('product.room', 'product_id', tracking=True, )
    product_history_ids = fields.One2many('product.history', 'product_id', tracking=True, )
    product_utility_ids = fields.One2many('product.utility', 'product_id', tracking=True, )
    customer_id = fields.Many2one('res.partner', string='Property Customer', tracking=True, )
    vendor_id = fields.Many2one('res.partner', domain=[('supplier_rank', '>', 0)], string='Property Owner',
                                tracking=True, )
    unit_code = fields.Char(string='Unit Identifier', default='code', tracking=True, )
    requset_id = fields.Many2one('product.request')
    state = fields.Selection([
        ('sale', 'For Sale'),
        ('hold', 'Hold'),
        ('pending', 'Pending Reservation'),
        ('booked', 'Booked'),
        ('contract', 'Contract'),
        ('deal', 'Deal'),
        ('sold', 'Sold'),
        ('blocked', 'Blocked'),
        ('under_review', 'Under Review'),
    ], string='Status', readonly=False, copy=False, index=True, tracking=True, default='blocked')
    confirm_date = fields.Date(string='Confirmation Date', readonly=True)
    floor_num = fields.Integer(string='Floor # invisible')
    floor_number = fields.Integer(string='Floor Number')
    room = fields.Text(string='# Rooms', tracking=True, )
    bathrooms = fields.Integer(string="Bathrooms")
    block = fields.Selection(selection=[('a', 'A'), ('b', 'B'), ('c', 'C'), ('d', 'D')], string="Block")
    terrace = fields.Integer(string="Terrace")
    maid_Bath = fields.Selection(selection=[('maid_bath', 'Maid&Bath')], string="Maid&Bath")
    dining = fields.Selection(selection=[('dining', 'Dining')], string="Dining")
    living = fields.Selection(selection=[('living', 'Living')], string="Living")
    privilege = fields.Char(string="Privilege")
    dressing = fields.Selection(selection=[('dressing', 'Dressing')], string="Dressing")
    list_price = fields.Float(
        'Sales Price', default=1.0,
        digits='Product Price',
        help="Price at which the product is sold to customers.",
        tracking=True,
        compute='compute_list_price',
        store=True,
        readonly=False
    )

    total_Area = fields.Float(string='Unit Area', tracking=True, readonly=False)
    min_deposit_amount = fields.Monetary(string="Min Deposit Amount", tracking=True, )
    min_deposit_amount_temp = fields.Monetary(string="Min Deposit Amount Temp")
    delivery_date = fields.Date(string='Delivery Date')
    actual_delivery_date = fields.Date(string='Actual Delivery Date')
    delivery_type = fields.Selection(selection=[('forced_delivery', 'Forced delivery'),
                                                ('actual_delivery', 'Actual delivery'), ])
    finishing_type_id = fields.Many2one(comodel_name="finishing.type", string="Finishing Type", )
    project_utility_ids = fields.Many2many('utility.utility', compute='calc_project_utilities_ids')
    reserve_days_no = fields.Integer(string="No. of Reservation Days ", compute="get_reserve_days_no",
                                     readonly=False, store=True)


    @api.depends('total_Area', 'meter_price', 'total_attached_area', 'car_spot_price', 'car_spot', 'is_residential',
                 'is_composite', 'apply_discount', 'discount_type', 'discount_amount', 'discount_percentage')
    def compute_list_price(self):
        """Units are priced from their area; the price of any other product is entered manually."""
        for rec in self:
            if rec.is_residential and not rec.is_composite:
                rec.list_price = rec.get_updated_listprice()
            else:
                rec.list_price = rec.list_price

    @api.depends('attached_area_ids', 'attached_area_ids.price')
    def compute_total_attached_area(self):
        for rec in self:
            total = 0
            for area in rec.attached_area_ids:
                total += area.total
            rec.total_attached_area = total

    @api.depends('product_utility_ids', 'price_before_discount', 'list_price', 'product_utility_ids.price')
    def compute_total_utilities(self):
        for rec in self:
            total = 0
            total = sum(
                rec.product_utility_ids.mapped('price'))
            rec.total_utilities = total

    @api.depends('re_project_id', 're_project_id.reserve_days_no')
    def get_reserve_days_no(self):
        for rec in self:
            rec.reserve_days_no = rec.re_project_id.reserve_days_no

    @api.depends('re_project_id')
    def calc_project_utilities_ids(self):
        for rec in self:
            rec.project_utility_ids = rec.re_project_id.project_utility_ids.mapped('utility_id').ids

    @api.constrains('name')
    def _edit_analytic_account_id_name(self):
        for pro in self:
            if pro.analytic_account_id:
                pro.analytic_account_id.name = pro.name

    @api.model_create_multi
    def create(self, vals_list):
        products = super().create(vals_list)
        units = products.filtered(lambda p: p.is_residential or p.is_land)
        if units and not self.env.su and not self.env.user.has_group('real_estate.group_unit_create_edit'):
            raise UserError(_('Only users with the "Create/Edit Unit" permission can create or edit units.'))
        default_plan = self.env.ref('analytic.analytic_plan_projects', raise_if_not_found=False) \
            or self.env['account.analytic.plan'].search([], limit=1)
        for unit in units:
            project = unit.re_project_id
            analytic_account = self.env['account.analytic.account'].sudo().create({
                'name': unit.name,
                'code': str(unit.id),
                'plan_id': (project.analytic_account_id.plan_id or default_plan).id,
                'is_project': False,
                'is_unit_property': True,
                'property_account_receivable_id': project.property_account_receivable_id.id,
                'company_id': unit.company_id.id,
            })
            unit.analytic_account_id = analytic_account
        return products

    @api.depends('remain_amount')
    def _compute_remain_amount_with_interest(self):
        for unit in self:
            unit.remain_amount_with_interest = unit.remain_amount

    @api.depends('customer_id')
    def _compute_remain_amount(self):
        # open installments of this unit, interest included
        residuals = dict(self.env['account.move'].sudo()._read_group([
            ('unit_id', 'in', self.ids),
            ('move_type', '=', 'out_invoice'),
            ('state', '=', 'posted'),
            ('utility_invoice', '=', False),
        ], ['unit_id'], ['amount_residual:sum']))
        for unit in self:
            unit.remain_amount = residuals.get(unit._origin, 0.0)

    @api.depends('list_price', 'product_utility_ids', 'payment_plan_id')
    def _compute_total_amount(self):
        for product in self:
            product.total_amout = product.list_price
            for line in product.product_utility_ids:
                if line.included_price == True:
                    product.total_amout += line.price

    def action_view_hold_units(self):
        return {
            'name': "Hold Requests",
            'domain': [('product_id', '=', self.id)],
            'view_mode': 'list,form',
            'res_model': 'product.request',
            'type': 'ir.actions.act_window',
            'target': 'current',
        }

    def action_create_sale_order_inherited(self):
        return {
            'name': "Offer",
            'context': {
                'form_view_ref': 'real_estate.sale_order_view_tree_inherit_crm',
                'default_unit_id': self.id,
                'default_partner_id': self.customer_id.id,
                'default_readonly': True
            },
            'view_mode': 'form',
            'res_model': 'sale.order',
            'type': 'ir.actions.act_window',
            'target': 'current',
        }

    def action_image_preview(self):
        images_ids = self.env['product.image'].search([('product_id', '=', self.id)])
        compose_form = self.env.ref('real_estate.real_image_preview_form')
        if not images_ids:
            raise ValidationError("There Is No Images To View")
        else:
            return {
                'name': 'Image Preview',
                'view_mode': 'form',
                'res_model': 'product.image.preview',
                'type': 'ir.actions.act_window',
                'views': [(compose_form.id, 'form')],
                'view_id': compose_form.id,
                'context': {
                    'default_product_id': self.id,
                    'default_image_id': images_ids[0].id,
                    'default_image_ids': [(6, 0, self.image_ids.ids)],
                    'default_image_preview': images_ids[0].image,
                },
                'target': 'current',
            }

    @api.onchange('is_residential', 'is_land')
    @api.constrains('is_residential', 'is_land')
    def _onchange_is_residential(self):
        for line in self:
            if line.is_residential == True or line.is_land == True:
                line.type = 'service'

    def action_hold_request(self):
        compose_form = self.env.ref('real_estate.sale_hold_request_wizard')
        return {
            'name': 'Hold Request',
            'view_mode': 'form',
            'res_model': 'product.request',
            'type': 'ir.actions.act_window',
            'views': [(compose_form.id, 'form')],
            'view_id': compose_form.id,
            'context': {
                'default_sales_person_id': self.env.user.id,
                'default_product_id': self.id,
            },
            'target': 'new',
        }

    def unlink(self):
        if not self.env.user.has_group('real_estate.real_estate_group_delete'):
            raise ValidationError(_('You are not allowed to delete products'))
        return super().unlink()

    def _check_state_change(self, group):
        """Whoever may change the status of units does not need the right to edit them: returns self with sudo."""
        if not self.env.su and not self.env.user.has_group(group):
            raise AccessError(_('You are not allowed to change the status of units.'))
        return self.sudo()

    def _check_not_contracted(self):
        for unit in self:
            order = self.env['sale.order'].sudo().search([
                ('unit_id', '=', unit.id), ('state', 'in', HOLDING_STATES)], limit=1)
            if order:
                raise UserError(_('%(unit)s is kept by %(order)s. Cancel it first.', unit=unit.name, order=order.name))

    @api.constrains('discount_type', 'discount_amount', 'discount_percentage')
    def _check_unit_discount(self):
        for unit in self:
            if unit.discount_amount < 0 or not 0 <= unit.discount_percentage < 100:
                raise ValidationError(_('A discount cannot be negative, nor reach 100%.'))

    def action_block_product(self):
        self = self._check_state_change('real_estate.sales_group_change_state_product')
        self._check_not_contracted()
        self.state = 'blocked'
        self.env['product.history'].create({
            'product_id': self.id,
            'state': 'blocked',
            'confirm_date': fields.Datetime.now(),
        })

    def action_book_product(self):
        self = self._check_state_change('real_estate.sales_group_change_state_product')
        self.state = 'booked'
        self.env['product.history'].create({
            'product_id': self.id,
            'state': 'booked',
            'confirm_date': fields.Datetime.now(),
        })

    def action_recovery_product(self):
        self = self._check_state_change('real_estate.sales_group_back_to_sale')
        self._check_not_contracted()
        self.customer_id = False
        self.state = 'sale'
        self.hold_date = False
        self.booked_date = False
        if self.requset_id:
            self.requset_id.active = False
            self.requset_id = False
        if self.analytic_account_id:
            self.analytic_account_id.partner_id = False
        self.env['product.history'].create({
            'product_id': self.id,
            'state': 'recovery',
            'confirm_date': fields.Datetime.now(),
        })

    def action_replace_product(self):
        self = self._check_state_change('real_estate.sales_group_back_to_sale')
        self._check_not_contracted()
        self.customer_id = False
        self.state = 'sale'
        self.hold_date = False
        self.booked_date = False
        if self.requset_id:
            self.requset_id.active = False
            self.requset_id = False
        if self.analytic_account_id:
            self.analytic_account_id.partner_id = False
        self.env['product.history'].create({
            'product_id': self.id,
            'state': 'replace',
            'confirm_date': fields.Datetime.now(),
        })

    def action_sold_product(self):
        self = self._check_state_change('real_estate.sales_group_change_state_product')
        self.state = 'sold'
        self.env['product.history'].create({
            'product_id': self.id,
            'state': 'sold',
            'confirm_date': fields.Datetime.now(),
        })

    def action_deal_product(self):
        self = self._check_state_change('real_estate.sales_group_change_state_product')
        self.state = 'deal'
        self.env['product.history'].create({
            'product_id': self.id,
            'state': 'deal',
            'confirm_date': fields.Datetime.now(),
        })

    def action_contract_product(self):
        self = self._check_state_change('real_estate.sales_group_change_state_product')
        self.state = 'contract'
        self.env['product.history'].create({
            'product_id': self.id,
            'state': 'contract',
            'confirm_date': fields.Datetime.now(),
        })

    def action_back_to_sale_product(self):
        self = self._check_state_change('real_estate.sales_group_back_to_sale')
        self._check_not_contracted()
        self.customer_id = False
        self.state = 'sale'
        self.hold_date = False
        self.booked_date = False
        if self.requset_id:
            self.requset_id.active = False
            self.requset_id = False
        if self.analytic_account_id:
            self.analytic_account_id.partner_id = False
        self.env['product.history'].create({
            'product_id': self.id,
            'state': 'sale',
            'confirm_date': fields.Datetime.now(),
        })

    def _compute_is_unit_price(self):
        self.is_unit_price_update = False
        if self.env.user.has_group('real_estate.group_update_unit_price'):
            self.is_unit_price_update = True

    is_unit_price_update = fields.Boolean(compute='_compute_is_unit_price')
    privilege_ids = fields.One2many(comodel_name="unit.privilege", inverse_name="product_id", string="Privileges",
                                    required=False, )
    singularity_ids = fields.Many2many(comodel_name="privilege.privilege", string="Available privilege",
                                       compute="calc_singularity_ids", store=True)
    meter_price = fields.Float('Price/Meter(Area)')
    land_meter_price = fields.Float('Price/Meter(Land)')
    land_area = fields.Float('Land Area')
    extra_land = fields.Float('Extra Land')
    extra_land_price = fields.Float('Price/Meter(Extra Land)')

    total_percent = fields.Float('Total Price', compute="compute_total_percent", store=True)
    meter_cash_percent = fields.Float('Price Per Meter', compute="compute_meter_cash_percent", store=True)

    building_license_no = fields.Char('Building License No.')
    parking_code = fields.Char('Parking Code')
    unit_design_ref = fields.Char('Unit Design Ref.')
    product_areas = fields.Many2one('product.area', related="re_project_id.product_areas")
    product_building = fields.Many2one('product.building', tracking=True)
    product_project = fields.Many2one('account.analytic.account', 'Project Analytic Account', tracking=True,
                                      related='re_project_id.analytic_account_id', store=True)
    re_project_id = fields.Many2one('real.estate.project', tracking=True, string='Real Estate Project')
    unit_type_ids = fields.Many2many("unit.type", 'ut_rel', 'ut_id', 'pr_id', related='re_project_id.unit_type_ids',
                                     store=True, ondelete='cascade', string='Unit Types')

    building_code = fields.Many2one('project.building', string='Building Code')
    phase_no = fields.Many2one('project.phase', 'Phase No.')
    unit_classification = fields.Selection(selection=[('bank', 'Bank'),
                                                      ('rental', 'Rental'),
                                                      ('block', 'Block'),
                                                      ('timeshare', 'TimeShare'),
                                                      ('directors_board', 'Directors Board'), ], )
    payment_plan_ids = fields.Many2many('payment.plan', 'payplan_pro_rel', 'papid', 'prodid',
                                        string="Payment Plans",
                                        compute="compute_payment_plans",
                                        store=True, ondelete='cascade')
    apply_discount = fields.Boolean('Apply Discount')
    discount_type = fields.Selection([('amount', 'Amount'), ('percentage', 'Percentage')], default='amount',
                                     string='Discount')
    discount_amount = fields.Float('Amount')
    discount_percentage = fields.Float('Percentage')
    price_before_discount = fields.Float(
        'Price Before Discount', compute='_compute_price_before_discount', store=True)
    price_disc = fields.Float('Discount Amount', compute='get_disc_amount', store=True)

    @api.depends('total_Area', 'meter_price', 'total_attached_area', 'apply_discount', 'discount_type',
                 'discount_amount', 'discount_percentage')
    def get_disc_amount(self):
        for rec in self:
            base = rec.meter_price * rec.total_Area + rec.total_attached_area
            amount = 0
            if rec.apply_discount:
                amount = rec.discount_amount if rec.discount_type == 'amount' else base * rec.discount_percentage / 100
            rec.price_disc = amount

    @api.depends('phase_no', 'is_composite', 'composite_unit_ids')
    def compute_payment_plans(self):
        for rec in self:
            if rec.is_composite:
                rec.payment_plan_ids = rec.composite_unit_ids.mapped('payment_plan_id').ids
            else:
                rec.payment_plan_ids = rec.phase_no.payment_plan_ids.ids

    docs_ids = fields.Many2many('ir.attachment', 'product_attach_rel', 'product_id', 'attach_id',
                                string='Other Materials')
    map_url = fields.Char('Map URL')

    floor = fields.Many2one('building.floor', string='Floor #', tracking=True, )

    num_temp = fields.Char(string="Name tmp")
    name = fields.Char('Name', default='New', index=True, required=True)
    project_unit_cost = fields.Float('Unit Cost', help="This cost = cost of meter on project * unit area")
    move_ids = fields.Many2many('account.move', string='Moves')
    unit_costing = fields.Boolean('Unit Costing')
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)

    @api.depends('privilege_ids.privilege_id', 'privilege_ids')
    def calc_singularity_ids(self):
        for rec in self:
            rec.singularity_ids = rec.privilege_ids.mapped('privilege_id').ids

    @api.depends('privilege_ids', 'privilege_ids.percent')
    def compute_total_percent(self):
        for rec in self:
            rec.total_percent = sum(rec.privilege_ids.mapped('percent'))

    @api.depends('total_percent', 'meter_price')
    def compute_meter_cash_percent(self):
        for rec in self:
            rec.meter_cash_percent = rec.meter_price + (rec.total_percent / 100 * rec.meter_price)

    @api.depends('total_Area', 'meter_price', 'total_attached_area', 'car_spot_price', 'is_residential',
                 'is_composite', 'list_price')
    def _compute_price_before_discount(self):
        for rec in self:
            if rec.is_residential and not rec.is_composite:
                rec.price_before_discount = rec.meter_price * rec.total_Area + rec.total_attached_area + rec.car_spot_price
            else:
                rec.price_before_discount = rec.list_price

    def onchange_listprice(self):
        """Kept for the price update wizards."""
        self.compute_list_price()

    def get_updated_listprice(self):
        for rec in self:
            if not rec.is_composite:
                base_price = (rec.meter_price * rec.total_Area) + rec.total_attached_area
                total_price = base_price + rec.car_spot_price
                if rec.apply_discount:
                    if rec.discount_type == 'amount':
                        base_price_after_disc = base_price - rec.discount_amount
                    else:
                        base_price_after_disc = base_price - (rec.discount_percentage / 100 * base_price)

                    return base_price_after_disc + rec.car_spot_price

                else:
                    return total_price

    @api.constrains('privilege_ids')
    def _check_percent(self):
        for x in self:
            for rec in x.privilege_ids:
                if rec.percent < 0.0:
                    raise exceptions.ValidationError('Percent Must Be >= 0')

                elif rec.percent >= 100:
                    raise exceptions.ValidationError('Percent Must Be < 100')
            if sum(x.mapped('total_percent')) > 100:
                raise exceptions.ValidationError('Total Percent Must Be <= 100')
            priv_list = [rec.privilege_id.prev_id.name for rec in x.privilege_ids]
            priv_list = list(set(priv_list))
            if len(x.privilege_ids) > len(priv_list):
                raise exceptions.ValidationError("Singularities can't be repeated")

    def check_val_of_product_utility_ids(self):
        if not self.product_utility_ids and self.is_residential:
            pass

    @api.constrains('product_utility_ids')
    def _check_product_utility_ids(self):
        for rec in self:
            if not rec.product_utility_ids:
                pass
            util_list = [x.name.name for x in rec.product_utility_ids]
            util_list = list(set(util_list))
            if len(rec.product_utility_ids) > len(util_list):
                raise exceptions.ValidationError("Utilities can't be repeated")

    def action_receive_unit(self):
        self.unit_deleivery = True

    def create_accounting_entry(self):
        xx = self.env.context.get('active_domain')
        if not xx:
            raise exceptions.ValidationError('You Can deliver unit only from project form ')
        for rec in self.filtered(lambda x: not x.move_ids):
            moves = self.env['account.move']
            moves |= rec.create_reconcile_move()
            moves |= rec.create_cost_move()
            moves |= rec.create_inventory_move()
            rec.move_ids = moves
            rec.unit_deleivery = True

    def create_reconcile_move(self):
        journal_id = self.re_project_id.journal_id
        credit_account_id = self.re_project_id.credit_account_id
        # the account the installments were invoiced on
        income_account_id = self._get_product_accounts()['income'].id
        if not income_account_id:
            raise exceptions.ValidationError("You Must Define Income Account on  Category Unit")

        self.check_accounting_info(journal_id, credit_account_id, income_account_id)
        sale_obj = self.env['sale.order'].search([('unit_id', '=', self.id), ('state', '=', 'sale')])
        sale_obj = sale_obj.sorted(lambda key: key.create_date)
        sale_obj = sale_obj[0] if sale_obj else sale_obj
        invoices = self.env['account.move'].sudo().search([
            ('partner_id', '=', sale_obj.partner_id.id),
            ('move_type', '=', 'out_invoice'),
            ('sale_order', '=', sale_obj.id),
            ('state', '!=', 'cancel'),
            # booked on their own accounts, not on the income account of the unit
            ('utility_invoice', '=', False),
            ('pay_type', 'not in', ('penalties', 'waiver')),
        ])
        ref = 'Reconciled Entry on Unit {}'.format(self.name)
        total_invoices = sum(invoices.mapped('amount_total'))
        if total_invoices:
            move_vals = self.prepare_reconceil_move_vals(ref, sale_obj.partner_id.id, int(credit_account_id),
                                                         income_account_id, int(journal_id), total_invoices)
            move = self.env['account.move'].create(move_vals)
            move.action_post()

            return move
        else:
            return self.env['account.move']

    def create_inventory_move(self):
        journal_id = self.re_project_id.cost_journal_id.id
        credit_account_id = self.re_project_id.cost_debit_account_id.id
        debit_account_id = self.re_project_id.property_stock_valuation_account_id
        if not journal_id:
            raise exceptions.ValidationError('Please Set Stock Journal On Unit Category !')
        if not debit_account_id:
            raise exceptions.ValidationError('Please Set Income Account On Unit Category !')

        self.check_accounting_info(journal_id, credit_account_id, debit_account_id)

        ref = 'Inventory Entry on Unit {}'.format(self.name)

        if self.project_unit_cost:
            move_vals = self.prepare_reconceil_move_vals(ref, self.customer_id.id, int(credit_account_id),
                                                         int(debit_account_id), int(journal_id), self.project_unit_cost)
            _logger.info("move_vals:{}".format(move_vals))
            for value in move_vals.get('line_ids'):
                value[2].update({'analytic_distribution': self._distribution(self.product_project)})
            move = self.env['account.move'].create(move_vals)
            move.action_post()
            return move
        else:
            return self.env['account.move']

    mv = fields.Many2many('account.move', 'account_mv_rel', 'd_id', 'g_id')

    def create_cost_move(self):
        if self.re_project_id:
            journal_id = self.re_project_id.cost_journal_id
            debit_account_id = self.re_project_id.cost_credit_account_id
            credit_account_id = self.re_project_id.property_stock_valuation_account_id

            self.check_accounting_info(journal_id, credit_account_id, debit_account_id)

            aml_objs = self.env['account.move.line'].search([
                ('move_id.is_unit_cost', '=', False),
                ('move_id.state', '=', 'posted'),
                ('move_id.is_cost_entry', '=', False),
                ('analytic_distribution', 'in', self.product_project.ids),
                ('account_id.is_costing', '=', True),
            ])
            moves = aml_objs.mapped('move_id')
            # only the costing lines, for the share of this project: the rest of the bill is not a cost of the units
            project_key = str(self.product_project.id)
            total_cost = sum(
                line.balance * sum(
                    percentage for accounts, percentage in (line.analytic_distribution or {}).items()
                    if project_key in accounts.split(',')) / 100
                for line in aml_objs)
            total_area = self.re_project_id.total_meter
            if not total_area:
                raise exceptions.ValidationError(
                    'Total Area Of project Units Must Be >0 Or there is no units has Unit costing')
            meter_cost = total_cost / total_area
            self.mv = moves
            _logger.info('moves {}'.format(moves))
            _logger.info('Total Area {}'.format(total_area))
            _logger.info('meter Cost{}'.format(meter_cost))
            _logger.info('total cost {}'.format(total_cost))
            ref = 'Cost Of Unit {} on Project {}'.format(self.name, self.re_project_id.name)
            self.project_unit_cost = meter_cost * (self.total_Area + self.land_area + self.extra_land)
            vl = meter_cost * (self.total_Area + self.land_area + self.extra_land)
            move_vals = self.prepare_reconceil_move_vals(ref, self.customer_id.id, int(credit_account_id),
                                                         int(debit_account_id), int(journal_id), vl, check1=True)
            if vl:

                move = self.env['account.move'].create(move_vals)

                move.action_post()
                return move
            else:
                return self.env['account.move']
        else:
            return self.env['account.move']

    def _distribution(self, account):
        return {str(account.id): 100} if account else False

    def prepare_reconceil_move_vals(self, ref, partner, credit_account, debit_account, journal, amount, check1=False):
        move = {
            'date': fields.Date.context_today(self),
            'move_type': 'entry',
            'ref': ref,
            'is_unit_cost': True if check1 else False,
            'is_cost_entry': True,
            'journal_id': journal,
            'company_id': self.env.user.company_id.id,
            'line_ids': [
                (0, 0, {
                    'account_id': debit_account,
                    'partner_id': partner,
                    'analytic_distribution': self._distribution(self.analytic_account_id if check1 else False),
                    'debit': amount,
                    'credit': 0}),
                (0, 0, {
                    'account_id': credit_account,
                    'partner_id': partner,
                    'debit': 0,
                    'analytic_distribution': self._distribution(self.product_project if check1 else False),

                    'credit': amount})]
        }
        return move

    def check_accounting_info(self, journal_id, credit_account_id, debit_account_id=False):
        lost = ''
        if not journal_id:
            lost += 'Journal'
        if not credit_account_id:
            lost += ',Credit Account'
        if not debit_account_id:
            lost += ',Debit Account'
        if lost:
            raise exceptions.ValidationError(
                "You Must Define {} in Project or Check Stock Valuation Account on Unit Category".format(lost))

    def action_view_entry(self):
        return {
            'type': 'ir.actions.act_window',
            'name': 'Journal Entries',
            'view_mode': 'list,form',
            'res_model': 'account.move',
            'target': 'current',
            'domain': [('id', 'in', self.move_ids.ids)]
        }

    def convert_to_available(self):

        for rec in self.filtered(lambda x: x.state in ['blocked', 'under_review']):
            rec.state = 'sale'

    attached_area_frist = fields.Char('Attached Area', compute='compute_attached_area_frist', store=True)
    attached_area_frist_price = fields.Float('Attached area price', compute='compute_attached_area_frist', store=True)

    @api.depends('attached_area_ids')
    def compute_attached_area_frist(self):
        for rec in self:
            attach = 0
            price = 0
            if rec.attached_area_ids:
                for record in rec.attached_area_ids:
                    attach = record.area
                    price = record.price
            rec.attached_area_frist = attach
            rec.attached_area_frist_price = price
