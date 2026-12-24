# -*- coding: utf-8 -*-
"""ترقية 19.0.1.0.0 ← 19.0.1.1.0: «نوع الشيك» والدفعات المقدمة والسحب النقدي.

قيم الحقول الجديدة لكل الشيكات القائمة ثابتة ومعروفة سلفًا: كلها «سداد التزامات» بلا دفعة مقدمة ولا سحب نقدي.
نُنشئ الأعمدة هنا بقيمها الافتراضية (عملية فورية في PostgreSQL لا تعيد كتابة الجدول) بدل أن يملأها أودو صفًّا صفًّا
أو يعيد حساب الحقول المحسوبة المخزَّنة لكل شيك وقت الترقية على قاعدة الإنتاج. لا يُعدَّل أي سطر قائم.
"""

COLUMNS = {
    'octa_cheque': [
        ('payment_kind', 'varchar', "'obligation'"),
        ('cash_state', 'varchar', "'none'"),
        ('adv_state', 'varchar', "'none'"),
        ('advance_posted_amount', 'numeric', '0'),
        ('advance_applied_amount', 'numeric', '0'),
        ('advance_open_amount', 'numeric', '0'),
    ],
    'octa_cheque_receipt_batch_line': [
        ('payment_kind', 'varchar', "'obligation'"),
    ],
    # مفعَّل للشركات القائمة كما هو للجديدة: غير المخصص عند التحصيل / الصرف يُعامل كدفعة مقدمة (يُعطَّل من الإعدادات)
    'octa_cheque_settings': [
        ('advance_auto_unallocated', 'boolean', 'true'),
    ],
}


def migrate(cr, version):
    if not version:
        return
    for table, columns in COLUMNS.items():
        cr.execute("SELECT 1 FROM information_schema.tables WHERE table_name = %s", (table,))
        if not cr.fetchone():
            continue
        for name, sql_type, default in columns:
            cr.execute(
                "SELECT 1 FROM information_schema.columns WHERE table_name = %s AND column_name = %s", (table, name))
            if cr.fetchone():
                continue
            # الأسماء والقيم ثوابت من القائمة أعلاه (لا مدخلات مستخدم)
            cr.execute('ALTER TABLE "%s" ADD COLUMN "%s" %s DEFAULT %s' % (table, name, sql_type, default))
            cr.execute('ALTER TABLE "%s" ALTER COLUMN "%s" DROP DEFAULT' % (table, name))
