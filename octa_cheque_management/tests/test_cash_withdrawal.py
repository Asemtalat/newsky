# -*- coding: utf-8 -*-
"""السحب النقدي لتغذية الخزنة: شيك صادر باسم حامل (موظف) يصرفه من البنك ويورّد النقدية للخزنة.

الأثر: عند الصرف البنك ← نقدية بالطريق (على الحامل)، وعند التوريد نقدية بالطريق ← الخزنة (والعجز إن وُجد).
"""
from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import ChequeCase


class CashCase(ChequeCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.carrier = cls.env['res.partner'].create({'name': 'موظف حامل', 'company_id': False})
        cls.carrier2 = cls.env['res.partner'].create({'name': 'موظف غير مصرّح', 'company_id': False})
        cls.cash_journal = cls.company_data['default_journal_cash']

    def setup_cash(self, mode='on_collect', transit=True, difference=True, **extra):
        if not hasattr(self, '_acc_transit'):
            self._acc_transit = self._mk_account('نقدية بالطريق', '110960')
            self._acc_diff = self._mk_account('عجز سحب نقدي', '510960', 'expense', reconcile=False)
        vals = {
            'cash_transit_account_id': self._acc_transit.id if transit else False,
            'cash_difference_account_id': self._acc_diff.id if difference else False,
            'cash_default_journal_id': self.cash_journal.id,
            'cash_carrier_ids': [Command.set(self.carrier.ids)],
        }
        vals.update(extra)
        if mode == 'register':
            self.settings.write(vals)
        else:
            self.setup_accounting(mode, **vals)

    def mk_cash(self, amount=100000.0, partner=None, **kw):
        return self.mk_out(partner=partner or self.carrier, amount=amount, payment_kind='cash_withdrawal', **kw)

    def cashed(self, amount=100000.0, offset=0, **kw):
        ch = self.deliver_out(self.mk_cash(amount=amount, **kw), offset=offset)
        ch._do_cash_out(date=self.d(offset))
        self.flush()
        return ch

    def receive(self, ch, offset=0, **kw):
        ch._do_cash_receive(date=self.d(offset), **kw)
        self.flush()

    def line_on(self, move, account):
        return move.line_ids.filtered(lambda l: l.account_id == account)

    def transit_balance(self, account=None):
        lines = self.env['account.move.line'].search([
            ('account_id', '=', (account or self._acc_transit).id), ('partner_id', '=', self.carrier.id),
            ('parent_state', '=', 'posted')])
        return sum(lines.mapped('balance'))


@tagged('post_install', '-at_install', 'octa_cheque')
class TestCashWithdrawal(CashCase):

    def setUp(self):
        super().setUp()
        self.setup_cash()

    def test_01_full_cycle_bank_to_transit_to_cash_box(self):
        ch = self.deliver_out(self.mk_cash())
        self.assertEqual(ch.cash_state, 'none')
        self.assertIn('لدى الحامل', ch.place_text)
        self.assertFalse(ch.entry_ids, 'لا قيد قبل الصرف الفعلي من البنك')
        ch._do_cash_out(date=self.d(0))
        self.flush()
        self.assertEqual((ch.state, ch.cash_state), ('cashed', 'pending'))
        post = self.live_entries(ch)
        self.assertEqual(post.mapped('kind'), ['cw_post'])
        pay = post.payment_id
        self.assertEqual((pay.payment_type, pay.partner_id, pay.amount, pay.journal_id),
                         ('outbound', self.carrier, 100000, self.journal))
        self.assertEqual(pay.destination_account_id, self._acc_transit)
        self.assert_balanced(pay.move_id)
        transit = self.line_on(pay.move_id, self._acc_transit)
        self.assertEqual((transit.debit, transit.partner_id), (100000, self.carrier))
        self.assertEqual(self.transit_balance(), 100000, 'النقدية خرجت من البنك وما زالت مع الحامل')
        self.assertEqual(self.Cheque.search_count([('id', '=', ch.id), ('cash_state', '=', 'pending')]), 1)
        # التوريد للخزنة
        self.receive(ch, offset=0)
        self.assertEqual((ch.cash_state, ch.cash_received_amount, ch.cash_shortage), ('received', 100000, 0))
        self.assertEqual((ch.cash_journal_id, ch.cash_receiver_id), (self.cash_journal, self.env.user))
        self.assertEqual(sorted(self.live_entries(ch).mapped('kind')), ['cw_post', 'cw_receive'])
        move = self.live_entries(ch, 'cw_receive').move_id
        self.assert_balanced(move)
        self.assertEqual(move.journal_id, self.cash_journal)
        cash = self.line_on(move, self.cash_journal.default_account_id)
        self.assertEqual((cash.debit, cash.credit), (100000, 0))
        self.assertEqual(self.line_on(move, self._acc_transit).credit, 100000)
        self.assertTrue(transit.reconciled, 'النقدية بالطريق أُقفلت على الحامل')
        self.assertEqual(self.transit_balance(), 0)
        self.assertFalse(ch.adv_pending)
        self.assertIn('cash_received', self.events(ch))
        # لا تكرار
        ch._acc_sync()
        ch._acc_sync(origin='cash')
        ch._acc_sync(origin='cash_receive')
        self.assertEqual(len(ch.entry_ids), 2)
        with self.fails(UserError, 'من قبل'):
            ch._do_cash_receive(date=self.d(0))

    def test_02_shortage_is_booked_on_the_carrier(self):
        ch = self.cashed()
        with self.fails(UserError, 'سبب العجز'):
            ch._do_cash_receive(date=self.d(0), amount=95000)
        with self.fails(UserError, 'بين صفر وقيمة الشيك'):
            ch._do_cash_receive(date=self.d(0), amount=100001)
        self.receive(ch, amount=95000, note='فقد 5000 في الطريق — تُخصم من راتبه')
        self.assertEqual((ch.cash_state, ch.cash_received_amount, ch.cash_shortage), ('short', 95000, 5000))
        move = self.live_entries(ch, 'cw_receive').move_id
        self.assert_balanced(move)
        self.assertEqual(self.line_on(move, self.cash_journal.default_account_id).debit, 95000)
        diff = self.line_on(move, self._acc_diff)
        self.assertEqual((diff.debit, diff.partner_id), (5000, self.carrier))
        self.assertEqual(self.line_on(move, self._acc_transit).credit, 100000)
        self.assertEqual(self.transit_balance(), 0)
        self.assertIn('cash_shortage', self.events(ch))

    def test_03_shortage_without_a_difference_account_is_deferred(self):
        self.settings.cash_difference_account_id = False
        ch = self.cashed()
        self.receive(ch, amount=90000, note='عجز')
        self.assertEqual(ch.cash_state, 'short', 'الواقعة تُسجَّل')
        self.assertTrue(ch.adv_pending)
        self.assertIn('عجز', ch.adv_note)
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['cw_post'])
        self.assertEqual(ch.acc_pending_count, 1)
        self.settings.cash_difference_account_id = self._acc_diff
        ch._do_acc_retry()
        self.flush()
        self.assertFalse(ch.adv_pending)
        self.assertEqual(sorted(self.live_entries(ch).mapped('kind')), ['cw_post', 'cw_receive'])
        self.assertEqual(self.transit_balance(), 0)

    def test_04_nothing_delivered_is_all_shortage(self):
        ch = self.cashed()
        self.receive(ch, amount=0.0, note='لم يورّد شيئًا — تحقيق')
        self.assertEqual((ch.cash_state, ch.cash_shortage), ('short', 100000))
        self.assertFalse(ch.cash_journal_id)
        move = self.live_entries(ch, 'cw_receive').move_id
        self.assertEqual(move.journal_id, self.settings.journal_id)
        self.assertEqual(self.line_on(move, self._acc_diff).debit, 100000)
        self.assertEqual(self.transit_balance(), 0)

    def test_05_controls_at_approval(self):
        # حامل غير مصرَّح له
        ch = self.mk_cash(partner=self.carrier2)
        with self.fails(UserError, 'المصرَّح لهم'):
            ch.action_approve_issue()
        # سقف الشيك الواحد
        self.settings.cash_withdrawal_max = 150000
        big = self.mk_cash(amount=150001)
        with self.fails(UserError, 'الحد الأقصى'):
            big.action_approve_issue()
        # بلا حد اعتماد للمحاسب: كل سحب يحتاج معتمدًا ماليًا
        ch = self.mk_cash(amount=20000)
        with self.fails(AccessError):
            ch.with_user(self.users['accountant']).action_approve_issue()
        # حتى حد الاعتماد يعتمده المحاسب، وما فوقه للمعتمد
        self.settings.cash_withdrawal_auto_limit = 20000
        ch.with_user(self.users['accountant']).action_approve_issue()
        self.assertEqual(ch.state, 'open')
        above = self.mk_cash(amount=20001)
        with self.fails(AccessError):
            above.with_user(self.users['accountant']).action_approve_issue()
        above.with_user(self.users['approver']).action_approve_issue()
        self.assertEqual(above.state, 'open')

    def test_06_kind_rules(self):
        self._book = self.mk_book()       # خارج أي savepoint يتراجع
        ob = self.mk_ob(direction='payable', amount=1000, partner=self.carrier)
        with self.fails(ValidationError, 'لا يُخصَّص'):
            self.mk_cash(amount=1000, allocs=[(ob, 1000)])
        with self.fails(ValidationError, 'صادر'):
            self.mk_cheque(payment_kind='cash_withdrawal')
        ch = self.deliver_out(self.mk_cash())
        with self.fails(UserError, 'لا يُخصَّص'):
            ch._add_allocation(ob, 1000)
        with self.fails(UserError, 'السحب النقدي'):
            self.mk_repl(ch, [{'amount': 100000}], partner=self.carrier, direction='out').action_confirm()
        # النوع يُصحَّح والشيك قائم بقرار معتمد وسبب، ويعود بضوابط السحب نفسها
        with self.fails(AccessError):
            ch.with_user(self.users['accountant'])._do_set_kind(kind='advance', reason='x')
        ch._do_set_kind(kind='advance', reason='سُجّل سحبًا بالخطأ')
        self.assertEqual(ch.payment_kind, 'advance')
        ch._do_set_kind(kind='cash_withdrawal', reason='بل سحب نقدي')
        self.assertEqual(ch.payment_kind, 'cash_withdrawal')

    def test_07_receive_guards_and_roles(self):
        ch = self.deliver_out(self.mk_cash())
        with self.fails(UserError, 'غير متاح'):
            ch._do_cash_receive(date=self.d(0))          # لم يُصرف من البنك بعد
        ch._do_cash_out(date=self.d(0))
        self.flush()
        with self.fails(UserError, 'لا يسبق'):
            ch._do_cash_receive(date=self.d(-1))
        with self.fails(UserError, 'المستقبل'):
            ch._do_cash_receive(date=self.d(1))
        with self.fails(UserError, 'ليس دفتر خزنة'):
            ch._do_cash_receive(date=self.d(0), journal=self.journal)
        with self.fails(AccessError):
            ch.with_user(self.users['reader'])._do_cash_receive(date=self.d(0))
        # أمين العهدة / الخزنة يسجّل الاستلام
        ch.with_user(self.users['custodian'])._do_cash_receive(date=self.d(0))
        self.flush()
        self.assertEqual((ch.cash_state, ch.cash_receiver_id), ('received', self.users['custodian']))
        plain = self.deliver_out(self.mk_out(payment_kind='advance'))
        plain._do_cash_out(date=self.d(0))
        with self.fails(UserError, 'السحب النقدي فقط'):
            plain._do_cash_receive(date=self.d(0))

    def test_08_wizard_flow(self):
        ch = self.cashed()
        wiz = self.env['octa.cheque.action.wizard'].with_user(self.users['custodian']).with_context(
            default_cheque_id=ch.id, default_action_key='cash_receive').create({})
        self.assertEqual((wiz.cash_journal_id, wiz.received_amount), (self.cash_journal, 100000))
        wiz.received_amount = 99000
        wiz.reason = 'عجز ألف'
        wiz.action_confirm()
        self.flush()
        self.assertEqual((ch.cash_state, ch.cash_shortage), ('short', 1000))

    def test_09_overdue_cash_is_flagged(self):
        self.settings.cash_transit_alert_days = 2
        ch = self.cashed(offset=-5)
        fresh = self.cashed(offset=-1)
        self.assertTrue(ch.cash_overdue)
        self.assertFalse(fresh.cash_overdue)
        found = self.Cheque.search([('cash_overdue', '=', True)])
        self.assertIn(ch, found)
        self.assertNotIn(fresh, found)
        self.receive(ch, offset=0)
        ch.invalidate_recordset(['cash_overdue'])
        self.assertFalse(ch.cash_overdue)
        card = next(c for c in self.Cheque.get_dashboard_data({})['cards'] if c['key'] == 'cash_transit')
        self.assertEqual(card['count'], 1)

    def test_10_locked_period_defers_the_bank_side(self):
        ch = self.deliver_out(self.mk_cash())
        self.company.fiscalyear_lock_date = self.d(0)
        ch._do_cash_out(date=self.d(0))
        self.flush()
        self.assertEqual((ch.state, ch.cash_state), ('cashed', 'pending'))
        self.assertTrue(ch.adv_pending)
        self.assertIn('مقفلة', ch.adv_note)
        self.assertFalse(ch.entry_ids)
        # التوريد والترحيل ما زال معلّقًا: يُسجَّل تشغيليًا ويبقى معلّقًا
        self.receive(ch)
        self.assertEqual(ch.cash_state, 'received')
        self.assertTrue(ch.adv_pending)
        ch._do_acc_retry(acc_date=self.d(1))
        self.flush()
        self.assertFalse(ch.adv_pending)
        self.assertEqual(sorted(self.live_entries(ch).mapped('kind')), ['cw_post', 'cw_receive'])
        self.assertEqual(self.live_entries(ch, 'cw_post').payment_id.date, self.d(1))
        self.assertEqual(self.transit_balance(), 0)

    def test_11_company_transfer_account_is_the_default_transit(self):
        self.settings.cash_transit_account_id = False
        transfer = self.company.transfer_account_id
        self.assertTrue(transfer)
        self.assertIn('حساب التحويلات الداخلية', self.settings.config_status)
        ch = self.cashed()
        self.assertEqual(self.live_entries(ch, 'cw_post').payment_id.destination_account_id, transfer)
        self.receive(ch)
        self.assertEqual(self.transit_balance(transfer), 0)

    def test_12_segregation_of_duties(self):
        """مع فصل المهام: الحامل لا يعتمد شيك سحبه ولا يسجّل استلام الخزنة لنقديته بنفسه."""
        keeper = self.users['custodian']
        self.settings.cash_carrier_ids = [Command.link(self.env.user.partner_id.id), Command.link(keeper.partner_id.id)]
        own = self.cashed(partner=keeper.partner_id)       # سحب باسم أمين الخزنة نفسه
        mine = self.mk_cash(partner=self.env.user.partner_id)
        self.settings.segregation_of_duties = True
        with self.fails(UserError, 'لا يعتمد الحامل'):
            mine.action_approve_issue()
        with self.fails(UserError, 'لا يسجّل الحامل'):
            own.with_user(keeper)._do_cash_receive(date=self.d(0))
        own.with_user(self.users['accountant'])._do_cash_receive(date=self.d(0))
        self.flush()
        self.assertEqual(own.cash_state, 'received')

    def test_13_carrier_wording_and_no_alternate_settlement(self):
        """شيك السحب يُسلَّم لحامله لا لمورد، ولا يقبل سدادًا بديلًا (لا التزام عليه)."""
        ch = self.mk_cash()
        ch.action_approve_issue()
        deliver = ch.with_context(wiz_key='deliver_out').action_open_wizard()
        self.assertEqual(deliver['name'], 'تسليم الشيك للحامل')
        with self.fails(UserError, 'لا ينطبق على شيك سحب نقدي'):
            ch.action_new_alt_settlement()
        ch._do_write_out()
        ch._do_sign_out(signatory='المفوض')
        ch._do_deliver_out(date=self.d(0), receiver='الحامل')
        self.flush()
        back = ch.with_context(wiz_key='supplier_return').action_open_wizard()
        self.assertEqual(back['name'], 'رد الحامل للشيك')
        # الشيك العادي يحتفظ بالتسمية المعتادة
        normal = self.mk_out()
        normal.action_approve_issue()
        self.assertEqual(normal.with_context(wiz_key='deliver_out').action_open_wizard()['name'], 'تسليم للمورد')
        # الحامل يرد الشيك قبل صرفه: يعود للشركة وتُلغى الورقة ولا أثر محاسبي
        ch._do_supplier_return(date=self.d(0), reason='لم يُصرف')
        self.flush()
        self.assertEqual((ch.state, ch.cash_state), ('returned', 'none'))
        self.assertFalse(self.live_entries(ch))

    def test_14_wrong_receipt_is_undone_then_recorded_again(self):
        """توريد سُجّل بمبلغ خطأ: يُلغى بقيد عكسي وتعود النقدية «بالطريق» ثم يُسجَّل التوريد الصحيح. قيد البنك لا يُمسّ."""
        ch = self.cashed()
        self.receive(ch, amount=90000.0, note='خطأ إدخال')            # المفروض 100,000 كاملة
        self.assertEqual((ch.cash_state, ch.cash_shortage), ('short', 10000))
        first = self.live_entries(ch, 'cw_receive')
        self.assertEqual(self.transit_balance(), 0)
        short_line = self.line_on(first.move_id, self._acc_diff)
        self.assertEqual(short_line.debit, 10000)
        # الصلاحية والسبب
        with self.fails(AccessError):
            ch.with_user(self.users['accountant'])._do_cash_receive_undo(reason='تصحيح')
        with self.fails(UserError, 'اكتب سبب إلغاء التوريد'):
            ch._do_cash_receive_undo(reason=' ')
        bank_before = self.live_entries(ch, 'cw_post')
        ch._do_cash_receive_undo(reason='المبلغ المسجَّل خطأ: استُلمت القيمة كاملة')
        self.flush()
        self.assertEqual((ch.cash_state, ch.cash_received_amount, ch.cash_shortage), ('pending', 0, 0))
        self.assertFalse(ch.cash_journal_id or ch.cash_receiver_id or ch.cash_received_date)
        self.assertFalse(self.live_entries(ch, 'cw_receive'), 'قيد التوريد الخطأ معكوس')
        self.assertTrue(first.reversed)
        undo = self.live_entries(ch, 'cw_unreceive')
        self.assertEqual((len(undo), undo.reverses_entry_id), (1, first))
        self.assert_balanced(undo.move_id)
        self.assertEqual(self.transit_balance(), 100000, 'النقدية عادت «بالطريق» على الحامل')
        diff_lines = self.env['account.move.line'].search([
            ('account_id', '=', self._acc_diff.id), ('parent_state', '=', 'posted')])
        self.assertEqual(sum(diff_lines.mapped('balance')), 0, 'العجز الخطأ انعكس')
        self.assertEqual(self.live_entries(ch, 'cw_post'), bank_before, 'قيد الصرف من البنك لم يُمسّ')
        self.assertEqual(len(self.env['account.payment'].search([('octa_cheque_id', '=', ch.id)])), 1)
        self.assertIn('cash_receive_reversed', self.events(ch))
        self.assertEqual(self.Cheque.search_count([('id', '=', ch.id), ('cash_state', '=', 'pending')]), 1)
        # التوريد الصحيح
        self.receive(ch)
        self.assertEqual((ch.cash_state, ch.cash_received_amount, ch.cash_shortage), ('received', 100000, 0))
        second = self.live_entries(ch, 'cw_receive')
        self.assertEqual(len(second), 1)
        self.assertNotEqual(second, first)
        self.assertEqual(self.transit_balance(), 0)
        cash_lines = self.env['account.move.line'].search([
            ('account_id', '=', self.cash_journal.default_account_id.id), ('parent_state', '=', 'posted'),
            ('move_id', 'in', (first.move_id | undo.move_id | second.move_id).ids)])
        self.assertEqual(sum(cash_lines.mapped('balance')), 100000, 'الخزنة استلمت القيمة مرة واحدة')
        # إلغاء ثانٍ ثم توريد ثالث: المفاتيح لا تتصادم
        ch._do_cash_receive_undo(reason='تجربة ثانية')
        self.receive(ch, amount=99000.0, note='عجز فعلي')
        self.assertEqual((ch.cash_state, ch.cash_shortage), ('short', 1000))
        keys = ch.entry_ids.mapped('idem_key')
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(self.transit_balance(), 0)

    def test_15_undo_guards(self):
        ch = self.cashed()
        with self.fails(UserError, 'لا يوجد توريد مسجَّل'):
            ch._do_cash_receive_undo(reason='لا شيء')
        normal = self.deliver_out(self.mk_out())
        normal._do_cash_out(date=self.d(0))
        with self.fails(UserError, 'السحب النقدي فقط'):
            normal._do_cash_receive_undo(reason='ليس سحبًا')
        # من المعالج: المفتاح معروف والسبب إلزامي
        self.receive(ch)
        wiz = self.env['octa.cheque.action.wizard'].with_context(
            default_cheque_id=ch.id, default_action_key='cash_receive_undo').create({})
        with self.fails(UserError):
            wiz.action_confirm()
        wiz.reason = 'خزنة خطأ'
        wiz.action_confirm()
        self.flush()
        self.assertEqual(ch.cash_state, 'pending')

    def test_16_undo_of_a_deferred_receipt_clears_the_pending_flag(self):
        """توريد بعجز وحساب العجز غير محدد: القيد معلّق. إلغاء التوريد يزيل المعلّق لأنه لم يعد هناك ما يُرحَّل."""
        self.settings.cash_difference_account_id = False
        ch = self.cashed()
        self.receive(ch, amount=95000.0, note='عجز')
        self.assertTrue(ch.adv_pending)
        self.assertFalse(self.live_entries(ch, 'cw_receive'))
        ch._do_cash_receive_undo(reason='يُعاد التسجيل بعد تحديد الحساب')
        self.flush()
        self.assertEqual((ch.cash_state, ch.adv_pending), ('pending', False))
        self.assertFalse(self.live_entries(ch, 'cw_unreceive'), 'لا قيد عكسي لتوريد لم يُرحَّل أصلًا')
        self.assertEqual(self.transit_balance(), 100000)

    def test_17_open_outgoing_cheque_is_reclassified_as_a_cash_withdrawal(self):
        """شيك سحب سُجّل قبل وجود «نوع الشيك» كشيك عادي باسم الموظف: يُصحَّح نوعه وهو قائم ثم يكمل دورة السحب."""
        ch = self.mk_out(partner=self.carrier, amount=20000)
        ch.action_approve_issue()
        with self.fails(AccessError):
            ch.with_user(self.users['accountant'])._do_set_kind(kind='cash_withdrawal', reason='x')
        ch._do_set_kind(kind='cash_withdrawal', reason='سحب نقدي سُجّل كشيك عادي')
        self.assertEqual(ch.payment_kind, 'cash_withdrawal')
        ch._do_write_out()
        ch._do_sign_out(signatory='المفوض')
        ch._do_deliver_out(date=self.d(0), receiver='الحامل')
        ch._do_cash_out(date=self.d(0))
        self.flush()
        self.assertEqual((ch.state, ch.cash_state, ch.payment_kind), ('cashed', 'pending', 'cash_withdrawal'))
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['cw_post'])
        # حامل غير مصرَّح له، وشيك عليه تخصيص، وشيك وارد: كلها تُرفض
        other = self.mk_out(partner=self.carrier2, amount=1000)
        other.action_approve_issue()
        with self.fails(UserError, 'المصرَّح'):
            other._do_set_kind(kind='cash_withdrawal', reason='x')
        ob = self.mk_ob(amount=3000, direction='payable', partner=self.carrier)
        covered = self.mk_out(partner=self.carrier, amount=3000, allocs=[(ob, 3000)])
        covered.action_approve_issue()
        with self.fails(UserError, 'لا يُخصَّص'):
            covered._do_set_kind(kind='cash_withdrawal', reason='x')
        incoming = self.mk_open(amount=1000)
        with self.fails(UserError, 'صادر فقط'):
            incoming._do_set_kind(kind='cash_withdrawal', reason='x')
        # الرجوع عن النوع قبل الصرف
        back = self.mk_cash(amount=4000)
        back.action_approve_issue()
        back._do_set_kind(kind='obligation', reason='ليس سحبًا نقديًا')
        self.assertEqual(back.payment_kind, 'obligation')
        with self.fails(UserError):
            ch._do_set_kind(kind='obligation', reason='بعد الصرف')

    def test_18_a_cash_withdrawal_is_never_turned_into_an_advance_automatically(self):
        ch = self.cashed()
        self.assertEqual((ch.payment_kind, ch.adv_state), ('cash_withdrawal', 'none'))
        self.assertNotIn('دفعة مقدمة', ch.event_ids.filtered(lambda e: e.event_type == 'issue_cashed').reason or '')


