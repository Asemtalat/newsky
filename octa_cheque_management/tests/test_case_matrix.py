# -*- coding: utf-8 -*-
"""مصفوفة حالات الشيكات: كل خانة في «docs/cheque_cases.md» لها اختبار، هنا أو في ملف نوعها.

هذا الملف يكمل ما لا تغطيه ملفات الأنواع: دورة حياة الورقة كاملة (حفظ بالبنك، سحب، رفض متكرر، فقد، استبدال، إيقاف
صرف، إلغاء، رصيد افتتاحي، حافظة) مطبَّقة على الشيك الذي لا يقابله التزام كامل — دفعة مقدمة صريحة أو تلقائية، سحب
نقدي، وقبض / صرف مباشر — عند العملاء والموردين. رمز الحالة في اسم كل اختبار هو رمزها في المستند.
"""
from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged

from .test_direct import DirectCase
from .test_refund import RefundCase


class MatrixCase(DirectCase, RefundCase):

    def setUp(self):
        super().setUp()
        self.setup_direct()                       # ترحيل عند التحصيل / الصرف + حسابات الدفعات المقدمة والمباشر

    def kinds(self, ch):
        return sorted(self.live_entries(ch).mapped('kind'))

    def cashed_out(self, ch, offset=0):
        ch = self.deliver_out(ch)
        ch._do_cash_out(date=self.d(offset))
        self.flush()
        return ch

    def attach(self, ch):
        return self.env['ir.attachment'].create({'name': 'مستند.txt', 'raw': b'x', 'res_model': 'octa.cheque',
                                                 'res_id': ch.id})


