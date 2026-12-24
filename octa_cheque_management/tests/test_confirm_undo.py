# -*- coding: utf-8 -*-
"""تصحيح تأكيد تحصيل / صرف سُجّل بالخطأ («إلغاء تأكيد التحصيل / الصرف»).

القاعدة المختبَرة: بعد الإلغاء يعود الشيك والتزاماته وفواتيره ودفاتره كما كانت قبل التأكيد تمامًا، ويمكن بعدها تسجيل
النتيجة الصحيحة (تحصيل / رفض / رد ...) بلا قيد مزدوج. وما لا يجوز إلغاؤه بصمت يُرفض برسالة تدل على الخطوة السابقة.
"""
from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .test_case_matrix import MatrixCase


class UndoCase(MatrixCase):

    def undo(self, ch, reason='تأكيد سُجّل على شيك غير المقصود', **kw):
        ch._do_confirm_undo(reason=reason, **kw)
        self.flush()

    def bal(self, account):
        lines = self.env['account.move.line'].search([
            ('account_id', '=', account.id), ('parent_state', '=', 'posted')])
        return sum(lines.mapped('balance'))

    def payments(self, ch):
        return self.env['account.payment'].search([('octa_cheque_id', '=', ch.id)])

    def collected_plain(self, amount=100000, **kw):
        ob, inv = self.mk_ob_inv(amount=amount)
        ch = self.mk_open(amount=amount, allocs=[(ob, amount)], **kw)
        self.present(ch)
        self.collect(ch, ref='إضافة 77', fees=50.0)
        inv.invalidate_recordset()
        return ch, ob, inv