@tagged('post_install', '-at_install', 'octa_cheque')
class TestCashWithdrawalPolicies(CashCase):

    def test_04_register_mode_undo_is_operational(self):
        self.setup_cash(mode='register')
        ch = self.cashed()
        self.receive(ch, amount=80000.0, note='خطأ')
        ch._do_cash_receive_undo(reason='تصحيح المبلغ')
        self.flush()
        self.assertEqual((ch.cash_state, ch.cash_shortage), ('pending', 0))
        self.assertFalse(ch.entry_ids)
        self.receive(ch)
        self.assertEqual(ch.cash_state, 'received')

    def test_01_register_mode_tracks_the_cash_without_entries(self):
        self.setup_cash(mode='register')
        ch = self.cashed()
        self.assertEqual(ch.cash_state, 'pending')
        self.assertFalse(ch.entry_ids)
        self.assertFalse(ch.adv_pending)
        self.receive(ch, amount=98000, note='عجز ألفين')
        self.assertEqual((ch.cash_state, ch.cash_shortage), ('short', 2000))
        self.assertFalse(ch.entry_ids)
        self.assertFalse(ch.adv_pending)

    def test_02_notes_policy_refuses_the_kind(self):
        self.setup_cash(mode='notes')
        ch = self.mk_cash()
        with self.fails(UserError, 'غير مدعوم'):
            ch.action_approve_issue()

    def test_03_no_retroactive_entries_after_posting_is_enabled(self):
        self.setup_cash(mode='register')
        ch = self.cashed()
        self.setup_cash(mode='on_collect')
        self.receive(ch)
        self.assertEqual(ch.cash_state, 'received')
        self.assertFalse(ch.entry_ids, 'صُرف والترحيل غير مفعّل: لا قيد بنك ولا قيد خزنة بأثر رجعي')
        self.assertFalse(ch.adv_pending)
