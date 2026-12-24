from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class AccountAnalyticAccount(models.Model):
    _inherit = 'account.analytic.account'

    plan_id = fields.Many2one(readonly=False)


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    manual_creation_name = fields.Boolean(string="Name Manual Creation")
    active = fields.Boolean(tracking=True)

    @api.onchange('is_composite')
    def onchange_is_composite(self):
        for record in self.filtered('is_composite'):
            record.manual_creation_name = True
            record.is_residential = True

    def _get_unit_coding(self):
        """Project-Building-Floor-Unit"""
        self.ensure_one()
        return '-'.join(str(part or '') for part in (
            self.re_project_id.code,
            self.building_code.code,
            self.floor.code or self.floor.name,
            self.unit_code,
        ))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('is_residential') and not vals.get('manual_creation_name') and not vals.get('is_composite'):
                name = self.new({
                    key: vals.get(key) for key in ('re_project_id', 'building_code', 'floor', 'unit_code')
                })._get_unit_coding()
                vals['name'] = name
        return super().create(vals_list)

    @api.constrains('is_residential', 'floor', 'building_code', 're_project_id', 'unit_code')
    def calculate_coding(self):
        for record in self:
            if record.is_residential and not record.is_composite and not record.manual_creation_name:
                name = record._get_unit_coding()
                if self.with_context(active_test=False).search_count(
                        [('name', '=', name), ('id', '!=', record.id), ('is_residential', '=', True)], limit=1):
                    raise ValidationError(_("There's another unit with the same code: %s", name))
                if record.name != name:
                    record.name = name
