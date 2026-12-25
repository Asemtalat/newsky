from ast import literal_eval

from dateutil.relativedelta import relativedelta

from odoo import Command, fields
from odoo.exceptions import ValidationError
from odoo.tests import Form, tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@tagged('post_install', '-at_install')
class TestContractCycle(AccountTestInvoicingCommon):
    """Offer -> reservation -> down payment -> contract -> collection -> cancellation of a unit."""

    @classmethod
    def get_default_groups(cls):
        groups = super().get_default_groups()
        for xmlid in ('real_estate.group_unit_create_edit', 'real_estate.sales_group_update_price',
                      'real_estate.can_create_vendor', 'real_estate_security.group_manager',
                      'real_estate.group_cfo_director'):
            groups |= cls.env.ref(xmlid)
        return groups

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.today = fields.Date.today()
        cls.bank = cls.company_data['default_journal_bank']
        cls.bank.is_blank = True
        cls.customer = cls.env['res.partner'].create({'name': 'Customer A', 'phone': '01000000001'})
        cls.other_customer = cls.env['res.partner'].create({'name': 'Customer B', 'phone': '01000000002'})
        cls.project = cls.env['real.estate.project'].create({
            'name': 'P1', 'code': 'P1',
            'property_account_receivable_id': cls.company_data['default_account_receivable'].id,
        })
        cls.building = cls.env['project.building'].create({'code': 'B1', 'project_id': cls.project.id})
        cls.floor = cls.env['building.floor'].create({'name': 'F1', 'code': '1', 'building_id': cls.building.id})
        # 10% down payment, 5% delivery, 85% over 7 monthly installments with 10% interest
        cls.plan = cls.env['payment.plan'].create({
            'name': 'Plan',
            'payment_line_ids': [
                Command.create({'pay_type': 'contracting', 'percentage': 10, 'value': 0, 'schedule_period': 'month'}),
                Command.create({'pay_type': 'installment', 'percentage': 85, 'no_of_installements': 7, 'value': 1,
                                'duration': 'monthly', 'schedule_period': 'month', 'line_interset': 10}),
                Command.create({'pay_type': 'delivery', 'percentage': 5, 'value': 0, 'schedule_period': 'month'}),
            ],
        })
        cls.unit = cls._create_unit('101')

    @classmethod
    def _create_unit(cls, code):
        return cls.env['product.template'].create({
            'name': 'x', 'type': 'service', 'is_residential': True,
            're_project_id': cls.project.id, 'building_code': cls.building.id, 'floor': cls.floor.id,
            'unit_code': code, 'state': 'sale', 'total_Area': 100, 'meter_price': 10000,
            'taxes_id': [Command.set(cls.company_data['default_tax_sale'].ids)],
        })

    def _create_offer(self, partner=None, unit=None):
        form = Form(self.env['sale.order'], view='real_estate.sale_order_view_tree_inherit_crm')
        form.unit_id = unit or self.unit
        form.partner_id = partner or self.customer
        form.payment_plan_id = self.plan
        return form.save()

    def _reserve(self, order, amount=20000):
        self.env['reserve.request.wizard'].create({
            'offer_id': order.id, 'unit_id': order.unit_id.id, 'amount': amount}).confirm()
        order.sales_reserve_approve()
        order.action_reserve_unit()
        payment = self.env['account.payment'].search([('so_id', '=', order.id)])
        payment.action_post()
        return payment

    def _contract(self, order):
        self._reserve(order)
        order.action_make_down_payment()
        order.calculate_payment_plan()
        order.action_confirm_don_deal()

    def test_units_screen_lists_units_only(self):
        product = self.env['product.template'].create({'name': 'Cement'})
        interest = self.env.ref('real_estate.product_product_19_bom').product_tmpl_id
        action = self.env['ir.actions.act_window']._for_xml_id('real_estate.unit_template_action')
        listed = self.env['product.template'].search(literal_eval(action['domain']))
        self.assertIn(self.unit, listed)
        self.assertFalse(listed & (product | interest))

    def test_unit_price_and_code(self):
        self.assertEqual(self.unit.name, 'P1-B1-1-101')
        self.assertEqual(self.unit.list_price, 1000000)
        self.assertTrue(self.unit.analytic_account_id)
        with self.assertRaises(ValidationError):
            self._create_unit('101')

    def test_full_cycle(self):
        order = self._create_offer()
        self.assertFalse(order.order_line.tax_ids, "units are not taxed")
        # 1,000,000 + 10% interest on the 850,000 of installments
        self.assertAlmostEqual(order.amount_total, 1085000, 2)

        payment = self._reserve(order)
        self.assertEqual(payment.unit_id, self.unit)
        self.assertEqual(order.state, 'reservation')
        self.assertEqual(self.unit.state, 'booked')
        self.assertEqual(self.unit.customer_id, self.customer)

        order.action_make_down_payment()
        self.assertEqual(order.state, 'down_payment')
        down_payment = order.order_line.install_inv_id
        self.assertEqual(down_payment.amount_total, 100000)

        order.calculate_payment_plan()
        self.assertEqual(len(order.order_line), 9)
        self.assertAlmostEqual(order.amount_total, 1085000, 2)
        installments = order.order_line.filtered(lambda l: l.pay_type == 'installment').sorted('start_date')
        self.assertEqual(
            installments.mapped('start_date'), [self.today + relativedelta(months=i) for i in range(7)])

        order.action_confirm_don_deal()
        self.assertEqual(order.state, 'sale')
        self.assertEqual(self.unit.state, 'sold')
        invoices = self.env['account.move'].search([('sale_order', '=', order.id)])
        self.assertEqual(len(invoices), 9, "the down payment is not invoiced twice")
        self.assertAlmostEqual(sum(invoices.mapped('amount_total')), 1085000, 2)
        self.assertFalse(sum(invoices.mapped('amount_tax')))
        self.assertEqual(
            invoices.filtered(lambda m: m.pay_type == 'installment').sorted('invoice_date_due').mapped('invoice_date_due'),
            installments.mapped('start_date'))
        self.assertEqual(
            invoices.invoice_line_ids.mapped('analytic_distribution')[0], {str(self.unit.analytic_account_id.id): 100})

        invoices.action_post()
        self.assertAlmostEqual(self.unit.remain_amount, 1085000, 2)
        self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=down_payment.ids).create({})._create_payments()
        self.assertIn(down_payment.payment_state, ('paid', 'in_payment'))
        self.assertEqual(self.unit.state, 'sold', "collecting must not downgrade a sold unit")
        self.unit.invalidate_recordset(['remain_amount'])
        self.assertAlmostEqual(self.unit.remain_amount, 985000, 2)

    def test_unit_sold_once(self):
        first, second = self._create_offer(), self._create_offer(self.other_customer)
        self._reserve(first)
        second.sudo().write({'hold_amount': 20000, 'state': 'sales_reserve_approve'})
        with self.assertRaises(ValidationError):
            second.action_reserve_unit()
        second.action_cancel()
        self.assertEqual(self.unit.customer_id, self.customer, "cancelling a losing offer keeps the reservation")
        self.assertEqual(self.unit.state, 'booked')

    def test_cancel_contract(self):
        order = self._create_offer()
        self._contract(order)
        invoices = self.env['account.move'].search([('sale_order', '=', order.id)], order='invoice_date_due')
        invoices[:2].action_post()
        self.env['cancel.reason.wizard'].create({'sale_order_id': order.id}).confirm()
        order.action_sales_director_cancel()
        order.action_accounting_approve()
        order.action_cfo_approve_upgrade()
        self.assertEqual(order.state, 'cancel')
        self.assertEqual(self.unit.state, 'under_review')
        self.assertFalse(self.unit.customer_id)
        self.assertEqual(set(invoices[2:].mapped('state')), {'cancel'})
        self.assertEqual(len(invoices[:2].reversal_move_ids), 2)
        self.assertEqual(set(invoices[:2].reversal_move_ids.mapped('state')), {'draft'})

    def test_upgrade_contract(self):
        order = self._create_offer()
        self._contract(order)
        order.new_unit_id = self._create_unit('102')
        order.action_upgrade()
        order.action_sales_director_cancel()
        order.action_accounting_approve()
        action = order.action_cfo_approve_upgrade()
        self.assertEqual(order.state, 'upgraded')
        self.assertEqual(action['context']['default_unit_id'], order.new_unit_id.id)

    def test_standard_order_untouched(self):
        order = self.env['sale.order'].create({
            'partner_id': self.customer.id,
            'order_line': [Command.create({'product_id': self.product_a.id, 'product_uom_qty': 3})],
        })
        self.assertEqual(order.order_line.product_uom_qty, 3)
        self.assertEqual(order.order_line.price_unit, self.product_a.lst_price)
        self.assertEqual(order.order_line.tax_ids, self.product_a.taxes_id)
        order.action_confirm()
        self.assertEqual(order.state, 'sale')

    def test_reports(self):
        order = self._create_offer()
        for report in ('real_estate.reservation_template_custom', 'sale.report_saleorder'):
            html = self.env['ir.actions.report']._render_qweb_html(report, order.ids)[0]
            self.assertIn(self.unit.name, html.decode())

    def test_manual_entry_approval(self):
        entry = self.env['account.move'].create({
            'move_type': 'entry',
            'line_ids': [
                Command.create({'account_id': self.company_data['default_account_revenue'].id, 'credit': 10}),
                Command.create({'account_id': self.company_data['default_account_expense'].id, 'debit': 10}),
            ],
        })
        self.env.user.group_ids += self.env.ref('real_estate.group_cfo_director')
        entry.send_cfo_approval()
        self.assertEqual(entry.state, 'waiting_approval')
        entry.approve()
        entry.action_post()
        self.assertEqual(entry.state, 'posted')
