from odoo import models, fields, api, _
from odoo.exceptions import ValidationError


class Product(models.Model):
    _inherit = 'product.template'

    is_penalty = fields.Boolean(string='Is Penalty?')


class InstallmentPenalty(models.Model):
    _name = 'installment.penalty'
    _rec_name = 'product_id'
    _description = 'Installment Penalty'

    product_id = fields.Many2one('product.product', string='Product', required=True, domain=[('is_penalty', '=', True)])
    project_id = fields.Many2one('real.estate.project', string='Project', required=True)
    phase_id = fields.Many2one(
        'project.phase', string='Phase', help='Leave empty to apply it to every phase without its own penalty.')
    penalty_percentage = fields.Float(string='Penalty Percentage', required=True)
    percentage_period = fields.Selection(
        [('month', 'Per Month'), ('year', 'Per Year')], string='Percentage Is', required=True, default='month')
    grace_period = fields.Integer(string='Grace Period', help='Days after the due date that are not charged.')
    penalty_type = fields.Selection([('daily', 'Daily'), ('monthly', 'Monthly')], string='Penalty Type', required=True,
                                    default='daily')
    penalty_start = fields.Selection([('month', '1st Of Month'), ('installment', 'Installment Date')],
                                     string='Penalty Start', required=True, default='month')
    account_id = fields.Many2one('account.account', string='Account', required=True)

    @api.constrains('project_id', 'phase_id')
    def _check_project_phase(self):
        for rec in self:
            if rec.project_id and rec.phase_id:
                if rec.project_id != rec.phase_id.project_id:
                    raise ValidationError(_('Project and Phase must be in the same project!'))
            if self.search_count([
                    ('project_id', '=', rec.project_id.id), ('phase_id', '=', rec.phase_id.id), ('id', '!=', rec.id)]):
                raise ValidationError(_('Penalty already exists for this project and phase!'))

    @api.constrains('penalty_percentage', 'grace_period')
    def _check_values(self):
        for rec in self:
            if rec.penalty_percentage <= 0 or rec.grace_period < 0:
                raise ValidationError(_('The percentage must be positive and the grace period cannot be negative.'))

    def _get_rate(self):
        """Share of the late amount charged for one late day / one late month."""
        self.ensure_one()
        periods = {
            ('daily', 'month'): 30, ('daily', 'year'): 365,
            ('monthly', 'month'): 1, ('monthly', 'year'): 12,
        }[self.penalty_type, self.percentage_period]
        return self.penalty_percentage / 100 / periods

    @api.model
    def _get_for_unit(self, unit):
        """Penalty of the phase of the unit, else the one of its whole project."""
        rules = self.sudo().search([
            ('project_id', '=', unit.re_project_id.id), ('phase_id', 'in', (unit.phase_no.id, False))])
        return rules.filtered('phase_id')[:1] or rules[:1]

    @api.onchange('account_id')
    def _onchange_account_id(self):
        if self.account_id:
            self.product_id.property_account_income_id = self.account_id.id