# ═══════════════════════════ الوارد (ترحيل عند التحصيل) ═════════════════════
@tagged('post_install', '-at_install', 'octa_cheque')
class TestConfirmUndoIncoming(UndoCase):

    def test_01_wrong_collection_is_undone_then_collected_again_once(self):
        ch, ob, inv = self.collected_plain()
        self.assertEqual((ch.state, ob.state, inv.amount_residual), ('collected', 'closed', 0))
        collected_event = ch.event_ids.filtered(lambda e: e.event_type == 'collected')
        # معتمد مالي وسبب مكتوب
        with self.fails(AccessError):
            ch.with_user(self.users['accountant'])._do_confirm_undo(reason='خطأ')
        with self.fails(UserError, 'اكتب سبب إلغاء التأكيد'):
            ch._do_confirm_undo(reason='  ')
        self.undo(ch)
        inv.invalidate_recordset()
        att = ch.attempt_ids
        self.assertEqual((ch.state, ch.bank_position, ch.custody_type, ch.collected_date),
                         ('open', 'presented', 'bank', False))
        self.assertEqual((len(att), att.state, att.result_date, att.fees, att.bank_ref),
                         (1, 'presented', False, 0, False), 'نفس التقديم يعود بانتظار نتيجة البنك')
        self.assertEqual((ob.collected_by_cheque, ob.coverage_active, ob.amount_open, ob.state),
                         (0, 100000, 100000, 'open'), 'القسط يعود مغطى بشيك قائم لا محصَّلًا')
        self.assertEqual(inv.amount_residual, 100000)
        self.assertFalse(self.live_entries(ch))
        self.assertEqual(self.payments(ch).mapped('state'), ['canceled'])
        self.assertEqual(ch.allocation_ids.acc_status, 'none')
        ev = ch.event_ids.filtered(lambda e: e.event_type == 'confirmation_reversed')
        self.assertEqual((len(ev), ev.correction_of_id), (1, collected_event), 'يبقى التأكيد الأصلي ويُشار إليه')
        self.assertIn('أُلغي تأكيد التحصيل', ev.note)
        # لا إلغاء ثانٍ لشيك قائم
        with self.fails(UserError, 'الإجراء غير متاح'):
            ch._do_confirm_undo(reason='مرة ثانية')
        # النتيجة الصحيحة: حُصّل فعلًا في اليوم التالي
        self.collect(ch, offset=1, ref='إضافة 78')
        inv.invalidate_recordset()
        self.assertEqual((ch.state, ob.state, inv.amount_residual), ('collected', 'closed', 0))
        self.assertEqual(self.kinds(ch), ['collection'], 'قيد تحصيل حيّ واحد')
        states = self.payments(ch).mapped('state')
        self.assertEqual((len(states), states.count('canceled')), (2, 1), 'الملغاة تبقى ملغاة، وواحدة جديدة مرحّلة')
        self.assertEqual(len(ch.attempt_ids), 1)

    def test_02_the_cheque_actually_bounced(self):
        ch, ob, inv = self.collected_plain()
        self.undo(ch, reason='البنك عكس الإضافة: الشيك مرتد')
        self.reject(ch, text='رصيد غير كافٍ')
        inv.invalidate_recordset()
        self.assertEqual((ch.state, ob.rejected_unsettled, inv.amount_residual), ('rejected', 100000, 100000))
        self.assertFalse(self.live_entries(ch))
        self.assertEqual(ch.attempt_ids.state, 'rejected')

    def test_03_advance_collection_is_undone_and_booked_again_once(self):
        ch = self.collected_adv()
        self.assertEqual((ch.adv_state, self.bal(self._acc_adv_c)), ('open', -100000))
        self.undo(ch)
        self.assertEqual((ch.state, ch.adv_state, self.bal(self._acc_adv_c)), ('open', 'none', 0))
        self.assertFalse(self.live_entries(ch))
        self.collect(ch, offset=1)
        post = self.live_entries(ch, 'adv_post')
        self.assertEqual((len(post), post.idem_key, self.bal(self._acc_adv_c)), (1, 'adv_post:2', -100000))
        self.assertEqual(ch.adv_state, 'open')

    def test_04_what_was_built_on_the_confirmation_is_reversed_first(self):
        ch = self.collected_adv()
        ob, inv = self.mk_ob_inv(amount=40000)
        al = self.late(ch, ob, 40000)
        with self.fails(UserError, 'تخصيصات من رصيد الدفعة المقدمة'):
            ch._do_confirm_undo(reason='خطأ')
        al.action_unapply_advance(reason='يُلغى التأكيد')
        self.undo(ch)
        inv.invalidate_recordset()
        self.assertEqual((ch.state, inv.amount_residual, self.bal(self._acc_adv_c)), ('open', 40000, 0))
        self.assertFalse(self.live_entries(ch, 'adv_post'))

    def test_05_automatic_advance_goes_back_to_what_was_recorded(self):
        ob, inv = self.mk_ob_inv(amount=60000)
        ch = self.mk_open(amount=100000, allocs=[(ob, 60000)])
        self.present(ch)
        self.collect(ch)
        self.assertEqual((ch.payment_kind, ch.adv_auto, self.kinds(ch)), ('advance', True, ['adv_post', 'collection']))
        self.undo(ch)
        inv.invalidate_recordset()
        self.assertEqual((ch.payment_kind, ch.adv_auto, ch.state), ('obligation', False, 'open'))
        self.assertEqual((inv.amount_residual, self.bal(self._acc_adv_c)), (60000, 0))
        self.assertFalse(self.live_entries(ch))
        self.assertEqual(sorted(self.payments(ch).mapped('state')), ['canceled', 'canceled'])
        # يُحصَّل من جديد: يعامل الباقي دفعة مقدمة مرة أخرى، بقيد واحد لكل أثر
        self.collect(ch, offset=1)
        self.assertEqual((ch.payment_kind, ch.adv_auto, self.kinds(ch)), ('advance', True, ['adv_post', 'collection']))

    def test_06_direct_cheque(self):
        ch = self.mk_direct_in(amount=30000)
        ch.action_approve_receipt()
        self.present(ch)
        self.collect(ch)
        self.assertEqual(self.bal(self._acc_loan), -30000)
        self.undo(ch)
        self.assertEqual((ch.state, self.bal(self._acc_loan)), ('open', 0))
        self.collect(ch, offset=1)
        self.assertEqual((self.live_entries(ch).mapped('idem_key'), self.bal(self._acc_loan)), (['dx_post:2'], -30000))

    def test_07_bank_batch_line_and_batch_are_reopened(self):
        ob1, _i1 = self.mk_ob_inv(amount=10000)
        ob2, _i2 = self.mk_ob_inv(amount=20000)
        a = self.mk_open(amount=10000, allocs=[(ob1, 10000)])
        b = self.mk_open(amount=20000, allocs=[(ob2, 20000)])
        pf = self.env['octa.cheque.portfolio'].create({
            'kind': 'collection', 'bank_id': self.bank_mine.id, 'journal_id': self.journal.id, 'date': self.d(0),
            'bank_ref': 'إيصال 5', 'line_ids': [Command.create({'cheque_id': c.id}) for c in (a, b)]})
        pf.action_submit()
        self.flush()
        wiz = self.env['octa.cheque.portfolio.result'].browse(pf.action_open_results_wizard()['res_id'])
        wiz.line_ids.write({'result': 'collected'})
        wiz.action_apply()
        self.flush()
        self.assertEqual(pf.state, 'closed')
        self.undo(b, reason='نتيجة الحافظة سُجّلت على الشيك الخطأ')
        line_b = pf.line_ids.filtered(lambda l: l.cheque_id == b)
        self.assertEqual((pf.state, line_b.state, line_b.result_date), ('submitted', 'pending', False))
        self.assertEqual((pf.line_ids - line_b).state, 'collected')
        # النتيجة الصحيحة من نفس الحافظة: مرفوض
        wiz = self.env['octa.cheque.portfolio.result'].browse(pf.action_open_results_wizard()['res_id'])
        self.assertEqual(wiz.line_ids.cheque_id, b)
        wiz.line_ids.write({'result': 'rejected', 'reason_text': 'توقيع غير مطابق'})
        wiz.action_apply()
        self.flush()
        self.assertEqual((pf.state, b.state, a.state), ('closed', 'rejected', 'collected'))

    def test_08_supplier_collection_of_an_endorsed_cheque(self):
        c_ob, c_inv = self.mk_ob_inv(kind='out', amount=100000)
        s_ob, s_bill = self.mk_ob_inv(kind='in', amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(c_ob, 100000)])
        self.endorse(ch, self.supplier, [(s_ob, 100000)])
        ch._do_endorsement_collected(date=self.d(1), ref='إيصال المورد 12')
        self.flush()
        (c_inv | s_bill).invalidate_recordset()
        self.assertEqual((ch.state, ch.endorsement_state, c_inv.amount_residual, s_bill.amount_residual),
                         ('collected', 'collected', 0, 0))
        self.assertEqual(ch.with_context(wiz_key='confirm_undo').action_open_wizard()['name'],
                         'إلغاء تأكيد تحصيل المورد (تصحيح)')
        self.undo(ch, reason='المورد لم يحصّل بعد: الإيصال لشيك آخر')
        (c_inv | s_bill).invalidate_recordset()
        self.assertEqual((ch.state, ch.endorsement_state, ch.custody_type), ('open', 'active', 'supplier'))
        self.assertEqual((c_inv.amount_residual, s_bill.amount_residual), (100000, 100000))
        self.assertEqual((c_ob.coverage_active, s_ob.coverage_active, c_ob.state, s_ob.state),
                         (100000, 100000, 'open', 'open'))
        self.assertFalse(self.live_entries(ch))
        self.assertEqual(ch.endorsement_ids.state, 'delivered')
        # ثم ما حدث فعلًا: بنك المورد رفض الشيك
        ch._do_endorsement_bounced(date=self.d(2), reason_text='حساب مغلق')
        self.flush()
        self.assertEqual(ch.state, 'rejected')

    def test_09_entry_matched_with_a_bank_statement_is_not_undone_silently(self):
        ch, _ob, inv = self.collected_plain()
        pay = self.payments(ch)
        out_line = pay.move_id.line_ids.filtered(lambda l: l.account_id != pay.destination_account_id)
        st_line = self.env['account.bank.statement.line'].create({
            'journal_id': self.journal.id, 'amount': 100000, 'date': self.d(0), 'payment_ref': 'تحصيل شيك'})
        _liq, suspense, _other = st_line.with_context(skip_account_move_synchronization=True)._seek_for_lines()
        suspense.with_context(skip_account_move_synchronization=True).account_id = out_line.account_id
        (suspense + out_line).reconcile()
        with self.fails(UserError, 'كشف البنك'):
            ch._do_confirm_undo(reason='خطأ')
        inv.invalidate_recordset()
        self.assertEqual((ch.state, inv.amount_residual, self.kinds(ch)), ('collected', 0, ['collection']))

    def test_10_locked_period_refuses_cleanly(self):
        ch, _ob, inv = self.collected_plain()
        self.company.fiscalyear_lock_date = self.d(0)
        with self.fails(UserError, 'فترة مقفلة'):
            ch._do_confirm_undo(reason='خطأ')
        inv.invalidate_recordset()
        self.assertEqual((ch.state, inv.amount_residual, self.kinds(ch)), ('collected', 0, ['collection']))
        self.assertFalse(ch.event_ids.filtered(lambda e: e.event_type == 'confirmation_reversed'))

    def test_11_advance_refunded_in_the_books_is_not_undone_silently(self):
        ch = self.collected_adv()
        adv_line = self.line_on(self.live_entries(ch, 'adv_post').move_id, self._acc_adv_c)
        refund = self.env['account.move'].create({
            'journal_id': self.company_data['default_journal_misc'].id, 'date': self.d(0),
            'line_ids': [
                Command.create({'account_id': self._acc_adv_c.id, 'partner_id': self.cust.id, 'debit': 100000}),
                Command.create({'account_id': self.company_data['default_account_revenue'].id, 'credit': 100000}),
            ]})
        refund.action_post()
        (refund.line_ids.filtered(lambda l: l.account_id == self._acc_adv_c) + adv_line).reconcile()
        with self.fails(UserError, 'سُوّي في المحاسبة'):
            ch._do_confirm_undo(reason='خطأ')
        self.assertEqual(ch.state, 'collected')


