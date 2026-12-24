# -*- coding: utf-8 -*-
"""اختبارات الكشوف والمطبوعات والتصدير.

* المطبوعات: كل قالب يُرسم (HTML في بيئة الاختبار، وهو نفس القالب الذي يحوّله wkhtmltopdf) بدون أخطاء
  ويعرض بياناته، ولا يظهر فيه رقم حساب الساحب ولا القيود لمن لا يملك صلاحيتها.
* الكشوف: الأرقام صحيحة، لا إجمالي عام عبر حالات مختلفة، والمظهَّر لمورد ليس تدفقًا وارد لبنك الشركة.
* التصدير: CSV وXLSX من نفس البيانات، الأرقام السالبة أرقام، وحماية صيغ Excel، ولا تسريب.
"""
import base64
import csv
import io

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import ChequeCase

SECRET_A = 'SECRET-ACC-A-4471'
SECRET_B = 'SECRET-ACC-B-9902'
SECRET_E = 'SECRET-ACC-E-1357'


@tagged('post_install', '-at_install', 'octa_cheque')
class TestReports(ChequeCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.W = cls.env['octa.cheque.report.wizard']

    # ── مجموعة بيانات واحدة تغطي كل أنواع الكشوف ───────────────────────
    def _fixture(self):
        # عميل: قسطان، شيك قائم على الأول، وشيك مرفوض على الثاني سُدد منه 25,000 بديلًا
        self.ob1 = self.mk_ob(amount=60000, days=30, desc='قسط 1')
        self.ob2 = self.mk_ob(amount=40000, days=60, desc='قسط 2')
        self.chA = self.mk_open(amount=60000, allocs=[(self.ob1, 60000)], account=SECRET_A, number='A-100')
        self.chB = self.mk_open(amount=40000, allocs=[(self.ob2, 40000)], account=SECRET_B, number='B-200')
        self.present(self.chB, offset=-3)
        self.reject(self.chB, offset=-1, fees=150.0, fee_note='عمولة ارتداد')
        self.back_from_bank(self.chB)
        self.alt(self.chB, [(self.alloc_of(self.chB, self.ob2), 25000)], kind='cash')
        # مورد: التزام مغطى بشيك صادر، والتزام آخر مغطى بشيك عميل مظهَّر
        self.s_ob = self.mk_ob(partner=self.supplier, direction='payable', amount=50000, desc='مستحق 1', days=10)
        self.out = self.mk_out(amount=50000, allocs=[(self.s_ob, 50000)], date_offset=10)
        self.deliver_out(self.out)
        self.c2_ob = self.mk_ob(partner=self.cust2, amount=70000, desc='قسط عميل ثانٍ', days=45)
        self.chE = self.mk_open(amount=70000, partner=self.cust2, allocs=[(self.c2_ob, 70000)],
                                account=SECRET_E, number='E-300', date_offset=-2)
        self.s_ob2 = self.mk_ob(partner=self.supplier, direction='payable', amount=70000, desc='مستحق 2', days=45)
        self.end = self.endorse(self.chE, self.supplier, [(self.s_ob2, 70000)])

    def wiz(self, kind, **kw):
        return self.W.create({'kind': kind, **kw})

    @staticmethod
    def sec(sections, title_part):
        found = [s for s in sections if title_part in s['title']]
        assert found, 'لا يوجد قسم يحتوي %r بين %s' % (title_part, [s['title'] for s in sections])
        return found[0]

    @staticmethod
    def col_total(section, key, currency=None):
        for t in section['totals']:
            if currency is None or t['currency'] == currency:
                return t['values'].get(key, 0.0)
        return 0.0

    # ═════════════════════════ كشف عميل ═══════════════════════════════
    def test_01_customer_statement(self):
        self._fixture()
        w = self.wiz('customer', partner_id=self.cust.id)
        title, filters, sections = w._build_all()
        self.assertEqual(len(sections), 3)
        obs = self.sec(sections, 'الالتزامات')
        self.assertEqual(len(obs['rows']), 2)
        by_desc = {r['name'].split(' - ')[0]: r for r in obs['rows']}
        r1, r2 = by_desc['قسط 1'], by_desc['قسط 2']
        # القسط 1: مغطى بشيك قائم، لا تحصيل فعلي
        self.assertEqual((r1['total'], r1['coverage'], r1['collected'], r1['open'], r1['uncovered']),
                         (60000, 60000, 0, 60000, 0))
        # القسط 2: الشيك المرفوض لا يغطي، 25,000 سداد بديل، والمتبقي المرفوض 15,000
        self.assertEqual((r2['total'], r2['coverage'], r2['alt'], r2['rejected'], r2['open'], r2['uncovered']),
                         (40000, 0, 25000, 15000, 15000, 15000))
        self.assertEqual(r2['collected'], 0, 'السداد البديل ليس تحصيلًا بالشيك')
        # إجماليات الأعمدة لكل عملة، والملاحظة تحذّر من تداخل الأرصدة
        self.assertEqual(self.col_total(obs, 'total'), 100000)
        self.assertEqual(self.col_total(obs, 'coverage'), 60000)
        self.assertIn('تتداخل', obs['note'])
        # قائمة الشيكات لا تجمع المبالغ عبر الحالات، وفيها ملخص حسب الحالة
        lst = self.sec(sections, 'شيكات العميل')
        self.assertEqual(len(lst['rows']), 2)
        self.assertEqual(lst['totals'], [], 'لا إجمالي عام لقيم شيكات بحالات مختلفة')
        summ = self.sec(sections, 'ملخص شيكات العميل حسب الحالة')
        states = {r['state']: (r['count'], r['amount']) for r in summ['rows']}
        self.assertEqual(states, {'قائم': (1, 60000), 'مرفوض': (1, 40000)})
        self.assertEqual(summ['totals'], [])
        # شيك عميل آخر لا يظهر
        self.assertNotIn('E-300', [r['number'] for r in lst['rows']])
        self.assertIn(self.cust.name, filters)

    def test_02_customer_statement_filters(self):
        self._fixture()
        # بالتاريخ: الاستحقاق بعد 45 يومًا يستبعد القسط الأول (30) والثاني (60)
        w = self.wiz('customer', partner_id=self.cust.id, date_from=self.d(40), date_to=self.d(70))
        _t, _f, sections = w._build_all()
        self.assertEqual(len(self.sec(sections, 'الالتزامات')['rows']), 1)
        # إلغاء الشيك المسودة لا يظهر إلا بخيار «إظهار الملغى»
        draft = self.mk_cheque(amount=1000, number='X-CANCELLED')
        draft._do_cancel_draft(reason='إدخال خاطئ')
        self.flush()
        w2 = self.wiz('customer', partner_id=self.cust.id)
        default_numbers = [r['number'] for r in self.sec(w2._build_all()[2], 'شيكات العميل')['rows']]
        self.assertNotIn('X-CANCELLED', default_numbers)
        w3 = self.wiz('customer', partner_id=self.cust.id, include_cancelled=True)
        all_numbers = [r['number'] for r in self.sec(w3._build_all()[2], 'شيكات العميل')['rows']]
        self.assertIn('X-CANCELLED', all_numbers)
        # مرشح العقد/المجموعة: يطابق اسم الفاتورة المرتبطة فقط
        ob, inv = self.mk_ob_inv(kind='out', amount=30000, partner=self.cust, days=15)
        w4 = self.wiz('customer', partner_id=self.cust.id, group_text=inv.name)
        rows = self.sec(w4._build_all()[2], 'الالتزامات')['rows']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['group'], inv.name)

    def test_03_inputs_validated(self):
        with self.fails(UserError, 'اختر العميل'):
            self.wiz('customer').action_print()
        with self.fails(UserError, 'اختر العميل'):
            self.wiz('supplier').action_export_csv()
        with self.fails(UserError, 'بعد تاريخ النهاية'):
            self.wiz('cheques', date_from=self.d(10), date_to=self.d(1)).action_export_xlsx()
        with self.fails(UserError):
            self.wiz('cheques', company_ids=[Command.clear()])

    # ═════════════════════════ كشف مورد ═══════════════════════════════
    def test_04_supplier_statement(self):
        self._fixture()
        w = self.wiz('supplier', partner_id=self.supplier.id)
        _t, _f, sections = w._build_all()
        self.assertEqual(len(sections), 5)
        obs = self.sec(sections, 'مستحقات المورد')
        self.assertEqual(sorted(r['total'] for r in obs['rows']), [50000, 70000])
        out = self.sec(sections, 'شيكات الشركة الصادرة')
        self.assertEqual([r['number'] for r in out['rows']], [self.out.cheque_number])
        self.assertEqual(out['totals'], [])
        end = self.sec(sections, 'شيكات عملاء مظهَّرة')
        self.assertEqual(len(end['rows']), 1)
        e = end['rows'][0]
        self.assertEqual((e['amount'], e['covered'], e['excess']), (70000, 70000, 0))
        self.assertEqual(e['drawer'], self.cust2.name)
        self.assertIn('لا تُحسب تحصيلًا للشركة', end['note'])
        summ = self.sec(sections, 'ملخص التظهيرات')
        self.assertEqual([(r['count'], r['amount']) for r in summ['rows']], [(1, 70000)])
        # العميل الأول ليس لديه تظهيرات ولا صادر
        _t, _f, s2 = self.wiz('supplier', partner_id=self.supplier2.id)._build_all()
        self.assertEqual([len(s['rows']) for s in s2], [0, 0, 0, 0, 0])

    # ═════════════════════════ الاستحقاق والتوقع ═══════════════════════
    def test_05_due_and_forecast(self):
        self._fixture()
        due = self.wiz('due')
        _t, _f, sections = due._build_all()
        lst = self.sec(sections, 'الشيكات القائمة')
        numbers = {r['number'] for r in lst['rows']}
        self.assertIn('A-100', numbers)
        self.assertIn('E-300', numbers, 'المظهَّر قائم لكنه عند المورد؛ يظهر مع تحديد العهدة')
        self.assertNotIn('B-200', numbers, 'المرفوض ليس مستحقًا للتقديم')
        e_row = [r for r in lst['rows'] if r['number'] == 'E-300'][0]
        self.assertEqual(e_row['custody'], 'لدى المورد')
        self.assertIn('لا يُحصَّل أي شيك تلقائيًا', lst['note'])
        summ = self.sec(sections, 'ملخص الفئات')
        self.assertEqual(sum(r['count'] for r in summ['rows']), len(lst['rows']))
        # التوقع: الوارد للشيك القائم فقط؛ المظهَّر في قسم مستقل
        fc = self.wiz('forecast')
        _t, _f, fsections = fc._build_all()
        flow = self.sec(fsections, 'التدفق المتوقع')
        self.assertEqual(self.col_total(flow, 'in'), 60000, 'الوارد المتوقع = الشيك القائم بخزنة الشركة فقط')
        self.assertEqual(self.col_total(flow, 'out'), 50000)
        endorsed = self.sec(fsections, 'مظهَّرة لموردين')
        self.assertEqual(self.col_total(endorsed, 'amount'), 70000)
        self.assertIn('توقع وليس تحصيلًا فعليًا', flow['note'])

    def test_06_actual_collection_excludes_supplier_collected(self):
        self._fixture()
        self.present(self.chA)
        self.collect(self.chA, offset=1)
        self.chE._do_endorsement_collected(date=self.d(2), ref='إيصال المورد')
        self.flush()
        _t, _f, sections = self.wiz('actual')._build_all()
        company = self.sec(sections, 'تحصيل فعلي عبر بنك الشركة')
        supplier = self.sec(sections, 'محصَّل بمعرفة المورد')
        self.assertEqual([r['number'] for r in company['rows']], ['A-100'])
        self.assertEqual(self.col_total(company, 'amount'), 60000)
        self.assertEqual([r['number'] for r in supplier['rows']], ['E-300'])
        self.assertIn('لا يُحتسب التسليم للبنك', company['note'])

    # ═════════════════════════ مصاريف البنوك والرفض ═════════════════════
    def test_07_bank_costs_rejection_alt(self):
        self._fixture()
        # شيك آخر مرفوض ومازال بالبنك: يظهر في «لم تُسترد»
        stuck = self.mk_open(amount=20000, allocs=[(self.mk_ob(amount=20000, days=5), 20000)], number='S-500')
        self.present(stuck, offset=-2)
        self.reject(stuck, offset=-1)
        _t, _f, sections = self.wiz('bank_costs')._build_all()
        fees = self.sec(sections, 'مصاريف البنك')
        self.assertEqual(self.col_total(fees, 'fees'), 150.0)
        rej = self.sec(sections, 'الشيكات المرفوضة')
        by_num = {r['number']: r for r in rej['rows']}
        self.assertEqual(by_num['B-200']['amount'], 40000)
        self.assertEqual(by_num['B-200']['unsettled'], 15000, 'السداد البديل يخفض المتبقي دون محو الرفض')
        self.assertEqual(by_num['S-500']['unsettled'], 20000)
        alt = self.sec(sections, 'السداد البديل')
        self.assertEqual(self.col_total(alt, 'amount'), 25000)
        away = self.sec(sections, 'أوراق مرفوضة لم تُسترد')
        self.assertEqual([r['number'] for r in away['rows']], ['S-500'])

    # ═════════════════════════ قائمة الشيكات ════════════════════════════
    def test_08_cheque_list(self):
        self._fixture()
        w = self.wiz('cheques')
        _t, _f, sections = w._build_all()
        lst = self.sec(sections, 'الشيكات')
        numbers = {r['number'] for r in lst['rows']}
        self.assertTrue({'A-100', 'B-200', 'E-300', self.out.cheque_number} <= numbers)
        self.assertEqual(lst['totals'], [])
        # مرشح الاتجاه
        _t, _f, s_in = self.wiz('cheques', direction='in')._build_all()
        self.assertNotIn(self.out.cheque_number, {r['number'] for r in self.sec(s_in, 'الشيكات')['rows']})
        _t, _f, s_out = self.wiz('cheques', direction='out')._build_all()
        self.assertEqual({r['number'] for r in self.sec(s_out, 'الشيكات')['rows']}, {self.out.cheque_number})
        # مرشح البنك المسحوب عليه
        other = self.env['res.bank'].create({'name': 'بنك آخر'})
        _t, _f, s_b = self.wiz('cheques', bank_id=other.id)._build_all()
        self.assertEqual(self.sec(s_b, 'الشيكات')['rows'], [])
        # ملخص الحالات: مرفوض + قائم + (صادر قائم)
        summ = self.sec(sections, 'ملخص الشيكات حسب الحالة')
        self.assertEqual(sum(r['count'] for r in summ['rows']), len(lst['rows']))

    # ═════════════════════════ التصدير ═══════════════════════════════
    def test_09_exports_csv_xlsx(self):
        self._fixture()
        for kind in ('cheques', 'due', 'forecast', 'actual', 'bank_costs'):
            w = self.wiz(kind)
            title, filters, sections = w._build_all()
            csv_bytes = w._to_csv(title, filters, sections)
            self.assertTrue(csv_bytes.startswith(b'\xef\xbb\xbf'), 'BOM ليفتح Excel بالعربية صحيحة')
            text = csv_bytes.decode('utf-8-sig')
            for secret in (SECRET_A, SECRET_B, SECRET_E):
                self.assertNotIn(secret, text, 'رقم حساب الساحب لا يُصدَّر')
            xlsx = w._to_xlsx(title, filters, sections)
            self.assertTrue(xlsx[:2] == b'PK')
        # XLSX: ورقة لكل قسم، RTL، أرقام فعلية
        import openpyxl
        w = self.wiz('customer', partner_id=self.cust.id)
        res = w.action_export_xlsx()
        self.assertIn('/web/content/', res['url'])
        self.assertTrue(w.file_name.endswith('.xlsx'))
        wb = openpyxl.load_workbook(io.BytesIO(base64.b64decode(w.file_data)))
        self.assertEqual(len(wb.sheetnames), 3)
        ws = wb[wb.sheetnames[0]]
        self.assertTrue(ws.sheet_view.rightToLeft)
        headers = [c.value for c in ws[4]]
        self.assertIn('إجمالي الالتزام', headers)
        total_col = headers.index('إجمالي الالتزام') + 1
        self.assertEqual(ws.cell(row=5, column=total_col).value, 60000)
        self.assertIsInstance(ws.cell(row=5, column=total_col).value, (int, float))
        # CSV من الزر
        w2 = self.wiz('cheques')
        res = w2.action_export_csv()
        self.assertTrue(w2.file_name.endswith('.csv'))
        rows = list(csv.reader(io.StringIO(base64.b64decode(w2.file_data).decode('utf-8-sig'))))
        self.assertEqual(rows[0], ['قائمة الشيكات'])

    def test_10_csv_numbers_and_formula_guard(self):
        w = self.wiz('cheques')
        c = w._col
        sec = w._section('اختبار', [c('who', 'الاسم'), c('net', 'الصافي', 'money', True), c('n', 'العدد', 'int')],
                         [{'who': '=HYPERLINK("http://x")', 'net': -5.0, 'n': 2, 'currency': 'USD'},
                          {'who': '+1+1', 'net': 12.5, 'n': 3, 'currency': 'USD'},
                          {'who': 'عادي', 'net': 0.0, 'n': 0, 'currency': 'USD'}])
        data = w._to_csv('عنوان', 'مرشحات', [sec]).decode('utf-8-sig')
        rows = list(csv.reader(io.StringIO(data)))
        body = [r for r in rows if len(r) == 3 and r[0] not in ('الاسم',)]
        self.assertEqual(body[0][0], "'=HYPERLINK(\"http://x\")", 'حماية من حقن الصيغ')
        self.assertEqual(body[1][0], "'+1+1")
        self.assertEqual(body[0][1], '-5.00', 'الرقم السالب يبقى رقمًا لا نصًا')
        self.assertEqual(body[2][0], 'عادي')
        self.assertEqual(body[-1][1], '7.50', 'الإجمالي = -5 + 12.5 + 0')
        # XLSX يكتب النص كنص (لا يفسَّر كصيغة)
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(w._to_xlsx('عنوان', 'مرشحات', [sec])))
        cell = wb[wb.sheetnames[0]].cell(row=5, column=1)
        self.assertEqual(cell.data_type, 's')
        self.assertEqual(cell.value, '=HYPERLINK("http://x")')

    # ═════════════════════════ الصلاحيات والشركات ═══════════════════════
    def test_11_access_rules(self):
        self._fixture()
        W = self.W.with_user(self.users['reader'])
        w = W.create({'kind': 'cheques'})
        _t, _f, sections = w._build_all()
        self.assertTrue(self.sec(sections, 'الشيكات')['rows'], 'القارئ يرى شيكات شركته')
        # مستخدم داخلي بلا أي مجموعة شيكات لا يفتح المعالج
        plain = self._mk_user('chq_plain')
        with self.fails(AccessError):
            self.W.with_user(plain).create({'kind': 'cheques'})
        # لا يمكن اختيار شركة لا ينتمي لها المستخدم
        other = self.env['res.company'].create({'name': 'شركة أخرى للاختبار'})
        with self.fails(AccessError):
            W.create({'kind': 'cheques', 'company_ids': [Command.set(other.ids)]})
        # القارئ لا يصدّر ورقة أحد غيره: السجل العابر خاص بمنشئه
        other_user = self.users['custodian']
        with self.fails(AccessError):
            w.with_user(other_user).read(['kind'])

    def test_12_company_isolation(self):
        self._fixture()
        company2 = self.setup_other_company(name='شركة الاختبار الثانية')['company']
        user = self.users['manager']
        user.write({'company_ids': [Command.link(company2.id)]})
        cheque2 = self.env['octa.cheque'].with_company(company2).create({
            'direction': 'in', 'partner_id': self.cust.id, 'amount': 99999.0, 'cheque_number': 'OTHER-CO-1',
            'cheque_date': self.d(-1), 'company_id': company2.id, 'currency_id': company2.currency_id.id,
            'location_id': self.env['octa.cheque.location'].with_company(company2).create(
                {'name': 'خزنة شركة 2', 'company_id': company2.id}).id,
        })
        W = self.W.with_user(user)
        # الشركة النشطة وحدها
        w = W.with_context(allowed_company_ids=[self.company.id]).create({'kind': 'cheques'})
        nums = {r['number'] for r in self.sec(w._build_all()[2], 'الشيكات')['rows']}
        self.assertNotIn('OTHER-CO-1', nums)
        self.assertIn('A-100', nums)
        # اختيار شركتين مفعّلتين يعرض الاثنتين، وكل إجمالي لعملته
        w2 = W.with_context(allowed_company_ids=[self.company.id, company2.id]).create(
            {'kind': 'cheques', 'company_ids': [Command.set([self.company.id, company2.id])]})
        nums2 = {r['number'] for r in self.sec(w2._build_all()[2], 'الشيكات')['rows']}
        self.assertIn('OTHER-CO-1', nums2)
        self.assertIn(cheque2.name, str(w2._build_all()))
        # الشركة غير المفعّلة في الجلسة لا يمكن اختيارها أصلًا (قاعدة res.company)
        with self.fails(AccessError):
            W.with_context(allowed_company_ids=[self.company.id]).create(
                {'kind': 'cheques', 'company_ids': [Command.set([self.company.id, company2.id])]})
        # وحتى لو أُنشئ المعالج والشركتان مفعّلتان ثم قُصرت الجلسة على شركة واحدة: لا تسريب عند البناء
        w3 = w2.with_context(allowed_company_ids=[self.company.id])
        nums3 = {r['number'] for r in self.sec(w3._build_all()[2], 'الشيكات')['rows']}
        self.assertNotIn('OTHER-CO-1', nums3)

    # ═════════════════════════ المطبوعات ═══════════════════════════════
    def _render(self, xmlid, records, user=None):
        report = self.env.ref(xmlid)
        if user:
            report = report.with_user(user)
        html, _fmt = report._render_qweb_html(report.report_name, records.ids)
        return html.decode('utf-8') if isinstance(html, bytes) else html

    def _make_receipt_batch(self):
        batch = self.env['octa.cheque.receipt.batch'].create({
            'partner_id': self.cust.id, 'delivered_by': 'مندوب العميل', 'location_id': self.loc.id,
            'line_ids': [Command.create({
                'cheque_number': '770%03d' % i, 'cheque_date': self.d(30 * i), 'amount': 20000.0,
                'drawee_bank_id': self.bank_a.id, 'drawer_account_no': SECRET_A, 'drawer_name': self.cust.name,
            }) for i in range(1, 4)],
        })
        return batch

    def test_13_documents_render(self):
        self._fixture()
        W = 'octa_cheque_management.'
        # محضر استلام (مسودة ثم مؤكد)
        batch = self._make_receipt_batch()
        html = self._render(W + 'action_report_receipt_batch', batch)
        self.assertIn('محضر استلام شيكات', html)
        self.assertIn('770001', html)
        self.assertIn('لم يتم تأكيد استلام أي ورقة بعد', html)
        self.assertNotIn(SECRET_A, html)
        batch.action_receive()
        self.flush()
        html = self._render(W + 'action_report_receipt_batch', batch)
        self.assertNotIn('لم يتم تأكيد استلام أي ورقة بعد', html)
        # حافظة
        pf = self.env['octa.cheque.portfolio'].create({
            'kind': 'safekeeping', 'bank_id': self.bank_mine.id, 'journal_id': self.journal.id, 'date': self.d(0),
            'line_ids': [Command.create({'cheque_id': self.chA.id})]})
        html = self._render(W + 'action_report_portfolio', pf)
        self.assertIn(self.chA.name, html)
        self.assertIn('للبنك بعد', html)
        # إذن نقل عهدة
        tr = self.env['octa.cheque.transfer'].create({
            'from_location_id': self.loc.id, 'to_location_id': self.loc2.id, 'to_holder_id': self.env.user.id,
            'line_ids': [Command.create({'cheque_id': ch.id}) for ch in batch.cheque_ids]})
        html = self._render(W + 'action_report_custody_transfer', tr)
        self.assertIn('إذن تسليم ونقل عهدة شيكات', html)
        self.assertIn(batch.cheque_ids[0].name, html)
        # جرد
        inv = self.env['octa.cheque.inventory'].create({'location_id': self.loc.id})
        inv.action_start()
        html = self._render(W + 'action_report_inventory', inv)
        self.assertIn('الجرد غير مغلق بعد', html)
        # تظهير
        html = self._render(W + 'action_report_endorsement', self.end)
        self.assertIn(self.supplier.name, html)
        self.assertIn('70,000.00', html)
        self.assertNotIn(SECRET_E, html)
        # استبدال
        old = self.chB
        rep = self.mk_repl(old, [{'amount': 15000, 'allocs': [(self.ob2, 15000)], 'number': 'NEW-1'}])
        html = self._render(W + 'action_report_replacement', rep)
        self.assertIn('رد واستبدال شيكات', html)
        self.assertIn('NEW-1', html)
        # دورة حياة
        html = self._render(W + 'action_report_cheque_lifecycle', self.chB)
        for needle in ('هوية الشيك', 'محاولات التحصيل', 'سجل الأحداث', 'السداد البديل', self.chB.name):
            self.assertIn(needle, html)
        self.assertNotIn(SECRET_B, html)

    def test_14_lifecycle_hides_accounting_from_non_accountants(self):
        self._fixture()
        W = 'octa_cheque_management.action_report_cheque_lifecycle'
        for_acc = self._render(W, self.chB, user=self.users['accountant'])
        self.assertIn('الأثر المحاسبي', for_acc)
        for_reader = self._render(W, self.chB, user=self.users['reader'])
        self.assertNotIn('الأثر المحاسبي', for_reader)
        self.assertIn('سجل الأحداث', for_reader)

    def test_15_statement_pdf_template(self):
        self._fixture()
        w = self.wiz('customer', partner_id=self.cust.id)
        action = w.action_print()
        self.assertEqual(action['report_name'], 'octa_cheque_management.report_statement_doc')
        html = self._render('octa_cheque_management.action_report_statement', w)
        for needle in ('كشف عميل / عقد', 'ملخص شيكات العميل حسب الحالة', 'لا يوجد إجمالي عام',
                       'إجمالي الالتزام', 'A-100'):
            self.assertIn(needle, html)
        self.assertNotIn('E-300', html, 'شيك عميل آخر')
        for secret in (SECRET_A, SECRET_B):
            self.assertNotIn(secret, html)
        # قسم فارغ يعرض رسالة بدل جدول فارغ
        w2 = self.wiz('supplier', partner_id=self.supplier2.id)
        html2 = self._render('octa_cheque_management.action_report_statement', w2)
        self.assertIn('لا توجد بيانات ضمن المرشحات المختارة', html2)

    def test_16_tafqeet(self):
        base = self.env['octa.cheque.report.base']
        usd = self.env.ref('base.USD')
        text = base._amount_words(230000.0, usd)
        if text:                                    # المكتبة اختيارية؛ لو غابت لا يظهر السطر
            self.assertIn('دولار', text)
            self.assertTrue(text.endswith('فقط لا غير'))
            self.assertNotIn(' و ', text, 'واو العطف تلتصق بما بعدها')
        self.assertEqual(base._amount_words(None, usd), '')

    # ═════════════════════════ زر العميل/المورد ═════════════════════════
    def test_17_partner_statement_button(self):
        self._fixture()
        act = self.cust.with_user(self.users['reader']).action_octa_open_statement()
        self.assertEqual(act['res_model'], 'octa.cheque.report.wizard')
        self.assertEqual(act['context']['default_kind'], 'customer')
        self.assertEqual(act['context']['default_partner_id'], self.cust.id)
        act = self.supplier.with_user(self.users['reader']).action_octa_open_statement()
        self.assertEqual(act['context']['default_kind'], 'supplier')

    # ═════════════════════ أزرار الحالة على بطاقة العميل ═════════════════════
    STATUS_KEYS = ('open', 'collected', 'rejected', 'endorsed')

    def _status_counts(self, partner):
        partner.invalidate_recordset()
        return tuple(partner['octa_cheque_%s_count' % k] for k in self.STATUS_KEYS)

    def _status_fixture(self):
        """عميل واحد بكل الحالات: قائمة بالخزنة، قائمة تحت التحصيل، محصّلة، مرفوضة، مظهَّرة نشطة، مظهَّرة حصّلها
        المورد، مظهَّرة ارتدت، شيك مستبدَل (وبديله قائم)، ومسودة لم تُعتمد."""
        def mk(amount):
            ob = self.mk_ob(amount=amount, desc='قسط %s' % amount)
            return ob, self.mk_open(amount=amount, allocs=[(ob, amount)])

        def payable(amount):
            return self.mk_ob(partner=self.supplier, direction='payable', amount=amount, desc='مستحق %s' % amount)

        self.ch_safe = mk(10000)[1]
        self.ch_bank = mk(11000)[1]
        self.present(self.ch_bank)
        self.ch_done = mk(12000)[1]
        self.present(self.ch_done)
        self.collect(self.ch_done)
        self.ch_rej = mk(13000)[1]
        self.present(self.ch_rej)
        self.reject(self.ch_rej)
        self.ch_end = mk(14000)[1]
        self.endorse(self.ch_end, self.supplier, [(payable(14000), 14000)])
        self.ch_end_ok = mk(15000)[1]
        self.endorse(self.ch_end_ok, self.supplier, [(payable(15000), 15000)])
        self.ch_end_ok._do_endorsement_collected(date=self.d(2), ref='إيصال المورد')
        self.ch_end_bad = mk(16000)[1]
        self.endorse(self.ch_end_bad, self.supplier, [(payable(16000), 16000)])
        self.ch_end_bad._do_endorsement_bounced(date=self.d(1), reason_text='حساب مغلق', ref='خطاب البنك')
        self.flush()
        ob_r, self.ch_old = mk(17000)
        rep = self.mk_repl(self.ch_old, [{'amount': 17000, 'allocs': [(ob_r, 17000)], 'date_offset': 10}])
        rep.action_confirm()
        self.flush()
        self.ch_new = rep.result_new_ids
        self.ch_draft = self.mk_cheque(amount=18000)
        return self

    def test_18_partner_status_buttons(self):
        self._status_fixture()
        cust = self.cust
        self.assertEqual((self.ch_old.state, self.ch_new.state, self.ch_draft.state), ('replaced', 'open', 'draft'))
        self.assertEqual((self.ch_end.endorsement_state, self.ch_end_ok.endorsement_state,
                          self.ch_end_bad.endorsement_state), ('active', 'collected', 'none'))
        self.assertEqual((self.ch_end_ok.state, self.ch_end_bad.state), ('collected', 'rejected'))
        self.assertEqual(self._status_counts(cust), (3, 2, 2, 1))
        # كل زر يفتح الشيكات نفسها التي عدّها، والشيك الواحد في زر واحد فقط
        expected = {
            'open': self.ch_safe | self.ch_bank | self.ch_new,
            'collected': self.ch_done | self.ch_end_ok,
            'rejected': self.ch_rej | self.ch_end_bad,
            'endorsed': self.ch_end,
        }
        shown = {}
        for key in self.STATUS_KEYS:
            act = cust.with_context(octa_bucket=key).action_octa_open_cheques_bucket()
            self.assertEqual(act['res_model'], 'octa.cheque')
            shown[key] = self.Cheque.search(act['domain'])
            self.assertEqual(shown[key], expected[key], key)
            self.assertIn(self.Cheque._status_bucket_label(key), act['name'])
        union = self.Cheque
        for recs in shown.values():
            union |= recs
        self.assertEqual(len(union), sum(len(r) for r in shown.values()), 'لا شيك في زرين')
        # المستبدَل والمسودة لا يظهران في أي زر، لكنهما محسوبان في إجمالي الواردة
        self.assertFalse((self.ch_old | self.ch_draft) & union)
        self.assertEqual(cust.octa_cheque_in_count, len(union) + 2)

    def test_18b_supplier_and_outgoing_do_not_count(self):
        self._status_fixture()
        sup = self.supplier
        self.deliver_out(self.mk_out(partner=sup, amount=5000))
        sup.invalidate_recordset()
        # المورد يحمل ورقة العميل المظهَّرة لكنها ليست شيكه: أزرار الحالة للواردة باسم الشريك فقط
        self.assertEqual(self._status_counts(sup), (0, 0, 0, 0))
        self.assertEqual((sup.octa_cheque_out_count, sup.octa_endorsement_count), (1, 3))

    def test_18c_child_contacts_roll_up_to_the_customer(self):
        self._status_fixture()
        child = self.env['res.partner'].create({'name': 'مندوب العميل', 'parent_id': self.cust.id})
        self.mk_open(partner=child, amount=19000)
        self.assertEqual(self._status_counts(child), (1, 0, 0, 0))
        self.assertEqual(self._status_counts(self.cust), (4, 2, 2, 1))
        act = self.cust.with_context(octa_bucket='open').action_octa_open_cheques_bucket()
        self.assertEqual(len(self.Cheque.search(act['domain'])), 4)

    def test_18d_unknown_bucket_and_permissions(self):
        self._status_fixture()
        with self.fails(UserError):
            self.cust.with_context(octa_bucket='zzz').action_octa_open_cheques_bucket()
        with self.fails(UserError):
            self.cust.action_octa_open_cheques_bucket()
        with self.fails(UserError):
            self.Cheque._status_bucket_domain(None)
        # القارئ يرى نفس الأعداد ويفتح القوائم
        reader = self.cust.with_user(self.users['reader'])
        self.assertEqual(self._status_counts(reader), (3, 2, 2, 1))
        act = reader.with_context(octa_bucket='rejected').action_octa_open_cheques_bucket()
        self.assertEqual(len(self.Cheque.with_user(self.users['reader']).search(act['domain'])), 2)
        # مستخدم داخلي بلا أي صلاحية شيكات: أصفار بلا تسريب، ولا يفتح القائمة
        plain = self._mk_user('chq_plain_buttons')
        as_plain = self.cust.with_user(plain)
        self.assertEqual(self._status_counts(as_plain), (0, 0, 0, 0))
        with self.fails(AccessError):
            as_plain.with_context(octa_bucket='open').action_octa_open_cheques_bucket()

    def test_19_partner_buttons_in_the_form_view(self):
        """الأزرار الأربعة تظهر في نموذج الشريك لمن يقرأ الشيكات فقط (المجموعة على الزر نفسه)."""
        view = self.env.ref('base.view_partner_form')
        count = lambda user: self.env['res.partner'].with_user(user).get_view(  # noqa: E731
            view.id, 'form')['arch'].count('action_octa_open_cheques_bucket')
        self.assertEqual(count(self.users['reader']), 4)
        self.assertEqual(count(self.users['accountant']), 4)
        self.assertEqual(count(self._mk_user('chq_plain_view')), 0)
