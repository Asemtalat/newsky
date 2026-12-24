# -*- coding: utf-8 -*-
"""رد المبالغ بشيك مقابل إشعار دائن، في الاتجاهين.

* الشركة ترد لعميل (فسخ عقد / مرتجع): التزام «مستحق دفع» مربوط بإشعار دائن العميل، يُسدَّد بشيك صادر للعميل.
* مورد يرد للشركة (مرتجع مشتريات / تسوية): التزام «مستحق قبض» مربوط بإشعار دائن المورد، يُسدَّد بشيك وارد من المورد.
الاتجاه اتجاه المال لا صفة الشريك، والمحرك نفسه يسوّي الإشعار كما يسوّي الفاتورة.
"""
from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .test_advance import AdvanceCase


class RefundCase(AdvanceCase):

    def mk_credit_note(self, kind='out', amount=100000.0, partner=None, post=True):
        """إشعار دائن مرحَّل: out = لعميل (الشركة مدينة له)، in = من مورد (المورد مدين للشركة)."""
        partner = partner or (self.cust if kind == 'out' else self.supplier)
        doc = self.env['account.move'].create({
            'move_type': 'out_refund' if kind == 'out' else 'in_refund', 'partner_id': partner.id,
            'invoice_date': self.d(-5), 'date': self.d(-5),
            'invoice_line_ids': [Command.create({
                'name': 'رد', 'quantity': 1, 'price_unit': amount, 'tax_ids': [Command.clear()],
                'account_id': self.company_data['default_account_revenue' if kind == 'out'
                                                else 'default_account_expense'].id})],
        })
        if post:
            doc.action_post()
        return doc

    def mk_refund_ob(self, doc, amount=None, days=10):
        return self.Ob.create({
            'partner_id': doc.partner_id.id, 'direction': 'payable' if doc.move_type == 'out_refund' else 'receivable',
            'source_kind': 'invoice', 'invoice_id': doc.id, 'manual_due_date': self.d(days),
            'amount_manual': amount if amount is not None else doc.amount_total, 'description': 'رد مبلغ'})

    def cash(self, ch, offset=0):
        ch = self.deliver_out(ch)
        ch._do_cash_out(date=self.d(offset))
        self.flush()
        return ch