# ═══════════════════════════ العملاء (وارد) ═══════════════════════════════
@tagged('post_install', '-at_install', 'octa_cheque')
class TestMatrixCustomers(MatrixCase):

    def test_c11_advance_kept_at_the_bank_then_presented_and_collected(self):
        ch = self.mk_adv(date_offset=-2)
        ch._do_bank_keep(bank=self.bank_mine, journal=self.journal)
        self.flush()
        self.assertEqual((ch.custody_type, ch.bank_position), ('bank', 'safekeeping'))
        self.assertFalse(ch.entry_ids, 'الحفظ بالبنك ليس تحصيلًا')
        self.present(ch)
        self.collect(ch)
        self.assertEqual((ch.state, ch.adv_state, self.kinds(ch)), ('collected', 'open', ['adv_post']))
        self.assertEqual(len(self.bank_payments(ch)), 1)

    def test_c12_advance_withdrawn_from_the_bank_and_returned_to_the_customer(self):
        ch = self.mk_adv()
        self.present(ch)
        ch._do_withdraw_request(reason='العميل ألغى الحجز')
        ch._do_withdraw_confirm(location=self.loc, ref='محضر استلام من البنك')
        ch._do_return_customer(date=self.d(0), receiver='العميل', reason='إلغاء الحجز')
        self.flush()
        self.assertEqual((ch.state, ch.adv_state, ch.adv_pending), ('returned', 'none', False))
        self.assertFalse(ch.entry_ids)
        self.assertFalse(self.bank_payments(ch))

    def test_c13_advance_bounced_twice_then_collected_is_booked_once(self):
        ch = self.mk_adv()
        for _round in range(2):
            self.present(ch)
            self.reject(ch)
            self.assertFalse(ch.entry_ids)
            self.back_from_bank(ch)
        self.present(ch)
        self.collect(ch)
        self.assertEqual(len(ch.attempt_ids), 3)
        self.assertEqual((self.kinds(ch), len(self.bank_payments(ch))), (['adv_post'], 1))
        self.assertEqual(ch.advance_open_amount, 100000)

    def test_c14_advance_lost_then_found_then_collected(self):
        ch = self.mk_adv()
        ch._do_mark_lost(reason='لم يُعثر عليه بعد الجرد - محضر 7')
        self.flush()
        self.assertEqual(ch.state, 'lost')
        with self.fails(UserError):
            self.present(ch)
        ch._do_found(reason='وُجد في خزنة الفرع')
        self.present(ch)
        self.collect(ch)
        self.assertEqual((ch.state, self.kinds(ch)), ('collected', ['adv_post']))

    def test_c15_part_allocated_cheque_bounced_then_the_allocated_part_is_paid_in_cash(self):
        """شيك بعضه لقسط وبعضه دفعة مقدمة ارتد: القسط يُسدَّد نقدًا (سداد بديل) والشيك يُرد؛ لا دفعة مقدمة لشيك لم يُحصَّل."""
        ob, inv = self.mk_ob_inv(amount=60000)
        ch = self.mk_adv(amount=100000, allocs=[(ob, 60000)])
        self.present(ch)
        self.reject(ch)
        self.back_from_bank(ch)
        self.alt(ch, [(self.alloc_of(ch, ob), 60000)], kind='cash', journal_id=self.journal.id)
        ch._do_return_customer(date=self.d(0), receiver='العميل', reason='سدد نقدًا')
        self.flush()
        self.assertEqual((ch.state, ch.adv_state), ('returned', 'none'))
        self.assertFalse(self.live_entries(ch, 'adv_post'))
        self.assertEqual((ob.alt_settled, ob.amount_open, ob.state), (60000, 0, 'closed'))

    def test_c22_bounced_cheque_paid_in_cash_then_the_paper_goes_back_to_the_customer(self):
        """الحالة الأشهر: شيك ارتد، العميل سدد قيمته نقدًا (سداد بديل)، ثم استرد ورقته. السداد يبقى على الالتزام."""
        ob, inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(ob, 100000)])
        self.present(ch)
        self.reject(ch)
        self.back_from_bank(ch)
        self.alt(ch, [(self.alloc_of(ch, ob), 100000)], kind='cash', journal_id=self.journal.id)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0)
        ch._do_return_customer(date=self.d(0), receiver='العميل', reason='سدد القيمة نقدًا واسترد شيكه')
        self.flush()
        self.assertEqual((ch.state, ch.custody_type), ('returned', 'customer'))
        self.assertEqual((ob.alt_settled, ob.amount_open, ob.state, ob.rejected_unsettled), (100000, 0, 'closed', 0))
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0, 'رد الورقة لا يفتح الفاتورة المسددة')
        self.assertEqual(len(self.bank_payments(ch)), 1, 'دفعة السداد البديل وحدها')

    def test_c23_bounced_cheque_partly_paid_in_cash_then_returned_leaves_the_rest_due(self):
        ob, inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(ob, 100000)])
        self.present(ch)
        self.reject(ch)
        self.back_from_bank(ch)
        self.alt(ch, [(self.alloc_of(ch, ob), 60000)], kind='cash', journal_id=self.journal.id)
        ch._do_return_customer(date=self.d(0), receiver='العميل', reason='سدد جزءًا والباقي بشيك جديد')
        self.flush()
        self.assertEqual(ch.state, 'returned')
        self.assertEqual((ob.alt_settled, ob.amount_open, ob.amount_uncovered, ob.state), (60000, 40000, 40000, 'open'))
        self.assertEqual(self.alloc_of(ch, ob).amount, 60000, 'التخصيص اختُصر لقيمة المسدد')
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 40000)
        # الباقي يُغطى بشيك جديد عادي
        new = self.mk_open(amount=40000, allocs=[(ob, 40000)])
        self.present(new)
        self.collect(new)
        inv.invalidate_recordset()
        self.assertEqual((inv.amount_residual, ob.state), (0, 'closed'))

    def test_c16_advance_replaced_by_two_cheques_one_collected_one_bounced(self):
        old = self.mk_adv(amount=100000)
        rep = self.mk_repl(old, [{'amount': 60000, 'date_offset': -1}, {'amount': 40000, 'date_offset': -1}])
        self.assertEqual(rep.difference, 0)
        rep.action_confirm()
        self.flush()
        first, second = rep.result_new_ids.sorted('amount', reverse=True)
        self.assertEqual((old.state, set(rep.result_new_ids.mapped('payment_kind'))), ('replaced', {'advance'}))
        self.present(first)
        self.collect(first)
        self.present(second)
        self.reject(second)
        self.assertEqual((self.kinds(first), first.advance_open_amount), (['adv_post'], 60000))
        self.assertFalse(second.entry_ids)
        self.assertFalse(old.entry_ids)

    def test_c17_guarantee_turned_into_payment_then_collected_becomes_an_advance(self):
        g = self.mk_cheque(amount=25000, purpose='guarantee', guarantee_note='ضمان جدية الحجز')
        g.action_approve_receipt()
        with self.fails(UserError):
            self.present(g)                                              # الضمان لا يُقدَّم للتحصيل
        g._do_guarantee_convert(reason='العميل أخلّ بالاتفاق', attachments=self.attach(g))
        self.flush()
        self.present(g)
        self.collect(g)
        self.assertEqual((g.purpose, g.payment_kind, g.adv_state), ('payment', 'advance', 'open'))
        self.assertEqual(self.kinds(g), ['adv_post'])

    def test_c18_one_cheque_for_two_invoices_and_a_remainder(self):
        ob1, inv1 = self.mk_ob_inv(amount=30000)
        ob2, inv2 = self.mk_ob_inv(amount=50000)
        ch = self.mk_open(amount=100000, allocs=[(ob1, 30000), (ob2, 50000)])
        self.present(ch)
        self.collect(ch)
        self.assertEqual(self.kinds(ch), ['adv_post', 'collection', 'collection'])
        (inv1 | inv2).invalidate_recordset()
        self.assertEqual((inv1.amount_residual, inv2.amount_residual), (0, 0))
        self.assertEqual(sum(self.bank_payments(ch).mapped('amount')), 100000)
        self.assertEqual((ch.payment_kind, ch.advance_open_amount), ('advance', 20000))
        ob3, inv3 = self.mk_ob_inv(amount=20000)
        self.late(ch, ob3, 20000)
        inv3.invalidate_recordset()
        self.assertEqual((inv3.amount_residual, ch.adv_state), (0, 'applied'))
        self.assertEqual(len(self.bank_payments(ch)), 3, 'لا دفعة بنك جديدة عند تخصيص الباقي')

    def test_c19_forfeited_deposit_is_closed_after_the_income_entry(self):
        """عربون غير مسترد: المحاسب يحوّل الرصيد إلى إيراد بقيد، ثم يُقفل رصيد الدفعة بسبب موثّق."""
        ch = self.collected_adv(amount=20000)
        with self.fails(UserError, 'ما زال مفتوحًا'):
            ch._do_adv_close(reason='عربون غير مسترد')
        post_line = ch._acc_dest_line(self.live_entries(ch, 'adv_post'))
        move = self.env['account.move'].create({
            'move_type': 'entry', 'journal_id': self.company_data['default_journal_misc'].id, 'date': self.d(0),
            'line_ids': [
                Command.create({'account_id': self._acc_adv_c.id, 'partner_id': self.cust.id, 'debit': 20000,
                                'name': 'عربون غير مسترد'}),
                Command.create({'account_id': self._acc_income.id, 'credit': 20000, 'name': 'عربون غير مسترد'}),
            ]})
        move.action_post()
        (post_line | move.line_ids.filtered(lambda l: l.account_id == self._acc_adv_c)).reconcile()
        ch._do_adv_close(reason='عربون غير مسترد حُوِّل لإيراد بالقيد %s' % move.name)
        self.assertEqual(ch.adv_state, 'closed')

    def test_c20_portfolio_with_every_incoming_kind(self):
        ob, inv = self.mk_ob_inv(amount=10000)
        plain = self.mk_open(amount=10000, allocs=[(ob, 10000)])
        adv = self.mk_adv(amount=20000)
        direct = self.mk_direct_in(amount=30000)
        direct.action_approve_receipt()
        pf = self.env['octa.cheque.portfolio'].create({
            'kind': 'collection', 'bank_id': self.bank_mine.id, 'journal_id': self.journal.id, 'date': self.d(0),
            'bank_ref': 'إيصال 9', 'line_ids': [Command.create({'cheque_id': c.id}) for c in (plain, adv, direct)]})
        pf.action_submit()
        self.flush()
        res = pf.action_open_results_wizard()
        wiz = self.env['octa.cheque.portfolio.result'].browse(res['res_id'])
        wiz.line_ids.write({'result': 'collected'})
        wiz.action_apply()
        self.flush()
        self.assertEqual(pf.state, 'closed')
        self.assertEqual((self.kinds(plain), self.kinds(adv), self.kinds(direct)),
                         (['collection'], ['adv_post'], ['dx_post']))
        payments = self.env['account.payment'].search([('octa_cheque_id', 'in', (plain | adv | direct).ids)])
        self.assertEqual((len(payments), sum(payments.mapped('amount'))), (3, 60000))

    def test_c21_opening_balances_of_every_incoming_kind_follow_the_live_rules(self):
        """شيكات كانت قائمة قبل التشغيل تُفتتح «غير مسجّلة سابقًا»: تُرحَّل عند تحصيلها كأي شيك من نوعها."""
        adv = self.mk_cheque(amount=15000, payment_kind='advance')
        direct = self.mk_direct_in(amount=5000)
        for ch in (adv, direct):
            ch._do_approve_opening(custody='company', open_date=self.d(-1), location=self.loc, acc_previous=False,
                                   note='رصيد افتتاحي')
        self.flush()
        for ch in (adv, direct):
            self.present(ch)
            self.collect(ch)
        self.assertEqual((self.kinds(adv), self.kinds(direct)), (['adv_post'], ['dx_post']))

    def test_c24_cheque_drawn_by_a_third_party_settles_the_customer_instalment(self):
        """الساحب غير العميل (قريب أو شريك يدفع عنه): الشيك يُسجَّل على العميل صاحب القسط والساحب الفعلي يظهر عليه."""
        payer = self.env['res.partner'].create({'name': 'قريب العميل'})
        ob, inv = self.mk_ob_inv(amount=30000)
        ch = self.mk_open(amount=30000, allocs=[(ob, 30000)], drawer_id=payer.id, drawer_name='قريب العميل')
        self.assertEqual((ch.partner_id, ch.drawer_id), (self.cust, payer))
        self.assertIn(ch, self.Cheque.search([('drawer_name', 'ilike', 'قريب')]))
        self.present(ch)
        self.collect(ch)
        inv.invalidate_recordset()
        self.assertEqual((inv.amount_residual, ob.state), (0, 'closed'))
        self.assertEqual(self.bank_payments(ch).partner_id, self.cust, 'الدفعة على العميل صاحب الالتزام')


