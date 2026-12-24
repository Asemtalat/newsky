# -*- coding: utf-8 -*-
"""مدد التحصيل والعطلات وسياسات البنوك (§15): قابلة للتهيئة حسب الشركة والبنك والحساب وليست ثوابت عامة،
وتاريخ التحصيل المتوقع للتقدير والمتابعة فقط ولا يرحّل شيئًا."""
from datetime import date

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from ..models.common import add_business_days
from .common import ChequeCase

MON = date(2026, 11, 2)      # الاثنين. العطلة الأسبوعية الافتراضية: الجمعة والسبت


@tagged('post_install', '-at_install', 'octa_cheque')
class TestBankPolicy(ChequeCase):

    def _policy(self, bank=None, journal=False, days=5):
        return self.env['octa.cheque.bank.policy'].create({
            'company_id': self.company.id, 'bank_id': (bank or self.bank_mine).id,
            'journal_id': journal.id if journal else False, 'clearing_days': days})

    def _expected(self, start, days):
        return add_business_days(start, days, self.settings.weekend_days(), self.settings.holiday_dates())

    # ── حساب أيام العمل ─────────────────────────────────────────────
    def test_01_business_day_arithmetic_honours_weekend_and_holidays(self):
        self.assertEqual(add_business_days(MON, 3), date(2026, 11, 5))                  # الثلاثاء والأربعاء والخميس
        self.assertEqual(add_business_days(date(2026, 11, 5), 1), date(2026, 11, 8))    # يتخطى الجمعة والسبت
        self.assertEqual(add_business_days(MON, 5), date(2026, 11, 9))
        self.assertEqual(add_business_days(MON, 3, holidays={date(2026, 11, 4)}), date(2026, 11, 8))
        # عطلة أسبوعية مختلفة (السبت والأحد) تغيّر النتيجة
        self.assertEqual(add_business_days(date(2026, 11, 5), 1, weekend=(5, 6)), date(2026, 11, 6))
        self.assertEqual(add_business_days(MON, 0), MON)
        self.assertFalse(add_business_days(False, 3))

    # ── التحصيل المتوقع من إعدادات الشركة ─────────────────────────────
    def test_02_default_clearing_days_and_weekend_come_from_the_company_settings(self):
        self.settings.default_clearing_days = 4
        ch = self.mk_open(date_offset=-2)
        self.assertEqual(ch.expected_collection_date, self._expected(ch.cheque_date, 4))
        self.settings.default_clearing_days = 1
        ch2 = self.mk_open(date_offset=-2)
        self.assertEqual(ch2.expected_collection_date, self._expected(ch2.cheque_date, 1))
        # عطلة أسبوعية مختلفة للشركة تنعكس على التقدير
        self.settings.write({'weekend_day_1': '5', 'weekend_day_2': '6'})
        ch3 = self.mk_open(date_offset=-2)
        self.assertEqual(ch3.expected_collection_date, self._expected(ch3.cheque_date, 1))
        self.assertEqual(self.settings.weekend_days(), (5, 6))

    def test_03_holidays_move_the_expected_date_and_nothing_else(self):
        self.settings.default_clearing_days = 2
        base = self.mk_open(date_offset=-3)
        plain = base.expected_collection_date
        self.settings.holiday_ids = [Command.create({'date': plain, 'name': 'عطلة رسمية'})]
        ch = self.mk_open(date_offset=-3, number=base.cheque_number + '9')
        self.assertEqual(ch.expected_collection_date, self._expected(ch.cheque_date, 2))
        self.assertGreater(ch.expected_collection_date, plain)
        # التاريخ المتوقع تقدير فقط: لا يغيّر حالة الشيك ولا يحصّله
        self.assertEqual((ch.state, ch.custody_type), ('open', 'company'))

    # ── سياسة البنك ─────────────────────────────────────────────────
    def test_04_the_collecting_bank_policy_overrides_the_default_days_at_presentation(self):
        self.settings.default_clearing_days = 3
        ob = self.mk_ob(amount=50000)
        a = self.mk_open(amount=50000, allocs=[(ob, 50000)], date_offset=-4)
        self.present(a)
        self.assertEqual(a.attempt_ids.expected_date, self._expected(self.d(0), 3), 'بلا سياسة: الافتراضي')
        self._policy(days=6)
        ob2 = self.mk_ob(amount=50000)
        b = self.mk_open(amount=50000, allocs=[(ob2, 50000)], date_offset=-4)
        self.present(b)
        self.assertEqual(b.attempt_ids.expected_date, self._expected(self.d(0), 6), 'سياسة البنك المحصِّل')
        # بنك آخر بلا سياسة يبقى على الافتراضي
        ob3 = self.mk_ob(amount=50000)
        c = self.mk_open(amount=50000, allocs=[(ob3, 50000)], date_offset=-4)
        c._do_present(bank=self.bank_b, journal=self.journal, date=self.d(0))
        self.flush()
        self.assertEqual(c.attempt_ids.expected_date, self._expected(self.d(0), 3))
        # التقدير لا يحصّل: الشيك المقدَّم ما زال قائمًا والالتزام مفتوحًا
        self.assertEqual((b.state, ob2.amount_open), ('open', 50000))

    def test_05_lookup_prefers_the_exact_account_then_the_general_agreement(self):
        Policy = self.env['octa.cheque.bank.policy']
        general = self._policy(days=2)
        exact = self._policy(journal=self.journal, days=4)
        other_journal = self.env['account.journal'].create({
            'name': 'بنك آخر', 'type': 'bank', 'code': 'BNK9', 'company_id': self.company.id})
        self.assertEqual(Policy.lookup(self.company, self.bank_mine, self.journal), exact)
        self.assertEqual(Policy.lookup(self.company, self.bank_mine, other_journal), general)
        self.assertEqual(Policy.lookup(self.company, self.bank_mine), general)
        self.assertFalse(Policy.lookup(self.company, self.bank_a), 'بنك بلا اتفاقية')
        self.assertFalse(Policy.lookup(self.company, self.env['res.bank']))

    def test_06_negative_days_are_refused(self):
        with self.fails(ValidationError, 'سالبة'):
            self._policy(days=-1)
        with self.fails(ValidationError, 'سالبة'):
            self.settings.default_clearing_days = -2
