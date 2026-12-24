# -*- coding: utf-8 -*-
"""اختبارات التظهير: نفس الورقة تنتقل للمورد، ونتائج التظهير الثلاث، والسداد الثلاثي."""
from odoo import Command
from odoo.exceptions import UserError, ValidationError, AccessError
from odoo.tests import tagged

from .common import ChequeCase


@tagged('post_install', '-at_install', 'octa_cheque')
class TestEndorsement(ChequeCase):

    def _setup(self, amount=100000.0):
        self.c_ob = self.mk_ob(amount=amount, desc='قسط عميل')
        self.s_ob = self.mk_ob(partner=self.supplier, direction='payable', amount=amount, desc='مستحق مورد')
        self.ch = self.mk_open(amount=amount, allocs=[(self.c_ob, amount)])
        return self.ch

    # ── التظهير ينقل نفس الورقة ────────────────────────────────────
    def test_01_endorse_moves_same_paper(self):
        ch = self._setup()
        n_before = self.Cheque.search_count([])
        e = self.endorse(ch, self.supplier, [(self.s_ob, 100000)])
        self.assertEqual(self.Cheque.search_count([]), n_before, 'التظهير لا ينشئ شيكًا جديدًا')
        self.assertEqual(e.state, 'delivered')
        self.assertEqual((ch.custody_type, ch.custody_partner_id), ('supplier', self.supplier))
        self.assertEqual(ch.state, 'open')
        self.assertEqual(ch.endorsement_state, 'active')
        self.assertEqual(ch.endorsee_id, self.supplier)
        self.assertEqual(ch.endorsed_allocated, 100000)
        # القسط على العميل ما زال مفتوحًا، ومستحق المورد مفتوح ومغطى
        self.assertEqual(self.c_ob.amount_open, 100000)
        self.assertEqual(self.c_ob.coverage_active, 100000)
        self.assertEqual(self.s_ob.amount_open, 100000)
        self.assertEqual(self.s_ob.coverage_active, 100000)
        self.assertEqual(ch.forecast_in, 0, 'المظهَّر ليس تدفقًا واردًا للشركة')
        evs = self.events(ch)
        self.assertIn('endorsed', evs)
        # لا تقديم ولا بنك ولا رد للعميل أثناء التظهير
        with self.assertRaises(UserError):
            self.present(ch)
        with self.assertRaises(UserError):
            ch._do_return_customer(date=self.today)
        with self.assertRaises(UserError):
            ch._do_bank_keep(bank=self.bank_mine)
        # لا تظهير مرتين
        with self.assertRaises(UserError):
            self.endorse(ch, self.supplier2, [(self.mk_ob(partner=self.supplier2, direction='payable',
                                                          amount=100000), 100000)])

    # ── 1) المورد حصّل ─────────────────────────────────────────────
    def test_02_supplier_collected(self):
        ch = self._setup()
        e = self.endorse(ch, self.supplier, [(self.s_ob, 100000)])
        with self.assertRaises(UserError):
            ch._do_endorsement_collected(date=self.d(-1), ref='إيصال المورد 77')      # قبل التسليم
        ch._do_endorsement_collected(date=self.d(2), ref='إيصال المورد 77')
        self.flush()
        self.assertEqual(ch.state, 'collected')
        self.assertEqual(e.state, 'collected')
        self.assertEqual(ch.endorsement_state, 'collected')
        self.assertEqual((self.c_ob.state, self.s_ob.state), ('closed', 'closed'))
        self.assertEqual(self.c_ob.collected_by_cheque, 100000)
        self.assertEqual(self.s_ob.collected_by_cheque, 100000)
        att = ch.attempt_ids
        self.assertEqual((att.kind, att.state), ('supplier', 'collected'))
        self.assertEqual(self.Cheque.search_count([('cheque_number', '=', ch.cheque_number)]), 1)

    # ── 2) المورد رد الشيك قبل التقديم ─────────────────────────────
    def test_03_supplier_returned_before_presenting(self):
        ch = self._setup()
        self.endorse(ch, self.supplier, [(self.s_ob, 100000)])
        ch._do_endorsement_returned(date=self.d(1), location=self.loc2, reason='المورد رفض التعامل بالشيك')
        self.flush()
        self.assertEqual((ch.state, ch.custody_type, ch.location_id), ('open', 'company', self.loc2))
        self.assertEqual(ch.endorsement_state, 'none')
        self.assertEqual(self.s_ob.coverage_active, 0)
        self.assertEqual(self.s_ob.amount_open, 100000)
        self.assertEqual(self.s_ob.amount_uncovered, 100000)
        self.assertEqual(self.c_ob.coverage_active, 100000, 'تخصيص العميل لم يتغير')
        self.assertEqual(ch.endorsement_ids.state, 'returned')
        # يمكن الآن تقديمه للبنك أو تظهيره لمورد آخر
        s2_ob = self.mk_ob(partner=self.supplier2, direction='payable', amount=100000)
        self.endorse(ch, self.supplier2, [(s2_ob, 100000)])
        self.assertEqual(ch.endorsee_id, self.supplier2)

    # ── 3) رفض بعد التظهير وعودة الأصل ─────────────────────────────
    def test_04_bounced_then_paper_back(self):
        ch = self._setup()
        self.endorse(ch, self.supplier, [(self.s_ob, 100000)])
        with self.assertRaises(UserError):
            ch._do_endorsement_bounced(date=self.d(1), reason_text='')
        ch._do_endorsement_bounced(date=self.d(1), reason_text='حساب مغلق', ref='خطاب البنك')
        self.flush()
        self.assertEqual(ch.state, 'rejected')
        self.assertEqual(ch.custody_type, 'supplier', 'الأصل ما زال لدى المورد')
        self.assertEqual(ch.follow_up, 'recovery')
        self.assertEqual(ch.endorsement_ids.state, 'bounced')
        self.assertEqual(self.s_ob.amount_open, 100000)
        # لا نقل عهدة من خارج الإجراء
        with self.assertRaises(UserError):
            ch._do_return_customer(date=self.today)
        ch._do_endorsement_paper_back(date=self.d(3), location=self.loc)
        self.flush()
        self.assertEqual((ch.state, ch.custody_type), ('rejected', 'company'))
        self.assertEqual(ch.follow_up, 'none')
        self.assertEqual(self.s_ob.coverage_active, 0)
        self.assertEqual(self.s_ob.rejected_unsettled, 0)
        self.assertEqual(self.c_ob.rejected_unsettled, 100000, 'يعود الرفض على قسط العميل')
        self.assertEqual(ch.allocation_ids.filtered(lambda a: a.direction == 'payable').mapped('state'),
                         ['released'])
        # يعاد تقديمه للبنك بعد استرداده
        self.present(ch)
        self.collect(ch)
        self.assertEqual(self.c_ob.state, 'closed')
        self.assertEqual(self.s_ob.state, 'open', 'مستحق المورد يبقى مفتوحًا ويحتاج تسوية أخرى')

    # ── 4) سداد ثلاثي مباشر بعد الرفض ──────────────────────────────
    def test_05_tripartite_after_bounce(self):
        ch = self._setup()
        self.endorse(ch, self.supplier, [(self.s_ob, 100000)])
        ch._do_endorsement_bounced(date=self.d(1), reason_text='رصيد غير كافٍ')
        self.flush()
        ra = ch.allocation_ids.filtered(lambda a: a.direction == 'receivable')
        pa = ch.allocation_ids.filtered(lambda a: a.direction == 'payable')
        Alt = self.env['octa.cheque.alt.settlement']
        # يتطلب تخصيصًا مقابلًا من جهة المورد
        with self.fails(UserError, 'مقابل'):
            Alt.create({'cheque_id': ch.id, 'kind': 'tripartite', 'date': self.d(2),
                        'line_ids': [Command.create({'allocation_id': ra.id, 'amount': 1000})]}).action_confirm()
        # لا يتجاوز غير المسدد من الطرف المقابل
        s = Alt.create({
            'cheque_id': ch.id, 'kind': 'tripartite', 'date': self.d(2), 'memo': 'إيصال تحويل العميل للمورد 15',
            'line_ids': [Command.create({'allocation_id': ra.id, 'counter_allocation_id': pa.id,
                                         'amount': 100000})]})
        s.action_confirm()
        self.flush()
        self.assertEqual(s.state, 'done')
        self.assertEqual(ch.state, 'rejected', 'السداد البديل لا يمحو الرفض')
        self.assertEqual(ch.custody_type, 'supplier', 'ولا يغلق العهدة')
        self.assertEqual((self.c_ob.state, self.s_ob.state), ('closed', 'closed'))
        self.assertEqual(pa.alt_settled_amount, 100000)
        self.assertEqual(ra.alt_settled_amount, 100000)
        self.assertEqual(ch.follow_up, 'recovery', 'ما زال الأصل لدى المورد ويجب استرداده')
        # استرداد الأصل بعد السداد: لا إعادة تخصيص ولا مطالبة
        ch._do_endorsement_paper_back(date=self.d(4), location=self.loc)
        self.flush()
        self.assertEqual(ch.follow_up, 'none')
        self.assertEqual(self.s_ob.state, 'closed')
        self.assertEqual(pa.state, 'active', 'التخصيص المسدد بديلًا يبقى أثرًا تاريخيًا')

    # ── تظهير بزيادة / نقص عن مستحق المورد ──────────────────────────
    def test_06_excess_policy(self):
        ch = self._setup()
        small = self.mk_ob(partner=self.supplier, direction='payable', amount=60000, desc='جزء')
        # الافتراضي: منع
        with self.fails(UserError, 'تمنع التظهير'):
            self.endorse(ch, self.supplier, [(small, 60000)])
        # الزيادة عن قيمة الشيك ممنوعة دائمًا (لا تقسيم جزئي للورقة)
        big = self.mk_ob(partner=self.supplier, direction='payable', amount=150000, desc='كبير')
        with self.fails(UserError, 'يتجاوز قيمة الشيك'):
            self.endorse(ch, self.supplier, [(big, 150000)])
        # السماح بقرار معتمد
        self.settings.endorsement_excess_policy = 'allow'
        with self.fails(UserError, 'قرار معالجة الزيادة'):
            self.endorse(ch, self.supplier, [(small, 60000)])
        with self.fails(AccessError):
            self.endorse(ch, self.supplier, [(small, 60000)], user=self.users['accountant'],
                         excess_note='رصيد دائن للمورد')
        e = self.endorse(ch, self.supplier, [(small, 60000)], excess_note='رصيد دائن للمورد 40,000')
        self.assertEqual(e.excess_amount, 40000)
        self.assertEqual(ch.endorsed_allocated, 60000)

    # ── قيود التظهير ────────────────────────────────────────────────
    def test_07_endorse_guards(self):
        ch = self._setup()
        # لا تظهير للساحب نفسه
        own = self.mk_ob(partner=self.cust, direction='payable', amount=100000)
        with self.fails(ValidationError, 'ساحبه'):
            self.endorse(ch, self.cust, [(own, 100000)])
        # التزام مورد آخر
        other = self.mk_ob(partner=self.supplier2, direction='payable', amount=100000)
        with self.fails(UserError, 'وليس المورد'):
            self.endorse(ch, self.supplier, [(other, 100000)])
        # التزام قبض بدل دفع
        with self.fails(UserError, 'ليس مستحق دفع'):
            self.endorse(ch, self.supplier, [(self.mk_ob(partner=self.supplier, amount=100000), 100000)])
        # شيك لدى البنك
        bank_ch = self.mk_open()
        self.present(bank_ch)
        sob = self.mk_ob(partner=self.supplier, direction='payable', amount=100000)
        with self.fails(UserError):
            self.endorse(bank_ch, self.supplier, [(sob, 100000)])
        # شيك مقيَّد التداول يحتاج قرار مراجعة
        restricted = self.mk_open(payee_restricted=True)
        sob2 = self.mk_ob(partner=self.supplier, direction='payable', amount=100000)
        with self.fails(UserError, 'مقيَّد التداول'):
            self.endorse(restricted, self.supplier, [(sob2, 100000)])
        e = self.endorse(restricted, self.supplier, [(sob2, 100000)], restricted_note='راجعنا المستفيد الأول')
        self.assertEqual(e.state, 'delivered')
        # شيك الضمان لا يُظهَّر
        g = self.mk_cheque(purpose='guarantee', guarantee_note='ضمان')
        g.action_approve_receipt()
        sob3 = self.mk_ob(partner=self.supplier, direction='payable', amount=100000)
        with self.fails(UserError):
            self.endorse(g, self.supplier, [(sob3, 100000)])

    # ── مسودة تظهير لا تؤثر ────────────────────────────────────────
    def test_08_draft_endorsement_has_no_effect(self):
        ch = self._setup()
        e = self.env['octa.cheque.endorsement'].create({
            'cheque_id': ch.id, 'supplier_id': self.supplier.id,
            'line_ids': [Command.create({'obligation_id': self.s_ob.id, 'amount': 100000})]})
        self.assertEqual((ch.custody_type, ch.endorsement_state), ('company', 'none'))
        self.assertEqual(self.s_ob.coverage_active, 0)
        e.action_cancel_draft()
        self.assertEqual(e.state, 'cancelled')
        self.assertEqual((ch.custody_type, ch.endorsement_state), ('company', 'none'))

    # ── تأكيد المورد للتحصيل يلزمه دليل ومصدر (§10) ──────────────────
    def test_09_supplier_collection_needs_evidence_and_a_source(self):
        ch = self._setup()
        e = self.endorse(ch, self.supplier, [(self.s_ob, 100000)])
        for blank in ('', '   ', None):
            with self.fails(UserError, 'مرجع/إيصال المورد'):
                ch._do_endorsement_collected(date=self.d(2), ref=blank)
        self.flush()
        # المحاولات المرفوضة لا تترك أثرًا: الورقة عند المورد والتظهير قائم والتحصيل صفر
        self.assertEqual((ch.state, ch.endorsement_state, e.state), ('open', 'active', 'delivered'))
        self.assertFalse(ch.attempt_ids.filtered(lambda a: a.kind == 'supplier'))
        self.assertEqual(self.c_ob.collected_by_cheque, 0)
        self.assertEqual(self.s_ob.collected_by_cheque, 0)
        self.assertNotIn('endorsement_collected', self.events(ch))
        # مستند مرفق يكفي بدل المرجع المكتوب
        att = self.env['ir.attachment'].create({
            'name': 'إيصال المورد.txt', 'raw': b'receipt', 'res_model': 'octa.cheque', 'res_id': ch.id})
        ch._do_endorsement_collected(date=self.d(2), attachments=att)
        self.flush()
        self.assertEqual((ch.state, e.state), ('collected', 'collected'))
        self.assertEqual(self.c_ob.collected_by_cheque, 100000)
        self.assertIn('endorsement_collected', self.events(ch))
        # التحصيل لدى المورد ليس إيداعًا في بنك الشركة
        self.assertEqual(ch.attempt_ids.filtered(lambda a: a.kind == 'supplier').mapped('state'), ['collected'])
        self.assertFalse(ch.attempt_ids.filtered(lambda a: a.kind != 'supplier'))

    # ── سداد العميل للمورد مباشرة يلزمه وثيقة ولا يتكرر (§10، §20-13) ─────
    def test_10_direct_payment_to_the_supplier_needs_a_document_and_never_settles_twice(self):
        ch = self._setup()
        self.endorse(ch, self.supplier, [(self.s_ob, 100000)])
        ch._do_endorsement_bounced(date=self.d(1), reason_text='رصيد غير كافٍ')
        self.flush()
        ra = ch.allocation_ids.filtered(lambda a: a.direction == 'receivable')
        pa = ch.allocation_ids.filtered(lambda a: a.direction == 'payable')
        Alt = self.env['octa.cheque.alt.settlement']

        def vals(amount, **kw):
            return {'cheque_id': ch.id, 'kind': 'tripartite', 'date': self.d(2), **kw,
                    'line_ids': [Command.create({'allocation_id': ra.id, 'counter_allocation_id': pa.id,
                                                 'amount': amount})]}

        # بلا مرجع ولا ملاحظة ولا مرفق: يُرفض ولا يترك أثرًا على الطرفين
        for blank in ({}, {'memo': '   '}, {'note': ' '}):
            s = Alt.create(vals(40000, **blank))
            with self.fails(UserError, 'وثيقة'):
                s.action_confirm()
            self.assertEqual(s.state, 'draft')
        self.flush()
        self.assertEqual((ra.alt_settled_amount, pa.alt_settled_amount), (0, 0))
        self.assertEqual((self.c_ob.alt_settled, self.s_ob.alt_settled), (0, 0))
        # مرفق وحده يكفي
        att = self.env['ir.attachment'].create({'name': 'سند التحويل.txt', 'raw': b'transfer'})
        s1 = Alt.create(vals(40000, attachment_ids=[Command.set(att.ids)]))
        s1.action_confirm()
        # ومرجع مكتوب وحده يكفي للباقي
        s2 = Alt.create(vals(60000, memo='إيصال المورد 88'))
        s2.action_confirm()
        self.flush()
        self.assertEqual((s1.state, s2.state), ('done', 'done'))
        # الطرفان سُويا مرة واحدة لا مرتين: لا تتجاوز التسوية قيمة أي من التخصيصين
        self.assertEqual((ra.alt_settled_amount, pa.alt_settled_amount), (100000, 100000))
        self.assertEqual((self.c_ob.alt_settled, self.s_ob.alt_settled), (100000, 100000))
        with self.fails(UserError, 'يتجاوز'):
            Alt.create(vals(1000, memo='مرة ثانية')).action_confirm()
        self.assertEqual(ch.state, 'rejected', 'السداد المباشر لا يمحو الرفض')
        self.assertEqual(ch.follow_up, 'recovery', 'والورقة لدى المورد تبقى للاسترداد')
