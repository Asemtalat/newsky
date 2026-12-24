# -*- coding: utf-8 -*-
"""طبقة الواجهة: معالج الإجراءات الموحَّد وحمولة الإنشاء التي يرسلها المتصفح فعليًا ومعالج الاقتراح.

هذه الاختبارات وُلدت من أخطاء ظهرت في فحص الواجهة الحقيقي بالمتصفح ولم تلتقطها اختبارات المحرك:
  * المتصفح يرسل عند إنشاء الشيك كل حقول النموذج بقيمها الفارغة الافتراضية (bank_position='none' ...)
    فكان الحارس يرفض الحفظ لوجود المفتاح لا لقيمته.
  * معالج الاقتراح كان يفتح بسطور وُلدت في المتصفح، فيرفض التنفيذ بخطأ «حقل الالتزام مطلوب».
"""
from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .common import ChequeCase
from ..wizard.action_wizard import KEYS


@tagged('post_install', '-at_install', 'octa_cheque')
class TestActionWizard(ChequeCase):

    # ── مساعدات ──────────────────────────────────────────────────────
    def wiz(self, ch, key, user=None, **vals):
        Wiz = self.env['octa.cheque.action.wizard']
        if user:
            Wiz = Wiz.with_user(user)
        return Wiz.create(dict(vals, cheque_id=ch.id, action_key=key))

    def run_wiz(self, ch, key, user=None, **vals):
        res = self.wiz(ch, key, user, **vals).action_confirm()
        self.flush()
        return res

    def browser_payload(self, **over):
        """حمولة الإنشاء كما التقطت من Chromium على نموذج الشيك الوارد (قيم فارغة لكل حقول العهدة والحالة)."""
        self._n += 1
        vals = {
            'state': 'draft', 'bank_position': 'none', 'withdrawal_state': 'none', 'stop_state': 'none',
            'out_stage': False, 'follow_up': 'none', 'direction': 'in', 'purpose': 'payment',
            'guarantee_note': False, 'cheque_number': '%06d' % (6000 + self._n), 'cheque_date': self.d(-3),
            'amount': 25000, 'drawee_bank_id': self.bank_a.id, 'drawee_branch': False,
            'drawer_account_no': '5%07d' % self._n, 'drawer_name': False, 'drawer_id': False,
            'payee_name': False, 'payee_restricted': False, 'partner_id': self.cust.id, 'receipt_date': False,
            'agreed_date': False, 'collected_date': False, 'journal_id': False, 'book_id': False, 'leaf_id': False,
            'receipt_batch_id': False, 'duplicate_reviewed': False, 'company_id': self.company.id,
            'currency_id': self.company.currency_id.id, 'allocation_ids': [], 'custody_type': 'company',
            'location_id': False, 'holder_id': False, 'custody_bank_id': False, 'custody_partner_id': False,
            'custody_since': False, 'opening_note': False, 'acc_recorded_previously': False, 'prior_move_id': False,
            'image_front': False, 'image_back': False, 'notes': False,
        }
        vals.update(over)
        return vals

    # ── 1) كل مفتاح له منفّذ ─────────────────────────────────────────
    def test_01_every_action_key_has_a_handler(self):
        Wiz = self.env['octa.cheque.action.wizard']
        for key in KEYS:
            self.assertTrue(hasattr(Wiz, '_run_%s' % key), key)
        titles = Wiz._action_titles()
        self.assertEqual(set(titles), set(KEYS))
        with self.assertRaises(UserError):
            self.mk_open().with_context(wiz_key='nope').action_open_wizard()

    # ── 2) حمولة المتصفح ─────────────────────────────────────────────
    def test_02_browser_create_payload_is_accepted(self):
        ch = self.Cheque.create(self.browser_payload())
        self.assertEqual((ch.state, ch.custody_type, ch.bank_position, ch.follow_up), ('draft', 'company', 'none', 'none'))
        self.assertEqual(ch.location_id, self.loc, 'الموقع الافتراضي من الإعدادات يُملأ عند غياب القيمة')
        self.assertTrue(ch.name.startswith('CHI/'))
        ch.action_approve_receipt()
        self.assertEqual(ch.state, 'open')

    def test_02b_non_neutral_values_are_still_refused_on_create(self):
        for over in ({'bank_position': 'presented'}, {'withdrawal_state': 'requested'}, {'follow_up': 'legal'},
                     {'custody_bank_id': self.bank_a.id}, {'custody_since': self.d(0)}, {'is_opening': True},
                     {'approved_by_id': self.env.user.id}, {'state': 'open'}, {'opening_note': 'x'},
                     {'duplicate_reviewed': True}, {'duplicate_note': 'تجاوز'}):
            with self.fails(UserError, 'يُنشأ الشيك كمسودة'):
                self.Cheque.create(self.browser_payload(**over))

    def test_02c_location_and_holder_are_editable_on_an_incoming_draft_only(self):
        ch = self.Cheque.create(self.browser_payload())
        ch.write({'location_id': self.loc2.id, 'holder_id': self.env.user.id})
        self.assertEqual((ch.location_id, ch.holder_id), (self.loc2, self.env.user))
        ch.action_approve_receipt()
        with self.fails(UserError, 'حقول الحالة والعهدة'):
            ch.write({'location_id': self.loc.id})
        with self.fails(UserError, 'حقول الحالة والعهدة'):
            ch.write({'custody_type': 'bank'})

    # ── 3) مراجعة التكرار بالمعالج لا بالكتابة المباشرة ────────────────
    def test_03_duplicate_review_only_through_the_wizard(self):
        self.mk_cheque(number='000555', bank=False, account='')
        e = self.mk_cheque(number='000555', bank=False, account='')
        self.assertEqual(e.duplicate_state, 'possible')
        with self.fails(UserError, 'حقول الحالة والعهدة'):
            e.write({'duplicate_reviewed': True, 'duplicate_note': 'تجاوز بلا مراجعة'})
        with self.fails(UserError, 'مراجعة التكرار'):
            e.action_approve_receipt()
        # المعالج يطلب السبب
        with self.fails(UserError, 'السبب'):
            self.run_wiz(e, 'dup_review')
        # القارئ لا يراجع
        with self.assertRaises(AccessError):
            self.run_wiz(e, 'dup_review', user=self.users['reader'], reason='x')
        act = e.action_review_duplicate()
        self.assertEqual((act['res_model'], act['context']['default_action_key']), ('octa.cheque.action.wizard', 'dup_review'))
        self.run_wiz(e, 'dup_review', reason='شيك مختلف: راجعت الأصل مع العميل')
        self.assertTrue(e.duplicate_reviewed)
        self.assertIn('راجعت الأصل', e.duplicate_note)
        self.assertIn('note', self.events(e))
        e.action_approve_receipt()
        self.assertEqual(e.state, 'open')

    def test_03b_confirmed_duplicate_cannot_be_bypassed(self):
        a = self.mk_cheque(number='000777', bank=self.bank_a, account='1234500')
        b = self.Cheque.new({'direction': 'in', 'company_id': self.company.id, 'cheque_number': '000777',
                             'drawee_bank_id': self.bank_a.id, 'drawer_account_no': '1234500'})
        self.assertEqual(b.duplicate_state, 'blocked')
        self.assertTrue(a.id)

    def test_03c_receipt_batch_acknowledgement_logs_the_review(self):
        self.mk_cheque(number='000888', bank=False, account='')
        batch = self.env['octa.cheque.receipt.batch'].create({
            'partner_id': self.cust.id, 'company_id': self.company.id, 'currency_id': self.company.currency_id.id})
        line = self.env['octa.cheque.receipt.batch.line'].create({
            'batch_id': batch.id, 'cheque_number': '000888', 'cheque_date': self.d(-1), 'amount': 1000.0,
            'dup_ack': True})
        batch.action_receive()
        ch = line.cheque_id
        self.assertEqual(ch.state, 'open')
        self.assertTrue(ch.duplicate_reviewed)
        self.assertIn(batch.name, ch.duplicate_note)
        self.assertTrue([e for e in ch.event_ids if batch.name in (e.reason or '') or 'تكرار' in (e.reason or '')])

    # ── 4) دورة الشيك من المعالج ─────────────────────────────────────
    def test_04_present_reject_return_present_collect_through_the_wizard(self):
        ob = self.mk_ob(amount=30000)
        ch = self.mk_open(amount=30000, allocs=[(ob, 30000)], date_offset=-4)
        # بيانات ناقصة تُسمّى بالاسم
        with self.fails(UserError, 'البنك'):
            self.run_wiz(ch, 'present', journal_id=self.journal.id, bank_id=False)
        self.run_wiz(ch, 'present', bank_id=self.bank_mine.id, journal_id=self.journal.id, date=self.d(0))
        self.assertEqual((ch.state, ch.bank_position, ch.custody_type), ('open', 'presented', 'bank'))
        with self.fails(UserError, 'نص سبب الرفض'):
            self.run_wiz(ch, 'reject', date=self.d(0))
        self.run_wiz(ch, 'reject', date=self.d(0), reason_text='رصيد غير كافٍ')
        self.assertEqual(ch.state, 'rejected')
        self.assertEqual(ch.custody_type, 'bank', 'الرفض لا يعيد الأصل ولا يسحبه')
        self.run_wiz(ch, 'withdraw_confirm', location_id=self.loc.id)
        self.assertEqual((ch.custody_type, ch.location_id), ('company', self.loc))
        self.run_wiz(ch, 'present', bank_id=self.bank_mine.id, journal_id=self.journal.id, date=self.d(0))
        self.run_wiz(ch, 'collect', date=self.d(0))
        self.assertEqual(ch.state, 'collected')
        self.assertEqual((ob.collected_by_cheque, ob.state), (30000.0, 'closed'))

    def test_05_wizard_reasserts_state_and_permission_on_the_server(self):
        ch = self.mk_open(date_offset=-1)
        # زر التحصيل يُخفى في الواجهة؛ لو أُرسل الطلب مباشرة فالسيرفر يرفضه (لا تحصيل بلا تقديم)
        with self.fails(UserError, 'غير متاح'):
            self.run_wiz(ch, 'collect', date=self.d(0))
        # أمين العهدة لا يقدّم للتحصيل ولا يحصّل
        with self.assertRaises(AccessError):
            self.run_wiz(ch, 'present', user=self.users['reader'], bank_id=self.bank_mine.id, journal_id=self.journal.id)
        self.assertEqual((ch.state, ch.bank_position), ('open', 'none'))

    def test_06_attachments_follow_the_cheque(self):
        ch = self.mk_open(date_offset=-1)
        att = self.env['ir.attachment'].create({'name': 'إيصال التسليم.txt', 'raw': b'x',
                                                'res_model': 'octa.cheque.action.wizard', 'res_id': 0})
        self.run_wiz(ch, 'present', bank_id=self.bank_mine.id, journal_id=self.journal.id, date=self.d(0),
                     attachment_ids=[Command.set(att.ids)])
        self.assertEqual((att.res_model, att.res_id), ('octa.cheque', ch.id))

    def test_07_allocate_through_the_wizard(self):
        ob1, ob2 = self.mk_ob(amount=10000), self.mk_ob(amount=5000)
        ch = self.mk_open(amount=15000, allocs=[(ob1, 10000)], date_offset=-1)
        self.run_wiz(ch, 'allocate', obligation_id=ob2.id, amount=5000)
        self.assertEqual((ob2.coverage_active, ch.unallocated_amount), (5000.0, 0.0))
        with self.fails(UserError, 'تتجاوز|يتجاوز'):
            self.run_wiz(ch, 'allocate', obligation_id=ob2.id, amount=1.0)

    # ── 5) معالج الاقتراح يُنشأ على السيرفر ──────────────────────────
    def test_08_suggest_wizard_is_created_with_persisted_lines(self):
        ob1 = self.mk_ob(amount=20000, days=10)
        ob2 = self.mk_ob(amount=30000, days=40)
        batch = self.env['octa.cheque.receipt.batch'].create({
            'partner_id': self.cust.id, 'company_id': self.company.id, 'currency_id': self.company.currency_id.id})
        act = batch.action_open_suggest()
        self.assertTrue(act.get('res_id'), 'المعالج يُنشأ قبل فتحه ليحفظ سطوره')
        wiz = self.env[act['res_model']].browse(act['res_id'])
        self.assertEqual(set(wiz.line_ids.obligation_id.ids), {ob1.id, ob2.id})
        for line in wiz.line_ids:
            self.assertTrue(line.obligation_id and line.selected)
        wiz.line_ids.filtered(lambda l: l.obligation_id == ob2).selected = False
        wiz.action_add()
        self.assertEqual(len(batch.line_ids), 1)
        self.assertEqual(batch.line_ids.alloc_ids.obligation_id, ob1)

    # ── 9) تأكيد تحصيل المورد من المعالج يلزمه دليل (§10) ──────────────
    def test_09_endorse_collect_through_the_wizard_needs_evidence(self):
        c_ob = self.mk_ob(amount=40000)
        s_ob = self.mk_ob(partner=self.supplier, direction='payable', amount=40000)
        ch = self.mk_open(amount=40000, allocs=[(c_ob, 40000)])
        self.endorse(ch, self.supplier, [(s_ob, 40000)])
        with self.fails(UserError, 'مرجع/إيصال المورد'):
            self.run_wiz(ch, 'endorse_collect', date=self.d(0))
        self.assertEqual((ch.state, ch.endorsement_state), ('open', 'active'))
        self.run_wiz(ch, 'endorse_collect', date=self.d(0), reference='إيصال المورد 5')
        self.assertEqual((ch.state, ch.endorsement_state), ('collected', 'collected'))
