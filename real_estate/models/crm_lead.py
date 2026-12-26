from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

EOI_GROUPS = ('account.group_account_invoice', 'real_estate_security.group_manager')


class ResCompany(models.Model):
    _inherit = 'res.company'

    crm_last_limited_time = fields.Float(string='Limited Time')
    crm_stage_ids = fields.Many2one('crm.stage','Crm Stage')

class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    crm_last_limited_time = fields.Float(related='company_id.crm_last_limited_time',readonly=False,string='Limited Time')
    crm_stage_ids = fields.Many2one(related='company_id.crm_stage_ids',string='Crm Stage',readonly=False)

class Source(models.Model):
    _inherit = "utm.source"

    @api.constrains('name')
    def _check_uniques_source(self):
        for rec in self:
            if rec.name:
                res = self.search([('name', '=', rec.name), ('id', '!=', rec.id)])
                if res:
                    raise ValidationError('Source Name is unique!')
    exception = fields.Boolean(help='Any opportunity has this source will be ignored when unassgin opportunities that donnot have activity')

class CrmLeadInherited(models.Model):
    _inherit = "crm.lead"

    source_id = fields.Many2one(tracking=True)
    # Odoo 19 dropped crm.lead.mobile
    mobile = fields.Char('Mobile')
    project_id = fields.Many2one('real.estate.project', string="Project")
    unit_id = fields.Many2one('product.template', string="Unit",
                              domain="[('is_residential', '=', True), ('state', '=', 'sale')]")
    local_overseas = fields.Selection([("local", "Local"), ("overseas", "Overseas")], string="Local/Overseas")
    source = fields.Selection([
        ("direct", "Direct"),
        ("indirect", "Indirect"),
        ("personal", "Personal"),
        ("ambassador", "Ambassador"),
        ("referral", "Referral"),
    ], string="Source Type")
    convert_opp_reason = fields.Char(string="Convert Opp Reason")
    is_international_number = fields.Boolean("International Number", required=False)
    broker_id = fields.Many2one('res.partner',string="Broker",)
    broker_manager_id = fields.Many2one('res.partner',string="Broker manager")
    broker_sales_id = fields.Many2one('res.partner',string="Broker Sales")
    team_member_ids = fields.Many2many(related="team_id.member_ids")

    converted_to_opp = fields.Boolean()
    company_id = fields.Many2one('res.company', string='Company', required=False, default=lambda self: self.env.company)

    CloseDateState = fields.Boolean(compute="leadCloseDateState")
    change_user_id = fields.Boolean(store=True)
    is_booked_unit = fields.Boolean(compute="get_booked_unit")
    partner_international_id = fields.Char(string='International number')
    partner_national_id = fields.Char(string='National id/passport')
    eoi_id = fields.Many2one(comodel_name="arch.eoi.request", string="EOI")

    def create_eoi_request(self):
        self.ensure_one()
        return {
            'name': _('EOI'),
            'type': 'ir.actions.act_window',
            'view_mode': 'form',
            'res_model': 'arch.eoi.request',
            'views': [(self.env.ref('real_estate.view_arch_eoi_request_form_wiz').id, 'form')],
            'target': 'new',
            'context': {
                'default_partner_id': self.partner_id.id,
                'default_project_id': self.project_id.id,
                'default_lead_id': self.id,
            }
        }

    @api.constrains('partner_international_id')
    def check_partner_international_id_exist(self):
        unq_list = []
        res = self.env['crm.lead'].search([('id', 'not in', self.ids), ('partner_international_id', '!=', False)])
        for rec in res:
            if rec.partner_international_id:
                partner_international_id = rec.partner_international_id.replace(" ", "")
                if partner_international_id.startswith('+2'):
                    partner_international_id = partner_international_id[2:]
                    unq_list.append(partner_international_id)
                else:
                    unq_list.append(rec.partner_international_id)

        for record in self:
            if record.partner_international_id:

                value = record.partner_international_id.replace(" ", "")
                if value.startswith('+2'):
                    value = value[2:]
                if value not in unq_list:
                    pass
                else:
                    raise ValidationError("International number already exist")
    @api.constrains('partner_international_id')
    def check_partner_international_id_size(self):
        for rec in self:
            if rec.partner_international_id:
                partner_international_id = str(rec.partner_international_id).replace(" ", "")
                if partner_international_id.startswith('+2'):
                    partner_international_id = partner_international_id[2:]
                if len(partner_international_id) < 13:
                    raise ValidationError("International number  should  more than 13 digit")
                else:
                    pass
    def _prepare_customer_values(self, partner_name, is_company=False, parent_id=False):
        """ Extract data from lead to create a partner.

        :param name : furtur name of the partner
        :param is_company : True if the partner is a company
        :param parent_id : id of the parent partner (False if no parent)

        :return: dictionary of values to give at res_partner.create()
        """
        res = super()._prepare_customer_values(partner_name, is_company, parent_id)
        res.update({
            'mobile': self.mobile,
            'partner_international_id': self.partner_international_id,
            'partner_national_id': self.partner_national_id,
        })
        return res

    def notify_sales_persons(self):

        self.activity_schedule(act_type_xmlid='crm.call_for_demo', user_id=self.env.uid, date_deadline=fields.Date.today())

    def get_booked_unit(self):
        for rec in self:
            if rec.unit_id.state == 'booked':
                rec.is_booked_unit = True
            else:
                rec.is_booked_unit = False
    def leadCloseDateState(self):
        for rec in self:
            rec.CloseDateState = False

    def write(self, vals):
        if 'active' in vals and not self.env.context.get('default_type') and not self.env.context.get('active_model'):
            if not self.env.su and not self.env.user.has_group('sales_team.group_sale_manager'):
                raise ValidationError('You are not allowed to archive,Only sales manager and crm admin can do')
        return super().write(vals)
    def action_create_sale_order_inherited(self):
        self.ensure_one()
        return {
            'name': ('Offer Plan'),
            'view_mode': 'form',
            'res_model': 'sale.order',
            'type': 'ir.actions.act_window',
            'context': {
                'default_partner_id': self.partner_id.id,
                'default_team_id': self.team_id.id,
                'default_campaign_id': self.campaign_id.id,
                'default_medium_id': self.medium_id.id,
                'default_source_id': self.source_id.id,
                'default_opportunity_id': self.id,
                'default_broker_id': self.broker_id.id,
                'default_broker_manager_id': self.broker_manager_id.id,
                'default_broker_sales_id': self.broker_sales_id.id,
                'default_local_overseas': self.local_overseas,
                'default_source': self.source,
                'default_state': 'draft',
            },
            'target': 'current',
        }