# ═══════════════════════════ الموردون (صادر) ══════════════════════════════
@tagged('post_install', '-at_install', 'octa_cheque')
class TestMatrixSuppliers(MatrixCase):

    def mk_adv_out(self, amount=50000.0, **kw):
        return self.mk_out(amount=amount, payment_kind='advance', **kw)

    def test_s11_supplier_advance_stopped_by_the_bank_and_voided(self):
        ch = self.deliver_out(self.mk_adv_out())
        ch._do_stop_request(date=self.d(0), reason='خلاف مع المورد', ref='خطاب الإيقاف')
        ch._do_stop_reply(confirmed=True, date=self.d(0), ref='رد البنك')
        ch._do_void_stopped(date=self.d(0), reason='موقوف الصرف')
        self.flush()
        self.assertEqual((ch.state, ch.adv_state), ('cancelled', 'none'))
        self.assertFalse(ch.entry_ids)

    def test_s12_supplier_advance_cancelled_before_delivery(self):
        ch = self.mk_adv_out()
        ch.action_approve_issue()
        ch._do_write_out()
        ch._do_cancel_before_delivery(reason='أُلغي التعاقد', leaf_state='cancelled')
        self.flush()
        self.assertEqual(ch.state, 'cancelled')
        self.assertFalse(ch.entry_ids)

    def test_s13_supplier_advance_refused_by_the_bank_then_cashed_is_booked_once(self):
        ch = self.deliver_out(self.mk_adv_out())
        ch._do_bank_reject_out(date=self.d(0), reason_text='رصيد غير كافٍ وقت التقديم')
        self.flush()
        self.assertEqual(ch.state, 'rejected')
        self.assertFalse(ch.entry_ids)
        ch._do_cash_out(date=self.d(0))
        self.flush()
        self.assertEqual((ch.state, self.kinds(ch), len(self.bank_payments(ch))), ('cashed', ['adv_post'], 1))

    def test_s14_supplier_advance_returned_by_the_supplier(self):
        ch = self.deliver_out(self.mk_adv_out())
        ch._do_supplier_return(date=self.d(0), reason='أُلغي أمر الشراء', receiver='أمين الخزنة', location=self.loc)
        self.flush()
        self.assertEqual((ch.state, ch.adv_state), ('returned', 'none'))
        self.assertFalse(ch.entry_ids)

    def test_s15_supplier_advance_lost_then_found_then_cashed(self):
        ch = self.deliver_out(self.mk_adv_out())
        ch._do_mark_lost(reason='المورد أبلغ بفقد الشيك')
        self.flush()
        self.assertEqual(ch.state, 'lost')
        ch._do_found(reason='عُثر عليه لدى المورد')
        ch._do_cash_out(date=self.d(0))
        self.flush()
        self.assertEqual((ch.state, self.kinds(ch)), ('cashed', ['adv_post']))

    def test_s16_supplier_advance_replaced_then_cashed(self):
        old = self.deliver_out(self.mk_adv_out(amount=50000))
        rep = self.mk_repl(old, [{'amount': 50000, 'date_offset': 0}], direction='out')
        rep.action_confirm()
        self.flush()
        new = rep.result_new_ids
        self.assertEqual((old.state, new.state, new.payment_kind), ('replaced', 'draft', 'advance'))
        new.write({'book_id': self._book.id})        # يختار المحاسب دفتر الشركة قبل الاعتماد
        new = self.cashed_out(new)
        self.assertEqual((self.kinds(new), new.advance_open_amount), (['adv_post'], 50000))
        self.assertFalse(old.entry_ids)

    def test_s17_supplier_gives_back_an_advance_by_his_own_cheque(self):
        """المورد يرد الدفعة المقدمة بشيك منه: «قبض مباشر» على حساب الدفعات المقدمة للموردين، ثم يُقفل رصيد الشيك الأصلي."""
        adv = self.cashed_out(self.mk_adv_out(amount=30000))
        self.assertEqual(adv.adv_state, 'open')
        back = self.mk_direct_in(amount=30000, partner=self.supplier, account=self._acc_adv_s,
                                 label='رد دفعة مقدمة من المورد')
        back.action_approve_receipt()
        self.present(back)
        self.collect(back)
        credit = self.line_on(self.live_entries(back).move_id, self._acc_adv_s)
        self.assertEqual((credit.credit, credit.partner_id), (30000, self.supplier))
        debit = adv._acc_dest_line(self.live_entries(adv, 'adv_post'))
        (credit | debit).reconcile()
        adv._do_adv_close(reason='ردها المورد بالشيك %s' % back.name)
        self.assertEqual((adv.adv_state, back.adv_state), ('closed', 'none'))

    def test_s18_one_cheque_for_two_bills_and_a_remainder(self):
        ob1, bill1 = self.mk_ob_inv(kind='in', amount=20000)
        ob2, bill2 = self.mk_ob_inv(kind='in', amount=15000)
        ch = self.cashed_out(self.mk_out(amount=50000, allocs=[(ob1, 20000), (ob2, 15000)]))
        self.assertEqual(self.kinds(ch), ['adv_post', 'cash', 'cash'])
        (bill1 | bill2).invalidate_recordset()
        self.assertEqual((bill1.amount_residual, bill2.amount_residual), (0, 0))
        self.assertEqual(sum(self.bank_payments(ch).mapped('amount')), 50000)
        self.assertEqual((ch.payment_kind, ch.advance_open_amount), ('advance', 15000))
        ob3, bill3 = self.mk_ob_inv(kind='in', amount=15000)
        self.late(ch, ob3, 15000)
        bill3.invalidate_recordset()
        self.assertEqual((bill3.amount_residual, ch.adv_state), (0, 'applied'))

    def test_s19_outgoing_guarantee_cheque_is_tracked_but_never_booked(self):
        g = self.mk_out(amount=10000, purpose='guarantee', guarantee_note='ضمان توريد')
        g = self.deliver_out(g)
        self.assertFalse(g.entry_ids)
        g._do_supplier_return(date=self.d(0), reason='انتهى الضمان', receiver='أمين الخزنة', location=self.loc)
        self.flush()
        self.assertEqual(g.state, 'returned')
        self.assertFalse(g.entry_ids)
        # ضمان صُرف فعلًا: الواقعة تُسجَّل بلا ترحيل ولا تتحول لدفعة مقدمة
        g2 = self.cashed_out(self.mk_out(amount=10000, purpose='guarantee', guarantee_note='ضمان عطاء'))
        self.assertEqual((g2.state, g2.payment_kind, g2.adv_state), ('cashed', 'obligation', 'none'))
        self.assertFalse(g2.entry_ids)

    def test_s20_opening_balance_of_a_delivered_supplier_advance(self):
        ch = self.mk_adv_out(amount=12000, book=False, cheque_number='300991')     # شيك قديم: رقمه يُدخل يدويًا
        ch._do_approve_opening(custody='supplier', open_date=self.d(-1), acc_previous=False, note='رصيد افتتاحي')
        self.flush()
        ch._do_cash_out(date=self.d(0))
        self.flush()
        self.assertEqual((ch.state, self.kinds(ch)), ('cashed', ['adv_post']))