# ═══════════════════════════ الصادر (ترحيل عند الصرف) ═══════════════════════
@tagged('post_install', '-at_install', 'octa_cheque')
class TestConfirmUndoOutgoing(UndoCase):

    def test_01_wrong_cash_out_is_undone_then_cashed_again_once(self):
        ob, bill = self.mk_ob_inv(kind='in', amount=50000)
        ch = self.cashed_out(self.mk_out(amount=50000, allocs=[(ob, 50000)]))
        bill.invalidate_recordset()
        self.assertEqual((ch.state, ch.leaf_id.state, bill.amount_residual), ('cashed', 'cashed', 0))
        self.assertEqual(ch.with_context(wiz_key='confirm_undo').action_open_wizard()['name'],
                         'إلغاء تأكيد الصرف (تصحيح)')
        self.undo(ch, reason='الخصم بكشف البنك لشيك آخر')
        bill.invalidate_recordset()
        self.assertEqual((ch.state, ch.out_stage, ch.custody_type, ch.collected_date, ch.leaf_id.state),
                         ('open', 'delivered', 'supplier', False, 'delivered'))
        self.assertEqual((bill.amount_residual, ob.coverage_active, ob.collected_by_cheque, ob.state),
                         (50000, 50000, 0, 'open'))
        self.assertFalse(self.live_entries(ch))
        self.assertEqual(ch.attempt_ids.mapped('state'), ['cancelled'])
        ch._do_cash_out(date=self.d(1))
        self.flush()
        bill.invalidate_recordset()
        self.assertEqual((ch.state, ch.leaf_id.state, bill.amount_residual, self.kinds(ch)),
                         ('cashed', 'cashed', 0, ['cash']))

    def test_02_cheque_cashed_after_a_bank_refusal_goes_back_to_refused(self):
        ob, _bill = self.mk_ob_inv(kind='in', amount=50000)
        ch = self.deliver_out(self.mk_out(amount=50000, allocs=[(ob, 50000)]))
        ch._do_bank_reject_out(date=self.d(0), reason_text='توقيع غير مطابق')
        ch._do_cash_out(date=self.d(1))
        self.flush()
        self.undo(ch)
        self.assertEqual((ch.state, ch.out_stage, ch.leaf_id.state), ('rejected', 'delivered', 'delivered'))

    def test_03_supplier_advance(self):
        ch = self.cashed_out(self.mk_out(amount=40000, payment_kind='advance'))
        self.assertEqual(self.bal(self._acc_adv_s), 40000)
        self.undo(ch)
        self.assertEqual((ch.state, ch.adv_state, self.bal(self._acc_adv_s)), ('open', 'none', 0))
        # ثم رد المورد الشيك: لا أثر باقٍ
        ch._do_supplier_return(date=self.d(0), reason='أُلغي أمر التوريد', location=self.loc)
        self.flush()
        self.assertEqual(ch.state, 'returned')
        self.assertFalse(self.live_entries(ch))

    def test_04_pending_stop_request_is_pending_again(self):
        ob, _bill = self.mk_ob_inv(kind='in', amount=50000)
        ch = self.deliver_out(self.mk_out(amount=50000, allocs=[(ob, 50000)]))
        ch._do_stop_request(date=self.d(0), reason='نزاع مع المورد')
        ch._do_cash_out(date=self.d(0))
        self.flush()
        self.assertEqual(ch.stop_state, 'denied')
        self.undo(ch)
        self.assertEqual((ch.state, ch.stop_state), ('open', 'requested'))
        ch._do_stop_reply(confirmed=True, date=self.d(0))
        ch._do_void_stopped(date=self.d(0), reason='موقوف الصرف')
        self.flush()
        self.assertEqual(ch.state, 'cancelled')

    def test_05_direct_payment(self):
        ch = self.cashed_out(self.mk_direct_out(amount=6000))
        self.assertEqual(self.bal(self._acc_tax), 6000)
        self.undo(ch)
        self.assertEqual((ch.state, self.bal(self._acc_tax)), ('open', 0))
        self.assertFalse(self.live_entries(ch))


