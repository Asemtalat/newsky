# -*- coding: utf-8 -*-
"""مطبوعات QWeb العربية (PDF).

* كل مطبوع له موديل تقرير مجرّد يوفّر دوال تنسيق مشتركة (مبلغ، تاريخ، تفقيط، عنوان الحالة).
* القراءة بصلاحيات المستخدم وقواعد الشركات؛ لا يوجد sudo في المطبوعات.
* بيانات حساسة (أرقام حسابات الساحب، القيود المحاسبية) لا تظهر إلا لمن يملك مجموعتها.
"""
from odoo import api, fields, models, _
from odoo.tools import format_date, format_datetime, formatLang

from .common import field_labels

# أسماء عرض للعملات الشائعة في التفقيط فقط (نص عرض لا أكثر). غير المعروف يأخذ اسم العملة كما في النظام.
_CURRENCY_WORDS = {
    'EGP': ('جنيه مصري', 'قرش'),
    'USD': ('دولار أمريكي', 'سنت'),
    'EUR': ('يورو', 'سنت'),
    'SAR': ('ريال سعودي', 'هللة'),
    'AED': ('درهم إماراتي', 'فلس'),
    'KWD': ('دينار كويتي', 'فلس'),
}


class OctaChequeReportBase(models.AbstractModel):
    _name = 'octa.cheque.report.base'
    _description = 'Base of the cheque documents'
    _report_model = None

    # ── نقطة الدخول التي يستدعيها ir.actions.report ──────────────────
    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env[self._report_model].browse(docids)
        return self._report_values(docs, data or {})

    @api.model
    def _report_values(self, docs, data):
        env = self.env

        def fmt(amount, currency=None):
            # رقم بدون رمز العملة (العملة تُذكر في رأس الجدول أو الإجمالي)
            return formatLang(env, amount or 0.0, digits=(currency.decimal_places if currency else 2))

        def fdate(value):
            return format_date(env, value) if value else ''

        def fdt(value):
            return format_datetime(env, value, dt_format='short') if value else ''

        def sel(record, fname, value=None):
            field = record._fields[fname]
            value = record[fname] if value is None else value
            return dict(field._description_selection(record.env)).get(value, value or '')

        def words(amount, currency):
            return self._amount_words(amount, currency)

        return {
            'doc_ids': docs.ids,
            'doc_model': self._report_model,
            'docs': docs,
            'data': data,
            'fmt': fmt,
            'fdate': fdate,
            'fdt': fdt,
            'sel': sel,
            'words': words,
            'state_label': field_labels(self.env, 'octa.cheque', 'state'),
            'custody_label': field_labels(self.env, 'octa.cheque', 'custody_type'),
            'event_label': field_labels(self.env, 'octa.cheque.event', 'event_type'),
            'arrow': '←' if (env.lang or '').startswith('ar') else '→',
            'printed_by': env.user.name,
            'printed_at': fdt(fields.Datetime.now()),
            'is_accountant': env.user.has_group('octa_cheque_management.group_cheque_accountant'),
            'is_custodian': env.user.has_group('octa_cheque_management.group_cheque_custodian'),
        }

    @api.model
    def _amount_words(self, amount, currency):
        """تفقيط عربي للعرض فقط. إن لم تتوفر مكتبة num2words يرجع نصًا فارغًا فلا يظهر السطر."""
        if not currency or amount is None:
            return ''
        if not (self.env.lang or '').startswith('ar'):
            return currency.amount_to_text(abs(amount))
        try:
            from num2words import num2words
        except ImportError:                                      # pragma: no cover
            return ''
        unit, sub = _CURRENCY_WORDS.get(currency.name, (currency.currency_unit_label or currency.name,
                                                       currency.currency_subunit_label or ''))
        rounded = currency.round(abs(amount))
        integral = int(rounded)
        fractional = int(round((rounded - integral) * (10 ** currency.decimal_places)))
        try:
            text = '%s %s' % (num2words(integral, lang='ar'), unit)
            if fractional and sub:
                text += ' و%s %s' % (num2words(fractional, lang='ar'), sub)
        except Exception:                                        # pragma: no cover - لغة غير مدعومة
            return ''
        text = text.replace(' و ', ' و')                         # واو العطف تلتصق بما بعدها في الكتابة العربية
        return text + ' فقط لا غير'


class ReportReceiptBatch(models.AbstractModel):
    _name = 'report.octa_cheque_management.report_receipt_batch_doc'
    _inherit = 'octa.cheque.report.base'
    _description = 'Cheque Receipt Document'
    _report_model = 'octa.cheque.receipt.batch'


class ReportTransfer(models.AbstractModel):
    _name = 'report.octa_cheque_management.report_custody_transfer_doc'
    _inherit = 'octa.cheque.report.base'
    _description = 'Delivery and Custody Transfer Document'
    _report_model = 'octa.cheque.transfer'


class ReportPortfolio(models.AbstractModel):
    _name = 'report.octa_cheque_management.report_portfolio_doc'
    _inherit = 'octa.cheque.report.base'
    _description = 'Safekeeping / Collection Slip Document'
    _report_model = 'octa.cheque.portfolio'


class ReportEndorsement(models.AbstractModel):
    _name = 'report.octa_cheque_management.report_endorsement_doc'
    _inherit = 'octa.cheque.report.base'
    _description = 'Endorsement and Delivery Document'
    _report_model = 'octa.cheque.endorsement'


class ReportReplacement(models.AbstractModel):
    _name = 'report.octa_cheque_management.report_replacement_doc'
    _inherit = 'octa.cheque.report.base'
    _description = 'Return and Replacement Document'
    _report_model = 'octa.cheque.replacement'


class ReportInventory(models.AbstractModel):
    _name = 'report.octa_cheque_management.report_inventory_doc'
    _inherit = 'octa.cheque.report.base'
    _description = 'Custody Count Document'
    _report_model = 'octa.cheque.inventory'


class ReportChequeLifecycle(models.AbstractModel):
    _name = 'report.octa_cheque_management.report_cheque_lifecycle_doc'
    _inherit = 'octa.cheque.report.base'
    _description = 'Cheque Life Cycle Statement'
    _report_model = 'octa.cheque'

    @api.model
    def _report_values(self, docs, data):
        vals = super()._report_values(docs, data)
        vals['lifecycle'] = {
            cheque.id: self._lifecycle(cheque, vals['is_accountant']) for cheque in docs
        }
        return vals

    @api.model
    def _lifecycle(self, cheque, with_entries):
        """بيانات مرتبة زمنيًا من الأقدم للأحدث. القيود المحاسبية لا تُقرأ إلا لمن يملك صلاحيتها."""
        return {
            'events': cheque.event_ids.sorted(lambda e: (e.event_date, e.id)),
            'attempts': cheque.attempt_ids.sorted('attempt_no'),
            'allocations': cheque.allocation_ids.sorted('id'),
            'endorsements': cheque.endorsement_ids.sorted('id'),
            'alt': cheque.alt_settlement_ids.sorted('id'),
            'entries': cheque.entry_ids.sorted('id') if with_entries else self.env['octa.cheque.entry'],
        }
