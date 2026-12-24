# -*- coding: utf-8 -*-

from odoo import models, fields, api, _
from odoo.exceptions import ValidationError, UserError
from datetime import datetime
from datetime import date, datetime
from dateutil.relativedelta import relativedelta
import datetime
import calendar
from datetime import timedelta


class CrmLeadAssignWizard(models.Model):
    _name = "crm.lead.assign.wizard"
    _description = 'Crm Lead Assign Wizard'

    description = fields.Text('Re-assign Reason')
    user_id = fields.Many2one('res.users', string='User')

    def action_lead_assign_apply(self):
        crm_leads = self.env['crm.lead'].browse(self.env.context.get('active_ids', []))
        # if len(crm_leads) < 2:
        #     raise UserError("Please select more than one lead to do this action")
        if crm_leads:
            for lead in crm_leads:
                # lead.message_post(body=self.description)
                stage = self.env['crm.stage'].search([('is_refreshed', '=', True)], limit=1)
                if stage:
                    lead.stage_id = stage
                lead.user_id = self.user_id.id