@tagged('post_install', '-at_install', 'octa_cheque')
class TestConfirmUndoCashWithdrawal(UndoCase):

    def setUp(self):
        super().setUp()
        self._acc_transit = self._mk_account('نقدية بالطريق (تصحيح)', '110978', 'asset_current')
        self.cash_box = self.env['account.journal'].create({'name': 'خزنة (تصحيح)', 'type': 'cash', 'code': 'CUN'})
        self.carrier = self.env['res.partner'].create({'name': 'حامل السحب'})
        self.settings.write({'cash_transit_account_id': self._acc_transit.id,
                             'cash_default_journal_id': self.cash_box.id})

    def test_01_withdrawal_receipt_is_undone_before_the_cash_out(self):
        ch = self.cashed_out(self.mk_out(partner=self.carrier, amount=20000, payment_kind='cash_withdrawal'))
        ch._do_cash_receive(date=self.d(0))
        self.flush()
        self.assertEqual((ch.cash_state, self.bal(self._acc_transit)), ('received', 0))
        with self.fails(UserError, 'ألغِ التوريد أولًا'):
            ch._do_confirm_undo(reason='خطأ')
        ch._do_cash_receive_undo(reason='لم تُورَّد نقدية: الشيك لم يُصرف أصلًا')
        self.flush()
        self.assertEqual((ch.cash_state, self.bal(self._acc_transit)), ('pending', 20000))
        self.undo(ch, reason='الحامل لم يصرف الشيك')
        self.assertEqual((ch.state, ch.cash_state, ch.leaf_id.state, self.bal(self._acc_transit)),
                         ('open', 'none', 'delivered', 0))
        self.assertEqual(self.bal(self.cash_box.default_account_id), 0)
        self.assertFalse(self.live_entries(ch, 'cw_post'))
        # الحامل يرد الورقة
        ch._do_supplier_return(date=self.d(0), reason='لم يُصرف', location=self.loc)
        self.flush()
        self.assertEqual(ch.state, 'returned')


