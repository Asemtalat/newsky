from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, new_test_user, tagged

from . import test_contract_cycle


@tagged('post_install', '-at_install')
class TestApprovals(test_contract_cycle.TestContractCycle):
    """Nobody jumps over an approval, whatever the way: button, direct call or written value."""
    allow_inherited_tests_method = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        sales = 'real_estate_security.group_user,sales_team.group_sale_salesman_all_leads,real_estate.sales_group_unit_all'
        cls.salesman = new_test_user(cls.env, 'ap_sales', groups=sales)
        cls.manager = new_test_user(
            cls.env, 'ap_manager', groups=sales + ',real_estate_security.group_sales_team_manager_menu')
        cls.cashier = new_test_user(cls.env, 'ap_acc', groups='account.group_account_invoice')

    def _sales_offer(self, partner=None, unit=None):
        form = Form(self.env['sale.order'].with_user(self.salesman),
                    view='real_estate.sale_order_view_tree_inherit_crm')
        form.unit_id, form.partner_id = unit or self.unit, partner or self.customer
        form.payment_plan_id = self.plan
        return form.save()

    def _request(self, order, amount=20000):
        self.env['reserve.request.wizard'].with_env(order.env).create({
            'offer_id': order.id, 'unit_id': order.unit_id.id, 'amount': amount}).confirm()

    def test_salesman_requests_and_managers_are_told(self):
        order = self._sales_offer()
        self._request(order)
        self.assertEqual(order.state, 'request_reserve')
        self.assertIn(self.manager, order.sudo().activity_ids.user_id)
        order.with_user(self.env.user).action_reject_hold()
        self.assertEqual((order.state, self.unit.state), ('draft', 'sale'))

    def test_salesman_cannot_approve(self):
        order = self._sales_offer()
        for step in ('action_make_down_payment', 'action_confirm_don_deal', 'action_confirm',
                     'action_create_sale_installement', 'calculate_payment_plan'):
            with self.subTest(step), self.assertRaises(AccessError):
                getattr(order, step)()
        for state in ('sales_reserve_approve', 'reservation', 'down_payment', 'sale'):
            with self.subTest(state), self.assertRaises(AccessError):
                order.write({'state': state})
        self._request(order)
        for step in ('sales_reserve_approve', 'action_reserve_unit', 'action_reject_hold'):
            with self.subTest(step), self.assertRaises(AccessError):
                getattr(order, step)()
        self.assertEqual(self.unit.state, 'sale')

    def test_steps_in_order(self):
        order = self._create_offer()
        with self.assertRaises(UserError):
            order.action_reserve_unit()
        self._reserve(order)
        with self.assertRaises(UserError):
            order.action_reserve_unit()
        with self.assertRaises(UserError):
            order.action_cancel()

    def test_contract_cancellation_needs_its_approvals(self):
        order = self._create_offer()
        self._reserve(order)
        mine = order.with_user(self.salesman)
        for step in ('action_sales_director_cancel', 'action_accounting_approve', 'action_cfo_approve_upgrade',
                     'action_rufus_cancel'):
            with self.subTest(step), self.assertRaises(AccessError):
                getattr(mine, step)()

    def test_discount_limits(self):
        order = self._create_offer()
        Request = self.env['discount.request']
        for vals in ({'discount_type': 'percent', 'discount_percentage': 150},
                     {'discount_type': 'percent', 'discount_percentage': 100},
                     {'discount_type': 'amount', 'discount_amount': -1000},
                     {'discount_type': 'amount', 'discount_amount': 0}):
            with self.subTest(vals), self.assertRaises(ValidationError):
                Request.create({'offer_id': order.id, 'unit_id': self.unit.id, **vals})
        with self.assertRaises(ValidationError):
            self.unit.write({'apply_discount': True, 'discount_type': 'amount', 'discount_amount': -5})

    def test_discount_approvals(self):
        order = self._sales_offer()
        request = self.env['discount.request'].with_user(self.salesman).create({
            'offer_id': order.id, 'unit_id': self.unit.id, 'discount_type': 'percent', 'discount_percentage': 10})
        price = self.unit.list_price
        for step in ('action_first_approve', 'action_second_approval', 'action_approved', 'action_reject'):
            with self.subTest(step), self.assertRaises(AccessError):
                getattr(request, step)()
        with self.assertRaises(AccessError):
            request.state = 'approved'
        request = request.with_user(self.env.user)
        with self.assertRaises(UserError):
            request.action_approved()
        request.action_first_approve()
        with self.assertRaises(UserError):
            request.with_user(self.salesman).discount_percentage = 60
        request.action_second_approval()
        request.action_approved()
        self.assertAlmostEqual(self.unit.list_price, price * .9, 2)

    def test_salesman_types_no_discount(self):
        order = self._sales_offer()
        with self.assertRaises(ValidationError):
            order.price_disc = 500000

    def test_unit_sold_once(self):
        first, second = self._create_offer(), self._create_offer()
        self._reserve(first)
        with self.assertRaises(ValidationError):
            self._request(second)
        with self.assertRaises(ValidationError):
            second.action_make_down_payment()
        self.unit.with_user(self.env.user).state = 'blocked'
        other = self._create_unit('102')
        order = self._create_offer(unit=other)
        other.state = 'blocked'
        with self.assertRaises(ValidationError):
            self._request(order)

    def test_reservation_needs_an_amount(self):
        order = self._create_offer()
        order.sudo().state = 'sales_reserve_approve'
        with self.assertRaises(ValidationError):
            order.action_reserve_unit()

    def test_reserved_unit_is_not_released_by_hand(self):
        self._reserve(self._create_offer())
        with self.assertRaises(UserError):
            self.unit.action_back_to_sale_product()

    def test_hold_expires(self):
        request = self.env['product.request'].create({
            'product_id': self.unit.id, 'customer_id': self.customer.id, 'hold_reason': 'x', 'hold_days': 2})
        with self.assertRaises(AccessError):
            request.with_user(self.salesman).sudo(False).action_approve_request()
        request.action_approve_request()
        self.env['sale.order'].automate_unit_reservation()
        self.assertEqual(self.unit.state, 'hold')
        self.unit.hold_date = fields.Date.today() - timedelta(days=3)
        self.env['sale.order'].automate_unit_reservation()
        self.assertEqual((self.unit.state, self.unit.customer_id.id), ('sale', False))

    def test_reference_data_is_read_only(self):
        for record in (self.plan, self.plan.payment_line_ids[0], self.project, self.building, self.floor):
            mine = record.with_user(self.salesman)
            self.assertTrue(mine.has_access('read'), record)
            self.assertFalse(mine.has_access('write') or mine.has_access('unlink'), record)
            self.assertTrue(record.has_access('write'), record)

    def test_eoi_is_validated_once(self):
        eoi = self.env['arch.eoi.request'].create({
            'partner_id': self.customer.id, 'project_id': self.project.id, 'amount': 1000,
            'journal_id': self.bank.id})
        with self.assertRaises(AccessError):
            eoi.with_user(self.salesman).action_validate()
        eoi.action_validate()
        with self.assertRaises(UserError):
            eoi.action_validate()
        self.assertEqual(self.env['account.payment'].search_count([
            ('partner_id', '=', self.customer.id), ('pay_type', '=', 'eoi')]), 1)
