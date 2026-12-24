# -*- coding: utf-8 -*-
"""القبض / الصرف المباشر على حساب: شيك لا يقابله التزام ولا يُنتظر له التزام.

أمثلة: ضريبة، مصروف بلا فاتورة، قسط قرض، رد مبلغ لعميل، زيادة رأس مال، إيراد آخر. لا يُخصَّص ولا يبقى له رصيد
يُتابَع؛ مع الترحيل يُثبَّت عند التحصيل / الصرف على «حساب المقابل» مباشرة، وبدونه متابعة تشغيلية فقط.
"""
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .test_advance import AdvanceCase


class DirectCase(AdvanceCase):

    def setup_direct(self, mode='on_collect'):
        if not hasattr(self, '_acc_tax'):
            self._acc_tax = self._mk_account('ضرائب ورسوم (اختبار)', '510977', 'expense', reconcile=False)
            self._acc_loan = self._mk_account('قرض طويل الأجل (اختبار)', '260977', 'liability_non_current',
                                              reconcile=False)
            self._acc_income = self._mk_account('إيرادات أخرى (اختبار)', '420977', 'income_other', reconcile=False)
        self.setup_advance(mode=mode)

    def mk_direct_in(self, amount=100000.0, account=None, label='قرض من شريك', **kw):
        vals = {'payment_kind': 'direct', 'direct_label': label}
        if account is not False:
            vals['direct_account_id'] = (account or self._acc_loan).id
        vals.update(kw)
        return self.mk_cheque(amount=amount, **vals)

    def mk_direct_out(self, amount=50000.0, account=None, label='ضريبة عقارية', **kw):
        vals = {'payment_kind': 'direct', 'direct_label': label}
        if account is not False:
            vals['direct_account_id'] = (account or self._acc_tax).id
        vals.update(kw)
        return self.mk_out(amount=amount, **vals)