# ═══════════════════════════ السياستان الأخريان ═════════════════════════════
@tagged('post_install', '-at_install', 'octa_cheque')
class TestConfirmUndoPolicies(UndoCase):

    def test_01_register_mode_is_operational_only(self):
        self.setup_direct(mode='register')
        ob = self.mk_ob(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(ob, 100000)])
        self.present(ch)
        self.collect(ch)
        self.assertEqual(ob.state, 'closed')
        self.undo(ch)
        self.assertEqual((ch.state, ch.bank_position, ob.state, ob.coverage_active), ('open', 'presented', 'open', 100000))
        self.assertFalse(ch.entry_ids)
        # دفعة مقدمة أُقفل رصيدها: يُعاد فتحه أولًا
        adv = self.collected_adv(amount=30000)
        adv._do_adv_close(reason='رُدّت للعميل نقدًا')
        with self.fails(UserError, 'مقفل'):
            adv._do_confirm_undo(reason='خطأ')
        adv._do_adv_reopen(reason='يُلغى التأكيد')
        self.undo(adv)
        self.assertEqual((adv.state, adv.adv_state), ('open', 'none'))

    def test_02_register_mode_payment_linked_by_the_user_is_left_alone(self):
        self.setup_direct(mode='register')
        ob, inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(ob, 100000)])
        self.present(ch)
        pay = self.env['account.payment'].create({
            'payment_type': 'inbound', 'partner_type': 'customer', 'partner_id': self.cust.id, 'amount': 100000,
            'journal_id': self.journal.id, 'date': self.d(0)})
        pay.action_post()
        self.collect(ch, payment=pay)
        self.assertEqual((pay.octa_cheque_id, ch.attempt_ids.payment_id), (ch, pay))
        self.undo(ch)
        self.assertFalse(pay.octa_cheque_id, 'تُفك علامة الشيك عن الدفعة')
        self.assertNotEqual(pay.state, 'canceled', 'دفعة المستخدم لا تُلغى')
        self.assertFalse(ch.attempt_ids.payment_id)

    def test_03_notes_policy_incoming_goes_back_under_collection(self):
        self.setup_accounting('notes')
        ch, ob, inv = self.collected_plain()
        self.assertEqual((self.bal(self._acc_uc), self.bal(self._acc_nr), ch.allocation_ids.acc_status), (0, 0, 'paid'))
        self.undo(ch)
        inv.invalidate_recordset()
        self.assertEqual((ch.state, ch.allocation_ids.acc_status, self.bal(self._acc_uc)), ('open', 'uc', 100000))
        self.assertEqual(inv.amount_residual, 0, 'الفاتورة ما زالت مسوّاة بورقة القبض')
        self.assertEqual(self.kinds(ch), ['deposit', 'receipt'])
        self.reject(ch, text='رصيد غير كافٍ')
        inv.invalidate_recordset()
        self.assertEqual((self.bal(self._acc_uc), self.bal(self._acc_nr), inv.amount_residual), (0, 0, 100000))

    def test_04_notes_policy_outgoing_goes_back_to_notes_payable(self):
        self.setup_accounting('notes')
        ob, bill = self.mk_ob_inv(kind='in', amount=50000)
        ch = self.cashed_out(self.mk_out(amount=50000, allocs=[(ob, 50000)]))
        self.assertEqual((self.bal(self._acc_np), ch.allocation_ids.acc_status), (0, 'paid'))
        self.undo(ch)
        bill.invalidate_recordset()
        self.assertEqual((ch.state, ch.allocation_ids.acc_status, self.bal(self._acc_np), bill.amount_residual),
                         ('open', 'issued', -50000, 0))
        ch._do_cash_out(date=self.d(1))
        self.flush()
        self.assertEqual((ch.state, self.bal(self._acc_np), self.kinds(ch)), ('cashed', 0, ['cash', 'issue']))

    def test_05_notes_policy_endorsed_cheque(self):
        self.setup_accounting('notes')
        c_ob, c_inv = self.mk_ob_inv(kind='out', amount=100000)
        s_ob, s_bill = self.mk_ob_inv(kind='in', amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(c_ob, 100000)])
        self.endorse(ch, self.supplier, [(s_ob, 100000)])
        ch._do_endorsement_collected(date=self.d(1), ref='إيصال المورد 12')
        self.flush()
        before = self.kinds(ch)
        self.undo(ch)
        self.assertEqual((ch.state, ch.endorsement_state, self.kinds(ch)), ('open', 'active', before))
        ch._do_endorsement_returned(date=self.d(1), location=self.loc, reason='لم يقدَّم')
        self.flush()
        (c_inv | s_bill).invalidate_recordset()
        self.assertEqual((ch.custody_type, c_inv.amount_residual, s_bill.amount_residual, self.bal(self._acc_nr)),
                         ('company', 0, 100000, 100000))

    def test_06_wizard_runs_the_correction(self):
        ch, ob, _inv = self.collected_plain()
        act = ch.with_context(wiz_key='confirm_undo').action_open_wizard()
        self.assertEqual(act['name'], 'إلغاء تأكيد التحصيل (تصحيح)')
        wiz = self.env['octa.cheque.action.wizard'].with_context(**act['context']).create({})
        with self.fails(UserError):
            wiz.action_confirm()
        wiz.reason = 'نتيجة ملف البنك لشيك آخر'
        wiz.action_confirm()
        self.flush()
        self.assertEqual((ch.state, ob.state), ('open', 'open'))
        with self.fails(AccessError):
            ch.with_user(self.users['accountant']).with_context(wiz_key='confirm_undo').action_open_wizard()
        # شيك لم يُحصَّل: الإجراء غير متاح
        with self.fails(UserError, 'الإجراء غير متاح'):
            ch._do_confirm_undo(reason='لا شيء')


