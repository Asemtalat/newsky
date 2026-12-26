import re

from bs4 import BeautifulSoup

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class CRMLead(models.Model):
    _inherit = "crm.lead"

    @api.model
    def _get_restricted_stages(self):
        return self.env['crm.stage'].search([
            '|', '|', '|', '|',
            ('is_pending_reservation', '=', True),
            ('is_reserved', '=', True),
            ('is_downpayment', '=', True),
            ('is_pending_contract', '=', True),
            ('is_sold', '=', True),
        ])

    def write(self, vals):
        # those stages follow the offer / the payments: sales users cannot drag a lead in or out of them
        if (
            'stage_id' in vals and not self.env.su and not self.env.context.get('real_estate_flow')
            and self.env.user.has_group('real_estate_security.group_sales_user_menu')
        ):
            restricted = self._get_restricted_stages()
            moved = self.filtered(lambda lead: lead.stage_id.id != vals['stage_id'])
            if moved and (moved.stage_id & restricted or vals['stage_id'] in restricted.ids):
                raise ValidationError(_("You cannot edit this stage because it is in a restricted stage."))
        res = super().write(vals)
        address = {key: vals[key] for key in ('country_id', 'state_id') if vals.get(key)}
        if address and not self.env.context.get('lead_address_sync'):
            self.partner_id.with_context(lead_address_sync=True).write(address)
        return res

    function = fields.Char(
        "Job Position",
        compute="_compute_function",
        inverse="_inverse_function",
        readonly=False,
        store=True,
    )

    @api.depends("partner_id")
    def _compute_function(self):
        """Compute the new values when partner_id has changed."""
        for lead in self:
            if not lead.function or lead.partner_id.function:
                lead.function = lead.partner_id.function

    def _inverse_function(self):
        """Update the partner's function when the lead's function changes."""
        for lead in self:
            if lead.partner_id and lead.function:
                lead.partner_id.function = lead.function

    log_notes = fields.Char(string="Notes", compute="compute_log_note")
    log_date = fields.Date("Note Date", compute="compute_log_note")
    # user_id = fields.Many2one('res.users',default=False)
    # team_id = fields.Many2one('crm.team',default=False)
    team_member_ids = fields.Many2many(related="team_id.member_ids")
    user_id = fields.Many2one(
        "res.users",
        string="Salesperson",
        default=lambda self: self.env.user,
        domain="[('id', 'in', team_member_ids)]",
        check_company=True,
        index=True,
        tracking=True,
    )

    partner_id = fields.Many2one(
        "res.partner",
        string="Customer",
        check_company=True,
        index=True,
        tracking=10,
        domain="['|', ('company_id', '=', False), ('company_id', '=', company_id) , ('user_id', '=', user_id)]",
        help="Linked partner (optional). Usually created when converting the lead. You can find a partner by its Name, TIN, Email or Internal Reference.",
    )

    @api.depends("message_ids")
    def compute_log_note(self):
        for rec in self:
            log_notes = ""
            log_date = False
            mails = self.env["mail.message"].search(
                [
                    ("res_id", "=", rec.id),
                    ("model", "=", "crm.lead"),
                    ("body", "not in", ["", False]),
                ],
                order="id desc",
                limit=1,
            )
            if mails and mails.body:
                soup = BeautifulSoup(mails.body, features="lxml")
                log_notes += soup.get_text()
                log_date = mails.write_date.date()
            else:
                mails = self.env["mail.activity"].search(
                    [
                        ("res_id", "=", rec.id),
                        ("res_model", "=", "crm.lead"),
                        ("note", "!=", False),
                    ],
                    order="id desc",
                    limit=1,
                )
                if mails and mails.note:
                    soup = BeautifulSoup(mails.note, features="lxml")
                    log_notes += soup.get_text()
                    log_date = mails.write_date.date()
            rec.log_date = log_date
            rec.log_notes = log_notes

    def action_new_quotation(self):
        action = super().action_new_quotation()
        action["views"] = [(self.env.ref("real_estate.sale_order_view_tree_inherit_crm").id, "form")]
        action["context"].update({
            "default_unit_id": self.unit_id.id,
            "default_user_id": self.user_id.id,
            "default_broker_id": self.broker_id.id,
            "default_broker_manager_id": self.broker_manager_id.id,
            "default_broker_sales_id": self.broker_sales_id.id,
            "default_local_overseas": self.local_overseas,
            "default_country_id": self.country_id.id,
            "default_source": self.source,
        })
        return action

    def _action_view_unit_orders(self, name, domain):
        self.ensure_one()
        return {
            "name": name,
            "view_mode": "list,form",
            "views": [
                (self.env.ref("real_estate.sale_order_view_tree2").id, "list"),
                (self.env.ref("real_estate.sale_order_view_tree_inherit_crm").id, "form"),
            ],
            "res_model": "sale.order",
            "type": "ir.actions.act_window",
            "context": {
                "default_partner_id": self.partner_id.id,
                "default_opportunity_id": self.id,
            },
            "domain": [("opportunity_id", "=", self.id), *domain],
        }

    def action_view_sale_quotation(self):
        return self._action_view_unit_orders(_("Offers"), [("state", "not in", ["sale", "down_payment"])])

    def action_view_sale_order(self):
        return self._action_view_unit_orders(_("Contracts"), [("state", "not in", ("draft", "sent", "cancel"))])

    unit_type = fields.Selection(
        string="Unit Type",
        selection=[
            ("residential", "Residential"),
            ("commercial", "Commercial"),
            ("medical", "Medical"),
            ("administrative", "Administrative"),
        ],
        required=False,
        default="residential",
    )

    unit_type_id = fields.Many2one(
        comodel_name="unit.type",
    )
    unit_type_ids = fields.Many2many(
        "unit.type", "unittype_rel", "unittypeid", "lead_id", "Unit Types"
    )

    optional_project_id = fields.Many2one(
        comodel_name="real.estate.project",
        string="Optional Project",
    )
    singularity_ids = fields.Many2many(
        comodel_name="privilege.privilege",
        string="Singularities",
    )
    filter_singularity_ids = fields.Many2many(
        comodel_name="privilege.privilege",
        string="Singularities",
        compute="compute_filter_singularity_ids",
    )
    filter_unit_type_ids = fields.Many2many(
        comodel_name="unit.type",
        string="Unit Types",
        compute="compute_filter_unit_types_ids",
    )
    price_min = fields.Monetary(
        string="Price Min",
        currency_field="company_currency",
        required=False,
    )
    price_max = fields.Monetary(
        string="Price Max",
        currency_field="company_currency",
        required=False,
    )

    area_min = fields.Float(
        string="Area Min",
        required=False,
    )
    area_max = fields.Float(
        string="Area Max",
        required=False,
    )

    floor_min = fields.Integer(
        string="Floor Min",
        required=False,
    )
    floor_max = fields.Integer(
        string="Floor Max",
        required=False,
    )

    room_min = fields.Integer(
        string="Room Min",
        required=False,
    )
    room_max = fields.Integer(
        string="Room Max",
        required=False,
    )
    age = fields.Char(
        string="Age",
    )
    marital = fields.Selection(
        [
            ("single", "Single"),
            ("married", "Married"),
            ("cohabitant", "Legal Cohabitant"),
            ("widower", "Widower"),
            ("divorced", "Divorced"),
        ],
        string="Marital Status",
        default="single",
    )
    industry_id = fields.Many2one("res.partner.industry", "Industry")
    sale_person2_id = fields.Many2one(
        comodel_name="res.users",
        string="Salesperson 2",
    )
    sales_person2_sale_team = fields.Many2one(
        comodel_name="crm.team",
        string="Sales Team 2",
        index=True,
        compute="_compute_team_id_2",
        readonly=False,
        store=True,
    )
    sale_person3_id = fields.Many2one(
        comodel_name="res.users",
        string="Salesperson 3",
    )
    sales_person3_sale_team = fields.Many2one(
        comodel_name="crm.team",
        string="Sales Team 3",
        index=True,
        compute="_compute_team_id_3",
        readonly=False,
        store=True,
    )

    unit_state = fields.Selection(related="unit_id.state", string="Unit Status", store=True)

    @api.depends("sale_person2_id", "type")
    def _compute_team_id_2(self):
        """When changing the user, also set a team_id or restrict team id
        to the ones user_id is member of."""
        for lead in self:
            # setting user as void should not trigger a new team computation
            if not lead.sale_person2_id:
                continue
            user = lead.sale_person2_id
            if lead.sales_person2_sale_team and user in (
                lead.sales_person2_sale_team.member_ids
                | lead.sales_person2_sale_team.user_id
            ):
                continue
            team_domain = (
                [("use_leads", "=", True)]
                if lead.type == "lead"
                else [("use_opportunities", "=", True)]
            )
            team = self.env["crm.team"].with_context(default_team_id=False)._get_default_team_id(
                user_id=user.id, domain=team_domain
            )
            lead.sales_person2_sale_team = team.id

    @api.depends("sale_person3_id", "type")
    def _compute_team_id_3(self):
        """When changing the user, also set a team_id or restrict team id
        to the ones user_id is member of."""
        for lead in self:
            # setting user as void should not trigger a new team computation
            if not lead.sale_person3_id:
                continue
            user = lead.sale_person3_id
            if lead.sales_person3_sale_team and user in (
                lead.sales_person3_sale_team.member_ids
                | lead.sales_person3_sale_team.user_id
            ):
                continue
            team_domain = (
                [("use_leads", "=", True)]
                if lead.type == "lead"
                else [("use_opportunities", "=", True)]
            )
            team = self.env["crm.team"].with_context(default_team_id=False)._get_default_team_id(
                user_id=user.id, domain=team_domain
            )
            lead.sales_person3_sale_team = team.id

    @api.depends("project_id", "optional_project_id")
    def compute_filter_unit_types_ids(self):
        for rec in self:
            projects = rec.project_id + rec.optional_project_id
            if projects:
                rec.filter_unit_type_ids = projects.mapped("unit_type_ids")
            else:
                rec.filter_unit_type_ids = False

    @api.depends("project_id", "optional_project_id")
    def compute_filter_singularity_ids(self):
        for rec in self:
            projects = rec.project_id + rec.optional_project_id

            if projects:
                rec.filter_singularity_ids = (
                    projects.mapped("project_singularity_ids")
                    .mapped("privilege_id")
                    .ids
                )
            else:
                rec.filter_singularity_ids = False

    @api.onchange("unit_type")
    def onchange_unit_type(self):
        if self.unit_type != "residential":
            self.singularity_ids = False
            self.area_min = 0
            self.area_max = 0
            self.floor_min = 0
            self.room_min = 0
            self.room_max = 0

    def prepare_unit_search_domain(self):
        domain = [
            ("is_residential", "=", True),
            ("state", "=", "sale"),
        ]
        # if self.unit_type:
        #     domain.append(
        #         ('unit_type', '=', self.unit_type)
        #     )
        if self.unit_type_ids:
            domain.append(("unit_type_id", "in", self.unit_type_ids.ids))
        projects = self.project_id + self.optional_project_id

        if projects:
            domain.append(("re_project_id", "in", projects.ids))
        if self.price_min:
            domain.append(("list_price", ">=", self.price_min))
        if self.price_max:
            domain.append(("list_price", "<=", self.price_max))
        if self.area_min:
            domain.append(("total_Area", ">=", self.area_min))
        if self.area_max:
            domain.append(("total_Area", "<=", self.area_max))
        return domain

    def prepare_compo_unit_search_domain(self):
        domain = [
            ("is_residential", "=", True),
            ("is_composite", "=", True),
            ("state", "=", "sale"),
        ]
        # if self.unit_type:
        #     domain.append(
        #         ('unit_type', '=', self.unit_type)
        #     )

        if self.project_id:
            domain.append(("re_project_id", "=", self.project_id.id))
        if self.price_min:
            domain.append(("list_price", ">=", self.price_min))
        if self.price_max:
            domain.append(("list_price", "<=", self.price_max))
        if self.area_min:
            domain.append(("total_Area", ">=", self.area_min))
        if self.area_max:
            domain.append(("total_Area", "<=", self.area_max))

        return domain

    def _search_matching_units(self):
        """Units for sale matching the request of the customer."""
        def number(text):
            # floors and rooms are typed as text ("F2", "3 + maid")
            found = re.search(r"\d+", text or "")
            return int(found.group()) if found else None

        def between(value, low, high):
            return (not low and not high) or (
                value is not None and (not low or value >= low) and (not high or value <= high))

        self.ensure_one()
        units = self.env["product.template"].search(self.prepare_unit_search_domain()).filtered(
            lambda unit: self.singularity_ids._origin <= unit.singularity_ids
            and between(number(unit.floor.code or unit.floor.name), self.floor_min, self.floor_max)
            and between(number(unit.room), self.room_min, self.room_max))
        return units | self.env["product.template"].search(self.prepare_compo_unit_search_domain())

    def action_unit_search(self):
        res = self._search_matching_units()
        if not res:
            raise ValidationError(
                "There is no unit matched with this search criteria !"
            )
        view_ref = self.env.ref("real_estate_crm.select_unit_wizard_form").id
        return {
            "type": "ir.actions.act_window",
            "res_model": "select.unit.wizard",
            "view_type": "form",
            "view_mode": "form",
            "view_id": view_ref,
            "target": "new",
            "nodestroy": True,
            "context": {"default_lead_id": self.id},
        }
        # return action

    @api.constrains("stage_id")
    def access_won_stage(self):
        for rec in self:
            if (rec.stage_id.is_won and not self.env.su and not self.env.user.has_group("real_estate_crm.won_opportunity_access_group") and not self.env.context.get("offer")
            ):
                raise ValidationError("Please Check Won Access for this Opportunity!")

    from_existing_partner = fields.Boolean()

    @api.constrains("mobile", "phone")
    def check_mobile_exist(self):
        """One lead / customer per number, whichever field (mobile or phone) holds it."""
        for rec in self.filtered(lambda lead: not lead.from_existing_partner):
            for number in {rec.mobile, rec.phone} - {False, ''}:
                number = number.replace(" ", "")
                number = number[2:] if number.startswith("+2") else number
                domain = ["|", ("mobile", "in", [number, "+2" + number]), ("phone", "in", [number, "+2" + number])]
                if self.sudo().search_count([("id", "!=", rec.id), *domain], limit=1):
                    raise ValidationError(_("A lead with this number already exists: %s", number))
                partners = rec.partner_id | rec.partner_id.commercial_partner_id
                if self.env["res.partner"].sudo().search_count([("id", "not in", partners.ids), *domain], limit=1):
                    raise ValidationError(_("A partner with this number already exists: %s", number))

    @api.constrains("mobile", "is_international_number")
    def check_mobile_size(self):
        for rec in self:
            if rec.mobile:
                mobile = str(rec.mobile).replace(" ", "")
                if mobile.startswith("+2"):
                    mobile = mobile[2:]
                check_no = 11
                if rec.is_international_number:
                    check_no = 13
                if len(mobile) < check_no:
                    raise ValidationError("Mobile Phone should  be %s digit" % check_no)
                elif len(mobile) > check_no:
                    raise ValidationError("Mobile Phone should  be %s digit" % check_no)
                else:
                    pass


class SaleOrder(models.Model):
    _inherit = "sale.order"

    sale_person2_id = fields.Many2one(
        related="opportunity_id.sale_person2_id", string="Salesperson 2", store=False
    )
    sale_person2_sale_team = fields.Many2one(
        related="opportunity_id.sales_person2_sale_team",
        string="Sales Team 2",
        store=False,
    )
    sale_person3_id = fields.Many2one(
        related="opportunity_id.sale_person3_id", string="Salesperson 3", store=False
    )
    sale_person3_sale_team = fields.Many2one(
        related="opportunity_id.sales_person3_sale_team",
        string="Sales Team 3",
        store=False,
    )

    @api.onchange("opportunity_id")
    @api.constrains("opportunity_id")
    def onchange_lead(self):
        for rec in self:
            rec.broker_id = rec.opportunity_id.broker_id.id
            rec.local_overseas = rec.opportunity_id.local_overseas
            rec.source = rec.opportunity_id.source