@tagged('post_install', '-at_install', 'octa_cheque')
class TestRefundByCheque(RefundCase):

    def setUp(self):
        super().setUp()
        self.setup_advance()

    def test_01_company_refunds_a_customer_against_his_credit_note(self):
        note = self.mk_credit_note(amount=100000)
        self.assertEqual(note.amount_residual, 100000)
        ob = self.mk_refund_ob(note)
        self.assertEqual((ob.direction, ob.amount_total, ob.amount_open, ob.state), ('payable', 100000, 100000, 'open'))
        ch = self.mk_out(partner=self.cust, amount=100000, allocs=[(ob, 100000)])
        ch.with_user(self.users['accountant']).action_approve_issue()      # مخصَّص بالكامل: لا يلزم معتمد مالي
        ch._do_write_out()
        ch._do_sign_out(signatory='المفوض')
        ch._do_deliver_out(date=self.d(0), receiver='العميل')
        self.assertFalse(ch.entry_ids, 'لا قيد قبل الصرف الفعلي')
        ch._do_cash_out(date=self.d(0))
        self.flush()
        entry = self.live_entries(ch)
        self.assertEqual(entry.mapped('kind'), ['cash'])
        pay = entry.payment_id
        receivable = note.line_ids.filtered(lambda l: l.account_id.account_type == 'asset_receivable').account_id
        self.assertEqual((pay.payment_type, pay.partner_id, pay.amount), ('outbound', self.cust, 100000))
        self.assertEqual(pay.destination_account_id, receivable, 'الرد يُقفل رصيد العميل الدائن بحساب العملاء')
        self.assert_balanced(entry.move_id)
        note.invalidate_recordset()
        self.assertEqual(note.amount_residual, 0)
        self.assertIn(note.payment_state, ('paid', 'in_payment'))
        self.assertEqual((ob.collected_by_cheque, ob.amount_open, ob.state), (100000, 0, 'closed'))
        self.assertEqual((ch.payment_kind, ch.adv_state), ('obligation', 'none'), 'مخصَّص بالكامل: ليس دفعة مقدمة')

    def test_02_refund_in_post_dated_cheques(self):
        note = self.mk_credit_note(amount=100000)
        ob = self.mk_refund_ob(note)
        first = self.mk_out(partner=self.cust, amount=60000, allocs=[(ob, 60000)])
        second = self.mk_out(partner=self.cust, amount=40000, allocs=[(ob, 40000)], date_offset=30)
        self.deliver_out(first)
        self.deliver_out(second)
        self.assertEqual((ob.coverage_active, ob.amount_uncovered), (100000, 0))
        with self.fails(ValidationError):                                 # الرد مغطى بالكامل بشيكين قائمين
            self.mk_out(partner=self.cust, amount=1000, allocs=[(ob, 1000)])
        first._do_cash_out(date=self.d(0))
        self.flush()
        note.invalidate_recordset()
        self.assertEqual((note.amount_residual, ob.amount_open, ob.state), (40000, 40000, 'open'))
        second._do_cash_out(date=self.d(0))
        self.flush()
        note.invalidate_recordset()
        self.assertEqual((note.amount_residual, ob.amount_open, ob.state), (0, 0, 'closed'))

    def test_03_supplier_refunds_the_company_against_his_credit_note(self):
        note = self.mk_credit_note(kind='in', amount=20000)
        ob = self.mk_refund_ob(note)
        self.assertEqual((ob.direction, ob.partner_id, ob.amount_open), ('receivable', self.supplier, 20000))
        ch = self.mk_open(partner=self.supplier, amount=20000, allocs=[(ob, 20000)])
        self.present(ch)
        self.collect(ch)
        entry = self.live_entries(ch)
        self.assertEqual(entry.mapped('kind'), ['collection'])
        pay = entry.payment_id
        payable = note.line_ids.filtered(lambda l: l.account_id.account_type == 'liability_payable').account_id
        self.assertEqual((pay.payment_type, pay.partner_id, pay.amount), ('inbound', self.supplier, 20000))
        self.assertEqual(pay.destination_account_id, payable)
        note.invalidate_recordset()
        self.assertEqual(note.amount_residual, 0)
        self.assertEqual((ob.collected_by_cheque, ob.state), (20000, 'closed'))

    def test_04_bounced_refund_cheque_reopens_the_refund(self):
        note = self.mk_credit_note(kind='in', amount=20000)
        ob = self.mk_refund_ob(note)
        ch = self.mk_open(partner=self.supplier, amount=20000, allocs=[(ob, 20000)])
        self.present(ch)
        self.reject(ch)
        self.assertFalse(ch.entry_ids)
        self.assertEqual((ob.amount_open, ob.rejected_unsettled), (20000, 20000))
        self.back_from_bank(ch)
        self.present(ch, offset=0)
        self.collect(ch)
        note.invalidate_recordset()
        self.assertEqual((note.amount_residual, ob.state), (0, 'closed'))

    def test_05_credit_note_already_netted_with_an_invoice_leaves_nothing_to_refund(self):
        inv = self.mk_invoice(amount=100000)
        note = self.mk_credit_note(amount=30000)
        lines = (inv | note).line_ids.filtered(lambda l: l.account_id.account_type == 'asset_receivable')
        lines.reconcile()
        refund_ob = self.mk_refund_ob(note)
        self.assertEqual((refund_ob.reduction_amount, refund_ob.amount_net, refund_ob.amount_open, refund_ob.state),
                         (30000, 0, 0, 'closed'), 'الإشعار قُصَّ مع الفاتورة: لا شيء يُرد')
        inv_ob = self.Ob.create({
            'partner_id': self.cust.id, 'direction': 'receivable', 'source_kind': 'invoice', 'invoice_id': inv.id,
            'manual_due_date': self.d(10), 'amount_manual': 100000, 'description': 'فاتورة'})
        self.assertEqual((inv_ob.reduction_amount, inv_ob.amount_open), (30000, 70000), 'والفاتورة انخفضت بالإشعار')
        with self.fails(ValidationError):
            self.mk_out(partner=self.cust, amount=1000, allocs=[(refund_ob, 1000)])

    def test_06_refund_cheque_cashed_before_the_credit_note_is_applied_to_it_later(self):
        """شيك الرد صُرف قبل ترحيل الإشعار الدائن: يُثبَّت كدفعة مقدمة تلقائيًا ثم يُخصَّص على الإشعار بقيد تحويل."""
        ch = self.cash(self.mk_out(partner=self.cust, amount=50000))
        self.assertEqual((ch.payment_kind, ch.adv_state), ('advance', 'open'))
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['adv_post'])
        note = self.mk_credit_note(amount=50000)
        ob = self.mk_refund_ob(note)
        self.late(ch, ob, 50000)
        note.invalidate_recordset()
        self.assertEqual(note.amount_residual, 0)
        self.assertEqual(sorted(self.live_entries(ch).mapped('kind')), ['adv_apply', 'adv_post'])
        self.assertEqual(len(self.bank_payments(ch)), 1)
        self.assertEqual((ch.adv_state, ob.state, ob.other_settled), ('applied', 'closed', 0))

    def test_07_direction_rules(self):
        out_note = self.mk_credit_note(amount=1000)
        in_note = self.mk_credit_note(kind='in', amount=1000)
        with self.fails(ValidationError, 'لا يتوافق'):
            self.Ob.create({'partner_id': self.cust.id, 'direction': 'receivable', 'source_kind': 'invoice',
                            'invoice_id': out_note.id, 'manual_due_date': self.d(5), 'amount_manual': 1000})
        with self.fails(ValidationError, 'لا يتوافق'):
            self.Ob.create({'partner_id': self.supplier.id, 'direction': 'payable', 'source_kind': 'invoice',
                            'invoice_id': in_note.id, 'manual_due_date': self.d(5), 'amount_manual': 1000})
        with self.fails(ValidationError, 'شريك'):
            self.Ob.create({'partner_id': self.cust2.id, 'direction': 'payable', 'source_kind': 'invoice',
                            'invoice_id': out_note.id, 'manual_due_date': self.d(5), 'amount_manual': 1000})
        # شيك وارد من العميل لا يُخصَّص على رد مستحق له (اتجاه معاكس)
        ob = self.mk_refund_ob(out_note)
        with self.fails(ValidationError):
            self.mk_cheque(amount=1000, allocs=[(ob, 1000)])


