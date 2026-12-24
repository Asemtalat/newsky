# -*- coding: utf-8 -*-
"""اختبارات الأثر المحاسبي: السياسات الثلاث على فواتير حقيقية."""
from odoo import Command, fields
from odoo.exceptions import UserError, ValidationError, AccessError
from odoo.tests import tagged

from .common import ChequeCase


@tagged('post_install', '-at_install', 'octa_cheque')
class TestAccountingGate(ChequeCase):
    """البوابة: لا قيود قبل اكتمال الإعدادات وقرار التفعيل."""

    def test_01_register_mode_creates_nothing(self):
        ob, inv = self.mk_ob_inv()
        moves = self.env['account.move'].search_count([])
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.collect(ch)
        self.assertEqual(self.env['account.move'].search_count([]), moves)
        self.assertEqual(inv.payment_state, 'not_paid', 'سياسة السجل لا تسوّي الفاتورة')
        self.assertFalse(ch.entry_ids)

    def test_02_incomplete_settings_blocks_posting(self):
        st = self.settings
        st.accounting_mode = 'notes'
        self.assertEqual(st.effective_mode, 'register')
        self.assertIn('إعدادات ناقصة', st.config_status)
        with self.fails(ValidationError, 'اكتمال الإعدادات'):
            st.posting_enabled = True
        # الحسابات غير القابلة للتسوية مرفوضة
        acc = self._mk_account('حساب بلا تسوية', '110950', reconcile=False)
        st.write({'notes_receivable_account_id': acc.id, 'notes_payable_account_id': acc.id,
                  'journal_id': self.company_data['default_journal_misc'].id})
        with self.fails(ValidationError, 'قابلًا للتسوية'):
            st.posting_enabled = True

    def test_03_mode_register_even_if_enabled_flag(self):
        self.settings.posting_enabled = True      # بدون سياسة محاسبية = سجل فقط
        self.assertEqual(self.settings.effective_mode, 'register')

    def test_04_cannot_change_accounts_with_live_entries(self):
        self.setup_accounting('on_collect')
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.collect(ch)
        # التحصيل أنهى الشيك: التغيير ممكن
        self.setup_accounting('notes')
        ob2, inv2 = self.mk_ob_inv()
        ch2 = self.mk_open(allocs=[(ob2, 100000)])
        self.assertTrue(self.live_entries(ch2))
        with self.fails(UserError, 'لا يمكن تغيير السياسة'):
            self.settings.accounting_mode = 'on_collect'
        with self.fails(UserError, 'لا يمكن تغيير السياسة'):
            self.settings.notes_receivable_account_id = self._mk_account('بديل', '110960')

    def test_05_recorded_previously_never_posts(self):
        self.setup_accounting('notes')
        ob, inv = self.mk_ob_inv()
        ch = self.mk_cheque(allocs=[(ob, 100000)])
        ch._do_approve_opening(custody='company', open_date=self.d(-1), note='كشف جرد افتتاحي', acc_previous=True)
        self.flush()
        self.present(ch)
        self.collect(ch)
        self.assertFalse(ch.entry_ids)
        self.assertEqual(inv.payment_state, 'not_paid')


