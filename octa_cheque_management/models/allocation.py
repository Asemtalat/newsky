# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare

from .common import engine, in_engine, NO_ALLOCATION_KINDS, join_list


class OctaChequeAllocation(models.Model):
    """تخصيص مبلغ من الشيك لالتزام. توزيع داخلي وليس تقسيمًا للورقة ولا تظهيرًا جزئيًا."""
    _name = 'octa.cheque.allocation'
    _description = 'Allocation of a cheque to an obligation'
    _order = 'cheque_id, id'
    _check_company_auto = True

    cheque_id = fields.Many2one('octa.cheque', string='Cheque', required=True, ondelete='cascade', index=True)
    obligation_id = fields.Many2one('octa.cheque.obligation', string='Obligation', required=True,
                                    ondelete='restrict', index=True, check_company=True)
    company_id = fields.Many2one(related='cheque_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='cheque_id.currency_id', store=True)
    direction = fields.Selection(related='obligation_id.direction', string='Allocation Side', store=True)
    partner_id = fields.Many2one(related='obligation_id.partner_id', store=True, string='Partner')
    due_date = fields.Date(related='obligation_id.due_date', string='Obligation Due Date')
    obligation_open = fields.Monetary(related='obligation_id.amount_open', string='Obligation Balance',
                                      currency_field='currency_id')
    amount = fields.Monetary(string='Allocated Amount', currency_field='currency_id', required=True)
    state = fields.Selection([('active', 'Active'), ('released', 'Stopped')], string='Status',
                             default='active', required=True, index=True, copy=False)
    endorsement_id = fields.Many2one('octa.cheque.endorsement', string='Endorsement', ondelete='restrict',
                                     copy=False, index=True)
    release_reason = fields.Char(string='Stop Reason', copy=False)
    release_date = fields.Date(string='Stop Date', copy=False)
    superseded_by_id = fields.Many2one('octa.cheque.allocation', string='Replaced by', copy=False)
    date = fields.Date(string='Allocation Date', default=fields.Date.context_today)
    is_late = fields.Boolean(
        string='From an Advance Balance', copy=False, readonly=True,
        help='An allocation added after an "Advance payment" cheque was collected / cashed: it is settled '
             'with a transfer entry from the advance payments account to the customer / vendor account, and '
             'no new bank entry is created for it.')

    cheque_state = fields.Selection(related='cheque_id.state', string='Cheque Status', store=True)
    cheque_direction = fields.Selection(related='cheque_id.direction', store=True)
    coverage_amount = fields.Monetary(string='Active Coverage', compute='_compute_amounts', store=True,
                                      currency_field='currency_id')
    collected_amount = fields.Monetary(string='Collected', compute='_compute_amounts', store=True,
                                       currency_field='currency_id')
    alt_settled_amount = fields.Monetary(string='Settled by Substitute', compute='_compute_alt', store=True,
                                         currency_field='currency_id')
    rejected_unsettled = fields.Monetary(string='Unsettled Rejection', compute='_compute_amounts', store=True,
                                         currency_field='currency_id')
    alt_line_ids = fields.One2many('octa.cheque.alt.settlement.line', 'allocation_id', string='Substitute Settlement Lines')
    counter_line_ids = fields.One2many('octa.cheque.alt.settlement.line', 'counter_allocation_id',
                                       help='The three-party settlement lines for which this allocation is the matching side (vendor side).', string='Matching Lines')
    acc_status = fields.Selection([
        ('none', 'No Entry'), ('booked', 'Booked in Notes Receivable'), ('uc', 'Under Collection'),
        ('endorsed', 'Booked with the Vendor'), ('issued', 'Booked in Notes Payable'), ('paid', 'Settled in Accounting'),
    ], string='Accounting Status', default='none', required=True, copy=False, index=True)
    acc_pending = fields.Boolean(string='Posting Pending', copy=False, index=True,
                                 help='A required accounting step is not carried out yet (for example, waiting for a posted invoice).')
    acc_note = fields.Char(string='Pending Reason', copy=False)

    _amount_positive = models.Constraint('CHECK(amount > 0)', 'The allocation amount must be greater than zero.')

    @api.depends('amount', 'state', 'cheque_id.state', 'cheque_id.endorsement_state', 'alt_settled_amount')
    def _compute_amounts(self):
        for rec in self:
            cheque_state = rec.cheque_id.state
            active = rec.state == 'active'
            rec.coverage_amount = rec.amount if active and cheque_state == 'open' else 0.0
            rec.collected_amount = rec.amount if active and cheque_state in ('collected', 'cashed') else 0.0
            rec.rejected_unsettled = max(rec.amount - rec.alt_settled_amount, 0.0) \
                if active and cheque_state == 'rejected' else 0.0

    @api.depends('alt_line_ids.amount', 'alt_line_ids.state', 'counter_line_ids.amount', 'counter_line_ids.state')
    def _compute_alt(self):
        for rec in self:
            lines = (rec.alt_line_ids | rec.counter_line_ids).filtered(lambda l: l.state == 'done')
            rec.alt_settled_amount = sum(lines.mapped('amount'))

    # ── التحقق ───────────────────────────────────────────────────────
    @api.constrains('amount', 'cheque_id', 'obligation_id', 'state')
    def _check_allocation(self):
        for rec in self:
            ch = rec.cheque_id
            ob = rec.obligation_id
            if rec.state != 'active':
                continue
            if ch.purpose == 'guarantee':
                raise ValidationError(_('A guarantee cheque is not allocated to settle obligations. Convert it to settlement first with an approved action.'))
            if ch.payment_kind in NO_ALLOCATION_KINDS:
                raise ValidationError(_('A "%s" cheque is not allocated to obligations.',
                                        dict(ch._fields['payment_kind']._description_selection(self.env)).get(ch.payment_kind)))
            if rec.is_late and (ch.payment_kind != 'advance' or rec.endorsement_id):
                raise ValidationError(_('Allocation from an advance balance is only for "Advance payment" cheques.'))
            if ob.company_id != ch.company_id:
                raise ValidationError(_('The company of the obligation does not match the company of the cheque.'))
            if ob.currency_id != ch.currency_id:
                raise ValidationError(_(
                    'Allocation across currencies is not supported: the cheque is in %(c1)s and the obligation in %(c2)s.',
                    c1=ch.currency_id.name, c2=ob.currency_id.name))
            if ch.direction == 'in':
                # الشيك الوارد: يخصَّص لمستحقات العميل، أو (عبر التظهير) لمستحقات المورد
                if ob.direction == 'receivable':
                    if ob.partner_id.commercial_partner_id != ch.partner_id.commercial_partner_id:
                        raise ValidationError(_(
                            'The obligation belongs to "%(ob)s" while the debtor of the cheque is "%(ch)s".',
                            ob=ob.partner_id.display_name, ch=ch.partner_id.display_name))
                elif not rec.endorsement_id:
                    raise ValidationError(_('An incoming cheque is allocated to a vendor payable through the endorsement only.'))
            else:
                if ob.direction != 'payable':
                    raise ValidationError(_('An outgoing cheque is allocated to vendor payables only.'))
                if ob.partner_id.commercial_partner_id != ch.partner_id.commercial_partner_id:
                    raise ValidationError(_('The obligation belongs to a vendor other than the payee of the cheque.'))
            # مجموع التخصيصات النشطة لكل جهة ≤ قيمة الورقة
            for side in {'receivable', 'payable'}:
                total = sum(ch.allocation_ids.filtered(
                    lambda a: a.state == 'active' and a.direction == side).mapped('amount'))
                if float_compare(total, ch.amount, precision_rounding=ch.currency_id.rounding) > 0:
                    raise ValidationError(_(
                        'The allocations total (%(t)s) exceeds the cheque amount (%(a)s).',
                        t=ch.currency_id.format(total), a=ch.currency_id.format(ch.amount)))

    @api.constrains('amount', 'obligation_id', 'state')
    def _check_over_coverage(self):
        """منع التغطية الزائدة للالتزام وقت التخصيص: مجموع التغطيات النشطة ≤ المتبقي المستحق.
        (التحصيل الزائد بعد السداد البديل يُعرض كاستثناء ولا يُمنع لأنه واقع فعلي.)

        المقارنة بالصافي: ما سُدّد بديلًا من تخصيص خُصم فعلًا من «المتبقي المستحق»، فلا يُحسب تغطية مرة ثانية.
        بدون ذلك يُرفض اختصار تخصيص شيك قائم إلى قيمة المسدد بديلًا (العميل سدد نقدًا قبل الاستحقاق ويسترد شيكه،
        أو يستبدله بشيك بالباقي) مع أن الاختصار يُنقص التغطية ولا يزيدها."""
        def net(al):
            return max(al.amount - al.alt_settled_amount, 0.0)

        for rec in self:
            if rec.state != 'active' or rec.cheque_id.state not in ('draft', 'open'):
                continue
            ob = rec.obligation_id
            own = net(rec)
            if float_compare(own, 0.0, precision_rounding=ob.currency_id.rounding) <= 0:
                continue        # مسدد بديلًا بالكامل: أثر تاريخي للسداد لا يغطي شيئًا جديدًا
            if ob.state == 'cancelled':
                raise ValidationError(_('Obligation "%s" is cancelled and cannot be covered.', ob.name))
            others = sum(net(a) for a in ob.allocation_ids.filtered(
                lambda a: a.id != rec.id and a.state == 'active'
                and a.cheque_id.state in ('draft', 'open')))
            if float_compare(others + own, ob.amount_open,
                             precision_rounding=ob.currency_id.rounding) > 0:
                raise ValidationError(_(
                    'The allocation exceeds what is still due on obligation "%(ob)s": covered after the allocation '
                    '%(cov)s, still due %(open)s.',
                    ob=ob.name, cov=ob.currency_id.format(others + own),
                    open=ob.currency_id.format(ob.amount_open)))

    # ── حراسة التعديل ───────────────────────────────────────────────
    @api.model_create_multi
    def create(self, vals_list):
        covered = set()
        for vals in vals_list:
            ch = self.env['octa.cheque'].browse(vals.get('cheque_id'))
            if ch and ch.state != 'draft' and not in_engine():
                raise UserError(_('An allocation cannot be added directly to an approved cheque; use the "Add Allocation" button.'))
            if vals.get('is_late') and not in_engine():
                raise UserError(_('Allocation from an advance balance is done with the "Add Allocation" button of the cheque only.'))
            if vals.get('obligation_id') and vals.get('state', 'active') == 'active' \
                    and (not ch or ch.state in ('draft', 'open')):
                covered.add(vals['obligation_id'])
        # تسلسل التغطية قبل الإدراج: مسودتان متزامنتان لنفس الالتزام لا ترى إحداهما الأخرى
        self.env['octa.cheque.obligation'].browse(sorted(covered))._serialize_coverage()
        return super().create(vals_list)

    def write(self, vals):
        if {'acc_status', 'acc_pending', 'acc_note', 'release_reason', 'release_date', 'superseded_by_id',
                'is_late'} & set(vals) and not in_engine():
            raise UserError(_('The accounting status and the stop change from the cheque actions only.'))
        protected = {'cheque_id', 'obligation_id', 'amount', 'state', 'endorsement_id', 'direction'}
        if protected & set(vals) and not in_engine():
            for rec in self:
                if rec.cheque_id.state != 'draft':
                    raise UserError(_('An allocation of an approved cheque cannot be edited; stop it and create another one.'))
        if {'amount', 'obligation_id', 'state'} & set(vals) and vals.get('state', 'active') == 'active':
            live = self.filtered(lambda a: (a.state == 'active' or vals.get('state') == 'active')
                                 and a.cheque_id.state in ('draft', 'open'))
            (live.obligation_id | self.env['octa.cheque.obligation'].browse(vals.get('obligation_id') or []))\
                ._serialize_coverage()
        return super().write(vals)

    def unlink(self):
        for rec in self:
            if rec.cheque_id.state != 'draft' and not in_engine():
                raise UserError(_('An allocation of an approved cheque cannot be deleted; stop it instead, to keep the history.'))
        return super().unlink()

    # ── إجراءات ──────────────────────────────────────────────────────
    def action_release(self, reason=None, superseded_by=None):
        """إيقاف التغطية النشطة كاملة مع الاحتفاظ بالتاريخ."""
        with engine():
            for rec in self:
                if rec.state != 'active':
                    continue
                if rec.alt_settled_amount:
                    raise UserError(_('An allocation with a recorded substitute settlement cannot be stopped; it is only reduced to the amount settled by substitute.'))
                if rec.cheque_id.state in ('collected', 'cashed'):
                    raise UserError(_('An allocation of a collected/cashed cheque cannot be stopped.'))
                rec.write({
                    'state': 'released',
                    'release_reason': reason or _('Manual Stop'),
                    'release_date': fields.Date.context_today(rec),
                    'superseded_by_id': superseded_by.id if superseded_by else False,
                })
                rec.cheque_id._acc_sync()
                rec.cheque_id._log('allocation_released', reason or '', obligation=rec.obligation_id,
                                   note=_('Amount %s', rec.currency_id.format(rec.amount)))
        return True

    def action_release_manual(self, reason=None):
        """تصحيح تخصيص وُضع على التزام خطأ: يُوقف كاملًا بسبب مكتوب فيعود مبلغه غير مخصص على الشيك، ثم يُضاف التخصيص
        الصحيح من «إضافة تخصيص».

        للشيك «القائم» فقط: الرفض لا يُخفى بإيقاف التغطية (يُعالج بسداد بديل أو استبدال أو رد). والتخصيص الذي عليه
        سداد بديل، أو على شيك مظهَّر، أو أُضيف من رصيد دفعة مقدمة بعد التحصيل، له إجراؤه الخاص."""
        Cheque = self.env['octa.cheque']
        Cheque._require_group('accountant')
        if not (reason or '').strip():
            raise UserError(_('Write the reason for stopping the allocation.'))
        for rec in self:
            ch = rec.cheque_id
            ch._guard('alloc_release')
            rec.invalidate_recordset()
            if rec.state != 'active':
                raise UserError(_('The allocation is already stopped.'))
            if rec.endorsement_id or ch.endorsement_state != 'none':
                raise UserError(_('Cheque %s is endorsed to a vendor. Handle the endorsement with its action ("Returned by Vendor"), then correct the allocation.',
                                  ch.name))
            if rec.alt_settled_amount:
                raise UserError(_('This allocation has a recorded substitute settlement; cancel the substitute settlement first if it is the mistake.'))
            rec.action_release(reason=reason.strip())
        return True

    def action_unapply_advance(self, reason=None):
        """إلغاء تخصيص أُضيف من رصيد دفعة مقدمة (بعد التحصيل / الصرف): يعكس قيد التحويل ويعيد المبلغ لرصيد الدفعة
        ويعيد فتح الفاتورة، مع بقاء التخصيص «موقوفًا» كأثر تاريخي. لا يمسّ قيد البنك إطلاقًا."""
        Cheque = self.env['octa.cheque']
        Cheque._require_group('accountant')
        reason = (reason or self.env.context.get('octa_reason') or '').strip()
        for rec in self:
            ch = rec.cheque_id
            ch._lock()
            rec.invalidate_recordset()
            if not rec.is_late or ch.payment_kind != 'advance' or ch.state not in ('collected', 'cashed'):
                raise UserError(_('This action is only for an allocation added from an advance balance after collection / payment.'))
            if rec.state != 'active':
                raise UserError(_('The allocation is already stopped.'))
            if not reason:
                raise UserError(_('Write the reason for cancelling the allocation.'))
            if ch.adv_closed:
                raise UserError(_('The balance of this advance is closed; reopen it first, then cancel the allocation.'))
            ch.sudo()._acc_adv_unapply(rec.sudo())      # المحرك بصلاحيته بعد فحص الدور أعلاه
            with engine():
                rec.sudo().write({
                    'state': 'released', 'release_reason': reason,
                    'release_date': fields.Date.context_today(rec), 'acc_status': 'none',
                    'acc_pending': False, 'acc_note': False,
                })
            ch._log('allocation_released', reason, obligation=rec.obligation_id,
                    note=_('Allocation from the advance balance cancelled, amount %s', rec.currency_id.format(rec.amount)))
        return True

    def action_move(self, splits, reason):
        """نقل تغطية تخصيص إلى التزام/التزامات بديلة بقرار صريح وموثّق (قبل/بعد في سجل الشيك).

        * ``splits``: قائمة (التزام، مبلغ). التخصيص توزيع داخلي للورقة نفسها، فيجوز تقسيم قيمته على أكثر من التزام،
          بشرط ألا يتجاوز المجموع قيمة التخصيص القديم.
        * يعمل على تخصيص نشط (يُوقَف أولًا)، أو تخصيص أُوقف سابقًا ولم يُنقل (مثل إعادة جدولة عقد).
        * لا يُنقل إلا تخصيص جهة العميل على شيك وارد **في عهدة الشركة**: لا تظهير ولا بنك ولا رفض ولا سداد بديل؛
          فلا يُخفي النقل رفضًا ولا يمسّ ورقة متداولة. أي ورقة أخرى تُعالَج أولًا بإجراءاتها الخاصة.
        * لا يمسّ الالتزام القديم إلا بإيقاف التغطية؛ تاريخه وتخصيصه يبقيان وتُربط الأثر عبر ``superseded_by_id``."""
        self.ensure_one()
        Cheque = self.env['octa.cheque']
        Cheque._require_group('accountant')
        if not (reason or '').strip():
            raise UserError(_('Write the reason for moving the coverage.'))
        splits = [(ob, amt) for ob, amt in (splits or []) if ob and amt]
        if not splits:
            raise UserError(_('Set the new obligation and the amount.'))
        old = self
        ch = old.cheque_id
        ch._lock()
        old.invalidate_recordset()
        if old.superseded_by_id:
            raise UserError(_('This coverage was already moved.'))
        if old.state not in ('active', 'released'):
            raise UserError(_('The status of the allocation does not allow moving it.'))
        if ch.direction != 'in' or old.direction != 'receivable' or old.endorsement_id:
            raise UserError(_('Coverage can be moved for a customer-side allocation on an incoming cheque only (an endorsement is handled with its own actions).'))
        if (ch.state not in ('draft', 'open') or ch.custody_type != 'company' or ch.bank_position != 'none'
                or ch.withdrawal_state != 'none' or ch.endorsement_state != 'none'):
            raise UserError(_(
                'Cheque %s is not in the custody of the company (or is rejected/endorsed/presented/has a '
                'withdrawal request). Handle the cheque with its actions first, then move the coverage.', ch.name))
        if old.alt_settled_amount:
            raise UserError(_('it has a recorded substitute settlement; its coverage cannot be moved.'))
        rounding = ch.currency_id.rounding
        total = sum(amt for _ob, amt in splits)
        if any(float_compare(amt, 0.0, precision_rounding=rounding) <= 0 for _ob, amt in splits):
            raise UserError(_('The transferred amounts must be greater than zero.'))
        if float_compare(total, old.amount, precision_rounding=rounding) > 0:
            raise UserError(_('The total moved (%(t)s) exceeds the allocation amount (%(a)s).',
                              t=ch.currency_id.format(total), a=ch.currency_id.format(old.amount)))
        if any(ob == old.obligation_id for ob, _amt in splits):
            raise UserError(_('Moving to the same obligation is pointless; choose another one.'))
        before = {'obligation': old.obligation_id.name, 'amount': old.amount}
        with engine():
            if old.state == 'active':
                old.action_release(reason=reason)
            news = self.browse()
            for ob, amt in splits:
                news |= ch._add_allocation(ob, amt)
            old.sudo().write({'superseded_by_id': news[:1].id})
        ch._log('allocation_moved', reason, obligation=old.obligation_id, note=_(
            'Before: %(b)s for %(ba)s → after: %(a)s', b=before['obligation'], ba=ch.currency_id.format(before['amount']),
            a=join_list(self.env, ['%s (%s)' % (ob.name, ch.currency_id.format(amt)) for ob, amt in splits])))
        return news

    def _release_unsettled(self, reason=None, superseded_by=None):
        """يوقف الجزء غير المسدد بديلًا: إن وُجد سداد بديل يُختصر التخصيص لقيمته ويبقى كأثر تاريخي."""
        moved = 0.0
        with engine():
            for rec in self:
                if rec.state != 'active':
                    continue
                settled = rec.alt_settled_amount
                if not settled:
                    moved += rec.amount
                    rec.action_release(reason=reason, superseded_by=superseded_by)
                    continue
                left = rec.amount - settled
                if float_compare(left, 0.0, precision_rounding=rec.currency_id.rounding) <= 0:
                    continue        # مسدد بديلًا بالكامل: لا جزء يُوقف، والتخصيص يبقى أثرًا للسداد كما هو
                moved += left
                ch = rec.cheque_id
                # القاعدة: قيمة التخصيص لا تتغير وعليه قيد حي. بسياسة أوراق القبض / الدفع يُعكس القيد القائم
                # بكامل قيمته أولًا (فتُفتح الفاتورة ويُسوّى عليها السداد البديل)، ثم يُختصر التخصيص. ولا تُستدعى
                # مزامنة عامة هنا: الشيك ما زال قائمًا لحظتها فتُعيد إثبات المبلغ المختصر؛ الإجراء المستدعي يزامن
                # بعد أن يغيّر حالة الشيك.
                ch._acc_release_booking(rec)
                rec.write({'amount': settled})
                ch._log('allocation_moved', reason or '', obligation=rec.obligation_id,
                        note=_('The allocation was reduced to %s (settled by substitute)', rec.currency_id.format(settled)))
        return moved
