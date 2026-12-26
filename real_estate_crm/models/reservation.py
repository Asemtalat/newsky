from odoo import _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.real_estate.models.states import HOLDING_STATES

SUGGESTED_UNITS = 8


class CrmLead(models.Model):
    _inherit = 'crm.lead'

    suggested_unit_ids = fields.Many2many(
        'product.template', string='Suggested Units', compute='_compute_suggested_units')
    suggested_count = fields.Integer(compute='_compute_suggested_units')
    suggested_exact = fields.Boolean(
        compute='_compute_suggested_units', help="Off when no unit fits the whole request: the closest ones are shown.")
    reservation_order_id = fields.Many2one('sale.order', string='Reservation', compute='_compute_reservation')
    reservation_state = fields.Selection(
        selection=lambda self: self.env['sale.order']._fields['state']._description_selection(self.env),
        string='Reservation Status', compute='_compute_reservation')
    reservation_journey = fields.Json(compute='_compute_reservation')

    @api.depends('project_id', 'optional_project_id', 'unit_type_ids', 'singularity_ids', 'price_min', 'price_max',
                 'area_min', 'area_max', 'floor_min', 'floor_max', 'room_min', 'room_max')
    def _compute_suggested_units(self):
        for lead in self:
            units = lead._search_matching_units()._without_reservation_request()
            lead.suggested_exact = bool(units)
            lead.suggested_count = len(units)
            if not units:
                units = lead._search_closest_units()
            lead.suggested_unit_ids = units.sorted(lambda unit: (unit.list_price, unit.id))[:SUGGESTED_UNITS]

    def _search_closest_units(self):
        """Nothing fits the whole request: the units of the wanted projects whose price is the nearest."""
        self.ensure_one()
        domain = [('is_residential', '=', True), ('state', '=', 'sale')]
        projects = self.project_id + self.optional_project_id
        if projects:
            domain.append(('re_project_id', 'in', projects.ids))
        wanted = self.price_max or self.price_min
        units = self.env['product.template'].search(domain, order='list_price, id')._without_reservation_request()
        if wanted:
            units = units.sorted(lambda unit: abs(unit.list_price - wanted))
        return units[:SUGGESTED_UNITS]

    @api.depends('unit_id', 'order_ids.state', 'order_ids.unit_id', 'order_ids.hold_amount')
    def _compute_reservation(self):
        for lead in self:
            orders = lead.order_ids.filtered(lambda order: order.unit_id and order.state != 'cancel')
            # the offer that keeps a unit comes before a newer draft
            order = (orders.filtered(lambda o: o.state in HOLDING_STATES)
                     or orders.filtered(lambda o: o.state in ('request_reserve', 'sales_reserve_approve'))
                     or orders.sorted('id', reverse=True))[:1]
            lead.reservation_order_id = order
            lead.reservation_state = order.state
            lead.reservation_journey = order._reservation_journey(unit=order.unit_id or lead.unit_id)

    def _check_can_reserve(self):
        self.ensure_one()
        if self.reservation_order_id and self.reservation_state not in ('draft', 'sent'):
            raise UserError(_('%s already reserves a unit for this customer.', self.reservation_order_id.name))

    def action_reserve_unit(self):
        self._check_can_reserve()
        return {
            'type': 'ir.actions.act_window', 'name': _('Reserve a Unit'), 'res_model': 'lead.reserve.wizard',
            'view_mode': 'form', 'target': 'new',
            'context': {'default_lead_id': self.id, 'default_unit_id': self.unit_id.id},
        }

    def action_open_reservation(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Reservation'), 'res_model': 'sale.order', 'view_mode': 'form',
            'views': [(self.env.ref('real_estate.sale_order_view_tree_inherit_crm').id, 'form')],
            'res_id': self.reservation_order_id.id,
        }


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    def _without_reservation_request(self):
        """A unit another customer already asked for stays for sale until the approvals: do not suggest it."""
        # sudo: a salesman does not see the offers of the others
        asked = self.env['sale.order'].sudo().search([
            ('unit_id', 'in', self.ids), ('state', 'in', ('request_reserve', 'sales_reserve_approve'))]).unit_id
        return self - self.browse(asked.ids)

    def _get_lead_in_context(self):
        lead = self.env['crm.lead'].browse(self.env.context.get('suggest_lead_id')).exists()
        if not lead:
            raise UserError(_('Save the lead first.'))
        lead._check_can_reserve()
        return lead

    def action_lead_choose(self):
        """From the suggested units of a lead: this is the one the customer wants."""
        self.ensure_one()
        self._get_lead_in_context().unit_id = self

    def action_lead_reserve(self):
        lead = self._get_lead_in_context()
        lead.unit_id = self
        return lead.action_reserve_unit()
