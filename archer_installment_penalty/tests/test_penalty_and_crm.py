from dateutil.relativedelta import relativedelta

from freezegun import freeze_time

from odoo import Command, fields
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@tagged('post_install', '-at_install')
class TestPenalty(AccountTestInvoicingCommon):

    @classmethod
    def get_default_groups(cls):
        return super().get_default_groups() | cls.env.ref('real_estate.group_unit_create_edit') \
            | cls.env.ref('real_estate.sales_group_update_price') | cls.env.ref('real_estate.can_create_vendor')

    def test_monthly_penalty(self):
        """The rate 12% per year is 1% per month."""
        project = self.env['real.estate.project'].create({'name': 'P3', 'code': 'P3'})
        phase = self.env['project.phase'].create({'name': 'Ph', 'project_id': project.id})
        unit = self.env['product.template'].create({
            'name': 'x', 'type': 'service', 'is_residential': True, 're_project_id': project.id,
            'phase_no': phase.id, 'unit_code': '1', 'taxes_id': False})
        self.env['installment.penalty'].create({
            'product_id': self.product_a.id, 'project_id': project.id, 'phase_id': phase.id,
            'penalty_percentage': 12, 'percentage_period': 'year', 'penalty_type': 'monthly', 'penalty_start': 'installment',
            'account_id': self.company_data['default_account_revenue'].id})
        due = fields.Date.today() - relativedelta(months=3)
        invoice = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': self.partner_a.id, 'unit_id': unit.id, 'pay_type': 'installment',
            'invoice_date': due, 'invoice_date_due': due, 'invoice_payment_term_id': False,
            'invoice_line_ids': [Command.create({
                'product_id': unit.product_variant_id.id, 'price_unit': 10000, 'tax_ids': False})]})
        invoice.action_post()
        self.assertTrue(invoice.date_due_apply)
        invoice.action_apply_penalty()
        penalty = invoice.penalty_move_id
        self.assertEqual(penalty.pay_type, 'penalties')
        self.assertEqual(penalty.amount_untaxed, 300)
        invoice.action_apply_penalty()
        self.assertEqual(penalty.amount_untaxed, 300, "applying twice must not double the penalty")


@tagged('post_install', '-at_install')
class TestPenaltyRules(TestPenalty):
    allow_inherited_tests_method = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.project = cls.env['real.estate.project'].create({'name': 'P4', 'code': 'P4'})
        cls.phase = cls.env['project.phase'].create({'name': 'Ph', 'project_id': cls.project.id})
        cls.unit = cls.env['product.template'].create({
            'name': 'x', 'type': 'service', 'is_residential': True, 're_project_id': cls.project.id,
            'phase_no': cls.phase.id, 'unit_code': '1'})

    def _rule(self, **vals):
        return self.env['installment.penalty'].create({
            'product_id': self.product_a.id, 'project_id': self.project.id, 'penalty_percentage': 3,
            'penalty_type': 'daily', 'penalty_start': 'installment',
            'account_id': self.company_data['default_account_revenue'].id, **vals})

    def _late(self, due):
        invoice = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': self.partner_a.id, 'unit_id': self.unit.id,
            'pay_type': 'installment', 'invoice_date': due, 'invoice_date_due': due, 'invoice_payment_term_id': False,
            'invoice_line_ids': [Command.create({
                'product_id': self.unit.product_variant_id.id, 'price_unit': 10000, 'tax_ids': False})]})
        invoice.action_post()
        return invoice

    def test_rates(self):
        rule = self._rule()
        for kind, period, expected in (
                ('daily', 'month', .001), ('daily', 'year', .03 / 365),
                ('monthly', 'month', .03), ('monthly', 'year', .0025)):
            rule.write({'penalty_type': kind, 'percentage_period': period})
            self.assertAlmostEqual(rule._get_rate(), expected, 9)

    def test_periods(self):
        rule = self._rule(grace_period=5)
        cases = [
            # start, due, today, days, months
            ('installment', '2026-01-10', '2026-01-15', 0, 0),
            ('installment', '2026-01-10', '2026-01-16', 1, 0),
            ('installment', '2026-01-28', '2026-02-03', 1, 0),
            ('installment', '2026-01-10', '2026-03-15', 59, 2),
            ('month', '2026-01-10', '2026-01-31', 0, 0),
            ('month', '2026-01-10', '2026-02-01', 1, 1),
            ('month', '2026-01-28', '2026-02-20', 0, 0),
            ('month', '2025-12-10', '2026-02-10', 41, 2),
        ]
        for start, due, today, days, months in cases:
            rule.penalty_start = start
            move = self.env['account.move'].new({'invoice_date_due': due})
            with freeze_time(today):
                self.assertEqual(move._get_penalty_quantities(rule), (days, months), (start, due, today))

    def test_charged_again_after_posting(self):
        self._rule()
        with freeze_time('2026-01-10'):
            invoice = self._late(fields.Date.to_date('2026-01-10'))
        with freeze_time('2026-01-20'):
            invoice.action_apply_penalty()
            first = invoice.penalty_move_id
            self.assertEqual((first.amount_total, first.invoice_date_due), (100, fields.Date.to_date('2026-01-20')))
            first.action_post()
            with self.assertRaises(ValidationError):
                invoice.action_apply_penalty()
        with freeze_time('2026-01-30'):
            invoice.action_apply_penalty()
            self.assertEqual(invoice.penalty_move_id.amount_total, 100, "only the new days are charged")
            self.assertEqual(len(invoice.penalty_move_ids), 2)

    def test_phase_rule_first(self):
        general = self._rule()
        self.assertEqual(general._get_for_unit(self.unit), general)
        special = self._rule(phase_id=self.phase.id)
        self.assertEqual(general._get_for_unit(self.unit), special)
        with self.assertRaises(ValidationError):
            self._rule()