@tagged('post_install', '-at_install', 'octa_cheque')
class TestAccountingOnCollect(ChequeCase):

    def setUp(self):
        super().setUp()
        self.setup_accounting('on_collect')

    def test_01_collect_creates_payment_and_reconciles(self):
        ob, inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(allocs=[(ob, 100000)])
        moves = self.env['account.move'].search_count([])
        self.present(ch)
        self.assertEqual(self.env['account.move'].search_count([]), moves, 'الاستلام والتقديم بلا قيود')
        self.assertEqual(inv.payment_state, 'not_paid')
        self.collect(ch, offset=1)
        pay = ch.entry_ids.payment_id
        self.assertEqual(len(pay), 1)
        self.assertEqual((pay.payment_type, pay.partner_id, pay.amount, pay.state), ('inbound', self.cust, 100000, 'paid'))
        self.assertEqual(pay.journal_id, self.journal)
        self.assertEqual(pay.date, self.d(1))
        self.assertEqual(pay.octa_cheque_id, ch)
        self.assert_balanced(pay.move_id)
        inv.invalidate_recordset()
        self.assertIn(inv.payment_state, ('paid', 'in_payment'))
        self.assertEqual(inv.amount_residual, 0)
        al = self.alloc_of(ch, ob) or ch.allocation_ids
        self.assertEqual(al.acc_status, 'paid')
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['collection'])
        # لا ترحيل مزدوج مهما أعدنا المزامنة
        ch._acc_sync()
        ch._acc_sync()
        self.assertEqual(len(ch.entry_ids), 1)
        self.assertEqual(len(ch.entry_ids.payment_id), 1)
        # الدفعة المنشأة لا تُلغى ولا تُحذف يدويًا
        with self.fails(UserError, 'مرتبطة بالشيك'):
            pay.action_cancel()
        with self.fails(UserError, 'مرتبطة بالشيك'):
            pay.action_draft()
        with self.fails(UserError):
            pay.unlink()
        with self.fails(UserError, 'ناتج عن إجراء على شيك'):
            pay.move_id.button_draft()
        # الالتزام يحصي المحصّل بالشيك لا الدفعة (لا عدّ مزدوج)
        self.assertEqual(ob.cash_other, 0)
        self.assertEqual(ob.collected_by_cheque, 100000)
        self.assertEqual(ob.amount_open, 0)

    def test_02_multi_allocations_each_get_payment(self):
        ob1, inv1 = self.mk_ob_inv(amount=60000)
        ob2, inv2 = self.mk_ob_inv(amount=40000)
        ch = self.mk_open(amount=100000, allocs=[(ob1, 60000), (ob2, 40000)])
        self.present(ch)
        self.collect(ch)
        pays = ch.entry_ids.payment_id
        self.assertEqual(sorted(pays.mapped('amount')), [40000, 60000])
        for inv in (inv1, inv2):
            inv.invalidate_recordset()
            self.assertEqual(inv.amount_residual, 0)
        self.assert_balanced(pays.move_id)

    def test_03_partial_allocation_posts_only_allocated(self):
        ob, inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(ob, 70000)])
        self.present(ch)
        self.collect(ch)
        self.assertEqual(sum(ch.entry_ids.payment_id.mapped('amount')), 70000)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 30000)
        self.assertEqual(ob.amount_open, 30000)
        self.assertEqual(ch.unallocated_amount, 30000)

    def test_04_reject_posts_nothing(self):
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.reject(ch)
        self.assertFalse(ch.entry_ids)
        self.back_from_bank(ch)
        self.present(ch)
        self.collect(ch)
        self.assertEqual(len(ch.entry_ids.payment_id), 1, 'دفعة واحدة رغم الرفض ثم التحصيل')

    def test_05_pending_until_invoice_posted(self):
        ob = self.Ob.create({'partner_id': self.cust.id, 'direction': 'receivable', 'amount_manual': 100000,
                             'manual_due_date': self.d(10), 'description': 'بلا فاتورة'})
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.collect(ch)
        al = ch.allocation_ids
        self.assertTrue(al.acc_pending)
        self.assertIn('فاتورة', al.acc_note)
        self.assertFalse(ch.entry_ids)
        self.assertEqual(ch.state, 'collected', 'الحالة التشغيلية لا تتعطل بسبب المحاسبة')
        # ربط فاتورة مرحّلة يطبّق المعلّق مرة واحدة
        inv = self.mk_invoice(amount=100000)
        ob.invoice_id = inv
        self.flush()
        self.assertFalse(al.acc_pending)
        self.assertEqual(len(ch.entry_ids.payment_id), 1)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0)
        ch._acc_sync()
        self.assertEqual(len(ch.entry_ids), 1)

    def test_06_lock_date_defers_posting_not_the_fact(self):
        """تحصيل فعلي في فترة مقفلة: الواقعة تُسجَّل، والأثر المحاسبي يتعلّق بسبب ظاهر ولا يُزاح تاريخه بصمت."""
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.company.fiscalyear_lock_date = self.d(0)
        ch._do_collect(date=self.d(0))
        self.flush()
        self.assertEqual(ch.state, 'collected', 'الواقعة التشغيلية لا تُمنع بسبب القفل')
        al = ch.allocation_ids
        self.assertTrue(al.acc_pending)
        self.assertIn('مقفلة', al.acc_note)
        self.assertFalse(ch.entry_ids, 'لا قيد ولا دفعة في فترة مقفلة')
        self.assertFalse(self.env['account.payment'].search([('octa_cheque_id', '=', ch.id)]))
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 100000)
        self.assertEqual(ch.acc_pending_count, 1)
        self.assertIn('accounting_pending', self.events(ch))
        self.assertEqual(self.Cheque.search_count([('id', '=', ch.id), ('acc_pending_count', '>', 0)]), 1)

    def test_06b_retry_with_explicit_date_after_lock(self):
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.company.fiscalyear_lock_date = self.d(0)
        self.collect(ch)
        # إعادة المحاولة بنفس التواريخ المقفلة تُبقي التعليق
        ch._do_acc_retry()
        self.flush()
        self.assertTrue(ch.allocation_ids.acc_pending)
        self.assertFalse(ch.entry_ids)
        # تاريخ قيد بعد القفل
        ch._do_acc_retry(acc_date=self.d(1))
        self.flush()
        al = ch.allocation_ids
        self.assertFalse(al.acc_pending)
        self.assertEqual(al.acc_status, 'paid')
        pay = ch.entry_ids.payment_id
        self.assertEqual(pay.date, self.d(1))
        self.assertEqual(ch.collected_date, self.d(0), 'تاريخ الواقعة لا يتغيّر بتاريخ القيد')
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0)
        self.assertIn('accounting_posted', self.events(ch))
        with self.fails(UserError, 'لا يوجد ترحيل معلّق'):
            ch._do_acc_retry()

    def test_06c_retry_after_period_reopened_uses_fact_date(self):
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.company.fiscalyear_lock_date = self.d(0)
        self.collect(ch)
        self.company.fiscalyear_lock_date = False
        ch._do_acc_retry()
        self.flush()
        self.assertEqual(ch.entry_ids.payment_id.date, self.d(0), 'يُرحَّل بتاريخ الواقعة بعد فتح الفترة')
        self.assertFalse(ch.allocation_ids.acc_pending)

    def test_06d_hard_lock_also_defers(self):
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.company.hard_lock_date = self.d(0)
        self.collect(ch)
        self.assertTrue(ch.allocation_ids.acc_pending)
        ch._do_acc_retry(acc_date=self.d(1))
        self.flush()
        self.assertEqual(ch.allocation_ids.acc_status, 'paid')

    def test_06e_acc_date_on_collect_directly(self):
        """تاريخ القيد الصريح عند التحصيل نفسه يتجاوز القفل دون تعليق."""
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.company.fiscalyear_lock_date = self.d(0)
        self.collect(ch, acc_date=self.d(1))
        self.assertFalse(ch.allocation_ids.acc_pending)
        self.assertEqual(ch.entry_ids.payment_id.date, self.d(1))
        self.assertEqual(ch.collected_date, self.d(0))

    def test_07_outgoing_cash_posts_payment(self):
        ob, bill = self.mk_ob_inv(kind='in', amount=50000)
        ch = self.deliver_out(self.mk_out(allocs=[(ob, 50000)]))
        self.assertFalse(ch.entry_ids, 'التسليم لا يُسدد في سياسة التحصيل')
        ch._do_cash_out(date=self.d(2))
        self.flush()
        pay = ch.entry_ids.payment_id
        self.assertEqual((pay.payment_type, pay.partner_id, pay.amount), ('outbound', self.supplier, 50000))
        self.assertEqual(pay.journal_id, self.journal)
        bill.invalidate_recordset()
        self.assertEqual(bill.amount_residual, 0)
        self.assert_balanced(pay.move_id)
        self.assertEqual(ob.state, 'closed')

    def test_08_endorsement_clearing_on_supplier_collect(self):
        c_ob, c_inv = self.mk_ob_inv(kind='out', amount=100000)
        s_ob, s_bill = self.mk_ob_inv(kind='in', amount=100000)
        ch = self.mk_open(allocs=[(c_ob, 100000)])
        self.endorse(ch, self.supplier, [(s_ob, 100000)])
        self.assertFalse(ch.entry_ids, 'التظهير وحده لا يقيّد في سياسة التحصيل')
        c_inv.invalidate_recordset()
        self.assertEqual(c_inv.amount_residual, 100000)
        ch._do_endorsement_collected(date=self.d(3), ref='إيصال المورد')
        self.flush()
        clearing = ch.entry_ids.filtered(lambda e: e.kind == 'clearing')
        self.assertEqual(len(clearing.move_id), 1)
        self.assert_balanced(clearing.move_id)
        for inv in (c_inv, s_bill):
            inv.invalidate_recordset()
            self.assertEqual(inv.amount_residual, 0, inv.name)
        self.assertEqual((c_ob.state, s_ob.state), ('closed', 'closed'))
        self.assertFalse(ch.entry_ids.payment_id, 'لا دفعة بنكية: الأموال لم تدخل حساب الشركة')

    def test_09_cross_currency_blocked(self):
        eur = self.env.ref('base.EUR')
        eur.active = True
        ob = self.Ob.create({'partner_id': self.cust.id, 'direction': 'receivable', 'amount_manual': 1000,
                             'manual_due_date': self.d(5), 'currency_id': eur.id})
        ch = self.mk_cheque(amount=1000, allocs=[(ob, 1000)], currency_id=eur.id)
        with self.fails(UserError, 'عملة الشركة فقط'):
            ch.action_approve_receipt()
            self.present(ch)
            self.collect(ch)


