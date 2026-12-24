# -*- coding: utf-8 -*-
"""فهارس الأداء. أعمدة ربط الالتزامات والشيكات بالفواتير والدفعات يجب أن تبقى مفهرسة: كل تعديل في حالة أي فاتورة أو
سدادها أو إجماليها أو متبقيها يجعل Odoo يبحث في جدول الالتزامات عبر هذه الأعمدة، وبلا فهرس يصير كل بحث مسحًا كاملًا
للجدول فيُبطئ الترحيل والسداد في القاعدة كلها. الاختبار يحرس ألا يضيع الفهرس عند تعديل لاحق على تعريف الحقول."""
from odoo.tests import tagged

from .common import ChequeCase

# (النموذج، الحقل): كلها مفاتيح أجنبية إلى account.move أو account.payment
LINK_FIELDS = [
    ('octa.cheque.obligation', 'invoice_id'),
    ('octa.cheque.obligation', 'source_invoice_id'),
    ('octa.cheque.obligation', 'effective_invoice_id'),
    ('octa.cheque', 'prior_move_id'),
    ('octa.cheque.attempt', 'payment_id'),
    ('octa.cheque.alt.settlement', 'payment_id'),
    ('octa.cheque.alt.settlement.line', 'payment_id'),
    ('octa.cheque.alt.settlement.line', 'move_id'),
]


@tagged('post_install', '-at_install', 'octa_cheque')
class TestPerfIndexes(ChequeCase):

    def _leading_index_columns(self, table):
        """الأعمدة التي تتصدر فهرسًا صالحًا واحدًا على الأقل في الجدول (بحث المساواة عليها يستعمل الفهرس)."""
        self.env.cr.execute("""
            SELECT DISTINCT a.attname
              FROM pg_index i
              JOIN pg_class t ON t.oid = i.indrelid
              JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = i.indkey[0]
             WHERE t.relname = %s AND pg_table_is_visible(t.oid) AND i.indisvalid
        """, [table])
        return {row[0] for row in self.env.cr.fetchall()}

    def test_01_link_columns_to_invoices_and_payments_are_indexed(self):
        missing = []
        for model, fname in LINK_FIELDS:
            table = self.env[model]._table
            if fname not in self._leading_index_columns(table):
                missing.append('%s.%s' % (table, fname))
        self.assertFalse(missing, 'أعمدة ربط بلا فهرس (تبطئ القاعدة كلها): %s' % ', '.join(missing))

    def test_02_dashboard_currency_list_matches_the_currencies_of_the_cheques(self):
        """قائمة عملات اللوحة تأتي من استعلام تجميع واحد لا من تحميل كل الشيكات، والنتيجة هي نفسها: عملات شيكات
        الشركات المحددة (النشطة منها) لا غير."""
        ob = self.mk_ob(amount=1000)
        self.mk_open(amount=1000, allocs=[(ob, 1000)])
        data = self.Cheque.get_dashboard_data({})
        used = self.Cheque.search([('company_id', 'in', self.env.companies.ids)]).currency_id.ids
        expected = set(self.env['res.currency'].search([('id', 'in', used)]).ids)
        self.assertTrue(expected)
        self.assertEqual({c['id'] for c in data['currencies']}, expected)
