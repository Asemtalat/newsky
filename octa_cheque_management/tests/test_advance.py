# -*- coding: utf-8 -*-
"""الدفعة المقدمة: شيك بلا التزام قائم (عميل أو مورد) يُثبَّت عند التحصيل / الصرف ثم يُخصَّص لاحقًا على الفاتورة.

يغطي: بدون تخصيص، تخصيص لاحق كامل وجزئي، تخصيص من البداية مع باقٍ، عدم تكرار قيد البنك، التعليق عند نقص
الإعداد أو قفل الفترة ثم إعادة المحاولة، عدم الترحيل بأثر رجعي، إلغاء التخصيص اللاحق، وعدم المساس بالشيكات
العادية والمسجّلة سابقًا والضمان.
"""
from unittest.mock import patch

from psycopg2 import IntegrityError

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import ChequeCase


class AdvanceCase(ChequeCase):

    def setup_advance(self, mode='on_collect', customer=True, supplier=True):
        if not hasattr(self, '_acc_adv_c'):
            self._acc_adv_c = self._mk_account('دفعات مقدمة من العملاء', '210950', 'liability_current')
            self._acc_adv_s = self._mk_account('دفعات مقدمة للموردين', '110950', 'asset_current')
        self.setup_accounting(
            mode, customer_advance_account_id=self._acc_adv_c.id if customer else False,
            supplier_advance_account_id=self._acc_adv_s.id if supplier else False)

    def mk_adv(self, amount=100000.0, **kw):
        """شيك وارد «دفعة مقدمة» معتمد."""
        return self.mk_open(amount=amount, payment_kind='advance', **kw)

    def collected_adv(self, amount=100000.0, offset=0, **kw):
        ch = self.mk_adv(amount=amount, **kw)
        self.present(ch)
        self.collect(ch, offset=offset)
        return ch

    def late(self, ch, ob, amount):
        ch._add_allocation(ob, amount)
        self.flush()
        return self.alloc_of(ch, ob)

    def bank_payments(self, ch):
        return self.env['account.payment'].search([('octa_cheque_id', '=', ch.id)])

    def line_on(self, move, account):
        return move.line_ids.filtered(lambda l: l.account_id == account)


