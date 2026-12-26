"""What the forms show at a glance: the inventory of a project, the path of a unit, the summary of a customer.

Everything here is computed on the fly and read by the widgets of static/src/overview. Nothing is stored.
"""
from odoo import _, api, fields, models
from odoo.fields import Domain

from .states import HOLDING_STATES

# group of the inventory: statuses of the unit
INVENTORY_GROUPS = {
    'sale': ('sale',),
    'hold': ('hold', 'pending'),
    'booked': ('booked',),
    'contract': ('contract', 'deal'),
    'sold': ('sold',),
    'other': ('blocked', 'under_review'),
}


class InventoryMixin(models.AbstractModel):
    _name = 'real.estate.inventory.mixin'
    _description = 'Units of a Project, a Phase, a Building or a Floor'
    _inventory_field = None  # field of the unit that points to this record

    inventory = fields.Json(compute='_compute_inventory')
    unit_total = fields.Integer('Units', compute='_compute_inventory')

    def _compute_inventory(self):
        field = self._inventory_field
        groups = self.env['product.template']._get_inventories(Domain(field, 'in', self._origin.ids), field)
        empty = self.env['product.template']._get_inventory(Domain.FALSE)
        for record in self:
            record.inventory = groups.get(record._origin.id, empty)
            record.unit_total = record.inventory['total']

    def action_view_inventory(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Units'), 'res_model': 'product.template',
            'view_mode': 'list,form',
            'views': [(self.env.ref('real_estate.product_template_tree_view_inherit').id, 'list'), (False, 'form')],
            'domain': [(self._inventory_field, '=', self.id), ('is_residential', '=', True)],
        }


class RealEstateProject(models.Model):
    _name = 'real.estate.project'
    _inherit = ['real.estate.project', 'real.estate.inventory.mixin']
    _inventory_field = 're_project_id'

    phase_ids = fields.One2many('project.phase', 'project_id', string='Phases')
    building_ids = fields.One2many('project.building', 'project_id', string='Buildings')


class ProjectPhase(models.Model):
    _name = 'project.phase'
    _inherit = ['project.phase', 'real.estate.inventory.mixin']
    _inventory_field = 'phase_no'

    building_ids = fields.One2many('project.building', 'phase_id', string='Buildings')


class ProjectBuilding(models.Model):
    _name = 'project.building'
    _inherit = ['project.building', 'real.estate.inventory.mixin']
    _inventory_field = 'building_code'

    floor_ids = fields.One2many('building.floor', 'building_id', string='Floors')