# ═══════════════════════════ السحب النقدي ═════════════════════════════════
@tagged('post_install', '-at_install', 'octa_cheque')
class TestMatrixCashWithdrawal(MatrixCase):

    def setUp(self):
        super().setUp()
        self._acc_transit = self._mk_account('نقدية بالطريق (اختبار)', '110977', 'asset_current')
        self.cash_box = self.env['account.journal'].create({'name': 'خزنة (مصفوفة)', 'type': 'cash', 'code': 'CMX'})
        self.carrier = self.env['res.partner'].create({'name': 'حامل السحب'})
        self.settings.write({'cash_transit_account_id': self._acc_transit.id,
                             'cash_default_journal_id': self.cash_box.id})

    def mk_cw(self, amount=20000.0, **kw):
        return self.mk_out(partner=self.carrier, amount=amount, payment_kind='cash_withdrawal', **kw)

    def transit(self):
        lines = self.env['account.move.line'].search([
            ('account_id', '=', self._acc_transit.id), ('parent_state', '=', 'posted')])
        return sum(lines.mapped('balance'))

    def test_w11_withdrawal_refused_by_the_bank_then_cashed_and_delivered(self):
        ch = self.deliver_out(self.mk_cw())
        ch._do_bank_reject_out(date=self.d(0), reason_text='توقيع غير مطابق')
        self.flush()
        self.assertEqual((ch.state, ch.cash_state), ('rejected', 'none'))
        self.assertFalse(ch.entry_ids)
        ch._do_cash_out(date=self.d(0))
        self.flush()
        self.assertEqual((ch.cash_state, self.kinds(ch), self.transit()), ('pending', ['cw_post'], 20000))
        ch._do_cash_receive(date=self.d(0))
        self.flush()
        self.assertEqual((ch.cash_state, self.kinds(ch), self.transit()), ('received', ['cw_post', 'cw_receive'], 0))

    def test_w12_withdrawal_stopped_or_cancelled_or_lost_books_nothing(self):
        stopped = self.deliver_out(self.mk_cw())
        stopped._do_stop_request(date=self.d(0), reason='فُقد من الحامل')
        stopped._do_stop_reply(confirmed=True, date=self.d(0))
        stopped._do_void_stopped(date=self.d(0), reason='موقوف الصرف')
        cancelled = self.mk_cw()
        cancelled.action_approve_issue()
        cancelled._do_cancel_before_delivery(reason='لم يعد مطلوبًا')
        lost = self.deliver_out(self.mk_cw())
        lost._do_mark_lost(reason='الحامل أبلغ بفقده')
        self.flush()
        self.assertEqual((stopped.state, cancelled.state, lost.state), ('cancelled', 'cancelled', 'lost'))
        self.assertFalse((stopped | cancelled | lost).entry_ids)
        self.assertEqual(set((stopped | cancelled | lost).mapped('cash_state')), {'none'})
        self.assertEqual(self.transit(), 0)

    def test_w13_opening_balance_of_a_withdrawal_already_with_the_carrier(self):
        ch = self.mk_cw(amount=8000, book=False, cheque_number='300992')
        ch._do_approve_opening(custody='supplier', open_date=self.d(-1), acc_previous=False, note='رصيد افتتاحي')
        self.flush()
        ch._do_cash_out(date=self.d(0))
        ch._do_cash_receive(date=self.d(0))
        self.flush()
        self.assertEqual((ch.cash_state, self.transit()), ('received', 0))


