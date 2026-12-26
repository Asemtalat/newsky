from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.fields import Domain


class BrokerOpening(models.Model):
    """Units the company opens to its brokers. A unit no opening covers does not exist for them."""
    _name = 'broker.opening'
    _description = 'Units Open to Brokers'
    _inherit = ['mail.thread']
    _order = 'id desc'

    name = fields.Char(required=True, tracking=True)
    active = fields.Boolean(default=True, tracking=True)
    project_id = fields.Many2one('real.estate.project', required=True, tracking=True, index=True)
    scope = fields.Selection([
        ('project', 'Whole Project'),
        ('phase', 'Zones'),
        ('building', 'Buildings'),
        ('unit', 'Selected Units'),
    ], string='Open', required=True, default='project', tracking=True)
    phase_ids = fields.Many2many('project.phase', string='Zones', domain="[('project_id', '=', project_id)]")
    building_ids = fields.Many2many('project.building', string='Buildings', domain="[('project_id', '=', project_id)]")
    unit_ids = fields.Many2many(
        'product.template', string='Units', domain="[('is_residential', '=', True), ('re_project_id', '=', project_id)]")
    broker_ids = fields.Many2many(
        'res.partner', string='Brokers', domain="[('broker', '=', True)]",
        help="Leave it empty to open the units to every broker who has access to the portal.")
    date_from = fields.Date('From', required=True, default=fields.Date.context_today)
    date_to = fields.Date('Until', help="Leave it empty for an opening without an end.")
    user_id = fields.Many2one(
        'res.users', string='Person in Charge', default=lambda self: self.env.user, domain="[('share', '=', False)]",
        help="Follows the clients and the hold requests that come from this opening.")
    open_count = fields.Integer('Units for Sale', compute='_compute_open_count')
    inventory = fields.Json(compute='_compute_inventory')
    status = fields.Selection(
        [('planned', 'Planned'), ('open', 'Open Now'), ('ended', 'Ended')], compute='_compute_status')

    @api.depends('date_from', 'date_to')
    def _compute_status(self):
        today = fields.Date.context_today(self)
        for opening in self:
            opening.status = (
                'planned' if opening.date_from and opening.date_from > today
                else 'ended' if opening.date_to and opening.date_to < today else 'open')

    @api.depends('project_id', 'scope', 'phase_ids', 'building_ids', 'unit_ids')
    def _compute_inventory(self):
        for opening in self:
            opening.inventory = self.env['product.template']._get_inventory(
                opening._origin._unit_domain()) if opening._origin else False

    @api.constrains('scope', 'phase_ids', 'building_ids', 'unit_ids')
    def _check_scope(self):
        for opening in self:
            if opening.scope != 'project' and not opening[f'{opening.scope}_ids']:
                raise ValidationError(_("Choose what is open to the brokers."))

    @api.constrains('date_from', 'date_to')
    def _check_dates(self):
        if any(o.date_to and o.date_to < o.date_from for o in self):
            raise ValidationError(_("The opening cannot end before it starts."))

    @api.constrains('unit_ids', 'project_id', 'scope')
    def _check_units(self):
        for opening in self.filtered(lambda o: o.scope == 'unit'):
            if opening.unit_ids.re_project_id != opening.project_id:
                raise ValidationError(_("All the units must belong to the project of the opening."))

    def _unit_domain(self):
        """Units covered by these openings, whatever their status."""
        parts = []
        for opening in self:
            part = Domain('re_project_id', '=', opening.project_id.id)
            if opening.scope == 'phase':
                part &= Domain('phase_no', 'in', opening.phase_ids.ids)
            elif opening.scope == 'building':
                part &= Domain('building_code', 'in', opening.building_ids.ids)
            elif opening.scope == 'unit':
                part &= Domain('id', 'in', opening.unit_ids.ids)
            parts.append(part)
        return Domain('is_residential', '=', True) & Domain.OR(parts)

    @api.model
    def _for_sale(self):
        return Domain([('state', '=', 'sale'), ('customer_id', '=', False), ('sale_ok', '=', True)])

    @api.depends('project_id', 'scope', 'phase_ids', 'building_ids', 'unit_ids')
    def _compute_open_count(self):
        for opening in self:
            opening.open_count = opening.project_id and self.env['product.template'].search_count(
                opening._origin._unit_domain() & self._for_sale()) if opening._origin else 0

    def action_view_units(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Units for Sale'), 'res_model': 'product.template',
            'view_mode': 'list,form',
            'views': [(self.env.ref('real_estate.product_template_tree_view_inherit').id, 'list'), (False, 'form')],
            'domain': list(self._unit_domain() & self._for_sale()), 'context': {'create': False},
        }

    def action_preview(self):
        """The screen of the brokers, as they see it."""
        self.ensure_one()
        broker = self.broker_ids[:1]
        return {'type': 'ir.actions.act_url', 'target': 'new',
                'url': f'/broker?preview={broker.id or 0}&project={self.project_id.id}'}

    @api.model
    def _open_to(self, broker):
        today = fields.Date.context_today(self)
        return self.sudo().search([
            ('date_from', '<=', today), '|', ('date_to', '=', False), ('date_to', '>=', today),
            '|', ('broker_ids', '=', False), ('broker_ids', 'in', broker.ids)])
