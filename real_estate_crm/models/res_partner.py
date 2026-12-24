from odoo import models, fields, api, _
from odoo.exceptions import UserError, ValidationError


class ResPartner(models.Model):
    _inherit = "res.partner"

    function = fields.Char(string="Job Position")

    def write(self, vals):
        res = super(ResPartner, self).write(vals)
        if "function" in vals and not self.env.context.get("lead_function_sync"):
            # Update function in related crm.lead records only if the value has changed
            leads = self.env["crm.lead"].search(
                [("partner_id", "in", self.ids), ("function", "!=", vals["function"])]
            )
            if leads:
                leads.with_context(lead_function_sync=True).write({"function": vals["function"]})
        return res