@tagged('post_install', '-at_install', 'octa_cheque')
class TestRefundPolicies(RefundCase):

    def test_01_register_mode_tracks_the_refund_without_entries(self):
        note = self.mk_credit_note(amount=30000)
        ob = self.mk_refund_ob(note)
        ch = self.cash(self.mk_out(partner=self.cust, amount=30000, allocs=[(ob, 30000)]))
        self.assertFalse(ch.entry_ids)
        self.assertEqual((ob.collected_by_cheque, ob.amount_open, ob.state), (30000, 0, 'closed'))
        note.invalidate_recordset()
        self.assertEqual(note.amount_residual, 30000, 'سياسة «سجل فقط»: تسوية الإشعار من المحاسبة')

    def test_02_notes_policy_books_the_refund_through_notes_payable(self):
        self.setup_accounting('notes')
        note = self.mk_credit_note(amount=30000)
        ob = self.mk_refund_ob(note)
        ch = self.deliver_out(self.mk_out(partner=self.cust, amount=30000, allocs=[(ob, 30000)]))
        self.assertEqual(self.live_entries(ch).mapped('kind'), ['issue'])
        note.invalidate_recordset()
        self.assertEqual(note.amount_residual, 0, 'الإشعار يُسوّى عند تسليم الشيك (أوراق دفع)')
        ch._do_cash_out(date=self.d(0))
        self.flush()
        self.assertEqual(sorted(self.live_entries(ch).mapped('kind')), ['cash', 'issue'])
        np_lines = self.env['account.move.line'].search([
            ('account_id', '=', self._acc_np.id), ('parent_state', '=', 'posted')])
        self.assertEqual(sum(np_lines.mapped('balance')), 0)
        self.assertEqual(ob.state, 'closed')

    def test_03_notes_policy_supplier_refund_through_notes_receivable(self):
        self.setup_accounting('notes')
        note = self.mk_credit_note(kind='in', amount=20000)
        ob = self.mk_refund_ob(note)
        ch = self.mk_open(partner=self.supplier, amount=20000, allocs=[(ob, 20000)])
        note.invalidate_recordset()
        self.assertEqual(note.amount_residual, 0, 'الإشعار يُسوّى عند استلام الشيك (أوراق قبض)')
        self.present(ch)
        self.collect(ch)
        nr = self.env['account.move.line'].search([
            ('account_id', 'in', (self._acc_nr | self._acc_uc).ids), ('parent_state', '=', 'posted')])
        self.assertEqual(sum(nr.mapped('balance')), 0)
        self.assertEqual(ob.state, 'closed')
