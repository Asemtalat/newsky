# -*- coding: utf-8 -*-
"""اختبارات الشيكات الصادرة ودفاتر الشركة وأوراقها."""
from odoo import Command
from odoo.exceptions import UserError, ValidationError, AccessError
from odoo.tests import tagged
from odoo.tools import mute_logger
import psycopg2

from .common import ChequeCase


@tagged('post_install', '-at_install', 'octa_cheque')
class TestOutgoing(ChequeCase):

    def _ob(self, amount=50000, partner=None, **kw):
        return self.mk_ob(partner=partner or self.supplier, direction='payable', amount=amount, **kw)

    # ── الدورة الكاملة: لا يُعدّ مدفوعًا قبل الصرف الفعلي ───────────────
    def test_01_full_cycle(self):
        ob = self._ob()
        ch = self.mk_out(allocs=[(ob, 50000)])
        self.assertEqual(ch.state, 'draft')
        self.assertFalse(ch.leaf_id, 'الورقة لا تُحجز قبل الاعتماد')
        ch.action_approve_issue()
        self.flush()
        self.assertEqual((ch.state, ch.out_stage), ('open', 'approved'))
        self.assertEqual(ch.cheque_number, '000100')
        self.assertEqual(ch.leaf_id.state, 'reserved')
        self.assertEqual(ch.journal_id, self.journal)
        self.assertEqual(ob.coverage_active, 50000)
        self.assertEqual(ob.amount_open, 50000)
        self.assertEqual(ch.forecast_out, 50000)
        # لا تسليم قبل التحرير والتوقيع (حسب الإعداد الافتراضي)
        with self.fails(UserError, 'تحريره وتوقيعه|تحرير الشيك'):
            ch._do_deliver_out(date=self.today)
        ch._do_write_out(payee_name='شركة المورد')
        self.assertEqual(ch.leaf_id.state, 'written')
        ch._do_sign_out(signatory='المفوض بالتوقيع')
        self.assertEqual(ch.leaf_id.state, 'signed')
        ch._do_deliver_out(date=self.today, receiver='مندوب المورد')
        self.flush()
        self.assertEqual((ch.out_stage, ch.custody_type), ('delivered', 'supplier'))
        self.assertEqual(ch.leaf_id.state, 'delivered')
        self.assertEqual(ob.amount_open, 50000, 'التسليم للمورد ليس سدادًا')
        self.assertEqual(ob.state, 'open')
        with self.fails(UserError):
            ch._do_deliver_out(date=self.today)                  # لا تسليم مرتين
        with self.fails(UserError, 'لا يسبق'):
            ch._do_cash_out(date=self.d(-3))
        ch._do_cash_out(date=self.d(2), bank_ref='كشف البنك 9')
        self.flush()
        self.assertEqual(ch.state, 'cashed')
        self.assertEqual(ch.leaf_id.state, 'cashed')
        self.assertEqual(ob.collected_by_cheque, 50000)
        self.assertEqual(ob.state, 'closed')
        self.assertEqual(ch.forecast_out, 0)
        evs = self.events(ch)
        for ev in ('issue_approved', 'issue_written', 'issue_signed', 'issue_delivered', 'issue_cashed'):
            self.assertIn(ev, evs)

    # ── رفض البنك لشيك الشركة ثم صرفه لاحقًا ─────────────────────────
    def test_02_bank_reject_then_cash(self):
        ob = self._ob()
        ch = self.deliver_out(self.mk_out(allocs=[(ob, 50000)]))
        with self.fails(UserError, 'سبب الرفض'):
            ch._do_bank_reject_out(date=self.today, reason_text='')
        ch._do_bank_reject_out(date=self.today, reason_text='رصيد الشركة غير كافٍ', fees=75.0)
        self.flush()
        self.assertEqual((ch.state, ch.custody_type), ('rejected', 'supplier'))
        self.assertEqual(ob.amount_open, 50000, 'الالتزام قائم بعد رفض بنك الشركة')
        ch._do_cash_out(date=self.d(1))
        self.flush()
        self.assertEqual(ch.state, 'cashed')
        self.assertEqual(ch.attempt_ids.sorted('attempt_no').mapped('state'), ['rejected', 'collected'])
        self.assertEqual(ob.state, 'closed')

    # ── رد المورد للشيك: الورقة لا تعود متاحة ───────────────────────
    def test_03_supplier_return(self):
        ob = self._ob()
        ch = self.deliver_out(self.mk_out(allocs=[(ob, 50000)]))
        leaf = ch.leaf_id
        ch._do_supplier_return(date=self.today, reason='العقد تعدّل', receiver='المورد', location=self.loc)
        self.flush()
        self.assertEqual((ch.state, ch.custody_type), ('returned', 'company'))
        self.assertEqual(leaf.state, 'cancelled', 'الورقة المسلَّمة لا تعود متاحة أبدًا')
        self.assertEqual(ob.coverage_active, 0)
        self.assertEqual(ob.amount_open, 50000)
        self.assertEqual(ob.amount_uncovered, 50000)
        with self.fails(UserError):
            leaf.write({'state': 'available'})
        with self.fails(UserError):
            leaf._set_state('available')
        # الورقة الملغاة لا تُختار لشيك جديد
        ch2 = self.mk_out(allocs=[(ob, 50000)])
        ch2.action_approve_issue()
        self.assertEqual(ch2.cheque_number, '000101')

    # ── إيقاف الصرف ─────────────────────────────────────────────
    def test_04_stop_payment(self):
        ob = self._ob()
        ch = self.mk_out(allocs=[(ob, 50000)])
        ch.action_approve_issue()
        with self.fails(UserError, 'مُسلَّم'):
            ch._do_stop_request(date=self.today, reason='ضاع')       # لم يُسلَّم بعد
        ch._do_write_out()
        ch._do_sign_out()
        ch._do_deliver_out(date=self.today)
        with self.fails(UserError, 'سبب'):
            ch._do_stop_request(date=self.today, reason='')
        ch._do_stop_request(date=self.today, reason='ضاع الشيك لدى المورد', ref='خطاب الإيقاف')
        self.flush()
        self.assertEqual(ch.stop_state, 'requested')
        self.assertEqual(ch.state, 'open', 'طلب الإيقاف ليس إيقافًا مؤكدًا')
        with self.fails(UserError):
            ch._do_void_stopped(date=self.today)                    # لم يرد البنك
        ch._do_stop_reply(confirmed=True, date=self.today, ref='رد البنك')
        self.flush()
        self.assertEqual(ch.stop_state, 'confirmed')
        with self.fails(AccessError):
            ch.with_user(self.users['accountant'])._do_void_stopped(date=self.today)
        ch._do_void_stopped(date=self.today, reason='موقوف الصرف')
        self.flush()
        self.assertEqual(ch.state, 'cancelled')
        self.assertEqual(ch.follow_up, 'dispute', 'الأصل لدى المورد: يلزم استرداده')
        self.assertEqual(ob.amount_open, 50000, 'التزام المورد لا يسقط بإيقاف الشيك')
        self.assertEqual(ob.amount_uncovered, 50000)
        self.assertEqual(ch.leaf_id.state, 'cancelled')

    def test_05_stop_requested_but_cashed(self):
        ob = self._ob()
        ch = self.deliver_out(self.mk_out(allocs=[(ob, 50000)]))
        ch._do_stop_request(date=self.today, reason='اشتباه ضياع')
        ch._do_stop_reply(confirmed=False, date=self.today, note='صُرف قبل الطلب')
        self.flush()
        self.assertEqual(ch.stop_state, 'denied')
        ch._do_cash_out(date=self.today)
        self.flush()
        self.assertEqual(ch.state, 'cashed')
        # طلب إيقاف ثم صرف قبل رد البنك
        ob2 = self._ob()
        ch2 = self.deliver_out(self.mk_out(allocs=[(ob2, 50000)]))
        ch2._do_stop_request(date=self.today, reason='اشتباه')
        ch2._do_cash_out(date=self.today)
        self.flush()
        self.assertEqual((ch2.state, ch2.stop_state), ('cashed', 'denied'))
        # الشيك الموقوف لا يُسلَّم
        ob3 = self._ob()
        ch3 = self.mk_out(allocs=[(ob3, 50000)])
        ch3.action_approve_issue()
        ch3._do_write_out()
        ch3._do_sign_out()
        ch3._do_deliver_out(date=self.today)
        with self.fails(UserError):
            ch3._do_deliver_out(date=self.today)

    # ── إلغاء قبل التسليم ─────────────────────────────────────────
    def test_06_cancel_before_delivery(self):
        ob = self._ob()
        # معتمد فقط: الورقة تعود متاحة
        a = self.mk_out(allocs=[(ob, 50000)])
        a.action_approve_issue()
        leaf_a = a.leaf_id
        a._do_cancel_before_delivery(reason='خطأ في المبلغ')
        self.flush()
        self.assertEqual(a.state, 'cancelled')
        self.assertEqual(leaf_a.state, 'available')
        self.assertFalse(a.leaf_id)
        self.assertEqual(ob.coverage_active, 0)
        # محرَّر: تُتلف الورقة
        b = self.mk_out(allocs=[(ob, 50000)])
        b.action_approve_issue()
        self.assertEqual(b.leaf_id, leaf_a, 'الورقة المتاحة تُعاد في الاختيار التالي')
        b._do_write_out()
        leaf_b = b.leaf_id
        b._do_cancel_before_delivery(reason='خطأ كتابي', leaf_state='damaged')
        self.flush()
        self.assertEqual(leaf_b.state, 'damaged')
        # مسلَّم: لا إلغاء
        c = self.deliver_out(self.mk_out(allocs=[(ob, 50000)]))
        with self.fails(UserError):
            c._do_cancel_before_delivery(reason='x')
        # المسودة تُلغى
        d = self.mk_out()
        d._do_cancel_draft(reason='لم يعد مطلوبًا')
        self.assertEqual(d.state, 'cancelled')

    # ── شيك غير مخصص (سلفة) يحتاج معتمدًا ────────────────────────
    def test_07_unallocated_needs_approver(self):
        ch = self.mk_out(amount=10000)
        with self.fails(AccessError):
            ch.with_user(self.users['accountant']).action_approve_issue()
        ch.action_approve_issue()                    # مستخدم الاختبار مدير
        self.assertEqual(ch.state, 'open')
        # مخصص بالكامل: المحاسب يكفي
        ob = self._ob(amount=10000)
        c2 = self.mk_out(amount=10000, allocs=[(ob, 10000)])
        c2.with_user(self.users['accountant']).action_approve_issue()
        self.assertEqual(c2.state, 'open')

    # ── الدفاتر والأوراق ──────────────────────────────────────────
    def test_08_books_and_leaves(self):
        book = self.mk_book(frm='000500', to='000504')
        self.assertEqual(len(book.leaf_ids), 5)
        self.assertEqual(book.leaf_ids.sorted('number')[0].number, '000500')
        # التداخل ممنوع على نفس الحساب
        with self.fails(ValidationError, 'يتداخل'):
            self.mk_book(frm='000503', to='000510')
        # عدد الخانات يحفظ الأصفار
        with self.fails(ValidationError, 'خانات'):
            self.mk_book(frm='99', to='0105', activate=False)
        with self.fails(ValidationError, 'أرقامًا'):
            self.mk_book(frm='A1', to='A9', activate=False)
        with self.fails(ValidationError, 'أكبر'):
            self.mk_book(frm='000200', to='000100', activate=False)
        # حجز الأوراق بالتتابع
        obs = [self._ob(amount=1000) for _i in range(5)]
        used = []
        for ob in obs:
            ch = self.mk_out(amount=1000, allocs=[(ob, 1000)], book=book)
            ch.action_approve_issue()
            used.append(ch.leaf_id.number)
        self.assertEqual(used, ['000500', '000501', '000502', '000503', '000504'])
        ch6 = self.mk_out(amount=1000, book=book)
        with self.fails(UserError, 'لا توجد أوراق'):
            ch6.action_approve_issue()
        # لا حذف للدفتر المفعّل ولا أوراقه
        with self.fails(UserError):
            book.unlink()
        with self.fails(UserError):
            book.leaf_ids[:1].unlink()
        # لا إغلاق وفيه أوراق قيد الاستخدام
        with self.fails(UserError, 'قيد الاستخدام'):
            book.action_close()

    def test_09_leaf_damaged_wizard(self):
        book = self.mk_book(frm='000700', to='000703')
        leaf = book.leaf_ids.sorted('number')[0]
        wiz = self.env['octa.cheque.leaf.wizard'].create({'leaf_id': leaf.id, 'kind': 'damaged',
                                                          'reason': 'تمزقت أثناء الطباعة'})
        wiz.action_confirm()
        self.assertEqual(leaf.state, 'damaged')
        self.assertEqual(leaf.state_reason, 'تمزقت أثناء الطباعة')
        # لا تُستخدم الورقة التالفة
        ch = self.mk_out(amount=500, book=book)
        ch.action_approve_issue()
        self.assertEqual(ch.leaf_id.number, '000701')
        with self.fails(UserError):
            leaf._set_state('available')
        # ورقة مرتبطة بشيك قائم لا تتلف من هنا
        wiz2 = self.env['octa.cheque.leaf.wizard'].create({'leaf_id': ch.leaf_id.id, 'kind': 'damaged', 'reason': 'x'})
        with self.fails(UserError, 'مرتبطة'):
            wiz2.action_confirm()
        # لا تُحجز ورقة محجوزة (الحجز الذري)
        with self.fails(UserError, 'غير متاحة'):
            ch.leaf_id._reserve()

    def test_10_duplicate_leaf_and_number(self):
        book = self.mk_book(frm='000800', to='000803')
        a = self.mk_out(amount=500, book=book)
        a.action_approve_issue()
        # لا يرتبط شيكان بنفس الورقة
        with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.IntegrityError):
            self.mk_out(amount=500, book=book, leaf_id=a.leaf_id.id)
            self.flush()
        # دفتر من حساب بنكي آخر لا يُستخدم مع هذا الحساب
        j2 = self.env['account.journal'].create({'name': 'بنك ثانٍ', 'type': 'bank', 'code': 'BNK2'})
        book2 = self.mk_book(frm='000900', to='000901', journal=j2)
        c = self.mk_out(amount=500, book=book2)
        with self.fails(UserError, 'حسابًا بنكيًا مختلفًا'):
            c.action_approve_issue()

    def test_11_manual_number_without_book(self):
        self.settings.require_book_for_outgoing = False
        ch = self.mk_out(amount=500, book=False)
        with self.fails(UserError, 'رقم الشيك'):
            ch.action_approve_issue()
        ch.cheque_number = '445566'
        ch.action_approve_issue()
        self.assertEqual(ch.state, 'open')
        with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.IntegrityError):
            self.mk_out(amount=500, book=False, cheque_number='445566')
            self.flush()
        # الإعداد الافتراضي يطلب دفترًا
        self.settings.require_book_for_outgoing = True
        e = self.mk_out(amount=500, book=False)
        with self.fails(UserError, 'دفتر'):
            e.action_approve_issue()

    def test_12_sign_requires_approver_and_sod(self):
        ob = self._ob()
        ch = self.mk_out(allocs=[(ob, 50000)])
        ch.action_approve_issue()
        ch._do_write_out()
        with self.fails(AccessError):
            ch.with_user(self.users['accountant'])._do_sign_out()
        self.settings.segregation_of_duties = True
        # المحرِّر لا يوقّع بنفسه
        with self.fails(UserError, 'فصل المهام'):
            ch._do_sign_out()
        other = self._mk_approver('chq_approver2')
        ch.with_user(other)._do_sign_out()
        self.assertEqual(ch.out_stage, 'signed')

    @classmethod
    def _mk_approver(cls, login):
        return cls._mk_user(login, 'octa_cheque_management.group_cheque_approver')
