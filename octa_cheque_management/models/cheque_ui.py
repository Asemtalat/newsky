# -*- coding: utf-8 -*-
"""مساعدات الواجهة للشيك: أزرار ذكية، فتح مستندات مرتبطة، وبيانات لوحة المتابعة.

لا تحتوي منطقًا أعمالًا: كل إجراء يفتح نموذجًا أو قائمة؛ التنفيذ الفعلي يمر عبر دوال المحرك التي تحرسها
مصفوفة الانتقالات والصلاحيات على السيرفر.
"""
from datetime import timedelta

from odoo import api, fields, models, Command, _
from odoo.exceptions import UserError


class OctaChequeUI(models.Model):
    _inherit = 'octa.cheque'

    alt_count = fields.Integer(compute='_compute_ui_counts', string='Number of Substitute Settlements')
    endorsement_count = fields.Integer(compute='_compute_ui_counts', string='Number of Endorsements')

    @api.depends('alt_settlement_ids', 'endorsement_ids')
    def _compute_ui_counts(self):
        for rec in self:
            rec.alt_count = len(rec.alt_settlement_ids)
            rec.endorsement_count = len(rec.endorsement_ids)

    # ── أزرار الحالة على بطاقة العميل والعقد ───────────────────────────
    STATUS_BUCKETS = ('open', 'collected', 'rejected', 'endorsed')

    @api.model
    def _status_bucket_label(self, bucket):
        return {
            'open': _('Open'), 'collected': _('Collected'), 'rejected': _('Rejected'), 'endorsed': _('Endorsed'),
        }[bucket]

    @api.model
    def _status_bucket_domain(self, bucket):
        """نطاق الشيكات الواردة خلف كل زر حالة. «قائمة»: قائم وغير مظهَّر حاليًا (بالخزنة أو بالبنك)، «مظهَّرة»: عند
        مورد بانتظار نتيجته، «محصّلة»: تشمل ما حصّله المورد بعد التظهير، «مرفوضة»: ما لم يُسوَّ بعد (يشمل المرفوض
        بعد التظهير). الشيك الواحد في زر واحد فقط."""
        domains = {
            'open': [('state', '=', 'open'), ('endorsement_state', '!=', 'active')],
            'collected': [('state', '=', 'collected')],
            'rejected': [('state', '=', 'rejected')],
            'endorsed': [('endorsement_state', '=', 'active')],
        }
        if bucket not in domains:
            raise UserError(_('Unknown category.'))
        return [('direction', '=', 'in')] + domains[bucket]

    # ── أزرار ذكية ───────────────────────────────────────────────────
    def action_open_allocations(self):
        return self._open_related('octa.cheque.allocation', _('Cheque Allocations'), [('cheque_id', '=', self.id)])

    def action_open_alt_settlements(self):
        return self._open_related('octa.cheque.alt.settlement', _('Substitute Settlement'), [('cheque_id', '=', self.id)])

    def action_open_endorsements(self):
        return self._open_related('octa.cheque.endorsement', _('Endorsements'), [('cheque_id', '=', self.id)])

    def action_new_alt_settlement(self):
        self.ensure_one()
        self._require_group('accountant')
        if self.state not in ('open', 'rejected'):
            raise UserError(_('A substitute settlement is for an open or rejected cheque only.'))
        if self.payment_kind == 'cash_withdrawal':
            raise UserError(_('A substitute settlement does not apply to a cash withdrawal cheque (it has no obligation). To '
                              'cancel it use "Cancel before Delivery" or "Returned by Bearer".'))
        if self.payment_kind == 'direct':
            raise UserError(_('A substitute settlement does not apply to a direct receipt / payment cheque (it has no '
                              'obligation). If it was settled without the cheque, return or cancel the cheque and record the '
                              'settlement in accounting.'))
        return {
            'type': 'ir.actions.act_window', 'name': _('Substitute Settlement'), 'res_model': 'octa.cheque.alt.settlement',
            'view_mode': 'form', 'target': 'current',
            'context': {'default_cheque_id': self.id, 'default_company_id': self.company_id.id},
        }

    def action_new_replacement(self):
        self.ensure_one()
        self._require_group('accountant')
        if self.state not in ('open', 'rejected'):
            raise UserError(_('Only an open or rejected cheque can be replaced.'))
        return {
            'type': 'ir.actions.act_window', 'name': _('Cheque Replacement'), 'res_model': 'octa.cheque.replacement',
            'view_mode': 'form', 'target': 'current',
            'context': {'default_direction': self.direction, 'default_partner_id': self.partner_id.id,
                        'default_company_id': self.company_id.id,
                        'default_old_cheque_ids': [Command.set(self.ids)]},
        }

    # ── لوحة المتابعة ────────────────────────────────────────────────
    @api.model
    def _dashboard_cards(self):
        """تعريف البطاقات الثماني: (المفتاح، العنوان، النطاق، لون، وصف قصير[، الحقل المجمَّع]).
        كلها حقائق تشغيلية لا تنبؤات. الحقل المجمَّع الافتراضي «amount» (قيمة الورقة)."""
        today = fields.Date.to_string(fields.Date.context_today(self))
        st = self.env['octa.cheque.settings'].for_company()
        soon = fields.Date.to_string(fields.Date.context_today(self) + timedelta(days=st.alert_days or 7))
        base_in = [('direction', '=', 'in'), ('purpose', '=', 'payment')]
        return [
            ('at_company', _('In the Safe'),
             [('direction', '=', 'in'), ('state', '=', 'open'), ('custody_type', '=', 'company')],
             'green', _('Incoming cheques held by the company (payment and guarantee)')),
            ('bank_keep', _('Kept at the Bank'), base_in + [('state', '=', 'open'), ('bank_position', '=', 'safekeeping')],
             'green', _('Safekeeping only — not presented for clearing')),
            ('presented', _('Under Collection'), base_in + [('state', '=', 'open'), ('bank_position', '=', 'presented')],
             'green', _('Presented to the bank, waiting for the result')),
            ('due_soon', _('Due Soon'),
             [('state', '=', 'open'), ('purpose', '=', 'payment'),
              ('due_date_eff', '>=', today), ('due_date_eff', '<=', soon)],
             'amber', _('Incoming and outgoing cheques due within the alert window')),
            ('rejected', _('Unsettled Rejection'), base_in + [('state', '=', 'rejected'), ('economic_remaining', '>', 0)],
             'red', _('Amount = what is still unsettled of the rejected cheques'), 'economic_remaining'),
            ('endorsed', _('Endorsed, Under Follow-up'), base_in + [('endorsement_state', '=', 'active')],
             'amber', _('Handed to a vendor, waiting for the result')),
            ('out_open', _('Outgoing, Not Cashed'),
             [('direction', '=', 'out'), ('state', '=', 'open'), ('out_stage', '=', 'delivered')],
             'amber', _('Delivered to the vendor, cashing not confirmed yet')),
            ('alt_circulating', _('Settled by Substitute, Original in Circulation'),
             [('state', 'in', ('open', 'rejected')), ('alt_settled_total', '>', 0),
              ('custody_type', 'in', ('bank', 'supplier'))],
             'red', _('Settled by a substitute while the original is at a bank or vendor — it must be recovered')),
        ]

    @api.model
    def _dashboard_optional_cards(self):
        """بطاقات تظهر فقط عند وجود شيكات لها (ميزات لا تستخدمها كل الشركات)؛ بنفس صيغة ``_dashboard_cards``."""
        return [
            ('adv_open_in', _('Customer Advances Not Allocated'),
             [('payment_kind', '=', 'advance'), ('direction', '=', 'in'), ('adv_state', 'in', ('open', 'pending'))],
             'amber', _('Collected, waiting for an invoice to allocate to — amount = unallocated'), 'unallocated_amount'),
            ('adv_open_out', _('Vendor Advances Not Allocated'),
             [('payment_kind', '=', 'advance'), ('direction', '=', 'out'), ('adv_state', 'in', ('open', 'pending'))],
             'amber', _('Cashed, waiting for the vendor bill — amount = unallocated'), 'unallocated_amount'),
            ('cash_transit', _('Withdrawn cash not handed over to the safe'),
             [('payment_kind', '=', 'cash_withdrawal'), ('cash_state', '=', 'pending')],
             'red', _('Withdrawal cheques cashed at the bank while the cash is still with the bearer')),
        ]

    @api.model
    def _dashboard_card_meta(self):
        """قسم كل بطاقة وأيقونتها في اللوحة: ``{المفتاح: (القسم, الأيقونة)}``. الأقسام: «where» أين الشيكات الواردة
        الآن، «attention» ما يحتاج متابعة. بطاقة غير مذكورة هنا (مثل بطاقات موديولات الربط) تظهر في قسم «أخرى»
        بأيقونة محايدة فلا تضيع. للعرض فقط: لا تغيّر الأرقام ولا ترتيب البطاقات ولا ألوانها."""
        return {
            'at_company': ('where', 'fa-lock'),
            'bank_keep': ('where', 'fa-university'),
            'presented': ('where', 'fa-hourglass-half'),
            'endorsed': ('where', 'fa-share'),
            'due_soon': ('attention', 'fa-calendar-check-o'),
            'rejected': ('attention', 'fa-times-circle'),
            'alt_circulating': ('attention', 'fa-exclamation-triangle'),
            'out_open': ('attention', 'fa-paper-plane'),
            'adv_open_in': ('attention', 'fa-hourglass-start'),
            'adv_open_out': ('attention', 'fa-hourglass-start'),
            'cash_transit': ('attention', 'fa-money'),
        }

    @api.model
    def _dashboard_extra_domain(self, filters):
        """نقطة توسعة لموديولات الربط (مثل المشروع)."""
        return []

    @api.model
    def _dashboard_extra_filters(self):
        """مرشحات إضافية تعرضها اللوحة بجانب البنك والعملة: قائمة قواميس
        ``{'key', 'label', 'options': [{'id', 'name'}], 'note'}``. المفتاح يصل إلى ``_dashboard_extra_domain``
        ضمن ``filters``؛ و``note`` تظهر تحت اللوحة عندما يكون المرشح مفعّلًا (للتنبيه إلى معنى الأرقام)."""
        return []

    @api.model
    def get_dashboard_data(self, filters=None):
        """بيانات البطاقات للشركات المحددة حاليًا. filters: date_from, date_to, bank_id, currency_id."""
        filters = filters or {}
        company_ids = self.env.companies.ids
        extra = [('company_id', 'in', company_ids)]
        if filters.get('date_from'):
            extra.append(('due_date_eff', '>=', filters['date_from']))
        if filters.get('date_to'):
            extra.append(('due_date_eff', '<=', filters['date_to']))
        if filters.get('bank_id'):
            bank = int(filters['bank_id'])
            # البنك المرتبط بالشيك: بنك التحصيل أو الحائز أو المسحوب عليه (الوارد)، أو بنك دفتر الشركة وحسابها
            # البنكي (الصادر وما قُدِّم من حساب الشركة). الصادر لا يحمل بنكًا مسحوبًا عليه فيُربط بدفتره.
            extra += ['|', '|', '|', '|', ('collecting_bank_id', '=', bank), ('custody_bank_id', '=', bank),
                      ('drawee_bank_id', '=', bank), ('book_id.bank_id', '=', bank),
                      ('journal_id.bank_id', '=', bank)]
        currency = False
        if filters.get('currency_id'):
            currency = self.env['res.currency'].browse(int(filters['currency_id']))
            extra.append(('currency_id', '=', currency.id))
        extra += self._dashboard_extra_domain(filters)
        cards = []
        meta = self._dashboard_card_meta()
        optional = self._dashboard_optional_cards()
        optional_keys = {c[0] for c in optional}
        for key, label, domain, tone, hint, *measure in self._dashboard_cards() + optional:
            full = domain + extra
            measure = measure[0] if measure else 'amount'
            groups = self._read_group(full, ['currency_id'], ['__count', '%s:sum' % measure])
            by_cur = [{'currency_id': cur.id, 'currency': cur.name, 'symbol': cur.symbol, 'position': cur.position,
                       'decimals': cur.decimal_places, 'count': count, 'amount': amount or 0.0}
                      for cur, count, amount in groups]
            if key in optional_keys and not by_cur:
                continue        # بطاقة اختيارية بلا شيكات: لا تُعرض
            by_cur.sort(key=lambda r: (-r['count'], r['currency']))
            section, icon = meta.get(key, ('other', 'fa-circle-o'))
            cards.append({
                'key': key, 'label': label, 'tone': tone, 'hint': hint, 'domain': full,
                'section': section, 'icon': icon,
                'count': sum(r['count'] for r in by_cur), 'by_currency': by_cur,
            })
        # عملات الشيكات الموجودة فعلًا: استعلام تجميع واحد، لا تحميل كل الشيكات في الذاكرة لمجرد استخراج عملاتها
        # (يتضاعف زمنه ببطء مع عدد الشيكات وتُفتح اللوحة عدة مرات في اليوم).
        cur_groups = self._read_group([('company_id', 'in', company_ids)], ['currency_id'])
        currencies = self.env['res.currency'].search_read(
            [('id', 'in', [cur.id for (cur,) in cur_groups if cur])], ['name'])
        pending = self.env['octa.cheque.allocation'].search_count([
            ('company_id', 'in', company_ids), ('acc_pending', '=', True), ('state', '=', 'active')])
        # + إثبات دفعة مقدمة / سحب نقدي معلّق على مستوى الشيك نفسه
        pending += self.search_count([('company_id', 'in', company_ids), ('adv_pending', '=', True)])
        today = fields.Date.to_string(fields.Date.context_today(self))
        upcoming = self.search_read(
            [('state', '=', 'open'), ('purpose', '=', 'payment'), ('due_date_eff', '>=', today)] + extra,
            ['name', 'cheque_number', 'partner_id', 'direction', 'due_date_eff', 'amount', 'currency_id',
             'place_text'], order='due_date_eff asc, id asc', limit=8)
        for row in upcoming:
            row['due_date_eff'] = fields.Date.to_string(row['due_date_eff']) if row['due_date_eff'] else False
            row['partner'] = row['partner_id'][1] if row['partner_id'] else ''
            row['currency'] = row['currency_id'][0] if row['currency_id'] else False
        return {
            'cards': cards, 'currencies': currencies, 'accounting_pending': pending, 'upcoming': upcoming,
            'company_currency': self.env.company.currency_id.id,
            'banks': self.env['res.bank'].search_read([], ['name'], limit=200),
            'extra_filters': self._dashboard_extra_filters(),
        }