# ═══════════════════════════ تقاطعات: السياسة والتقارير ═══════════════════
@tagged('post_install', '-at_install', 'octa_cheque')
class TestMatrixCrossCutting(MatrixCase):

    def test_x11_turning_posting_on_with_open_cheques_needs_a_decision(self):
        """شيكات قائمة من كل نوع والترحيل يُفعَّل: إما إقرار ترحيلها بما ينقصها، وإما تعليمها «مسجّلة سابقًا»."""
        self.setup_direct(mode='register')
        adv = self.mk_adv(amount=10000)
        direct = self.mk_direct_in(amount=5000)
        direct.action_approve_receipt()
        with self.fails(UserError, 'لم يُحدَّد مصيره'):
            self.setup_direct()
        self.settings.post_existing_live_cheques = True
        self.setup_direct()
        for ch in (adv, direct):
            self.present(ch)
            self.collect(ch)
        self.assertEqual((self.kinds(adv), self.kinds(direct)), (['adv_post'], ['dx_post']))

    def test_x12_open_cheques_marked_as_recorded_are_never_booked(self):
        self.setup_direct(mode='register')
        adv = self.mk_adv(amount=10000)
        plain = self.mk_open(amount=7000)
        self.settings.action_mark_live_as_recorded()
        self.setup_direct()
        for ch in (adv, plain):
            self.present(ch)
            self.collect(ch)
        self.assertFalse((adv | plain).entry_ids)
        self.assertFalse((adv | plain).filtered('adv_pending'))
        self.assertEqual(plain.payment_kind, 'advance', 'غير المخصص يُتابَع كدفعة مقدمة تشغيليًا فقط')

    def test_x13_reports_and_dashboard_load_with_every_kind_present(self):
        ob, _inv = self.mk_ob_inv(amount=10000)
        plain = self.mk_open(amount=10000, allocs=[(ob, 10000)])
        adv = self.collected_adv(amount=20000)
        direct = self.mk_direct_in(amount=30000)
        direct.action_approve_receipt()
        out_adv = self.cashed_out(self.mk_out(amount=4000, payment_kind='advance'))
        out_direct = self.deliver_out(self.mk_direct_out(amount=6000))
        W = self.env['octa.cheque.report.wizard']
        _t, _f, sections = W.create({'kind': 'cheques'})._build_all()
        rows = [s for s in sections if 'الشيكات' in s['title'] and s['rows'] and 'number' in s['rows'][0]][0]['rows']
        by_number = {r['number']: r for r in rows}
        labels = dict(plain._fields['payment_kind']._description_selection(self.env))
        for ch in (plain, adv, direct, out_adv, out_direct):
            self.assertEqual(by_number[ch.cheque_number]['kind'], labels[ch.payment_kind])
        for kind, partner in (('customer', self.cust), ('supplier', self.supplier)):
            _t, _f, secs = W.create({'kind': kind, 'partner_id': partner.id})._build_all()
            self.assertTrue(secs)
        data = self.Cheque.get_dashboard_data({})
        keys = [c['key'] for c in data['cards']]
        self.assertIn('adv_open_in', keys)
        self.assertIn('adv_open_out', keys)
        pending = self.Cheque.search([('acc_pending_count', '>', 0)])
        self.assertFalse(pending & (plain | adv | direct | out_adv | out_direct))


