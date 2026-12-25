from odoo.exceptions import AccessError, UserError
from odoo.tests import Form, new_test_user, tagged

# subclassing also runs the whole contract cycle again with the cheques installed
from odoo.addons.customers_care.tests import test_contract_cycle


@tagged('post_install', '-at_install')
class TestUnitCheques(test_contract_cycle.TestContractCycle):
    allow_inherited_tests_method = True

    @classmethod
    def get_default_groups(cls):
        return super().get_default_groups() | cls.env.ref('octa_cheque_management.group_cheque_manager')

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['octa.cheque.settings'].for_company(cls.env.company)
        cls.safe = cls.env['octa.cheque.location'].create({'name': 'Safe'})
        cls.settings.default_location_id = cls.safe
        cls.drawee = cls.env['res.bank'].create({'name': 'Customer Bank'})
        cls.company_bank = cls.env['res.bank'].create({'name': 'Company Bank'})

    def _activate(self, mode):
        account = self.env['account.account'].create({
            'name': 'Notes', 'code': 'NR001', 'account_type': 'asset_current', 'reconcile': True})
        payable = self.env['account.account'].create({
            'name': 'Notes P', 'code': 'NP001', 'account_type': 'liability_current', 'reconcile': True})
        self.settings.write({
            'accounting_mode': mode, 'posting_enabled': True,
            'journal_id': self.company_data['default_journal_misc'].id,
            'notes_receivable_account_id': account.id, 'notes_payable_account_id': payable.id,
        })
        self.assertEqual(self.settings.effective_mode, mode)

    def _signed_contract(self):
        order = self._create_offer()
        self._contract(order)
        return order

    def _obligations(self, order):
        return self.env['octa.cheque.obligation'].search([('re_order_id', '=', order.id)], order='due_date, id')

    def _receive_all(self, order):
        """Receive one cheque per open installment through the screens of the contract."""
        batch = self.env['octa.cheque.receipt.batch'].browse(order.action_receive_cheques()['res_id'])
        action = batch.action_open_suggest()
        suggest = self.env[action['res_model']].browse(action['res_id'])
        self.assertEqual(suggest.re_order_id, order)
        suggest.action_add()
        for number, line in enumerate(batch.line_ids, start=1):
            line.write({
                'cheque_number': f'{order.id}{number:04}', 'drawee_bank_id': self.drawee.id,
                'drawer_account_no': '123456'})
        batch.action_receive()
        self.env.flush_all()
        return batch.cheque_ids.sorted('cheque_date')

    def _present(self, cheque):
        cheque._do_present(bank=self.company_bank, journal=self.bank, date=cheque.cheque_date)

    def test_obligations_follow_the_plan(self):
        order = self._create_offer()
        self._reserve(order)
        order.action_make_down_payment()
        self.assertFalse(self._obligations(order), "the plan is not split yet")
        with self.assertRaises(UserError):
            order.action_receive_cheques()
        order.calculate_payment_plan()
        order.calculate_payment_plan()
        obligations = self._obligations(order)
        self.assertEqual(len(obligations), 9)
        self.assertAlmostEqual(sum(obligations.mapped('amount_total')), 1085000, 2)
        order.action_confirm_don_deal()
        self.assertEqual(self._obligations(order), obligations)
        self.assertEqual(len(obligations.effective_invoice_id), 9)
        self.assertEqual(obligations.re_project_id, self.project)
        installment = obligations.filtered(lambda o: o.re_pay_type == 'installment')[1]
        self.assertIn(self.unit.name, installment.source_group)
        self.assertEqual(installment.due_date, installment.re_line_id.start_date)
        self.env['sale.order']._cron_re_cheque_sync()
        self.assertEqual(self._obligations(order), obligations)

    def test_receive_from_contract(self):
        order = self._signed_contract()
        cheques = self._receive_all(order)
        self.assertEqual(len(cheques), 9)
        self.assertAlmostEqual(sum(cheques.mapped('amount')), 1085000, 2)
        self.assertEqual(cheques.mapped('state'), ['open'] * 9)
        self.assertFalse(sum(self._obligations(order).mapped('amount_uncovered')))
        self.assertEqual(set(order.order_line.mapped('cheque_status')), {'covered'})
        self.assertEqual(order.re_cheque_count, 9)
        self.assertEqual(self.env['octa.cheque'].search([('re_unit_ids', 'in', self.unit.ids)]), cheques)
        with self.assertRaises(UserError):
            order.calculate_payment_plan()

    def test_collect_before_the_invoice_is_posted(self):
        self._activate('on_collect')
        order = self._signed_contract()
        cheque = self._receive_all(order)[0]
        invoice = cheque.allocation_ids.obligation_id.effective_invoice_id
        self._present(cheque)
        cheque._do_collect(date=self.today)
        self.assertEqual(invoice.state, 'draft')
        self.assertTrue(cheque.allocation_ids.acc_pending)
        invoice.action_post()
        self.assertFalse(cheque.allocation_ids.acc_pending)
        self.assertIn(invoice.payment_state, ('paid', 'in_payment'))
        payment = self.env['account.payment'].search([('octa_cheque_id', '=', cheque.id)])
        self.assertEqual(payment.so_id, order)
        self.assertEqual(payment.unit_id, self.unit)
        self.assertEqual(payment.install_id, invoice)
        self.assertEqual(
            payment.move_id.line_ids.mapped('analytic_distribution'),
            [{str(self.unit.analytic_account_id.id): 100}] * 2)
        self.assertEqual(cheque.allocation_ids.obligation_id.re_line_id.cheque_status, 'paid')
        self.assertEqual(self.unit.state, 'sold')
        self.unit.invalidate_recordset(['remain_amount'])
        with self.assertRaises(UserError):
            invoice.button_draft()

    def test_bounce_reopens_the_installment(self):
        self._activate('notes')
        order = self._signed_contract()
        self._obligations(order).effective_invoice_id.action_post()
        cheque = self._receive_all(order)[0]
        invoice = cheque.allocation_ids.obligation_id.effective_invoice_id
        self.assertFalse(invoice.amount_residual)
        self._present(cheque)
        cheque._do_reject(date=self.today, reason_text='No balance')
        self.assertAlmostEqual(invoice.amount_residual, cheque.amount, 2)
        self.assertEqual(cheque.allocation_ids.obligation_id.re_line_id.cheque_status, 'rejected')
        self.assertEqual(order.re_cheque_rejected_count, 1)

    def test_cancel_needs_the_cheques_closed(self):
        self._activate('on_collect')
        order = self._signed_contract()
        cheques = self._receive_all(order)
        collected, at_bank = cheques[0], cheques[1]
        collected.allocation_ids.obligation_id.effective_invoice_id.action_post()
        self._present(collected)
        collected._do_collect(date=self.today)
        self._present(at_bank)
        self.env['cancel.reason.wizard'].create({'sale_order_id': order.id}).confirm()
        order.action_sales_director_cancel()
        order.action_accounting_approve()
        with self.assertRaises(UserError):
            order.action_cfo_approve_upgrade()
        self.assertEqual(order.state, 'cfo_cancel')

        def open_wizard():
            wizard = self.env['re.contract.cheque.wizard'].browse(order.action_process_contract_cheques()['res_id'])
            wizard.reason = 'Customer request'
            return wizard

        wizard = open_wizard()
        self.assertEqual(len(wizard.line_ids), 8, "a collected cheque does not hold the contract")
        self.assertEqual(wizard.blocked_count, 1)
        with self.assertRaises(UserError):
            wizard.action_release()
        at_bank._do_withdraw_request(date=self.today, reason='Cancelled')
        at_bank._do_withdraw_confirm(location=self.safe)
        open_wizard().action_release()
        self.assertFalse(order._get_open_cheque_allocations())
        order.action_cfo_approve_upgrade()
        self.assertEqual(order.state, 'cancel')
        obligations = self._obligations(order)
        self.assertEqual(set(obligations.mapped('state')), {'cancelled'})
        self.assertAlmostEqual(sum(obligations.mapped('collected_by_cheque')), collected.amount, 2)
        self.assertEqual(at_bank.state, 'open', "the paper stays in the safe until it is returned")

    def test_pending_receipt_blocks_cancel(self):
        order = self._signed_contract()
        batch = self.env['octa.cheque.receipt.batch'].browse(order.action_receive_cheques()['res_id'])
        action = batch.action_open_suggest()
        self.env[action['res_model']].browse(action['res_id']).action_add()
        with self.assertRaises(UserError):
            order._action_cancel()
        batch.action_cancel()
        order._action_cancel()
        self.assertEqual(order.state, 'cancel')

    def test_released_cheque_covers_the_new_contract(self):
        order = self._signed_contract()
        cheque = self._receive_all(order)[1]
        wizard = self.env['re.contract.cheque.wizard'].browse(order.action_process_contract_cheques()['res_id'])
        wizard.reason = 'Upgrade'
        wizard.action_release()
        order.sudo().write({'new_unit_id': self._create_unit('102').id, 'is_upgrade': True, 'state': 'cfo_cancel'})
        order.action_cfo_approve_upgrade()
        self.assertEqual(order.state, 'upgraded')
        new_order = self._create_offer(unit=order.new_unit_id)
        self._contract(new_order)
        target = self._obligations(new_order).filtered(lambda o: o.amount_open >= cheque.amount)[0]
        cheque.allocation_ids.action_move([(target, cheque.amount)], 'Upgrade')
        self.assertAlmostEqual(target.coverage_active, cheque.amount, 2)

    def test_customer_locked_by_cheques(self):
        order = self._signed_contract()
        self.unit.customer_id = self.other_customer
        order.partner_id = self.other_customer
        self.assertEqual(self._obligations(order).partner_id, self.other_customer)
        self._receive_all(order)
        self.unit.customer_id = self.customer
        with self.assertRaisesRegex(UserError, 'cheques'):
            order.partner_id = self.customer

    def test_rights(self):
        order = self._signed_contract()
        cheques = self._receive_all(order)
        view = self.env.ref('real_estate.sale_order_view_tree_inherit_crm')
        salesman = new_test_user(
            self.env, 'plain_salesman', groups='real_estate_security.group_user,sales_team.group_sale_salesman_all_leads')
        cashier = new_test_user(
            self.env, 'cheque_cashier', groups='octa_cheque_management.group_cheque_accountant,sales_team.group_sale_salesman_all_leads')
        Form(order.with_user(salesman), view=view)
        arch = self.env['sale.order'].with_user(salesman).get_view(view.id)['arch']
        self.assertNotIn('cheque_status', arch)
        self.assertNotIn('action_receive_cheques', arch)
        self.assertEqual(order.with_user(salesman).re_cheque_count, 0)
        with self.assertRaises(AccessError):
            order.with_user(salesman).action_receive_cheques()
        Form(order.with_user(cashier), view=view)
        self.assertEqual(order.with_user(cashier).re_cheque_count, 9)
        Form(cheques[0].allocation_ids.obligation_id.with_user(cashier))
        wizard = self.env['re.contract.cheque.wizard'].with_user(cashier).browse(
            order.with_user(cashier).action_process_contract_cheques()['res_id'])
        wizard.reason = 'x'
        with self.assertRaises(AccessError):
            wizard.action_release()

    def test_dashboard_and_statement(self):
        order = self._signed_contract()
        self._receive_all(order)
        Cheque = self.env['octa.cheque']
        self.assertIn('re_project_id', [f['key'] for f in Cheque._dashboard_extra_filters()])
        domain = Cheque._dashboard_extra_domain({'re_project_id': self.project.id})
        self.assertEqual(Cheque.search_count(domain), 9)
