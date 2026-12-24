# -*- coding: utf-8 -*-
"""دورة الشيك الصادر: اعتماد ← تحرير ← توقيع ← تسليم للمورد ← صرف / رد / رفض بنك / إيقاف صرف.

الشيك الصادر لا يُعتبر «مدفوعًا» عند التحرير أو التسليم؛ الصرف الفعلي فقط (تأكيد من البنك) ينهي الالتزام
اقتصاديًا. التسليم للمورد ينقل العهدة للمورد ويثبّت ورقة الدفتر كـ «مسلّمة».
"""
from odoo import fields, models, _
from odoo.exceptions import UserError

from .common import engine, join_list


class OctaChequeOutgoing(models.Model):
    _inherit = 'octa.cheque'

    # ═════════════════════════ مساعدات ═════════════════════════════
    def _pick_leaf(self):
        """يحجز ورقة للشيك: المحددة أو أول ورقة متاحة بالدفتر (حجز ذري يمنع الازدواج عند التزامن)."""
        self.ensure_one()
        Leaf = self.env['octa.cheque.leaf']
        if self.leaf_id:
            if self.leaf_id.state != 'reserved':
                self.leaf_id._reserve()
            return self.leaf_id
        if not self.book_id:
            return Leaf
        if self.book_id.state != 'active':
            raise UserError(_('The cheque book %s is not active.', self.book_id.name))
        candidates = Leaf.sudo().search([('book_id', '=', self.book_id.id), ('state', '=', 'available')],
                                        order='number', limit=20)
        for leaf in candidates:
            try:
                leaf._reserve()
            except UserError:
                continue
            return leaf
        raise UserError(_('No leaves are available in cheque book %s.', self.book_id.name))

    def _check_issue_ready(self):
        self.ensure_one()
        miss = []
        if not self.partner_id:
            miss.append(_('Vendor'))
        if self.amount <= 0:
            miss.append(_('Amount'))
        if not self.cheque_date:
            miss.append(_('Cheque Date'))
        if not self.journal_id:
            miss.append(_('Company Bank Account'))
        if miss:
            raise UserError(_('Missing data for cheque %(n)s: %(m)s', n=self.name, m=join_list(self.env, miss)))
        st = self._settings()
        if self.leaf_id and self.leaf_id.book_id.journal_id != self.journal_id:
            raise UserError(_('The cheque book leaf belongs to a bank account different from the account of the cheque.'))
        if self.book_id and self.book_id.journal_id != self.journal_id:
            raise UserError(_('The cheque book belongs to a bank account different from the account of the cheque.'))
        if st.require_book_for_outgoing and not (self.leaf_id or self.book_id):
            raise UserError(_('The company settings require a leaf from the company cheque book for an outgoing cheque.'))
        if not (self.leaf_id or self.book_id) and not (self.cheque_number or '').strip():
            raise UserError(_('Enter the cheque number (no cheque book is linked).'))
        if self.currency_id != self.company_id.currency_id and st.effective_mode != 'register':
            raise UserError(_('Accounting posting supports the company currency only in this version.'))

    # ═════════════════════════ الاعتماد ═════════════════════════════
    def action_approve_issue(self):
        self._require_group('accountant')
        self._guard('approve_issue')
        for rec in self:
            rec._check_issue_ready()
            rec._check_kind_ready()               # السحب النقدي: حامل مصرَّح له + سقف + اعتماد حسب الحد
            rec._check_approval(_('Approve'))
            if rec.purpose == 'payment' and rec.payment_kind != 'cash_withdrawal' and rec.unallocated_amount > 0:
                rec._require_group('approver')    # شيك غير مخصص بالكامل (سلفة مورد) يحتاج معتمدًا ماليًا
            before = rec._snapshot()
            leaf = rec._pick_leaf()
            vals = {
                'state': 'open', 'out_stage': 'approved', 'custody_type': 'company', 'bank_position': 'none',
                'custody_since': fields.Datetime.now(), 'holder_id': self.env.user.id,
                'approved_by_id': self.env.user.id, 'approved_date': fields.Datetime.now(),
            }
            if leaf:
                vals.update({'leaf_id': leaf.id, 'book_id': leaf.book_id.id, 'cheque_number': leaf.number,
                             'journal_id': leaf.book_id.journal_id.id})
            rec._engine_write(vals)
            rec._log('issue_approved', '', before=before)
            rec._acc_event('approve')
        return True

    # ═════════════════════════ التحرير والتوقيع والتسليم ══════════════
    def _do_write_out(self, *, date=None, payee_name=''):
        self._require_group('accountant', 'custodian')
        self._guard('write_out', require={'out_stage': ('approved',), 'custody_type': ('company',)})
        for rec in self:
            before = rec._snapshot()
            vals = {'out_stage': 'written'}
            if payee_name:
                vals['payee_name'] = payee_name
            rec._engine_write(vals)
            rec.leaf_id._set_state('written')
            rec._log('issue_written', '', before=before, date=date)

    def _do_sign_out(self, *, signatory='', date=None):
        self._require_group('approver')
        self._guard('sign_out', require={'out_stage': ('written',), 'custody_type': ('company',)})
        for rec in self:
            st = rec._settings()
            if st.segregation_of_duties:
                writer = self.env['octa.cheque.event'].sudo().search(
                    [('cheque_id', '=', rec.id), ('event_type', '=', 'issue_written')], order='id desc', limit=1)
                if writer and writer.user_id == self.env.user and not self.env.su:
                    raise UserError(_('Separation of duties: you cannot sign a cheque you wrote yourself.'))
            before = rec._snapshot()
            rec._engine_write({'out_stage': 'signed'})
            rec.leaf_id._set_state('signed')
            rec._log('issue_signed', '', before=before, note=signatory, date=date)

    def _do_deliver_out(self, *, date, receiver='', ref='', attachments=None):
        self._require_group('accountant', 'custodian')
        self._guard('deliver_out', require={'custody_type': ('company',)})
        for rec in self:
            st = rec._settings()
            if rec.out_stage == 'delivered':
                raise UserError(_('The cheque is already delivered.'))
            if st.require_sign_before_delivery and rec.out_stage != 'signed':
                raise UserError(_('The cheque must be written and signed before it is delivered (according to the company settings).'))
            if rec.stop_state in ('requested', 'confirmed'):
                raise UserError(_('It has a stop payment request; it cannot be delivered.'))
            before = rec._snapshot()
            rec._engine_write({
                'out_stage': 'delivered', 'custody_type': 'supplier', 'custody_partner_id': rec.partner_id.id,
                'location_id': False, 'holder_id': False, 'custody_since': fields.Datetime.now(),
                'receipt_date': date,
            })
            if rec.leaf_id:
                rec.leaf_id._set_state('delivered')
            ev = rec._log('issue_delivered', '', before=before, ref=ref, note=receiver, attachments=attachments)
            rec._acc_event('issue', event=ev, date=date)

    # ═════════════════════════ نتيجة الصرف ══════════════════════════
    def _next_attempt_no(self):
        self.ensure_one()
        return max(self.attempt_ids.mapped('attempt_no') or [0]) + 1

    def _do_cash_out(self, *, date, ref='', bank_ref='', payment=None, acc_date=None, attachments=None):
        """تأكيد صرف شيك الشركة من البنك (خصم من الحساب البنكي)."""
        self._require_group('accountant')
        self._guard('cash_out', require={'custody_type': ('supplier',)})
        for rec in self:
            if rec.out_stage != 'delivered':
                raise UserError(_('Only a delivered cheque can be cashed.'))
            if date < rec.receipt_date:
                raise UserError(_('The payment date cannot be before the delivery date.'))
            rec._check_payment_link_out(payment)
            before = rec._snapshot()
            with engine():
                att = self.env['octa.cheque.attempt'].sudo().create({
                    'cheque_id': rec.id, 'attempt_no': rec._next_attempt_no(), 'kind': 'supplier',
                    'state': 'collected', 'journal_id': rec.journal_id.id, 'presented_date': date,
                    'result_date': date, 'bank_ref': bank_ref or ref,
                    'payment_id': payment.id if payment else False,
                })
            auto_note = rec._adv_auto_kind()
            vals = {'state': 'cashed', 'collected_date': date}
            if rec.payment_kind == 'cash_withdrawal':
                vals['cash_state'] = 'pending'       # النقدية خرجت من البنك مع الحامل ولم تدخل الخزنة بعد
            if rec.stop_state == 'requested':
                vals['stop_state'] = 'denied'        # صُرف رغم طلب الإيقاف: يُعتبر الطلب متعذّرًا
            rec._engine_write(vals)
            if rec.leaf_id:
                rec.leaf_id._set_state('cashed')
            note = ''
            if rec.cheque_date and date < rec.cheque_date:
                note = _('Cashed before the date written on the cheque.')
            if auto_note:
                note = (note + ' — ' if note else '') + auto_note
            ev = rec._log('issue_cashed', note, before=before, ref=ref, attempt=att, attachments=attachments)
            rec._acc_event('cash', event=ev, attempt=att, date=date, payment=payment, acc_date=acc_date)

    # ═════════════════════════ السحب النقدي: توريد النقدية للخزنة ════════════
    def _do_cash_receive(self, *, date, journal=None, amount=None, note='', acc_date=None, attachments=None):
        """توريد نقدية شيك السحب إلى خزنة الشركة، كاملة أو بعجز موثّق. يقفل «النقدية بالطريق» على الحامل."""
        self._require_group('accountant', 'custodian')
        self._guard('cash_receive')
        today = fields.Date.context_today(self)
        for rec in self:
            if rec.payment_kind != 'cash_withdrawal':
                raise UserError(_('This action is for cash withdrawal cheques only.'))
            if rec.cash_state != 'pending':
                raise UserError(_('The cash of this withdrawal was already recorded as received.'))
            if date < rec.collected_date:
                raise UserError(_('The receipt date in the safe cannot be before the date the bank paid the cheque.'))
            if date > today:
                raise UserError(_('The receipt date in the safe cannot be in the future.'))
            cur = rec.currency_id
            received = rec.amount if amount is None else amount
            if cur.compare_amounts(received, 0.0) < 0 or cur.compare_amounts(received, rec.amount) > 0:
                raise UserError(_('The received amount must be between zero and the cheque amount (%s).', cur.format(rec.amount)))
            shortage = rec.amount - received
            short = cur.compare_amounts(shortage, 0.0) > 0
            if short and not (note or '').strip():
                raise UserError(_('The amount received is less than the cheque amount; write the reason for the shortage and how it will be handled.'))
            st = rec._settings()
            box = (journal or st.cash_default_journal_id).sudo()   # أمين الخزنة قد لا يملك قراءة دفاتر اليومية
            has_cash = cur.compare_amounts(received, 0.0) > 0
            if has_cash:
                if not box:
                    raise UserError(_('Set the safe that received the cash.'))
                if box.type != 'cash' or box.company_id != rec.company_id:
                    raise UserError(_('"%s" is not a cash journal of this company.', box.display_name))
            if st.segregation_of_duties and not self.env.su and \
                    rec.partner_id.commercial_partner_id == self.env.user.partner_id.commercial_partner_id:
                raise UserError(_('Separation of duties: the bearer cannot record the safe receipt of the cash they withdrew.'))
            before = rec._snapshot()
            rec._engine_write({
                'cash_state': 'short' if short else 'received', 'cash_received_date': date,
                'cash_received_amount': received, 'cash_shortage': shortage if short else 0.0,
                'cash_journal_id': box.id if has_cash else False, 'cash_receiver_id': self.env.user.id,
            })
            detail = _('%(r)s received in safe %(b)s', r=cur.format(received), b=box.display_name) if has_cash \
                else _('No cash was received')
            if short:
                detail += ' — ' + _('Shortage %s', cur.format(shortage))
            ev = rec._log('cash_shortage' if short else 'cash_received', note or '', before=before, note=detail,
                          attachments=attachments, date=date)
            rec._acc_event('cash_receive', event=ev, date=date, acc_date=acc_date)
        return True

    def _do_cash_receive_undo(self, *, reason, acc_date=None):
        """تصحيح توريد سُجّل بالخطأ (المبلغ أو الخزنة أو التاريخ): يُلغى التوريد وتعود النقدية «بالطريق» على الحامل
        ليُسجَّل التوريد الصحيح من جديد. مع الترحيل يُعكس قيد التوريد بقيد عكسي؛ قيد الصرف من البنك لا يُمسّ.
        قرار معتمد مالي بسبب مكتوب، ويبقى التوريد الملغى وسببه في سجل الأحداث."""
        self._require_group('approver')
        self._guard('cash_receive_undo')
        for rec in self:
            if rec.payment_kind != 'cash_withdrawal':
                raise UserError(_('This action is for cash withdrawal cheques only.'))
            if rec.cash_state not in ('received', 'short'):
                raise UserError(_('There is no recorded handover on cheque %s to undo.', rec.name))
            if not (reason or '').strip():
                raise UserError(_('Write the reason for undoing the handover (wrong amount, safe or date ...).'))
            cur = rec.currency_id
            before = rec._snapshot()
            was = _('The cash handover %(r)s of %(d)s was cancelled', r=cur.format(rec.cash_received_amount),
                    d=rec.cash_received_date)
            if rec.cash_journal_id:
                was += ' — ' + _('Safe %s', rec.cash_journal_id.sudo().display_name)
            if cur.compare_amounts(rec.cash_shortage, 0.0) > 0:
                was += ' — ' + _('Shortage %s', cur.format(rec.cash_shortage))
            target = rec.with_context(octa_acc_date=acc_date) if acc_date else rec
            target.sudo()._acc_cw_unreceive()
            rec._engine_write({
                'cash_state': 'pending', 'cash_received_date': False, 'cash_received_amount': 0.0,
                'cash_shortage': 0.0, 'cash_journal_id': False, 'cash_receiver_id': False,
            })
            rec._log('cash_receive_reversed', reason, before=before, note=was)
            if rec.adv_pending:
                # كان ترحيل التوريد معلّقًا (حساب ناقص مثلًا): لم يعد هناك توريد يُرحَّل، فيُعاد تقييم المعلّق
                rec._acc_sync()
        return True

    def _do_set_kind(self, *, kind, reason, account=None):
        """تصحيح نوع الشيك بقرار معتمد مالي وسبب موثّق.

        * قبل التحصيل / الصرف (قائم أو مرفوض): بين «سداد التزامات» و«دفعة مقدمة» و«قبض / صرف مباشر» (بلا تخصيص وببيان،
          و``account`` حساب المقابل مع الترحيل)، وللصادر أيضًا من وإلى «سحب نقدي» (بضوابط السحب نفسها). يفيد الشيكات
          التي سُجّلت قبل وجود «نوع الشيك».
        * بعد التحصيل / الصرف: من «سداد التزامات» إلى «دفعة مقدمة» فقط، وتشغيليًا فقط (بلا ترحيل)، ليُخصَّص المبلغ
          غير المخصص على فاتورة لاحقًا. مع الترحيل المفعّل لا يُنشأ قيد بأثر رجعي، فيُرفض التحويل برسالة واضحة."""
        self._require_group('approver')
        self._guard('set_kind')
        labels = dict(self._fields['payment_kind']._description_selection(self.env))
        for rec in self:
            if kind not in labels:
                raise UserError(_('Unknown type.'))
            if rec.purpose != 'payment':
                raise UserError(_('The type of a guarantee cheque cannot be changed.'))
            if rec.payment_kind == kind:
                raise UserError(_('Cheque %s is already of this type.', rec.name))
            if not (reason or '').strip():
                raise UserError(_('Write the reason for changing the cheque type.'))
            if rec.endorsement_state == 'active':
                raise UserError(_('The cheque is currently endorsed to a vendor; its type cannot be changed.'))
            if rec.state in ('collected', 'cashed'):
                if rec.payment_kind != 'obligation' or kind != 'advance':
                    raise UserError(_('After collection / payment, an "Obligation settlement" cheque can be converted to "Advance payment" only.'))
                if rec.endorsement_state != 'none':
                    raise UserError(_('The cheque was collected by the vendor it was endorsed to and never entered the company bank; it cannot be converted to an advance payment.'))
                if rec.currency_id.compare_amounts(rec.unallocated_amount, 0.0) <= 0:
                    raise UserError(_('There is no unallocated amount on cheque %s.', rec.name))
                if rec._acc_mode() != 'register':
                    raise UserError(_(
                        'Accounting posting is enabled, and this cheque was collected / cashed without booking its '
                        'unallocated amount. This conversion does not create a retroactive entry; record the '
                        'unallocated amount in accounting manually.'))
            else:
                if 'cash_withdrawal' in (kind, rec.payment_kind) and rec.direction != 'out':
                    raise UserError(_('Cash withdrawal is for an outgoing cheque only.'))
                if kind != 'obligation' and rec._acc_mode() == 'notes':
                    raise UserError(_('Cheque type "%s" is not supported by the "Notes receivable and notes payable" policy in this version.',
                                      labels.get(kind)))
                if kind == 'cash_withdrawal':
                    rec._check_cash_withdrawal()      # بلا تخصيص، حامل مصرَّح له، ضمن الحد، وفصل المهام
            old = labels.get(rec.payment_kind)
            vals = {'payment_kind': kind, 'adv_auto': False}
            if kind == 'direct':
                vals['direct_label'] = (rec.direct_label or '').strip() or reason.strip()
                if account:
                    vals['direct_account_id'] = account.id
            elif rec.payment_kind == 'direct':
                vals['direct_account_id'] = False
            rec._engine_write(vals)
            if kind == 'direct':
                rec._check_direct()                   # بلا تخصيص، ببيان، وبحساب مقابل مع الترحيل
            rec._log('correction', reason, note=_('Cheque type: %(o)s → %(n)s', o=old, n=labels.get(kind)))
        return True

    def _do_set_direct_account(self, *, account, reason=''):
        """تحديد / تصحيح «حساب المقابل» لشيك قبض / صرف مباشر بعد اعتماده، ما دام لم يُرحَّل. إن كان ترحيله معلّقًا
        لنقص الحساب يُرحَّل فورًا بعد تحديده."""
        self._require_group('accountant')
        self._guard('direct_account')
        for rec in self:
            if rec.payment_kind != 'direct':
                raise UserError(_('The counterpart account is only for "Direct receipt / payment" cheques.'))
            if not account:
                raise UserError(_('Choose the counterpart account.'))
            if rec.sudo()._acc_live_entry('dx_post'):
                raise UserError(_('Cheque %s is already posted on the counterpart account; after posting, the account is '
                                  'corrected with an accounting entry.', rec.name))
            old = rec.direct_account_id.display_name or _('Not Set')
            rec._engine_write({'direct_account_id': account.id})
            rec._log('correction', reason, note=_('Counterpart account: %(o)s → %(n)s', o=old, n=account.display_name))
            if rec.adv_pending:
                rec._acc_sync()
        return True

    def _check_payment_link_out(self, payment):
        self.ensure_one()
        if not payment:
            return
        self._acc_check_link_allowed(payment)
        if payment.partner_id.commercial_partner_id != self.partner_id.commercial_partner_id:
            raise UserError(_('The linked payment belongs to another partner.'))
        if payment.payment_type != 'outbound' or payment.state in ('canceled', 'draft'):
            raise UserError(_('The linked payment must be a posted outgoing payment.'))
        if payment.octa_cheque_id and payment.octa_cheque_id != self:
            raise UserError(_('The payment is linked to another cheque.'))
        if payment.currency_id != self.currency_id:
            raise UserError(_('The currency of the payment does not match the currency of the cheque.'))

    def _do_bank_reject_out(self, *, date, reason_id=None, reason_text='', ref='', fees=0.0, fee_note='',
                            attachments=None):
        """البنك رفض صرف شيك الشركة (رصيد غير كافٍ ...). الشيك يبقى لدى المورد والالتزام قائم."""
        self._require_group('accountant')
        self._guard('bank_reject_out', require={'custody_type': ('supplier',)})
        for rec in self:
            if rec.out_stage != 'delivered':
                raise UserError(_('A bank rejection is for a cheque delivered to the vendor.'))
            if not reason_text:
                raise UserError(_('Enter the original rejection reason as received from the bank.'))
            before = rec._snapshot()
            with engine():
                att = self.env['octa.cheque.attempt'].sudo().create({
                    'cheque_id': rec.id, 'attempt_no': rec._next_attempt_no(), 'kind': 'supplier',
                    'state': 'rejected', 'journal_id': rec.journal_id.id, 'presented_date': date,
                    'result_date': date, 'bank_ref': ref, 'fees': fees, 'fee_note': fee_note,
                    'reject_reason_id': reason_id.id if reason_id else False, 'reject_text': reason_text,
                })
            rec._engine_write({'state': 'rejected'})
            ev = rec._log('issue_bank_rejected', reason_text, before=before, ref=ref, attempt=att,
                          attachments=attachments)
            rec._acc_event('bank_reject_out', event=ev, attempt=att, date=date)

    def _do_supplier_return(self, *, date, reason='', receiver='', location=None, leaf_state='cancelled',
                            attachments=None):
        """المورد رد الشيك للشركة (قبل الصرف). الورقة لا تعود متاحة أبدًا."""
        self._require_group('accountant', 'custodian')
        self._guard('supplier_return', require={'custody_type': ('supplier',)})
        for rec in self:
            if rec.out_stage != 'delivered':
                raise UserError(_('This action is for a cheque delivered to the vendor.'))
            if leaf_state not in ('cancelled', 'damaged'):
                raise UserError(_('Status of the leaf after the return: cancelled or damaged.'))
            before = rec._snapshot()
            rec.allocation_ids.filtered(lambda a: a.state == 'active')._release_unsettled(
                reason=_('Returned by Vendor'))
            rec._engine_write({
                'state': 'returned', 'custody_type': 'company', 'custody_partner_id': False,
                'location_id': (location or rec._settings().default_location_id).id or False,
                'holder_id': self.env.user.id, 'custody_since': fields.Datetime.now(),
            })
            if rec.leaf_id:
                rec.leaf_id._set_state(leaf_state, reason or _('Returned by Vendor'))
            ev = rec._log('issue_returned', reason, before=before, note=receiver, attachments=attachments)
            rec._acc_event('issue_reverse', event=ev, date=date)
            rec._refresh_follow_up()

    # ═════════════════════════ إيقاف الصرف ═══════════════════════════
    def _do_stop_request(self, *, date, reason, ref='', attachments=None):
        self._require_group('accountant')
        self._guard('stop_request', require={'stop_state': ('none', 'denied')})
        for rec in self:
            if rec.out_stage != 'delivered':
                raise UserError(_('A stop request is for a delivered cheque (a cheque not delivered is cancelled instead of stopped).'))
            if not reason:
                raise UserError(_('The reason of the stop request is required.'))
            before = rec._snapshot()
            rec._engine_write({'stop_state': 'requested'})
            rec._log('stop_requested', reason, before=before, ref=ref, attachments=attachments)

    def _do_stop_reply(self, *, confirmed, date, ref='', note='', attachments=None):
        """رد البنك على طلب الإيقاف: أكّد الإيقاف أو تعذّر (مثلًا الشيك صُرف / قُدّم سابقًا)."""
        self._require_group('accountant')
        self._guard('stop_reply', require={'stop_state': ('requested',)})
        for rec in self:
            before = rec._snapshot()
            rec._engine_write({'stop_state': 'confirmed' if confirmed else 'denied'})
            rec._log('stop_confirmed' if confirmed else 'stop_denied', note, before=before, ref=ref,
                     attachments=attachments)

    def _do_void_stopped(self, *, date, reason='', location=None, receiver='', leaf_state='cancelled'):
        """إبطال الشيك بعد تأكيد البنك للإيقاف: يبقى التزام المورد قائمًا والورقة لا تعود متاحة."""
        self._require_group('approver')
        self._guard('void_stopped', require={'stop_state': ('confirmed',)})
        for rec in self:
            before = rec._snapshot()
            rec.allocation_ids.filtered(lambda a: a.state == 'active')._release_unsettled(
                reason=_('Void the cheque after the stop payment'))
            rec._engine_write({'state': 'cancelled', 'follow_up': 'dispute' if rec.custody_type == 'supplier'
                               else 'none',
                               'follow_up_note': _('A cheque with stopped payment whose original is not recovered yet.')
                               if rec.custody_type == 'supplier' else False})
            if rec.leaf_id:
                rec.leaf_id._set_state(leaf_state, reason or _('Stop Payment'))
            ev = rec._log('cancelled', reason or _('Void after stop payment'), before=before, note=receiver)
            rec._acc_event('issue_reverse', event=ev, date=date)

    # ═════════════════════════ إلغاء ═════════════════════════════════
    def _do_cancel_draft(self, *, reason=''):
        self._require_group('accountant')
        self._guard('cancel_draft')
        for rec in self:
            before = rec._snapshot()
            rec.allocation_ids.filtered(lambda a: a.state == 'active')._release_unsettled(
                reason=reason or _('Cancel Draft'))
            rec._engine_write({'state': 'cancelled'})
            rec._log('cancelled', reason, before=before)

    def _do_cancel_before_delivery(self, *, reason, leaf_state='cancelled'):
        """إلغاء شيك صادر معتمد لم يُسلَّم. الورقة التي لم تُحرَّر تعود متاحة، والمحرَّرة تُتلف / تُلغى."""
        self._require_group('accountant')
        self._guard('cancel_before_delivery')
        for rec in self:
            if rec.direction != 'out':
                raise UserError(_('This action is for outgoing cheques.'))
            if rec.state == 'draft':
                rec._do_cancel_draft(reason=reason)
                continue
            if rec.out_stage == 'delivered' or rec.custody_type != 'company':
                raise UserError(_('The cheque was delivered to the vendor; use Returned by Vendor or Stop Payment.'))
            if not reason:
                raise UserError(_('The cancellation reason is required.'))
            if leaf_state not in ('cancelled', 'damaged'):
                raise UserError(_('Leaf status: cancelled or damaged.'))
            before = rec._snapshot()
            rec.allocation_ids.filtered(lambda a: a.state == 'active')._release_unsettled(reason=reason)
            leaf = rec.leaf_id
            rec._engine_write({'state': 'cancelled'})
            if leaf:
                if rec.out_stage == 'approved':
                    # لم تُلمس الورقة: تُفك العلاقة وتعود متاحة (الورقة لا ترتبط بشيك ملغى)
                    rec._engine_write({'leaf_id': False})
                    leaf._set_state('available')
                else:
                    leaf._set_state(leaf_state, reason)
            rec._log('cancelled', reason, before=before)