@tagged('post_install', '-at_install', 'octa_cheque')
class TestAccountingNotes(ChequeCase):
    """سياسة أوراق القبض / الدفع: الاستلام ≠ نقد بالبنك، والتحصيل وحده يسوّي أوراق القبض."""

    def setUp(self):
        super().setUp()
        self.setup_accounting('notes')
        self.misc = self.company_data['default_journal_misc']

    def bal(self, account):
        lines = self.env['account.move.line'].search([('account_id', '=', account.id), ('parent_state', '=', 'posted')])
        return round(sum(lines.mapped('balance')), 2)

    def kinds(self, ch, live=True):
        ents = self.live_entries(ch) if live else ch.entry_ids
        return ents.sorted('id').mapped('kind')

    def test_01_receipt_books_note_and_settles_invoice(self):
        ob, inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.assertEqual(self.kinds(ch), ['receipt'])
        mv = self.live_entries(ch).move_id
        self.assert_balanced(mv)
        self.assertEqual(mv.journal_id, self.misc)
        self.assertEqual(self.bal(self._acc_nr), 100000)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0, 'الفاتورة تُسوّى بالأوراق لا بالنقد')
        al = ch.allocation_ids
        self.assertEqual(al.acc_status, 'booked')
        # الالتزام يبقى مفتوحًا تشغيليًا حتى يدخل النقد البنك فعلًا
        self.assertEqual(ob.collected_by_cheque, 0)
        self.assertEqual(ob.amount_open, 100000)
        self.assertEqual(ob.cash_other, 0)
        # القيد الناتج لا يُعدَّل يدويًا
        with self.fails(UserError, 'ناتج عن إجراء على شيك'):
            mv.button_draft()
        with self.fails(UserError, 'ناتج عن إجراء على شيك'):
            mv.button_cancel()
        # لا ترحيل مزدوج
        ch._acc_sync()
        ch._acc_sync()
        self.assertEqual(self.kinds(ch), ['receipt'])

    def test_02_deposit_moves_to_under_collection(self):
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.assertEqual(self.kinds(ch), ['receipt', 'deposit'])
        self.assertEqual(self.bal(self._acc_nr), 0)
        self.assertEqual(self.bal(self._acc_uc), 100000)
        self.assertEqual(ch.allocation_ids.acc_status, 'uc')
        self.assert_balanced(self.live_entries(ch).move_id)

    def test_03_collect_settles_under_collection_into_bank(self):
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.collect(ch, offset=1)
        self.assertEqual(self.kinds(ch), ['receipt', 'deposit', 'collection'])
        pay = ch.entry_ids.payment_id
        self.assertEqual((pay.payment_type, pay.amount, pay.date), ('inbound', 100000, self.d(1)))
        self.assertEqual(pay.destination_account_id, self._acc_uc)
        self.assertEqual(self.bal(self._acc_uc), 0)
        self.assertEqual(self.bal(self._acc_nr), 0)
        liquidity, counterpart, _wo = pay._seek_for_lines()
        self.assertEqual((round(liquidity.debit, 2), counterpart.account_id), (100000, self._acc_uc))
        self.assertEqual(ch.allocation_ids.acc_status, 'paid')
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0)
        self.assertEqual(ob.collected_by_cheque, 100000)
        self.assertEqual(ob.amount_open, 0)

    def test_04_collect_without_under_collection_account(self):
        self.setup_accounting('notes', under_collection=False)
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.assertEqual(self.kinds(ch), ['receipt'], 'بلا حساب تحت التحصيل لا يوجد قيد إيداع')
        self.collect(ch)
        self.assertEqual(self.kinds(ch), ['receipt', 'collection'])
        self.assertEqual(ch.entry_ids.payment_id.destination_account_id, self._acc_nr)
        self.assertEqual(self.bal(self._acc_nr), 0)

    def test_05_bank_reject_reverses_and_reopens_invoice(self):
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.reject(ch)
        self.assertEqual(self.kinds(ch), ['bounce'])
        self.assertEqual(sorted(self.kinds(ch, live=False)), ['bounce', 'deposit', 'receipt'])
        self.assertEqual(ch.allocation_ids.acc_status, 'none')
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 100000, 'الفاتورة تُفتح من جديد بعد الرفض')
        self.assertEqual(self.bal(self._acc_nr), 0)
        self.assertEqual(self.bal(self._acc_uc), 0)
        self.assert_balanced(ch.entry_ids.move_id)
        # الرفض لا يُسحب ولا يُرد: الأصل ما زال في البنك
        self.assertEqual((ch.state, ch.custody_type), ('rejected', 'bank'))
        # ترحيل واحد لكل حدث مهما أعدنا المزامنة
        ch._acc_sync()
        self.assertEqual(self.kinds(ch), ['bounce'])

    def test_06_represent_after_reject_then_collect(self):
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.reject(ch)
        self.back_from_bank(ch)
        self.present(ch, offset=2)
        self.assertEqual(ch.allocation_ids.acc_status, 'uc')
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0)
        self.collect(ch, offset=3)
        live = self.kinds(ch)
        self.assertEqual(live.count('collection'), 1)
        self.assertEqual(self.bal(self._acc_nr), 0)
        self.assertEqual(self.bal(self._acc_uc), 0)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0)
        self.assertEqual(ch.allocation_ids.acc_status, 'paid')
        self.assertEqual(len(ch.entry_ids.payment_id), 1)

    def test_07_withdraw_from_bank_before_result_reverses_deposit_only(self):
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        ch._do_withdraw_request(reason='العميل طلب استرجاع الشيك')
        self.flush()
        self.assertEqual(ch.allocation_ids.acc_status, 'uc', 'طلب السحب وحده لا يعكس شيئًا')
        ch._do_withdraw_confirm(location=self.loc)
        self.flush()
        self.assertEqual(ch.allocation_ids.acc_status, 'booked')
        self.assertEqual(self.bal(self._acc_nr), 100000)
        self.assertEqual(self.bal(self._acc_uc), 0)
        self.assertEqual(self.kinds(ch), ['receipt', 'deposit_reverse'])
        self.assertEqual(self.kinds(ch, live=False), ['receipt', 'deposit', 'deposit_reverse'])
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0, 'السحب من التحصيل لا يفتح الفاتورة (الشيك ما زال معنا)')

    def test_08_return_to_customer_reverses_receipt(self):
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        ch._do_return_customer(date=self.d(1), receiver='العميل', reason='استبدال خارج النظام')
        self.flush()
        self.assertEqual(ch.state, 'returned')
        self.assertEqual(self.kinds(ch), ['bounce'])
        self.assertEqual(self.bal(self._acc_nr), 0)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 100000)

    def test_09_endorsement_moves_note_to_supplier_account(self):
        c_ob, c_inv = self.mk_ob_inv(kind='out', amount=100000)
        s_ob, s_bill = self.mk_ob_inv(kind='in', amount=100000)
        ch = self.mk_open(allocs=[(c_ob, 100000)])
        self.endorse(ch, self.supplier, [(s_ob, 100000)])
        self.assertEqual(self.kinds(ch).count('endorse'), 2, 'سطر عميل وسطر مورد')
        self.assertEqual(self.bal(self._acc_nr), 0)
        s_bill.invalidate_recordset()
        c_inv.invalidate_recordset()
        self.assertEqual(s_bill.amount_residual, 0, 'فاتورة المورد تُسوّى عند التظهير')
        self.assertEqual(c_inv.amount_residual, 0)
        self.assertEqual(ch.allocation_ids.filtered(lambda a: a.direction == 'receivable').acc_status, 'endorsed')
        self.assert_balanced(self.live_entries(ch, 'endorse').move_id)

    def test_10_supplier_returns_before_presenting_unwinds(self):
        c_ob, c_inv = self.mk_ob_inv(kind='out', amount=100000)
        s_ob, s_bill = self.mk_ob_inv(kind='in', amount=100000)
        ch = self.mk_open(allocs=[(c_ob, 100000)])
        self.endorse(ch, self.supplier, [(s_ob, 100000)])
        ch._do_endorsement_returned(date=self.d(1), location=self.loc2, reason='رفض المورد التعامل بالشيك')
        self.flush()
        s_bill.invalidate_recordset()
        c_inv.invalidate_recordset()
        self.assertEqual(s_bill.amount_residual, 100000, 'فاتورة المورد تُفتح')
        self.assertEqual(c_inv.amount_residual, 0, 'الشيك ما زال ورقة قبض لدى الشركة')
        self.assertEqual(self.bal(self._acc_nr), 100000)
        self.assertEqual(ch.allocation_ids.filtered(lambda a: a.direction == 'receivable').acc_status, 'booked')
        self.assertEqual(self.live_entries(ch, 'endorse').ids, [])

    def test_11_endorsement_supplier_collected_needs_no_new_entry(self):
        c_ob, c_inv = self.mk_ob_inv(kind='out', amount=100000)
        s_ob, s_bill = self.mk_ob_inv(kind='in', amount=100000)
        ch = self.mk_open(allocs=[(c_ob, 100000)])
        self.endorse(ch, self.supplier, [(s_ob, 100000)])
        n = len(ch.entry_ids)
        ch._do_endorsement_collected(date=self.d(2), ref='إيصال المورد')
        self.flush()
        self.assertEqual(len(ch.entry_ids), n, 'قيد التظهير كافٍ؛ التحصيل لدى المورد لا يضيف قيدًا')
        self.assertEqual(self.bal(self._acc_nr), 0)
        s_bill.invalidate_recordset()
        self.assertEqual(s_bill.amount_residual, 0)

    def test_12_endorsement_bounce_then_paper_back_reopens_supplier_and_customer(self):
        c_ob, c_inv = self.mk_ob_inv(kind='out', amount=100000)
        s_ob, s_bill = self.mk_ob_inv(kind='in', amount=100000)
        ch = self.mk_open(allocs=[(c_ob, 100000)])
        self.endorse(ch, self.supplier, [(s_ob, 100000)])
        ch._do_endorsement_bounced(date=self.d(1), reason_text='حساب مغلق')
        self.flush()
        ch._do_endorsement_paper_back(date=self.d(3), location=self.loc)
        self.flush()
        s_bill.invalidate_recordset()
        c_inv.invalidate_recordset()
        self.assertEqual(s_bill.amount_residual, 100000)
        self.assertEqual(c_inv.amount_residual, 100000, 'الرفض يعود على العميل: فاتورته تُفتح')
        self.assertEqual(self.bal(self._acc_nr), 0)

    def test_13_outgoing_issue_then_cash(self):
        ob, bill = self.mk_ob_inv(kind='in', amount=50000)
        ch = self.deliver_out(self.mk_out(allocs=[(ob, 50000)]))
        self.assertEqual(self.kinds(ch), ['issue'])
        self.assertEqual(self.bal(self._acc_np), -50000)
        bill.invalidate_recordset()
        self.assertEqual(bill.amount_residual, 0, 'فاتورة المورد تُسوّى بأوراق الدفع عند التسليم')
        self.assertEqual(ch.allocation_ids.acc_status, 'issued')
        self.assertEqual(ob.collected_by_cheque, 0)
        ch._do_cash_out(date=self.d(2))
        self.flush()
        self.assertEqual(self.kinds(ch), ['issue', 'cash'])
        self.assertEqual(self.bal(self._acc_np), 0)
        pay = ch.entry_ids.payment_id
        self.assertEqual((pay.payment_type, pay.amount), ('outbound', 50000))
        self.assertEqual(pay.destination_account_id, self._acc_np)
        self.assertEqual(ch.allocation_ids.acc_status, 'paid')

    def test_14_outgoing_supplier_return_reverses_issue(self):
        ob, bill = self.mk_ob_inv(kind='in', amount=50000)
        ch = self.deliver_out(self.mk_out(allocs=[(ob, 50000)]))
        ch._do_supplier_return(date=self.d(1), reason='المورد رد الشيك', receiver='الأمين',
                               location=self.loc, leaf_state='cancelled')
        self.flush()
        self.assertEqual(self.bal(self._acc_np), 0)
        bill.invalidate_recordset()
        self.assertEqual(bill.amount_residual, 50000)
        self.assertEqual(ch.allocation_ids.acc_status, 'none')
        self.assertEqual(self.kinds(ch), ['issue_reverse'])
        self.assertEqual(self.kinds(ch, live=False), ['issue', 'issue_reverse'])

    def test_15_posted_entries_balance_per_company_currency(self):
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.collect(ch)
        for e in ch.entry_ids:
            self.assert_balanced(e.move_id)
        # كل سطر ناتج موسوم بالتخصيص (تتبع)
        tagged_lines = ch.entry_ids.move_id.line_ids.filtered('octa_allocation_id')
        self.assertTrue(tagged_lines)

    def test_16_amount_residual_never_written_directly(self):
        """التسوية عبر reconcile فقط: نتأكد أن الكود لا يكتب حقول الرصيد/الحالة في الكود المصدري."""
        import inspect
        from odoo.addons.octa_cheque_management.models import accounting
        src = inspect.getsource(accounting)
        for forbidden in ("'amount_residual':", "'payment_state':", ".amount_residual =", ".payment_state ="):
            self.assertNotIn(forbidden, src, forbidden)

    def test_17_guarantee_cheque_never_posts_or_settles_an_invoice(self):
        """استلام شيك ضمان لا يولّد قيد سداد فاتورة ولا إيرادًا تحت أي سياسة ترحيل (§13)."""
        ob, inv = self.mk_ob_inv(amount=100000)
        moves_before = self.env['account.move'].search_count([])
        g = self.mk_cheque(amount=100000, purpose='guarantee', guarantee_note='ضمان تنفيذ عقد')
        g.action_approve_receipt()
        self.flush()
        self.assertEqual(g.state, 'open')
        self.assertFalse(g.entry_ids, 'لا قيد لشيك ضمان')
        self.assertEqual(self.env['account.move'].search_count([]), moves_before)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 100000, 'الفاتورة تبقى مستحقة: الضمان لا يسدّدها')
        self.assertEqual((ob.collected_by_cheque, ob.coverage_active, ob.amount_open), (0, 0, 100000))
        self.assertEqual(self.bal(self._acc_nr), 0, 'ولا يدخل أوراق القبض')
        # ورد الضمان للعميل لا يترك أثرًا محاسبيًا أيضًا
        g._do_guarantee_release(date=self.today, receiver='العميل')
        self.flush()
        self.assertEqual((g.state, g.custody_type), ('returned', 'customer'))
        self.assertFalse(g.entry_ids)
        self.assertEqual(self.env['account.move'].search_count([]), moves_before)


