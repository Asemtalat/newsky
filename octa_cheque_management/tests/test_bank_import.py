# -*- coding: utf-8 -*-
"""استيراد نتائج البنك: معاينة ومطابقة صارمة واعتماد دون إعادة تطبيق."""
import base64
import io

from odoo import Command
from odoo.exceptions import UserError, AccessError
from odoo.tests import tagged

from .common import ChequeCase

HEAD = 'رقم الشيك,القيمة,النتيجة,تاريخ النتيجة,مرجع البنك,السبب,حساب الساحب\n'


@tagged('post_install', '-at_install', 'octa_cheque')
class TestBankImport(ChequeCase):

    def mk_import(self, rows, head=HEAD, **kw):
        vals = {'bank_id': self.bank_mine.id, 'source': 'paste', 'pasted_text': head + '\n'.join(rows)}
        vals.update(kw)
        return self.env['octa.cheque.bank.import'].create(vals)

    def presented(self, number, amount=100000, offset=-3, **kw):
        ch = self.mk_open(number=number, amount=amount, **kw)
        self.present(ch, offset=offset)
        return ch

    def line(self, imp, number):
        return imp.line_ids.filtered(lambda l: l.cheque_number == number)

    def test_01_preview_classifies_rows(self):
        c1 = self.presented('100001')
        c2 = self.presented('100002', 50000)
        self.presented('100003', 70000)
        imp = self.mk_import([
            '100001,100000,محصل,%s,BR-1,,' % self.d(0),
            '100002,50000,مرتد,%s,BR-2,رصيد غير كافٍ,' % self.d(0),
            '999999,10,محصل,%s,BR-3,,' % self.d(0),                       # لا شيك
            '100003,69999,محصل,%s,BR-4,,' % self.d(0),                    # قيمة مختلفة
            '100001,100000,غير معروف,%s,BR-5,,' % self.d(0),              # نتيجة خطأ
            '100003,70000,محصل,%s,BR-6,,' % self.d(5),                    # تاريخ مستقبلي
        ])
        imp.action_preview()
        self.assertEqual(imp.state, 'previewed')
        st = {l.row_no: l.status for l in imp.line_ids}
        # رقم الصف = رقمه في الملف (الصف الأول عناوين)
        self.assertEqual(st, {2: 'matched', 3: 'matched', 4: 'unmatched', 5: 'conflict', 6: 'error', 7: 'error'})
        self.assertEqual((imp.n_matched, imp.n_problem), (2, 4))
        self.assertEqual(self.line(imp, '100001')[:1].cheque_id, c1)
        self.assertTrue(all(l.selected for l in imp.line_ids if l.status == 'matched'))
        self.assertFalse(any(l.selected for l in imp.line_ids if l.status != 'matched'))
        # المعاينة لا تغيّر أي شيك
        self.assertEqual((c1.state, c2.state), ('open', 'open'))
        self.assertEqual(c1.bank_position, 'presented')

    def test_02_apply_collects_and_rejects(self):
        c1 = self.presented('100001')
        c2 = self.presented('100002', 50000)
        imp = self.mk_import([
            '100001,100000,محصل,%s,BR-1,,' % self.d(0),
            '100002,50000,مرتد,%s,BR-2,حساب مغلق,' % self.d(0)])
        imp.action_preview()
        imp.action_apply()
        self.flush()
        self.assertEqual(imp.state, 'applied')
        self.assertEqual(imp.n_applied, 2)
        self.assertEqual((c1.state, c1.collected_date), ('collected', self.d(0)))
        self.assertEqual((c2.state, c2.custody_type, c2.bank_position), ('rejected', 'bank', 'none'))
        att1, att2 = c1.attempt_ids, c2.attempt_ids
        self.assertEqual((att1.state, att1.bank_ref), ('collected', 'BR-1'))
        self.assertEqual((att2.state, att2.bank_ref, att2.reject_text), ('rejected', 'BR-2', 'حساب مغلق'))
        self.assertIn('collected', self.events(c1))

    def test_03_same_file_cannot_be_imported_twice(self):
        self.presented('100001')
        rows = ['100001,100000,محصل,%s,BR-1,,' % self.d(0)]
        imp = self.mk_import(rows)
        imp.action_preview()
        imp2 = self.mk_import(rows)
        with self.fails(UserError, 'مستورد من قبل'):
            imp2.action_preview()
        # بعد الإلغاء يمكن إعادة استخدام الملف
        imp.action_cancel()
        imp2.action_preview()
        self.assertEqual(imp2.state, 'previewed')

    def test_04_same_event_in_another_file_is_duplicate(self):
        c1 = self.presented('100001')
        self.presented('100002', 50000)
        imp = self.mk_import(['100001,100000,محصل,%s,BR-1,,' % self.d(0)])
        imp.action_preview()
        imp.action_apply()
        self.flush()
        imp2 = self.mk_import(['100001,100000,محصل,%s,BR-1,,' % self.d(0),
                               '100002,50000,محصل,%s,BR-9,,' % self.d(0)])
        imp2.action_preview()
        dup = self.line(imp2, '100001')
        self.assertEqual(dup.status, 'duplicate')
        self.assertFalse(dup.selected)
        self.assertEqual(self.line(imp2, '100002').status, 'matched')
        imp2.action_apply()
        self.flush()
        self.assertEqual(len(c1.attempt_ids), 1, 'لا إعادة تطبيق على الشيك المحصَّل')

    def test_05_duplicate_row_inside_file(self):
        self.presented('100001')
        row = '100001,100000,محصل,%s,BR-1,,' % self.d(0)
        imp = self.mk_import([row, row])
        imp.action_preview()
        self.assertEqual(sorted(l.status for l in imp.line_ids), ['duplicate', 'matched'])

    def test_06_number_alone_is_not_enough(self):
        ch = self.presented('100001', 100000)
        imp = self.mk_import(['100001,90000,محصل,%s,BR-1,,' % self.d(0)])
        imp.action_preview()
        ln = imp.line_ids
        self.assertEqual(ln.status, 'conflict')
        self.assertIn('قيمة الشيك', ln.message)
        with self.fails(UserError, 'صفوف محددة'):
            imp.action_apply()
        self.assertEqual(ch.state, 'open')

    def test_07_not_presented_here_is_unmatched(self):
        at_company = self.mk_open(number='200001')
        imp = self.mk_import(['200001,100000,محصل,%s,BR-1,,' % self.d(0)])
        imp.action_preview()
        ln = imp.line_ids
        self.assertEqual(ln.status, 'unmatched')
        self.assertIn('لا يوجد له تقديم قائم', ln.message)
        # مقدَّم لبنك آخر
        other = self.mk_open(number='200002')
        other._do_present(bank=self.bank_a, journal=self.journal, date=self.d(-2))
        self.flush()
        imp2 = self.mk_import(['200002,100000,محصل,%s,BR-1,,' % self.d(0)])
        imp2.action_preview()
        self.assertEqual(imp2.line_ids.status, 'unmatched')

    def test_08_journal_restriction(self):
        self.presented('100001')
        other_journal = self.env['account.journal'].create({
            'name': 'بنك ثانٍ', 'type': 'bank', 'code': 'BNK9', 'company_id': self.company.id})
        imp = self.mk_import(['100001,100000,محصل,%s,BR-1,,' % self.d(0)], journal_id=other_journal.id)
        imp.action_preview()
        self.assertEqual(imp.line_ids.status, 'unmatched')
        imp2 = self.mk_import(['100001,100000,محصل,%s,BR-2,,' % self.d(0)], journal_id=self.journal.id)
        imp2.action_preview()
        self.assertEqual(imp2.line_ids.status, 'matched')

    def test_09_leading_zeros_and_account(self):
        a = self.presented('000123', 1000, account='111')
        b = self.presented('000124', 1000, account='222')
        imp = self.mk_import(['123,1000,محصل,%s,BR-1,,111' % self.d(0),
                              '124,1000,محصل,%s,BR-2,,999' % self.d(0)])
        imp.action_preview()
        l1, l2 = imp.line_ids.sorted('row_no')
        self.assertEqual((l1.status, l1.cheque_id), ('matched', a))
        self.assertIn('الأصفار', l1.message)
        self.assertEqual(l2.status, 'conflict', 'حساب الساحب يختلف')
        self.assertIn('حساب الساحب', l2.message)

    def test_10_ambiguous_then_manual_pick(self):
        a = self.presented('300001', 1000, bank=self.bank_a, account='A1')
        b = self.presented('300001', 1000, bank=self.bank_b, account='B1')
        imp = self.mk_import(['300001,1000,محصل,%s,BR-1,,' % self.d(0)])
        imp.action_preview()
        ln = imp.line_ids
        self.assertEqual(ln.status, 'ambiguous')
        self.assertFalse(ln.selected)
        with self.fails(UserError, 'صفوف محددة'):
            imp.action_apply()
        ln.cheque_id = b
        self.assertEqual((ln.status, ln.match_kind, ln.selected), ('matched', 'manual', True))
        imp.action_apply()
        self.flush()
        self.assertEqual((a.state, b.state), ('open', 'collected'))
        # الحساب في الملف يحسم الالتباس تلقائيًا
        c = self.presented('300002', 1000, bank=self.bank_a, account='A2')
        d = self.presented('300002', 1000, bank=self.bank_b, account='B2')
        imp2 = self.mk_import(['300002,1000,محصل,%s,BR-2,,B2' % self.d(0)])
        imp2.action_preview()
        self.assertEqual((imp2.line_ids.status, imp2.line_ids.cheque_id), ('matched', d))

    def test_11_manual_pick_is_strict(self):
        ok = self.presented('400001', 1000)
        wrong = self.presented('400002', 5000)
        at_company = self.mk_open(number='400003', amount=1000)
        imp = self.mk_import(['999,1000,محصل,%s,BR-1,,' % self.d(0)])
        imp.action_preview()
        ln = imp.line_ids
        self.assertEqual(ln.status, 'unmatched')
        with self.fails(UserError, 'لا تساوي قيمة'):
            ln.cheque_id = wrong
        with self.fails(UserError, 'ليس له تقديم'):
            ln.cheque_id = at_company
        ln.cheque_id = ok
        self.assertEqual(ln.status, 'matched')
        ln.cheque_id = False
        self.assertEqual((ln.status, ln.selected), ('unmatched', False))

    def test_12_state_changed_after_preview_marks_line_error(self):
        c1 = self.presented('100001')
        c2 = self.presented('100002', 50000)
        imp = self.mk_import(['100001,100000,محصل,%s,BR-1,,' % self.d(0),
                              '100002,50000,محصل,%s,BR-2,,' % self.d(0)])
        imp.action_preview()
        c1._do_collect(date=self.d(0))        # تغيّر الموقف بين المعاينة والاعتماد
        self.flush()
        imp.action_apply()
        self.flush()
        self.assertEqual(self.line(imp, '100001').status, 'error')
        self.assertIn('تغيّر موقف', self.line(imp, '100001').message)
        self.assertEqual(self.line(imp, '100002').status, 'applied')
        self.assertEqual(c2.state, 'collected')
        self.assertEqual(len(c1.attempt_ids), 1)

    def test_13_collect_before_presentation_is_error(self):
        self.presented('100001', offset=-1)
        imp = self.mk_import(['100001,100000,محصل,%s,BR-1,,' % self.d(-5)])
        imp.action_preview()
        self.assertEqual(imp.line_ids.status, 'error')
        self.assertIn('أسبق من تاريخ التقديم', imp.line_ids.message)

    def test_14_permissions(self):
        self.presented('100001')
        imp = self.mk_import(['100001,100000,محصل,%s,BR-1,,' % self.d(0)])
        for key in ('reader', 'custodian'):
            with self.fails(AccessError):
                imp.with_user(self.users[key]).action_preview()
        imp.action_preview()
        for key in ('reader', 'custodian'):
            with self.fails(AccessError):
                imp.with_user(self.users[key]).action_apply()
        imp.with_user(self.users['reader']).read(['name'])
        # لا تعديل مباشر لصف الاستيراد
        with self.fails(UserError):
            imp.line_ids.write({'amount': 1})
        with self.fails(UserError):
            imp.write({'state': 'applied'})

    def test_15_applied_import_is_immutable(self):
        self.presented('100001')
        imp = self.mk_import(['100001,100000,محصل,%s,BR-1,,' % self.d(0)])
        imp.action_preview()
        imp.action_apply()
        with self.fails(UserError, 'لا يُعدَّل'):
            imp.bank_id = self.bank_a
        with self.fails(UserError, 'لا يُلغى'):
            imp.action_cancel()
        with self.fails(UserError, 'لا يُحذف'):
            imp.unlink()
        with self.fails(UserError, 'صفوف محددة'):
            imp.action_apply()
        with self.fails(UserError):
            imp.line_ids.unlink()

    def test_16_xlsx_file(self):
        try:
            import openpyxl
        except ImportError:
            self.skipTest('openpyxl غير متاح')
        self.presented('100001')
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(['رقم الشيك', 'القيمة', 'النتيجة', 'تاريخ النتيجة', 'مرجع البنك'])
        ws.append([100001, 100000, 'تم التحصيل', self.d(0), 'XL-1'])
        buf = io.BytesIO()
        wb.save(buf)
        imp = self.env['octa.cheque.bank.import'].create({
            'bank_id': self.bank_mine.id, 'source': 'file', 'filename': 'bank.xlsx',
            'file': base64.b64encode(buf.getvalue())})
        imp.action_preview()
        self.assertEqual(imp.line_ids.status, 'matched')
        imp.action_apply()
        self.assertEqual(imp.line_ids.status, 'applied')

    def test_17_missing_required_columns(self):
        imp = self.mk_import(['100001,100000'], head='رقم الشيك,القيمة\n')
        with self.fails(UserError, 'أعمدة مطلوبة ناقصة'):
            imp.action_preview()

    def test_18_rematch_retries_only_unapplied_rows(self):
        c1 = self.presented('100001')
        c2 = self.presented('100002', 50000)
        imp = self.mk_import(['100001,100000,محصل,%s,BR-1,,' % self.d(0),
                              '100002,50000,محصل,%s,BR-2,,' % self.d(0)])
        imp.action_preview()
        # سُحب الشيك الأول بالخطأ بين المعاينة والاعتماد
        c1._do_withdraw_request(reason='خطأ إدخال')
        c1._do_withdraw_confirm(location=self.loc)
        self.flush()
        imp.action_apply()
        self.flush()
        l1, l2 = self.line(imp, '100001'), self.line(imp, '100002')
        self.assertEqual((l1.status, l2.status), ('error', 'applied'))
        with self.fails(UserError, 'صفوف محددة'):
            imp.action_apply()
        # تصحيح الموقف بإعادة التقديم ثم إعادة مطابقة الصف الفاشل وحده
        self.present(c1, offset=-1)
        imp.action_rematch()
        self.assertEqual((l1.status, l1.selected, l2.status), ('matched', True, 'applied'))
        imp.action_apply()
        self.flush()
        self.assertEqual((l1.status, c1.state, c2.state), ('applied', 'collected', 'collected'))
        self.assertEqual(len(c2.attempt_ids), 1)
        with self.fails(UserError, 'لا توجد صفوف قابلة'):
            imp.action_rematch()

    def test_19_rematch_never_touches_file_errors_or_applied(self):
        self.presented('100001')
        imp = self.mk_import(['100001,100000,محصل,%s,BR-1,,' % self.d(0),
                              '100001,100000,غير معروف,%s,BR-2,,' % self.d(0)])
        imp.action_preview()
        bad = self.line(imp, '100001').filtered(lambda l: l.status == 'error')
        self.assertEqual(len(bad), 1)
        with self.fails(UserError, 'لا توجد صفوف قابلة'):
            imp.action_rematch()
        with self.fails(AccessError):
            imp.with_user(self.users['custodian']).action_rematch()
        imp.action_apply()
        self.assertEqual(bad.status, 'error')
        self.assertEqual(bad.message.count('غير معروفة'), 1)

    def test_20_no_network_or_banking_api_code(self):
        """لا تكامل مصرفي وهمي (§15): لا استيراد لمكتبة شبكة في مديولي الشيكات؛ الاستيراد بملفات فقط."""
        import ast
        import os
        from odoo.modules import get_module_path
        banned = {'requests', 'urllib', 'urllib3', 'http', 'socket', 'smtplib', 'ftplib', 'httpx', 'aiohttp',
                  'paramiko', 'xmlrpc'}
        seen = 0
        for module in ('octa_cheque_management', 'agri_cheque_management'):
            path = get_module_path(module)
            if not path:
                continue
            for root, _dirs, files in os.walk(path):
                if os.sep + 'tests' in root:
                    continue
                for name in files:
                    if not name.endswith('.py'):
                        continue
                    with open(os.path.join(root, name), encoding='utf-8') as fh:
                        tree = ast.parse(fh.read())
                    seen += 1
                    for node in ast.walk(tree):
                        mods = []
                        if isinstance(node, ast.Import):
                            mods = [a.name.split('.')[0] for a in node.names]
                        elif isinstance(node, ast.ImportFrom) and node.module:
                            mods = [node.module.split('.')[0]]
                        self.assertFalse(banned & set(mods), '%s يستورد %s' % (os.path.join(root, name), mods))
        self.assertGreater(seen, 10, 'لم يُفحص شيء')