@tagged('post_install', '-at_install', 'octa_cheque')
class TestMatrixReturnAfterAlternatePayment(MatrixCase):
    """رد الشيك لصاحبه بعد سداد بديل، بالسياستين الأخريين (الترحيل عند التحصيل مغطى في حالات العملاء)."""

    def bounced_paid_and_returned(self, paid):
        ob, inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(ob, 100000)])
        self.present(ch)
        self.reject(ch)
        self.back_from_bank(ch)
        self.alt(ch, [(self.alloc_of(ch, ob), paid)], kind='cash', journal_id=self.journal.id)
        ch._do_return_customer(date=self.d(0), receiver='العميل', reason='سدد نقدًا')
        self.flush()
        inv.invalidate_recordset()
        return ch, ob, inv

    def test_y11_register_mode(self):
        self.setup_direct(mode='register')
        ob = self.mk_ob(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(ob, 100000)])
        self.present(ch)
        self.reject(ch)
        self.back_from_bank(ch)
        self.alt(ch, [(self.alloc_of(ch, ob), 100000)], kind='cash')
        ch._do_return_customer(date=self.d(0), receiver='العميل', reason='سدد نقدًا')
        self.flush()
        self.assertEqual((ch.state, ob.alt_settled, ob.state), ('returned', 100000, 'closed'))
        self.assertFalse(ch.entry_ids)

    def test_y12_notes_policy_full_payment(self):
        self.setup_accounting('notes')
        ch, ob, inv = self.bounced_paid_and_returned(100000)
        self.assertEqual((ch.state, ob.state, inv.amount_residual), ('returned', 'closed', 0))
        holding = self.env['account.move.line'].search([
            ('account_id', 'in', (self._acc_nr | self._acc_uc).ids), ('parent_state', '=', 'posted')])
        self.assertEqual(sum(holding.mapped('balance')), 0, 'لا رصيد معلّق بأوراق القبض بعد الرد')

    def test_y13_notes_policy_partial_payment(self):
        self.setup_accounting('notes')
        ch, ob, inv = self.bounced_paid_and_returned(60000)
        self.assertEqual((ch.state, ob.amount_open, inv.amount_residual), ('returned', 40000, 40000))
        holding = self.env['account.move.line'].search([
            ('account_id', 'in', (self._acc_nr | self._acc_uc).ids), ('parent_state', '=', 'posted')])
        self.assertEqual(sum(holding.mapped('balance')), 0)

    def test_y14_supplier_side_mirror_already_works(self):
        """الصادر كان يعمل هكذا من قبل: شيك الشركة ارتد، سُدد المورد تحويلًا، ثم رد المورد الورقة."""
        self.setup_direct(mode='register')
        ob = self.mk_ob(amount=50000, direction='payable')
        ch = self.deliver_out(self.mk_out(amount=50000, allocs=[(ob, 50000)]))
        ch._do_bank_reject_out(date=self.d(0), reason_text='رصيد غير كافٍ')
        self.alt(ch, [(self.alloc_of(ch, ob), 50000)], kind='transfer')
        ch._do_supplier_return(date=self.d(0), reason='سُدد تحويلًا', receiver='أمين الخزنة', location=self.loc)
        self.flush()
        self.assertEqual((ch.state, ob.alt_settled, ob.state), ('returned', 50000, 'closed'))

    def test_y15_customer_pays_cash_before_the_due_date_and_takes_his_cheque_back(self):
        """شيك آجل محفوظ بالبنك، العميل سدد نقدًا قبل الاستحقاق: يُسحب الأصل من البنك ويُرد له، والقسط مسدَّد."""
        self.setup_direct(mode='register')
        ob = self.mk_ob(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(ob, 100000)], date_offset=20)
        ch._do_bank_keep(bank=self.bank_mine, journal=self.journal)
        self.alt(ch, [(self.alloc_of(ch, ob), 100000)], kind='cash')
        ch._do_withdraw_request(reason='العميل سدد نقدًا')
        ch._do_withdraw_confirm(location=self.loc, ref='محضر استلام من البنك')
        ch._do_return_customer(date=self.d(0), receiver='العميل', reason='سدد نقدًا قبل الاستحقاق')
        self.flush()
        self.assertEqual((ch.state, ch.custody_type), ('returned', 'customer'))
        self.assertEqual((ob.alt_settled, ob.collected_by_cheque, ob.amount_open, ob.state), (100000, 0, 0, 'closed'))

    # ── الشيك القائم (لم يرتد): سداد قبل الاستحقاق ثم استرداد الورقة، بكل سياسة ─────────────
    def held(self):
        """رصيد حسابات الأوراق (قبض / تحت التحصيل / دفع) في الدفاتر."""
        lines = self.env['account.move.line'].search([
            ('account_id', 'in', (self._acc_nr | self._acc_uc | self._acc_np).ids), ('parent_state', '=', 'posted')])
        return sum(lines.mapped('balance'))

    def open_paid_returned(self, paid, post=True, at_bank=False):
        ob, inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(ob, 100000)], date_offset=-1 if at_bank else 20)
        if at_bank:
            self.present(ch)
        kw = {'journal_id': self.journal.id} if post else {}
        self.alt(ch, [(self.alloc_of(ch, ob), paid)], kind='cash', **kw)
        if at_bank:
            ch._do_withdraw_request(reason='العميل سدد نقدًا')
            ch._do_withdraw_confirm(location=self.loc, ref='محضر استلام من البنك')
        ch._do_return_customer(date=self.d(0), receiver='العميل', reason='سدد نقدًا قبل الاستحقاق')
        self.flush()
        inv.invalidate_recordset()
        return ch, ob, inv

    def test_y16_open_cheque_partly_paid_in_cash_then_returned_register(self):
        self.setup_direct(mode='register')
        ch, ob, _inv = self.open_paid_returned(70000, post=False)
        al = ch.allocation_ids
        self.assertEqual((ch.state, al.state, al.amount), ('returned', 'active', 70000),
                         'التخصيص يُختصر لقيمة المسدد ويبقى أثرًا له')
        self.assertEqual((ob.alt_settled, ob.coverage_active, ob.amount_open, ob.state), (70000, 0, 30000, 'open'))
        self.assertFalse(ch.entry_ids)

    def test_y17_open_cheque_paid_then_returned_on_collect_policy(self):
        for paid, residual in ((100000, 0), (70000, 30000)):
            ch, ob, inv = self.open_paid_returned(paid)
            self.assertEqual((ch.state, ob.amount_open, inv.amount_residual), ('returned', residual, residual))
            self.assertEqual(self.kinds(ch), ['alt_payment'], 'لا قيد للشيك نفسه: لم يُحصَّل')

    def test_y18_open_cheque_fully_paid_then_returned_notes_policy(self):
        self.setup_accounting('notes')
        ch, ob, inv = self.open_paid_returned(100000)
        self.assertEqual((ch.state, ob.state, inv.amount_residual), ('returned', 'closed', 0))
        self.assertEqual(self.held(), 0, 'لا رصيد بأوراق القبض لشيك رُدّ لصاحبه')
        self.assertEqual(self.kinds(ch), ['alt_payment', 'bounce'])

    def test_y19_open_cheque_partly_paid_then_returned_notes_policy(self):
        """الأهم محاسبيًا: القيد المثبت بأوراق القبض يُعكس بكامل قيمته (100) لا بقيمة التخصيص بعد اختصاره (70)."""
        self.setup_accounting('notes')
        ch, ob, inv = self.open_paid_returned(70000)
        self.assertEqual((ch.state, ob.amount_open, inv.amount_residual), ('returned', 30000, 30000))
        self.assertEqual(self.held(), 0)
        bounce = self.live_entries(ch, 'bounce')
        self.assertEqual(bounce.amount, 100000)
        self.assert_balanced(ch.entry_ids.move_id)
        self.assertFalse(ch.allocation_ids.filtered('acc_pending'))

    def test_y20_cheque_under_collection_partly_paid_withdrawn_and_returned_notes_policy(self):
        self.setup_accounting('notes')
        ch, ob, inv = self.open_paid_returned(40000, at_bank=True)
        self.assertEqual((ch.state, ob.amount_open, inv.amount_residual), ('returned', 60000, 60000))
        self.assertEqual(self.held(), 0)

    def part_cash_then_replaced(self, mode):
        """شيك آجل 100: العميل دفع 60 نقدًا واستبدل الشيك بشيك 40."""
        ob, inv = self.mk_ob_inv(amount=100000)
        old = self.mk_open(amount=100000, allocs=[(ob, 100000)], date_offset=20)
        kw = {'journal_id': self.journal.id} if mode != 'register' else {}
        self.alt(old, [(self.alloc_of(old, ob), 60000)], kind='cash', **kw)
        rep = self.mk_repl(old, [{'amount': 40000, 'allocs': [(ob, 40000)]}])
        self.assertEqual((rep.old_alt_total, rep.old_moved_total, rep.difference), (60000, 40000, 0))
        rep.action_confirm()
        self.flush()
        inv.invalidate_recordset()
        new = rep.result_new_ids
        self.assertEqual((old.state, new.state, new.amount), ('replaced', 'open', 40000))
        self.assertEqual((ob.alt_settled, ob.coverage_active, ob.amount_open, ob.amount_uncovered),
                         (60000, 40000, 40000, 0))
        return old, new, ob, inv

    def test_y21_part_cash_then_open_cheque_replaced_with_the_rest_register(self):
        self.setup_direct(mode='register')
        old, new, _ob, _inv = self.part_cash_then_replaced('register')
        self.assertFalse((old | new).entry_ids)

    def test_y24_part_cash_then_open_cheque_replaced_with_the_rest_on_collect(self):
        old, new, _ob, inv = self.part_cash_then_replaced('on_collect')
        self.assertEqual(inv.amount_residual, 40000, 'الباقي يُسدَّد عند تحصيل الشيك الجديد')
        self.present(new, offset=10)
        self.collect(new, offset=10)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 0)

    def test_y25_part_cash_then_open_cheque_replaced_with_the_rest_notes(self):
        self.setup_accounting('notes')
        old, new, _ob, inv = self.part_cash_then_replaced('notes')
        self.assertEqual(inv.amount_residual, 0, '60 نقدًا + 40 ورقة قبض جديدة')
        self.assertEqual(self.held(), 40000, 'بأوراق القبض الشيك الجديد وحده')
        self.assertFalse((old | new).allocation_ids.filtered('acc_pending'))
        self.present(new, offset=10)
        self.collect(new, offset=10)
        self.assertEqual(self.held(), 0)

    # ── مرآة الموردين: الشركة سددت المورد تحويلًا قبل استحقاق شيكها واستردت الورقة ─────────
    def out_paid_returned(self, paid, post=True):
        ob, bill = self.mk_ob_inv(kind='in', amount=50000)
        ch = self.deliver_out(self.mk_out(amount=50000, allocs=[(ob, 50000)], date_offset=20))
        kw = {'journal_id': self.journal.id} if post else {}
        self.alt(ch, [(self.alloc_of(ch, ob), paid)], kind='transfer', **kw)
        ch._do_supplier_return(date=self.d(0), reason='سُدد تحويلًا قبل الاستحقاق', receiver='أمين الخزنة',
                               location=self.loc)
        self.flush()
        bill.invalidate_recordset()
        return ch, ob, bill

    def test_y22_supplier_paid_by_transfer_before_due_date_returns_our_cheque(self):
        for mode in ('register', 'on_collect', 'notes'):
            if mode == 'register':
                self.setup_direct(mode='register')
            else:
                self.setup_accounting(mode)
            for paid, left in ((50000, 0), (30000, 20000)):
                ch, ob, bill = self.out_paid_returned(paid, post=mode != 'register')
                self.assertEqual((ch.state, ob.alt_settled, ob.amount_open), ('returned', paid, left), mode)
                if mode != 'register':
                    self.assertEqual(bill.amount_residual, left, mode)
                if mode == 'notes':
                    self.assertEqual(self.held(), 0, 'لا رصيد بأوراق الدفع لشيك استُرد')
                    self.assert_balanced(ch.entry_ids.move_id)
                    self.assertFalse(ch.allocation_ids.filtered('acc_pending'))

    # ── شيك مظهَّر لم يقدَّم: العميل دفع للمورد مباشرة، فرد المورد الشيك ورددناه للعميل ────────
    def test_y23_endorsed_cheque_customer_pays_the_supplier_directly_and_gets_his_cheque_back(self):
        for mode in ('register', 'notes'):
            if mode == 'register':
                self.setup_direct(mode='register')
            else:
                self.setup_accounting(mode)
            c_ob, c_inv = self.mk_ob_inv(kind='out', amount=100000)
            s_ob, s_bill = self.mk_ob_inv(kind='in', amount=100000)
            ch = self.mk_open(amount=100000, allocs=[(c_ob, 100000)], date_offset=20)
            self.endorse(ch, self.supplier, [(s_ob, 100000)])
            ra = ch.allocation_ids.filtered(lambda a: a.direction == 'receivable')
            pa = ch.allocation_ids.filtered(lambda a: a.direction == 'payable')
            s = self.env['octa.cheque.alt.settlement'].create({
                'cheque_id': ch.id, 'kind': 'tripartite', 'date': self.d(0), 'memo': 'إيصال تحويل العميل للمورد',
                'line_ids': [Command.create({'allocation_id': ra.id, 'counter_allocation_id': pa.id,
                                             'amount': 100000})]})
            s.action_confirm()
            ch._do_endorsement_returned(date=self.d(0), location=self.loc, reason='العميل دفع للمورد مباشرة')
            self.flush()
            self.assertEqual((ch.state, ch.custody_type), ('open', 'company'), mode)
            ch._do_return_customer(date=self.d(0), receiver='العميل', reason='سدد للمورد مباشرة')
            self.flush()
            self.assertEqual(ch.state, 'returned', mode)
            self.assertEqual((c_ob.state, s_ob.state, c_ob.alt_settled, s_ob.alt_settled),
                             ('closed', 'closed', 100000, 100000), mode)
            if mode == 'notes':
                (c_inv | s_bill).invalidate_recordset()
                for rec in (c_inv, s_bill):
                    self.assertEqual(rec.amount_residual, 0)
                self.assertEqual(self.held(), 0)
