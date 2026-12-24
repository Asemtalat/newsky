# -*- coding: utf-8 -*-
"""تصحيح تأكيد تحصيل / صرف سُجّل بالخطأ.

التحصيل والصرف وقائع بنكية لا تُمحى، لكن إدخالها قد يخطئ: تأكيد على شيك غير المقصود، حافظة أو ملف بنك طُبّقت نتيجته
على غير شيكه، أو بنك أضاف القيمة ثم عكسها. بدون هذا المسار يبقى الشيك «محصّلًا» والقسط «مسدَّدًا» والقيد مرحّلًا بلا
طريق للرجوع غير تعديل قاعدة البيانات.

الإجراء يعيد الشيك إلى ما كان عليه قبل التأكيد:
  * الوارد: «قائم» ومقدَّم للتحصيل لدى البنك بنفس محاولة التقديم (أو مظهَّر لدى المورد إن كان المورد هو من «حصّله»).
  * الصادر: «قائم» (أو «مرفوض» إن كان كذلك قبل الصرف) ومُسلَّم للمستفيد، وورقة الدفتر تعود «مُسلَّمة».
  * الالتزامات تعود «مغطاة بشيك قائم» لا «محصَّلة».
  * قيود التأكيد التي أنشأها المحرك (دفعات التحصيل / الصرف، إثبات الدفعة المقدمة، القبض / الصرف المباشر، السحب
    النقدي، مقاصة التظهير) تُلغى، فتُفتح الفواتير التي سوّتها. الدفعة التي ربطها المستخدم بنفسه تُفك علامتها ولا تُمسّ.

ما لا يفعله:
  * لا يلغي ما بُني على التأكيد: تخصيص «من رصيد الدفعة المقدمة»، إقفال رصيد الدفعة، توريد نقدية السحب. تُلغى أولًا
    بإجراءاتها، ثم يُلغى التأكيد.
  * لا يفك بصمت تسوية أجراها المحاسب: قيد سُوّي مع كشف البنك، أو سطر دفعة مقدمة سُوّي برد / تسوية.
  * لا يمحو التاريخ: حدث التأكيد الأصلي يبقى، ويُضاف حدث «إلغاء تأكيد» يشير إليه بسببه ومن نفّذه.
قرار معتمد مالي بسبب مكتوب.
"""
from odoo import models, _
from odoo.exceptions import UserError

from .common import engine, join_list

# آثار التأكيد التي ينشئها المحرك: لكل تخصيص (تحصيل / صرف) وعلى مستوى الشيك (دفعة مقدمة / مباشر / سحب / مقاصة تظهير)
UNDO_ENTRY_KINDS = ('collection', 'cash', 'adv_post', 'dx_post', 'cw_post', 'clearing')
CONFIRM_EVENTS = ('collected', 'issue_cashed', 'endorsement_collected')