# ═══════════════════════════ تصحيح تخصيص وُضع على التزام خطأ ═════════════════
@tagged('post_install', '-at_install', 'octa_cheque')
class TestAllocationCorrection(UndoCase):

    def release(self, ch, ob, reason='خُصّص على القسط الخطأ'):
        self.alloc_of(ch, ob).action_release_manual(reason=reason)
        self.flush()

    def test_01_wrong_instalment_on_an_open_cheque_is_fixed_before_collection(self):
        wrong, wrong_inv = self.mk_ob_inv(amount=100000)
        right, right_inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(wrong, 100000)])
        al = self.alloc_of(ch, wrong)
        with self.fails(AccessError):
            al.with_user(self.users['custodian']).action_release_manual(reason='x')
        with self.fails(UserError, 'اكتب سبب إيقاف التخصيص'):
            al.action_release_manual(reason=' ')
        self.release(ch, wrong)
        self.assertEqual((al.state, ch.unallocated_amount, wrong.coverage_active), ('released', 100000, 0))
        self.assertIn('allocation_released', self.events(ch))
        ch._add_allocation(right, 100000)
        self.present(ch)
        self.collect(ch)
        (wrong_inv | right_inv).invalidate_recordset()
        self.assertEqual((wrong_inv.amount_residual, right_inv.amount_residual, ch.payment_kind),
                         (100000, 0, 'obligation'))

    def test_02_wrong_bill_on_a_delivered_supplier_cheque(self):
        wrong, wrong_bill = self.mk_ob_inv(kind='in', amount=50000)
        right, right_bill = self.mk_ob_inv(kind='in', amount=50000)
        ch = self.deliver_out(self.mk_out(amount=50000, allocs=[(wrong, 50000)]))
        self.release(ch, wrong, reason='الفاتورة الخطأ')
        ch._add_allocation(right, 50000)
        ch._do_cash_out(date=self.d(0))
        self.flush()
        (wrong_bill | right_bill).invalidate_recordset()
        self.assertEqual((wrong_bill.amount_residual, right_bill.amount_residual), (50000, 0))

    def test_03_collected_on_the_wrong_invoice_is_fixed_step_by_step(self):
        """الخطأ اكتُشف بعد التحصيل: إلغاء التأكيد ← إيقاف التخصيص ← التخصيص الصحيح ← التأكيد من جديد."""
        wrong, wrong_inv = self.mk_ob_inv(amount=100000)
        right, right_inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(wrong, 100000)])
        self.present(ch)
        self.collect(ch)
        with self.fails(UserError, 'الإجراء غير متاح'):
            self.alloc_of(ch, wrong).action_release_manual(reason='بعد التحصيل')
        self.undo(ch, reason='حُصّل على فاتورة خطأ')
        self.release(ch, wrong)
        ch._add_allocation(right, 100000)
        self.collect(ch)
        (wrong_inv | right_inv).invalidate_recordset()
        self.assertEqual((wrong_inv.amount_residual, right_inv.amount_residual), (100000, 0))
        self.assertEqual((wrong.state, right.state, self.kinds(ch)), ('open', 'closed', ['collection']))

    def test_04_what_has_its_own_procedure_is_refused(self):
        ob, _inv = self.mk_ob_inv(amount=100000)
        # مرفوض: الرفض لا يُخفى بإيقاف التغطية
        rejected = self.mk_open(amount=100000, allocs=[(ob, 100000)])
        self.present(rejected)
        self.reject(rejected)
        with self.fails(UserError, 'الإجراء غير متاح'):
            self.alloc_of(rejected, ob).action_release_manual(reason='x')
        self.back_from_bank(rejected)
        rejected._do_return_customer(date=self.d(0), receiver='العميل', reason='رد')
        self.flush()
        # عليه سداد بديل
        paid = self.mk_open(amount=100000, allocs=[(ob, 100000)], date_offset=20)
        self.alt(paid, [(self.alloc_of(paid, ob), 30000)], kind='cash', journal_id=self.journal.id)
        with self.fails(UserError, 'سداد بديل'):
            self.alloc_of(paid, ob).action_release_manual(reason='x')
        # مظهَّر لمورد
        c_ob, _c = self.mk_ob_inv(amount=40000)
        s_ob, _s = self.mk_ob_inv(kind='in', amount=40000)
        endorsed = self.mk_open(amount=40000, allocs=[(c_ob, 40000)])
        self.endorse(endorsed, self.supplier, [(s_ob, 40000)])
        for al in endorsed.allocation_ids:
            with self.fails(UserError, 'مظهَّر لمورد'):
                al.action_release_manual(reason='x')

    def test_05_notes_policy_reverses_the_note_and_books_the_right_one(self):
        self.setup_accounting('notes')
        wrong, wrong_inv = self.mk_ob_inv(amount=100000)
        right, right_inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(wrong, 100000)])
        self.present(ch)
        self.assertEqual((self.bal(self._acc_uc), self.alloc_of(ch, wrong).acc_status), (100000, 'uc'))
        self.release(ch, wrong)
        wrong_inv.invalidate_recordset()
        self.assertEqual((self.bal(self._acc_uc), self.bal(self._acc_nr), wrong_inv.amount_residual), (0, 0, 100000))
        ch._add_allocation(right, 100000)
        self.flush()
        right_inv.invalidate_recordset()
        self.assertEqual((self.bal(self._acc_uc), self.alloc_of(ch, right).acc_status, right_inv.amount_residual),
                         (100000, 'uc', 0))

    def test_06_wizard_preselects_the_only_allocation(self):
        ob, _inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(ob, 100000)])
        act = ch.with_context(wiz_key='alloc_release').action_open_wizard()
        wiz = self.env['octa.cheque.action.wizard'].with_context(**act['context']).create({})
        self.assertEqual(wiz.release_allocation_id, ch.allocation_ids)
        with self.fails(UserError):
            wiz.action_confirm()
        wiz.reason = 'القسط الخطأ'
        wiz.action_confirm()
        self.flush()
        self.assertEqual((ch.allocation_ids.state, ch.unallocated_amount), ('released', 100000))


