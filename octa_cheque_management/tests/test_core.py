# -*- coding: utf-8 -*-
"""اختبارات دورة الشيك الوارد (وضع «سجل ومتابعة» الافتراضي: بدون أي قيود)."""
import psycopg2
from odoo import Command
from odoo.exceptions import UserError, ValidationError, AccessError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import ChequeCase


@tagged('post_install', '-at_install', 'octa_cheque')
class TestChequeCore(ChequeCase):

    # ── 1) الاستلام ليس تحصيلًا ─────────────────────────────────────
    def test_01_receipt_is_not_collection(self):
        moves_before = self.env['account.move'].search_count([])
        pays_before = self.env['account.payment'].search_count([])
        ob = self.mk_ob(amount=100000)
        ch = self.mk_cheque(allocs=[(ob, 100000)])
        self.assertEqual(ch.state, 'draft')
        self.assertEqual(ob.coverage_active, 0, 'المسودة لا تغطي الالتزام')
        ch.action_approve_receipt()
        self.flush()
        self.assertEqual(ch.state, 'open')
        self.assertEqual(ch.custody_type, 'company')
        self.assertEqual(ch.bank_position, 'none')
        self.assertEqual(ob.coverage_active, 100000)
        self.assertEqual(ob.collected_actual, 0, 'استلام الشيك لا يعني دخول مال')
        self.assertEqual(ob.amount_open, 100000, 'القسط يظل مفتوحًا حتى التحصيل الفعلي')
        self.assertEqual(ob.state, 'open')
        self.assertEqual(ob.amount_uncovered, 0)
        self.assertEqual(self.events(ch), ['created', 'receipt_approved'])
        self.assertEqual(self.env['account.move'].search_count([]), moves_before, 'لا قيود في الوضع الافتراضي')
        self.assertEqual(self.env['account.payment'].search_count([]), pays_before)

    # ── 2) تاريخ الشيك لا يحصّله تلقائيًا ولا يُقدَّم قبل تاريخه ────────
    def test_02_cheque_date_never_collects(self):
        ch = self.mk_open(date_offset=-40)       # تاريخه مضى منذ زمن
        self.assertEqual(ch.state, 'open', 'مرور تاريخ الشيك لا يحصّله')
        self.env['ir.cron'].search([('model_id.model', 'like', 'octa.cheque')])  # لا يوجد كرون تحصيل
        crons = self.env['ir.cron'].search([('model_id.model', '=', 'octa.cheque')])
        for cron in crons:
            self.assertNotIn('collect', (cron.code or '').lower(), 'لا يجوز لكرون تحصيل الشيكات')
        fut = self.mk_open(date_offset=30)
        with self.fails(UserError, 'أسبق من تاريخ الشيك'):
            self.present(fut, offset=0)
        # الحفظ لدى البنك مسموح ولا يعد تقديمًا
        fut._do_bank_keep(bank=self.bank_mine, journal=self.journal)
        self.flush()
        self.assertEqual((fut.custody_type, fut.bank_position), ('bank', 'safekeeping'))
        self.assertFalse(fut.attempt_ids, 'الحفظ لا ينشئ محاولة تحصيل')
        self.assertEqual(fut.state, 'open')
        self.assertFalse(fut.open_attempt_id)

    # ── 3) تقديم ثم تحصيل ──────────────────────────────────────────
    def test_03_present_and_collect(self):
        ob = self.mk_ob(amount=100000)
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        self.assertEqual(ch.bank_position, 'presented')
        self.assertEqual(ch.custody_type, 'bank')
        self.assertEqual(len(ch.attempt_ids), 1)
        self.assertEqual(ch.attempt_ids.state, 'presented')
        self.assertEqual(ob.amount_open, 100000, 'التقديم لا يحصّل')
        self.collect(ch)
        self.assertEqual(ch.state, 'collected')
        self.assertEqual(ch.attempt_ids.state, 'collected')
        self.assertEqual(ob.collected_by_cheque, 100000)
        self.assertEqual(ob.amount_open, 0)
        self.assertEqual(ob.state, 'closed')
        self.assertEqual(ch.collected_date, self.today)
        self.assertEqual(self.events(ch), ['created', 'receipt_approved', 'presented', 'collected'])
        # بعد التحصيل لا يعدَّل شيء
        with self.assertRaises(UserError):
            ch._do_reject(date=self.today, reason_text='x')
        with self.assertRaises(UserError):
            self.present(ch)

    # ── 4) رفض مرتين ثم تحصيل ─────────────────────────────────────
    def test_04_reject_twice_then_collect(self):
        ob = self.mk_ob(amount=100000)
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch, offset=-3)
        self.reject(ch, offset=-2, text='الرصيد غير كافٍ', fees=150.0, fee_note='رسوم ارتجاع')
        self.assertEqual(ch.state, 'rejected')
        self.assertEqual(ch.custody_type, 'bank', 'الأصل يبقى لدى البنك حتى تأكيد استرداده')
        self.assertEqual(ob.rejected_unsettled, 100000)
        self.assertEqual(ob.amount_open, 100000)
        # لا إعادة تقديم قبل استرداد الأصل
        with self.assertRaises(UserError):
            self.present(ch, offset=-2)
        self.back_from_bank(ch)
        self.assertEqual(ch.custody_type, 'company')
        self.assertEqual(ch.state, 'rejected', 'استرداد الأصل لا يلغي الرفض')
        self.present(ch, offset=-1)
        self.assertEqual(ch.state, 'open', 'إعادة التقديم تعيد الشيك قائمًا')
        self.reject(ch, offset=0, text='حساب مغلق')
        self.back_from_bank(ch)
        self.present(ch, offset=0)
        self.collect(ch, offset=0)
        self.assertEqual(ch.state, 'collected')
        atts = ch.attempt_ids.sorted('attempt_no')
        self.assertEqual(atts.mapped('state'), ['rejected', 'rejected', 'collected'])
        self.assertEqual(atts.mapped('attempt_no'), [1, 2, 3])
        self.assertEqual(atts[0].fees, 150.0)
        self.assertEqual(atts[0].reject_text, 'الرصيد غير كافٍ')
        self.assertEqual(ob.collected_by_cheque, 100000, 'لا ازدواج في المحصل رغم الرفض مرتين')
        self.assertEqual(ob.amount_open, 0)
        evs = self.events(ch)
        self.assertEqual(evs.count('rejected'), 2)
        self.assertIn('re_presented', evs)
        self.assertEqual(evs.count('withdraw_confirmed'), 2)

    # ── 5) طلب السحب ≠ تأكيد الاسترداد ────────────────────────────
    def test_05_withdraw_request_vs_confirm(self):
        ch = self.mk_open()
        with self.assertRaises(UserError):
            ch._do_withdraw_request(reason='x')      # ليس لدى البنك
        self.present(ch)
        ch._do_withdraw_request(reason='العميل طلب استرداد الشيك')
        self.flush()
        self.assertEqual(ch.withdrawal_state, 'requested')
        self.assertEqual(ch.custody_type, 'bank', 'الطلب لا ينقل العهدة')
        self.assertEqual(ch.attempt_ids.state, 'presented')
        with self.assertRaises(UserError):
            ch._do_withdraw_request(reason='again')
        ch._do_withdraw_cancel(reason='تراجع')
        self.flush()
        self.assertEqual(ch.withdrawal_state, 'none')
        ch._do_withdraw_request(reason='ثانية')
        # تأكيد الاسترداد بدون سبق طلب غير مسموح لشيك قائم
        ch._do_withdraw_confirm(location=self.loc, ref='محضر استلام من البنك')
        self.flush()
        self.assertEqual((ch.custody_type, ch.bank_position, ch.withdrawal_state), ('company', 'none', 'none'))
        self.assertEqual(ch.attempt_ids.state, 'withdrawn')
        self.assertEqual(ch.state, 'open')
        # الحفظ ثم السحب بدون طلب غير مسموح
        ch._do_bank_keep(bank=self.bank_mine, journal=self.journal)
        self.flush()
        with self.fails(UserError, 'طلب السحب أولًا'):
            ch._do_withdraw_confirm(location=self.loc)
        # الشيك عند البنك لا يُظهَّر ولا يُرد للعميل
        with self.assertRaises(UserError):
            ch._do_return_customer(date=self.today)

    # ── 6) تخصيصات متعددة ─────────────────────────────────────────
    def test_06_allocations(self):
        ob1 = self.mk_ob(amount=60000, desc='قسط 1')
        ob2 = self.mk_ob(amount=40000, desc='قسط 2', days=60)
        # شيك واحد لعدة أقساط
        ch = self.mk_open(amount=100000, allocs=[(ob1, 60000), (ob2, 40000)])
        self.assertEqual(ch.allocated_amount, 100000)
        self.assertEqual(ch.unallocated_amount, 0)
        self.assertEqual((ob1.coverage_active, ob2.coverage_active), (60000, 40000))
        # عدة شيكات لقسط واحد
        ob3 = self.mk_ob(amount=100000, desc='قسط 3')
        c1 = self.mk_open(amount=50000, allocs=[(ob3, 50000)])
        c2 = self.mk_open(amount=50000, allocs=[(ob3, 50000)])
        self.assertEqual(ob3.coverage_active, 100000)
        self.assertEqual(ob3.cheque_count, 2)
        # تغطية زائدة ممنوعة
        c3 = self.mk_cheque(amount=10000)
        with self.fails(ValidationError, 'يتجاوز المتبقي'):
            self.env['octa.cheque.allocation'].create({'cheque_id': c3.id, 'obligation_id': ob3.id, 'amount': 10000})
        # مجموع التخصيصات لا يتجاوز قيمة الشيك
        c4 = self.mk_cheque(amount=30000)
        ob4 = self.mk_ob(amount=100000, desc='قسط 4')
        with self.fails(ValidationError, 'يتجاوز قيمة الشيك'):
            self.env['octa.cheque.allocation'].create({'cheque_id': c4.id, 'obligation_id': ob4.id, 'amount': 40000})
        # التزام عميل آخر
        other = self.mk_ob(partner=self.cust2, amount=1000, desc='عميل آخر')
        with self.fails(ValidationError, 'مدين الشيك'):
            self.env['octa.cheque.allocation'].create({'cheque_id': c4.id, 'obligation_id': other.id, 'amount': 1000})
        # تخصيص جزئي: الباقي غير مخصص والشيك يُعتمد
        c5 = self.mk_open(amount=100000, allocs=[(ob4, 70000)])
        self.assertEqual(c5.unallocated_amount, 30000)
        # إضافة تخصيص على شيك معتمد من الواجهة المباشرة ممنوعة، وبالإجراء مسموحة
        with self.assertRaises(UserError):
            self.env['octa.cheque.allocation'].create({'cheque_id': c5.id, 'obligation_id': ob4.id, 'amount': 10000})
        c5._add_allocation(ob4, 30000)
        self.flush()
        self.assertEqual(c5.unallocated_amount, 0)
        self.assertEqual(ob4.coverage_active, 100000)
        # إيقاف التخصيص يحفظ التاريخ
        alloc = self.alloc_of(c5, ob4)
        alloc[0].action_release(reason='خطأ في التخصيص')
        self.flush()
        self.assertEqual(c5.allocation_ids.filtered(lambda a: a.state == 'released').mapped('release_reason'),
                         ['خطأ في التخصيص'])
        self.assertIn('allocation_released', self.events(c5))
        # لا حذف مباشر لتخصيص على شيك معتمد
        with self.assertRaises(UserError):
            c5.allocation_ids[0].unlink()
        # c1/c2 يخصان نفس القسط: أحدهما يُحصَّل فيغلق القسط جزئيًا
        self.present(c1)
        self.collect(c1)
        self.assertEqual(ob3.collected_by_cheque, 50000)
        self.assertEqual(ob3.amount_open, 50000)
        self.assertEqual(ob3.state, 'open')
        self.present(c2)
        self.collect(c2)
        self.assertEqual(ob3.state, 'closed')

    # ── 7) شيك الضمان ─────────────────────────────────────────────
    def test_07_guarantee(self):
        ob = self.mk_ob(amount=50000)
        g = self.mk_cheque(amount=50000, purpose='guarantee')
        with self.fails(UserError, 'بيان سبب'):
            g.action_approve_receipt()
        g.guarantee_note = 'ضمان تنفيذ عقد X'
        g.action_approve_receipt()
        self.flush()
        with self.fails(ValidationError, 'الضمان'):
            g._add_allocation(ob, 50000)
        with self.assertRaises(UserError):
            self.present(g)
        with self.assertRaises(UserError):
            g._do_bank_keep(bank=self.bank_mine)
        self.assertEqual(g.forecast_in, 0, 'الضمان ليس تدفقًا متوقعًا')
        # التحويل لسداد يتطلب معتمدًا ومرفقًا وسببًا
        with self.fails(UserError, 'سبب'):
            g._do_guarantee_convert(reason='')
        with self.fails(UserError, 'مستند'):
            g._do_guarantee_convert(reason='العميل تأخر')
        att = self.env['ir.attachment'].create({'name': 'محضر.txt', 'raw': b'x', 'res_model': 'octa.cheque',
                                                'res_id': g.id})
        g._do_guarantee_convert(reason='العميل تأخر', attachments=att)
        self.flush()
        self.assertEqual(g.purpose, 'payment')
        self.assertIn('guarantee_converted', self.events(g))
        g._add_allocation(ob, 50000)
        self.flush()
        self.assertEqual(ob.coverage_active, 50000)
        # رد شيك الضمان
        g2 = self.mk_cheque(amount=1000, purpose='guarantee', guarantee_note='ضمان')
        g2.action_approve_receipt()
        g2._do_guarantee_release(date=self.today, receiver='العميل')
        self.flush()
        self.assertEqual((g2.state, g2.custody_type), ('returned', 'customer'))
        # المحاسب لا يحوّل الضمان (معتمد فقط)
        g3 = self.mk_cheque(amount=1000, purpose='guarantee', guarantee_note='ضمان')
        g3.action_approve_receipt()
        with self.assertRaises(AccessError):
            g3.with_user(self.users['accountant'])._do_guarantee_convert(reason='x', attachments=att)

    # ── 8) كشف التكرار ────────────────────────────────────────────
    def test_08_duplicates(self):
        a = self.mk_cheque(number='000123', bank=self.bank_a, account='1112223')
        # نفس البنك ونفس الحساب ونفس الرقم: مرفوض من قاعدة البيانات
        with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.IntegrityError), self.env.cr.savepoint():
            self.mk_cheque(number='000123', bank=self.bank_a, account='11 12-223')
            self.flush()
        # نفس الرقم ببنك آخر: شيك مختلف
        b = self.mk_cheque(number='000123', bank=self.bank_b, account='1112223')
        # نفس الرقم والبنك بحساب مختلف: شيك مختلف
        c = self.mk_cheque(number='000123', bank=self.bank_a, account='5556667')
        self.flush()
        for rec in (a, b, c):
            self.assertEqual(rec.duplicate_state, 'none', rec.name)
        # أصفار البداية مهمة
        d = self.mk_cheque(number='123', bank=self.bank_a, account='1112223')
        self.assertEqual(d.duplicate_state, 'none')
        # بيانات ناقصة: تكرار محتمل يحتاج مراجعة قبل الاعتماد
        e = self.mk_cheque(number='000123', bank=False, account='')
        self.assertEqual(e.duplicate_state, 'possible')
        with self.fails(UserError, 'مراجعة التكرار'):
            e.action_approve_receipt()
        # التجاوز لا يتم بكتابة العلم مباشرة بل بمعالج المراجعة المسبَّبة فقط
        with self.fails(UserError):
            e.write({'duplicate_reviewed': True, 'duplicate_note': 'محاولة تجاوز مباشرة'})
        self.assertFalse(e.duplicate_reviewed)
        wiz = self.env['octa.cheque.action.wizard'].create(
            {'cheque_id': e.id, 'action_key': 'dup_review', 'reason': 'شيك مختلف بعد مراجعة الأصل'})
        wiz.action_confirm()
        self.flush()
        self.assertTrue(e.duplicate_reviewed)
        self.assertEqual(e.duplicate_note, 'شيك مختلف بعد مراجعة الأصل')
        e.action_approve_receipt()
        self.assertEqual(e.state, 'open')
        # الملغى لا يمنع إعادة الإدخال
        f = self.mk_cheque(number='777', bank=self.bank_a, account='9998887')
        f._do_cancel_draft(reason='إدخال خاطئ')
        self.flush()
        self.assertEqual(f.state, 'cancelled')
        g = self.mk_cheque(number='777', bank=self.bank_a, account='9998887')
        self.assertTrue(g.id)

    # ── 9) مصفوفة الانتقالات من السيرفر ───────────────────────────
    def test_09_state_matrix(self):
        draft = self.mk_cheque()
        for call in (lambda: draft._do_collect(date=self.today), lambda: self.present(draft),
                     lambda: draft._do_reject(date=self.today, reason_text='x'),
                     lambda: draft._do_return_customer(date=self.today),
                     lambda: draft._do_bank_keep(bank=self.bank_mine),
                     lambda: draft._do_withdraw_request(reason='x'),
                     lambda: draft._do_mark_lost(reason='x'),
                     lambda: draft._do_follow_up(kind='dispute', note='x')):
            with self.assertRaises(UserError):
                call()
        ch = self.mk_open()
        with self.assertRaises(UserError):
            ch.action_approve_receipt()               # لا اعتماد مرتين
        with self.fails(UserError, 'غير متاح'):
            ch._do_collect(date=self.today)           # لا تحصيل بلا تقديم
        with self.assertRaises(UserError):
            ch._do_reject(date=self.today, reason_text='x')
        ch._do_return_customer(date=self.today, receiver='العميل')
        self.flush()
        self.assertEqual((ch.state, ch.custody_type), ('returned', 'customer'))
        for call in (lambda: self.present(ch), lambda: ch._do_collect(date=self.today),
                     lambda: ch._do_return_customer(date=self.today), lambda: ch._do_mark_lost(reason='x')):
            with self.assertRaises(UserError):
                call()

    # ── 10) ثبات الهوية والأحداث ──────────────────────────────────
    def test_10_immutability(self):
        ch = self.mk_open()
        for vals in ({'amount': 1.0}, {'cheque_number': '9'}, {'partner_id': self.cust2.id},
                     {'drawee_bank_id': self.bank_b.id}, {'cheque_date': self.d(3)}):
            with self.assertRaises(UserError, msg=str(vals)):
                ch.write(vals)
        for vals in ({'state': 'collected'}, {'custody_type': 'bank'}, {'bank_position': 'presented'},
                     {'follow_up': 'legal'}, {'withdrawal_state': 'requested'}, {'approved_by_id': 1}):
            with self.assertRaises(UserError, msg=str(vals)):
                ch.write(vals)
        with self.assertRaises(UserError):
            ch.unlink()
        with self.assertRaises(UserError):
            ch.copy()
        ev = ch.event_ids[:1]
        with self.assertRaises(UserError):
            ev.write({'reason': 'تعديل'})
        with self.assertRaises(UserError):
            ev.unlink()
        # إنشاء شيك بحالة غير مسودة مرفوض
        with self.assertRaises(UserError):
            self.mk_cheque(state='open')
        # ملاحظات وصور مسموحة بعد الاعتماد
        ch.write({'notes': 'ملاحظة'})
        # الشيك المسودة يُحذف
        d = self.mk_cheque()
        d.unlink()

    # ── 11) سداد بديل جزئي: 100,000 مرفوض + 60,000 نقدًا ─────────────
    def test_11_alt_settlement_partial(self):
        ob = self.mk_ob(amount=100000)
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch, offset=-1)
        self.reject(ch)
        self.assertEqual(ob.rejected_unsettled, 100000)
        al = self.alloc_of(ch, ob)
        s = self.alt(ch, [(al, 60000)], kind='cash')
        self.assertEqual(s.state, 'done')
        self.assertEqual(ch.state, 'rejected', 'السداد البديل لا يمحو الرفض')
        self.assertEqual(ch.custody_type, 'bank', 'ولا يغلق العهدة')
        self.assertEqual(ch.alt_settled_total, 60000)
        self.assertEqual(ch.economic_remaining, 40000)
        self.assertEqual(ob.alt_settled, 60000)
        self.assertEqual(ob.amount_open, 40000)
        self.assertEqual(ob.rejected_unsettled, 40000)
        self.assertEqual(ob.state, 'open')
        # الأصل ما زال لدى البنك ← متابعة استرداد عاجلة
        self.assertEqual(ch.follow_up, 'recovery')
        self.assertEqual(s.link_state, 'unlinked')
        self.assertTrue(s.circulating)
        # لا يتجاوز غير المسدد
        with self.fails(UserError, 'يتجاوز غير المسدد'):
            self.alt(ch, [(al, 50000)], kind='cash')
        # الباقي 40,000 نقدًا ثم التحويل
        self.alt(ch, [(al, 40000)], kind='transfer')
        self.assertEqual(ob.amount_open, 0)
        self.assertEqual(ob.state, 'closed')
        self.assertEqual(ch.state, 'rejected', 'الشيك يبقى مرفوضًا حتى بعد تسوية كل قيمته بديلًا')
        # لا إيقاف لتخصيص عليه سداد بديل
        with self.fails(UserError, 'سداد بديل'):
            al.action_release(reason='x')
        # استرداد الأصل ينهي المتابعة العاجلة
        self.back_from_bank(ch)
        self.assertEqual(ch.follow_up, 'none')
        # إلغاء السداد يحتاج معتمدًا ويعيد المتبقي
        s2 = ch.alt_settlement_ids.filtered(lambda r: r.kind == 'transfer')
        s2.action_cancel()
        self.flush()
        self.assertEqual(ob.amount_open, 40000)
        self.assertEqual(ch.alt_settled_total, 60000)
        self.assertIn('alt_cancelled', self.events(ch))

    # ── 12) سداد بديل كامل والشيك لدى البنك ──────────────────────
    def test_12_alt_full_cheque_at_bank(self):
        ob = self.mk_ob(amount=100000)
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch)
        al = self.alloc_of(ch, ob)
        self.alt(ch, [(al, 100000)], kind='cash')
        self.assertEqual(ch.state, 'open', 'الشيك ما زال قائمًا لدى البنك')
        self.assertEqual(ch.follow_up, 'recovery')
        self.assertTrue(ch.alt_settlement_ids.circulating)
        self.assertEqual(ob.state, 'closed')
        self.assertEqual(ch.economic_remaining, 0)
        # سحب الأصل ينهي المتابعة العاجلة ولا يحصّل
        ch._do_withdraw_request(reason='سداد نقدي')
        ch._do_withdraw_confirm(location=self.loc, ref='محضر')
        self.flush()
        self.assertEqual(ch.follow_up, 'none')
        self.assertEqual(ch.state, 'open')
        self.assertEqual(ob.collected_by_cheque, 0)

    # ── 13) تحصيل متأخر بعد سداد بديل ────────────────────────────
    def test_13_late_collection_after_alt(self):
        ob = self.mk_ob(amount=100000)
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch, offset=-2)
        al = self.alloc_of(ch, ob)
        self.alt(ch, [(al, 100000)], kind='transfer')
        self.collect(ch)
        self.assertEqual(ch.state, 'collected')
        self.assertEqual(ch.excess_collected, 100000)
        self.assertEqual(ob.amount_excess_collected, 100000, 'تحصيل زائد يظهر كاستثناء')
        self.assertEqual(ob.amount_open, 0)
        collected_event = ch.event_ids.filtered(lambda e: e.event_type == 'collected')
        self.assertIn('استثناء', collected_event.reason)

    # ── 14) رد للعميل بعد الرفض ──────────────────────────────────
    def test_14_return_after_reject(self):
        ob = self.mk_ob(amount=100000)
        ch = self.mk_open(allocs=[(ob, 100000)])
        self.present(ch, offset=-1)
        self.reject(ch)
        with self.assertRaises(UserError):                # الأصل لدى البنك
            ch._do_return_customer(date=self.today)
        self.back_from_bank(ch)
        ch._do_return_customer(date=self.today, receiver='العميل شخصيًا', reason='استبدال بسداد نقدي')
        self.flush()
        self.assertEqual((ch.state, ch.custody_type), ('returned', 'customer'))
        self.assertEqual(ob.coverage_active, 0)
        self.assertEqual(ob.rejected_unsettled, 0)
        self.assertEqual(ob.amount_open, 100000)
        self.assertEqual(ob.amount_uncovered, 100000)
        self.assertEqual(ch.allocation_ids.mapped('state'), ['released'])

    # ── 15) فقد وعثور ─────────────────────────────────────────────
    def test_15_lost_found(self):
        ch = self.mk_open()
        with self.fails(UserError, 'سبب'):
            ch._do_mark_lost(reason='')
        ch._do_mark_lost(reason='فُقد أثناء النقل - محضر 55')
        self.flush()
        self.assertEqual(ch.state, 'lost')
        self.assertEqual(ch.follow_up, 'dispute')
        with self.assertRaises(UserError):
            self.present(ch)
        ch._do_found(reason='وُجد في الخزنة الأخرى')
        self.flush()
        self.assertEqual((ch.state, ch.follow_up), ('open', 'none'))
        # لا فقد أثناء تقديم قائم
        c2 = self.mk_open()
        self.present(c2)
        with self.fails(UserError, 'التقديم القائم'):
            c2._do_mark_lost(reason='x')

    # ── 16) المتابعة القانونية بمستندات فقط ───────────────────────
    def test_16_follow_up(self):
        ch = self.mk_open()
        with self.fails(UserError, 'مستندات'):
            ch._do_follow_up(kind='legal', note='إنذار على يد محضر')
        att = self.env['ir.attachment'].create({'name': 'إنذار.txt', 'raw': b'x', 'res_model': 'octa.cheque',
                                                'res_id': ch.id})
        ch._do_follow_up(kind='legal', note='إنذار على يد محضر', attachments=att)
        self.flush()
        self.assertEqual(ch.follow_up, 'legal')
        self.assertIn('legal_followup', self.events(ch))
        # لا إجراء قانوني تلقائي: لا شيء يتغير من تلقاء نفسه
        ch._do_follow_up(kind='dispute', note='نزاع على القيمة')
        self.assertEqual(ch.follow_up, 'dispute')

    # ── 17) التصحيح المسجّل ──────────────────────────────────────
    def test_17_correction(self):
        ch = self.mk_open(number='000555')
        with self.assertRaises(AccessError):
            ch.with_user(self.users['accountant'])._do_correct(vals={'cheque_number': '000556'}, reason='خطأ')
        ch._do_correct(vals={'cheque_number': '000556'}, reason='خطأ كتابي في الرقم')
        self.flush()
        self.assertEqual(ch.cheque_number, '000556')
        with self.fails(UserError, 'لا يشمل'):
            ch._do_correct(vals={'amount': 5.0}, reason='x')
        with self.fails(UserError, 'سبب'):
            ch._do_correct(vals={'cheque_number': '1'}, reason='')
        corr = ch.event_ids.filtered(lambda e: e.event_type == 'correction')
        self.assertIn('000555', corr.note)
        self.present(ch)
        self.collect(ch)
        with self.fails(UserError, 'تم تحصيله'):
            ch._do_correct(vals={'cheque_number': '1'}, reason='x')

    # ── 18) التزامات: لا حذف بعد التخصيص ─────────────────────────
    def test_18_obligation_guards(self):
        ob = self.mk_ob(amount=100)
        ch = self.mk_cheque(amount=100, allocs=[(ob, 100)])
        with self.assertRaises(UserError):
            ob.unlink()
        ob2 = self.mk_ob(amount=100)
        ob2.action_cancel_manual()
        self.assertEqual(ob2.state, 'cancelled')
        with self.fails(ValidationError, 'ملغى'):
            self.mk_cheque(amount=100, allocs=[(ob2, 100)])
        # القيمة السالبة
        with self.assertRaises(ValidationError):
            self.mk_ob(amount=-5)

    # ── 19) المتأخرات والمستحق قريبًا ────────────────────────────
    def test_19_overdue_and_due_soon(self):
        late = self.mk_ob(amount=100, days=-10)
        ontime = self.mk_ob(amount=100, days=10)
        self.assertTrue(late.is_overdue)
        self.assertEqual(late.days_late, 10)
        self.assertFalse(ontime.is_overdue)
        found = self.Ob.search([('is_overdue', '=', True), ('id', 'in', (late + ontime).ids)])
        self.assertEqual(found, late)
        soon = self.mk_open(date_offset=3)
        later = self.mk_open(date_offset=40)
        self.assertTrue(soon.is_due_soon)
        self.assertFalse(later.is_due_soon)
        res = self.Cheque.search([('is_due_soon', '=', True), ('id', 'in', (soon + later).ids)])
        self.assertEqual(res, soon)
        # تغطية الشيك لا تلغي التأخر ما دام لم يُحصَّل
        self.mk_open(amount=100, allocs=[(late, 100)])
        late.invalidate_recordset()
        self.assertTrue(late.is_overdue, 'القسط المتأخر المغطى بشيك لم يُحصَّل ما زال متأخرًا')
