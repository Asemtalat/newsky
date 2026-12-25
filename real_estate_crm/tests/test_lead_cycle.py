from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import Form, new_test_user, tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@tagged('post_install', '-at_install')
class TestLeadCycle(AccountTestInvoicingCommon):

    @classmethod
    def get_default_groups(cls):
        groups = super().get_default_groups()
        for xmlid in ('real_estate.group_unit_create_edit', 'real_estate.sales_group_update_price',
                      'real_estate.can_create_vendor', 'real_estate_security.group_manager',
                      'sales_team.group_sale_manager'):
            groups |= cls.env.ref(xmlid)
        return groups

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_data['default_journal_bank'].is_blank = True
        cls.salesman = new_test_user(
            cls.env, 'unit_salesman', groups='real_estate_security.group_user,real_estate_security.group_sales_user_menu')
        cls.operation = new_test_user(
            cls.env, 'unit_operation',
            groups='real_estate_security.group_manager,account.group_account_invoice,real_estate.group_offer_downpayment')
        cls.customer = cls.env['res.partner'].create({
            'name': 'Buyer', 'mobile': '01000000003', 'user_id': cls.salesman.id})
        cls.project = cls.env['real.estate.project'].create({
            'name': 'P2', 'code': 'P2', 'eoi_amount': 5000,
            'property_account_receivable_id': cls.company_data['default_account_receivable'].id,
            'eoi_account_id': cls.company_data['default_account_deferred_revenue'].id,
        })
        cls.unit = cls.env['product.template'].create({
            'name': 'x', 'type': 'service', 'is_residential': True, 're_project_id': cls.project.id,
            'unit_code': '7', 'state': 'sale', 'total_Area': 100, 'meter_price': 10000,
        })
        cls.plan = cls.env['payment.plan'].create({'name': 'Cash', 'payment_line_ids': [
            Command.create({'pay_type': 'contracting', 'percentage': 100, 'value': 0, 'schedule_period': 'month'})]})
        cls.stage_pending = cls.env['crm.stage'].create({'name': 'Pending', 'is_pending_reservation': True})
        cls.stage_down = cls.env['crm.stage'].create({'name': 'Down', 'is_downpayment': True})

    def _create_lead(self, **vals):
        return self.env['crm.lead'].with_user(self.salesman).create({
            'name': 'Lead', 'type': 'opportunity', 'partner_id': self.customer.id, 'mobile': '01000000003',
            'project_id': self.project.id, 'unit_id': self.unit.id, **vals})

    def test_salesman_flow(self):
        lead = self._create_lead()
        with self.assertRaises(ValidationError):
            lead.stage_id = self.stage_down
        action = lead.action_new_quotation()
        form = Form(self.env['sale.order'].with_user(self.salesman).with_context(**action['context']),
                    view='real_estate.sale_order_view_tree_inherit_crm')
        self.assertEqual(form.unit_id, self.unit)
        form.payment_plan_id = self.plan
        order = form.save()
        self.assertEqual(order.opportunity_id, lead)
        self.assertEqual(order.amount_total, 1000000)
        self.env['reserve.request.wizard'].with_user(self.salesman).create({
            'offer_id': order.id, 'unit_id': self.unit.id, 'amount': 6000}).confirm()
        self.assertEqual(order.state, 'request_reserve')

        order = order.with_user(self.operation)
        order.sales_reserve_approve()
        order.action_reserve_unit()
        self.assertEqual(lead.stage_id, self.stage_pending)
        self.env['account.payment'].with_user(self.operation).search([('so_id', '=', order.id)]).action_post()
        self.assertEqual(order.state, 'reservation')
        order.action_make_down_payment()
        self.assertEqual(lead.stage_id, self.stage_down)
        self.assertEqual(self.unit.state, 'contract')

        invoice = order.sudo().order_line.install_inv_id
        invoice.action_post()
        self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=invoice.ids).create({})._create_payments()
        self.assertEqual(self.unit.state, 'deal')
        self.assertEqual(lead.stage_id, self.env.ref('real_estate_crm.stage_done_deal'))

    def test_salesman_sees_own_leads_only(self):
        mine = self._create_lead()
        other = self.env['crm.lead'].sudo().create({'name': 'Other', 'type': 'opportunity', 'user_id': self.operation.id})
        second = self.env['crm.lead'].sudo().create({
            'name': 'Shared', 'type': 'opportunity', 'user_id': self.operation.id, 'sale_person2_id': self.salesman.id})
        found = self.env['crm.lead'].with_user(self.salesman).search([('id', 'in', (mine + other + second).ids)])
        self.assertEqual(found, mine + second)

    def test_duplicate_number(self):
        lead = self.env['crm.lead'].create({'name': 'A', 'type': 'lead', 'mobile': '01000000099'})
        with self.assertRaises(ValidationError):
            self.env['crm.lead'].create({'name': 'B', 'type': 'lead', 'mobile': '+201000000099'})
        lead.mobile = '01000000098'

    def test_unit_search(self):
        lead = self._create_lead(unit_id=False, price_max=1500000)
        action = lead.action_unit_search()
        wizard = Form(self.env[action['res_model']].with_user(self.salesman).with_context(**action['context'])).save()
        wizard.unit_ids.filtered(lambda l: l.unit_id == self.unit).is_select = True
        wizard.confirm()
        self.assertEqual(lead.unit_id, self.unit)

    def test_eoi(self):
        lead = self._create_lead()
        action = lead.create_eoi_request()
        eoi = self.env['arch.eoi.request'].with_context(**action['context']).create({
            'partner_id': self.customer.id, 'project_id': self.project.id, 'amount': 5000})
        self.assertTrue(eoi.name.startswith('EOI'))
        eoi.action_validate()

    def test_discount_request(self):
        order = self.env['sale.order'].create({
            'partner_id': self.customer.id, 'unit_id': self.unit.id, 'payment_plan_id': self.plan.id})
        self.env['discount.request.wizard'].create({
            'offer_id': order.id, 'unit_id': self.unit.id, 'discount_type': 'percent', 'discount_percentage': 10,
        }).confirm()
        order.discount_request_id.action_first_approve()
        order.discount_request_id.action_second_approval()
        order.discount_request_id.action_approved()
        self.assertEqual(self.unit.list_price, 900000)
        self.assertEqual(order.amount_total, 900000)

    def test_read_every_field_of_the_forms(self):
        lead = self._create_lead()
        order = self.env['sale.order'].create({
            'partner_id': self.customer.id, 'unit_id': self.unit.id, 'payment_plan_id': self.plan.id,
            'opportunity_id': lead.id})
        for records, view in (
            (order, 'real_estate.sale_order_view_tree_inherit_crm'), (order, 'real_estate.sale_order_view_tree2'),
            (lead, 'crm.crm_lead_view_form'), (lead, 'crm.crm_case_tree_view_oppor'),
            (self.unit, 'product.product_template_only_form_view'),
            (self.unit, 'real_estate.product_template_tree_view_inherit'),
            (self.project, None), (self.customer, None),
        ):
            view = self.env.ref(view) if view else self.env['ir.ui.view'].browse()
            model = records.sudo()
            arch = model.get_views([(view.id, view.type or 'form')])
            model.read(arch['models'][model._name]['fields'])
