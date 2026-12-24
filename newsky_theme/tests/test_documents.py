import re
from datetime import timedelta

from freezegun import freeze_time
from lxml import etree

from odoo.tests import tagged

from odoo.addons.customers_care.tests import test_contract_cycle


ARABIC = re.compile('[\u0600-\u06ff]')
MODULES = (
    'octa_cheque_management', 'real_estate', 'realestate_project', 'project_phase_building_floor', 'real_estate_crm',
    'property_coding', 'customers_care', 'archer_installment_penalty', 'real_estate_cheque', 'newsky_theme', 'newsky_dashboard')


@tagged('post_install', '-at_install')
class TestDocuments(test_contract_cycle.TestContractCycle):
    allow_inherited_tests_method = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['res.lang']._activate_and_install_lang('ar_001')

    def _html(self, report, records, lang='en_US'):
        return self.env['ir.actions.report'].with_context(lang=lang)._render_qweb_html(report, records.ids)[0].decode()

    def _check_document(self, report, records, english, arabic):
        """The document follows the language of the user: no Arabic word on the English one."""
        html = self._html(report, records)
        self.assertIn(english, html)
        self.assertIn('class="article ns-doc" dir="ltr"', html)
        self.assertFalse(re.findall('.{0,40}[\u0600-\u06ff]+.{0,40}', html))
        html = self._html(report, records, 'ar_001')
        self.assertIn(arabic, html)
        self.assertIn('class="article ns-doc" dir="rtl"', html)

    def test_contract_documents(self):
        order = self._create_offer()
        self._check_document('sale.action_report_saleorder', order, 'Unit Offer', 'عرض سعر وحدة')
        self._contract(order)
        self._check_document(
            'real_estate.reservation_template_custom_report', order, 'Unit Reservation Form', 'استمارة حجز وحدة')
        self._check_document(
            'sale.action_report_saleorder', order, 'Contract Statement and Payment Plan', 'بيان التعاقد وخطة السداد')

        invoice = self.env['account.move'].search([('sale_order', '=', order.id)], order='invoice_date_due, id', limit=1)
        self._check_document('account.account_invoices', invoice, 'Draft', 'مسودة')
        invoice.action_post()
        payment = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=invoice.ids).create({'amount': 1000})._create_payments()
        self._check_document('account.account_invoices', invoice, 'Invoice', 'فاتورة')
        self._check_document('account.action_report_payment_receipt', payment, 'Receipt Voucher', 'سند قبض')

        rows = order._ns_schedule()
        self.assertAlmostEqual(sum(r['amount'] for r in rows), order.amount_total, 2)
        self.assertAlmostEqual(sum(r['paid'] for r in rows), 1000, 2)

    def test_schedule_status(self):
        order = self._create_offer()
        self._contract(order)
        line = order.order_line.filtered('install_inv_id').sorted('start_date')[0]
        status = lambda: next(r['status'] for r in order._ns_schedule() if r['due'] == line.start_date)
        self.assertEqual(status(), 'next')
        with freeze_time(line.start_date + timedelta(days=3)):
            self.assertEqual(status(), 'late')
        invoice = line.install_inv_id
        invoice.action_post()
        self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=invoice.ids).create({})._create_payments()
        self.assertEqual(status(), 'paid')

    def test_ordinary_documents_are_untouched(self):
        invoice = self.init_invoice('out_invoice', amounts=[100], post=True)
        self.assertNotIn('ns-doc', self._html('account.account_invoices', invoice))
        order = self.env['sale.order'].create({
            'partner_id': self.partner_a.id, 'order_line': [(0, 0, {'product_id': self.product_a.id})]})
        self.assertNotIn('ns-doc', self._html('sale.action_report_saleorder', order))

    def test_sections_keep_every_field(self):
        """Laying the screens out in sections must not lose a field nor change its rules."""
        theme = self.env['ir.ui.view'].search([('model_data_id.module', '=', 'newsky_theme'), ('type', '=', 'form')])
        self.assertTrue(theme)

        def fields(xmlid):
            arch = etree.fromstring(self.env.ref(xmlid).get_combined_arch())
            return sorted(
                (f.get('name'), f.get('readonly', ''), f.get('required', ''), f.get('invisible', ''), f.get('groups', ''))
                for f in arch.iter('field'))
        for xmlid in ('real_estate.sale_order_view_tree_inherit_crm', 'customers_care.contract_form_view',
                      'product.product_template_only_form_view', 'realestate_project.real_estate_project_view_form'):
            after = fields(xmlid)
            theme.active = False
            before = fields(xmlid)
            theme.active = True
            self.assertEqual(after, before, xmlid)

    def test_no_arabic_in_english(self):
        """The source of every screen, menu, field and message is English; the Arabic lives in the translations."""
        data = self.env['ir.model.data'].search([('module', 'in', MODULES)])
        found = []
        for model, records in data.grouped('model').items():
            if model not in self.env:
                continue
            Model = self.env[model].with_context(lang='en_US')
            names = [name for name, field in Model._fields.items() if field.store and field.translate]
            for record in Model.browse(records.mapped('res_id')).exists():
                for name in names:
                    text = re.sub('<!--.*?-->', '', str(record[name] or ''), flags=re.S)
                    if ARABIC.search(text):
                        found.append((model, record.id, name, ARABIC.search(text).string[:80]))
        self.assertFalse(found)