@tagged('post_install', '-at_install', 'octa_cheque')
class TestDirect(DirectCase):

    def setUp(self):
        super().setUp()
        self.setup_direct()

    # ── وارد ─────────────────────────────────────────────────────────
    def test_01_incoming_direct_cheque_is_booked_to_its_account_at_collection(self):
        ch = self.mk_direct_in()
        ch.action_approve_receipt()
        self.flush()
        before = self.env['account.move'].search_count([])
        self.present(ch)
        self.assertEqual(self.env['account.move'].search_count([]), before, 'الاستلام والتقديم بلا قيود')
        self.collect(ch, offset=1)
        entry = self.live_entries(ch)
        self.assertEqual(entry.mapped('kind'), ['dx_post'])
        self.assertEqual(entry.amount, 100000)
        pay = entry.payment_id
        self.assertEqual((pay.payment_type, pay.partner_id, pay.amount, pay.date),
                         ('inbound', self.cust, 100000, self.d(1)))
        self.assertEqual((pay.journal_id, pay.destination_account_id), (self.journal, self._acc_loan))
        self.assert_balanced(entry.move_id)
        self.assertEqual(self.line_on(entry.move_id, self._acc_loan).credit, 100000)
        self.assertIn('قرض من شريك', pay.memo or entry.move_id.ref or '')
        # لا رصيد يُتابَع ولا تحوّل لدفعة مقدمة
        self.assertEqual((ch.payment_kind, ch.adv_state, ch.adv_pending), ('direct', 'none', False))
        self.assertIn('accounting_posted', self.events(ch))
        # المزامنة المتكررة لا تكرر القيد
        ch._acc_sync()
        ch._acc_sync(origin='collect')
        self.flush()
        self.assertEqual(len(self.live_entries(ch)), 1)
        self.assertEqual(len(self.bank_payments(ch)), 1)

    # ── صادر ─────────────────────────────────────────────────────────
    def test_02_outgoing_direct_cheque_is_booked_at_cash_out_and_needs_an_approver(self):
        ch = self.mk_direct_out()
        with self.fails(AccessError):
            ch.with_user(self.users['accountant']).action_approve_issue()      # بلا التزام: اعتماد مالي
        ch = self.deliver_out(ch)
        self.assertFalse(ch.entry_ids, 'لا قيد قبل الصرف الفعلي')
        ch._do_cash_out(date=self.d(0))
        self.flush()
        entry = self.live_entries(ch)
        self.assertEqual(entry.mapped('kind'), ['dx_post'])
        pay = entry.payment_id
        self.assertEqual((pay.payment_type, pay.partner_id, pay.amount), ('outbound', self.supplier, 50000))
        self.assertEqual(pay.destination_account_id, self._acc_tax)
        self.assertEqual(self.line_on(entry.move_id, self._acc_tax).debit, 50000)
        self.assert_balanced(entry.move_id)
        self.assertEqual((ch.state, ch.payment_kind, ch.adv_state), ('cashed', 'direct', 'none'))
        self.assertNotIn('دفعة مقدمة', ch.event_ids.filtered(lambda e: e.event_type == 'issue_cashed').reason or '')

    # ── الضوابط ──────────────────────────────────────────────────────
    def test_03_rules_of_the_kind(self):
        with self.fails(ValidationError, 'الضمان'):
            self.mk_direct_in(purpose='guarantee', guarantee_note='ضمان')
        no_label = self.mk_direct_in(label=False)
        with self.fails(UserError, 'بيان القبض'):
            no_label.action_approve_receipt()
        no_account = self.mk_direct_in(account=False)
        with self.fails(UserError, 'حساب المقابل'):
            no_account.action_approve_receipt()
        ob = self.mk_ob(amount=1000)
        with self.fails(ValidationError, 'لا يُخصَّص'):
            self.mk_direct_in(amount=1000, allocs=[(ob, 1000)])
        ch = self.mk_direct_in()
        ch.action_approve_receipt()
        with self.fails(UserError, 'لا يُخصَّص'):
            ch._add_allocation(ob, 1000)
        with self.fails(UserError, 'لا يُخصَّص'):
            self.env['octa.cheque.action.wizard'].create({
                'cheque_id': ch.id, 'action_key': 'allocate', 'obligation_id': ob.id, 'amount': 1000,
            }).action_confirm()
        with self.fails(UserError, 'السداد البديل لا ينطبق'):
            ch.action_new_alt_settlement()
        s_ob = self.mk_ob(amount=100000, direction='payable')
        with self.fails(UserError, 'سداد التزامات'):
            self.endorse(ch, self.supplier, [(s_ob, 100000)])
        # بعد التحصيل لا يتحول لشيء آخر ولا يُخصَّص
        self.present(ch)
        self.collect(ch)
        with self.fails(UserError, 'لا يُخصَّص'):
            ch._add_allocation(ob, 1000)
        with self.fails(UserError):
            ch._do_set_kind(kind='advance', reason='x')

    def test_04_account_missing_at_posting_time_defers_and_is_fixed_by_the_accountant(self):
        """اعتُمد الشيك والترحيل غير مفعّل (فلا يلزم الحساب) ثم فُعِّل الترحيل قبل التحصيل: يُعلَّق الأثر ولا تُمنع الواقعة."""
        self.setup_direct(mode='register')
        ch = self.mk_direct_in(account=False)
        ch.action_approve_receipt()
        self.settings.post_existing_live_cheques = True      # إقرار: الشيكات القائمة تُرحَّل بما ينقصها
        self.setup_direct()
        self.present(ch)
        self.collect(ch)
        self.assertEqual((ch.state, ch.adv_pending), ('collected', True))
        self.assertIn('حساب المقابل', ch.adv_note)
        self.assertFalse(ch.entry_ids)
        self.assertEqual(self.Cheque.search_count([('id', '=', ch.id), ('acc_pending_count', '>', 0)]), 1)
        with self.fails(AccessError):
            ch.with_user(self.users['custodian'])._do_set_direct_account(account=self._acc_loan)
        ch.with_user(self.users['accountant'])._do_set_direct_account(account=self._acc_loan, reason='حساب القرض')
        self.flush()
        self.assertFalse(ch.adv_pending)
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['dx_post'])
        self.assertEqual(self.live_entries(ch).payment_id.destination_account_id, self._acc_loan)
        with self.fails(UserError, 'رُحِّل بالفعل'):
            ch._do_set_direct_account(account=self._acc_income)

    def test_05_account_is_corrected_before_posting_through_the_wizard(self):
        ch = self.mk_direct_in()
        ch.action_approve_receipt()
        with self.fails(UserError, 'بعد اعتماد'):
            ch.direct_account_id = self._acc_income                       # حقل هوية: لا يُعدَّل مباشرة بعد الاعتماد
        wiz = self.env['octa.cheque.action.wizard'].with_context(
            default_cheque_id=ch.id, default_action_key='direct_account').create({})
        self.assertEqual(wiz.direct_account_id, self._acc_loan)
        wiz.direct_account_id = self._acc_income
        wiz.action_confirm()
        self.assertEqual(ch.direct_account_id, self._acc_income)
        self.assertIn('correction', self.events(ch))
        self.present(ch)
        self.collect(ch)
        self.assertEqual(self.live_entries(ch).payment_id.destination_account_id, self._acc_income)
        plain = self.mk_open()
        with self.fails(UserError, 'مباشر'):
            plain._do_set_direct_account(account=self._acc_income)

    def test_06_locked_period_defers_then_retry_with_a_date(self):
        ch = self.mk_direct_in()
        ch.action_approve_receipt()
        self.present(ch, offset=-3)
        self.company.fiscalyear_lock_date = self.d(0)
        self.collect(ch, offset=-3)
        self.assertEqual((ch.state, ch.adv_pending), ('collected', True))
        self.assertIn('مقفلة', ch.adv_note)
        ch._do_acc_retry(acc_date=self.d(1))
        self.flush()
        self.assertFalse(ch.adv_pending)
        self.assertEqual(self.live_entries(ch).move_id.date, self.d(1))

    def test_07_rejected_or_returned_direct_cheque_posts_nothing(self):
        ch = self.mk_direct_in()
        ch.action_approve_receipt()
        self.present(ch)
        self.reject(ch)
        self.assertFalse(ch.entry_ids)
        self.back_from_bank(ch)
        ch._do_return_customer(date=self.d(0), receiver='الطرف', reason='يُسدَّد بتحويل')
        self.flush()
        self.assertEqual(ch.state, 'returned')
        self.assertFalse(ch.entry_ids)
        out = self.deliver_out(self.mk_direct_out())
        out._do_supplier_return(date=self.d(0), reason='أُلغي السداد')
        self.flush()
        self.assertEqual(out.state, 'returned')
        self.assertFalse(out.entry_ids)

    def test_08_replacement_keeps_the_kind_the_label_and_the_account(self):
        ch = self.mk_direct_in(amount=60000)
        ch.action_approve_receipt()
        rep = self.mk_repl(ch, [{'amount': 60000, 'date_offset': -1}])
        self.assertEqual(rep.difference, 0, 'قيمة الشيك المباشر تنتقل للبديل كما هي')
        rep.action_confirm()
        self.flush()
        new = rep.result_new_ids
        self.assertEqual(ch.state, 'replaced')
        self.assertEqual((new.payment_kind, new.direct_label, new.direct_account_id),
                         ('direct', 'قرض من شريك', self._acc_loan))
        self.present(new)
        self.collect(new)
        self.assertEqual(self.live_entries(new).mapped('kind'), ['dx_post'])
        self.assertFalse(ch.entry_ids)
        plain = self.mk_open(amount=60000)
        direct = self.mk_direct_in(amount=60000)
        direct.action_approve_receipt()
        with self.fails(UserError, 'أنواع مختلفة'):
            self.mk_repl(direct | plain, [{'amount': 120000}]).action_confirm()

    def test_09_kind_is_corrected_to_and_from_direct_while_the_cheque_is_open(self):
        ch = self.mk_open(amount=30000)
        with self.fails(AccessError):
            ch.with_user(self.users['accountant'])._do_set_kind(kind='direct', reason='إيراد آخر')
        with self.fails(UserError, 'حساب المقابل'):
            ch._do_set_kind(kind='direct', reason='إيراد آخر')            # الترحيل مفعّل: الحساب إلزامي
        self.assertEqual(ch.payment_kind, 'obligation')
        ch._do_set_kind(kind='direct', reason='إيراد بيع خردة', account=self._acc_income)
        self.assertEqual((ch.payment_kind, ch.direct_label, ch.direct_account_id),
                         ('direct', 'إيراد بيع خردة', self._acc_income))
        # العودة تمحو الحساب، والشيك المخصَّص لا يتحول لمباشر
        ch._do_set_kind(kind='advance', reason='بل دفعة مقدمة')
        self.assertEqual((ch.payment_kind, ch.direct_account_id.id), ('advance', False))
        ob = self.mk_ob(amount=5000)
        covered = self.mk_open(amount=5000, allocs=[(ob, 5000)])
        with self.fails(UserError, 'لا يُخصَّص'):
            covered._do_set_kind(kind='direct', reason='x', account=self._acc_income)
        self.assertEqual(covered.payment_kind, 'obligation')
        # من المعالج (وارد): النوع والحساب معًا
        other = self.mk_open(amount=7000)
        wiz = self.env['octa.cheque.action.wizard'].with_context(
            default_cheque_id=other.id, default_action_key='set_kind').create({})
        wiz.write({'new_payment_kind': 'direct', 'direct_account_id': self._acc_income.id, 'reason': 'إيراد إيجار'})
        wiz.action_confirm()
        self.assertEqual((other.payment_kind, other.direct_account_id), ('direct', self._acc_income))

    def test_10_previously_recorded_direct_cheque_gets_no_entry(self):
        ch = self.mk_direct_in()
        ch._do_approve_opening(custody='company', open_date=self.d(-1), location=self.loc, acc_previous=True,
                               note='كشف أرصدة افتتاحية')
        self.flush()
        self.present(ch)
        self.collect(ch)
        self.assertFalse(ch.entry_ids)
        self.assertFalse(ch.adv_pending)

    def test_11_refund_to_a_customer_clears_his_advance_account(self):
        """رد دفعة مقدمة لعميل بشيك صادر: «صرف مباشر» على حساب الدفعات المقدمة من العملاء، ثم يُقفل رصيد الشيك الأصلي
        بعد تسوية السطرين في المحاسبة."""
        adv = self.collected_adv(amount=40000)
        self.assertEqual(adv.adv_state, 'open')
        refund = self.mk_direct_out(amount=40000, partner=self.cust, account=self._acc_adv_c, label='رد حجز العميل')
        refund = self.deliver_out(refund)
        refund._do_cash_out(date=self.d(0))
        self.flush()
        debit = self.line_on(self.live_entries(refund).move_id, self._acc_adv_c)
        self.assertEqual((debit.debit, debit.partner_id), (40000, self.cust))
        with self.fails(UserError, 'ما زال مفتوحًا'):
            adv._do_adv_close(reason='رُدّ بشيك')                         # لم يُسوَّ السطران بعد
        credit = adv._acc_dest_line(self.live_entries(adv, 'adv_post'))
        (credit | debit).reconcile()
        adv._do_adv_close(reason='رُدَّت الدفعة بالشيك %s' % refund.name)
        self.assertEqual((adv.adv_state, refund.adv_state), ('closed', 'none'))
        lines = self.env['account.move.line'].search([
            ('account_id', '=', self._acc_adv_c.id), ('partner_id', '=', self.cust.id), ('parent_state', '=', 'posted')])
        self.assertEqual(sum(lines.mapped('balance')), 0)