@tagged('post_install', '-at_install', 'octa_cheque')
class TestAdvanceIncoming(AdvanceCase):

    def setUp(self):
        super().setUp()
        self.setup_advance()

    # ── بدون تخصيص ───────────────────────────────────────────────────
    def test_01_collection_without_allocation_books_customer_advance(self):
        ch = self.mk_adv()
        self.assertEqual(ch.adv_state, 'none', 'قبل التحصيل لا موقف للدفعة')
        before = self.env['account.move'].search_count([])
        self.present(ch)
        self.assertEqual(self.env['account.move'].search_count([]), before, 'الاستلام والتقديم بلا قيود')
        self.collect(ch, offset=1)
        entry = self.live_entries(ch)
        self.assertEqual(entry.mapped('kind'), ['adv_post'])
        self.assertEqual(entry.amount, 100000)
        self.assertFalse(entry.allocation_id)
        pay = entry.payment_id
        self.assertEqual((pay.payment_type, pay.partner_id, pay.amount, pay.date),
                         ('inbound', self.cust, 100000, self.d(1)))
        self.assertEqual(pay.journal_id, self.journal)
        self.assertEqual(pay.destination_account_id, self._acc_adv_c)
        self.assert_balanced(pay.move_id)
        adv = self.line_on(pay.move_id, self._acc_adv_c)
        self.assertEqual((adv.credit, adv.debit, adv.partner_id), (100000, 0, self.cust))
        self.assertEqual(sum((pay.move_id.line_ids - adv).mapped('debit')), 100000, 'الطرف المدين كله جهة البنك')
        self.assertEqual((ch.advance_posted_amount, ch.advance_applied_amount, ch.advance_open_amount),
                         (100000, 0, 100000))
        self.assertEqual(ch.adv_state, 'open')
        self.assertFalse(ch.adv_pending)
        self.assertEqual(ch.acc_pending_count, 0)
        self.assertIn('advance_posted', self.events(ch))

    def test_02_resync_never_posts_the_advance_twice(self):
        ch = self.collected_adv()
        for _i in range(3):
            ch._acc_sync()
            ch._acc_sync(origin='collect')
        self.flush()
        self.assertEqual(len(ch.entry_ids), 1)
        self.assertEqual(len(self.bank_payments(ch)), 1)
        # الحارس الأخير: القيد الفريد في قاعدة البيانات يرفض أثر إثبات ثانيًا لنفس الشيك
        with mute_logger('odoo.sql_db'), self.assertRaises(IntegrityError), self.env.cr.savepoint():
            ch._acc_entry('adv_post', None, amount=1.0, key='adv_post')
            self.env.flush_all()

    # ── تخصيص لاحق كامل ──────────────────────────────────────────────
    def test_03_full_late_allocation_transfers_and_settles_the_invoice(self):
        ch = self.collected_adv()
        ob, inv = self.mk_ob_inv(amount=100000)
        al = self.late(ch, ob, 100000)
        self.assertTrue(al.is_late)
        self.assertEqual(al.acc_status, 'paid')
        self.assertFalse(al.acc_pending)
        self.assertEqual(sorted(self.live_entries(ch).mapped('kind')), ['adv_apply', 'adv_post'])
        # لا قيد بنك ثانٍ: دفعة واحدة فقط لعمر الشيك
        self.assertEqual(len(self.bank_payments(ch)), 1)
        apply = self.live_entries(ch, 'adv_apply')
        self.assertFalse(apply.payment_id)
        move = apply.move_id
        self.assert_balanced(move)
        self.assertEqual(move.journal_id, self.settings.journal_id)
        dr = self.line_on(move, self._acc_adv_c)
        self.assertEqual((dr.debit, dr.credit), (100000, 0))
        cr = move.line_ids - dr
        self.assertEqual((cr.credit, cr.account_id.account_type, cr.partner_id), (100000, 'asset_receivable', self.cust))
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0)
        self.assertIn(inv.payment_state, ('paid', 'in_payment'))
        # حساب الدفعات المقدمة أُقفل بالكامل: إثبات 100 ألف ↔ تحويل 100 ألف
        adv_line = self.line_on(self.live_entries(ch, 'adv_post').move_id, self._acc_adv_c)
        self.assertTrue(adv_line.reconciled)
        self.assertEqual((ch.advance_open_amount, ch.unallocated_amount, ch.adv_state), (0, 0, 'applied'))
        # الالتزام: محصَّل بشيك مرة واحدة (لا عدّ مزدوج مع «مسوّى بقيد»)
        self.assertEqual((ob.collected_by_cheque, ob.other_settled, ob.cash_other, ob.amount_open), (100000, 0, 0, 0))
        self.assertEqual(ob.state, 'closed')
        self.assertIn('advance_applied', self.events(ch))
        ch._acc_sync()
        self.assertEqual(len(ch.entry_ids), 2)

    # ── تخصيص لاحق جزئي ──────────────────────────────────────────────
    def test_04_partial_late_allocation_keeps_the_rest_as_advance(self):
        ch = self.collected_adv()
        ob1, inv1 = self.mk_ob_inv(amount=60000)
        self.late(ch, ob1, 60000)
        inv1.invalidate_recordset()
        self.assertEqual(inv1.amount_residual, 0)
        self.assertEqual((ch.advance_open_amount, ch.unallocated_amount, ch.adv_state), (40000, 40000, 'open'))
        adv_line = self.line_on(self.live_entries(ch, 'adv_post').move_id, self._acc_adv_c)
        self.assertFalse(adv_line.reconciled)
        self.assertEqual(abs(adv_line.amount_residual), 40000)
        # فاتورة أكبر من الباقي: يُخصَّص الباقي فقط وتبقى الفاتورة مفتوحة بالفرق
        ob2, inv2 = self.mk_ob_inv(amount=70000)
        with self.fails(UserError, 'يتجاوز رصيد الدفعة'):
            ch._add_allocation(ob2, 70000)
        self.late(ch, ob2, 40000)
        inv2.invalidate_recordset()
        self.assertEqual(inv2.amount_residual, 30000)
        self.assertEqual((ch.advance_open_amount, ch.adv_state), (0, 'applied'))
        self.assertTrue(adv_line.reconciled)
        self.assertEqual(len(self.bank_payments(ch)), 1)
        self.assertEqual(sum(self.live_entries(ch, 'adv_apply').mapped('amount')), 100000)
        ob3, _inv3 = self.mk_ob_inv(amount=1000)
        with self.fails(UserError, 'يتجاوز رصيد الدفعة'):
            ch._add_allocation(ob3, 1000)

    # ── تخصيص من البداية ─────────────────────────────────────────────
    def test_05_allocation_before_collection_takes_the_normal_path_and_the_rest_is_advance(self):
        ob, inv = self.mk_ob_inv(amount=70000)
        ch = self.mk_adv(amount=100000, allocs=[(ob, 70000)])
        self.present(ch)
        self.collect(ch)
        self.assertEqual(sorted(self.live_entries(ch).mapped('kind')), ['adv_post', 'collection'])
        self.assertEqual(self.live_entries(ch, 'collection').amount, 70000)
        self.assertEqual(self.live_entries(ch, 'adv_post').amount, 30000)
        pays = self.bank_payments(ch)
        self.assertEqual(sorted(pays.mapped('amount')), [30000, 70000])
        self.assertEqual(sum(pays.mapped('amount')), ch.amount, 'ما دخل البنك بالدفاتر = قيمة الشيك بالضبط')
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0)
        self.assertFalse(self.alloc_of(ch, ob).is_late)
        self.assertEqual((ch.advance_open_amount, ch.adv_state), (30000, 'open'))
        # الباقي يُخصَّص لاحقًا بقيد تحويل فقط
        ob2, inv2 = self.mk_ob_inv(amount=30000)
        self.late(ch, ob2, 30000)
        inv2.invalidate_recordset()
        self.assertEqual(inv2.amount_residual, 0)
        self.assertEqual(len(self.bank_payments(ch)), 2)
        self.assertEqual(ch.adv_state, 'applied')

    def test_06_fully_allocated_advance_cheque_books_no_advance(self):
        ob, inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_adv(allocs=[(ob, 100000)])
        self.present(ch)
        self.collect(ch)
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['collection'])
        self.assertEqual((ch.advance_posted_amount, ch.adv_state), (0, 'applied'))
        self.assertFalse(ch.adv_pending)

    def test_07_allocation_waiting_for_its_invoice_is_not_swallowed_by_the_advance(self):
        """تخصيص من البداية لالتزام بلا فاتورة مرحّلة يبقى معلّقًا بمساره المعتاد، ولا يدخل في مبلغ الدفعة المقدمة."""
        ob = self.mk_ob(amount=70000)
        ch = self.mk_adv(amount=100000, allocs=[(ob, 70000)])
        self.present(ch)
        self.collect(ch)
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['adv_post'])
        self.assertEqual(self.live_entries(ch).amount, 30000)
        al = self.alloc_of(ch, ob)
        self.assertTrue(al.acc_pending)
        inv = self.mk_invoice(amount=70000)
        ob.invoice_id = inv
        self.flush()
        self.assertFalse(al.acc_pending)
        self.assertEqual(sorted(self.live_entries(ch).mapped('kind')), ['adv_post', 'collection'])
        self.assertEqual(sum(self.bank_payments(ch).mapped('amount')), 100000)

    # ── التعليق وإعادة المحاولة ──────────────────────────────────────
    def test_08_missing_account_keeps_the_fact_and_defers_the_entry(self):
        self.settings.customer_advance_account_id = False
        self.assertIn('دفعات مقدمة من العملاء غير محدد', self.settings.config_status)
        ch = self.collected_adv()
        self.assertEqual(ch.state, 'collected', 'التحصيل واقعة بنكية لا تُمنع بسبب إعداد ناقص')
        self.assertTrue(ch.adv_pending)
        self.assertIn('غير محدد', ch.adv_note)
        self.assertFalse(ch.entry_ids)
        self.assertFalse(self.bank_payments(ch))
        self.assertEqual((ch.adv_state, ch.acc_pending_count), ('pending', 1))
        self.assertEqual(self.Cheque.search_count([('id', '=', ch.id), ('acc_pending_count', '>', 0)]), 1)
        self.assertIn('accounting_pending', self.events(ch))
        # تخصيص لاحق والإثبات ما زال معلّقًا: ينتظر الإثبات أولًا
        ob, inv = self.mk_ob_inv(amount=100000)
        al = self.late(ch, ob, 100000)
        self.assertTrue(al.acc_pending)
        self.assertIn('إثبات الدفعة', al.acc_note)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 100000)
        # إعادة المحاولة قبل ضبط الحساب تُبقي التعليق
        ch._do_acc_retry()
        self.flush()
        self.assertTrue(ch.adv_pending)
        # بعد ضبط الحساب: الإثبات ثم التخصيص بالترتيب
        self.settings.customer_advance_account_id = self._acc_adv_c
        ch._do_acc_retry()
        self.flush()
        self.assertFalse(ch.adv_pending)
        self.assertFalse(al.acc_pending)
        self.assertEqual(sorted(self.live_entries(ch).mapped('kind')), ['adv_apply', 'adv_post'])
        self.assertEqual(self.live_entries(ch, 'adv_post').payment_id.date, ch.collected_date)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0)
        self.assertEqual(ch.acc_pending_count, 0)
        with self.fails(UserError, 'لا يوجد ترحيل معلّق'):
            ch._do_acc_retry()

    def test_09_locked_period_defers_then_posts_with_an_explicit_date(self):
        ch = self.mk_adv()
        self.present(ch)
        self.company.fiscalyear_lock_date = self.d(0)
        self.collect(ch)
        self.assertEqual(ch.state, 'collected')
        self.assertTrue(ch.adv_pending)
        self.assertIn('مقفلة', ch.adv_note)
        self.assertFalse(ch.entry_ids)
        ch._do_acc_retry()
        self.flush()
        self.assertTrue(ch.adv_pending, 'نفس التاريخ المقفل يُبقي التعليق')
        ch._do_acc_retry(acc_date=self.d(1))
        self.flush()
        self.assertFalse(ch.adv_pending)
        self.assertEqual(self.live_entries(ch, 'adv_post').payment_id.date, self.d(1))
        self.assertEqual(ch.collected_date, self.d(0), 'تاريخ الواقعة لا يتغيّر بتاريخ القيد')

    def test_10_late_allocation_waits_for_a_posted_invoice(self):
        ch = self.collected_adv()
        ob = self.mk_ob(amount=100000)
        al = self.late(ch, ob, 100000)
        self.assertTrue(al.acc_pending)
        self.assertIn('فاتورة', al.acc_note)
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['adv_post'])
        self.assertEqual(ch.advance_open_amount, 100000, 'الرصيد بالدفاتر لم يُحوَّل بعد')
        inv = self.mk_invoice(amount=100000)
        ob.invoice_id = inv
        self.flush()
        self.assertFalse(al.acc_pending)
        self.assertEqual(al.acc_status, 'paid')
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0)
        self.assertEqual(len(self.bank_payments(ch)), 1)

    def test_11_late_allocation_in_a_locked_period_is_deferred(self):
        ch = self.mk_adv()
        self.present(ch, offset=-3)
        self.collect(ch, offset=-3)
        ob, inv = self.mk_ob_inv(amount=100000)
        self.company.fiscalyear_lock_date = self.d(0)
        al = self.late(ch, ob, 100000)
        self.assertTrue(al.acc_pending)
        self.assertIn('مقفلة', al.acc_note)
        ch._do_acc_retry(acc_date=self.d(1))
        self.flush()
        self.assertEqual(al.acc_status, 'paid')
        self.assertEqual(self.live_entries(ch, 'adv_apply').move_id.date, self.d(1))

    # ── الحراسة ──────────────────────────────────────────────────────
    def test_12_late_allocation_guards(self):
        ch = self.collected_adv()
        other, _i = self.mk_ob_inv(amount=5000, partner=self.cust2)
        with self.fails(ValidationError, 'مدين الشيك'):
            ch._add_allocation(other, 5000)
        payable, _b = self.mk_ob_inv(kind='in', amount=5000)
        with self.fails(UserError, 'لمستحقات العميل'):
            ch._add_allocation(payable, 5000)
        small, _i2 = self.mk_ob_inv(amount=5000)
        with self.fails(UserError, 'يتجاوز غير المغطى'):
            ch._add_allocation(small, 6000)
        with self.fails(UserError, 'أكبر من صفر'):
            ch._add_allocation(small, 0)
        # التزام مغطى بالكامل بشيك قائم آخر: لا تُضاف عليه دفعة مقدمة فوق التغطية
        covered, _i3 = self.mk_ob_inv(amount=8000)
        self.mk_open(amount=8000, allocs=[(covered, 8000)])
        with self.fails(UserError, 'يتجاوز غير المغطى'):
            ch._add_allocation(covered, 1000)
        # الكتابة المباشرة على التخصيص ممنوعة
        al = self.late(ch, small, 5000)
        with self.fails(UserError):
            al.write({'is_late': False})
        with self.fails(UserError):
            al.write({'amount': 1})
        with self.fails(UserError, 'تم تحصيله'):
            al.action_release(reason='خطأ')
        with self.fails(UserError):
            self.env['octa.cheque.allocation'].create({
                'cheque_id': ch.id, 'obligation_id': covered.id, 'amount': 10, 'is_late': True})

    def test_13_roles_for_late_allocation(self):
        ch = self.collected_adv()
        ob, _inv = self.mk_ob_inv(amount=100000)
        wiz = self.env['octa.cheque.action.wizard']
        for role in ('reader', 'custodian'):
            with self.fails(AccessError):
                wiz.with_user(self.users[role]).create({
                    'cheque_id': ch.id, 'action_key': 'allocate', 'obligation_id': ob.id, 'amount': 1000,
                }).action_confirm()
        wiz.with_user(self.users['accountant']).create({
            'cheque_id': ch.id, 'action_key': 'allocate', 'obligation_id': ob.id, 'amount': 100000,
        }).action_confirm()
        self.flush()
        self.assertEqual(ch.adv_state, 'applied')
        self.assertEqual(self.alloc_of(ch, ob).acc_status, 'paid')

    # ── إلغاء تخصيص لاحق ─────────────────────────────────────────────
    def test_14_unapply_restores_the_advance_and_reopens_the_invoice(self):
        ch = self.collected_adv()
        ob, inv = self.mk_ob_inv(amount=100000)
        al = self.late(ch, ob, 100000)
        with self.fails(UserError, 'سبب'):
            al.action_unapply_advance()
        with self.fails(AccessError):
            al.with_user(self.users['custodian']).action_unapply_advance(reason='فاتورة خطأ')
        al.action_unapply_advance(reason='خُصصت على فاتورة خطأ')
        self.flush()
        self.assertEqual((al.state, al.acc_status), ('released', 'none'))
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 100000)
        self.assertEqual(inv.payment_state, 'not_paid')
        self.assertEqual((ch.advance_open_amount, ch.unallocated_amount, ch.adv_state), (100000, 100000, 'open'))
        adv_line = self.line_on(self.live_entries(ch, 'adv_post').move_id, self._acc_adv_c)
        self.assertEqual(abs(adv_line.amount_residual), 100000)
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['adv_post', 'adv_unapply'])
        rev = self.live_entries(ch, 'adv_unapply')
        self.assert_balanced(rev.move_id)
        self.assertTrue(all(rev.move_id.line_ids.mapped('reconciled')), 'قيد العكس مقفل مع قيد التحويل الأصلي')
        self.assertEqual((ob.collected_by_cheque, ob.amount_open), (0, 100000))
        self.assertEqual(len(self.bank_payments(ch)), 1, 'قيد البنك لا يُمسّ')
        # الرصيد عاد متاحًا: يُخصَّص على الفاتورة الصحيحة
        ob2, inv2 = self.mk_ob_inv(amount=100000)
        self.late(ch, ob2, 100000)
        inv2.invalidate_recordset()
        self.assertEqual(inv2.amount_residual, 0)
        self.assertEqual(ch.adv_state, 'applied')
        with self.fails(UserError, 'موقوف'):
            al.action_unapply_advance(reason='مرة ثانية')

    # ── لا مساس بغير الدفعة المقدمة ──────────────────────────────────
    def test_15_with_the_switch_off_an_ordinary_unallocated_cheque_keeps_the_old_behaviour(self):
        """الإعداد معطَّل: الشيك العادي غير المخصص يبقى كما كان قبل الميزة — لا قيد عند التحصيل ولا تخصيص بعده."""
        self.settings.advance_auto_unallocated = False
        ch = self.mk_open(amount=100000)
        self.assertEqual(ch.payment_kind, 'obligation')
        self.present(ch)
        wiz = self.env['octa.cheque.action.wizard'].with_context(
            default_cheque_id=ch.id, default_action_key='collect').create({})
        self.assertFalse(wiz.auto_advance)
        self.collect(ch)
        self.assertEqual(ch.payment_kind, 'obligation')
        self.assertFalse(ch.entry_ids)
        self.assertFalse(ch.adv_pending)
        self.assertEqual(ch.adv_state, 'none')
        ob, _inv = self.mk_ob_inv(amount=100000)
        with self.fails(UserError, 'دفعة مقدمة'):
            ch._add_allocation(ob, 100000)
        with self.fails(UserError, 'دفعة مقدمة'):
            self.env['octa.cheque.action.wizard'].create({
                'cheque_id': ch.id, 'action_key': 'allocate', 'obligation_id': ob.id, 'amount': 100000,
            }).action_confirm()

    def test_16_previously_recorded_and_guarantee_are_untouched(self):
        ch = self.mk_cheque(amount=100000, payment_kind='advance')
        ch._do_approve_opening(custody='company', open_date=self.d(-1), location=self.loc, acc_previous=True,
                               note='كشف أرصدة افتتاحية')
        self.flush()
        self.present(ch)
        self.collect(ch)
        self.assertFalse(ch.entry_ids, 'مسجّل سابقًا: لا قيد أبدًا')
        self.assertFalse(ch.adv_pending)
        ob, inv = self.mk_ob_inv(amount=100000)
        al = self.late(ch, ob, 100000)        # تشغيلي فقط
        self.assertEqual(al.acc_status, 'none')
        self.assertFalse(ch.entry_ids)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 100000)
        with self.fails(ValidationError, 'الضمان'):
            self.mk_cheque(purpose='guarantee', guarantee_note='ضمان', payment_kind='advance')
        with self.fails(ValidationError, 'صادر'):
            self.mk_cheque(payment_kind='cash_withdrawal')

    def test_17_kind_is_locked_after_approval(self):
        ch = self.mk_adv()
        with self.fails(UserError, 'بيانات الهوية'):
            ch.payment_kind = 'obligation'
        draft = self.mk_cheque()
        draft.payment_kind = 'advance'       # المسودة تُعدَّل بحرية
        self.assertEqual(draft.payment_kind, 'advance')

    def test_18_set_kind_turns_an_open_unallocated_cheque_into_an_advance(self):
        ch = self.mk_open(amount=100000)
        with self.fails(AccessError):
            ch.with_user(self.users['accountant'])._do_set_kind(kind='advance', reason='دفعة حجز')
        with self.fails(UserError, 'سبب'):
            ch._do_set_kind(kind='advance', reason='')
        with self.fails(UserError, 'فقط'):
            ch._do_set_kind(kind='cash_withdrawal', reason='x')
        ch._do_set_kind(kind='advance', reason='دفعة حجز قبل تأكيد العقد')
        self.assertEqual(ch.payment_kind, 'advance')
        self.assertIn('correction', self.events(ch))
        with self.fails(UserError, 'بالفعل'):
            ch._do_set_kind(kind='advance', reason='x')
        self.present(ch)
        self.collect(ch)
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['adv_post'])
        with self.fails(UserError):
            ch._do_set_kind(kind='obligation', reason='بعد التحصيل')

    def test_19_endorsement_is_refused_for_an_advance_cheque(self):
        ch = self.mk_adv()
        sob = self.mk_ob(direction='payable', amount=100000)
        with self.fails(UserError, 'سداد التزامات'):
            self.endorse(ch, self.supplier, [(sob, 100000)])

    def test_20_replacement_carries_the_kind_and_the_open_amount(self):
        old = self.mk_adv()
        rep = self.mk_repl(old, [{'amount': 100000, 'date_offset': -1}])
        self.assertEqual(rep.old_moved_total, 100000)
        self.assertEqual(rep.difference, 0, 'غير المخصص من الدفعة قيمة منقولة لا فرق يحتاج قرارًا')
        rep.action_confirm()
        self.flush()
        new = rep.result_new_ids
        self.assertEqual((old.state, new.state, new.payment_kind), ('replaced', 'open', 'advance'))
        self.present(new)
        self.collect(new)
        self.assertEqual(self.live_entries(new).mapped('kind'), ['adv_post'])
        self.assertFalse(old.entry_ids)
        mixed = self.mk_repl(self.mk_adv(amount=1000) | self.mk_open(amount=1000), [{'amount': 2000}])
        with self.fails(UserError, 'لا يُجمع'):
            mixed.action_confirm()

    def test_21_rejected_advance_cheque_posts_nothing(self):
        ch = self.mk_adv()
        self.present(ch)
        self.reject(ch)
        self.assertFalse(ch.entry_ids)
        self.assertFalse(ch.adv_pending)
        self.back_from_bank(ch)
        self.present(ch)
        self.collect(ch)
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['adv_post'])
        self.assertEqual(len(self.bank_payments(ch)), 1)

    def test_22_receivable_typed_advance_account_shows_on_the_partner(self):
        """حساب دفعات مقدمة من نوع ذمم: تعمل الدورة نفسها ويظهر الرصيد على العميل."""
        acc = self._mk_account('دفعات مقدمة عملاء (ذمم)', '120951', 'asset_receivable')
        self.settings.customer_advance_account_id = acc
        ch = self.collected_adv()
        ob, inv = self.mk_ob_inv(amount=100000)
        self.late(ch, ob, 100000)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0)
        self.assertEqual((ob.collected_by_cheque, ob.other_settled, ob.cash_other, ob.amount_open), (100000, 0, 0, 0))
        adv_line = self.line_on(self.live_entries(ch, 'adv_post').move_id, acc)
        self.assertTrue(adv_line.reconciled)

    def test_23_changing_the_settings_account_later_does_not_break_the_transfer(self):
        ch = self.collected_adv()
        other = self._mk_account('دفعات مقدمة جديدة', '210952', 'liability_current')
        self.settings.customer_advance_account_id = other
        ob, inv = self.mk_ob_inv(amount=100000)
        self.late(ch, ob, 100000)
        move = self.live_entries(ch, 'adv_apply').move_id
        self.assertTrue(self.line_on(move, self._acc_adv_c), 'التحويل من الحساب الذي أُثبتت فيه الدفعة فعلًا')
        self.assertFalse(self.line_on(move, other))
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0)

    def test_24_batch_line_creates_an_advance_cheque_without_the_unallocated_warning(self):
        batch = self.env['octa.cheque.receipt.batch'].create({'partner_id': self.cust.id, 'location_id': self.loc.id})
        Line = self.env['octa.cheque.receipt.batch.line']
        common = {'batch_id': batch.id, 'cheque_date': self.d(10), 'amount': 5000, 'drawee_bank_id': self.bank_a.id}
        adv = Line.create(dict(common, cheque_number='770001', drawer_account_no='7700001', payment_kind='advance'))
        plain = Line.create(dict(common, cheque_number='770002', drawer_account_no='7700002'))
        _errors, warnings = batch._collect_issues(adv | plain)
        self.assertEqual(len(warnings), 1)
        self.assertIn('770002', warnings[0])
        self.assertIn('دفعة مقدمة', warnings[0])
        batch.action_receive()
        self.flush()
        self.assertEqual(adv.cheque_id.payment_kind, 'advance')
        self.assertEqual(plain.cheque_id.payment_kind, 'obligation')

    def test_25_dashboard_shows_open_advances_only_when_they_exist(self):
        keys = [c['key'] for c in self.Cheque.get_dashboard_data({})['cards']]
        self.assertNotIn('adv_open_in', keys)
        ch = self.collected_adv(amount=100000)
        ob, _inv = self.mk_ob_inv(amount=30000)
        self.late(ch, ob, 30000)
        card = next(c for c in self.Cheque.get_dashboard_data({})['cards'] if c['key'] == 'adv_open_in')
        self.assertEqual((card['count'], card['by_currency'][0]['amount']), (1, 70000))
        self.assertEqual(self.Cheque.search_count(card['domain']), 1)

    def test_26_import_file_can_mark_a_cheque_as_an_advance(self):
        batch = self.env['octa.cheque.receipt.batch'].create({'partner_id': self.cust.id, 'location_id': self.loc.id})
        bank = self.bank_a.name
        text = 'رقم الشيك,تاريخ الشيك,القيمة,البنك,حساب الساحب,نوع الشيك\n' + '\n'.join([
            '810001,%s,50000,%s,9100001,دفعة مقدمة' % (self.d(10), bank),      # بلا تخصيص وبلا تنبيه
            '810002,%s,50000,%s,9100002,' % (self.d(10), bank),                 # عادي بلا تخصيص: تنبيه
            '810003,%s,50000,%s,9100003,نوع غريب' % (self.d(10), bank),         # خطأ
        ])
        imp = self.env['octa.cheque.receipt.import'].create({
            'batch_id': batch.id, 'source': 'paste', 'pasted_text': text})
        imp.action_preview()
        self.assertEqual((imp.ok_count, imp.warn_count, imp.error_count), (1, 1, 1))
        imp.skip_errors = True
        imp.action_apply()
        self.assertEqual({l.cheque_number: l.payment_kind for l in batch.line_ids},
                         {'810001': 'advance', '810002': 'obligation'})

    def test_27_closing_a_refunded_advance_needs_the_books_settled_first(self):
        ch = self.collected_adv()
        ob, _inv = self.mk_ob_inv(amount=60000)
        al = self.late(ch, ob, 60000)                         # الباقي 40 ألفًا
        with self.fails(AccessError):
            ch.with_user(self.users['accountant'])._do_adv_close(reason='رد الباقي')
        with self.fails(UserError, 'سبب'):
            ch._do_adv_close(reason='')
        with self.fails(UserError, 'مفتوحًا بالدفاتر'):
            ch._do_adv_close(reason='رد الباقي للعميل')
        # المحاسب يسجّل رد الباقي من البنك ويسوّيه مع سطر الدفعة في حساب الدفعات المقدمة
        refund = self.env['account.payment'].create({
            'payment_type': 'outbound', 'partner_type': 'customer', 'partner_id': self.cust.id, 'amount': 40000,
            'journal_id': self.journal.id, 'destination_account_id': self._acc_adv_c.id})
        refund.action_post()
        adv_line = self.line_on(self.live_entries(ch, 'adv_post').move_id, self._acc_adv_c)
        (adv_line | self.line_on(refund.move_id, self._acc_adv_c)).reconcile()
        self.assertTrue(adv_line.reconciled)
        ch._do_adv_close(reason='إلغاء الحجز — رُدّ الباقي بتحويل بنكي رقم 55')
        self.flush()
        self.assertEqual((ch.adv_closed, ch.adv_state, ch.unallocated_amount), (True, 'closed', 40000))
        self.assertIn('advance_closed', self.events(ch))
        self.assertNotIn('adv_open_in', [c['key'] for c in self.Cheque.get_dashboard_data({})['cards']])
        ob2, _i = self.mk_ob_inv(amount=1000)
        with self.fails(UserError, 'أُقفل'):
            ch._add_allocation(ob2, 1000)
        with self.fails(UserError, 'أُقفل'):
            al.action_unapply_advance(reason='بعد الإقفال')
        with self.fails(UserError, 'لا يوجد رصيد'):
            ch._do_adv_close(reason='مرة ثانية')
        with self.fails(AccessError):
            ch.with_user(self.users['accountant'])._do_adv_reopen(reason='x')
        ch._do_adv_reopen(reason='أُقفل بالخطأ')
        self.assertEqual((ch.adv_closed, ch.adv_state), (False, 'open'))
        self.assertIn('advance_reopened', self.events(ch))
        with self.fails(UserError, 'غير مقفل'):
            ch._do_adv_reopen(reason='مرة ثانية')

    def test_28_accounting_dates_cannot_precede_the_advance(self):
        ch = self.collected_adv()
        ob, _inv = self.mk_ob_inv(amount=100000)
        with self.fails(UserError, 'لا يسبق تاريخ إثبات الدفعة'):
            ch.with_context(octa_acc_date=self.d(-1))._add_allocation(ob, 100000)
        ch.with_context(octa_acc_date=self.d(2))._add_allocation(ob, 100000)
        self.flush()
        self.assertEqual(self.live_entries(ch, 'adv_apply').move_id.date, self.d(2))
        with self.fails(UserError, 'لا يسبق تاريخ قيد التخصيص'):
            self.alloc_of(ch, ob).with_context(octa_acc_date=self.d(1)).action_unapply_advance(reason='تاريخ أسبق')

    def test_29_obligation_shows_the_partner_open_advances_and_preselects_itself(self):
        """من الالتزام: «دفعات مقدمة مفتوحة» للشريك نفسه وفي اتجاهه، وزر التخصيص يقترح الالتزام والمبلغ الممكن."""
        ch = self.collected_adv(amount=100000)
        self.collected_adv(amount=7000, partner=self.cust2)              # دفعة شريك آخر لا تظهر
        ob, _inv = self.mk_ob_inv(amount=60000)
        self.assertEqual(ob.advance_available, 100000)
        act = ob.action_open_partner_advances()
        self.assertEqual(self.Cheque.search(act['domain']), ch)
        opened = ch.with_context(**act['context']).action_add_allocation()
        self.assertEqual((opened['context']['default_obligation_id'], opened['context']['default_amount']),
                         (ob.id, 60000))
        self.env['octa.cheque.action.wizard'].with_context(**opened['context']).create({}).action_confirm()
        self.flush()
        self.assertEqual((ob.state, ch.unallocated_amount), ('closed', 40000))
        ob.invalidate_recordset(['advance_available'])
        self.assertEqual(ob.advance_available, 0, 'التزام مقفل: لا يُعرض عليه شيء')
        payable, _bill = self.mk_ob_inv(kind='in', amount=5000)
        self.assertEqual(payable.advance_available, 0, 'مستحق مورد لا يرى دفعات العملاء')
        small = self.mk_ob(amount=1000)
        self.assertEqual(small.advance_available, 40000)
        # الدخول بلا سياق التزام، أو بالتزام شريك آخر، لا يقترح شيئًا
        self.assertNotIn('default_obligation_id', ch.action_add_allocation()['context'])
        foreign = self.mk_ob(amount=1000, partner=self.cust2)
        self.assertNotIn('default_obligation_id',
                         ch.with_context(octa_apply_obligation_id=foreign.id).action_add_allocation()['context'])


