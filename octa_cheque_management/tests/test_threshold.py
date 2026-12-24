# -*- coding: utf-8 -*-
"""حد الاعتماد المالي (§18): ما تساوي قيمته الحد أو تتجاوزه لا يعتمده إلا «المعتمد المالي»، وما دونه يكفيه
المحاسب أو أمين العهدة، والصفر يعني بلا حد. الحد بعملة الشركة، ويُفحص على السيرفر لا في الواجهة فقط."""
from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import tagged

from .common import ChequeCase


@tagged('post_install', '-at_install', 'octa_cheque')
class TestApprovalThreshold(ChequeCase):

    LIMIT = 100000.0

    def setUp(self):
        super().setUp()
        self.settings.approval_threshold = self.LIMIT

    def _draft(self, amount, ob=None):
        ob = ob or self.mk_ob(amount=amount)
        return self.mk_cheque(amount=amount, allocs=[(ob, amount)])

    # ── استلام شيك وارد ─────────────────────────────────────────────
    def test_01_incoming_receipt_needs_the_approver_from_the_limit_up(self):
        below = self._draft(self.LIMIT - 1)
        at_limit = self._draft(self.LIMIT)
        above = self._draft(self.LIMIT * 3)
        accountant, custodian, approver = (self.users[k] for k in ('accountant', 'custodian', 'approver'))
        below.with_user(accountant).action_approve_receipt()
        self.assertEqual(below.state, 'open')
        for ch in (at_limit, above):
            with self.fails(AccessError):
                ch.with_user(accountant).action_approve_receipt()
            with self.fails(AccessError):
                ch.with_user(custodian).action_approve_receipt()
            self.assertEqual(ch.state, 'draft', 'الرفض لا يغيّر شيئًا')
            self.assertFalse(ch.event_ids.filtered(lambda e: e.event_type == 'receipt_approved'))
        at_limit.with_user(approver).action_approve_receipt()
        above.with_user(approver).action_approve_receipt()
        self.assertEqual((at_limit.state, above.state), ('open', 'open'))

    def test_02_zero_means_no_limit_and_the_limit_is_read_on_every_approval(self):
        big = self._draft(self.LIMIT * 10)
        self.settings.approval_threshold = 0
        big.with_user(self.users['accountant']).action_approve_receipt()
        self.assertEqual(big.state, 'open')
        # الحد يُقرأ وقت الاعتماد: رفعه يُسقط المنع، وخفضه يعيده
        mid = self._draft(self.LIMIT / 2)
        self.settings.approval_threshold = self.LIMIT / 4
        with self.fails(AccessError):
            mid.with_user(self.users['accountant']).action_approve_receipt()
        self.settings.approval_threshold = self.LIMIT
        mid.with_user(self.users['accountant']).action_approve_receipt()
        self.assertEqual(mid.state, 'open')

    # ── إصدار شيك صادر ──────────────────────────────────────────────
    def test_03_outgoing_issue_follows_the_same_limit(self):
        small_ob = self.mk_ob(direction='payable', amount=self.LIMIT - 1)
        big_ob = self.mk_ob(direction='payable', amount=self.LIMIT)
        small = self.mk_out(amount=self.LIMIT - 1, allocs=[(small_ob, self.LIMIT - 1)])
        big = self.mk_out(amount=self.LIMIT, allocs=[(big_ob, self.LIMIT)])
        small.with_user(self.users['accountant']).action_approve_issue()
        self.assertEqual(small.state, 'open')
        with self.fails(AccessError):
            big.with_user(self.users['accountant']).action_approve_issue()
        self.assertEqual(big.state, 'draft')
        big.with_user(self.users['approver']).action_approve_issue()
        self.assertEqual(big.state, 'open')

    # ── تظهير ───────────────────────────────────────────────────────
    def test_04_endorsement_delivery_follows_the_limit_of_the_endorsed_cheque(self):
        self.settings.approval_threshold = 0
        small = self.mk_open(amount=self.LIMIT - 1, allocs=[(self.mk_ob(amount=self.LIMIT - 1), self.LIMIT - 1)])
        big = self.mk_open(amount=self.LIMIT, allocs=[(self.mk_ob(amount=self.LIMIT), self.LIMIT)])
        self.settings.approval_threshold = self.LIMIT
        Endorsement = self.env['octa.cheque.endorsement']

        def draft_for(cheque):
            payable = self.mk_ob(partner=self.supplier, direction='payable', amount=cheque.amount)
            return Endorsement.create({
                'cheque_id': cheque.id, 'supplier_id': self.supplier.id, 'date': self.d(0),
                'line_ids': [Command.create({'obligation_id': payable.id, 'amount': cheque.amount})]})

        e_small, e_big = draft_for(small), draft_for(big)
        e_small.with_user(self.users['accountant']).action_deliver()
        self.assertEqual(small.endorsement_state, 'active')
        with self.fails(AccessError):
            e_big.with_user(self.users['accountant']).action_deliver()
        self.assertEqual(big.endorsement_state, 'none')
        e_big.with_user(self.users['approver']).action_deliver()
        self.assertEqual(big.endorsement_state, 'active')

    # ── سداد بديل واستبدال ───────────────────────────────────────────
    def test_05_alternative_settlement_follows_the_limit_of_its_amount(self):
        ob = self.mk_ob(amount=self.LIMIT * 2)
        ch = self.mk_open(amount=self.LIMIT * 2, allocs=[(ob, self.LIMIT * 2)])
        self.present(ch, offset=-1)
        self.reject(ch)
        al = self.alloc_of(ch, ob)
        Alt = self.env['octa.cheque.alt.settlement']

        def draft_alt(amount):
            return Alt.create({
                'cheque_id': ch.id, 'kind': 'cash', 'date': self.d(0), 'payment_pending': True,
                'line_ids': [Command.create({'allocation_id': al.id, 'amount': amount})]})

        small, big = draft_alt(self.LIMIT - 1), draft_alt(self.LIMIT)
        small.with_user(self.users['accountant']).action_confirm()
        self.assertEqual(small.state, 'done')
        with self.fails(AccessError):
            big.with_user(self.users['accountant']).action_confirm()
        self.assertEqual(big.state, 'draft')
        big.with_user(self.users['approver']).action_confirm()
        self.assertEqual(big.state, 'done')

    def test_06_replacement_follows_the_limit_of_the_new_papers(self):
        ob = self.mk_ob(amount=self.LIMIT)
        old = self.mk_open(amount=self.LIMIT, allocs=[(ob, self.LIMIT)])
        rep = self.mk_repl(old, [{'amount': self.LIMIT, 'allocs': [(ob, self.LIMIT)]}])
        with self.fails(AccessError):
            rep.with_user(self.users['accountant']).action_confirm()
        self.assertEqual((rep.state, old.state), ('draft', 'open'))
        rep.with_user(self.users['approver']).action_confirm()
        self.assertEqual((rep.state, old.state), ('done', 'replaced'))
