# -*- coding: utf-8 -*-
"""اختبارات الاستبدال: 1→N و N→1 والدوران وما بعد السداد البديل."""
from odoo import Command
from odoo.exceptions import UserError, ValidationError, AccessError
from odoo.tests import tagged

from .common import ChequeCase


@tagged('post_install', '-at_install', 'octa_cheque')
class TestReplacement(ChequeCase):

    # ── 1 → 2 ─────────────────────────────────────────────────────
    def test_01_one_to_two(self):
        ob1 = self.mk_ob(amount=60000, desc='قسط 1')
        ob2 = self.mk_ob(amount=40000, desc='قسط 2', days=60)
        old = self.mk_open(amount=100000, allocs=[(ob1, 60000), (ob2, 40000)])
        rep = self.mk_repl(old, [{'amount': 60000, 'allocs': [(ob1, 60000)], 'date_offset': 10},
                                 {'amount': 40000, 'allocs': [(ob2, 40000)], 'date_offset': 40}])
        self.assertEqual((rep.old_moved_total, rep.new_total, rep.difference), (100000, 100000, 0))
        rep.action_confirm()
        self.flush()
        self.assertEqual(rep.state, 'done')
        # أرقام الموازنة تبقى ثابتة بعد التنفيذ (رغم تحرير تخصيصات القديم)
        rep.invalidate_recordset()
        self.assertEqual((rep.old_moved_total, rep.new_total, rep.difference), (100000, 100000, 0))
        new = rep.result_new_ids
        self.assertEqual(len(new), 2)
        self.assertEqual(old.state, 'replaced')
        self.assertEqual(old.custody_type, 'customer', 'الأصل القديم يعود للعميل')
        self.assertEqual(set(old.replaced_by_ids.ids), set(new.ids))
        self.assertEqual(new[0].replaces_ids, old)
        self.assertEqual(set(new.mapped('state')), {'open'})
        self.assertEqual(set(new.mapped('custody_type')), {'company'})
        self.assertEqual((ob1.coverage_active, ob2.coverage_active), (60000, 40000), 'التغطية انتقلت للجديد')
        self.assertEqual((ob1.amount_open, ob2.amount_open), (60000, 40000))
        self.assertEqual(old.allocation_ids.mapped('state'), ['released', 'released'])
        self.assertTrue(all(a.superseded_by_id for a in old.allocation_ids), 'تخصيص القديم يشير لما حلّ محله')
        self.assertIn('replaced', self.events(old))
        self.assertIn('receipt_approved', self.events(new[0]))
        with self.fails(UserError):
            old.action_approve_receipt()
        with self.fails(UserError):
            self.present(old)
        with self.fails(UserError, 'لا يمكن تعديل|مسودة|منفّذ'):
            rep.write({'reason': 'x'})

    # ── 2 → 1 ─────────────────────────────────────────────────────
    def test_02_two_to_one(self):
        ob = self.mk_ob(amount=100000)
        c1 = self.mk_open(amount=50000, allocs=[(ob, 50000)])
        c2 = self.mk_open(amount=50000, allocs=[(ob, 50000)])
        rep = self.mk_repl(c1 + c2, [{'amount': 100000, 'allocs': [(ob, 100000)]}])
        rep.action_confirm()
        self.flush()
        new = rep.result_new_ids
        self.assertEqual(new.amount, 100000)
        self.assertEqual((c1.state, c2.state), ('replaced', 'replaced'))
        self.assertEqual(ob.coverage_active, 100000)
        self.assertEqual(ob.cheque_count, 3)
        self.assertEqual(new.replaces_ids, c1 + c2)
        self.assertEqual(self.alloc_of(new, ob).amount, 100000)

    # ── دوران ممنوع ───────────────────────────────────────────────
    def test_03_circular_blocked(self):
        ob = self.mk_ob(amount=100000)
        a = self.mk_open(amount=100000, allocs=[(ob, 100000)])
        rep = self.mk_repl(a, [{'amount': 100000, 'allocs': [(ob, 100000)]}])
        rep.action_confirm()
        self.flush()
        b = rep.result_new_ids
        # استبدال B بـ A (الأصل القديم) ممنوع
        rep2 = self.mk_repl(b, [{'cheque': a, 'allocs': [(ob, 100000)]}])
        with self.fails(UserError, 'دائري|بحالة صالحة'):
            rep2.action_confirm()
        rep2.action_cancel()
        # استبدال شيك بنفسه
        rep3 = self.mk_repl(b, [{'cheque': b, 'allocs': [(ob, 100000)]}])
        with self.fails(UserError, 'دائري'):
            rep3.action_confirm()
        rep3.action_cancel()
        # سلسلة: B → C ثم C → A غير ممكن، C → D ممكن
        rep4 = self.mk_repl(b, [{'amount': 100000, 'allocs': [(ob, 100000)]}])
        rep4.action_confirm()
        self.flush()
        c = rep4.result_new_ids
        rep5 = self.mk_repl(c, [{'cheque': a, 'allocs': [(ob, 100000)]}])
        with self.fails(UserError):
            rep5.action_confirm()
        self.assertEqual(c.state, 'open')

    # ── بعد سداد بديل جزئي: يُستبدل المتبقي فقط ────────────────────
    def test_04_replace_after_alt_settlement(self):
        ob = self.mk_ob(amount=100000)
        old = self.mk_open(allocs=[(ob, 100000)])
        self.present(old, offset=-1)
        self.reject(old)
        self.back_from_bank(old)
        al = self.alloc_of(old, ob)
        self.alt(old, [(al, 60000)], kind='cash')
        self.assertEqual(ob.amount_open, 40000)
        # محاولة استبدال بكامل القيمة: عدم تطابق
        bad = self.mk_repl(old, [{'amount': 100000, 'allocs': [(ob, 100000)]}])
        with self.fails(UserError, 'عدم تطابق|تتجاوز'):
            bad.action_confirm()
        bad.action_cancel()
        rep = self.mk_repl(old, [{'amount': 40000, 'allocs': [(ob, 40000)]}])
        self.assertEqual((rep.old_alt_total, rep.old_moved_total, rep.difference), (60000, 40000, 0))
        rep.action_confirm()
        self.flush()
        rep.invalidate_recordset()
        self.assertEqual((rep.old_alt_total, rep.old_moved_total, rep.new_total, rep.difference),
                         (60000, 40000, 40000, 0), 'الموازنة تبقى ثابتة بعد التنفيذ')
        self.assertEqual(old.state, 'replaced')
        self.assertEqual(old.alt_settled_total, 60000, 'السداد البديل يبقى على الشيك القديم')
        new = rep.result_new_ids
        self.assertEqual(new.amount, 40000)
        self.assertEqual(ob.alt_settled, 60000)
        self.assertEqual(ob.coverage_active, 40000)
        self.assertEqual(ob.amount_open, 40000)
        self.assertEqual(ob.amount_uncovered, 0)

    # ── فرق القيمة يحتاج قرارًا ومعتمدًا ─────────────────────────
    def test_05_difference_needs_decision(self):
        ob = self.mk_ob(amount=100000)
        old = self.mk_open(allocs=[(ob, 100000)])
        rep = self.mk_repl(old, [{'amount': 110000, 'allocs': [(ob, 100000)]}])
        self.assertEqual(rep.difference, 10000)
        with self.fails(UserError, 'قرار معالجة الفرق'):
            rep.action_confirm()
        rep.difference_note = 'غرامة تأخير 10,000 محتسبة على الشيك الجديد'
        rep.action_confirm()
        self.flush()
        self.assertEqual(rep.state, 'done')
        rep.invalidate_recordset()
        self.assertEqual((rep.old_moved_total, rep.new_total, rep.difference), (100000, 110000, 10000))
        self.assertEqual(rep.result_new_ids.unallocated_amount, 10000)

    def test_06_difference_accountant_forbidden(self):
        ob = self.mk_ob(amount=100000)
        old = self.mk_open(allocs=[(ob, 100000)])
        rep = self.mk_repl(old, [{'amount': 110000, 'allocs': [(ob, 100000)]}], difference_note='غرامة متفق عليها')
        with self.fails(AccessError):
            rep.with_user(self.users['accountant']).action_confirm()
        self.assertEqual(rep.state, 'draft')
        rep.action_confirm()                       # المعتمد المالي ينفّذ
        self.assertEqual(rep.state, 'done')

    # ── قيود الشيك القديم ────────────────────────────────────────
    def test_07_old_cheque_guards(self):
        ob = self.mk_ob(amount=100000)
        at_bank = self.mk_open(allocs=[(ob, 100000)])
        self.present(at_bank)
        rep = self.mk_repl(at_bank, [{'amount': 100000, 'allocs': [(ob, 100000)]}])
        with self.fails(UserError, 'قيد التحصيل|ليس في عهدة'):
            rep.action_confirm()
        rep.action_cancel()
        # بعد الرفض والأصل لدى البنك: يجب استرداده أولًا
        self.reject(at_bank)
        rep2 = self.mk_repl(at_bank, [{'amount': 100000, 'allocs': [(ob, 100000)]}])
        with self.fails(UserError, 'عهدة'):
            rep2.action_confirm()
        rep2.action_cancel()
        # الضمان لا يُستبدل
        g = self.mk_cheque(purpose='guarantee', guarantee_note='ضمان')
        g.action_approve_receipt()
        rep3 = self.mk_repl(g, [{'amount': 100000}])
        with self.fails(UserError, 'الضمان'):
            rep3.action_confirm()
        # لا يدخل شيك في مسودتين
        ob2 = self.mk_ob(amount=1000)
        c = self.mk_open(amount=1000, allocs=[(ob2, 1000)])
        r1 = self.mk_repl(c, [{'amount': 1000, 'allocs': [(ob2, 1000)]}])
        r2 = self.mk_repl(c, [{'amount': 1000, 'allocs': [(ob2, 1000)]}])
        with self.fails(UserError, 'مسودة آخر'):
            r2.action_confirm()
        r2.action_cancel()
        r1.action_confirm()
        self.assertEqual(c.state, 'replaced')
        # عميل مختلف
        other = self.mk_open(amount=1000, partner=self.cust2)
        r3 = self.mk_repl(other, [{'amount': 1000}], partner=self.cust)
        with self.fails(UserError, 'نفس الطرف'):
            r3.action_confirm()

    # ── التطابق على كل التزام ─────────────────────────────────────
    def test_08_per_obligation_match(self):
        ob1 = self.mk_ob(amount=60000, desc='1')
        ob2 = self.mk_ob(amount=40000, desc='2')
        old = self.mk_open(allocs=[(ob1, 60000), (ob2, 40000)])
        rep = self.mk_repl(old, [{'amount': 100000, 'allocs': [(ob1, 70000), (ob2, 30000)]}])
        with self.fails(UserError, 'عدم تطابق'):
            rep.action_confirm()

    def test_09_auto_allocate(self):
        ob1 = self.mk_ob(amount=60000, desc='1', days=10)
        ob2 = self.mk_ob(amount=40000, desc='2', days=40)
        old = self.mk_open(allocs=[(ob1, 60000), (ob2, 40000)])
        rep = self.mk_repl(old, [{'amount': 50000, 'date_offset': 10}, {'amount': 50000, 'date_offset': 20}])
        rep.action_auto_allocate()
        tot = {}
        for line in rep.new_line_ids:
            for al in line.alloc_ids:
                tot[al.obligation_id] = tot.get(al.obligation_id, 0) + al.amount
        self.assertEqual(tot, {ob1: 60000, ob2: 40000})
        rep.action_confirm()
        self.flush()
        self.assertEqual((ob1.coverage_active, ob2.coverage_active), (60000, 40000))

    # ── استبدال شيك صادر ──────────────────────────────────────────
    def test_10_outgoing_replacement(self):
        sob = self.mk_ob(partner=self.supplier, direction='payable', amount=50000)
        old = self.deliver_out(self.mk_out(allocs=[(sob, 50000)]))
        rep = self.mk_repl(old, [{'amount': 50000, 'allocs': [(sob, 50000)]}], direction='out')
        rep.action_confirm()
        self.flush()
        self.assertEqual(old.state, 'replaced')
        self.assertEqual(old.follow_up, 'recovery', 'الأصل لدى المورد: يلزم استرداده')
        new = rep.result_new_ids
        self.assertEqual((new.direction, new.state), ('out', 'draft'))
        self.assertEqual(sob.coverage_active, 0, 'الجديد مسودة حتى يُعتمد')
        new.write({'book_id': self._book.id})        # يختار المحاسب دفتر الشركة قبل الاعتماد
        new.action_approve_issue()
        self.flush()
        self.assertEqual(sob.coverage_active, 50000)
        self.assertEqual(sob.amount_open, 50000)

    def test_11_sod(self):
        self.settings.segregation_of_duties = True
        ob = self.mk_ob(amount=1000)
        # الاعتماد الذاتي ممنوع عند تفعيل الفصل: يعتمده مستخدم آخر
        approver = self._mk_user('chq_ap2', 'octa_cheque_management.group_cheque_approver')
        old = self.mk_cheque(amount=1000, allocs=[(ob, 1000)])
        old.with_user(approver).action_approve_receipt()
        self.flush()
        rep = self.mk_repl(old, [{'amount': 1000, 'allocs': [(ob, 1000)]}])
        with self.fails(UserError, 'فصل المهام'):
            rep.action_confirm()
        rep.with_user(approver).action_confirm()
        self.flush()
        new = rep.result_new_ids
        self.assertEqual(new.state, 'open', 'الاستبدال يعتمد الجديد ضمن فصل المهام المطبق على الاستبدال نفسه')