@tagged('post_install', '-at_install', 'octa_cheque')
class TestAdvanceOutgoing(AdvanceCase):

    def setUp(self):
        super().setUp()
        self.setup_advance()

    def cashed_adv(self, amount=50000.0, offset=1, **kw):
        ch = self.deliver_out(self.mk_out(amount=amount, payment_kind='advance', **kw))
        ch._do_cash_out(date=self.d(offset))
        self.flush()
        return ch

    def test_01_supplier_advance_then_full_late_allocation(self):
        ch = self.deliver_out(self.mk_out(amount=50000, payment_kind='advance'))
        self.assertFalse(ch.entry_ids, 'التسليم لا يُثبت شيئًا في سياسة التحصيل / الصرف')
        ch._do_cash_out(date=self.d(1))
        self.flush()
        entry = self.live_entries(ch)
        self.assertEqual(entry.mapped('kind'), ['adv_post'])
        pay = entry.payment_id
        self.assertEqual((pay.payment_type, pay.partner_id, pay.amount, pay.date),
                         ('outbound', self.supplier, 50000, self.d(1)))
        self.assertEqual(pay.destination_account_id, self._acc_adv_s)
        adv = self.line_on(pay.move_id, self._acc_adv_s)
        self.assertEqual((adv.debit, adv.credit), (50000, 0))
        self.assert_balanced(pay.move_id)
        self.assertEqual((ch.advance_open_amount, ch.adv_state), (50000, 'open'))
        # وصلت فاتورة المورد
        ob, bill = self.mk_ob_inv(kind='in', amount=50000)
        al = self.late(ch, ob, 50000)
        self.assertTrue(al.is_late)
        move = self.live_entries(ch, 'adv_apply').move_id
        self.assert_balanced(move)
        cr = self.line_on(move, self._acc_adv_s)
        self.assertEqual((cr.credit, cr.debit), (50000, 0))
        dr = move.line_ids - cr
        self.assertEqual((dr.debit, dr.account_id.account_type, dr.partner_id), (50000, 'liability_payable', self.supplier))
        bill.invalidate_recordset()
        self.assertEqual(bill.amount_residual, 0)
        self.assertEqual(len(self.bank_payments(ch)), 1)
        self.assertTrue(adv.reconciled)
        self.assertEqual((ch.advance_open_amount, ch.adv_state, ob.state), (0, 'applied', 'closed'))

    def test_02_partial_late_allocation_on_a_supplier_bill(self):
        ch = self.cashed_adv(amount=50000)
        ob, bill = self.mk_ob_inv(kind='in', amount=20000)
        self.late(ch, ob, 20000)
        bill.invalidate_recordset()
        self.assertEqual(bill.amount_residual, 0)
        self.assertEqual((ch.advance_open_amount, ch.adv_state), (30000, 'open'))
        receivable, _i = self.mk_ob_inv(amount=1000)
        with self.fails(UserError, 'لمستحقات المورد'):
            ch._add_allocation(receivable, 1000)

    def test_03_allocated_part_normal_and_the_rest_advance(self):
        ob, bill = self.mk_ob_inv(kind='in', amount=30000)
        ch = self.deliver_out(self.mk_out(amount=50000, payment_kind='advance', allocs=[(ob, 30000)]))
        ch._do_cash_out(date=self.d(1))
        self.flush()
        self.assertEqual(sorted(self.live_entries(ch).mapped('kind')), ['adv_post', 'cash'])
        self.assertEqual(self.live_entries(ch, 'cash').amount, 30000)
        self.assertEqual(self.live_entries(ch, 'adv_post').amount, 20000)
        self.assertEqual(sum(self.bank_payments(ch).mapped('amount')), 50000)
        bill.invalidate_recordset()
        self.assertEqual(bill.amount_residual, 0)

    def test_04_missing_supplier_account_defers(self):
        self.settings.supplier_advance_account_id = False
        ch = self.cashed_adv()
        self.assertEqual(ch.state, 'cashed')
        self.assertTrue(ch.adv_pending)
        self.assertFalse(ch.entry_ids)
        self.settings.supplier_advance_account_id = self._acc_adv_s
        ch._do_acc_retry()
        self.flush()
        self.assertFalse(ch.adv_pending)
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['adv_post'])

    def test_05_unapply_on_a_supplier_bill(self):
        ch = self.cashed_adv(amount=50000)
        ob, bill = self.mk_ob_inv(kind='in', amount=50000)
        al = self.late(ch, ob, 50000)
        al.action_unapply_advance(reason='فاتورة مورد خطأ')
        self.flush()
        bill.invalidate_recordset()
        self.assertEqual(bill.amount_residual, 50000)
        self.assertEqual((ch.advance_open_amount, ch.adv_state), (50000, 'open'))

    def test_06_unallocated_advance_still_needs_the_financial_approver(self):
        ch = self.mk_out(amount=50000, payment_kind='advance')
        with self.fails(AccessError):
            ch.with_user(self.users['accountant']).action_approve_issue()
        ch.with_user(self.users['approver']).action_approve_issue()
        self.assertEqual(ch.state, 'open')


