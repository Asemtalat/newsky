# -*- coding: utf-8 -*-
"""الدفعات المقدمة والسحب النقدي: أثر محاسبي على مستوى الشيك نفسه (لا على تخصيص بعينه).

الدفعة المقدمة (شيك بلا التزام قائم):
  * عند التحصيل / الصرف الفعلي: ما خُصِّص لالتزامات قبل ذلك يسلك المسار المعتاد (البنك ↔ العميل / المورد)،
    والباقي غير المخصص يُثبَّت في حساب الدفعات المقدمة:
        وارد:  من حـ/ البنك                      إلى حـ/ دفعات مقدمة من العملاء
        صادر:  من حـ/ دفعات مقدمة للموردين       إلى حـ/ البنك
  * عند ظهور الفاتورة يُضاف تخصيص «لاحق» (is_late) فيُنشأ قيد تحويل فقط، ولا قيد بنك ثانٍ:
        وارد:  من حـ/ دفعات مقدمة من العملاء     إلى حـ/ العميل      ثم تسوية الفاتورة
        صادر:  من حـ/ المورد                     إلى حـ/ دفعات مقدمة للموردين  ثم تسوية فاتورة المورد
  * حساب الدفعة يُقرأ من قيد الإثبات نفسه وقت التخصيص، فتغيير الإعدادات لاحقًا لا يكسر التسوية.

السحب النقدي لتغذية الخزنة (شيك صادر باسم حامل):
  * عند صرف الشيك من البنك:     من حـ/ نقدية بالطريق (الحامل)   إلى حـ/ البنك
  * عند توريد النقدية للخزنة:   من حـ/ الخزنة (+ حـ/ عجز السحب إن وُجد فرق)   إلى حـ/ نقدية بالطريق

القبض / الصرف المباشر على حساب (شيك بلا التزام ولا يُنتظر له التزام):
  * عند التحصيل:  من حـ/ البنك            إلى حـ/ المقابل المحدد على الشيك
  * عند الصرف:    من حـ/ المقابل المحدد   إلى حـ/ البنك
  * لا تخصيص ولا رصيد يُتابَع بعد ذلك.

قواعد السلامة:
  * لا ترحيل بأثر رجعي: خطوة الإثبات تُنفَّذ عند واقعة التحصيل / الصرف نفسها، أو عند إعادة محاولة ترحيل معلّق
    فقط. شيك حُصّل / صُرف والترحيل غير مفعّل لا يُنشأ له قيد بنك لاحقًا من تلقاء النظام.
  * الواقعة التشغيلية لا تُمنع بسبب نقص إعداد أو قفل فترة: يبقى الأثر «معلّقًا» على الشيك بسبب ظاهر
    (adv_pending / adv_note) ويظهر في «ترحيلات معلّقة» ويُرحَّل بزر «إعادة محاولة الترحيل».
  * أثر واحد لعمر الشيك لكل خطوة بمفتاح ثابت في ``octa.cheque.entry`` (قيد فريد في قاعدة البيانات).
"""
from odoo import fields, models, _
from odoo.exceptions import UserError

from .accounting import AccountingLocked
from .common import engine


