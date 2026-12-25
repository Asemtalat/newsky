from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import Form, new_test_user, tagged

from . import test_contract_cycle


@tagged('post_install', '-at_install')
class TestContractDetails(test_contract_cycle.TestContractCycle):
    allow_inherited_tests_method = False

    def _plan(self, *lines, **vals):
        return self.env['payment.plan'].create({
            'name': 'Special', **vals,
            'payment_line_ids': [Command.create({'value': 1, 'schedule_period': 'month', **line}) for line in lines]})

    def _invoices(self, order):
        return self.env['account.move'].search([('sale_order', '=', order.id)], order='invoice_date_due, id')

    def test_down_payment_in_several_times(self):
        self.plan = self._plan(
            {'pay_type': 'contracting', 'percentage': 20, 'no_of_installements': 2, 'duration': 'monthly'},
            {'pay_type': 'installment', 'percentage': 80, 'no_of_installements': 4, 'duration': 'monthly'})
        order = self._create_offer()
        self._reserve(order)
        order.action_make_down_payment()
        order.calculate_payment_plan()
        order.action_confirm_don_deal()
        invoices = self._invoices(order)
        self.assertEqual(len(invoices), 6)
        self.assertAlmostEqual(sum(invoices.mapped('amount_total')), 1000000, 2)
        down = invoices.filtered(lambda m: m.pay_type == 'contracting')
        self.assertEqual(down.mapped('amount_total'), [100000, 100000])
        self.assertEqual(down.mapped('invoice_date_due'), [self.today, self.today + relativedelta(months=1)])
        self.assertEqual(len(order.order_line.install_inv_id), 6)

    def test_reservation_line_is_invoiced(self):
        """The ledger of the customer is balanced once the reservation and the installments are paid."""
        self.plan = self._plan(
            {'pay_type': 'reservation', 'percentage': 2}, {'pay_type': 'contracting', 'percentage': 8},
            {'pay_type': 'installment', 'percentage': 90, 'no_of_installements': 3, 'duration': 'monthly'})
        order = self._create_offer()
        self._contract(order)
        invoices = self._invoices(order)
        self.assertAlmostEqual(sum(invoices.mapped('amount_total')), 1000000, 2)
        self.assertEqual(invoices.filtered(lambda m: m.pay_type == 'reservation').amount_total, 20000)

    def test_utility_has_its_own_accounts(self):
        receivable = self.company_data['default_account_receivable'].copy()
        utility = self.env['utility.utility'].create({
            'name': 'Club', 'account_id': self.company_data['default_account_expense'].id,
            'receivable_account_id': receivable.id, 'journal_id': self.company_data['default_journal_sale'].id})
        self.env['product.utility'].create({
            'name': utility.id, 'price': 50000, 'product_id': self.unit.id,
            'payment_plan_id': self._plan({'pay_type': 'contracting', 'percentage': 100}).id})
        order = self._create_offer()
        self.assertAlmostEqual(order.amount_total, 1135000, 2)
        self._contract(order)
        invoice = self._invoices(order).filtered('utility_invoice')
        self.assertEqual(invoice.amount_total, 50000)
        self.assertEqual(invoice.invoice_line_ids.account_id, self.company_data['default_account_expense'])
        self.assertEqual(invoice.line_ids.filtered(lambda l: l.display_type == 'payment_term').account_id, receivable)

    def test_plan_discount(self):
        self.plan = self._plan({'pay_type': 'contracting', 'percentage': 100},
                               discount_type='amount', discount_amount=30000)
        order = self._create_offer()
        self.assertEqual((order.price_disc, order.total_amount, order.amount_total), (30000, 970000, 970000))
        self.plan = self._plan({'pay_type': 'contracting', 'percentage': 100},
                               discount_type='percentage', discount_percentage=5)
        order = self._create_offer()
        self.assertEqual((order.price_disc, order.amount_total), (50000, 950000))

    def test_plan_must_match_the_price(self):
        order = self._create_offer()
        self._reserve(order)
        self.unit.meter_price = 11000
        with self.assertRaises(UserError):
            order.action_make_down_payment()
        order._onchange_payment_plan_id()
        order.action_make_down_payment()
        self.assertEqual(self._invoices(order).amount_total, 110000)

    def test_discount_request_belongs_to_the_offer(self):
        order = self._create_offer()
        self.env['discount.request.wizard'].create({
            'offer_id': order.id, 'unit_id': self.unit.id, 'discount_type': 'percent',
            'discount_percentage': 10}).confirm()
        with self.assertRaises(UserError):
            order._check_unit_available()
        order.discount_request_id.action_first_approve()
        order.discount_request_id.action_second_approval()
        order.discount_request_id.action_approved()
        self.assertAlmostEqual(order.total_amount, 900000, 2)
        self.assertAlmostEqual(order.amount_total, 976500, 2)
        order._check_plan_total()
        order.action_cancel()
        self.assertAlmostEqual(self.unit.list_price, 1000000, 2)

    def test_invoiced_installment_is_locked(self):
        order = self._create_offer()
        self._contract(order)
        line = order.order_line[-1]
        with self.assertRaises(UserError):
            line.unit_price = 5
        with self.assertRaises(UserError):
            line.start_date += timedelta(days=1)
        line.write({'unit_price': line.unit_price, 'start_date': str(line.start_date)})
        with self.assertRaises(UserError):
            order.order_line = [Command.delete(line.id)]

    def test_cancelled_contract_cannot_restart(self):
        order = self._create_offer()
        self._contract(order)
        order._action_cancel()
        with self.assertRaises(UserError):
            order.action_draft()
        copy = order.copy()
        self.assertFalse(copy.hold_amount or copy.reservation_date or copy.order_line.install_inv_id)

    def test_cancelled_offer_starts_over(self):
        order = self._create_offer()
        self.env['reserve.request.wizard'].create({
            'offer_id': order.id, 'unit_id': self.unit.id, 'amount': 20000}).confirm()
        order.sales_reserve_approve()
        order.action_reserve_unit()
        payment = self.env['account.payment'].search([('so_id', '=', order.id)])
        order.action_cancel()
        self.assertEqual(payment.state, 'canceled')
        self.assertEqual(self.unit.state, 'sale')
        order.action_draft()
        self.assertFalse(order.reserve)
        self._contract(order)
        self.assertEqual(order.state, 'sale')

    def test_cancellation_penalty(self):
        order = self._create_offer()
        self._contract(order)
        self.product_a.is_penalty = True
        order.write({'penalty_id': self.product_a.id, 'penalty_type': 'percentage', 'penalty_percentage': 1})
        self._invoices(order)[0].action_post()
        order._action_cancel()
        penalty = order.cancellation_penalty_invoice_id
        self.assertEqual((penalty.state, penalty.pay_type, penalty.amount_total), ('draft', 'penalties', 10850))

    def test_old_invoice_does_not_take_the_unit_back(self):
        order = self._create_offer()
        self._contract(order)
        old = self._invoices(order)[0]
        order._action_cancel()
        self.unit.convert_to_available()
        self._reserve(self._create_offer(self.other_customer))
        old.button_draft()
        old.action_post()
        self.assertEqual(self.unit.customer_id, self.other_customer)
        self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=old.ids).create({})._create_payments()
        self.assertEqual(self.unit.state, 'booked')

    def test_reservation_expires(self):
        self.unit.reserve_days_no = 7
        order = self._create_offer()
        self._reserve(order)
        order.automate_unit_reservation()
        self.assertEqual(order.state, 'reservation')
        order.reservation_date -= timedelta(days=8)
        order.automate_unit_reservation()
        self.assertEqual((order.state, self.unit.state), ('cancel', 'under_review'))
        self.assertFalse(self.unit.customer_id)

    def test_refuse_cancellation(self):
        order = self._create_offer()
        self._contract(order)
        self.env.flush_all()  # each step is a request of its own
        self.env['cancel.reason.wizard'].create({'sale_order_id': order.id}).confirm()
        order.action_sales_director_cancel()
        order.action_rufus_cancel()
        self.assertEqual((order.state, self.unit.state), ('sale', 'sold'))

    def test_only_available_units_on_hold(self):
        request = self.env['product.request'].create({
            'product_id': self.unit.id, 'customer_id': self.customer.id, 'hold_reason': 'x'})
        request.action_approve_request()
        self.assertEqual(self.unit.state, 'hold')
        order = self._create_offer()
        self._contract(order)
        with self.assertRaises(UserError):
            request.copy().action_approve_request()

    def test_delivery_entries(self):
        order = self._create_offer()
        self._contract(order)
        self._invoices(order).filtered(lambda m: m.pay_type == 'delivery').button_cancel()
        Account = self.env['account.account']
        accounts = {
            name: Account.create({'name': name, 'code': f'RE{i:03}', 'account_type': kind})
            for i, (name, kind) in enumerate([
                ('revenue', 'income'), ('cost', 'expense'), ('wip', 'asset_current'), ('stock', 'asset_current')])}
        costing = self.company_data['default_account_expense']
        costing.is_costing = True
        journal = self.company_data['default_journal_misc']
        self.project.write({
            'journal_id': journal.id, 'credit_account_id': accounts['revenue'].id, 'cost_journal_id': journal.id,
            'cost_credit_account_id': accounts['cost'].id, 'cost_debit_account_id': accounts['wip'].id,
            'property_stock_valuation_account_id': accounts['stock'].id})
        other = self.company_data['default_account_revenue']
        analytic = {str(self.project.analytic_account_id.id): 100}
        self.env['account.move'].create({'line_ids': [
            Command.create({'account_id': costing.id, 'debit': 300000, 'analytic_distribution': analytic}),
            Command.create({'account_id': accounts['wip'].id, 'debit': 200000}),
            Command.create({'account_id': other.id, 'credit': 500000})]})._post()
        self.unit.with_context(active_domain=[('id', '=', self.unit.id)]).create_accounting_entry()
        self.assertTrue(self.unit.unit_deleivery)
        self.assertEqual(self.unit.project_unit_cost, 300000)
        revenue = self.unit.move_ids.line_ids.filtered(lambda l: l.account_id == accounts['revenue'])
        self.assertAlmostEqual(revenue.credit, 1035000, 2)

    def test_roles(self):
        """Every step is done by a user holding only the rights of that step."""
        sales = 'real_estate_security.group_user,sales_team.group_sale_salesman_all_leads,real_estate.sales_group_unit_all'
        salesman = new_test_user(self.env, 're_sales', groups=sales + ',real_estate.group_unit_hold_request')
        director = new_test_user(self.env, 're_director', groups=sales + ',real_estate.sales_request_hold_approve,sales_team.group_sale_manager')
        operations = new_test_user(self.env, 're_ops', groups=(
            sales + ',real_estate.accounting_request_hold_approve,real_estate.group_offer_downpayment,'
            'real_estate.group_calculate_payment,real_estate_security.group_so_confirm'))
        accountant = new_test_user(self.env, 're_acc', groups='account.group_account_invoice,sales_team.group_sale_salesman_all_leads')
        cfo = new_test_user(self.env, 're_cfo', groups='account.group_account_manager,real_estate.group_cfo_director,sales_team.group_sale_salesman_all_leads')
        view = 'real_estate.sale_order_view_tree_inherit_crm'
        form = Form(self.env['sale.order'].with_user(salesman), view=view)
        form.unit_id, form.partner_id, form.payment_plan_id = self.unit, self.customer, self.plan
        order = form.save()
        self.env['reserve.request.wizard'].with_user(salesman).create({
            'offer_id': order.id, 'unit_id': self.unit.id, 'amount': 20000}).confirm()
        order.with_user(director).sales_reserve_approve()
        order.with_user(operations).action_reserve_unit()
        self.env['account.payment'].with_user(accountant).search([('so_id', '=', order.id)]).action_post()
        self.assertEqual(order.state, 'reservation')
        order.with_user(operations).action_make_down_payment()
        order.with_user(operations).calculate_payment_plan()
        order.with_user(operations).action_confirm_don_deal()
        self.assertEqual((order.state, self.unit.state), ('sale', 'sold'))
        invoices = self.env['account.move'].with_user(accountant).search([('sale_order', '=', order.id)], order='invoice_date_due, id')
        invoices[0].action_post()
        self.env['account.payment.register'].with_user(accountant).with_context(
            active_model='account.move', active_ids=invoices[0].ids).create({})._create_payments()
        for user in (salesman, director, operations, accountant, cfo):
            Form(order.with_user(user), view=view)
            Form(order.with_user(user), view='customers_care.contract_form_view')
        self.env['cancel.reason.wizard'].with_user(salesman).create({'sale_order_id': order.id}).confirm()
        order.with_user(director).action_sales_director_cancel()
        order.with_user(accountant).action_accounting_approve()
        order.with_user(cfo).action_cfo_approve_upgrade()
        self.assertEqual((order.state, self.unit.state), ('cancel', 'under_review'))
        self.unit.convert_to_available()
        self.env['product.request'].with_user(salesman).create({
            'product_id': self.unit.id, 'customer_id': self.other_customer.id, 'hold_reason': 'x'}).close_dialog()
        self.assertEqual(self.unit.customer_id, self.other_customer)

    def test_pdf_reports(self):
        order = self._create_offer()
        self.customer.mobile = '+201000000001'
        html = self.env['ir.actions.report']._render_qweb_html('real_estate.reservation_template_custom', order.ids)[0]
        self.assertIn('+201000000001', html.decode())