class BuildingFloor(models.Model):
    _name = 'building.floor'
    _inherit = ['building.floor', 'real.estate.inventory.mixin']
    _inventory_field = 'floor'

    unit_ids = fields.One2many('product.template', 'floor', string='Units')

    @api.onchange('building_id')
    def _onchange_building_id(self):
        # a building belongs to one project: no need to choose it twice
        if self.building_id:
            self.project_id = self.building_id.project_id

    @api.onchange('project_id')
    def _onchange_project_id(self):
        if self.building_id and self.building_id.project_id != self.project_id:
            self.building_id = False


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def _reservation_journey(self, unit=None):
        """Path from the chosen unit to the contract. ``self`` is the offer, or empty before there is one."""
        steps = [
            ('unit', _('Unit')), ('request', _('Reservation Request')), ('approve', _('Approvals')),
            ('payment', _('Reservation Payment')), ('down', _('Down Payment')), ('contract', _('Contract')),
        ]
        order = self[:1].sudo()
        unit = unit or order.unit_id
        current, hint = {
            'draft': (1, _('Request the reservation of the unit.')),
            'sent': (1, _('Request the reservation of the unit.')),
            'request_reserve': (2, _('Waiting for the approval of the sales director.')),
            'sales_reserve_approve': (2, _('Waiting for the approval of sales operations.')),
            'pending': (3, _('Waiting for accounting to post the reservation payment.')),
            'reservation': (4, _('The unit is reserved. Next: the down payment.')),
            'down_payment': (5, _('Waiting for the confirmation of the contract.')),
            'sale': (6, _('The contract is confirmed.')),
        }.get(order.state, (1, _('Request the reservation of the unit.')) if unit else (
            0, _('Choose a unit among the suggested ones.')))
        stopped = order.state in ('cancel_request', 'sales_director_cancel', 'accounting_approve', 'cfo_cancel')
        if stopped:
            current, hint = 5, _('A cancellation of this contract is under review.')
        notes = {}
        if unit:
            notes['unit'] = unit.name
        if order:
            notes['request'] = order.name
        if order.request_reserve or order.reservation_date:
            notes['payment'] = (order.hold_currency_id or order.currency_id).format(order.hold_amount)
        return {
            'hint': hint, 'stopped': stopped,
            'steps': [{
                'key': key, 'label': label, 'note': notes.get(key, ''),
                'state': 'done' if index < current else 'current' if index == current else 'todo',
            } for index, (key, label) in enumerate(steps)],
        }

    def _get_reservation_journal(self):
        """The journal ticked for the reservations, else the first bank / cash one.

        The payment is a draft: accounting checks its journal before posting it.
        """
        domain = [('type', 'in', ('bank', 'cash')), ('company_id', '=', (self.company_id or self.env.company).id)]
        journals = self.env['account.journal'].sudo().search(domain)
        return (journals.filtered('is_blank') or journals)[:1].sudo(False)


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    unit_order_ids = fields.One2many('sale.order', 'unit_id', string='Offers & Contracts')
    hold_request_ids = fields.One2many('product.request', 'product_id', string='Hold Requests')
    def _get_inventories(self, domain, field=None):
        """Units of the domain by status, for each value of ``field`` (one inventory, under None, without it)."""
        labels = {
            'sale': _('For Sale'), 'hold': _('On Hold'), 'booked': _('Reserved'),
            'contract': _('Contract'), 'sold': _('Sold'), 'other': _('Closed'),
        }
        domain = Domain([('is_residential', '=', True), ('is_composite', '=', False)]) & domain
        rows = {}
        for *key, state, number, meters, price in self._read_group(
                domain, [field, 'state'] if field else ['state'], ['__count', 'total_Area:sum', 'list_price:sum']):
            rows.setdefault(key[0].id if key else None, []).append((state, number, meters, price))
        result = {}
        for key, lines in rows.items():
            scope = domain & Domain(field, '=', key) if field else domain
            segments = [{
                'key': group, 'label': labels[group], 'count': sum(line[1] for line in lines if line[0] in states),
                'domain': list(scope & Domain('state', 'in', states)),
            } for group, states in INVENTORY_GROUPS.items()]
            result[key] = {
                'total': sum(line[1] for line in lines), 'area': sum(line[2] for line in lines),
                'value': sum(line[3] for line in lines), 'currency_id': self.env.company.currency_id.id,
                'segments': [segment for segment in segments if segment['count']],
            }
        return result

    def _get_inventory(self, domain):
        return self._get_inventories(domain).get(None) or {
            'total': 0, 'area': 0, 'value': 0, 'currency_id': self.env.company.currency_id.id, 'segments': []}

    current_order_id = fields.Many2one(
        'sale.order', string='Current Contract', compute='_compute_current_order', compute_sudo=True)
    unit_journey = fields.Json(compute='_compute_current_order', compute_sudo=True)

    @api.depends('state', 'unit_order_ids.state')
    def _compute_current_order(self):
        for unit in self:
            orders = unit.unit_order_ids if unit.is_residential else self.env['sale.order']
            unit.current_order_id = orders.filtered(lambda order: order.state in HOLDING_STATES)[:1]
            running = unit.current_order_id or orders.filtered(
                lambda order: order.state in ('request_reserve', 'sales_reserve_approve'))[:1]
            unit.unit_journey = running._reservation_journey() if running else False


class ResPartner(models.Model):
    _inherit = 'res.partner'

    contract_ids = fields.One2many(
        'sale.order', 'partner_id', string='Offers & Contracts', domain=[('unit_id', '!=', False)])
    customer_tiles = fields.Json(compute='_compute_customer_tiles')

    def _compute_customer_tiles(self):
        """Units, contracts and installments of the customer, for whoever may read the contracts."""
        self.customer_tiles = False
        Order, Move = self.env['sale.order'], self.env['account.move']
        if not Order.has_access('read'):
            return
        today = fields.Date.context_today(self)
        for partner in self._origin:
            orders = Order.search([
                ('partner_id', '=', partner.id), ('unit_id', '!=', False), ('state', 'in', HOLDING_STATES)])
            if not orders:
                continue
            currency = orders[0].currency_id
            tiles = [
                {'key': 'units', 'label': _('Units'), 'value': len(orders.unit_id), 'tone': 'blue', 'icon': 'home'},
                {'key': 'value', 'label': _('Value of the Contracts'), 'value': sum(orders.mapped('amount_total')),
                 'money': True, 'tone': 'violet', 'icon': 'file-text-o'},
            ]
            if Move.has_access('read'):
                moves = Move.search([
                    ('sale_order', 'in', orders.ids), ('move_type', '=', 'out_invoice'), ('state', '=', 'posted')])
                # reservation payments posted and not matched with an installment yet
                payments = self.env['account.payment'].search([
                    '|', ('offer_id', 'in', orders.ids), ('so_id', 'in', orders.ids), ('state', 'in', ('in_process', 'paid'))])
                advance = -sum(payments.move_id.line_ids.filtered(
                    lambda line: line.account_type == 'asset_receivable').mapped('amount_residual'))
                late = moves.filtered(lambda move: move.invoice_date_due and move.invoice_date_due < today)
                due = sum(moves.mapped('amount_residual'))
                tiles += [
                    {'key': 'paid', 'label': _('Paid'), 'value': sum(moves.mapped('amount_total')) - due + advance,
                     'money': True, 'tone': 'green', 'icon': 'check'},
                    {'key': 'late', 'label': _('Overdue'), 'value': sum(late.mapped('amount_residual')),
                     'money': True, 'tone': 'red', 'icon': 'clock-o'},
                ]
            for tile in tiles:
                tile['currency_id'] = currency.id
            self.browse(partner.id).customer_tiles = tiles