@tagged('post_install', '-at_install', 'octa_cheque')
class TestAccountingAlt(ChequeCase):
    """السداد البديل: دفعة حقيقية بدفتر محدد أو ربط دفعة قائمة، وعكسه عند الإلغاء، والسداد الثلاثي."""

    def bal(self, account):
        lines = self.env['account.move.line'].search([('account_id', '=', account.id), ('parent_state', '=', 'posted')])
        return round(sum(lines.mapped('balance')), 2)

    def _rejected(self, amount=100000):
        ob, inv = self.mk_ob_inv(amount=amount)
        ch = self.mk_open(amount=amount, allocs=[(ob, amount)])
        self.present(ch)
        self.reject(ch)
        return ob, inv, ch

    def test_01_cash_creates_payment_and_reduces_open_balance(self):
        self.setup_accounting('on_collect')
        ob, inv, ch = self._rejected()
        al = ch.allocation_ids
        s = self.alt(ch, [(al, 60000)], journal_id=self.journal.id)
        line = s.line_ids
        pay = line.payment_id
        self.assertEqual((pay.payment_type, pay.amount, pay.date), ('inbound', 60000, s.date))
        self.assertIn(pay.state, ('in_process', 'paid'), 'دفعة مرحّلة (in_process حتى تسوية البنك)')
        self.assertEqual(pay.octa_cheque_id, ch)
        self.assertEqual(s.link_state, 'linked')
        self.assert_balanced(pay.move_id)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 40000)
        self.assertEqual(ob.alt_settled, 60000)
        self.assertEqual(ob.cash_other, 0, 'لا عدّ مزدوج: الدفعة محسوبة كسداد بديل لا كنقد خارجي')
        self.assertEqual(ob.amount_open, 40000)
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['alt_payment'])
        # الشيك الأصلي يبقى مرفوضًا لدى البنك (السداد البديل لا يمحو الرفض ولا يغلق العهدة)
        self.assertEqual((ch.state, ch.custody_type), ('rejected', 'bank'))
        # الدفعة لا تُلغى يدويًا
        with self.fails(UserError, 'مرتبطة بالشيك'):
            pay.action_cancel()

    def test_02_cancel_settlement_reverses_payment(self):
        self.setup_accounting('on_collect')
        ob, inv, ch = self._rejected()
        s = self.alt(ch, [(ch.allocation_ids, 60000)], journal_id=self.journal.id)
        pay = s.line_ids.payment_id
        s.action_cancel()
        self.flush()
        self.assertEqual(s.state, 'cancelled')
        self.assertEqual(pay.state, 'canceled')
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 100000)
        self.assertEqual(ob.alt_settled, 0)
        self.assertEqual(ob.amount_open, 100000)
        self.assertFalse(self.live_entries(ch))

    def test_03_link_existing_payment_creates_nothing_new(self):
        self.setup_accounting('on_collect')
        ob, inv, ch = self._rejected()
        pay = self.env['account.payment'].create({
            'payment_type': 'inbound', 'partner_type': 'customer', 'partner_id': self.cust.id, 'amount': 60000,
            'date': self.d(0), 'journal_id': self.journal.id})
        pay.action_post()
        n = self.env['account.payment'].search_count([])
        s = self.alt(ch, [(ch.allocation_ids, 60000)], payment_id=pay.id)
        self.assertEqual(self.env['account.payment'].search_count([]), n)
        self.assertEqual(pay.octa_cheque_id, ch)
        self.assertEqual(s.link_state, 'linked')

    def test_04_posting_mode_requires_journal_or_payment(self):
        self.setup_accounting('on_collect')
        ob, inv, ch = self._rejected()
        s = self.env['octa.cheque.alt.settlement'].create({
            'cheque_id': ch.id, 'kind': 'cash', 'date': self.d(0),
            'line_ids': [Command.create({'allocation_id': ch.allocation_ids.id, 'amount': 60000})]})
        with self.fails(UserError, 'حدد دفتر السداد'):
            s.action_confirm()
        self.assertEqual(s.state, 'draft')

    def test_05_notes_mode_open_cheque_then_reject_sweeps_credit(self):
        """100,000 مرفوض بعد 60,000 نقدًا ← المتبقي 40,000 على الفاتورة نفسها (الرصيد الدائن يُسوّى بعد فتحها)."""
        self.setup_accounting('notes')
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0)
        s = self.alt(ch, [(ch.allocation_ids, 60000)], journal_id=self.journal.id)
        pay = s.line_ids.payment_id
        self.assertEqual(pay.amount, 60000)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0, 'الفاتورة سُوّيت بالورقة؛ الدفعة تبقى رصيدًا دائنًا للعميل مؤقتًا')
        self.reject(ch)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 40000, 'بعد الرفض: 100,000 − 60,000 نقدًا')
        self.assertEqual(ob.amount_open, 40000)
        self.assertEqual(self.bal(self._acc_nr), 0)
        self.assertEqual(self.bal(self._acc_uc), 0)

    def test_06_notes_mode_late_collection_after_alt_is_flagged_excess(self):
        self.setup_accounting('notes')
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.alt(ch, [(ch.allocation_ids, 100000)], journal_id=self.journal.id)
        self.collect(ch)
        self.assertEqual(ch.excess_collected, 100000)
        self.assertEqual(ob.amount_excess_collected, 100000)
        self.assertEqual(ob.state, 'closed')

    def test_07_tripartite_posts_clearing_move(self):
        self.setup_accounting('on_collect')
        c_ob, c_inv = self.mk_ob_inv(kind='out', amount=100000)
        s_ob, s_bill = self.mk_ob_inv(kind='in', amount=100000)
        ch = self.mk_open(allocs=[(c_ob, 100000)])
        self.endorse(ch, self.supplier, [(s_ob, 100000)])
        ch._do_endorsement_bounced(date=self.d(1), reason_text='حساب مغلق')
        self.flush()
        ra = ch.allocation_ids.filtered(lambda a: a.direction == 'receivable')
        pa = ch.allocation_ids.filtered(lambda a: a.direction == 'payable')
        s = self.env['octa.cheque.alt.settlement'].create({
            'cheque_id': ch.id, 'kind': 'tripartite', 'date': self.d(2), 'memo': 'إيصال تحويل العميل للمورد',
            'line_ids': [Command.create({'allocation_id': ra.id, 'counter_allocation_id': pa.id, 'amount': 100000})]})
        s.action_confirm()
        self.flush()
        mv = s.line_ids.move_id
        self.assertEqual(len(mv), 1)
        self.assert_balanced(mv)
        for rec in (c_inv, s_bill):
            rec.invalidate_recordset()
            self.assertEqual(rec.amount_residual, 0)
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['clearing'])
        self.assertEqual(c_ob.alt_settled, 100000)
        self.assertEqual(s_ob.alt_settled, 100000)

    def test_08_cancel_tripartite_restores_both_invoices(self):
        self.setup_accounting('on_collect')
        c_ob, c_inv = self.mk_ob_inv(kind='out', amount=100000)
        s_ob, s_bill = self.mk_ob_inv(kind='in', amount=100000)
        ch = self.mk_open(allocs=[(c_ob, 100000)])
        self.endorse(ch, self.supplier, [(s_ob, 100000)])
        ch._do_endorsement_bounced(date=self.d(1), reason_text='حساب مغلق')
        self.flush()
        ra = ch.allocation_ids.filtered(lambda a: a.direction == 'receivable')
        pa = ch.allocation_ids.filtered(lambda a: a.direction == 'payable')
        s = self.env['octa.cheque.alt.settlement'].create({
            'cheque_id': ch.id, 'kind': 'tripartite', 'date': self.d(2), 'memo': 'إيصال تحويل العميل للمورد',
            'line_ids': [Command.create({'allocation_id': ra.id, 'counter_allocation_id': pa.id, 'amount': 100000})]})
        s.action_confirm()
        self.flush()
        s.action_cancel()
        self.flush()
        for rec in (c_inv, s_bill):
            rec.invalidate_recordset()
            self.assertEqual(rec.amount_residual, 100000)

    def test_09_locked_period_blocks_alt_settlement_cleanly(self):
        self.setup_accounting('on_collect')
        ob, inv, ch = self._rejected()
        self.company.fiscalyear_lock_date = self.d(0)
        s = self.env['octa.cheque.alt.settlement'].create({
            'cheque_id': ch.id, 'kind': 'cash', 'date': self.d(0), 'journal_id': self.journal.id,
            'line_ids': [Command.create({'allocation_id': ch.allocation_ids.id, 'amount': 60000})]})
        with self.fails(UserError, 'فترة مقفلة'):
            s.action_confirm()
        self.assertEqual(s.state, 'draft')
        self.assertEqual(ob.alt_settled, 0)
        # بتاريخ بعد القفل يمرّ
        s.date = self.d(1)
        s.action_confirm()
        self.assertEqual(s.state, 'done')

    def test_10_register_mode_alt_settlement_keeps_user_payments_untouched(self):
        ob, inv, ch = self._rejected()
        s = self.alt(ch, [(ch.allocation_ids, 60000)])        # payment_pending
        self.assertEqual(s.link_state, 'unlinked')
        self.assertFalse(s.line_ids.payment_id)
        self.assertFalse(ch.entry_ids)
        pay = self.env['account.payment'].create({
            'payment_type': 'inbound', 'partner_type': 'customer', 'partner_id': self.cust.id, 'amount': 60000,
            'date': self.d(0), 'journal_id': self.journal.id})
        pay.action_post()
        s.payment_id = pay
        s.action_link_payment()
        self.assertEqual(s.link_state, 'linked')
        self.assertEqual(pay.octa_cheque_id, ch)
