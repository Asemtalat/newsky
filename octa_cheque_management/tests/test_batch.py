# -*- coding: utf-8 -*-
"""محضر استلام مجموعة شيكات: أرقام غير متتابعة وبنوك مختلفة، شيك لعدة أقساط وعدة شيكات لقسط، طرف ثالث،
استلام جزئي، اقتراح بلا شيكات، واستيراد CSV/XLSX بمعاينة. الاستلام ليس تحصيلًا وتاريخ الشيك لا يغيّر القسط."""
import base64
import io

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import ChequeCase


@tagged('post_install', '-at_install', 'octa_cheque')
class TestReceiptBatch(ChequeCase):

    # ── مساعدات ──────────────────────────────────────────────────────
    def mk_batch(self, partner=None, **kw):
        vals = {'partner_id': (partner or self.cust).id, 'location_id': self.loc.id}
        vals.update(kw)
        return self.env['octa.cheque.receipt.batch'].create(vals)

    def mk_line(self, batch, number, amount, allocs=(), date_offset=10, bank=None, account=None, **kw):
        self._n += 1
        vals = {
            'batch_id': batch.id, 'cheque_number': number, 'cheque_date': self.d(date_offset), 'amount': amount,
            'drawee_bank_id': (bank or self.bank_a).id, 'drawer_account_no': account or '6%07d' % self._n,
            'alloc_ids': [Command.create({'obligation_id': ob.id, 'amount': amt}) for ob, amt in allocs],
        }
        vals.update(kw)
        return self.env['octa.cheque.receipt.batch.line'].create(vals)

    def suggest(self, batch, **vals):
        return self.env['octa.cheque.receipt.suggest'].with_context(default_batch_id=batch.id).create(
            dict(vals, batch_id=batch.id))

    def paste_import(self, batch, text, **kw):
        imp = self.env['octa.cheque.receipt.import'].create(
            dict({'batch_id': batch.id, 'source': 'paste', 'pasted_text': text}, **kw))
        imp.action_preview()
        return imp

    # ── مجموعة عميل واحدة ────────────────────────────────────────────
    def test_01_group_with_non_sequential_numbers_and_different_banks(self):
        ob1 = self.mk_ob(amount=100000, days=10, desc='قسط 1')
        ob2 = self.mk_ob(amount=150000, days=40, desc='قسط 2')
        ob3 = self.mk_ob(amount=50000, days=70, desc='قسط 3')
        b = self.mk_batch()
        self.mk_line(b, '000451', 100000, [(ob1, 100000)], bank=self.bank_a)
        self.mk_line(b, '000457', 120000, [(ob2, 120000)], bank=self.bank_b, date_offset=40)
        self.mk_line(b, '884210', 80000, [(ob2, 30000), (ob3, 50000)], bank=self.bank_a, date_offset=70)
        self.assertEqual((b.state, set(b.line_ids.mapped('state'))), ('draft', {'entered'}))
        b.action_receive()
        self.flush()
        self.assertEqual((b.state, b.received_count, b.pending_count), ('done', 3, 0))
        self.assertEqual(b.received_total, 300000)
        chs = b.cheque_ids
        self.assertEqual(sorted(chs.mapped('cheque_number')), ['000451', '000457', '884210'])
        self.assertEqual((set(chs.mapped('state')), set(chs.mapped('direction'))), ({'open'}, {'in'}))
        self.assertEqual(chs.mapped('drawee_bank_id'), self.bank_a | self.bank_b)
        self.assertEqual(len(chs.filtered(lambda c: len(c.allocation_ids) == 2)), 1, 'شيك واحد لقسطين')
        # الاستلام ليس تحصيلًا
        for ob in (ob1, ob2, ob3):
            self.assertEqual((ob.collected_actual, ob.collected_by_cheque, ob.amount_uncovered), (0, 0, 0))
            self.assertEqual(ob.state, 'open')
        self.assertEqual((ob2.coverage_active, ob3.coverage_active), (150000, 50000))

    def test_02_several_cheques_one_installment_partial_allocation_and_overcoverage_blocked(self):
        ob = self.mk_ob(amount=100000)
        b = self.mk_batch()
        self.mk_line(b, '100001', 40000, [(ob, 40000)])
        self.mk_line(b, '100002', 40000, [(ob, 40000)])
        l3 = self.mk_line(b, '100003', 20000, [(ob, 10000)])
        self.assertEqual(l3.difference, 10000)
        errors, warnings = b._collect_issues(b.line_ids)
        self.assertFalse(errors)
        self.assertTrue([w for w in warnings if 'غير مخصص' in w], warnings)
        b.action_receive()
        self.flush()
        self.assertEqual((ob.coverage_active, ob.amount_uncovered), (90000, 10000))
        ch3 = b.cheque_ids.filtered(lambda c: c.cheque_number == '100003')
        self.assertEqual((ch3.amount, sum(ch3.allocation_ids.mapped('amount'))), (20000, 10000))
        # تغطية زائدة: المطلوب 20000 والمتاح 10000
        b2 = self.mk_batch()
        self.mk_line(b2, '100004', 20000, [(ob, 20000)])
        with self.fails(UserError, 'المتاح'):
            b2.action_receive()
        self.assertEqual((b2.received_count, ob.coverage_active), (0, 90000))

    def test_03_third_party_drawer_needs_delivery_proof(self):
        ob = self.mk_ob(amount=50000)
        b = self.mk_batch()
        line = self.mk_line(b, '300001', 50000, [(ob, 50000)], drawer_name='شركة الجار للتجارة')
        self.assertTrue(line.is_third_party)
        with self.fails(UserError, 'إثبات التسليم'):
            b.action_receive()
        b.delivery_note = 'سلّمها مندوب الجار بتفويض مكتوب'
        b.action_receive()
        self.assertEqual((b.state, b.cheque_ids.drawer_name), ('done', 'شركة الجار للتجارة'))

    def test_04_duplicates_inside_the_batch_and_with_live_cheques(self):
        ob = self.mk_ob(amount=100000)
        b = self.mk_batch()
        self.mk_line(b, '400001', 30000, [(ob, 30000)], account='7000001')
        self.mk_line(b, '400001', 30000, [(ob, 30000)], account='7000001')
        with self.fails(UserError, 'مكرر داخل نفس المحضر'):
            b.action_receive()
        b.line_ids[1].unlink()
        b.action_receive()
        self.flush()
        self.assertEqual(len(b.cheque_ids), 1)
        b2 = self.mk_batch()
        self.mk_line(b2, '400001', 30000, [(ob, 30000)], account='7000001')
        with self.fails(UserError, 'مكرر مع شيك قائم'):
            b2.action_receive()

    def test_05_partial_receipt_close_remaining_and_cancel(self):
        obs = [self.mk_ob(amount=50000, days=10 * i) for i in range(1, 4)]
        b = self.mk_batch()
        l1 = self.mk_line(b, '500001', 50000, [(obs[0], 50000)])
        Line = self.env['octa.cheque.receipt.batch.line']
        s1, s2 = (Line.create({
            'batch_id': b.id, 'amount': 50000, 'cheque_date': self.d(20 + i),
            'alloc_ids': [Command.create({'obligation_id': obs[i].id, 'amount': 50000, 'suggested': True})],
        }) for i in (1, 2))
        self.assertEqual((l1.state, s1.state, s2.state), ('entered', 'suggested', 'suggested'))
        b.action_receive()
        self.flush()
        self.assertEqual((b.state, b.received_count, b.suggested_count), ('partial', 1, 2))
        with self.fails(UserError, 'استُلم منه شيكات'):
            b.action_cancel()
        s1.write({'cheque_number': '500002', 'drawee_bank_id': self.bank_b.id, 'drawer_account_no': '5000002'})
        b.action_receive()
        self.flush()
        self.assertEqual((b.state, b.received_count, b.suggested_count), ('partial', 2, 1))
        b.action_close_remaining()
        self.flush()
        self.assertEqual((b.state, s2.state), ('done', 'cancelled'))
        self.assertEqual(obs[2].coverage_active, 0, 'لم تصل ورقته فلا يُعدّ مغطًّى')
        b2 = self.mk_batch()
        self.mk_line(b2, '500009', 50000, [(obs[2], 50000)])
        b2.action_cancel()
        self.flush()
        self.assertEqual(b2.state, 'cancelled')
        with self.fails(UserError, 'ملغى'):
            self.mk_line(b2, '500010', 1000)

    def test_06_guarantee_lines(self):
        ob = self.mk_ob(amount=50000)
        b = self.mk_batch()
        self.mk_line(b, '600001', 50000, purpose='guarantee')
        with self.fails(UserError, 'بيان سبب'):
            b.action_receive()
        b.line_ids.write({'guarantee_note': 'ضمان تنفيذ العقد'})
        b.action_receive()
        self.flush()
        ch = b.cheque_ids
        self.assertEqual((ch.purpose, ch.state, len(ch.allocation_ids)), ('guarantee', 'open', 0))
        self.assertEqual((ob.coverage_active, ob.collected_actual), (0, 0), 'الضمان لا يسدد التزامًا')
        b2 = self.mk_batch()
        self.mk_line(b2, '600002', 50000, [(ob, 50000)], purpose='guarantee', guarantee_note='ضمان')
        with self.fails(UserError, 'لا يُخصَّص'):
            b2.action_receive()

    def test_07_other_customer_obligation_is_refused_at_receipt(self):
        other = self.mk_ob(partner=self.cust2, amount=50000)
        b = self.mk_batch()
        # الحماية على السيرفر عند إدخال السطر نفسه (لا تنتظر تأكيد الاستلام)
        with self.fails(ValidationError, 'يخص عميلًا آخر'):
            self.mk_line(b, '700001', 50000, [(other, 50000)])
        self.assertEqual((len(b.line_ids), other.coverage_active), (0, 0))

    # ── الاقتراح ─────────────────────────────────────────────────────
    def test_08_suggest_filters_and_never_creates_cheques(self):
        near = self.mk_ob(amount=100000, days=10, desc='قسط قريب')
        far = self.mk_ob(amount=100000, days=100, desc='قسط بعيد')
        self.mk_ob(partner=self.cust2, amount=100000, days=10, desc='عميل آخر')
        b = self.mk_batch()
        sug = self.suggest(b)
        self.assertEqual(sug.line_ids.obligation_id, near | far, 'التزامات هذا العميل فقط')
        sug.date_to = self.d(30)
        self.assertEqual(sug.line_ids.obligation_id, near)
        sug.date_to = False
        sug.line_ids[0].amount = 999999
        with self.fails(UserError, 'يتجاوز المتبقي'):
            sug.action_add()
        sug.line_ids[0].amount = 100000
        sug.action_add()
        self.assertEqual((len(b.line_ids), set(b.line_ids.mapped('state'))), (2, {'suggested'}))
        self.assertFalse(self.Cheque.search([('receipt_batch_id', '=', b.id)]), 'الاقتراح لا ينشئ شيكات')
        self.assertEqual((near.due_date, far.due_date), (self.d(10), self.d(100)), 'لا يعدّل تواريخ الأقساط')
        # اقتراح ثانٍ لا يكرر المقترح فعلًا
        self.assertFalse(self.suggest(b).line_ids)

    def test_09_suggest_single_paper_for_all_installments(self):
        self.mk_ob(amount=100000, days=10)
        self.mk_ob(amount=100000, days=100)
        b = self.mk_batch()
        self.suggest(b, grouping='single').action_add()
        self.assertEqual(len(b.line_ids), 1)
        line = b.line_ids
        self.assertEqual((line.amount, line.cheque_date, len(line.alloc_ids)), (200000, self.d(100), 2))

    # ── كشف الفروق ───────────────────────────────────────────────────
    def test_10_difference_report_and_dates_never_change(self):
        ob1 = self.mk_ob(amount=100000, days=10, desc='قسط أ')
        ob2 = self.mk_ob(amount=100000, days=40, desc='قسط ب')
        b = self.mk_batch()
        b.scope_obligation_ids = [Command.set((ob1 | ob2).ids)]
        # شيك تاريخه بعد القسط بـ 20 يومًا ويغطي نصفه فقط
        line = self.mk_line(b, '101010', 50000, [(ob1, 50000)], date_offset=30)
        errors, warnings = b._collect_issues(line)
        self.assertFalse(errors)
        self.assertTrue([w for w in warnings if 'لن يُعدَّل القسط' in w], warnings)
        html = b.diff_html
        self.assertIn(ob1.name, html)
        self.assertIn(ob2.name, html, 'القسط الثاني بلا ورقة يظهر ضمن النواقص')
        b.action_receive()
        self.flush()
        self.assertEqual((ob1.due_date, ob2.due_date), (self.d(10), self.d(40)))
        self.assertEqual(ob1.amount_uncovered, 50000)

    # ── الاستيراد ────────────────────────────────────────────────────
    def test_11_import_paste_preview_apply_and_same_content_once(self):
        ob1 = self.mk_ob(amount=100000, days=10, desc='قسط رقم واحد')
        ob2 = self.mk_ob(amount=100000, days=40, desc='قسط رقم اثنين')
        b = self.mk_batch()
        head = 'رقم الشيك,تاريخ الشيك,القيمة,البنك,حساب الساحب,الالتزام,مبلغ التخصيص\n'
        bank = self.bank_a.name
        text = head + '\n'.join([
            '800001,%s,80000,%s,9000001,%s,60000' % (self.d(10), bank, ob1.id),
            '800001,%s,80000,%s,9000001,%s,20000' % (self.d(10), bank, ob2.id),   # نفس الشيك: تخصيص ثانٍ
            '800002,%s,50000,%s,9000002,,' % (self.d(40), bank),                    # بلا تخصيص: تنبيه
            '800003,تاريخ خاطئ,30000,%s,9000003,,' % bank,                          # خطأ
        ])
        imp = self.paste_import(b, text)
        self.assertEqual((imp.ok_count, imp.warn_count, imp.error_count), (1, 1, 1))
        with self.fails(UserError, 'بأخطاء'):
            imp.action_apply()
        self.assertFalse(b.line_ids)
        imp.skip_errors = True
        imp.action_apply()
        self.assertEqual(len(b.line_ids), 2)
        first = b.line_ids.filtered(lambda l: l.cheque_number == '800001')
        self.assertEqual((first.amount, len(first.alloc_ids), first.difference), (80000, 2, 0))
        self.assertEqual(self.Cheque.search_count([('receipt_batch_id', '=', b.id)]), 0, 'الاستيراد لا ينشئ شيكات')
        # نفس المحتوى لا يُستورد مرتين في المحضر
        with self.fails(UserError, 'استُورد في هذا المحضر'):
            self.paste_import(b, text)
        b.action_receive()
        self.flush()
        self.assertEqual(len(b.cheque_ids), 2)
        self.assertEqual((ob1.coverage_active, ob2.coverage_active), (60000, 20000))

    def test_12_import_xlsx_and_required_columns(self):
        try:
            import openpyxl
        except ImportError:
            self.skipTest('openpyxl غير متاح')
        ob = self.mk_ob(amount=100000, days=10, desc='قسط')
        b = self.mk_batch()
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(['رقم الشيك', 'تاريخ الشيك', 'القيمة', 'البنك', 'حساب الساحب', 'الالتزام'])
        ws.append(['000777', self.d(10), 100000, self.bank_a.name, '9000007', ob.id])
        buf = io.BytesIO()
        wb.save(buf)
        imp = self.env['octa.cheque.receipt.import'].create({
            'batch_id': b.id, 'source': 'file', 'filename': 'cheques.xlsx', 'file': base64.b64encode(buf.getvalue())})
        imp.action_preview()
        self.assertEqual(imp.error_count, 0, imp.line_ids.mapped('message'))
        imp.action_apply()
        self.assertEqual((len(b.line_ids), b.line_ids.cheque_number, len(b.line_ids.alloc_ids)), (1, '000777', 1))
        with self.fails(UserError, 'أعمدة مطلوبة ناقصة'):
            self.paste_import(self.mk_batch(), 'رقم الشيك,القيمة\n1,5')

    # ── الصلاحيات وفصل المهام ────────────────────────────────────────
    def test_13_permissions_and_separation_of_duties(self):
        ob = self.mk_ob(amount=50000)
        b = self.mk_batch()
        self.mk_line(b, '130001', 50000, [(ob, 50000)])
        with self.fails(AccessError):
            b.with_user(self.users['reader']).action_receive()
        # فصل المهام: من أنشأ المحضر لا يؤكد استلامه
        self.settings.segregation_of_duties = True
        creator = self.users['accountant']
        b2 = self.env['octa.cheque.receipt.batch'].with_user(creator).create(
            {'partner_id': self.cust.id, 'location_id': self.loc.id})
        self.env['octa.cheque.receipt.batch.line'].with_user(creator).create({
            'batch_id': b2.id, 'cheque_number': '130002', 'cheque_date': self.d(10), 'amount': 50000,
            'drawee_bank_id': self.bank_a.id, 'drawer_account_no': '1300002'})
        with self.fails(UserError, 'فصل المهام'):
            b2.with_user(creator).action_receive()
        b2.with_user(self.users['custodian']).action_receive()
        self.flush()
        self.assertEqual(b2.state, 'done')
