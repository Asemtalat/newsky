# -*- coding: utf-8 -*-
"""كشوف وتقارير الشيكات (PDF / CSV / XLSX) من مصدر بيانات واحد.

كل كشف يُبنى كقائمة «أقسام»؛ لكل قسم أعمدة وصفوف وإجماليات لكل عملة (لا تُجمع العملات معًا).
الطباعة والتصدير يستخدمان نفس البيانات فلا يختلفان. القراءة بصلاحيات المستخدم وقواعد الشركات؛
لا يوجد sudo، ولا تُصدَّر أرقام حسابات الساحب أو صور الشيكات.
"""
import base64
import csv
import io
import re
from collections import defaultdict

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError

from .common import join_list, field_labels

KINDS = [
    ('customer', 'Customer / Contract Statement'),
    ('supplier', 'Vendor statement (issued and endorsed to the vendor)'),
    ('due', 'Dues and Arrears'),
    ('forecast', 'Cash Flow Forecast'),
    ('actual', 'Actual Collection / Payment'),
    ('bank_costs', 'Bank Charges, Rejections and Substitute Settlements'),
    ('cheques', 'Cheque List'),
]
MAX_ROWS = 50000
_BAD_SHEET = re.compile(r'[\[\]:*?/\\]')

class OctaChequeReportWizard(models.TransientModel):
    _name = 'octa.cheque.report.wizard'
    _description = 'Cheque Statements and Reports'

    kind = fields.Selection(KINDS, string='Statement Type', required=True, default='customer')
    company_ids = fields.Many2many('res.company', 'octa_cheque_report_wiz_company_rel', 'wiz_id', 'company_id',
                                   string='Companies', default=lambda s: s.env.companies)
    partner_id = fields.Many2one('res.partner', string='Customer / Vendor')
    group_text = fields.Char(string='Contract / Group',
                             help='Matches part of the contract name or the obligation group (if the linking module provides it).')
    direction = fields.Selection([('all', 'All'), ('in', 'Incoming'), ('out', 'Outgoing')], string='Direction',
                                 default='all', required=True)
    date_from = fields.Date(string='From Date')
    date_to = fields.Date(string='To Date')
    bank_id = fields.Many2one('res.bank', string='Bank')
    holder_id = fields.Many2one('res.users', string='Responsible (holder of the cheque)')
    include_cancelled = fields.Boolean(string='Show Cancelled')
    file_data = fields.Binary(string='File', readonly=True, attachment=False)
    file_name = fields.Char(string='File Name', readonly=True)

    # ── تحقق ────────────────────────────────────────────────────────
    @api.constrains('company_ids')
    def _check_companies(self):
        for rec in self:
            if not rec.company_ids:
                raise UserError(_('Choose at least one company.'))
            if rec.company_ids - self.env.user.company_ids:
                raise AccessError(_('You do not have access to one of the chosen companies.'))

    def _companies(self):
        """الشركات المسموح بها فعلًا: المختارة ∩ شركات الجلسة (قواعد السجلات تعمل أيضًا)."""
        self.ensure_one()
        return self.company_ids & self.env.companies or self.env.companies

    # ── واجهة الأزرار ───────────────────────────────────────────────
    def action_print(self):
        self.ensure_one()
        self._check_inputs()
        return self.env.ref('octa_cheque_management.action_report_statement').report_action(self, config=False)

    def action_export_xlsx(self):
        self.ensure_one()
        return self._export('xlsx')

    def action_export_csv(self):
        self.ensure_one()
        return self._export('csv')

    def _export(self, fmt):
        self._check_inputs()
        title, filters, sections = self._build_all()
        if fmt == 'xlsx':
            content = self._to_xlsx(title, filters, sections)
        else:
            content = self._to_csv(title, filters, sections)
        stamp = fields.Date.context_today(self).strftime('%Y%m%d')
        name = 'octa_cheque_%s_%s.%s' % (self.kind, stamp, fmt)
        self.write({'file_data': base64.b64encode(content), 'file_name': name})
        return {
            'type': 'ir.actions.act_url',
            'url': '/web/content/?model=%s&id=%s&field=file_data&filename_field=file_name&download=true'
                   % (self._name, self.id),
            'target': 'self',
        }

    def _check_inputs(self):
        self.ensure_one()
        if self.kind in ('customer', 'supplier') and not self.partner_id:
            raise UserError(_('Choose the customer or vendor of this statement.'))
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise UserError(_('The start date is after the end date.'))

    # ═════════════════════════ بناء البيانات ═══════════════════════════
    def _build_all(self):
        """يرجع (عنوان، وصف المرشحات، أقسام)."""
        self.ensure_one()
        builder = getattr(self, '_build_%s' % self.kind)
        sections = builder()
        return field_labels(self.env, 'octa.cheque.report.wizard', 'kind')[self.kind], self._filters_text(), sections

    def _filters_text(self):
        parts = [_('Companies: %s', join_list(self.env, self._companies().mapped('name')))]
        if self.partner_id:
            parts.append(_('Party: %s', self.partner_id.display_name))
        if self.group_text:
            parts.append(_('Contract/Group: %s', self.group_text))
        if self.direction != 'all':
            parts.append(_('Direction: %s', dict(self._fields['direction']._description_selection(self.env))[self.direction]))
        if self.date_from:
            parts.append(_('From: %s', self.date_from))
        if self.date_to:
            parts.append(_('To: %s', self.date_to))
        if self.bank_id:
            parts.append(_('Bank: %s', self.bank_id.name))
        if self.holder_id:
            parts.append(_('Responsible: %s', self.holder_id.name))
        return ' — '.join(str(p) for p in parts)

    def _glossary(self):
        return '\n'.join([
            _('Obligation total: the amount of the installment as in its source (the posted invoice if there is one, otherwise the scheduled amount).'),
            _('Reductions: credit notes and reductions posted on the invoice; deducted from the obligation before any collection.'),
            _('Collected outside cheques: cash or transfer payments registered on the invoice outside the cheque cycle.'),
            _('Settled by entry (non-cash): an accounting settlement that is neither a cash collection nor a cheque.'),
            _('Collected by cheques: the cheques whose collection or cashing is confirmed.'),
            _('Covered by active cheques: open cheques not collected yet (future coverage, not money received). Replaced and returned cheques are excluded.'),
            _('Settled by substitute: paid in cash, transfer or offset after the cheque was rejected; it neither erases the rejection nor closes the custody of the cheque.'),
            _('Unsettled rejection: a rejected cheque that has not been paid yet by any means.'),
            _('Still due: the obligation after reductions minus what was actually collected. Uncovered: the remaining amount minus the active coverage.'),
            _('These balances overlap (an active cheque covers the same remaining amount); do not add them up as separate balances.'),
        ])

    # ── أدوات الأقسام ───────────────────────────────────────────────
    @staticmethod
    def _col(key, label, ctype='char', total=False):
        return {'key': key, 'label': label, 'type': ctype, 'total': total}

    def _section(self, title, columns, rows, note=None):
        totals = defaultdict(lambda: defaultdict(float))
        for r in rows:
            cur = r.get('currency') or ''
            for c in columns:
                if c['total']:
                    totals[cur][c['key']] += r.get(c['key']) or 0.0
        return {
            'title': title, 'columns': columns, 'rows': rows, 'note': note or '',
            'totals': [{'currency': cur, 'values': dict(vals)} for cur, vals in sorted(totals.items())],
        }

    def _state_summary(self, title, records, amount_field):
        """ملخص عدد وقيمة السجلات لكل حالة وعملة. لا يُجمع عبر الحالات المختلفة لأن مجموعها لا يمثل رصيدًا حقيقيًا."""
        c = self._col
        agg = defaultdict(lambda: [0, 0.0])
        for rec in records:
            agg[(rec.state, rec.currency_id.name)][0] += 1
            agg[(rec.state, rec.currency_id.name)][1] += rec[amount_field]
        labels = dict(records._fields['state']._description_selection(self.env)) if records else {}
        order = list(labels)
        rows = [{'state': labels.get(st, st), 'count': n, 'amount': amt, 'currency': cur}
                for (st, cur), (n, amt) in sorted(
                    agg.items(), key=lambda kv: (order.index(kv[0][0]) if kv[0][0] in order else 99, kv[0][1]))]
        return self._section(title, [c('state', _('Status')), c('count', _('Count'), 'int'),
                                     c('amount', _('Amount'), 'money'), c('currency', _('Currency'))], rows,
                             note=_('There is no grand total, because different statuses are not added together.'))

    def _limit_check(self, model, domain):
        if self.env[model].search_count(domain) > MAX_ROWS:
            raise UserError(_('Too many records (more than %s). Narrow the filters (date, party or bank).', MAX_ROWS))

    def _label(self, mapping, key):
        return dict(mapping).get(key, key or '')

    def _cheque_domain(self):
        """مرشحات مشتركة على الشيكات. موديولات الربط تضيف (المشروع مثلًا) عبر _extra_cheque_domain."""
        self.ensure_one()
        dom = [('company_id', 'in', self._companies().ids)]
        if self.direction != 'all':
            dom.append(('direction', '=', self.direction))
        if self.bank_id:
            dom += ['|', ('drawee_bank_id', '=', self.bank_id.id), ('collecting_bank_id', '=', self.bank_id.id)]
        if self.holder_id:
            dom.append(('holder_id', '=', self.holder_id.id))
        if self.partner_id:
            dom.append(('partner_id.commercial_partner_id', '=', self.partner_id.commercial_partner_id.id))
        if self.group_text:
            dom.append(('allocation_ids.obligation_id.source_group', 'ilike', self.group_text))
        return dom + self._extra_cheque_domain()

    def _extra_cheque_domain(self):
        return []

    def _extra_cheque_domain_via(self, path):
        """``_extra_cheque_domain`` لنموذج يصل إلى الشيك عبر الحقل ``path`` (محاولة تحصيل، سداد بديل ...).
        عوامل النطاق ('|' و '&' و '!') تبقى كما هي حتى لا يتغير معنى النطاق."""
        out = []
        for leaf in self._extra_cheque_domain():
            if isinstance(leaf, (list, tuple)) and len(leaf) == 3:
                out.append(('%s.%s' % (path, leaf[0]), leaf[1], leaf[2]))
            else:
                out.append(leaf)
        return out

    def _extra_obligation_domain(self):
        """نظير ``_extra_cheque_domain`` على مستوى الالتزام (كشف العميل / المورد). يضيفه موديول الربط."""
        return []

    def _row_cheque(self, ch):
        return {
            'name': ch.name, 'number': ch.cheque_number or '', 'partner': ch.partner_id.name or '',
            'direction': dict(ch._fields['direction']._description_selection(self.env)).get(ch.direction, ''),
            'cheque_date': ch.cheque_date, 'due_date': ch.due_date_eff, 'amount': ch.amount,
            'currency': ch.currency_id.name, '_cur': ch.currency_id,
            'bank': ch.drawee_bank_id.name or '', 'state': self._label(field_labels(self.env, 'octa.cheque', 'state'), ch.state),
            'place': ch.place_text or '',
        }

    # ── 1) كشف عميل / عقد ───────────────────────────────────────────
    def _ob_columns(self):
        c = self._col
        return [
            c('name', _('Obligation')), c('group', _('Contract / Group')), c('due_date', _('Due Date'), 'date'),
            c('total', _('Obligation Total'), 'money', True), c('reduction', _('Reductions'), 'money', True),
            c('cash_other', _('Collected Outside Cheques'), 'money', True), c('other_settled', _('Settled by Entry'), 'money', True),
            c('collected', _('Collected by Cheques'), 'money', True), c('coverage', _('Covered by Active Cheques'), 'money', True),
            c('alt', _('Settled by Substitute'), 'money', True), c('rejected', _('Unsettled Rejection'), 'money', True),
            c('open', _('Still Due'), 'money', True), c('uncovered', _('Uncovered'), 'money', True),
            c('state', _('Status')), c('currency', _('Currency')),
        ]

    def _ob_rows(self, direction):
        partner = self.partner_id.commercial_partner_id
        dom = [('company_id', 'in', self._companies().ids), ('direction', '=', direction),
               ('partner_id.commercial_partner_id', '=', partner.id)]
        if self.group_text:
            dom.append(('source_group', 'ilike', self.group_text))
        if self.date_from:
            dom.append(('due_date', '>=', self.date_from))
        if self.date_to:
            dom.append(('due_date', '<=', self.date_to))
        if not self.include_cancelled:
            dom.append(('state', '!=', 'cancelled'))
        dom += self._extra_obligation_domain()
        self._limit_check('octa.cheque.obligation', dom)
        rows = []
        state_map = field_labels(self.env, 'octa.cheque.obligation', 'state')
        for ob in self.env['octa.cheque.obligation'].search(dom, order='due_date, id'):
            rows.append({
                'name': ob.name or '', 'group': ob.source_group or '', 'due_date': ob.due_date,
                'total': ob.amount_total, 'reduction': ob.reduction_amount, 'cash_other': ob.cash_other,
                'other_settled': ob.other_settled, 'collected': ob.collected_by_cheque,
                'coverage': ob.coverage_active, 'alt': ob.alt_settled, 'rejected': ob.rejected_unsettled,
                'open': ob.amount_open, 'uncovered': ob.amount_uncovered,
                'state': state_map.get(ob.state, ob.state or ''), 'currency': ob.currency_id.name,
                '_cur': ob.currency_id,
            })
        return rows

    def _cheque_list_columns(self):
        c = self._col
        return [
            c('name', _('Cheque')), c('number', _('Cheque Number')), c('cheque_date', _('Cheque Date'), 'date'),
            c('due_date', _('Presentation Date'), 'date'), c('bank', _('Drawee Bank')),
            c('amount', _('Amount'), 'money'), c('state', _('Status')), c('place', _('Location of Original')),
            c('currency', _('Currency')),
        ]

    def _build_customer(self):
        rows = self._ob_rows('receivable')
        sections = [self._section(_('Obligations and Coverage'), self._ob_columns(), rows, note=self._glossary())]
        dom = self._cheque_domain() + [('direction', '=', 'in')]
        if self.date_from:
            dom.append(('cheque_date', '>=', self.date_from))
        if self.date_to:
            dom.append(('cheque_date', '<=', self.date_to))
        if not self.include_cancelled:
            dom.append(('state', '!=', 'cancelled'))
        self._limit_check('octa.cheque', dom)
        chs = self.env['octa.cheque'].search(dom, order='cheque_date, id')
        sections.append(self._section(
            _('Customer cheques (replaced and returned cheques are excluded from the active coverage; they stay in the history)'),
            self._cheque_list_columns(), [self._row_cheque(c) for c in chs]))
        sections.append(self._state_summary(_('Customer Cheques Summary by Status'), chs, 'amount'))
        return sections

    # ── 2) كشف مورد ────────────────────────────────────────────────
    def _build_supplier(self):
        c = self._col
        sections = [self._section(_('Vendor Payables and Coverage'), self._ob_columns(), self._ob_rows('payable'),
                                  note=self._glossary())]
        partner = self.partner_id.commercial_partner_id
        base = [('company_id', 'in', self._companies().ids), ('partner_id.commercial_partner_id', '=', partner.id),
                ('direction', '=', 'out')]
        if not self.include_cancelled:
            base.append(('state', '!=', 'cancelled'))
        if self.date_from:
            base.append(('cheque_date', '>=', self.date_from))
        if self.date_to:
            base.append(('cheque_date', '<=', self.date_to))
        self._limit_check('octa.cheque', base)
        rows = []
        out_chs = self.env['octa.cheque'].search(base, order='cheque_date, id')
        for ch in out_chs:
            row = self._row_cheque(ch)
            row['stage'] = self._label(field_labels(self.env, 'octa.cheque', 'out_stage'), ch.out_stage)
            row['collected_date'] = ch.collected_date
            rows.append(row)
        cols = [c('name', _('Cheque')), c('number', _('Cheque Number')), c('cheque_date', _('Cheque Date'), 'date'),
                c('due_date', _('Cashing Due Date'), 'date'), c('amount', _('Amount'), 'money'),
                c('state', _('Status')), c('stage', _('Issue Stage')), c('collected_date', _('Cashing Date'), 'date'),
                c('currency', _('Currency'))]
        sections.append(self._section(_('Company cheques issued to the vendor'), cols, rows))
        sections.append(self._state_summary(_('Outgoing Cheques Summary by Status'), out_chs, 'amount'))

        edom = [('company_id', 'in', self._companies().ids), ('supplier_id.commercial_partner_id', '=', partner.id)]
        if not self.include_cancelled:
            edom.append(('state', '!=', 'cancelled'))
        if self.date_from:
            edom.append(('date', '>=', self.date_from))
        if self.date_to:
            edom.append(('date', '<=', self.date_to))
        erows = []
        endorsements = self.env['octa.cheque.endorsement'].search(edom, order='date, id')
        for e in endorsements:
            erows.append({
                'name': e.name, 'cheque_number': e.cheque_number or '', 'drawer': e.drawer_partner_id.name or '',
                'cheque_date': e.cheque_date, 'date': e.date, 'amount': e.cheque_amount,
                'covered': e.covered_amount, 'excess': e.excess_amount,
                'state': dict(e._fields['state']._description_selection(self.env)).get(e.state, e.state),
                'result_date': e.result_date, 'currency': e.currency_id.name, '_cur': e.currency_id,
            })
        ecols = [c('name', _('Endorsement')), c('cheque_number', _('Cheque Number')), c('drawer', _('Drawer (customer)')),
                 c('cheque_date', _('Cheque Date'), 'date'), c('date', _('Delivery Date to the Vendor'), 'date'),
                 c('amount', _('Cheque Amount'), 'money'), c('covered', _('Covered of Its Dues'), 'money'),
                 c('excess', _('Excess'), 'money'), c('state', _('Status')),
                 c('result_date', _('Result Date'), 'date'), c('currency', _('Currency'))]
        sections.append(self._section(
            _('Customer cheques endorsed to this vendor (not an incoming flow of the company bank)'), ecols, erows,
            note=_('An endorsed cheque is the same cheque and is collected by the vendor; it does not count as a collection of the company.')))
        sections.append(self._state_summary(_('Endorsements Summary by Status'), endorsements, 'cheque_amount'))
        return sections

    # ── 3) الاستحقاقات والمتأخرات ───────────────────────────────────
    BUCKETS = ('late', 'today', 'w1', 'm1', 'later')

    def _bucket_labels(self):
        return {
            'late': _('Late'), 'today': _('Today'), 'w1': _('Within 7 days'), 'm1': _('8 to 30 days'),
            'later': _('Beyond 30 days'),
        }

    @staticmethod
    def _bucket(days):
        if days < 0:
            return 'late'
        if days == 0:
            return 'today'
        if days <= 7:
            return 'w1'
        if days <= 30:
            return 'm1'
        return 'later'

    def _build_due(self):
        c = self._col
        today = fields.Date.context_today(self)
        dom = self._cheque_domain() + [('state', '=', 'open'), ('purpose', '=', 'payment')]
        if self.date_from:
            dom.append(('due_date_eff', '>=', self.date_from))
        if self.date_to:
            dom.append(('due_date_eff', '<=', self.date_to))
        self._limit_check('octa.cheque', dom)
        labels = self._bucket_labels()
        rows, summary = [], defaultdict(lambda: [0, 0.0])
        for ch in self.env['octa.cheque'].search(dom, order='due_date_eff, id'):
            days = (ch.due_date_eff - today).days if ch.due_date_eff else 0
            b = self._bucket(days)
            row = self._row_cheque(ch)
            row.update({'days': days, 'bucket': labels[b], 'custody': self._label(field_labels(self.env, 'octa.cheque', 'custody_type'), ch.custody_type)})
            rows.append(row)
            summary[(ch.currency_id.name, b)][0] += 1
            summary[(ch.currency_id.name, b)][1] += ch.amount
        cols = [c('due_date', _('Presentation Date'), 'date'), c('days', _('Days to Due Date (negative = late)'), 'int'),
                c('bucket', _('Bracket')), c('name', _('Cheque')), c('number', _('Cheque Number')), c('direction', _('Direction')),
                c('partner', _('Customer / Vendor')), c('bank', _('Bank')), c('amount', _('Amount'), 'money', True),
                c('custody', _('Custody')), c('place', _('Location of Original')), c('currency', _('Currency'))]
        sections = [self._section(_('Open Cheques by Presentation Date'), cols, rows,
                                  note=_('The due date is the presentation date; no cheque is collected automatically when its date comes.'))]
        srows = []
        for (cur, b), (cnt, amt) in sorted(summary.items(), key=lambda kv: (self.BUCKETS.index(kv[0][1]), kv[0][0])):
            srows.append({'bucket': labels[b], 'count': cnt, 'amount': amt, 'currency': cur})
        sections.append(self._section(
            _('Categories Summary'), [c('bucket', _('Bracket')), c('count', _('Count'), 'int', True),
                              c('amount', _('Amount'), 'money', True), c('currency', _('Currency'))], srows))
        return sections

    # ── 4) توقع التدفقات ───────────────────────────────────────────
    def _build_forecast(self):
        c = self._col
        dom = self._cheque_domain() + [('state', '=', 'open'), ('purpose', '=', 'payment'),
                                       ('expected_collection_date', '!=', False)]
        if self.date_from:
            dom.append(('expected_collection_date', '>=', self.date_from))
        if self.date_to:
            dom.append(('expected_collection_date', '<=', self.date_to))
        self._limit_check('octa.cheque', dom)
        agg = defaultdict(lambda: {'in': 0.0, 'out': 0.0, 'n_in': 0, 'n_out': 0})
        endorsed = defaultdict(lambda: [0, 0.0])
        for ch in self.env['octa.cheque'].search(dom):
            period = ch.expected_collection_date.strftime('%Y-%m')
            cur = ch.currency_id.name
            if ch.forecast_in:
                agg[(period, cur)]['in'] += ch.forecast_in
                agg[(period, cur)]['n_in'] += 1
            if ch.forecast_out:
                agg[(period, cur)]['out'] += ch.forecast_out
                agg[(period, cur)]['n_out'] += 1
            if ch.direction == 'in' and ch.endorsement_state != 'none':
                endorsed[(period, cur)][0] += 1
                endorsed[(period, cur)][1] += ch.amount
        rows = [{'period': p, 'n_in': v['n_in'], 'in': v['in'], 'n_out': v['n_out'], 'out': v['out'],
                 'net': v['in'] - v['out'], 'currency': cur} for (p, cur), v in sorted(agg.items())]
        cols = [c('period', _('Month')), c('n_in', _('Incoming Count'), 'int', True), c('in', _('Expected Into the Company Bank'), 'money', True),
                c('n_out', _('Outgoing Count'), 'int', True), c('out', _('Expected Outgoing'), 'money', True),
                c('net', _('Net'), 'money', True), c('currency', _('Currency'))]
        sections = [self._section(
            _('Expected cash flow (by expected collection date)'), cols, rows,
            note=_('A forecast, not an actual collection. It depends on the presentation date, the clearing days '
                   'and the holidays in the settings. A cheque endorsed to a vendor is not an incoming flow of the '
                   'company bank.'))]
        erows = [{'period': p, 'count': v[0], 'amount': v[1], 'currency': cur}
                 for (p, cur), v in sorted(endorsed.items())]
        sections.append(self._section(
            _('Customer cheques endorsed to vendors (outside the company bank flow)'),
            [c('period', _('Month')), c('count', _('Count'), 'int', True), c('amount', _('Amount'), 'money', True),
             c('currency', _('Currency'))], erows))
        return sections

    # ── 5) التحصيل / الصرف الفعلي ──────────────────────────────────
    def _build_actual(self):
        c = self._col
        Attempt = self.env['octa.cheque.attempt']
        dom = [('company_id', 'in', self._companies().ids), ('state', '=', 'collected')]
        if self.date_from:
            dom.append(('result_date', '>=', self.date_from))
        if self.date_to:
            dom.append(('result_date', '<=', self.date_to))
        if self.direction != 'all':
            dom.append(('cheque_id.direction', '=', self.direction))
        if self.bank_id:
            dom.append(('collecting_bank_id', '=', self.bank_id.id))
        if self.partner_id:
            dom.append(('cheque_id.partner_id.commercial_partner_id', '=', self.partner_id.commercial_partner_id.id))
        if self.holder_id:
            dom.append(('cheque_id.holder_id', '=', self.holder_id.id))
        dom += self._extra_cheque_domain_via('cheque_id')
        self._limit_check('octa.cheque.attempt', dom)
        company_rows, supplier_rows = [], []
        for a in Attempt.search(dom, order='result_date, id'):
            ch = a.cheque_id
            row = {
                'date': a.result_date, 'name': ch.name, 'number': ch.cheque_number or '',
                'partner': ch.partner_id.name or '', 'direction': dict(ch._fields['direction']._description_selection(self.env))[ch.direction],
                'amount': ch.amount, 'bank': a.collecting_bank_id.name or '', 'bank_ref': a.bank_ref or '',
                'currency': ch.currency_id.name, '_cur': ch.currency_id,
            }
            (supplier_rows if a.kind == 'supplier' else company_rows).append(row)
        cols = [c('date', _('Result Date'), 'date'), c('name', _('Cheque')), c('number', _('Cheque Number')),
                c('direction', _('Direction')), c('partner', _('Customer / Vendor')), c('amount', _('Amount'), 'money', True),
                c('bank', _('Collection Bank')), c('bank_ref', _('Bank Reference')), c('currency', _('Currency'))]
        return [
            self._section(_('Actual collection through the company bank'), cols, company_rows,
                          note=_('Only cheques with a collection result recorded from the bank are counted; the delivery to the bank and the cheque date are not.')),
            self._section(_('Collected by the vendor after the endorsement (does not enter the company bank)'), cols, supplier_rows),
        ]

    # ── 6) مصاريف البنوك والرفض والسداد البديل ──────────────────────
    def _build_bank_costs(self):
        c = self._col
        Attempt = self.env['octa.cheque.attempt']
        comp = [('company_id', 'in', self._companies().ids)]
        adom = comp + [('state', 'in', ('collected', 'rejected')), ('fees', '>', 0)]
        rdom = comp + [('state', '=', 'rejected')]
        for dom in (adom, rdom):
            if self.date_from:
                dom.append(('result_date', '>=', self.date_from))
            if self.date_to:
                dom.append(('result_date', '<=', self.date_to))
            if self.bank_id:
                dom.append(('collecting_bank_id', '=', self.bank_id.id))
            if self.partner_id:
                dom.append(('cheque_id.partner_id.commercial_partner_id', '=', self.partner_id.commercial_partner_id.id))
            dom += self._extra_cheque_domain_via('cheque_id')
        self._limit_check('octa.cheque.attempt', adom)
        self._limit_check('octa.cheque.attempt', rdom)
        fee_rows = []
        for a in Attempt.search(adom, order='result_date, id'):
            fee_rows.append({'date': a.result_date, 'name': a.cheque_id.name, 'number': a.cheque_id.cheque_number or '',
                             'bank': a.collecting_bank_id.name or '', 'bank_ref': a.bank_ref or '',
                             'fees': a.fees, 'note': a.fee_note or '', 'currency': a.currency_id.name,
                             '_cur': a.currency_id})
        rej_rows = []
        for a in Attempt.search(rdom, order='result_date, id'):
            ch = a.cheque_id
            rej_rows.append({'date': a.result_date, 'name': ch.name, 'number': ch.cheque_number or '',
                             'partner': ch.partner_id.name or '', 'amount': ch.amount,
                             'reason': a.reject_reason_id.name or '', 'text': a.reject_text or '',
                             'unsettled': ch.economic_remaining if ch.state == 'rejected' else 0.0,
                             'state': self._label(field_labels(self.env, 'octa.cheque', 'state'), ch.state), 'currency': ch.currency_id.name,
                             '_cur': ch.currency_id})
        sdom = comp + [('state', '=', 'done')]
        if self.date_from:
            sdom.append(('date', '>=', self.date_from))
        if self.date_to:
            sdom.append(('date', '<=', self.date_to))
        if self.partner_id:
            sdom.append(('partner_id.commercial_partner_id', '=', self.partner_id.commercial_partner_id.id))
        sdom += self._extra_cheque_domain_via('cheque_id')
        alt_rows = []
        for s in self.env['octa.cheque.alt.settlement'].search(sdom, order='date, id'):
            alt_rows.append({'date': s.date, 'name': s.name, 'cheque': s.cheque_id.name,
                             'partner': s.partner_id.name or '',
                             'kind': dict(s._fields['kind']._description_selection(self.env)).get(s.kind, s.kind), 'amount': s.amount,
                             'circulating': _('Yes') if s.circulating else '', 'currency': s.currency_id.name,
                             '_cur': s.currency_id})
        cdom = comp + [('state', '=', 'rejected'), ('custody_type', '!=', 'company')]
        if self.partner_id:
            cdom.append(('partner_id.commercial_partner_id', '=', self.partner_id.commercial_partner_id.id))
        cdom += self._extra_cheque_domain()
        away_rows = []
        for ch in self.env['octa.cheque'].search(cdom, order='id'):
            away_rows.append({'name': ch.name, 'number': ch.cheque_number or '', 'partner': ch.partner_id.name or '',
                              'amount': ch.amount, 'place': ch.place_text or '',
                              'withdrawal': dict(ch._fields['withdrawal_state']._description_selection(self.env)).get(ch.withdrawal_state, ''),
                              'follow': dict(ch._fields['follow_up']._description_selection(self.env)).get(ch.follow_up, ''),
                              'currency': ch.currency_id.name, '_cur': ch.currency_id})
        return [
            self._section(_('Bank Charges'), [
                c('date', _('Date'), 'date'), c('name', _('Cheque')), c('number', _('Cheque Number')), c('bank', _('Bank')),
                c('bank_ref', _('Bank Reference')), c('fees', _('Charges'), 'money', True), c('note', _('Description')),
                c('currency', _('Currency'))], fee_rows),
            self._section(_('Rejected Cheques'), [
                c('date', _('Rejection Date'), 'date'), c('name', _('Cheque')), c('number', _('Cheque Number')),
                c('partner', _('Customer / Vendor')), c('amount', _('Amount'), 'money', True), c('reason', _('Rejection Category')),
                c('text', _('Original Reason')), c('unsettled', _('Remaining After Substitute Settlement'), 'money', True),
                c('state', _('Current Status')), c('currency', _('Currency'))], rej_rows,
                note=_('A rejection is an event that stays in the history; the substitute settlement reduces the balance without erasing it.')),
            self._section(_('Substitute Settlement'), [
                c('date', _('Date'), 'date'), c('name', _('Settlement')), c('cheque', _('Cheque')), c('partner', _('Party')),
                c('kind', _('Type')), c('amount', _('Amount'), 'money', True), c('circulating', _('Original in circulation')),
                c('currency', _('Currency'))], alt_rows),
            self._section(_('Rejected cheques not returned yet (original outside the company)'), [
                c('name', _('Cheque')), c('number', _('Cheque Number')), c('partner', _('Customer / Vendor')),
                c('amount', _('Amount'), 'money', True), c('place', _('Location of Original')), c('withdrawal', _('Withdrawal Request')),
                c('follow', _('Follow-up')), c('currency', _('Currency'))], away_rows),
        ]

    # ── 7) قائمة الشيكات ───────────────────────────────────────────
    def _build_cheques(self):
        c = self._col
        dom = self._cheque_domain()
        if self.date_from:
            dom.append(('cheque_date', '>=', self.date_from))
        if self.date_to:
            dom.append(('cheque_date', '<=', self.date_to))
        if not self.include_cancelled:
            dom.append(('state', '!=', 'cancelled'))
        self._limit_check('octa.cheque', dom)
        rows = []
        chs = self.env['octa.cheque'].search(dom, order='cheque_date, id')
        for ch in chs:
            row = self._row_cheque(ch)
            row.update({'allocated': ch.allocated_amount, 'unallocated': ch.unallocated_amount,
                        'alt': ch.alt_settled_total,
                        'kind': dict(ch._fields['payment_kind']._description_selection(self.env)).get(ch.payment_kind, '')})
            rows.append(row)
        cols = [c('name', _('Cheque')), c('direction', _('Direction')), c('kind', _('Cheque Type')), c('number', _('Cheque Number')),
                c('cheque_date', _('Cheque Date'), 'date'), c('due_date', _('Presentation Date'), 'date'),
                c('partner', _('Customer / Vendor')), c('bank', _('Drawee Bank')),
                c('amount', _('Amount'), 'money'), c('allocated', _('Allocated'), 'money'),
                c('unallocated', _('Unallocated'), 'money'), c('alt', _('Settled by Substitute'), 'money'),
                c('state', _('Status')), c('place', _('Location of Original')), c('currency', _('Currency'))]
        return [self._section(_('Cheques'), cols, rows),
                self._state_summary(_('Cheques Summary by Status'), chs, 'amount')]

    # ═════════════════════════ التصدير ═════════════════════════════════
    @staticmethod
    def _csv_safe(value):
        if isinstance(value, str) and value[:1] in ('=', '+', '-', '@', '\t', '\r'):
            return "'" + value
        return value

    def _to_csv(self, title, filters, sections):
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow([title])
        w.writerow([filters])
        for sec in sections:
            w.writerow([])
            w.writerow([sec['title']])
            w.writerow([col['label'] for col in sec['columns']])
            for r in sec['rows']:
                line = []
                for col in sec['columns']:
                    v = r.get(col['key'])
                    if col['type'] == 'date':
                        v = v.isoformat() if v else ''
                    elif col['type'] == 'money':
                        v = '%.2f' % (v or 0.0)                      # رقم (قد يكون سالبًا): لا يُعامل كنص
                    elif col['type'] == 'int':
                        v = '' if v is None else str(int(v))
                    else:
                        v = '' if v is None or v is False else self._csv_safe(str(v))
                    line.append(v)
                w.writerow(line)
            for t in sec['totals']:
                line = []
                for i, col in enumerate(sec['columns']):
                    if col['total']:
                        line.append('%.2f' % t['values'].get(col['key'], 0.0))
                    else:
                        line.append(_('Total %s', t['currency']) if i == 0 else '')
                w.writerow(line)
        return b'\xef\xbb\xbf' + buf.getvalue().encode('utf-8')      # BOM ليفتح Excel العربية صحيحة

    def _to_xlsx(self, title, filters, sections):
        import xlsxwriter
        out = io.BytesIO()
        wb = xlsxwriter.Workbook(out, {'in_memory': True})
        base = {'font_name': 'Tahoma', 'font_size': 10, 'valign': 'top'}
        f_title = wb.add_format({**base, 'bold': True, 'font_size': 14, 'font_color': '#14532D'})
        f_meta = wb.add_format({**base, 'font_color': '#6B7280'})
        f_head = wb.add_format({**base, 'bold': True, 'bg_color': '#DCFCE7', 'font_color': '#14532D',
                                'border': 1, 'align': 'center', 'text_wrap': True})
        f_text = wb.add_format({**base, 'border': 1, 'text_wrap': True})
        f_money = wb.add_format({**base, 'border': 1, 'num_format': '#,##0.00'})
        f_int = wb.add_format({**base, 'border': 1, 'num_format': '#,##0', 'align': 'center'})
        f_date = wb.add_format({**base, 'border': 1, 'num_format': 'yyyy-mm-dd', 'align': 'center'})
        f_tot = wb.add_format({**base, 'bold': True, 'bg_color': '#F0FDF4', 'border': 1, 'num_format': '#,##0.00'})
        f_tot_t = wb.add_format({**base, 'bold': True, 'bg_color': '#F0FDF4', 'border': 1})
        used = set()
        for idx, sec in enumerate(sections, 1):
            name = _BAD_SHEET.sub(' ', sec['title'])[:28].strip() or 'Sheet'
            name = '%d-%s' % (idx, name)
            while name in used:
                name += '_'
            used.add(name)
            ws = wb.add_worksheet(name[:31])
            ws.right_to_left()
            ws.write_string(0, 0, '%s — %s' % (title, sec['title']), f_title)
            ws.write_string(1, 0, filters, f_meta)
            row0 = 3
            for ci, col in enumerate(sec['columns']):
                ws.write_string(row0, ci, col['label'], f_head)
                ws.set_column(ci, ci, 16 if col['type'] in ('money', 'date', 'int') else 24)
            for ri, r in enumerate(sec['rows'], row0 + 1):
                for ci, col in enumerate(sec['columns']):
                    v = r.get(col['key'])
                    if col['type'] == 'date':
                        if v:
                            ws.write_datetime(ri, ci, fields.Datetime.to_datetime(v), f_date)
                        else:
                            ws.write_blank(ri, ci, None, f_date)
                    elif col['type'] == 'money':
                        ws.write_number(ri, ci, v or 0.0, f_money)
                    elif col['type'] == 'int':
                        ws.write_number(ri, ci, v or 0, f_int)
                    else:
                        ws.write_string(ri, ci, '' if v in (None, False) else str(v), f_text)
            last = row0 + len(sec['rows']) + 1
            for t in sec['totals']:
                for ci, col in enumerate(sec['columns']):
                    if col['total']:
                        ws.write_number(last, ci, t['values'].get(col['key'], 0.0), f_tot)
                    else:
                        ws.write_string(last, ci, _('Total %s', t['currency']) if ci == 0 else '', f_tot_t)
                last += 1
            if sec['note']:
                ws.write_string(last + 1, 0, sec['note'], f_meta)
            ws.freeze_panes(row0 + 1, 0)
        if not sections:
            wb.add_worksheet('Empty')
        wb.close()
        return out.getvalue()


class ReportStatement(models.AbstractModel):
    _name = 'report.octa_cheque_management.report_statement_doc'
    _inherit = 'octa.cheque.report.base'
    _description = 'Cheque Statements Document'
    _report_model = 'octa.cheque.report.wizard'

    @api.model
    def _report_values(self, docs, data):
        vals = super()._report_values(docs, data)
        statements = {}
        for wiz in docs:
            title, filters, sections = wiz._build_all()
            statements[wiz.id] = {'title': title, 'filters': filters, 'sections': sections}
        vals['statements'] = statements
        return vals