class EOIRequest(models.Model):
    _name = 'arch.eoi.request'
    _description = 'Arch Eoi Request'
    _inherit = ['mail.thread', 'mail.activity.mixin', 'portal.mixin']

    name = fields.Char(string='Name', default='New', readonly=True,  store=True)
    project_id = fields.Many2one(comodel_name='real.estate.project', string='Project', required=True)
    partner_id = fields.Many2one(comodel_name='res.partner', string='Partner', required=True)
    currency_id = fields.Many2one(comodel_name="res.currency", string="Currency",
                                  default=lambda self: self.env.user.company_id.currency_id)
    amount = fields.Monetary(string='Amount', currency_field='currency_id', required=True)
    eoi_amount = fields.Monetary(related="project_id.eoi_amount")
    lead_id = fields.Many2one(comodel_name="crm.lead")
    mobile = fields.Char(related="partner_id.mobile")
    phone = fields.Char(related="partner_id.phone")
    team_id = fields.Many2one(related="lead_id.team_id")
    user_id = fields.Many2one(related="lead_id.user_id")
    journal_id = fields.Many2one(
        'account.journal', string='Journal', required=True, domain="[('type', 'in', ('bank', 'cash'))]",
        default=lambda self: self.env['sale.order']._get_reservation_journal())
    state = fields.Selection(selection=[('draft', 'Draft'), ('validate', 'Validated')], default='draft')
    payment_id = fields.Many2one(comodel_name="account.payment", ondelete='cascade', string='Payment')

    payment_state = fields.Selection(related='payment_id.state', string='Payment Status')
    journey = fields.Json(compute='_compute_journey', compute_sudo=True)

    @api.depends('state', 'payment_id.state')
    def _compute_journey(self):
        for request in self:
            paid = request.payment_id.state in ('in_process', 'paid')
            order = self.env['sale.order'].search(
                [('eoi_id', '=', request._origin.id), ('state', '!=', 'cancel')], limit=1) if request._origin else False
            current, hint = (0, _('Accounting validates the request: it creates the payment.'))
            if request.state == 'validate':
                current, hint = (1, _('Waiting for accounting to post the payment.'))
                if order:
                    current, hint = (3, _('Used on the offer %s.', order.name))
                elif paid:
                    current, hint = (2, _('Paid. Choose the unit and reserve it from the lead.'))
            steps = [('request', _('Request'), ''),
                     ('payment', _('Payment'), request.payment_id.name or ''),
                     ('unit', _('Unit Reservation'), order.name if order else '')]
            request.journey = {'hint': hint, 'stopped': False, 'steps': [{
                'key': key, 'label': label, 'note': note,
                'state': 'done' if index < current else 'current' if index == current else 'todo',
            } for index, (key, label, note) in enumerate(steps)]}

    @api.onchange('project_id')
    def _onchange_project_amount(self):
        if self.project_id.eoi_amount and self.amount < self.project_id.eoi_amount:
            self.amount = self.project_id.eoi_amount

    @api.constrains('amount')
    def constraint_amount(self):
        for rec in self:
            if rec.amount < rec.eoi_amount:
                raise ValidationError(_('Amount Must greater/equal EOI Amount '))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals['name'] = self.env['ir.sequence'].next_by_code('arch.eoi.request.seq')
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and {'state', 'payment_id'} & set(vals) and not any(
                self.env.user.has_group(group) for group in EOI_GROUPS):
            raise AccessError(_('Only accounting can validate an EOI: it creates its payment.'))
        return super().write(vals)

    def action_validate(self):
        self.ensure_one()
        if not self.env.su and not any(self.env.user.has_group(group) for group in EOI_GROUPS):
            raise AccessError(_('Only accounting can validate an EOI: it creates its payment.'))
        # the second of two clicks waits here, then finds the EOI validated
        self.env.cr.execute("SELECT id FROM arch_eoi_request WHERE id = %s FOR UPDATE", (self.id,))
        self.invalidate_recordset(['state', 'payment_id'])
        if self.state != 'draft' or self.payment_id:
            raise UserError(_('This EOI was already validated.'))
        invoice_vals = {
            'partner_id': self.partner_id.id,
            'payment_type': 'inbound',
            'partner_type': 'customer',
            'amount': self.amount,
            'pay_type': 'eoi',
            'journal_id': self.journal_id.id,
            'other_destination_account_id': self.project_id.eoi_account_id.id,
        }
        self.payment_id = self.env['account.payment'].sudo().create(invoice_vals).id
        self.write({'state': 'validate'})
        self.lead_id.sudo().write({'eoi_id': self.id})

    def action_open_invoice(self):
        return {
            'name': _('EOI Invoice'),
            'type': 'ir.actions.act_window',
            'view_mode': 'list,form,search',
            'res_model': 'account.payment',
            'domain': [('id', '=', self.payment_id.id)],
        }

class SaleOrder(models.Model):
    _inherit = 'sale.order'

    eoi_id = fields.Many2one(comodel_name="arch.eoi.request", string="EOI",)
    partner_eoi_id = fields.Many2many(comodel_name="arch.eoi.request",
                                      compute="check_have_eoi",string="Partner EOIs")
    have_eoi = fields.Boolean(compute="check_have_eoi")

    @api.depends('unit_id', 'unit_id.re_project_id', 'partner_id')
    def check_have_eoi(self):
        for rec in self:
            rec.partner_eoi_id = self.env['arch.eoi.request'].search([('project_id', '=', rec.unit_id.re_project_id.id),
                                                                      ('partner_id', '=', rec.partner_id.id)]).ids
            if rec.partner_eoi_id:
                rec.have_eoi = True
            else:
                rec.have_eoi = False