@tagged('post_install', '-at_install', 'octa_cheque')
class TestAdvancePolicies(AdvanceCase):
    """سياسة «سجل فقط»، «أوراق القبض»، وتفعيل الترحيل بعد وقائع قديمة."""

    def test_01_register_mode_is_operational_only(self):
        ch = self.collected_adv()
        self.assertFalse(ch.entry_ids)
        self.assertFalse(ch.adv_pending)
        self.assertEqual(ch.adv_state, 'open')
        ob, _inv = self.mk_ob_inv(amount=60000)
        al = self.late(ch, ob, 60000)
        self.assertTrue(al.is_late)
        self.assertEqual(al.acc_status, 'none')
        self.assertFalse(ch.entry_ids)
        self.assertEqual((ch.unallocated_amount, ch.adv_state), (40000, 'open'))
        self.assertEqual(ob.collected_by_cheque, 60000)
        ob2 = self.mk_ob(amount=40000)
        self.late(ch, ob2, 40000)
        self.assertEqual(ch.adv_state, 'applied')
        # الإلغاء التشغيلي يعيد الرصيد دون أي قيد
        al.action_unapply_advance(reason='تصحيح')
        self.flush()
        self.assertEqual((al.state, ch.unallocated_amount, ch.adv_state), ('released', 60000, 'open'))
        self.assertFalse(ch.entry_ids)

    def test_02_notes_policy_refuses_the_kind_with_a_clear_message(self):
        self.setup_accounting('notes')
        self.assertIn('غير مدعومة', self.settings.config_status)
        ch = self.mk_cheque(payment_kind='advance')
        with self.fails(UserError, 'غير مدعوم'):
            ch.action_approve_receipt()
        plain = self.mk_open()
        with self.fails(UserError, 'غير مدعوم'):
            plain._do_set_kind(kind='advance', reason='x')

    def test_03_no_retroactive_bank_entry_after_posting_is_enabled(self):
        """شيك حُصّل والترحيل غير مفعّل: تفعيل الترحيل لاحقًا لا يولّد له قيد بنك، والتخصيص عليه تشغيلي فقط."""
        ch = self.collected_adv()
        self.assertFalse(ch.entry_ids)
        self.setup_advance()
        ch._acc_sync()
        self.flush()
        self.assertFalse(ch.entry_ids)
        self.assertFalse(ch.adv_pending)
        ob, inv = self.mk_ob_inv(amount=100000)
        al = self.late(ch, ob, 100000)
        self.assertFalse(ch.entry_ids)
        self.assertFalse(self.bank_payments(ch))
        self.assertFalse(al.acc_pending)
        self.assertIn('لا رصيد دفعة مقدمة', al.acc_note)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 100000)
        with self.fails(UserError, 'لا يوجد ترحيل معلّق'):
            ch._do_acc_retry()

    def test_04_register_mode_close_needs_only_a_documented_reason(self):
        ch = self.collected_adv()
        ch._do_adv_close(reason='رد الدفعة للعميل نقدًا — إيصال 15')
        self.assertEqual(ch.adv_state, 'closed')
        ob = self.mk_ob(amount=1000)
        with self.fails(UserError, 'أُقفل'):
            ch._add_allocation(ob, 1000)
        ch._do_adv_reopen(reason='تصحيح')
        self.late(ch, ob, 1000)
        self.assertEqual((ch.adv_state, ch.unallocated_amount), ('open', 99000))


