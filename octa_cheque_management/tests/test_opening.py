# -*- coding: utf-8 -*-
"""الأرصدة الافتتاحية وحماية تفعيل الترحيل."""
from odoo import Command
from odoo.exceptions import UserError, AccessError, ValidationError
from odoo.tests import tagged

from .common import ChequeCase


@tagged('post_install', '-at_install', 'octa_cheque')
class TestOpening(ChequeCase):

    def opening(self, ch, custody='company', **kw):
        vals = {'custody': custody, 'open_date': self.d(-1), 'note': 'كشف جرد 31/12', 'location': self.loc}
        vals.update(kw)
        ch._do_approve_opening(**vals)
        self.flush()
        return ch

    def test_01_company_custody(self):
        ch = self.mk_cheque()
        self.opening(ch)
        self.assertEqual((ch.state, ch.custody_type, ch.location_id), ('open', 'company', self.loc))
        self.assertTrue(ch.is_opening)
        self.assertTrue(ch.acc_recorded_previously, 'الافتراضي: الأثر المحاسبي مسجّل سابقًا')
        self.assertEqual(ch.opening_note, 'كشف جرد 31/12')
        self.assertIn('opening_approved', self.events(ch))
        self.assertEqual(ch.approved_by_id, self.env.user)

    def test_02_requires_approver(self):
        ch = self.mk_cheque()
        with self.fails(AccessError):
            ch.with_user(self.users['accountant'])._do_approve_opening(
                custody='company', open_date=self.d(-1), note='x', location=self.loc)
        with self.fails(AccessError):
            ch.with_user(self.users['custodian'])._do_approve_opening(
                custody='company', open_date=self.d(-1), note='x', location=self.loc)
        self.assertEqual(ch.state, 'draft')

    def test_03_never_posts_even_with_policy_on(self):
        self.setup_accounting('notes')
        ob, inv = self.mk_ob_inv()
        ch = self.mk_cheque(allocs=[(ob, 100000)])
        self.opening(ch)
        self.present(ch)
        self.collect(ch)
        self.assertFalse(ch.entry_ids)
        inv.invalidate_recordset()
        self.assertEqual(inv.amount_residual, 100000, 'لا نسجّل فاتورة مدفوعة تلقائيًا')
        # الالتزام يتحدّث من التحصيل التشغيلي لا من القيود
        self.assertEqual(ob.collected_by_cheque, 100000)

    def test_04_without_flag_posts_per_policy(self):
        self.setup_accounting('notes')
        ob, inv = self.mk_ob_inv()
        ch = self.mk_cheque(allocs=[(ob, 100000)])
        self.opening(ch, acc_previous=False)
        self.assertFalse(ch.acc_recorded_previously)
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['receipt'])

    def test_05_bank_keep_and_presented(self):
        ch1 = self.opening(self.mk_cheque(), custody='bank_keep', bank=self.bank_mine, journal=self.journal)
        self.assertEqual((ch1.custody_type, ch1.bank_position), ('bank', 'safekeeping'))
        self.assertFalse(ch1.attempt_ids)
        ch2 = self.opening(self.mk_cheque(date_offset=-20), custody='bank_presented', bank=self.bank_mine,
                           journal=self.journal, presented_date=self.d(-3))
        self.assertEqual((ch2.custody_type, ch2.bank_position), ('bank', 'presented'))
        att = ch2.attempt_ids
        self.assertEqual((att.state, att.presented_date, att.attempt_no), ('presented', self.d(-3), 1))
        self.assertTrue(att.expected_date >= self.d(-3))
        self.collect(ch2)
        self.assertEqual(ch2.state, 'collected')
        # الشيك المحفوظ يُقدَّم بإجراء عادي لاحقًا
        self.present(ch1)
        self.assertEqual(ch1.bank_position, 'presented')

    def test_06_outgoing_opening(self):
        ob = self.mk_ob(partner=self.supplier, direction='payable', amount=50000)
        out = self.Cheque.create({
            'direction': 'out', 'partner_id': self.supplier.id, 'amount': 50000, 'cheque_number': '300777',
            'cheque_date': self.d(10), 'journal_id': self.journal.id,
            'allocation_ids': [Command.create({'obligation_id': ob.id, 'amount': 50000})]})
        out._do_approve_opening(custody='supplier', open_date=self.d(-1), note='كشف شيكات صادرة غير مصروفة')
        self.flush()
        self.assertEqual((out.state, out.out_stage, out.custody_type, out.custody_partner_id),
                         ('open', 'delivered', 'supplier', self.supplier))
        out._do_cash_out(date=self.d(0))
        self.flush()
        self.assertEqual(out.state, 'cashed')
        out2 = self.Cheque.create({
            'direction': 'out', 'partner_id': self.supplier.id, 'amount': 1000, 'cheque_number': '300778',
            'cheque_date': self.d(10), 'journal_id': self.journal.id})
        out2._do_approve_opening(custody='company', open_date=self.d(-1), note='في الدرج')
        self.assertEqual((out2.out_stage, out2.custody_type), ('signed', 'company'))

    def test_07_validations(self):
        ch = self.mk_cheque()
        with self.fails(UserError, 'المستقبل'):
            ch._do_approve_opening(custody='company', open_date=self.d(2), note='x', location=self.loc)
        with self.fails(UserError, 'مستند الرصيد'):
            ch._do_approve_opening(custody='company', open_date=self.d(-1), note='  ', location=self.loc)
        with self.fails(UserError, 'مظهَّر لمورد'):
            ch._do_approve_opening(custody='supplier', open_date=self.d(-1), note='x', location=self.loc)
        with self.fails(UserError, 'البنك وحساب'):
            ch._do_approve_opening(custody='bank_keep', open_date=self.d(-1), note='x')
        with self.fails(UserError, 'تاريخ التقديم'):
            ch._do_approve_opening(custody='bank_presented', open_date=self.d(-1), note='x',
                                   bank=self.bank_mine, journal=self.journal)
        with self.fails(UserError, 'مرحّلًا'):
            draft_move = self.env['account.move'].create({'move_type': 'entry', 'date': self.d(-1)})
            ch._do_approve_opening(custody='company', open_date=self.d(-1), note='x', location=self.loc,
                                   prior_move=draft_move)
        guarantee = self.mk_cheque(purpose='guarantee', guarantee_note='ضمان عقد')
        with self.fails(UserError, 'لا يُفتتح مقدَّمًا'):
            guarantee._do_approve_opening(custody='bank_presented', open_date=self.d(-1), note='x',
                                          bank=self.bank_mine, journal=self.journal, presented_date=self.d(-2))
        out = self.Cheque.create({'direction': 'out', 'partner_id': self.supplier.id, 'amount': 10,
                                  'cheque_date': self.d(1), 'journal_id': self.journal.id})
        with self.fails(UserError, 'رقم الشيك'):
            out._do_approve_opening(custody='company', open_date=self.d(-1), note='x')
        out.cheque_number = '5'
        with self.fails(UserError, 'درج الشركة'):
            out._do_approve_opening(custody='bank_keep', open_date=self.d(-1), note='x')
        self.assertEqual(ch.state, 'draft')

    def test_08_prior_move_reference_kept(self):
        mv = self.env['account.move'].create({
            'move_type': 'entry', 'date': self.d(-30), 'journal_id': self.company_data['default_journal_misc'].id,
            'line_ids': [Command.create({'account_id': self.company_data['default_account_receivable'].id,
                                         'debit': 10, 'credit': 0}),
                         Command.create({'account_id': self.company_data['default_account_revenue'].id,
                                         'debit': 0, 'credit': 10})]})
        mv.action_post()
        ch = self.mk_cheque()
        self.opening(ch, prior_move=mv)
        self.assertEqual(ch.prior_move_id, mv)
        with self.fails(UserError, 'مسجّل سابقًا'):
            self.opening(self.mk_cheque(), prior_move=mv, acc_previous=False)

    def test_09_flag_fields_cannot_be_forged(self):
        with self.fails(UserError):
            self.mk_cheque(acc_recorded_previously=True)
        ch = self.mk_open()
        for field, val in (('acc_recorded_previously', True), ('is_opening', True)):
            with self.fails(UserError):
                ch.write({field: val})
        with self.fails(UserError):
            ch.write({'opening_note': 'تزوير'})

    def test_10_opening_only_from_draft(self):
        ch = self.mk_open()
        with self.fails(UserError, 'غير متاح'):
            ch._do_approve_opening(custody='company', open_date=self.d(-1), note='x', location=self.loc)