class OctaChequeConfirmUndo(models.Model):
    _inherit = 'octa.cheque'

    # ═════════════════════════ الإجراء ═══════════════════════════════════
    def _do_confirm_undo(self, *, reason, attachments=None):
        """إلغاء تأكيد تحصيل (وارد) أو صرف (صادر) سُجّل بالخطأ."""
        self._require_group('approver')
        self._guard('confirm_undo')
        if not (reason or '').strip():
            raise UserError(_('Write the reason for undoing the confirmation (confirmed on another cheque, wrong bank result, reversed by the bank ...) and its reference.'))
        for rec in self:
            rec._undo_check()
            before = rec._snapshot()
            original = rec.event_ids.filtered(lambda e: e.event_type in CONFIRM_EVENTS).sorted('id')[-1:]
            was = rec._undo_describe()
            cancelled = rec._undo_accounting()
            rec._undo_paper(original)
            if cancelled:
                was += ' — ' + _('Entries cancelled: %s', join_list(self.env, cancelled))
            rec._log('confirmation_reversed', reason, before=before, note=was[:240], correction_of=original,
                     attachments=attachments)
            rec._acc_sync(origin='confirm_undo')
            rec._refresh_follow_up()
        return True

    # ═════════════════════════ الشروط ════════════════════════════════════
    def _undo_check(self):
        self.ensure_one()
        what = _('Collection') if self.direction == 'in' else _('Cashing')
        late = self.allocation_ids.filtered(lambda a: a.is_late and a.state == 'active')
        if late:
            raise UserError(_(
                'Cheque %(n)s has allocations from the advance balance added after the %(w)s (%(o)s). Cancel '
                'them first from the "Action" menu, "Cancel an allocation from an advance balance", then undo '
                'the confirmation.',
                n=self.name, w=what, o=join_list(self.env, late.mapped('obligation_id.name'))))
        if self.adv_closed:
            raise UserError(_(
                'The advance balance of cheque %s is closed (refund / settlement). Reopen it first with "Reopen an advance balance".',
                self.name))
        if self.payment_kind == 'cash_withdrawal' and self.cash_state in ('received', 'short'):
            raise UserError(_(
                'The withdrawn cash %s was handed over to the safe. Undo the handover first with "Undo withdrawn cash handover (correction)".', self.name))

    def _undo_entries(self):
        """الآثار الحية التي أنشأها تأكيد التحصيل / الصرف. مقاصة السداد الثلاثي ليست منها (تُلغى بإلغاء سدادها)."""
        self.ensure_one()
        entries = self.env['octa.cheque.entry'].sudo().search([
            ('cheque_id', '=', self.id), ('reversed', '=', False), ('kind', 'in', UNDO_ENTRY_KINDS)])
        return entries.filtered(lambda e: e.kind != 'clearing' or 'alt' not in (e.idem_key or ''))

    def _undo_describe(self):
        self.ensure_one()
        cur = self.currency_id
        if self.direction == 'in' and self.endorsement_state == 'collected':
            what = _('Vendor Collection')
        else:
            what = _('Collection') if self.direction == 'in' else _('Cashing')
        return _('The confirmation of %(w)s recorded on %(d)s for %(a)s was cancelled', w=what, d=self.collected_date or '—',
                 a=cur.format(self.amount))

    # ═════════════════════════ المحاسبة ══════════════════════════════════
    def _undo_alloc_status(self, alloc):
        """الحالة المحاسبية للتخصيص قبل التأكيد، من القيود التي ما زالت حية له."""
        self.ensure_one()
        live = set(self.env['octa.cheque.entry'].sudo().search([
            ('cheque_id', '=', self.id), ('allocation_id', '=', alloc.id), ('reversed', '=', False)]).mapped('kind'))
        if self.direction == 'out':
            return 'issued' if 'issue' in live else 'none'
        if 'endorse' in live:
            return 'endorsed'
        if 'deposit' in live:
            return 'uc'
        return 'booked' if 'receipt' in live else 'none'

    def _undo_accounting(self):
        """يلغي قيود التأكيد ويعيد حالة التخصيصات. يرجع أسماء القيود الملغاة (قائمة فارغة إن لم يكن هناك ترحيل)."""
        self.ensure_one()
        rec = self.sudo()       # دور المستخدم فُحص في الإجراء؛ من هنا يعمل المحرك بصلاحيته كما في _acc_sync
        entries = rec._undo_entries()
        moves = entries.move_id
        payments = entries.payment_id
        # (١) تسوية أجراها المحاسب خارج محرك الشيكات لا تُفك بصمت
        for move in moves:
            lines = move.line_ids
            counterparts = (lines.matched_debit_ids.debit_move_id | lines.matched_credit_ids.credit_move_id).move_id
            if counterparts.filtered('statement_line_id'):
                raise UserError(_(
                    'Entry %(m)s of cheque %(n)s is reconciled with the bank statement, so the bank did credit / '
                    'debit the amount. If the reconciliation is wrong, undo it in the bank reconciliation first, '
                    'then undo the confirmation.', m=move.name, n=rec.name))
        for entry in entries.filtered(lambda e: e.kind in ('adv_post', 'dx_post', 'cw_post')):
            line = rec._acc_dest_line(entry)
            if line and line.account_id.reconcile and (line.matched_debit_ids or line.matched_credit_ids):
                raise UserError(_(
                    'The line of account "%(a)s" in entry %(m)s was reconciled in accounting (refund / settlement '
                    'outside the cheques). Undo that reconciliation first, then undo the confirmation.', a=line.account_id.display_name, m=entry.move_id.name))
        names = moves.mapped('name')
        # (٢) إلغاء دفعات المحرك وقيد مقاصة التظهير: تُفك معها تسوية الفواتير فتعود مفتوحة
        try:
            with engine():
                for pay in payments:
                    pay.action_cancel()
                (moves - payments.move_id).button_cancel()
        except UserError as exc:
            raise UserError(_(
                'The confirmation entry of cheque %(n)s could not be cancelled: %(e)s\nIf the entry date is in a '
                'locked period, the confirmation cannot be undone before the period is opened (or the user is '
                'given a lock exception).', n=rec.name, e=exc.args[0] if exc.args else exc))
        with engine():
            entries.write({'reversed': True})
        # (٣) حالة التخصيصات كما كانت قبل التأكيد، وأي ترحيل معلّق عليه لم يعد مطلوبًا
        for alloc in rec.allocation_ids.filtered(lambda a: not a.is_late):
            if alloc.acc_status == 'paid':
                rec._acc_set_status(alloc, rec._undo_alloc_status(alloc))
            elif alloc.acc_pending:
                rec._acc_set_status(alloc, alloc.acc_status)
        rec._acc_adv_set_pending(False)
        return names

    # ═════════════════════════ الورقة ════════════════════════════════════
    def _undo_paper(self, original):
        """يعيد أبعاد الورقة (الحالة، الموقف البنكي، المحاولة، الحافظة، ورقة الدفتر، التظهير) لما قبل التأكيد."""
        self.ensure_one()
        att = self.env['octa.cheque.attempt'].sudo().search(
            [('cheque_id', '=', self.id), ('state', '=', 'collected')], order='attempt_no desc, id desc', limit=1)
        engine_payments = self.env['octa.cheque.entry'].sudo().search(
            [('cheque_id', '=', self.id), ('payment_id', '!=', False)]).payment_id
        linked = att.payment_id - engine_payments      # دفعة ربطها المستخدم بالتأكيد (سياسة «سجل فقط»)
        vals = {'collected_date': False, 'excess_collected': 0.0}
        if self.adv_auto:
            # عومل الباقي غير المخصص دفعة مقدمة تلقائيًا عند هذا التأكيد: يعود النوع كما سُجّل
            vals.update(payment_kind='obligation', adv_auto=False)
        with engine():
            if linked:
                linked.write({'octa_cheque_id': False})
            if self.direction == 'in' and self.endorsement_state == 'collected':
                # المورد هو من «حصّل»: يعود التظهير قائمًا والأصل لديه بانتظار نتيجته
                end = self.endorsement_ids.filtered(lambda e: e.state == 'collected')[:1]
                end.sudo().write({'state': 'delivered', 'result_date': False})
                att.write({'state': 'cancelled', 'payment_id': False})
                vals['state'] = 'open'
            elif self.direction == 'in':
                # نفس التقديم ما زال بانتظار نتيجة البنك
                att.write({'state': 'presented', 'result_date': False, 'bank_ref': False, 'fees': 0.0,
                           'fee_note': False, 'payment_id': False})
                lines = self.portfolio_line_ids.filtered(lambda l: l.attempt_id == att and l.state == 'collected')
                lines.sudo().write({'state': 'pending', 'result_date': False})
                lines.portfolio_id.sudo().filtered(lambda p: p.state == 'closed').write({'state': 'submitted'})
                vals.update(state='open', bank_position='presented')
            else:
                att.write({'state': 'cancelled', 'payment_id': False})
                was_rejected = bool(original) and original.from_state == 'rejected'
                vals['state'] = 'rejected' if was_rejected else 'open'
                if self.payment_kind == 'cash_withdrawal':
                    vals['cash_state'] = 'none'
                if self.stop_state == 'denied':
                    # طلب إيقاف كان قائمًا واعتُبر متعذّرًا بسبب «الصرف» وحده (لا رد من البنك): يعود قائمًا
                    stops = self.event_ids.filtered(
                        lambda e: e.event_type in ('stop_requested', 'stop_confirmed', 'stop_denied')).sorted('id')
                    if stops and stops[-1].event_type == 'stop_requested':
                        vals['stop_state'] = 'requested'
        self._engine_write(vals)
        if self.direction == 'out' and self.leaf_id:
            self.leaf_id._undo_cashed(_('Undo payment confirmation'))