@tagged('post_install', '-at_install', 'octa_cheque')
class TestAdvanceAuto(AdvanceCase):
    """غير المخصص من شيك «سداد التزامات» يُعامل كدفعة مقدمة تلقائيًا عند تأكيد التحصيل / الصرف (إعداد الشركة، مفعَّل
    افتراضيًا)، فلا يدخل البنك مبلغ بلا قيد ولا يبقى شيك محصَّل بلا مسار للتخصيص."""

    def collect_wizard(self, ch, key='collect'):
        return self.env['octa.cheque.action.wizard'].with_context(
            default_cheque_id=ch.id, default_action_key=key).create({})

    def test_01_unallocated_ordinary_cheque_is_booked_as_an_advance_at_collection(self):
        self.setup_advance()
        self.assertTrue(self.settings.advance_auto_unallocated, 'مفعَّل افتراضيًا')
        ch = self.mk_open(amount=100000)
        self.assertEqual(ch.payment_kind, 'obligation')
        self.present(ch)
        self.assertTrue(self.collect_wizard(ch).auto_advance, 'المعالج ينبّه قبل التأكيد')
        self.collect(ch)
        self.assertEqual((ch.payment_kind, ch.adv_state), ('advance', 'open'))
        post = self.live_entries(ch)
        self.assertEqual(post.mapped('kind'), ['adv_post'])
        self.assert_balanced(post.move_id)
        credit = self.line_on(post.move_id, self._acc_adv_c)
        self.assertEqual((credit.credit, credit.partner_id), (100000, ch.partner_id.commercial_partner_id))
        collected = ch.event_ids.filtered(lambda e: e.event_type == 'collected')
        self.assertIn('دفعة مقدمة', collected.reason, 'التحويل التلقائي موثَّق في حدث التحصيل نفسه')
        # التخصيص بعد التحصيل: قيد تحويل وتسوية للفاتورة بلا قيد بنك ثانٍ
        ob, inv = self.mk_ob_inv(amount=60000)
        self.late(ch, ob, 60000)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0)
        self.assertEqual(len(self.bank_payments(ch)), 1)
        self.assertEqual((ch.advance_open_amount, ch.adv_state), (40000, 'open'))
        # إعادة المزامنة لا تكرر شيئًا
        ch._acc_sync()
        ch._acc_sync(origin='collect')
        self.flush()
        self.assertEqual(sorted(self.live_entries(ch).mapped('kind')), ['adv_apply', 'adv_post'])

    def test_02_partly_allocated_cheque_books_the_rest_as_advance(self):
        self.setup_advance()
        ob, inv = self.mk_ob_inv(amount=70000)
        ch = self.mk_open(amount=100000, allocs=[(ob, 70000)])
        self.present(ch)
        self.collect(ch)
        self.assertEqual(ch.payment_kind, 'advance')
        self.assertEqual(sorted(self.live_entries(ch).mapped('kind')), ['adv_post', 'collection'])
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0, 'المخصَّص يسلك المسار المعتاد')
        self.assertEqual(self.live_entries(ch, 'adv_post').amount, 30000)
        self.assertEqual(sum(self.bank_payments(ch).mapped('amount')), 100000, 'البنك استلم قيمة الشيك كاملة بالدفاتر')
        self.assertEqual((ch.advance_open_amount, ch.unallocated_amount), (30000, 30000))

    def test_03_fully_allocated_cheque_is_left_as_it_is(self):
        self.setup_advance()
        ob, inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(ob, 100000)])
        self.present(ch)
        self.assertFalse(self.collect_wizard(ch).auto_advance)
        self.collect(ch)
        self.assertEqual((ch.payment_kind, ch.adv_state), ('obligation', 'none'))
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['collection'])
        self.assertNotIn('دفعة مقدمة', ch.event_ids.filtered(lambda e: e.event_type == 'collected').reason or '')

    def test_04_outgoing_unallocated_cheque_becomes_a_supplier_advance(self):
        self.setup_advance()
        ch = self.deliver_out(self.mk_out(amount=50000))
        self.assertTrue(self.collect_wizard(ch, 'cash_out').auto_advance)
        ch._do_cash_out(date=self.d(0))
        self.flush()
        self.assertEqual((ch.payment_kind, ch.adv_state), ('advance', 'open'))
        post = self.live_entries(ch)
        self.assertEqual(post.mapped('kind'), ['adv_post'])
        self.assertEqual(self.line_on(post.move_id, self._acc_adv_s).debit, 50000)
        self.assertIn('دفعة مقدمة', ch.event_ids.filtered(lambda e: e.event_type == 'issue_cashed').reason)
        ob, bill = self.mk_ob_inv(kind='in', amount=50000)
        self.late(ch, ob, 50000)
        bill.invalidate_recordset()
        self.assertEqual((bill.amount_residual, ch.adv_state), (0, 'applied'))
        self.assertEqual(len(self.bank_payments(ch)), 1)

    def test_05_register_mode_marks_the_cheque_operationally(self):
        """سياسة «سجل فقط»: لا قيود، لكن المبلغ غير المخصص يصير رصيد دفعة يُخصَّص لاحقًا بدل أن يبقى بلا مسار."""
        ch = self.mk_open(amount=100000)
        self.present(ch)
        self.collect(ch)
        self.assertEqual((ch.payment_kind, ch.adv_state), ('advance', 'open'))
        self.assertFalse(ch.entry_ids)
        ob = self.mk_ob(amount=100000)
        self.late(ch, ob, 100000)
        self.assertEqual((ob.collected_by_cheque, ob.state, ch.adv_state), (100000, 'closed', 'applied'))
        self.assertFalse(ch.entry_ids)

    def test_06_notes_policy_is_left_alone(self):
        self.setup_accounting('notes')
        ch = self.mk_open(amount=100000)
        self.present(ch)
        self.assertFalse(self.collect_wizard(ch).auto_advance)
        self.collect(ch)
        self.assertEqual((ch.payment_kind, ch.adv_state), ('obligation', 'none'))

    def test_07_previously_recorded_cheque_gets_no_entry(self):
        self.setup_advance()
        ch = self.mk_cheque(amount=100000)
        ch._do_approve_opening(custody='company', open_date=self.d(-1), location=self.loc, acc_previous=True,
                               note='كشف أرصدة افتتاحية')
        self.flush()
        self.present(ch)
        self.collect(ch)
        self.assertEqual(ch.payment_kind, 'advance', 'تشغيليًا فقط')
        self.assertFalse(ch.entry_ids, 'مسجّل سابقًا: لا قيد أبدًا')
        self.assertFalse(ch.adv_pending)

    def test_08_cheque_collected_by_the_endorsee_is_not_an_advance(self):
        """شيك مظهَّر حصّله المورد: المال لم يدخل بنك الشركة، فلا يُعامل الباقي كدفعة مقدمة. (مع الترحيل لا يُظهَّر أصلًا
        شيك عليه مبلغ غير مخصص على جهة العميل، فالحالة تخص «سجل فقط».)"""
        c_ob = self.mk_ob(amount=60000)
        s_ob = self.mk_ob(amount=100000, direction='payable')
        ch = self.mk_open(amount=100000, allocs=[(c_ob, 60000)])      # 40,000 غير مخصصة على جهة العميل
        self.endorse(ch, self.supplier, [(s_ob, 100000)])
        ch._do_endorsement_collected(date=self.d(2), ref='إيصال المورد')
        self.flush()
        self.assertEqual((ch.state, ch.payment_kind, ch.adv_state), ('collected', 'obligation', 'none'))
        self.assertFalse(ch.entry_ids)
        with self.fails(UserError, 'المورد المظهَّر له'):
            ch._do_set_kind(kind='advance', reason='محاولة')
        # ومع الترحيل: التظهير نفسه يشترط تخصيص كامل قيمة الشيك على العميل
        self.setup_advance()
        c2 = self.mk_ob(amount=60000)
        s2 = self.mk_ob(amount=100000, direction='payable')
        other = self.mk_open(amount=100000, allocs=[(c2, 60000)])
        with self.fails(UserError, 'تخصيص كامل قيمة الشيك'):
            self.endorse(other, self.supplier, [(s2, 100000)])

    def test_09_kind_fixed_after_collection_only_where_nothing_is_posted(self):
        """شيك حُصّل قبل الميزة (أو والإعداد معطَّل) وعليه مبلغ غير مخصص: يُحوَّل لدفعة مقدمة تشغيليًا بقرار معتمد."""
        self.settings.advance_auto_unallocated = False
        ch = self.mk_open(amount=100000)
        self.present(ch)
        self.collect(ch)
        self.assertEqual(ch.payment_kind, 'obligation')
        with self.fails(AccessError):
            ch.with_user(self.users['accountant'])._do_set_kind(kind='advance', reason='x')
        with self.fails(UserError, 'فقط'):
            ch._do_set_kind(kind='cash_withdrawal', reason='x')
        ch._do_set_kind(kind='advance', reason='دفعة حجز حُصّلت قبل الميزة')
        self.assertEqual((ch.payment_kind, ch.adv_state), ('advance', 'open'))
        ob = self.mk_ob(amount=100000)
        self.late(ch, ob, 100000)
        self.assertEqual((ob.state, ch.adv_state), ('closed', 'applied'))
        with self.fails(UserError, 'فقط'):
            ch._do_set_kind(kind='obligation', reason='رجوع')
        # شيك مخصَّص بالكامل لا يُحوَّل
        ob2 = self.mk_ob(amount=5000)
        full = self.mk_open(amount=5000, allocs=[(ob2, 5000)])
        self.present(full)
        self.collect(full)
        with self.fails(UserError, 'غير مخصص'):
            full._do_set_kind(kind='advance', reason='x')

    def test_10_no_conversion_after_collection_when_posting_is_on(self):
        self.setup_advance()
        self.settings.advance_auto_unallocated = False
        ch = self.mk_open(amount=100000)
        self.present(ch)
        self.collect(ch)
        self.assertFalse(ch.entry_ids)
        with self.fails(UserError, 'بأثر رجعي'):
            ch._do_set_kind(kind='advance', reason='محاولة')
        self.assertEqual(ch.payment_kind, 'obligation')

    def test_11_missing_account_defers_the_automatic_advance(self):
        self.setup_advance(customer=False)
        ch = self.mk_open(amount=100000)
        self.present(ch)
        self.collect(ch)
        self.assertEqual((ch.state, ch.payment_kind, ch.adv_state), ('collected', 'advance', 'pending'))
        self.assertTrue(ch.adv_pending)
        self.assertFalse(ch.entry_ids)
        self.settings.customer_advance_account_id = self._acc_adv_c
        ch._do_acc_retry()
        self.flush()
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['adv_post'])
        self.assertEqual(ch.adv_state, 'open')

    def test_12_results_entered_from_a_portfolio_follow_the_same_rule(self):
        """التحصيل الجماعي (حافظة / استيراد نتائج البنك) يمر على الإجراء نفسه."""
        self.setup_advance()
        a = self.mk_open(amount=10000)
        b = self.mk_open(amount=20000)
        for ch in (a, b):
            self.present(ch)
        (a | b)._do_collect(date=self.d(0))
        self.flush()
        self.assertEqual((a | b).mapped('payment_kind'), ['advance', 'advance'])
        self.assertEqual(sorted((a | b).mapped('advance_open_amount')), [10000, 20000])


