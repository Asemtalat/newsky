from odoo import api, fields, models, _


class SelectUnitWizardLine(models.TransientModel):
    _name = 'select.unit.wizard.line'
    _description = 'Select Unit Wizard Line'

    unit_id = fields.Many2one(comodel_name="product.template", string="Unit",
                              domain="[('is_residential', '=', True), ('state', '=', 'sale')]")
    list_price = fields.Float(related="unit_id.list_price")
    project_id = fields.Many2one(related="unit_id.re_project_id")
    total_Area = fields.Float(related="unit_id.total_Area")
    is_select = fields.Boolean(string="Select")
    select_wizard_id = fields.Many2one(comodel_name="select.unit.wizard")


class SelectUnitWizard(models.TransientModel):
    _name = 'select.unit.wizard'
    _description = 'Select Unit Wizard'

    lead_id = fields.Many2one(comodel_name="crm.lead",)
    unit_ids = fields.One2many(comodel_name="select.unit.wizard.line",
                                    inverse_name="select_wizard_id",)

    @api.onchange('lead_id')
    def get_units(self):
        units = self.lead_id._search_matching_units() if self.lead_id else []
        unit_lst = []
        for unit in units:
            unit_lst.append((0,0,{'unit_id':unit.id}))
        self.unit_ids = unit_lst

    def confirm(self):
        selected_unit = self.unit_ids.filtered(lambda x: x.is_select)
        if selected_unit:
            self.lead_id.unit_id = selected_unit[0].unit_id.id
