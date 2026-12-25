from dateutil.relativedelta import relativedelta

from odoo import _, api, exceptions, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Command

from .arabic_amount import amount_to_text_ar, amount_to_text_ar_area
from .states import FREE_STATES, HOLDING_STATES


class SaleOrderInherited(models.Model):
    _inherit = "sale.order"

    # ── the steps of the cycle are checked here, not only by hiding their buttons ──
    def _check_step(self, groups=(), states=()):
        """The user must have one of ``groups`` and the offer must be in one of ``states``.

        Internal code (sudo) is trusted: it already checked the step it comes from.
        """
        if self.env.su:
            return
        self.check_access('write')
        self._check_groups_and_states(groups, states)

    def _check_groups_and_states(self, groups, states):
        if groups and not any(self.env.user.has_group(group) for group in groups):
            raise AccessError(_("You are not allowed to do this step. Ask the person in charge of it."))
        for order in self:
            if states and order.state not in states:
                raise UserError(_("%s is no longer at this step. Refresh the page.", order.name))

    @api.model_create_multi
    def create(self, vals_list):
        orders = super().create(vals_list)
        if not self.env.su and any(order.unit_id and order.state not in FREE_STATES for order in orders):
            raise AccessError(_("A new offer starts as a draft: the next steps need their approvals."))
        orders._check_discount_rights()
        return orders

    def write(self, vals):
        if 'state' in vals and not self.env.su:
            for order in self.filtered('unit_id'):
                if vals['state'] != order.state and (
                        vals['state'] not in FREE_STATES or order.state in HOLDING_STATES):
                    raise AccessError(_("The status of an offer changes only through its approvals."))
        res = super().write(vals)
        if {'price_disc', 'payment_plan_id', 'unit_id'} & set(vals):
            self._check_discount_rights()
        return res

    def action_cancel(self):
        units = self.filtered('unit_id')
        if units and not self.env.su:
            units._check_step()
            return super(SaleOrderInherited, self.sudo()).action_cancel()
        return super().action_cancel()

    def action_confirm(self):
        units = self.filtered('unit_id')
        if units and not self.env.su:
            units._check_step(['real_estate_security.group_so_confirm'], ['down_payment'])
            return super(SaleOrderInherited, self.sudo()).action_confirm()
        return super().action_confirm()

    @api.constrains('price_disc')
    def _check_price_disc(self):
        for order in self.filtered('unit_id'):
            if order.price_disc < 0 or (order.price_disc and order.price_disc >= order.unit_id.price_before_discount):
                raise ValidationError(_("The discount must be between zero and the price of the unit."))

    def _check_discount_rights(self):
        """A discount above the one of the payment plan needs whoever approves discounts."""
        if self.env.su or any(self.env.user.has_group(group) for group in (
                'real_estate.discount_final_approve', 'real_estate_security.group_manager')):
            return
        for order in self.filtered('unit_id'):
            price, plan = order.unit_id.price_before_discount, order.payment_plan_id
            allowed = plan.discount_amount if plan.discount_type == 'amount' else price * plan.discount_percentage / 100
            if order.price_disc > allowed + 1:
                raise ValidationError(_(
                    'This discount is higher than the one of the payment plan. Use "Request Discount" to have it approved.'))

    partner_category_id = fields.Many2many('res.partner.category', string='Customer Tags', related="partner_id.category_id")

    def unlink(self):
        activities = self.env["mail.activity"].search(
            [
                ("res_model", "=", "sale.order"),
                ("res_id", "in", self.ids),
            ]
        )
        activities.unlink()
        for rec in self:
            if not rec.env.user.has_group("real_estate.real_estate_group_delete"):
                raise ValidationError(_("You are not allowed to delete offers"))
        return super(SaleOrderInherited, self).unlink()

    invoice_inv = fields.Boolean(default=False, copy=False)
    partner_set = fields.Boolean(default=False, copy=False)
    check = fields.Boolean(default=False, copy=False)
    readonly = fields.Boolean(default=False, copy=False)
    repeat_installements = fields.Boolean(default=False, copy=False)
    inv_calc_payment = fields.Boolean(default=False, copy=False)
    reserve = fields.Boolean(default=False, copy=False)
    request_hold = fields.Boolean(default=False, copy=False)
    request_reserve = fields.Boolean(default=False, copy=False)
    hold_amount = fields.Float(string="Reservation Amount", tracking=True, copy=False)
    sign_state = fields.Selection(
        string="Sign State",
        selection=[("signed", "Signed"), ("not_signed", "Not Signed")],
        required=False,
    )
    discount_request_id = fields.Many2one(comodel_name="discount.request", copy=False)
    payment_plan_id = fields.Many2one(
        "payment.plan", string="Payment Plan", tracking=True
    )
    unit_payment_plan_id = fields.Many2many(
        "payment.plan", compute="get_unit_payment_plan_id"
    )
    last_invoice = fields.Many2one("account.move", compute="_compute_last_invoice")
    unit_id = fields.Many2one(
        "product.template",
        string="Unit",
        required=False,
        domain="[('is_residential', '=',True),('state', '=', 'sale'),]",
        tracking=True,
    )
    unit_state = fields.Selection(related="unit_id.state", string="Unit Status")
    sale_person1_commission = fields.Char(
        string="Sales Person Commission",
    )
    state = fields.Selection(
        selection_add=[
            ('draft', 'Offer'),
            ('sent', 'Offer Sent'),
            ('request_reserve', 'Reserve Request'),
            ('sales_reserve_approve', 'Sales Reserve Approve'),
            ('pending', 'Pending Reservation'),
            ('reservation', 'Reservation'),
            ('down_payment', 'DownPayment'),
            ('sale', 'Sale'),
            ('cancel_request', 'Cancel Request'),
            ('sales_director_cancel', 'Sales Director Approve'),
            ('accounting_approve', 'Accounting Approve'),
            ('cfo_cancel', 'CFO Approve'),
            ('upgraded', 'Upgraded'),
            ('downgraded', 'Downgraded'),
            ('rescheduled', 'Rescheduled'),
            ('cancel',),
        ],
        ondelete={state: 'set default' for state in (
            'request_reserve', 'sales_reserve_approve', 'pending', 'reservation', 'down_payment', 'cancel_request',
            'sales_director_cancel', 'accounting_approve', 'cfo_cancel', 'upgraded', 'downgraded', 'rescheduled')},
    )
    last_offer_state = fields.Selection(
        [
            ("draft", "Offer"),
            ("sent", "Offer Sent"),
            ("request_reserve", "Reserve Request"),
            ("sales_reserve_approve", "Sales Reserve Approve"),
            ("pending", "Pending Reservation"),
            ("reservation", "Reservation"),
            ("down_payment", "DownPayment"),
            ("sale", "Sale"),
            ("cancel_request", "Cancel Request"),
            ("cancel", "Cancelled"),
        ],
        string="Last Offer Status",
        readonly=False,
        copy=False,
        index=True,
        default="draft",
        compute="get_last_offer_status",
        store=True,
    )

    @api.depends("state")
    def get_last_offer_status(self):
        for rec in self:
            if rec.state in [
                "draft",
                "sent",
                "request_reserve",
                "sales_reserve_approve",
                "pending",
                "reservation",
                "down_payment",
                "sale",
            ]:
                rec.last_offer_state = rec.state

    total_amount = fields.Float(
        string="Total Amount",
        compute="get_unit_list_price_totals",
        tracking=True,
    )

    @api.depends("unit_id", "price_before_discount", "price_disc")
    def get_unit_list_price_totals(self):
        for rec in self:
            rec.total_amount = rec.price_before_discount - rec.price_disc

    unit_price = fields.Float(
        compute="_compute_unit_price", string="Unit Price", tracking=True
    )
    show_unit_price = fields.Float(string="Displayed Unit Price", compute="_compute_unit_price")
    total_attached_area = fields.Float(
        related="unit_id.total_attached_area", string="Attached Area", tracking=True
    )

    total_area = fields.Float(
        related="unit_id.total_Area", string="Unit Area", tracking=True
    )

    total_unit_area = fields.Float(
        string="Total Unit Area", compute="_compute_total_unit_area"
    )

    @api.depends("total_area")
    def _compute_total_unit_area(self):
        for record in self:
            record.total_unit_area = record.total_attached_area + record.total_area

    total_utilities = fields.Float(
        string="Utilities",
        compute="get_total_unit_utilities",
        store=True,
        tracking=True,
    )

    @api.depends("unit_id", "unit_id.total_utilities")
    def get_total_unit_utilities(self):
        for rec in self:
            rec.total_utilities = rec.unit_id.total_utilities

    min_deposit_amount = fields.Monetary(related="unit_id.min_deposit_amount_temp")
    arabic_amount = fields.Char(compute="_compute_arabic_amount", default="")
    arabic_amount_unit = fields.Char(compute="_compute_arabic_amount_unit", default="")
    remain_arabic_amount = fields.Char(
        compute="_compute_remain_arabic_amount", default=""
    )
    arabic_area = fields.Char(compute="_compute_arabic_area", default="")
    installment_count = fields.Integer(
        string="Installments", compute="calc_installment_count"
    )
    broker_id = fields.Many2one("res.partner", string="Broker", tracking=True)
    broker_manager_id = fields.Many2one(
        "res.partner", string="Broker manager", tracking=True
    )
    broker_sales_id = fields.Many2one(
        "res.partner", string="Broker Sales", tracking=True
    )
    reservation_method_id = fields.Many2one("reservation.method", string="Reservation Method")
    hold_currency_id = fields.Many2one(comodel_name="res.currency", string="Hold Currency")
    local_overseas = fields.Selection(
        string="Local/Overseas",
        selection=[
            ("local", "Local"),
            ("overseas", "Overseas"),
        ],
        required=False,
        tracking=True,
    )

    country_id = fields.Many2one(
        related="partner_id.country_id",
        string="Country",
        store=True,
    )
    source = fields.Selection(
        string="Source Type",
        selection=[
            ("direct", "Direct"),
            ("indirect", "Indirect"),
            ("personal", "Personal"),
            ("ambassador", "Ambassador"),
            ("referral", "Referral"),
        ],
        required=False,
        tracking=True,
    )
    reservation_date = fields.Datetime(string="Reservation Date", copy=False)
    contract_date = fields.Date(string="Contract Date", tracking=True, copy=False)
    unreserve_date = fields.Datetime(
        string="Unreserve Date", compute="compute_unreserve_date", store=True
    )
    utility_amount = fields.Monetary(compute="compute_utility_amount")
    subtotal_amount = fields.Monetary(compute="compute_subtotal_amount")
    reservation_percentage = fields.Float(
        compute="compute_reservation_amount", digits=0
    )
    reservation_amount = fields.Monetary("Reservation Lines", compute="compute_reservation_amount")
    sale_person2_id = fields.Many2one(
        comodel_name="res.users", string="Salesperson 2", required=False, tracking=True
    )
    sale_person3_id = fields.Many2one(
        comodel_name="res.users", string="Salesperson 3", required=False, tracking=True
    )

    sale_person2_commission = fields.Char(
        string="Sale Person 2 Commission",
    )
    sale_person3_commission = fields.Char(
        string="Sale Person 3 Commission",
    )
    expected_delivery_date = fields.Date("Expected Delivery Date")
    actual_delivery_date = fields.Date("Actual Delivery Date", copy=False)
    done_deal_date = fields.Date("Signature Date", tracking=True, copy=False)
    unit_type_id = fields.Many2one(
        comodel_name="unit.type",
        compute="get_unit_type",
        store=True,
        string="Unit Type",
    )
    buliding_id = fields.Many2one(
        comodel_name="project.building",
        compute="get_unit_type",
        store=True,
        string="Building",
    )

    @api.depends("unit_id")
    def get_unit_type(self):
        for rec in self:
            rec.unit_type_id = rec.unit_id.unit_type_id.id
            rec.buliding_id = rec.unit_id.building_code.id

    def compute_reservation_amount(self):
        for rec in self:
            reservation_amount = 0
            reservation_percentage = 0
            if rec.order_line:
                reservation_amount = sum(
                    rec.order_line.filtered(
                        lambda x: x.pay_type == "reservation"
                    ).mapped("price_subtotal")
                )
                reservation_percentage = int(
                    sum(
                        rec.order_line.filtered(
                            lambda x: x.pay_type == "reservation"
                        ).mapped("percentage")
                    )
                )
            else:
                pass
            rec.reservation_percentage = reservation_percentage
            rec.reservation_amount = reservation_amount

    def compute_subtotal_amount(self):
        for rec in self:
            subtotal_amount = 0
            if rec.order_line:
                subtotal_amount = sum(
                    rec.order_line.filtered(lambda x: not x.product_utility_ids).mapped(
                        "price_subtotal"
                    )
                )
            else:
                pass
            rec.subtotal_amount = subtotal_amount

    def compute_utility_amount(self):
        for rec in self:
            utility_amount = 0
            if rec.order_line:
                utility_amount = sum(
                    rec.order_line.filtered(lambda x: x.product_utility_ids).mapped(
                        "price_subtotal"
                    )
                )
            else:
                pass
            rec.utility_amount = utility_amount

    @api.depends("unit_id")
    def _compute_unit_price(self):
        for rec in self:
            rec.unit_price = rec.unit_id.list_price - rec.unit_id.total_attached_area
            rec.show_unit_price = (
                    rec.unit_id.list_price - rec.unit_id.total_attached_area
            )

    @api.depends("reservation_date", "unit_id.reserve_days_no")
    def compute_unreserve_date(self):
        for rec in self:
            if rec.reservation_date and rec.unit_id.reserve_days_no:
                rec.unreserve_date = rec.reservation_date + relativedelta(
                    days=rec.unit_id.reserve_days_no
                )
            else:
                rec.unreserve_date = False

    @api.depends("order_line", "order_line.install_inv_id")
    def calc_installment_count(self):
        for order in self:
            invoices = (
                self.env["account.move"]
                .sudo()
                .search(
                    [
                        ("move_type", "=", "out_invoice"),
                        ("sale_order", "=", order._origin.id),
                    ]
                )
            )
            order.installment_count = len(invoices)

    def _is_unit_held_by_other(self):
        self.ensure_one()
        return bool(self.sudo().search_count([
            ('id', '!=', self.id),
            ('unit_id', '=', self.unit_id.id),
            ('state', 'in', HOLDING_STATES),
        ], limit=1))

    def _holds_unit(self):
        self.ensure_one()
        if self.state in ('draft', 'sent', 'request_reserve', 'sales_reserve_approve', 'cancel'):
            return False
        return not self._is_unit_held_by_other()

    def _get_released_unit_state(self):
        return 'sale'

    def _action_cancel(self):
        # an offer that never held the unit must not release somebody else's reservation
        for order in self.filtered('unit_id'):
            unit = order.unit_id.sudo()
            if order._holds_unit():
                unit.write({'state': order._get_released_unit_state(), 'customer_id': False, 'booked_date': False})
                unit.analytic_account_id.partner_id = False
            # the discount was approved for this customer: the next one starts from the full price
            if order.discount_request_id.state == 'approved' and not order._is_unit_held_by_other():
                unit.write({'apply_discount': False, 'discount_amount': 0, 'discount_percentage': 0})
            self.env['account.payment'].sudo().search([
                ('so_id', '=', order.id), ('state', '=', 'draft')]).action_cancel()
        # sudo: a private method, its callers checked the rights of their own step
        return super(SaleOrderInherited, self.sudo())._action_cancel()

    def action_draft(self):
        """A cancelled offer can start over; a cancelled contract cannot, its invoices are already reversed."""
        offers = self.filtered('unit_id')
        if offers.order_line.install_inv_id:
            raise UserError(_('This contract was already invoiced and cancelled. Create a new offer for the unit instead.'))
        res = super().action_draft()
        offers.write({'reserve': False, 'request_reserve': False, 'reservation_date': False})
        return res

    @api.depends("unit_id")
    def _compute_arabic_amount_unit(self):
        for line in self:
            line.arabic_amount_unit = amount_to_text_ar(
                line.unit_id.list_price, line.currency_id.symbol
            )

    @api.depends("last_invoice", "unit_id")
    def _compute_remain_arabic_amount(self):
        for line in self:
            line.remain_arabic_amount = amount_to_text_ar(
                line.amount_total - line.last_invoice.amount_total,
                line.currency_id.symbol,
            )

    @api.depends("last_invoice", "unit_id")
    def _compute_arabic_amount(self):
        for line in self:
            line.arabic_amount = amount_to_text_ar(
                line.last_invoice.amount_total, line.currency_id.symbol
            )

    def action_request_reserve(self):
        self._check_unit_available()
        if self.discount_request_id and self.discount_request_id.state not in [
            "approved",
            "rejected",
        ]:
            raise ValidationError("Sorry, There is a Discount Request Need to Approved")
        return {
            "name": "Request Reserve",
            "view_mode": "form",
            "res_model": "reserve.request.wizard",
            "type": "ir.actions.act_window",
            "target": "new",
            "context": {
                "default_unit_id": self.unit_id.id,
                "default_offer_id": self.id,
            },
        }

    def action_request_discount(self):
        return {
            "name": "Request Discount",
            "view_mode": "form",
            "res_model": "discount.request.wizard",
            "type": "ir.actions.act_window",
            "target": "new",
            "context": {
                "default_unit_id": self.unit_id.id,
                "default_offer_id": self.id,
            },
        }

    @api.depends("unit_id")
    def _compute_arabic_area(self):
        for line in self:
            line.arabic_area = amount_to_text_ar_area(line.unit_id.total_Area)

    @api.depends("unit_id", "partner_id")
    def _compute_last_invoice(self):
        for line in self:
            line.last_invoice = False
            invoice_ids = self.env["account.move"].search(
                [
                    ("state", "=", "posted"),
                    ("move_type", "=", "out_invoice"),
                    ("payment_state", "in", ("paid", "in_payment")),
                    ("unit_id", "=", line.unit_id._origin.id),
                    ("partner_id", "=", line.partner_id._origin.id),
                ],
                limit=1,
            )
            if invoice_ids:
                line.last_invoice = invoice_ids[0]

    @api.constrains("unit_id", "partner_id")
    def check_partner_of_unit_id(self):
        for line in self:
            if line.unit_id:
                if line.unit_id.state != "sale":
                    pass
                if line.unit_id.customer_id and line.partner_id:
                    if line.unit_id.customer_id != line.partner_id:
                        raise ValidationError(
                            "Sorry, This Unit reserved before to  "
                            + str(line.unit_id.customer_id.name)
                        )

    @api.onchange("unit_id")
    def onchange_unit_id(self):
        for line in self:
            if line.unit_id:
                if line.unit_id.customer_id:
                    line.partner_id = line.unit_id.customer_id

    def _confirmation_error_message(self):
        """Unit contracts are confirmed ("Done Deal") from the DownPayment state."""
        self.ensure_one()
        if self.unit_id and self.state == 'down_payment':
            return False if self.order_line else _("Please Add Product In Sale Order")
        return super()._confirmation_error_message()

    def action_create_installement(self):
        self.action_create_sale_installement()

    def _get_unit_income_account(self, product):
        account = product._get_product_accounts()['income']
        if not account:
            raise UserError(_(
                'There is no income account defined for this product: "%s". You may have to install a chart of '
                'account from Accounting app, settings menu.', product.display_name))
        return account

    def _unit_analytic_distribution(self):
        account = self.unit_id.analytic_account_id
        return {str(account.id): 100} if account else False

    def _check_plan_total(self):
        """The plan must add up to the price of the unit.

        It no longer does when the price or the discount changed after the plan was applied, or when a percentage
        was edited by hand: the contract would be invoiced for another amount than the one agreed.
        """
        for order in self.filtered('unit_id'):
            lines = order.order_line.filtered(lambda l: l._is_unit_line() and not l.product_utility_ids)
            planned = sum(lines.mapped('price_subtotal')) - sum(lines.mapped('amount_percentage'))
            # a cent of rounding per installment is expected
            if abs(planned - order.total_amount) > max(1.0, 0.01 * sum(lines.mapped('no_of_installements'))):
                raise UserError(_(
                    'The installments add up to %(planned)s (without interest) but the unit price after discount is '
                    '%(price)s. Select the payment plan again or fix the percentages.',
                    planned=order.currency_id.format(planned), price=order.currency_id.format(order.total_amount)))

    @api.model
    def _installment_type_labels(self):
        return {
            'contracting': _('Contracting payment'),
            'delivery': _('Delivery payment'),
            'installment': _('Installment'),
            'reservation': _('Reservation Payment'),
            'maintenance': _('Maintenance payment'),
            'interest': _('Interest'),
        }

    def _create_line_invoice(self, line, **values):
        """Draft invoice of one installment line of the contract.

        sudo: the contract is confirmed by sales operations; posting the invoice remains an accounting task.
        """
        self.ensure_one()
        utility = line.product_utility_ids.name
        vals = {
            "sale_order": self.id,
            "sale_order_line": line.id,
            "unit_id": self.unit_id.id,
            "partner_id": self.partner_id.id,
            "invoice_date_due": line.start_date,
            "analytic_account_id": self.unit_id.analytic_account_id.id,
            "move_type": "out_invoice",
            "install_seq": line.install_seq,
            "pay_type": line.pay_type,
            "invoice_payment_term_id": False,
            "company_id": self.company_id.id,
            "currency_id": self.currency_id.id,
            **values,
        }
        if utility:
            if not utility.account_id:
                raise UserError(_('There is no account defined for this Utility: "%s".', utility.name))
            if not utility.receivable_account_id:
                raise UserError(_('There is no Receivable account defined for this Utility: "%s".', utility.name))
            if not utility.journal_id:
                raise UserError(_('There is no Journal defined for this Utility: "%s".', utility.name))
            account = utility.account_id
            vals.update({"journal_id": utility.journal_id.id, "ref": utility.name, "utility_invoice": True})
        else:
            account = self._get_unit_income_account(line.product_id)
        # the invoice carries no taxes, exactly like the contract line
        common = {
            "account_id": account.id,
            "quantity": 1,
            "tax_ids": [Command.clear()],
            "analytic_distribution": self._unit_analytic_distribution(),
        }
        interest = line.amount_percentage
        invoice_lines = [Command.create({
            **common,
            "name": " / ".join(filter(None, [
                utility.name, self.name, self.partner_id.name, self._installment_type_labels().get(line.pay_type)])),
            "product_id": line.product_id.id,
            "price_unit": line.price_subtotal - interest,
            "utility_id": line.product_utility_ids.id,
        })]
        if interest:
            invoice_lines.append(Command.create({
                **common,
                "name": " / ".join([self.name, self.partner_id.name, _("Interest")]),
                "product_id": self.env.ref('real_estate.product_product_19_bom').id,
                "price_unit": interest,
            }))
        vals["invoice_line_ids"] = invoice_lines
        invoice = self.env["account.move"].sudo().create(vals)
        if utility:
            invoice.line_ids.filtered(
                lambda l: l.display_type == 'payment_term').account_id = utility.receivable_account_id
        line.install_inv_id = invoice.sudo(False)
        return invoice

    def action_create_sale_installement(self):
        """Create one draft invoice per installment of the contract, the reservation included.

        The reservation payment settles the reservation invoice; without it the customer would stay in credit.
        """
        self.ensure_one()
        self._check_step(['real_estate_security.group_so_confirm'])
        project = self.unit_id.re_project_id
        if not project:
            raise ValidationError(_("You should define project on this unit"))
        if not project.property_account_receivable_id:
            raise ValidationError(_("You should define Receivable Account on unit Project"))
        # lines that already have an invoice (down payment) must not be billed twice
        for line in self.order_line.filtered(lambda l: l._is_unit_line() and not l.install_inv_id):
            self._create_line_invoice(line, invoice_date=self.contract_date)
        self.write({'invoice_inv': True, 'check': True})

    def _check_unit_available(self):
        """The unit is for sale, on hold for this customer, or already kept by this very offer."""
        # two people reserving the same unit at the same moment: the second one waits, then is refused
        units = self.unit_id
        if units:
            units.flush_recordset(['state', 'customer_id'])
            self.env.cr.execute("SELECT id FROM product_template WHERE id IN %s FOR UPDATE", (tuple(units.ids),))
            units.invalidate_recordset(['state', 'customer_id'])
        for order in self:
            if order.unit_id and order._is_unit_held_by_other():
                raise ValidationError(_("%s is already reserved or contracted on another offer.", order.unit_id.name))
            if order.unit_id and order.state not in HOLDING_STATES:
                hold = order.unit_id.sudo().requset_id
                on_hold_for_us = order.unit_id.state == 'hold' and (
                    order.unit_id.customer_id == order.partner_id
                    or (not order.unit_id.customer_id and hold.sales_person_id == order.user_id))
                if order.unit_id.state != 'sale' and not on_hold_for_us:
                    raise ValidationError(_("%s is not for sale now.", order.unit_id.name))
            owner = order.unit_id.customer_id
            if owner and order.partner_id and owner != order.partner_id:
                raise ValidationError(_("Sorry, This Unit reserved before to %s", owner.name))
            if order.discount_request_id and order.discount_request_id.state not in ("approved", "rejected"):
                raise ValidationError(_("Sorry, There is a Discount Request Need to Approved"))

    def _move_opportunity_stage(self, flag):
        """Move the linked opportunity to the stage flagged for this step.

        The flags are added by real_estate_crm, which is optional.
        """
        if flag not in self.env['crm.stage']._fields:
            return
        stage = self.env['crm.stage'].search([(flag, '=', True)], limit=1)
        if stage and self.opportunity_id:
            self.opportunity_id.sudo().with_context(offer=True, real_estate_flow=True).stage_id = stage

    def get_formview_id(self, access_uid=None):
        """Orders of units open on the contract form wherever they are opened from."""
        if len(self) == 1 and self.unit_id:
            return self.env.ref('real_estate.sale_order_view_tree_inherit_crm').id
        return super().get_formview_id(access_uid=access_uid)

    def action_reserve_unit(self):
        """Create the reservation payment (draft) and put the unit on hold for the customer."""
        self.ensure_one()
        self._check_step(['real_estate.accounting_request_hold_approve', 'real_estate_security.group_manager'],
                         ['sales_reserve_approve'])
        self._check_unit_available()
        if self.hold_amount <= 0:
            raise ValidationError(_("Enter the reservation amount through the reservation request."))
        journal = self.env["account.journal"].search([
            ("type", "in", ["bank", "cash"]),
            ("company_id", "=", self.company_id.id),
            ("is_blank", "=", True),
        ], limit=1)
        if not journal:
            raise UserError(_('Please tick "Blank Journal" on the bank/cash journal used for reservations.'))
        self.unit_id.sudo().analytic_account_id.partner_id = self.partner_id
        # sudo: approved by sales operations, the draft payment is checked and posted by accounting
        self.env['account.payment'].sudo().create({
            'payment_type': 'inbound',
            'partner_type': 'customer',
            'pay_type': 'reservation',
            'partner_id': self.partner_id.id,
            'amount': self.hold_amount,
            'currency_id': (self.hold_currency_id or self.currency_id).id,
            'journal_id': journal.id,
            'so_id': self.id,
            'offer_id': self.id,
            'analytic_account_id': self.unit_id.analytic_account_id.id,
            'reservation_method_id': self.reservation_method_id.id,
        })
        self.sudo().write({'reserve': True, 'state': 'pending', 'reservation_date': fields.Datetime.now()})
        self.unit_id.sudo().write({'customer_id': self.partner_id.id, 'state': 'pending'})
        self._move_opportunity_stage('is_pending_reservation')

    def action_make_down_payment(self):
        """Invoice the contracting line(s) and mark the unit as contracted."""
        self._check_step(['real_estate.group_offer_downpayment'], ['draft', 'reservation'])
        for order in self:
            if not order.order_line:
                raise ValidationError(_("Must provide Sale line"))
            order._check_unit_available()
            order._check_plan_total()
            lines = order.order_line.filtered(lambda l: l.pay_type == 'contracting' and not l.install_inv_id)
            if not lines:
                raise UserError(_('The payment plan has no down payment line to invoice.'))
            if any(line.no_of_installements > 1 for line in lines):
                # a down payment paid in several times: one invoice, with its own due date, per payment
                order.calculate_sale_payment_plan()
                lines = order.order_line.filtered(lambda l: l.pay_type == 'contracting' and not l.install_inv_id)
            for line in lines:
                order._create_line_invoice(
                    line, invoice_date=fields.Date.context_today(self), date_temp=line.start_date)
            order.unit_id.sudo().analytic_account_id.partner_id = order.partner_id
            order.sudo().write({'reserve': True, 'state': 'down_payment'})
            order.unit_id.sudo().write({'customer_id': order.partner_id.id, 'state': 'contract'})
            order._move_opportunity_stage('is_downpayment')

    discount_amount = fields.Float("Amount", compute="unit_disc_amount", tracking=True)
    price_before_discount = fields.Float(
        "Price Before Discount", related="unit_id.list_price", tracking=True
    )
    price_disc_percentage = fields.Float("Disc Percentage")
    price_disc = fields.Float(
        "Discount Amount", tracking=True
    )

    @api.onchange('price_disc_percentage')
    def change_price_disc_percent(self):
        for rec in self:
            rec.price_disc = rec.currency_id.round(
                rec.price_disc_percentage * rec.unit_id.price_before_discount / 100)

    @api.onchange("price_disc")
    def change_price_disc(self):
        for rec in self:
            rec._onchange_payment_plan_id()
            rec.price_disc_percentage = (rec.price_disc / rec.unit_id.price_before_discount * 100) if rec.unit_id.price_before_discount > 0 else (rec.price_disc / 100)

    def unit_disc_amount(self):
        for rec in self:
            discount_amount = 0
            if rec.payment_plan_id.discount_type == "amount":
                discount_amount = rec.payment_plan_id.discount_amount
            elif rec.payment_plan_id.discount_type == "percentage":
                discount_amount = rec.payment_plan_id.discount_percentage * rec.unit_id.price_before_discount / 100
            rec.discount_amount = discount_amount

    def calculate_payment_plan(self):
        self._check_step(['real_estate_security.group_manager', 'real_estate.group_calculate_payment'],
                         ['draft', 'sent', 'reservation', 'down_payment'])
        self.calculate_sale_payment_plan()
        self.inv_calc_payment = True

    def calculate_sale_payment_plan(self):
        """Split every plan line into one line per installment, with its own due date."""
        self.ensure_one()
        lines = self.order_line
        if any(not line.start_date for line in lines):
            raise ValidationError(_("Please Add Start Date In Sale Order Line"))
        currency = self.currency_id
        order_lines = []
        install_seq = 1
        for line in lines.sorted(lambda l: (l.start_date, l.id)):
            common = {
                "value": line.value,
                "schedule_period": line.schedule_period,
                "duration": line.duration,
                "pay_type": line.pay_type,
                "name": line.name,
                "is_expense": False,
                "product_id": self.unit_id.product_variant_id.id,
                "product_uom_id": self.unit_id.uom_id.id,
                "product_utility_ids": line.product_utility_ids.id,
                "no_of_installements": 1,
                "product_uom_qty": 1,
                "stop_per": True,
                "recerv_unit": line.recerv_unit,
            }
            # an invoiced line is not split any more
            count = 1 if line.recerv_unit or line.install_inv_id else max(line.no_of_installements, 1)
            total = currency.round(line.unit_price * max(line.no_of_installements, 1))
            interest = currency.round(line.amount_percentage)
            unit_price = currency.round(total / count)
            unit_interest = currency.round(interest / count)
            for i in range(count):
                last = i == count - 1
                step = line.value * i
                offset = relativedelta(days=step) if line.schedule_period == "day" else relativedelta(months=step)
                order_lines.append(Command.create({
                    **common,
                    "percentage": line.percentage / count,
                    "interset": line.interset,
                    "start_date": line.start_date + offset,
                    "install_seq": str(install_seq) if line.pay_type == "installment" else False,
                    # the last installment absorbs the rounding so the schedule adds up to the price
                    "unit_price": currency.round(total - unit_price * (count - 1)) if last else unit_price,
                    "amount_percentage": currency.round(
                        interest - unit_interest * (count - 1)) if last else unit_interest,
                    "install_inv_id": line.install_inv_id.id,
                }))
                if line.pay_type == "installment":
                    install_seq += 1
        lines.with_context(real_estate_replan=True).unlink()
        self.order_line = order_lines
        for line in self.order_line.filtered('install_inv_id'):
            line.install_inv_id.sudo().sale_order_line = line

    def action_view_invoice_units(self):
        tree_view_id = self.env.ref("account.view_move_tree").id
        form_view_id = self.env.ref(
            "real_estate.account_invoice_groupby_inherit_sales"
        ).id
        return {
            "name": "Invoices",
            "domain": [("sale_order", "=", self.id)],
            "view_mode": "list,form",
            "view_id": tree_view_id,
            "views": [(tree_view_id, "list"), (form_view_id, "form")],
            "res_model": "account.move",
            "context": "{'move_type':'out_invoice'}",
            "type": "ir.actions.act_window",
            "target": "current",
        }

    @api.onchange("payment_plan_id")
    def onchange_payment_plan_id(self):
        if not self.payment_plan_id:
            return
        plan, price = self.payment_plan_id, self.unit_id.price_before_discount
        if plan.discount_type == 'amount':
            self.price_disc = plan.discount_amount
            self.price_disc_percentage = plan.discount_amount / price * 100 if price else 0
        else:
            self.price_disc_percentage = plan.discount_percentage
            self.price_disc = self.currency_id.round(price * plan.discount_percentage / 100)
        self._onchange_payment_plan_id()

    def _prepare_plan_line(self, plan_line, base, name, utility=False):
        """Order line for one line of a payment plan; ``base`` is the amount the plan is applied on."""
        count = max(plan_line.no_of_installements, 1)
        amount = plan_line.percentage * base / 100
        interest = amount * plan_line.line_interset / 100
        return {
            "percentage": plan_line.percentage,
            "value": plan_line.value,
            "schedule_period": plan_line.schedule_period,
            "duration": plan_line.duration,
            "pay_type": plan_line.pay_type,
            "name": name,
            "start_date": fields.Date.context_today(self),
            "product_id": self.unit_id.product_variant_id.id,
            "product_uom_id": self.unit_id.uom_id.id,
            "no_of_installements": count,
            # given explicitly: the default quantity (1) wins over the compute when the plan is applied by code
            "product_uom_qty": count,
            "is_expense": False,
            # interest of the whole line; unit_price already includes its share
            "amount_percentage": interest,
            "interset": plan_line.line_interset,
            "unit_price": (amount + interest) / count,
            "product_utility_ids": utility and utility.id,
            "recerv_unit": plan_line.pay_type == "reservation" and not utility,
        }

    def _onchange_payment_plan_id(self):
        order_lines = [Command.clear()]
        for line in self.payment_plan_id.payment_line_ids:
            order_lines.append(Command.create(
                self._prepare_plan_line(line, self.total_amount, self.unit_id.name)))
        for utility in self.unit_id.product_utility_ids.filtered(lambda u: not u.included_price):
            for line in utility.payment_plan_id.payment_line_ids:
                order_lines.append(Command.create(
                    self._prepare_plan_line(line, utility.price, utility.name.name, utility)))
        self.order_line = order_lines
        self.inv_calc_payment = False

    def _action_confirm(self):
        res = super()._action_confirm()
        for order in self.filtered('unit_id'):
            order.unit_id.analytic_account_id.partner_id = order.partner_id
            order.unit_id.sudo().write({
                'state': 'sold',
                'confirm_date': fields.Date.context_today(self),
                'customer_id': order.partner_id.id,
            })
            order._move_opportunity_stage('is_sold')
        return res

    @api.depends("unit_id", "unit_id.payment_plan_id")
    def get_unit_payment_plan_id(self):
        for rec in self:
            rec.unit_payment_plan_id = rec.unit_id.payment_plan_id.ids

    unit_delivery_date = fields.Date("Unit Delivery Date", tracking=True)
    check_ids = fields.One2many(
        comodel_name="account.payment",
        inverse_name="so_id",
        string="Payments",
        required=False,
    )
    checks_count = fields.Integer("Payments Count", compute="compute_checks_count", default=0)

    @api.depends("check_ids")
    def compute_checks_count(self):
        Payment = self.env["account.payment"]
        # the button stays hidden for users without access to the payments
        allowed = Payment.has_access("read")
        for rec in self:
            rec.checks_count = allowed and Payment.search_count(
                ["|", ("offer_id", "=", rec.id), ("so_id", "=", rec.id)]
            )

    def action_confirm_don_deal(self):
        self._check_step(['real_estate_security.group_so_confirm'], ['down_payment'])
        if self.unit_id and not self.inv_calc_payment:
            raise exceptions.ValidationError(
                _("You Should Click Calculate Payment Button First !!")
            )
        self._check_plan_total()
        self.action_create_installement()
        self.action_confirm()

    @api.model
    def default_get(self, fields):
        res = super(SaleOrderInherited, self).default_get(fields)
        res["pricelist_id"] = (
            self.env["product.pricelist"].sudo().search([], limit=1).id
        )
        return res

    def action_view_checks(self):
        return {
            "name": _("Payments"),
            "domain": ["|", ("so_id", "=", self.id), ("offer_id", "=", self.id)],
            "context": {
                "create": True,
            },
            "view_mode": "list,form",
            "res_model": "account.payment",
            "type": "ir.actions.act_window",
            "target": "current",
        }

    def sales_reserve_approve(self):
        self._check_step(['real_estate.sales_request_hold_approve'], ['request_reserve'])
        self._check_unit_available()
        self.sudo().state = "sales_reserve_approve"

    def action_reject_hold(self):
        """The reservation request is refused: the unit was not taken yet, it stays as it is."""
        self._check_step(['real_estate.sales_request_hold_approve', 'real_estate.accounting_request_hold_approve',
                          'real_estate_security.group_manager'], ['request_reserve', 'sales_reserve_approve'])
        self.sudo().write({'state': 'draft', 'request_reserve': False})

    def automate_unit_reservation(self):
        """Cancel the reservations not followed by a down payment in time.

        A unit already paid for goes under review (the reservation has to be refunded), any other is for sale again.
        """
        offers = self.sudo().search([
            ('state', 'in', ('pending', 'reservation')), ('unreserve_date', '<=', fields.Datetime.now())])
        for offer in offers:
            paid = offer.state == 'reservation'
            unit = offer.unit_id.sudo()
            offer._action_cancel()
            if paid and not unit.customer_id:
                unit.state = 'under_review'
            offer.message_post(body=_('Reservation cancelled automatically: its period is over.'))
        self.env['product.request']._release_expired_holds()