# ═══════════════════════════ تصحيح قيمة أُدخلت خطأ ══════════════════════════
@tagged('post_install', '-at_install', 'octa_cheque')
class TestAmountCorrection(UndoCase):

    def fix(self, ch, amount, reason='القيمة على الورقة غير المسجَّلة'):
        ch._do_correct_amount(amount=amount, reason=reason)
        self.flush()

    def test_01_typo_in_the_amount_of_an_approved_cheque(self):
        ch = self.mk_open(amount=100000)                         # الورقة مكتوب عليها 10,000
        with self.fails(AccessError):
            ch.with_user(self.users['accountant'])._do_correct_amount(amount=10000, reason='خطأ إدخال')
        with self.fails(UserError, 'سبب تصحيح القيمة'):
            ch._do_correct_amount(amount=10000, reason=' ')
        with self.fails(UserError, 'أكبر من صفر'):
            ch._do_correct_amount(amount=0, reason='x')
        with self.fails(UserError, 'نفسها القيمة المسجَّلة'):
            ch._do_correct_amount(amount=100000, reason='x')
        # «تصحيح بيانات الشيك» ما زال لا يشمل القيمة
        with self.fails(UserError, 'لا يشمل'):
            ch._do_correct(vals={'amount': 10000}, reason='x')
        self.fix(ch, 10000)
        self.assertEqual((ch.amount, ch.unallocated_amount, ch.state), (10000, 10000, 'open'))
        ev = ch.event_ids.filtered(lambda e: e.event_type == 'correction')
        self.assertIn('100,000', ev.note)
        self.assertIn('10,000', ev.note)
        # الأثر المحاسبي يتبع القيمة الصحيحة
        self.present(ch)
        self.collect(ch)
        self.assertEqual((self.kinds(ch), self.bank_payments(ch).amount, self.bal(self._acc_adv_c)),
                         (['adv_post'], 10000, -10000))

    def test_02_allocations_must_fit_the_right_amount(self):
        ob, inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(ob, 100000)])
        with self.fails(UserError, 'تتجاوز القيمة الصحيحة'):
            ch._do_correct_amount(amount=60000, reason='خطأ إدخال')
        self.alloc_of(ch, ob).action_release_manual(reason='تُصحَّح قيمة الشيك')
        self.fix(ch, 60000)
        ch._add_allocation(ob, 60000)
        self.present(ch)
        self.collect(ch)
        inv.invalidate_recordset()
        self.assertEqual((inv.amount_residual, ob.amount_open, self.kinds(ch)), (40000, 40000, ['collection']))
        # الزيادة لا تحتاج مساسًا بالتخصيص: الفرق يصير غير مخصص
        ob2, _inv2 = self.mk_ob_inv(amount=10000)
        up = self.mk_open(amount=10000, allocs=[(ob2, 10000)])
        self.fix(up, 11000)
        self.assertEqual((up.amount, up.unallocated_amount, ob2.coverage_active), (11000, 1000, 10000))

    def test_03_mistake_found_after_collection(self):
        """البنك أضاف 10,000 والمسجَّل 100,000: إلغاء التأكيد ← تصحيح القيمة ← التأكيد من جديد."""
        ch = self.mk_adv(amount=100000)
        self.present(ch)
        self.collect(ch)
        with self.fails(UserError, 'الإجراء غير متاح'):
            ch._do_correct_amount(amount=10000, reason='x')
        self.undo(ch, reason='القيمة المسجَّلة خطأ')
        self.fix(ch, 10000)
        self.collect(ch)
        self.assertEqual((ch.amount, self.bal(self._acc_adv_c), self.live_entries(ch).amount), (10000, -10000, 10000))

    def test_04_what_depends_on_the_amount_is_handled_first(self):
        # مظهَّر لمورد
        c_ob, _c = self.mk_ob_inv(amount=40000)
        s_ob, _s = self.mk_ob_inv(kind='in', amount=40000)
        endorsed = self.mk_open(amount=40000, allocs=[(c_ob, 40000)])
        self.endorse(endorsed, self.supplier, [(s_ob, 40000)])
        with self.fails(UserError, 'مظهَّر لمورد'):
            endorsed._do_correct_amount(amount=45000, reason='x')
        # عليه سداد بديل
        ob, _inv = self.mk_ob_inv(amount=100000)
        paid = self.mk_open(amount=100000, allocs=[(ob, 100000)], date_offset=20)
        self.alt(paid, [(self.alloc_of(paid, ob), 30000)], kind='cash', journal_id=self.journal.id)
        with self.fails(UserError, 'سداد بديل'):
            paid._do_correct_amount(amount=110000, reason='x')

    def test_05_notes_policy_needs_the_notes_reversed_first(self):
        self.setup_accounting('notes')
        ob, inv = self.mk_ob_inv(amount=100000)
        ch = self.mk_open(amount=100000, allocs=[(ob, 100000)])
        with self.fails(UserError, 'قيود قائمة'):
            ch._do_correct_amount(amount=110000, reason='x')
        self.alloc_of(ch, ob).action_release_manual(reason='تُصحَّح قيمة الشيك')
        self.fix(ch, 110000)
        ch._add_allocation(ob, 100000)
        self.flush()
        inv.invalidate_recordset()
        self.assertEqual((ch.amount, ch.unallocated_amount, self.bal(self._acc_nr), inv.amount_residual),
                         (110000, 10000, 100000, 0))

    def test_06_outgoing_and_cash_withdrawal_limits(self):
        ob, bill = self.mk_ob_inv(kind='in', amount=50000)
        ch = self.deliver_out(self.mk_out(amount=50000, allocs=[(ob, 50000)]))
        self.fix(ch, 55000, reason='المبلغ على الورقة 55,000')
        ch._do_cash_out(date=self.d(0))
        self.flush()
        bill.invalidate_recordset()
        self.assertEqual((ch.amount, bill.amount_residual, self.kinds(ch), self.bal(self._acc_adv_s)),
                         (55000, 0, ['adv_post', 'cash'], 5000))
        carrier = self.env['res.partner'].create({'name': 'حامل'})
        self.settings.write({'cash_withdrawal_max': 30000})
        cw = self.deliver_out(self.mk_out(partner=carrier, amount=20000, payment_kind='cash_withdrawal'))
        with self.fails(UserError, 'الحد الأقصى'):
            cw._do_correct_amount(amount=40000, reason='x')
        self.fix(cw, 25000)
        self.assertEqual(cw.amount, 25000)

    def test_07_wizard(self):
        ch = self.mk_open(amount=100000)
        act = ch.with_context(wiz_key='correct_amount').action_open_wizard()
        self.assertEqual(act['name'], 'تصحيح قيمة الشيك (خطأ إدخال)')
        wiz = self.env['octa.cheque.action.wizard'].with_context(**act['context']).create({})
        self.assertEqual((wiz.new_amount, wiz.current_amount), (100000, 100000))
        wiz.write({'new_amount': 10000, 'reason': 'خطأ إدخال'})
        wiz.action_confirm()
        self.flush()
        self.assertEqual(ch.amount, 10000)
