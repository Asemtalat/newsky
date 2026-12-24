# -*- coding: utf-8 -*-
"""سدّ ثغرات القبول: فواتير مسودة/ملغاة وإشعار دائن (#18)، مرور يوم والتأخر مع السداد الجزئي المتأخر (#19)،
شركتان بعملتين ودفاتر مختلفة: لا تسريب ولا دفتر خاطئ ولا مجموع مضلل (#21)."""
from datetime import timedelta

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import freeze_time

from .common import ChequeCase


@tagged('post_install', '-at_install', 'octa_cheque')
class TestAcceptanceExtra(ChequeCase):

    # ── مساعدات ──────────────────────────────────────────────────────
    def pay(self, inv, amount):
        wiz = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=inv.ids).create({'amount': amount})
        return wiz._create_payments()

    def credit_note(self, inv, amount):
        """إشعار دائن جزئي مرحّل ومسوّى مع الفاتورة (تخفيض لا تحصيل)."""
        refund = self.env['account.move'].create({
            'move_type': 'out_refund', 'partner_id': inv.partner_id.id, 'invoice_date': self.d(0), 'date': self.d(0),
            'invoice_line_ids': [Command.create({
                'name': 'تخفيض', 'quantity': 1, 'price_unit': amount, 'tax_ids': [Command.clear()],
                'account_id': self.company_data['default_account_revenue'].id})]})
        refund.action_post()
        (inv.line_ids | refund.line_ids).filtered(
            lambda l: l.account_id.account_type == 'asset_receivable' and not l.reconciled).reconcile()
        self.flush()
        return refund

    # ═════════════ #18 مسودة / ملغاة / إشعار دائن ═════════════════════
    def test_18a_draft_invoice_neither_reduces_nor_collects(self):
        ob, inv = self.mk_ob_inv(post=False)
        self.assertEqual(inv.state, 'draft')
        self.assertEqual((ob.inv_state, ob.amount_total, ob.amount_open), ('draft', 100000.0, 100000.0))
        self.assertEqual((ob.reduction_amount, ob.cash_other, ob.collected_actual), (0.0, 0.0, 0.0))
        inv.action_post()
        self.flush()
        self.assertEqual((ob.inv_state, ob.amount_total, ob.amount_open), ('posted', 100000.0, 100000.0))

    def test_18b_cancelled_invoice_cancels_the_obligation_and_the_cheque_stays_visible(self):
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(amount=100000, allocs=[(ob, 100000)])
        self.assertEqual(ob.coverage_active, 100000.0)
        inv.button_draft()
        inv.button_cancel()
        self.flush()
        self.assertEqual((ob.state, ob.amount_open, ob.amount_uncovered), ('cancelled', 0.0, 0.0))
        self.assertEqual(ob.amount_over_covered, 100000.0, 'الشيك ما زال قائمًا: يظهر للمراجعة ولا يختفي')
        self.assertEqual((ch.state, ch.amount), ('open', 100000.0))
        with self.fails(UserError):
            self.mk_cheque(amount=1000, allocs=[(ob, 1000)])     # لا تغطية على التزام ملغى

    def test_18c_partial_credit_note_reduces_the_obligation_not_the_collection(self):
        ob, inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(ob, 100000)])
        self.credit_note(inv, 30000.0)
        self.assertEqual((ob.reduction_amount, ob.amount_net, ob.amount_open), (30000.0, 70000.0, 70000.0))
        self.assertEqual((ob.collected_actual, ob.collected_by_cheque, ob.cash_other), (0.0, 0.0, 0.0),
                         'الإشعار الدائن تخفيض وليس تحصيلًا')
        self.assertEqual((ob.coverage_active, ob.amount_over_covered, ob.amount_uncovered),
                         (100000.0, 30000.0, 0.0), 'الشيك لم يتغير: صار يغطي أكثر من المتبقي ويظهر ذلك')
        self.assertEqual((ch.state, ch.amount), ('open', 100000.0))
        # الكشف يعرض التخفيض في عموده وليس في المحصَّل
        w = self.env['octa.cheque.report.wizard'].create({'kind': 'customer', 'partner_id': self.cust.id})
        _title, _filters, sections = w._build_all()
        rows = [r for s in sections if 'الالتزامات' in s['title'] for r in s['rows'] if r['group'] == inv.name]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['reduction'], rows[0]['collected'], rows[0]['open'], rows[0]['coverage']),
                         (30000.0, 0.0, 70000.0, 100000.0))

    def test_18d_credit_note_then_collection_is_flagged_as_excess_not_hidden(self):
        """شيك 100,000 على قسط خُفِّض 30,000 بإشعار دائن ثم حُصِّل: 30,000 زيادة ظاهرة، لا يختفي شيء ولا يسدد مرتين."""
        ob, inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(ob, 100000)], date_offset=-5)
        self.credit_note(inv, 30000.0)
        self.present(ch)
        self.collect(ch)
        self.assertEqual(ch.state, 'collected')
        self.assertEqual((ob.collected_by_cheque, ob.reduction_amount, ob.amount_net), (100000.0, 30000.0, 70000.0))
        self.assertEqual(ob.amount_excess_collected, 30000.0)
        self.assertEqual((ob.state, ob.amount_open), ('closed', 0.0))

    # ═════════════ #19 مرور يوم والتأخر ═══════════════════════════════
    def test_19b_a_day_passes_without_editing_the_installment(self):
        ob, inv = self.mk_ob_inv(amount=100000, days=0)       # يستحق اليوم
        self.assertFalse(ob.is_overdue)
        self.assertEqual(ob.days_late, 0)
        with freeze_time(self.today + timedelta(days=1)):
            ob.invalidate_recordset(['is_overdue', 'days_late'])
            self.assertTrue(ob.is_overdue, 'مرّ يوم دون أي تعديل فصار القسط متأخرًا')
            self.assertEqual(ob.days_late, 1)
            self.assertIn(ob, self.Ob.search([('is_overdue', '=', True)]))
        with freeze_time(self.today + timedelta(days=10)):
            ob.invalidate_recordset(['is_overdue', 'days_late'])
            self.assertEqual(ob.days_late, 10)
        self.assertEqual(ob.due_date, self.today, 'تاريخ القسط نفسه لم يتغير')

    def test_19c_a_late_partial_payment_leaves_the_rest_overdue(self):
        ob, inv = self.mk_ob_inv(amount=100000, days=-20)
        self.assertEqual((ob.is_overdue, ob.days_late), (True, 20))
        self.pay(inv, 40000.0)
        self.flush()
        ob.invalidate_recordset()
        self.assertEqual((ob.cash_other, ob.amount_open, ob.state), (40000.0, 60000.0, 'open'))
        self.assertTrue(ob.is_overdue, 'سداد جزئي متأخر لا يرفع التأخر عن المتبقي')
        self.assertEqual(ob.days_late, 20)
        self.pay(inv, 60000.0)
        self.flush()
        ob.invalidate_recordset()
        self.assertEqual((ob.state, ob.amount_open, ob.is_overdue, ob.days_late), ('closed', 0.0, False, 0))

    def test_19d_a_cheque_covering_a_late_installment_does_not_make_it_on_time(self):
        ob = self.mk_ob(amount=50000, days=-3)
        self.mk_open(amount=50000, allocs=[(ob, 50000)])
        self.assertTrue(ob.is_overdue)
        self.assertEqual((ob.coverage_active, ob.collected_actual), (50000.0, 0.0))

    # ═════════════ #21 شركتان وعملتان ودفاتر ═══════════════════════════
    @classmethod
    def _other_currency(cls):
        cur = cls.env.ref('base.EUR') if cls.company.currency_id.name != 'EUR' else cls.env.ref('base.USD')
        if not cur.active:
            cur.active = True
        return cur

    def test_21a_allocation_across_companies_is_refused(self):
        cur = self._other_currency()
        data2 = self.setup_other_company(name='شركة الاختبار الثانية للتخصيص', currency_id=cur.id)
        co2 = data2['company']
        partner2 = self.env['res.partner'].create({'name': 'عميل الشركة الثانية', 'company_id': co2.id})
        ob2 = self.Ob.with_company(co2).create({
            'company_id': co2.id, 'partner_id': partner2.id, 'currency_id': co2.currency_id.id,
            'direction': 'receivable', 'amount_manual': 1000.0, 'manual_due_date': self.d(5), 'description': 'قسط ب'})
        with self.fails(UserError):
            self.mk_cheque(amount=1000, partner=self.cust, allocs=[(ob2, 1000)])

    def test_21b_allocation_across_currencies_is_refused_clearly(self):
        cur = self._other_currency()
        ob = self.mk_ob(amount=1000.0)
        with self.fails(UserError, 'العابر للعملات'):
            self.mk_cheque(amount=1000, allocs=[(ob, 1000)], currency_id=cur.id)

    def test_21c_a_bank_journal_of_another_company_is_refused(self):
        data2 = self.setup_other_company(name='شركة الاختبار الثانية للدفتر')
        foreign_journal = data2['default_journal_bank']
        ob = self.mk_ob(amount=1000.0)
        ch = self.mk_open(amount=1000, allocs=[(ob, 1000)], date_offset=-2)
        with self.fails(UserError):
            ch._do_present(bank=self.bank_mine, journal=foreign_journal, date=self.d(0))
        self.assertEqual((ch.state, ch.custody_type, ch.bank_position), ('open', 'company', 'none'))

    def test_21d_totals_never_mix_currencies(self):
        cur = self._other_currency()
        self.mk_ob(amount=1000.0, desc='قسط بعملة الشركة')
        self.mk_ob(amount=2000.0, desc='قسط بعملة أخرى', currency_id=cur.id)
        w = self.env['octa.cheque.report.wizard'].create({'kind': 'customer', 'partner_id': self.cust.id})
        _title, _filters, sections = w._build_all()
        obs = [s for s in sections if 'الالتزامات' in s['title']][0]
        by_currency = {t['currency']: t['values']['total'] for t in obs['totals']}
        self.assertEqual(by_currency, {self.company.currency_id.name: 1000.0, cur.name: 2000.0})

    def test_21e_a_user_of_the_other_company_sees_nothing(self):
        ob = self.mk_ob(amount=1000.0)
        ch = self.mk_open(amount=1000, allocs=[(ob, 1000)])
        co2 = self.setup_other_company(name='شركة الاختبار الثانية للعزل')['company']
        user2 = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'مستخدم الشركة الثانية', 'login': 'chq_company2_user', 'password': 'chq_company2_pw!x9',
            'group_ids': [Command.set([self.env.ref('base.group_user').id,
                                       self.env.ref('octa_cheque_management.group_cheque_manager').id])],
            'company_id': co2.id, 'company_ids': [Command.set(co2.ids)],
        })
        self.assertFalse(self.Cheque.with_user(user2).search([('id', '=', ch.id)]))
        self.assertFalse(self.Ob.with_user(user2).search([('id', '=', ob.id)]))
        self.assertTrue(self.Cheque.search([('id', '=', ch.id)]))