class OctaChequeAdvanceAccounting(models.Model):
    _inherit = 'octa.cheque'

    # ── أدوات ────────────────────────────────────────────────────────
    def _acc_live_entry(self, kind, alloc=None):
        self.ensure_one()
        domain = [('cheque_id', '=', self.id), ('kind', '=', kind), ('reversed', '=', False)]
        if alloc is not None:
            domain.append(('allocation_id', '=', alloc.id))
        return self.env['octa.cheque.entry'].sudo().search(domain, order='id desc', limit=1)

    def _acc_once_key(self, kind):
        """مفتاح أثر لا يتكرر في عمر الشيك (إثبات دفعة / مباشر / سحب): ثابت لأول مرة. إن أُلغي تأكيد التحصيل /
        الصرف ثم أُكّد من جديد أخذ الأثر الجديد رقمًا تاليًا، والحيّ واحد دائمًا (يُفحص قبل الإنشاء، والقيد الفريد
        بقاعدة البيانات يرفض تأكيدين متزامنين لأنهما يحسبان المفتاح نفسه)."""
        self.ensure_one()
        done = self.env['octa.cheque.entry'].sudo().search_count(
            [('cheque_id', '=', self.id), ('kind', '=', kind)])
        return kind if not done else '%s:%s' % (kind, done + 1)

    def _acc_adv_set_pending(self, pending, note=''):
        """حالة الترحيل المعلّق على مستوى الشيك. يُسجَّل حدث عند تغيّر السبب فقط حتى لا يتكرر في السجل."""
        self.ensure_one()
        note = (note or '')[:240]
        if bool(self.adv_pending) == bool(pending) and (self.adv_note or '') == (note if pending else ''):
            return
        self._engine_write({'adv_pending': bool(pending), 'adv_note': note if pending else False})
        if pending:
            self._log('accounting_pending', note)

    def _acc_adv_try(self, func, *args):
        """ينفّذ خطوة على مستوى الشيك؛ التاريخ الواقع في فترة مقفلة يعلّق الأثر على الشيك بدل إسقاط الواقعة."""
        try:
            return func(*args)
        except AccountingLocked as exc:
            self._acc_adv_set_pending(True, str(exc))
            return None

    def _acc_dest_line(self, entry):
        """سطر الحساب المقابل للبنك في قيد دفعة أنشأها المحرك (حساب الدفعة المقدمة / النقدية بالطريق)."""
        account = entry.payment_id.destination_account_id
        return entry.move_id.line_ids.filtered(lambda l: l.account_id == account)[:1]

    # ═════════════════════ القبض / الصرف المباشر على حساب ═══════════════════
    def _acc_sync_direct(self, mode, ctx):
        self.ensure_one()
        if self.state not in ('collected', 'cashed') or self._acc_live_entry('dx_post'):
            return
        if ctx.get('origin') in ('collect', 'cash') or self.adv_pending:
            self._acc_adv_try(self._acc_dx_post, ctx)

    def _acc_dx_post(self, ctx):
        """يثبت قيمة الشيك المباشر على حساب المقابل مقابل البنك: قيد واحد لعمر الشيك."""
        self.ensure_one()
        incoming = self.direction == 'in'
        account = self.direct_account_id
        if not account:
            self._acc_adv_set_pending(True, _(
                'The counterpart account is not set on the direct cheque; set it from the "Action" menu, "Set the counterpart account", and it will be posted.'))
            return
        journal = self._acc_payment_journal(ctx) if incoming else self.journal_id
        if not journal:
            self._acc_adv_set_pending(True, _('The cheque has no company bank account to book the direct receipt / payment.'))
            return
        date = self._acc_date(ctx, 'collection' if incoming else 'cash')
        pay = self._acc_create_payment(
            ptype='inbound' if incoming else 'outbound', partner=self.partner_id.commercial_partner_id,
            amount=self.amount, date=date, journal=journal, dest_account=account,
            memo=_('%(k)s direct — cheque %(n)s — %(l)s', k=_('Money received') if incoming else _('Money paid'), n=self.cheque_number,
                   l=self.direct_label or ''))
        self._acc_entry('dx_post', None, move=pay.move_id, payment=pay, amount=self.amount, date=date,
                        event=ctx.get('event'), key=self._acc_once_key('dx_post'))
        self._acc_adv_set_pending(False)
        self._log('accounting_posted', '', note=_('%(a)s booked on account %(c)s', a=self.currency_id.format(self.amount),
                                                   c=account.display_name))

    # ═════════════════════════ الدفعة المقدمة ══════════════════════════════
    def _acc_adv_side(self):
        self.ensure_one()
        return 'receivable' if self.direction == 'in' else 'payable'

    def _acc_sync_advance(self, mode, ctx):
        self.ensure_one()
        if self.state not in ('collected', 'cashed'):
            return
        side = self._acc_adv_side()
        if ctx.get('origin') in ('collect', 'cash') or self.adv_pending:
            self._acc_adv_try(self._acc_adv_post, side, ctx)
        late = self.allocation_ids.filtered(
            lambda a: a.is_late and a.state == 'active' and a.direction == side and a.acc_status != 'paid')
        for alloc in late.sorted('id'):
            self._acc_try(alloc, self._acc_adv_apply, alloc, ctx)

    def _acc_adv_post(self, side, ctx):
        """يثبت الباقي غير المخصص وقت التحصيل / الصرف في حساب الدفعات المقدمة: قيد بنك واحد لعمر الشيك."""
        self.ensure_one()
        cur = self.currency_id
        if self._acc_live_entry('adv_post'):
            self._acc_adv_set_pending(False)
            return
        own = self.allocation_ids.filtered(lambda a: a.state == 'active' and a.direction == side and not a.is_late)
        amount = self.amount - sum(own.mapped('amount'))
        if cur.compare_amounts(amount, 0.0) <= 0:
            self._acc_adv_set_pending(False)
            return
        st = self._settings()
        incoming = self.direction == 'in'
        account = st.customer_advance_account_id if incoming else st.supplier_advance_account_id
        label = _('Advances from Customers') if incoming else _('Advances to Vendors')
        if not account:
            self._acc_adv_set_pending(True, _(
                'The account %s is not set in the cheque settings; set it, then use "Retry Posting".', label))
            return
        if not account.reconcile:
            self._acc_adv_set_pending(True, _('The account %s must allow reconciliation.', label))
            return
        journal = self._acc_payment_journal(ctx) if incoming else self.journal_id
        if not journal:
            self._acc_adv_set_pending(True, _('The cheque has no company bank account to book the advance payment.'))
            return
        date = self._acc_date(ctx, 'collection' if incoming else 'cash')
        pay = self._acc_create_payment(
            ptype='inbound' if incoming else 'outbound', partner=self.partner_id.commercial_partner_id,
            amount=amount, date=date, journal=journal, dest_account=account,
            memo=_('Advance payment — %(k)s of cheque %(n)s', k=_('Collection') if incoming else _('Cashing'), n=self.cheque_number))
        self._acc_entry('adv_post', None, move=pay.move_id, payment=pay, amount=amount, date=date,
                        event=ctx.get('event'), key=self._acc_once_key('adv_post'))
        self._acc_adv_set_pending(False)
        self._log('advance_posted', '', note=_('%(a)s booked in account %(c)s', a=cur.format(amount),
                                               c=account.display_name))

    def _acc_adv_apply(self, alloc, ctx):
        """تخصيص لاحق من رصيد الدفعة: قيد تحويل من حساب الدفعات المقدمة إلى حساب العميل / المورد ثم تسوية الفاتورة."""
        self.ensure_one()
        cur = self.currency_id
        ob = alloc.obligation_id
        if self._acc_live_entry('adv_apply', alloc):
            self._acc_set_status(alloc, 'paid')
            return
        post = self._acc_live_entry('adv_post')
        if not post:
            if self.adv_pending:
                self._acc_set_status(alloc, 'none', pending=True,
                                     note=_('Waiting for the advance payment to be booked first: %s', self.adv_note or '')[:240])
            else:
                # حُصّل / صُرف والترحيل غير مفعّل: لا رصيد بالدفاتر يُحوَّل منه، ولا قيد بنك بأثر رجعي
                self._acc_set_status(alloc, 'none', note=_(
                    'There is no advance balance booked for this cheque (it was collected / cashed without posting); the allocation is operational only.'))
            return
        inv = ob.effective_invoice_id
        if not inv or inv.state != 'posted':
            self._acc_set_status(alloc, 'none', pending=True, note=_('Waiting for a posted invoice for the obligation'))
            return
        adv_line = self._acc_dest_line(post)
        if not adv_line or not adv_line.account_id.reconcile:
            self._acc_set_status(alloc, 'none', pending=True,
                                 note=_('The advance payments account of the booking entry does not allow reconciliation; enable it.'))
            return
        a = alloc.amount
        if cur.compare_amounts(abs(adv_line.amount_residual), a) < 0:
            self._acc_set_status(alloc, 'none', pending=True, note=_(
                'The open balance of the payment booking entry (%s) is not enough; it seems to have been reconciled manually outside the cheques. Check the entry.',
                cur.format(abs(adv_line.amount_residual))))
            return
        date = ctx.get('acc_date') or max(alloc.date or fields.Date.context_today(self), post.date)
        if date < post.date:
            raise UserError(_('The allocation entry date (%(d)s) cannot be before the booking date of the advance payment (%(p)s).',
                              d=date, p=post.date))
        self._acc_open_period(date)
        partner = self._acc_partner(ob)
        ar_account = self._acc_alloc_ar_account(alloc)
        name = _('Advance payment allocation — cheque %(n)s — %(o)s', n=self.cheque_number, o=ob.name)
        incoming = self.direction == 'in'
        if incoming:
            lines = [self._acc_line(adv_line.account_id, adv_line.partner_id, debit=a, alloc=alloc, name=name),
                     self._acc_line(ar_account, partner, credit=a, alloc=alloc, name=name)]
        else:
            lines = [self._acc_line(ar_account, partner, debit=a, alloc=alloc, name=name),
                     self._acc_line(adv_line.account_id, adv_line.partner_id, credit=a, alloc=alloc, name=name)]
        move = self._acc_create_move(lines, date, _('Advance Payment Allocation'))
        inv_side = move.line_ids.filtered(
            lambda l: l.account_id == ar_account and (l.credit if incoming else l.debit))[:1]
        adv_side = move.line_ids - inv_side
        self._acc_reconcile(inv_side, self._acc_invoice_lines(ob))
        self._acc_reconcile(adv_side, adv_line)
        self._acc_entry('adv_apply', alloc, move=move, amount=a, date=date, event=ctx.get('event'),
                        key='adv_apply:%s' % alloc.id)
        self._acc_set_status(alloc, 'paid')
        self._log('advance_applied', '', obligation=ob, note=_('Amount %s', cur.format(a)))

    def _acc_adv_unapply(self, alloc):
        """عكس تخصيص لاحق: قيد عكسي لقيد التحويل، فيعود المبلغ لرصيد الدفعة وتُفتح الفاتورة. قيد البنك لا يُمسّ."""
        self.ensure_one()
        entry = self._acc_live_entry('adv_apply', alloc)
        if not entry:
            return False
        acc_date = self.env.context.get('octa_acc_date')
        date = acc_date or max(fields.Date.context_today(self), entry.date)
        if date < entry.date:
            raise UserError(_('The reversal entry date (%(d)s) cannot be before the allocation entry date (%(p)s).', d=date, p=entry.date))
        try:
            self._acc_open_period(date)
        except AccountingLocked:
            raise UserError(_('The reversal entry date %s is in a locked period; carry out the action with an entry date after the lock.', date))
        move = entry.move_id
        with engine():
            move.line_ids.sudo().remove_move_reconcile()
        name = _('Reversal of the advance payment allocation — cheque %s', self.cheque_number)
        rev = self._acc_create_move([
            self._acc_line(l.account_id, l.partner_id, debit=l.credit, credit=l.debit, alloc=alloc, name=name)
            for l in move.line_ids], date, _('Reverse an advance payment allocation'))
        for line in move.line_ids:
            counter = rev.line_ids.filtered(
                lambda r: r.account_id == line.account_id and r.debit == line.credit and r.credit == line.debit)[:1]
            self._acc_reconcile(counter, line)
        with engine():
            entry.write({'reversed': True})
        self._acc_entry('adv_unapply', alloc, move=rev, amount=alloc.amount, date=date, reverses=entry,
                        key='adv_unapply:%s' % alloc.id)
        self._log('accounting_reversed', '', obligation=alloc.obligation_id,
                  note=_('Advance payment allocation of %s reversed', self.currency_id.format(alloc.amount)))
        self._acc_sweep(alloc.obligation_id)
        return True

    # ═════════════════════════ السحب النقدي ════════════════════════════════
    def _acc_sync_cash(self, mode, ctx):
        self.ensure_one()
        if self.state != 'cashed':
            return
        if ctx.get('origin') in ('cash', 'cash_receive') or self.adv_pending:
            self._acc_adv_try(self._acc_cw_steps, ctx)

    def _acc_cw_steps(self, ctx):
        """خطوتا السحب النقدي بالترتيب: (١) البنك ← نقدية بالطريق عند الصرف، (٢) نقدية بالطريق ← الخزنة عند التوريد."""
        self.ensure_one()
        cur = self.currency_id
        st = self._settings()
        post = self._acc_live_entry('cw_post')
        if not post:
            if ctx.get('origin') == 'cash_receive' and not self.adv_pending:
                return      # صُرف والترحيل غير مفعّل: لا قيد بنك بأثر رجعي، ولا قيد خزنة بلا مقابله
            account = st._cash_transit_account()
            if not account:
                self._acc_adv_set_pending(True, _(
                    'The "Cash in Transit" account is not set in the cheque settings and the company has no internal transfer account.'))
                return
            if not account.reconcile:
                self._acc_adv_set_pending(True, _('The "Cash in Transit" account must allow reconciliation.'))
                return
            date = self._acc_date(ctx, 'cash')
            pay = self._acc_create_payment(
                ptype='outbound', partner=self.partner_id.commercial_partner_id, amount=self.amount, date=date,
                journal=self.journal_id, dest_account=account,
                memo=_('Cash withdrawal with cheque %(n)s — bearer %(p)s', n=self.cheque_number, p=self.partner_id.display_name))
            post = self._acc_entry('cw_post', None, move=pay.move_id, payment=pay, amount=self.amount, date=date,
                                   event=ctx.get('event') if ctx.get('origin') == 'cash' else None,
                                   key=self._acc_once_key('cw_post'))
        if self.cash_state in ('received', 'short') and not self._acc_live_entry('cw_receive'):
            transit = self._acc_dest_line(post)
            received, shortage = self.cash_received_amount, self.cash_shortage
            has_cash = cur.compare_amounts(received, 0.0) > 0
            has_short = cur.compare_amounts(shortage, 0.0) > 0
            cash_account = self.cash_journal_id.default_account_id
            if has_cash and not cash_account:
                self._acc_adv_set_pending(True, _('The journal of the receiving safe has no default account; set it, then retry the posting.'))
                return
            if has_short and not st.cash_difference_account_id:
                self._acc_adv_set_pending(True, _(
                    'The "Cash Withdrawal Shortage" account is not set in the cheque settings; set it, then use "Retry Posting".'))
                return
            date = ctx.get('acc_date') or max(self.cash_received_date or fields.Date.context_today(self), post.date)
            if date < post.date:
                raise UserError(_('The cash handover entry date (%(d)s) cannot be before the bank payment entry date (%(p)s).',
                                  d=date, p=post.date))
            self._acc_open_period(date)
            partner = transit.partner_id
            name = _('Handover to the safe of the cash withdrawn with cheque %s', self.cheque_number)
            lines = []
            if has_cash:
                lines.append(self._acc_line(cash_account, partner, debit=received, name=name))
            if has_short:
                lines.append(self._acc_line(st.cash_difference_account_id, partner, debit=shortage,
                                            name=_('Shortage of the cash withdrawn with cheque %s', self.cheque_number)))
            lines.append(self._acc_line(transit.account_id, partner, credit=received + shortage, name=name))
            move = self._acc_create_move(lines, date, _('Hand the withdrawn cash over to the safe'),
                                         journal=self.cash_journal_id if has_cash else None)
            self._acc_reconcile(
                move.line_ids.filtered(lambda l: l.account_id == transit.account_id and l.credit), transit)
            # توريد واحد حيّ في أي وقت؛ التوريد المصحَّح (بعد إلغاء سابقه) يأخذ رقمًا تاليًا في المفتاح
            done = self.env['octa.cheque.entry'].sudo().search_count(
                [('cheque_id', '=', self.id), ('kind', '=', 'cw_receive')])
            self._acc_entry('cw_receive', None, move=move, amount=received, date=date,
                            event=ctx.get('event') if ctx.get('origin') == 'cash_receive' else None,
                            key='cw_receive' if not done else 'cw_receive:%s' % (done + 1))
        self._acc_adv_set_pending(False)

    def _acc_cw_unreceive(self):
        """عكس قيد توريد النقدية (تصحيح توريد سُجّل بالخطأ): تعود النقدية «بالطريق» على الحامل. قيد الصرف من البنك لا يُمسّ."""
        self.ensure_one()
        entry = self._acc_live_entry('cw_receive')
        if not entry:
            return False
        acc_date = self.env.context.get('octa_acc_date')
        date = acc_date or max(fields.Date.context_today(self), entry.date)
        if date < entry.date:
            raise UserError(_('The reversal entry date (%(d)s) cannot be before the cash handover entry date (%(p)s).', d=date, p=entry.date))
        try:
            self._acc_open_period(date)
        except AccountingLocked:
            raise UserError(_('The reversal entry date %s is in a locked period; carry out the action with an entry date after the lock.', date))
        move = entry.move_id
        with engine():
            move.line_ids.sudo().remove_move_reconcile()
        name = _('Reversal of the handover of the cash withdrawn with cheque %s', self.cheque_number)
        rev = self._acc_create_move([
            self._acc_line(l.account_id, l.partner_id, debit=l.credit, credit=l.debit, name=name)
            for l in move.line_ids], date, _('Reverse the handover of the withdrawn cash'), journal=move.journal_id)
        for line in move.line_ids.filtered(lambda l: l.account_id.reconcile):
            counter = rev.line_ids.filtered(
                lambda r: r.account_id == line.account_id and r.debit == line.credit and r.credit == line.debit)[:1]
            self._acc_reconcile(counter, line)
        with engine():
            entry.write({'reversed': True})
        self._acc_entry('cw_unreceive', None, move=rev, amount=entry.amount, date=date, reverses=entry,
                        key='cw_unreceive:%s' % entry.id)
        self._log('accounting_reversed', '', note=_('Reverse the entry of the withdrawn cash handover to the safe'))
        return True

    # ═════════════════ إقفال رصيد الدفعة (رد / تسوية خارج الشيكات) ═════════════════
    def _adv_book_open(self):
        """المفتوح بالدفاتر من سطر إثبات الدفعة (ما لم يُسوَّ بتخصيص ولا برد)، أو None إن لم يُثبَّت لها قيد."""
        self.ensure_one()
        post = self._acc_live_entry('adv_post')
        if not post:
            return None
        line = self._acc_dest_line(post)
        return abs(line.amount_residual) if line else 0.0

    def _do_adv_close(self, *, reason, date=None):
        """يقفل الباقي غير المخصص من دفعة مقدمة رُدّت أو سُوّيت خارج الشيكات (إلغاء حجز، رد مورد ...).

        قرار تشغيلي للمعتمد المالي بسبب مكتوب، ولا ينشئ قيدًا: قيد الرد / التسوية يسجّله المحاسب في المحاسبة ويسوّيه
        مع سطر الدفعة في حساب الدفعات المقدمة. ومع الترحيل لا يُقبل الإقفال قبل ذلك، حتى لا يختفي رصيد قائم بالدفاتر."""
        self._require_group('approver')
        self._guard('adv_close')
        for rec in self:
            cur = rec.currency_id
            if rec.payment_kind != 'advance':
                raise UserError(_('This action is for "Advance payment" cheques only.'))
            if rec.adv_state != 'open':
                raise UserError(_('There is no open advance balance on cheque %s to close.', rec.name))
            if not (reason or '').strip():
                raise UserError(_('Write the reason for closing the advance balance (refund to the customer, recovery from the vendor, settlement ...) and its reference.'))
            if rec.allocation_ids.filtered(lambda a: a.state == 'active' and a.acc_pending):
                raise UserError(_('The cheque has an allocation with a pending posting; complete or cancel it before closing the balance.'))
            book_open = rec.sudo()._adv_book_open()
            if book_open is not None and cur.compare_amounts(book_open, 0.0) > 0:
                raise UserError(_(
                    'The advance balance is still open in the books for %s. Record the refund / settlement entry in '
                    'accounting and reconcile it with the advance line in the advance payments account, then close '
                    'the balance here.', cur.format(book_open)))
            closed = rec.unallocated_amount
            rec._engine_write({'adv_closed': True, 'adv_close_note': reason.strip()[:240],
                               'adv_closed_date': date or fields.Date.context_today(rec)})
            rec._log('advance_closed', reason, note=_('The remainder of the advance was closed: %s', cur.format(closed)), date=date)
        return True

    def _do_adv_reopen(self, *, reason):
        """يعيد فتح رصيد دفعة أُقفل بالخطأ ليعود متاحًا للتخصيص."""
        self._require_group('approver')
        self._guard('adv_reopen')
        for rec in self:
            if not rec.adv_closed:
                raise UserError(_('The advance balance of cheque %s is not closed.', rec.name))
            if not (reason or '').strip():
                raise UserError(_('Write the reason for reopening the advance balance.'))
            rec._engine_write({'adv_closed': False, 'adv_close_note': False, 'adv_closed_date': False})
            rec._log('advance_reopened', reason)
        return True
