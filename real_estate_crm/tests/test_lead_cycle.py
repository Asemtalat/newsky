import json

from odoo import Command
from odoo.exceptions import UserError, ValidationError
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
        cls.stage_pending = cls.env.ref('real_estate_crm.stage_pending_reservation')
        cls.stage_down = cls.env.ref('real_estate_crm.stage_down_payment')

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

    def _unit(self, code, price, **vals):
        return self.env['product.template'].create({
            'name': code, 'type': 'service', 'is_residential': True, 're_project_id': self.project.id,
            'unit_code': code, 'state': 'sale', 'total_Area': 100, 'meter_price': price / 100, **vals})

    def test_suggested_units(self):
        cheap, dear = self._unit('8', 900000), self._unit('9', 3000000)
        held = self._unit('10', 950000, state='hold')
        lead = self._create_lead(unit_id=False, price_min=800000, price_max=1200000)
        self.assertEqual(lead.suggested_unit_ids.ids, (cheap + self.unit).ids)
        self.assertTrue(lead.suggested_exact)
        self.assertNotIn(held, lead.suggested_unit_ids)
        # nothing fits: the closest price comes, and the lead says it is not an exact match
        lead.write({'price_min': 5000000, 'price_max': 6000000})
        self.assertFalse(lead.suggested_exact)
        self.assertIn(dear, lead.suggested_unit_ids)
        cheap.with_user(self.salesman).with_context(suggest_lead_id=lead.id).action_lead_choose()
        self.assertEqual(lead.unit_id, cheap)

    def test_reserve_from_lead(self):
        """A new name on a lead ends as a customer, an offer, a payment and a reserved unit."""
        # no journal is ticked for the reservations: the first bank one is used
        self.env['account.journal'].search([]).is_blank = False
        lead = self._create_lead(
            partner_id=False, contact_name='New Buyer', type='lead', mobile='01000000077', unit_id=False)
        self.assertEqual(lead.reservation_journey['steps'][0]['state'], 'current')
        action = self.unit.with_user(self.salesman).with_context(suggest_lead_id=lead.id).action_lead_reserve()
        form = Form(self.env['lead.reserve.wizard'].with_user(self.salesman).with_context(**action['context']))
        self.assertEqual(form.unit_id, self.unit)
        self.assertEqual(form.amount, 5000)
        form.payment_plan_id = self.plan
        form.amount = 7000
        form.save().action_reserve()

        order = lead.reservation_order_id
        self.assertEqual(lead.type, 'opportunity')
        self.assertEqual(lead.partner_id.name, 'New Buyer')
        self.assertRecordValues(order, [{
            'state': 'request_reserve', 'unit_id': self.unit.id, 'partner_id': lead.partner_id.id,
            'hold_amount': 7000, 'amount_total': 1000000}])
        with self.assertRaises(UserError):
            lead.action_reserve_unit()
        self.assertFalse(self.unit._without_reservation_request(), "not suggested to another customer")

        order = order.with_user(self.operation)
        order.sales_reserve_approve()
        order.action_reserve_unit()
        payment = self.env['account.payment'].search([('so_id', '=', order.id)])
        self.assertRecordValues(payment, [{'state': 'draft', 'amount': 7000, 'unit_id': self.unit.id}])
        payment.with_user(self.operation).action_post()
        self.assertEqual(self.unit.state, 'booked')
        self.assertEqual(self.unit.current_order_id, order)
        self.assertEqual(lead.stage_id, self.env.ref('real_estate_crm.stage_reserved'))
        lead.invalidate_recordset(['reservation_journey'])
        states = {step['key']: step['state'] for step in lead.reservation_journey['steps']}
        self.assertEqual((states['payment'], states['down']), ('done', 'current'))
        tiles = {tile['key']: tile['value'] for tile in lead.partner_id.customer_tiles}
        self.assertEqual((tiles['units'], tiles['value'], tiles['paid']), (1, 1000000, 7000))
        with self.assertRaises(UserError):
            self.unit.with_user(self.env.user).action_block_product()

    def test_inventory(self):
        self._unit('11', 900000, state='hold')
        inventory = self.project.inventory
        self.assertEqual((inventory['total'], inventory['value']), (2, 1900000))
        self.assertEqual({s['key']: s['count'] for s in inventory['segments']}, {'sale': 1, 'hold': 1})
        self.assertEqual(self.env['product.template'].search_count(inventory['segments'][0]['domain']), 1)
        json.dumps(inventory)