@tagged('post_install', '-at_install', 'octa_cheque')
class TestPaymentAlwaysHasAnEntry(AdvanceCase):
    """مع تطبيق المحاسبة الكامل لا يُنشئ أودو قيدًا لدفعة طريقة دفعها بلا «حساب معلّق». المحرك يضمن القيد دائمًا."""

    def _full_accounting(self):
        """يحاكي وجود تطبيق المحاسبة الكامل: دفعات بلا حساب معلّق لا تولّد قيدًا من تلقاء نفسها."""
        self.journal.inbound_payment_method_line_ids.payment_account_id = False
        self.journal.outbound_payment_method_line_ids.payment_account_id = False
        return patch.object(type(self.env['account.move']), '_get_invoice_in_payment_state',
                            lambda self: 'in_payment')

    def test_01_core_payment_without_outstanding_account_has_no_entry(self):
        """توثيق سلوك أودو الذي يحمي منه المحرك."""
        with self._full_accounting():
            pay = self.env['account.payment'].create({
                'payment_type': 'inbound', 'partner_type': 'customer', 'partner_id': self.cust.id,
                'amount': 100.0, 'journal_id': self.journal.id})
            pay.action_post()
            self.assertFalse(pay.move_id)

    def test_02_collection_still_posts_and_settles_the_invoice(self):
        self.setup_advance()
        ob, inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        with self._full_accounting():
            self.collect(ch)
            pay = ch.entry_ids.payment_id
            self.assertTrue(pay.move_id, 'دفعة التحصيل لها قيد دائمًا')
            self.assertEqual(pay.move_id.state, 'posted')
            self.assertTrue(pay.outstanding_account_id)
            inv.invalidate_recordset()
            self.assertEqual(inv.amount_residual, 0)
            self.assertEqual(ch.entry_ids.move_id, pay.move_id)

    def test_03_advance_still_posts_to_the_advance_account(self):
        self.setup_advance()
        ch = self.mk_adv()
        self.present(ch)
        with self._full_accounting():
            self.collect(ch)
            pay = self.live_entries(ch, 'adv_post').payment_id
            self.assertTrue(pay.move_id)
            self.assertTrue(self.line_on(pay.move_id, self._acc_adv_c))
            ob, inv = self.mk_ob_inv(amount=100000)
            self.late(ch, ob, 100000)
            inv.invalidate_recordset()
            self.assertEqual(inv.amount_residual, 0)


