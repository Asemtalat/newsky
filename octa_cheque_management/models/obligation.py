# -*- coding: utf-8 -*-
import psycopg2.errors

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare, float_is_zero

from .common import bool_search


class OctaChequeObligation(models.Model):
    """الالتزام: قسط عميل (مستحق قبض) أو مستحق مورد (مستحق دفع).

    الاتجاه هو اتجاه المال لا صفة الشريك: «مستحق دفع» يشمل ما ترده الشركة لعميل بإشعار دائن، و«مستحق قبض»
    يشمل ما يرده مورد للشركة بإشعار دائن منه؛ فيُسدَّد الرد بشيك كأي التزام.

    كيان دائم مستقل عن أي SQL view. مصدر الالتزام (قسط عقد، تقنين، ...) يُربط في
    موديولات الربط بعلاقات Many2one حقيقية (ondelete=restrict) مع قيد فريد، فلا يوجد
    model/res_id غير محمي. قيمة الالتزام وتاريخه وفاتورته تُشتق من المصدر عند وجوده.
    """
    _name = 'octa.cheque.obligation'
    _description = 'Obligation (installment / due)'
    _inherit = ['mail.thread']
    _order = 'due_date, id'
    _check_company_auto = True

    name = fields.Char(string='Obligation', compute='_compute_name', store=True, index='trigram', translate=True)
    company_id = fields.Many2one('res.company', string='Company', required=True, index=True,
                                 default=lambda s: s.env.company)
    direction = fields.Selection([
        ('receivable', 'Receivable (customer)'), ('payable', 'Payable (vendor)'),
    ], string='Direction', required=True, default='receivable', index=True)
    source_kind = fields.Selection([
        ('manual', 'Manual'), ('invoice', 'Invoice / Document'),
    ], string='Source', required=True, default='manual', index=True)
    partner_id = fields.Many2one('res.partner', string='Partner', required=True, index=True,
                                 check_company=True)
    currency_id = fields.Many2one('res.currency', string='Currency', required=True,
                                  default=lambda s: s.env.company.currency_id)
    description = fields.Char(string='Description')
    source_group = fields.Char(string='Contract / Group', compute='_compute_source_group', store=True, index=True,
                               help='The grouping reference shown in the filters (set by the linking module, such as the contract).')
    manual_due_date = fields.Date(string='Due Date (manual)', tracking=True)
    due_date = fields.Date(string='Due Date', compute='_compute_due_date', store=True, index=True)
    amount_manual = fields.Monetary(string='Amount (manual)', currency_field='currency_id', tracking=True)
    amount_scheduled = fields.Monetary(string='Scheduled Installment Amount', currency_field='currency_id',
                                       compute='_compute_amount_scheduled', store=True)
    amount_total = fields.Monetary(string='Obligation Amount', currency_field='currency_id',
                                   compute='_compute_amount_total', store=True,
                                   help='The amount of the posted invoice if there is one, otherwise the scheduled amount.')
    amount_mismatch = fields.Boolean(string='Difference between the Installment and the Invoice', compute='_compute_amount_total', store=True)
    manual_cancelled = fields.Boolean(string='Cancelled Manually', copy=False, tracking=True)

    # فهارس الحقول الثلاثة الآتية ضرورية للأداء على مستوى القاعدة كلها: كل تعديل في حالة فاتورة أو سدادها أو
    # إجماليها أو متبقيها (أي فاتورة، ولو لا علاقة لها بالشيكات) يجعل Odoo يبحث هنا عن الالتزامات المرتبطة بها عبر
    # effective_invoice_id؛ بلا فهرس يصير كل بحث مسحًا كاملًا لجدول الالتزامات يتضاعف مع كل دفعة وكل ترحيل. وكذلك
    # حذف أي فاتورة يفحص هذه الأعمدة (مفاتيح أجنبية restrict).
    invoice_id = fields.Many2one('account.move', string='Invoice / Document (manual)', copy=False,
                                 ondelete='restrict', check_company=True, index='btree_not_null',
                                 domain="[('move_type', 'in', direction == 'payable' and ['in_invoice', 'out_refund'] "
                                        "or ['out_invoice', 'in_refund']), "
                                        "('state', '=', 'posted'), ('payment_state', 'in', ('not_paid', 'partial')), "
                                        "('commercial_partner_id', '=', partner_commercial_id)]")
    partner_commercial_id = fields.Many2one('res.partner', related='partner_id.commercial_partner_id',
                                            string='Partner (commercial entity)')
    source_invoice_id = fields.Many2one('account.move', string='Source Invoice', compute='_compute_source_invoice',
                                        store=True, ondelete='restrict', index='btree_not_null')
    effective_invoice_id = fields.Many2one('account.move', string='Invoice', compute='_compute_effective_invoice',
                                           store=True, index='btree_not_null')
    inv_state = fields.Selection(related='effective_invoice_id.state', string='Invoice Status', store=True)
    inv_payment_state = fields.Selection(related='effective_invoice_id.payment_state', string='Settlement Status',
                                         store=True)
    inv_total = fields.Monetary(related='effective_invoice_id.amount_total', string='Invoice Total',
                                store=True, currency_field='currency_id')
    inv_residual = fields.Monetary(related='effective_invoice_id.amount_residual', string='Invoice Balance',
                                   store=True, currency_field='currency_id')

    allocation_ids = fields.One2many('octa.cheque.allocation', 'obligation_id', string='Allocations')

    # ── تعريفات الأرصدة (تراجع التداخل بينها في README) ─────────────
    reduction_amount = fields.Monetary(string='Reductions (credit notes)', currency_field='currency_id',
                                       compute='_compute_invoice_settlement', store=True)
    cash_other = fields.Monetary(string='Collected by Payments outside the Cheques', currency_field='currency_id',
                                 compute='_compute_invoice_settlement', store=True)
    other_settled = fields.Monetary(string='Settled in Accounting with an Entry (non-cash)', currency_field='currency_id',
                                    compute='_compute_invoice_settlement', store=True)
    coverage_active = fields.Monetary(string='Covered by Active Cheques', compute='_compute_coverage', store=True,
                                      currency_field='currency_id')
    collected_by_cheque = fields.Monetary(string='Collected by Cheques', compute='_compute_coverage', store=True,
                                          currency_field='currency_id')
    alt_settled = fields.Monetary(string='Settled by Substitute', compute='_compute_coverage', store=True,
                                  currency_field='currency_id')
    rejected_unsettled = fields.Monetary(string='Unsettled Rejections', compute='_compute_coverage', store=True,
                                         currency_field='currency_id')
    advance_available = fields.Monetary(
        string='Open Advance Payments of the Partner', compute='_compute_advance_available', currency_field='currency_id',
        help='Advance balances of this partner, already collected / cashed and not allocated yet. They can '
             'be allocated to this obligation with a transfer entry (no new bank entry).')
    collected_actual = fields.Monetary(string='Actually Collected', compute='_compute_open', store=True,
                                       currency_field='currency_id')
    amount_net = fields.Monetary(string='Net Obligation after Reductions', compute='_compute_open', store=True,
                                 currency_field='currency_id')
    amount_open = fields.Monetary(string='Still Due', compute='_compute_open', store=True,
                                  currency_field='currency_id')
    amount_uncovered = fields.Monetary(string='Uncovered', compute='_compute_open', store=True,
                                       currency_field='currency_id')
    amount_over_covered = fields.Monetary(string='Excess Coverage', compute='_compute_open', store=True,
                                          currency_field='currency_id')
    amount_excess_collected = fields.Monetary(
        string='Collected more than the obligation', compute='_compute_open', store=True, currency_field='currency_id',
        help='The amount actually collected exceeds the net obligation: check for double payment (cash + cheque for the same installment) before any accounting treatment.')
    state = fields.Selection([
        ('open', 'Open'), ('closed', 'Settled'), ('cancelled', 'Cancelled'),
    ], string='Status', compute='_compute_open', store=True, index=True)

    is_overdue = fields.Boolean(string='Late?', compute='_compute_overdue', search='_search_is_overdue')
    days_late = fields.Integer(string='Days Late', compute='_compute_overdue')
    cheque_count = fields.Integer(string='Number of Cheques', compute='_compute_cheque_count')

    # ── hooks تُعاد كتابتها في موديولات الربط ───────────────────────
    def _source_amount(self):
        self.ensure_one()
        return self.amount_manual

    def _source_due_date(self):
        self.ensure_one()
        return self.manual_due_date

    def _source_invoice(self):
        self.ensure_one()
        return self.env['account.move']

    def _source_active(self):
        self.ensure_one()
        return True

    def _source_label(self):
        self.ensure_one()
        return self.description or ''

    def _source_group(self):
        self.ensure_one()
        return self.invoice_id.name or ''

    # ── computes ────────────────────────────────────────────────────
    @api.depends('description', 'partner_id', 'due_date', 'source_kind', 'amount_manual')
    def _compute_name(self):
        # written in every language: the reader may not use the language of whoever created the contract
        langs = [code for code, _name in self.env['res.lang'].get_installed()]
        for rec in self:
            for lang in langs:
                rec_lang = rec.with_context(lang=lang)
                rec_lang.name = ' - '.join(filter(None, [
                    rec_lang._obligation_label(), rec.partner_id.name,
                    fields.Date.to_string(rec.due_date) if rec.due_date else '']))

    def _obligation_label(self):
        return self._source_label() or self.description or _('Obligation')

    @api.depends('source_kind', 'invoice_id')
    def _compute_source_group(self):
        for rec in self:
            rec.source_group = rec._source_group()

    @api.depends('manual_due_date', 'source_kind')
    def _compute_due_date(self):
        for rec in self:
            rec.due_date = rec._source_due_date() or rec.manual_due_date

    @api.depends('amount_manual', 'source_kind')
    def _compute_amount_scheduled(self):
        for rec in self:
            rec.amount_scheduled = rec._source_amount()

    @api.depends('amount_scheduled', 'inv_state', 'inv_total', 'effective_invoice_id')
    def _compute_amount_total(self):
        for rec in self:
            inv = rec.effective_invoice_id
            if inv and rec.inv_state == 'posted':
                rec.amount_total = rec.inv_total
                rec.amount_mismatch = not rec.currency_id.is_zero(rec.inv_total - rec.amount_scheduled) \
                    if rec.source_kind not in ('manual', 'invoice') else False
            else:
                rec.amount_total = rec.amount_scheduled
                rec.amount_mismatch = False

    @api.depends('source_kind')
    def _compute_source_invoice(self):
        for rec in self:
            rec.source_invoice_id = rec._source_invoice()

    @api.depends('invoice_id', 'source_invoice_id')
    def _compute_effective_invoice(self):
        for rec in self:
            rec.effective_invoice_id = rec.source_invoice_id or rec.invoice_id

    @api.depends('effective_invoice_id', 'inv_residual', 'inv_state', 'inv_payment_state')
    def _compute_invoice_settlement(self):
        """يفصل ما سُدّد على الفاتورة إلى: تخفيضات / نقد فعلي خارج محرك الشيكات / قيود تسوية غير نقدية.
        الدفعات المنشأة من محرك الشيكات تُحتسب من التخصيصات حتى لا تُعدّ مرتين."""
        Partial = self.env['account.partial.reconcile']
        for rec in self:
            rec.reduction_amount = rec.cash_other = rec.other_settled = 0.0
            inv = rec.effective_invoice_id
            if not inv or inv.state != 'posted':
                continue
            lines = inv.line_ids.filtered(lambda l: l.account_id.account_type in (
                'asset_receivable', 'liability_payable'))
            if not lines:
                continue
            partials = Partial.sudo().search(['|', ('debit_move_id', 'in', lines.ids),
                                              ('credit_move_id', 'in', lines.ids)])
            cash = reduction = other = 0.0
            for p in partials:
                other_line = p.credit_move_id if p.debit_move_id in lines else p.debit_move_id
                mv = other_line.move_id
                if mv.is_invoice():
                    # مستند مقابل من الطبيعة نفسها: إشعار دائن يخفّض الفاتورة، أو (لالتزام رد) فاتورة مقاصَّة مع الإشعار
                    reduction += p.amount
                elif mv.origin_payment_id or mv.statement_line_id:
                    if mv.origin_payment_id.octa_cheque_id:
                        continue      # يُحتسب عبر تخصيصات الشيك (تحصيل / سداد بديل)
                    cash += p.amount
                elif other_line.octa_allocation_id.is_late:
                    continue          # تخصيص من رصيد دفعة مقدمة: يُحتسب عبر تخصيصات الشيك (محصَّل بشيك)
                else:
                    other += p.amount
            rec.reduction_amount = reduction
            rec.cash_other = cash
            rec.other_settled = other

    @api.depends('allocation_ids.coverage_amount', 'allocation_ids.collected_amount',
                 'allocation_ids.alt_settled_amount', 'allocation_ids.rejected_unsettled')
    def _compute_coverage(self):
        for rec in self:
            allocs = rec.allocation_ids
            rec.coverage_active = sum(allocs.mapped('coverage_amount'))
            rec.collected_by_cheque = sum(allocs.mapped('collected_amount'))
            rec.alt_settled = sum(allocs.mapped('alt_settled_amount'))
            rec.rejected_unsettled = sum(allocs.mapped('rejected_unsettled'))

    @api.depends('amount_total', 'inv_state', 'effective_invoice_id', 'manual_cancelled', 'source_kind',
                 'reduction_amount', 'cash_other', 'coverage_active', 'collected_by_cheque', 'alt_settled')
    def _compute_open(self):
        for rec in self:
            cur = rec.currency_id
            inv = rec.effective_invoice_id
            rec.collected_actual = rec.cash_other + rec.collected_by_cheque + rec.alt_settled
            rec.amount_net = max(rec.amount_total - rec.reduction_amount, 0.0)
            if rec.manual_cancelled or not rec._source_active() or (inv and rec.inv_state == 'cancel'):
                rec.state = 'cancelled'
                rec.amount_open = 0.0
                rec.amount_uncovered = 0.0
                rec.amount_over_covered = rec.coverage_active
                rec.amount_excess_collected = 0.0
                continue
            rec.amount_excess_collected = max(rec.collected_actual - rec.amount_net, 0.0)
            opened = max(rec.amount_net - rec.collected_actual, 0.0)
            rec.amount_open = opened
            rec.state = 'closed' if cur.is_zero(opened) else 'open'
            rec.amount_uncovered = max(opened - rec.coverage_active, 0.0)
            rec.amount_over_covered = max(rec.coverage_active - opened, 0.0)

    @api.depends('due_date', 'amount_open', 'state')
    def _compute_overdue(self):
        today = fields.Date.context_today(self)
        for rec in self:
            late = bool(rec.due_date and rec.due_date < today and rec.state == 'open'
                        and rec.amount_open > 0)
            rec.is_overdue = late
            rec.days_late = (today - rec.due_date).days if late else 0

    def _search_is_overdue(self, operator, value):
        today = fields.Date.context_today(self)
        positive = [('due_date', '<', today), ('state', '=', 'open'), ('amount_open', '>', 0)]
        return bool_search(operator, value, positive)

    def _compute_cheque_count(self):
        data = self.env['octa.cheque.allocation']._read_group(
            [('obligation_id', 'in', self.ids)], ['obligation_id'], ['cheque_id:count_distinct'])
        counts = {ob.id: cnt for ob, cnt in data}
        for rec in self:
            rec.cheque_count = counts.get(rec.id, 0)

    # ── constraints ─────────────────────────────────────────────────
    @api.constrains('amount_manual', 'source_kind')
    def _check_manual_amount(self):
        for rec in self:
            if rec.source_kind in ('manual', 'invoice') and rec.amount_manual < 0:
                raise ValidationError(_('The obligation amount cannot be negative.'))

    @api.constrains('invoice_id', 'partner_id', 'direction', 'company_id', 'currency_id')
    def _check_invoice(self):
        for rec in self:
            inv = rec.invoice_id
            if not inv:
                continue
            if inv.company_id != rec.company_id:
                raise ValidationError(_('The company of the invoice does not match the company of the obligation.'))
            if inv.commercial_partner_id != rec.partner_id.commercial_partner_id:
                raise ValidationError(_('The partner of the invoice does not match the partner of the obligation.'))
            # مستحق قبض: فاتورة عميل، أو إشعار دائن من مورد (المورد يرد للشركة). مستحق دفع: فاتورة مورد، أو إشعار
            # دائن لعميل (الشركة ترد للعميل).
            expected = ('out_invoice', 'in_refund') if rec.direction == 'receivable' else ('in_invoice', 'out_refund')
            if inv.move_type not in expected:
                raise ValidationError(_(
                    'The type of the document does not match the direction of the obligation: "Receivable" for a '
                    'customer invoice or a vendor credit note, and "Payable" for a vendor bill or a customer credit '
                    'note.'))
            if inv.currency_id != rec.currency_id:
                raise ValidationError(_('The currency of the invoice does not match the currency of the obligation.'))

    # ── تسلسل التغطية المتزامنة ──────────────────────────────────────
    def _serialize_coverage(self):
        """يسلسل أي تغطيتين متزامنتين لنفس الالتزام.

        المشكلة: مسودة شيك لا تغيّر أي حقل مخزَّن على الالتزام (التغطية تُحتسب عند الاعتماد)، ومعاملتان لا ترى
        إحداهما الأخرى قبل الاعتماد؛ فتمر مسودتان تغطي كل منهما القسط كله ويتجاوز المجموع المتبقي المستحق.

        * ``FOR UPDATE NOWAIT`` بترتيب المعرّف: إن كانت عملية أخرى تغطي الالتزام الآن يُرفض الطلب برسالة
          مفهومة بدل الانتظار، ولا ينتظر أحد فلا deadlock.
        * ``UPDATE`` شكلي بلا تغيير قيمة: يُنشئ نسخة جديدة من صف الالتزام، فمعاملة بدأت قبل اعتماد غيرها
          (لقطة قديمة، REPEATABLE READ) تفشل بـ SerializationFailure فيُعيدها Odoo تلقائيًا بلقطة جديدة ترى
          التغطية المعتمدة وتقارنها بالمتبقي. القفل وحده لا يكفي لأنه لا يُنشئ نسخة جديدة من الصف."""
        ids = tuple(sorted(set(self.ids)))
        if not ids:
            return
        try:
            with self.env.cr.savepoint(flush=False):
                self.env.cr.execute(
                    'SELECT id FROM octa_cheque_obligation WHERE id IN %s ORDER BY id FOR UPDATE NOWAIT', (ids,))
        except psycopg2.errors.LockNotAvailable:
            raise UserError(_('The obligation is being covered by another operation. Try again in a moment.'))
        self.env.cr.execute('UPDATE octa_cheque_obligation SET write_date = write_date WHERE id IN %s', (ids,))

    # ── CRUD guards ─────────────────────────────────────────────────
    def unlink(self):
        for rec in self:
            if rec.allocation_ids:
                raise UserError(_('An obligation linked to cheque allocations (%s) cannot be deleted. Cancel it instead.', rec.name))
            if self.env['octa.cheque.event'].sudo().search_count([('obligation_id', '=', rec.id)]):
                raise UserError(_('An obligation that has an event log cannot be deleted.'))
        return super().unlink()

    def action_cancel_manual(self):
        self.env['octa.cheque']._require_group('manager')
        for rec in self:
            if rec.source_kind not in ('manual', 'invoice'):
                raise UserError(_('Obligations linked to a source are cancelled from their source.'))
            if rec.allocation_ids.filtered(lambda a: a.state == 'active'):
                raise UserError(_('Stop the active allocations first.'))
            rec.manual_cancelled = True

    def _advance_domain(self):
        """شيكات «دفعة مقدمة» مفتوحة الرصيد لنفس الشريك وفي اتجاه هذا الالتزام (وارد للقبض، صادر للدفع)."""
        self.ensure_one()
        return [('company_id', '=', self.company_id.id), ('payment_kind', '=', 'advance'), ('adv_state', '=', 'open'),
                ('direction', '=', 'in' if self.direction == 'receivable' else 'out'),
                ('partner_commercial_id', '=', self.partner_id.commercial_partner_id.id),
                ('currency_id', '=', self.currency_id.id)]

    @api.depends('partner_id', 'direction', 'state', 'currency_id', 'company_id')
    def _compute_advance_available(self):
        Cheque = self.env['octa.cheque']
        for rec in self:
            if rec.state != 'open' or not rec.partner_id or not rec.company_id:
                rec.advance_available = 0.0
                continue
            rec.advance_available = sum(Cheque.search(rec._advance_domain()).mapped('unallocated_amount'))

    def action_open_partner_advances(self):
        """يفتح دفعات الشريك المقدمة المفتوحة؛ زر «تخصيص الدفعة على فاتورة» في أي منها يقترح هذا الالتزام مباشرة."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Open Advance Payments — %s', self.partner_id.display_name),
            'res_model': 'octa.cheque', 'view_mode': 'list,form', 'domain': self._advance_domain(),
            'context': {'octa_apply_obligation_id': self.id},
        }

    def action_open_cheques(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Obligation Cheques'),
            'res_model': 'octa.cheque', 'view_mode': 'list,form',
            'domain': [('id', 'in', self.allocation_ids.cheque_id.ids)],
        }

    def action_open_invoice(self):
        self.ensure_one()
        if not self.effective_invoice_id:
            raise UserError(_('There is no invoice for this obligation yet.'))
        return {
            'type': 'ir.actions.act_window', 'res_model': 'account.move', 'view_mode': 'form',
            'res_id': self.effective_invoice_id.id,
        }

    def _after_invoice_linked(self):
        """يُستدعى عند ظهور فاتورة مرحّلة للالتزام: يطبّق التخصيصات المعلّقة محاسبيًا."""
        for rec in self:
            rec.allocation_ids.filtered(lambda a: a.state == 'active').mapped('cheque_id')._acc_sync()

    def write(self, vals):
        res = super().write(vals)
        if 'invoice_id' in vals:
            self._after_invoice_linked()
        return res