@tagged('post_install', '-at_install', 'octa_cheque')
class TestDirectPolicies(DirectCase):

    def test_01_register_mode_is_operational_only(self):
        self.setup_direct(mode='register')
        no_label = self.mk_direct_in(label=False, account=False)
        with self.fails(UserError, 'بيان القبض'):
            no_label.action_approve_receipt()
        ch = self.mk_direct_in(account=False)                              # بلا حساب: لا يلزم في «سجل فقط»
        ch.action_approve_receipt()
        self.present(ch)
        self.collect(ch)
        self.assertEqual((ch.state, ch.payment_kind, ch.adv_state, ch.adv_pending),
                         ('collected', 'direct', 'none', False))
        self.assertFalse(ch.entry_ids)
        out = self.deliver_out(self.mk_direct_out(account=False))
        out._do_cash_out(date=self.d(0))
        self.flush()
        self.assertEqual((out.state, out.payment_kind, out.adv_state), ('cashed', 'direct', 'none'))
        self.assertFalse(out.entry_ids)
        # لا يظهر ضمن الدفعات المقدمة المفتوحة ولا الترحيلات المعلّقة
        self.assertFalse(self.Cheque.search([('id', 'in', (ch | out).ids), ('adv_state', '!=', 'none')]))
        self.assertFalse(self.Cheque.search([('id', 'in', (ch | out).ids), ('acc_pending_count', '>', 0)]))

    def test_02_notes_policy_refuses_the_kind(self):
        self.setup_direct(mode='register')
        self.setup_accounting('notes')
        ch = self.mk_direct_in()
        with self.fails(UserError, 'غير مدعوم'):
            ch.action_approve_receipt()

    def test_03_no_retroactive_entry_after_posting_is_enabled(self):
        self.setup_direct(mode='register')
        ch = self.mk_direct_in()
        ch.action_approve_receipt()
        self.present(ch)
        self.collect(ch)
        self.setup_direct()
        ch._acc_sync()
        self.flush()
        self.assertFalse(ch.entry_ids)
        self.assertFalse(ch.adv_pending)