@tagged('post_install', '-at_install', 'octa_cheque')
class TestEngineForChequeRoles(AdvanceCase):
    """أدوار الشيكات لا تشترط صلاحيات تطبيق المحاسبة: المحرك يقرأ الفواتير والحسابات وينشئ القيود بصلاحيته هو
    بعد أن يتحقق من دور المستخدم في الشيكات."""

    def setUp(self):
        super().setUp()
        self.setup_advance()
        self.acct = self.users['accountant']
        self.assertFalse(self.acct.has_group('account.group_account_invoice'))

    def fresh(self):
        """حدود طلب جديد: يكتب المؤجَّل ويفرغ الذاكرة المؤقتة، فتُفحص صلاحية القراءة فعلًا كما في التشغيل الحقيقي."""
        self.env.flush_all()
        self.env.invalidate_all()

    def test_01_plain_collection_posts_for_a_cheque_accountant(self):
        ob, inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(allocs=[(ob, 100000)]).with_user(self.acct)
        self.fresh()
        ch._do_present(bank=self.bank_mine, journal=self.journal, date=self.d(0))
        self.fresh()
        ch._do_collect(date=self.d(0))
        self.fresh()
        self.assertEqual(inv.amount_residual, 0)
        self.assertEqual(self.live_entries(ch.sudo()).mapped('kind'), ['collection'])

    def test_02_advance_cycle_for_a_cheque_accountant(self):
        ch = self.mk_adv().with_user(self.acct)
        self.fresh()
        ch._do_present(bank=self.bank_mine, journal=self.journal, date=self.d(0))
        self.fresh()
        ch._do_collect(date=self.d(0))
        self.fresh()
        self.assertEqual(self.live_entries(ch.sudo()).mapped('kind'), ['adv_post'])
        ob, inv = self.mk_ob_inv(amount=100000)
        self.fresh()
        ch._add_allocation(ob.with_user(self.acct), 100000)
        self.fresh()
        self.assertEqual(inv.amount_residual, 0)
        al = self.alloc_of(ch.sudo(), ob)
        self.fresh()
        al.with_user(self.acct).action_unapply_advance(reason='تجربة الإلغاء بدور محاسب الشيكات')
        self.fresh()
        self.assertEqual(inv.amount_residual, 100000)
        self.assertEqual(ch.sudo().adv_state, 'open')

    def test_03_outgoing_cash_posts_for_a_cheque_accountant(self):
        ob, bill = self.mk_ob_inv(kind='in', amount=50000)
        ch = self.deliver_out(self.mk_out(allocs=[(ob, 50000)])).with_user(self.acct)
        self.fresh()
        ch._do_cash_out(date=self.d(0))
        self.fresh()
        self.assertEqual(bill.amount_residual, 0)

    def test_04_retry_of_a_pending_posting_for_a_cheque_accountant(self):
        ob = self.mk_ob(amount=100000)
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.collect(ch)
        self.assertTrue(ch.allocation_ids.acc_pending)
        inv = self.mk_invoice(amount=100000)
        with patch.object(type(self.Ob), '_after_invoice_linked', lambda self: None):
            ob.invoice_id = inv
        self.fresh()
        ch.with_user(self.acct)._do_acc_retry()
        self.fresh()
        self.assertEqual(inv.amount_residual, 0)

    def test_05_alt_settlement_posts_for_a_cheque_accountant(self):
        ob, inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.reject(ch)
        settlement = self.env['octa.cheque.alt.settlement'].with_user(self.acct).create({
            'cheque_id': ch.id, 'kind': 'cash', 'date': self.d(0), 'journal_id': self.journal.id,
            'line_ids': [Command.create({'allocation_id': ch.allocation_ids.id, 'amount': 40000})]})
        self.fresh()
        settlement.action_confirm()
        self.fresh()
        self.assertEqual(inv.amount_residual, 60000)