@tagged('post_install', '-at_install', 'octa_cheque')
class TestActivationGuard(ChequeCase):

    def test_01_blocks_activation_with_unrecorded_live_cheques(self):
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])     # سياسة السجل: شيك قائم لم يُحدَّد مصيره
        with self.fails(UserError, 'لم يُحدَّد مصيره'):
            self.setup_accounting('notes')
        self.assertEqual(self.settings.effective_mode, 'register')

    def test_02_mark_live_as_recorded_then_activate(self):
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.settings.action_mark_live_as_recorded()
        self.assertTrue(ch.acc_recorded_previously)
        self.setup_accounting('notes')
        self.present(ch)
        self.collect(ch)
        self.assertFalse(ch.entry_ids, 'المعلَّم كمسجّل سابقًا لا قيد له')
        # الشيكات الجديدة بعد التفعيل تُرحَّل
        ob2, inv2 = self.mk_ob_inv()
        ch2 = self.mk_open(allocs=[(ob2, 100000)])
        self.assertEqual(self.live_entries(ch2).mapped('kind'), ['receipt'])

    def test_03_acknowledge_posting_existing(self):
        ob, inv = self.mk_ob_inv()
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.setup_accounting('on_collect', post_existing_live_cheques=True)
        self.present(ch)
        self.collect(ch)
        self.assertEqual(len(ch.entry_ids.payment_id), 1)

    def test_04_mark_requires_manager_and_not_with_ack(self):
        ob, inv = self.mk_ob_inv()
        self.mk_open(allocs=[(ob, 100000)])
        with self.fails(AccessError):
            self.settings.with_user(self.users['approver']).action_mark_live_as_recorded()
        self.settings.post_existing_live_cheques = True
        with self.fails(UserError, 'لا يُجمع'):
            self.settings.action_mark_live_as_recorded()

    def test_05_no_live_cheques_activates_freely(self):
        self.setup_accounting('notes')
        self.assertEqual(self.settings.effective_mode, 'notes')

    def test_06_guarantee_cheques_ignored(self):
        g = self.mk_cheque(purpose='guarantee', guarantee_note='ضمان')
        g.action_approve_receipt()
        self.flush()
        self.setup_accounting('notes')
        self.assertEqual(self.settings.effective_mode, 'notes')
