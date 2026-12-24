# -*- coding: utf-8 -*-
"""محرك الأثر المحاسبي للشيكات.

المبادئ:
* السياسة الافتراضية «سجل ومتابعة فقط» ولا تُنشئ أي قيد. التفعيل مرهون باكتمال إعدادات الشركة وقرار المحاسب.
* لا حسابات ولا معرّفات مكتوبة بالكود؛ كل شيء من ``octa.cheque.settings`` وحسابات الفواتير نفسها.
* نمط تصريحي: لكل تخصيص نحسب «الحالة المحاسبية المطلوبة» من حالة الشيك ونقارنها بـ ``acc_status`` ثم ننفّذ
  الانتقالات الناقصة فقط، فلا يتكرر ترحيل ولا يضيع (مع مفتاح فريد في ``octa.cheque.entry`` كحارس أخير).
* لا نكتب ``amount_residual`` ولا ``payment_state`` أبدًا؛ التسوية بـ ``reconcile()`` المعتمد في أودو.
* تواريخ الإقفال تُحترم: أودو لا يرفض الترحيل في فترة مقفلة بل يزيح تاريخ القيد بصمت لما بعد القفل، وهذا يخفي الفرق؛
  لذلك نفحص التاريخ بأنفسنا قبل أي أثر جانبي. الواقعة التشغيلية (تحصيل فعلي من البنك مثلًا) لا تُمنع بسبب القفل،
  بل يبقى أثرها المحاسبي «معلّقًا» بسبب ظاهر على التخصيص، ويُرحَّل لاحقًا بتاريخ قيد صريح أو بعد فتح الفترة.
* العملة: عملة الشركة فقط في هذا الإصدار (التخصيص العابر للعملات ممنوع أصلًا).
* الدفعات المقدمة والسحب النقدي أثرهما على مستوى الشيك نفسه لا على تخصيص بعينه: انظر ``accounting_advance.py``.

أنواع الحالة المحاسبية للتخصيص (acc_status):
  none     لا قيد قائم
  booked   مثبّت في أوراق القبض / الدفع (سياسة notes)
  uc       محوَّل لحساب «شيكات تحت التحصيل»
  endorsed مثبّت عند المورد (سياسة notes) بعد التظهير
  issued   شيك صادر مثبّت في أوراق الدفع
  paid     سُوّي محاسبيًا بالتحصيل / الصرف
"""
from odoo import api, fields, models, Command, _
from odoo.exceptions import UserError
from odoo.tools import float_compare, float_is_zero
from odoo.tools.misc import format_date

from .common import engine, in_engine

RECV_PAY_TYPES = ('asset_receivable', 'liability_payable')


class AccountingLocked(UserError):
    """تاريخ القيد المطلوب داخل فترة مقفلة. تُسجَّل الواقعة التشغيلية ويُعلَّق الأثر المحاسبي بسبب ظاهر."""


# ═══════════════════════════ امتدادات أودو ═══════════════════════════════════
class AccountPayment(models.Model):
    _inherit = 'account.payment'

    octa_cheque_id = fields.Many2one('octa.cheque', string='Related Cheque', index='btree_not_null', copy=False,
                                     ondelete='restrict', readonly=True)

    def _octa_guard(self):
        if in_engine():
            return
        for pay in self:
            if pay.sudo().octa_cheque_id:
                raise UserError(_(
                    'Payment %(p)s is linked to cheque %(c)s; it cannot be cancelled or reset to draft from here. '
                    'Use the cheque actions (substitute settlement / cancel ...).',
                    p=pay.name or pay.id, c=pay.sudo().octa_cheque_id.name))

    def action_cancel(self):
        self._octa_guard()
        return super().action_cancel()

    def action_draft(self):
        self._octa_guard()
        return super().action_draft()

    def action_reject(self):
        self._octa_guard()
        return super().action_reject()

    def unlink(self):
        self._octa_guard()
        return super().unlink()

    def write(self, vals):
        if 'octa_cheque_id' in vals and not in_engine():
            raise UserError(_('A payment is linked to a cheque from the cheque actions only.'))
        return super().write(vals)


class AccountMove(models.Model):
    _inherit = 'account.move'

    octa_entry_ids = fields.One2many('octa.cheque.entry', 'move_id', string='Cheques Effect')

    def _octa_guard(self):
        if in_engine():
            return
        for move in self:
            if move.sudo().octa_entry_ids:
                raise UserError(_(
                    'Entry %(m)s was created by a cheque action (%(c)s); it cannot be changed or cancelled '
                    'manually. Use the cheque actions to reverse it.',
                    m=move.name, c=move.sudo().octa_entry_ids[:1].cheque_id.name))

    def button_draft(self):
        self._octa_guard()
        return super().button_draft()

    def button_cancel(self):
        self._octa_guard()
        return super().button_cancel()

    def unlink(self):
        self._octa_guard()
        return super().unlink()


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    octa_allocation_id = fields.Many2one('octa.cheque.allocation', string='Cheque Allocation', index='btree_not_null',
                                         copy=False, ondelete='set null')


# ═══════════════════════════ محرك الشيك ══════════════════════════════════════
class OctaChequeAccounting(models.Model):
    _inherit = 'octa.cheque'

    # ── أدوات عامة ───────────────────────────────────────────────────
    def _acc_mode(self):
        self.ensure_one()
        if self.purpose != 'payment' or self.acc_recorded_previously:
            return 'register'
        return self._settings().effective_mode

    def _acc_check_link_allowed(self, payment):
        """ربط دفعة جاهزة بالتحصيل مسموح في سياسة «سجل فقط»؛ مع الترحيل يُنشئ المحرك الدفعات بنفسه."""
        for rec in self:
            if payment and rec._acc_mode() != 'register':
                raise UserError(_('With accounting posting enabled, the system creates the collection payment itself; do not link an existing payment.'))

    def _acc_event(self, kind, *, event=None, attempt=None, date=None, payment=None, acc_date=None):
        """نقطة الدخول من دورة حياة الشيك. ``kind`` للتوثيق فقط؛ الحالة المطلوبة تُحسب من الشيك نفسه.
        ``acc_date`` تاريخ قيد محاسبي صريح (اختياري) يتجاوز تواريخ الوقائع، مثلًا عند إقفال الفترة."""
        acc_date = acc_date or self.env.context.get('octa_acc_date') or None
        for rec in self:
            if payment:
                with engine():
                    payment.sudo().write({'octa_cheque_id': rec.id})
            rec._acc_sync(date=date, event=event, attempt=attempt, acc_date=acc_date, origin=kind)

    def _acc_sync(self, date=None, event=None, attempt=None, acc_date=None, origin=None):
        """``origin`` اسم الواقعة التي استدعت المزامنة (collect / cash / ...) أو None لمزامنة عامة. يلزم لخطوات
        مستوى الشيك (إثبات الدفعة المقدمة / السحب النقدي) التي تُنفَّذ عند واقعتها فقط ولا تُرحَّل بأثر رجعي."""
        acc_date = acc_date or self.env.context.get('octa_acc_date') or None
        for rec in self:
            mode = rec._acc_mode()
            if mode == 'register':
                continue
            if rec.currency_id != rec.company_id.currency_id:
                raise UserError(_('Accounting posting supports the company currency only in this version.'))
            rec._lock()
            # دور المستخدم في الشيكات تحقّق منه الإجراء المستدعي (_do_*). من هنا يعمل المحرك بصلاحيته هو: يقرأ الفواتير
            # والحسابات والدفاتر وينشئ القيود، فلا يُشترط على محاسب الشيكات أو أمين العهدة صلاحيات تطبيق المحاسبة
            # (بدون ذلك يفشل التحصيل برسالة «غير مسموح بالوصول لقيود اليومية» عند أول قراءة لفاتورة الالتزام).
            # sudo لا يغيّر المستخدم: الأحداث تُسجَّل باسمه واستثناءات قفل الفترة الممنوحة له تبقى سارية.
            rec = rec.sudo()
            ctx = {'date': date, 'event': event, 'attempt': attempt, 'acc_date': acc_date, 'origin': origin}
            if rec.payment_kind == 'cash_withdrawal':
                rec._acc_sync_cash(mode, ctx)
                continue
            if rec.payment_kind == 'direct':
                rec._acc_sync_direct(mode, ctx)
                continue
            if rec.direction == 'in':
                rec._acc_sync_in(mode, ctx)
            else:
                rec._acc_sync_out(mode, ctx)
            if rec.payment_kind == 'advance':
                rec._acc_sync_advance(mode, ctx)

    def _acc_open_period(self, date):
        """يرفض التاريخ الواقع في فترة مقفلة قبل أي أثر جانبي (انظر ملاحظة تواريخ الإقفال أعلى الملف).
        استثناءات القفل الممنوحة للمستخدم الحالي تُحترم لأن sudo لا يغيّر المستخدم."""
        self.ensure_one()
        if not date:
            return
        violated = self.company_id.sudo()._get_lock_date_violations(
            date, fiscalyear=True, sale=False, purchase=False, tax=False, hard=True)
        if violated:
            raise AccountingLocked(_(
                'The entry of cheque %(c)s dated %(d)s is in a locked period: %(l)s. The event was recorded and '
                'its accounting entry is pending; use "Retry Posting" with an entry date after the lock.',
                c=self.name, d=format_date(self.env, date),
                l=self.env['res.company']._format_lock_dates(violated)))

    def _acc_date(self, ctx, step):
        """تاريخ قيد كل خطوة: التاريخ الصريح أولًا، ثم تاريخ الواقعة الفعلي، ثم تاريخ الحدث. يُفحص القفل هنا
        لأن كل خطوة تحسب تاريخها قبل أن تُحدث أي أثر."""
        self.ensure_one()
        date = self._acc_pick_date(ctx, step)
        self._acc_open_period(date)
        return date

    def _acc_pick_date(self, ctx, step):
        if ctx.get('acc_date'):
            return ctx['acc_date']
        today = fields.Date.context_today(self)
        base = ctx.get('date') or today
        if step == 'receipt':
            return self.receipt_date or base
        if step == 'deposit':
            att = self.attempt_ids.filtered(lambda a: a.state == 'presented')[:1]
            return att.presented_date or base
        if step in ('collection', 'cash'):
            return self.collected_date or base
        if step == 'issue':
            return self.receipt_date or base
        if step == 'bounce':
            att = ctx.get('attempt')
            return (att.result_date if att and att.result_date else False) or base
        if step == 'endorse':
            end = self.endorsement_ids.filtered(lambda e: e.state in ('delivered', 'collected'))[:1]
            return end.date or base
        return base

    def _acc_try(self, allocs, func, *args):
        """ينفّذ خطوة ترحيل. إن وقع تاريخها في فترة مقفلة يُعلَّق الأثر على التخصيصات المعنية بدل إسقاط الواقعة."""
        try:
            return func(*args)
        except AccountingLocked as exc:
            msg = str(exc)
            for al in allocs:
                self._acc_set_status(al, al.acc_status, pending=True, note=msg[:240])
            self._log('accounting_pending', msg)
            return None

    # ── مساعدات القيود ───────────────────────────────────────────────
    def _acc_invoice_lines(self, ob, only_open=True):
        inv = ob.effective_invoice_id
        if not inv or inv.state != 'posted':
            return self.env['account.move.line']
        lines = inv.line_ids.filtered(lambda l: l.account_id.account_type in RECV_PAY_TYPES)
        return lines.filtered(lambda l: not l.reconciled) if only_open else lines

    def _acc_partner(self, ob):
        inv = ob.effective_invoice_id
        return (inv.commercial_partner_id if inv else ob.partner_id.commercial_partner_id)

    def _acc_ref(self, label):
        self.ensure_one()
        return '%s — %s' % (self.name, label)

    def _acc_create_move(self, lines, date, label, journal=None):
        """ينشئ قيدًا متنوعًا ويرحّله. sudo محدود بهذا الإنشاء بعد التحقق من الصلاحية والحراسة.
        ``journal`` دفتر بديل (مثل دفتر الخزنة عند توريد نقدية السحب)؛ الافتراضي دفتر قيود الشيكات."""
        self.ensure_one()
        st = self._settings()
        journal = journal or st.journal_id
        if not journal:
            raise UserError(_('Set the journal of the cheque entries in the cheque settings.'))
        self._acc_open_period(date)
        vals = {
            'move_type': 'entry', 'journal_id': journal.id, 'date': date, 'ref': self._acc_ref(label),
            'company_id': self.company_id.id,
            'line_ids': [Command.create(l) for l in lines],
        }
        with engine():
            move = self.env['account.move'].sudo().create(vals)
            move.action_post()
        return move

    def _acc_line(self, account, partner, debit=0.0, credit=0.0, alloc=None, name=''):
        return {
            'account_id': account.id, 'partner_id': partner.id, 'debit': debit, 'credit': credit,
            'name': name or self.name, 'octa_allocation_id': alloc.id if alloc else False,
        }

    def _acc_reconcile(self, *line_sets):
        lines = self.env['account.move.line']
        for s in line_sets:
            lines |= s
        lines = lines.filtered(lambda l: not l.reconciled)
        if len(lines) < 2:
            return
        with engine():
            lines.sudo().reconcile()

    def _acc_entry(self, kind, alloc, *, move=None, payment=None, amount=0.0, date=None, event=None, note='',
                   reverses=None, suffix='', key=None):
        """``key`` مفتاح ثابت لأثر لا يتكرر في عمر الشيك (مثل إثبات الدفعة المقدمة): القيد الفريد في قاعدة البيانات
        يرفض تكراره مهما كان مصدر الاستدعاء. بدونه يُبنى المفتاح بعدّاد كما في بقية الخطوات."""
        Entry = self.env['octa.cheque.entry'].sudo()
        if not key:
            n = Entry.search_count([('cheque_id', '=', self.id), ('kind', '=', kind),
                                    ('allocation_id', '=', alloc.id if alloc else False)]) + 1
            key = '%s:%s:%s%s' % (kind, alloc.id if alloc else 0, n, suffix)
        with engine():
            return Entry.create({
                'cheque_id': self.id, 'kind': kind, 'allocation_id': alloc.id if alloc else False,
                'move_id': move.id if move else False, 'payment_id': payment.id if payment else False,
                'amount': amount, 'date': date, 'event_id': event.id if event else False,
                'idem_key': key, 'note': note, 'reverses_entry_id': reverses.id if reverses else False,
            })

    def _acc_mark_reversed(self, alloc, kinds, by_entry=None):
        Entry = self.env['octa.cheque.entry'].sudo()
        live = Entry.search([('cheque_id', '=', self.id), ('allocation_id', '=', alloc.id),
                             ('kind', 'in', kinds), ('reversed', '=', False)])
        with engine():
            live.write({'reversed': True})
        return live

    def _acc_set_status(self, alloc, status, pending=False, note=''):
        with engine():
            alloc.sudo().write({'acc_status': status, 'acc_pending': pending, 'acc_note': note or False})

    def _acc_release_booking(self, alloc):
        """يعكس القيد القائم لتخصيص (أوراق قبض / تحت التحصيل / أوراق دفع) بكامل قيمته المثبتة، ويُستدعى قبل
        اختصار قيمة التخصيص. لا أثر له خارج سياسة «أوراق القبض والدفع» (لا قيد قائم على شيك لم يُحصَّل)."""
        self.ensure_one()
        if self._acc_mode() != 'notes' or alloc.is_late or alloc.acc_status in ('none', 'paid'):
            return
        self._lock()
        rec = self.sudo()       # كما في _acc_sync: دور المستخدم فحصه الإجراء المستدعي
        ctx = {'date': None, 'event': None, 'attempt': None,
               'acc_date': self.env.context.get('octa_acc_date') or None, 'origin': 'shrink'}
        if rec.direction == 'in':
            if alloc.direction == 'receivable' and alloc.acc_status in ('booked', 'uc'):
                rec._acc_try(alloc, rec._acc_bounce, alloc, ctx)
        elif alloc.acc_status == 'issued':
            rec._acc_try(alloc, rec._acc_issue_reverse, alloc, ctx)

    def _acc_holding_line(self, alloc):
        """سطر الأصل المحتجز حاليًا (أوراق قبض / تحت التحصيل) للتخصيص: مدين غير مسوّى."""
        st = self._settings()
        accounts = st.notes_receivable_account_id | st.under_collection_account_id
        lines = self.env['account.move.line'].sudo().search([
            ('octa_allocation_id', '=', alloc.id), ('account_id', 'in', accounts.ids),
            ('debit', '>', 0), ('reconciled', '=', False), ('parent_state', '=', 'posted')], order='id desc')
        return lines[:1]

    def _acc_alloc_ar_account(self, alloc):
        lines = self._acc_invoice_lines(alloc.obligation_id, only_open=False)
        return lines[:1].account_id

    # ═════════════════════════ الشيك الوارد ═══════════════════════════════
    def _acc_want_in(self, mode, alloc):
        """الحالة المحاسبية المطلوبة لتخصيص جهة القبض بحسب حالة الشيك."""
        self.ensure_one()
        st = self._settings()
        if alloc.state != 'active' or self.state in ('draft', 'rejected', 'returned', 'replaced', 'cancelled'):
            return 'none'
        if self.state == 'lost':
            return alloc.acc_status
        if self.state in ('collected',):
            return 'paid'
        if mode == 'on_collect':
            return 'none'
        # open
        if self.endorsement_state == 'active':
            return 'endorsed'
        att_open = self.open_attempt_id
        if att_open and st.under_collection_account_id and self.custody_type == 'bank':
            return 'uc'
        return 'booked'

    def _acc_sync_in(self, mode, ctx):
        self.ensure_one()
        # التخصيص «اللاحق» من رصيد دفعة مقدمة لا يمر بهذا المسار إطلاقًا (لا قيد بنك ثانٍ): يعالجه محرك الدفعات المقدمة
        recv = self.allocation_ids.filtered(lambda a: a.direction == 'receivable' and not a.is_late).sorted('id')
        pay = self.allocation_ids.filtered(lambda a: a.direction == 'payable' and a.endorsement_id)
        endorsed_final = self.state == 'collected' and self.endorsement_state == 'collected'
        # الجولة أ: فك التظهير القائم إن لم يعد مطلوبًا (رد المورد / رفض / إيقاف تخصيص)
        if mode == 'notes' and not endorsed_final:
            unwind = recv.filtered(lambda a: a.acc_status == 'endorsed' and self._acc_want_in(mode, a) != 'endorsed')
            if unwind:
                self._acc_try(unwind, self._acc_endorse_reverse, unwind, ctx)
        # الجولة ب: لكل تخصيص (الانتقالات بين none / booked / uc / paid)
        if not endorsed_final:
            for alloc in recv:
                cur = alloc.acc_status
                if cur == 'paid':
                    continue
                want = self._acc_want_in(mode, alloc)
                if want == 'endorsed':
                    want = 'booked'            # التظهير عملية على مستوى الشيك (الجولة ج)
                if want == cur:
                    continue
                self._acc_try(alloc, self._acc_step_in, mode, alloc, cur, want, ctx)
        # الجولة ج: التظهير (notes): الشيك المحجوز بأوراق القبض ينتقل لحساب المورد
        if mode == 'notes' and self.state == 'open' and self.endorsement_state == 'active':
            booked = recv.filtered(lambda a: a.state == 'active' and a.acc_status == 'booked')
            if booked:
                self._acc_try(booked, self._acc_endorse, booked, pay.filtered(lambda a: a.state == 'active'), ctx)
        # الجولة د: تأكيد المورد للتحصيل (on_collect): قيد مقاصة العميل ↔ المورد
        if mode == 'on_collect' and endorsed_final:
            todo = recv.filtered(lambda a: a.state == 'active' and a.acc_status != 'paid')
            if todo:
                self._acc_try(todo, self._acc_clearing, todo, pay.filtered(lambda a: a.state == 'active'), ctx)

    def _acc_step_in(self, mode, alloc, cur, want, ctx):
        """تنفّذ سلسلة الانتقال من ``cur`` إلى ``want`` لتخصيص جهة القبض."""
        if mode == 'on_collect':
            if want == 'paid':
                self._acc_collection_on_collect(alloc, ctx)
            return
        # سياسة notes
        if want == 'none':
            if cur in ('booked', 'uc'):
                self._acc_bounce(alloc, ctx)
            return
        if cur == 'none':
            if not self._acc_receipt(alloc, ctx):
                return
            cur = 'booked'
        if want == 'uc' and cur == 'booked':
            self._acc_deposit(alloc, ctx)
        elif want == 'booked' and cur == 'uc':
            self._acc_deposit_reverse(alloc, ctx)
        elif want == 'paid' and cur in ('booked', 'uc'):
            self._acc_collection_notes(alloc, ctx)

    # ── الاستلام: Dr أوراق قبض / Cr العميل ثم تسوية الفاتورة ─────────
    def _acc_receipt(self, alloc, ctx):
        st = self._settings()
        ob = alloc.obligation_id
        inv_lines = self._acc_invoice_lines(ob)
        if not ob.effective_invoice_id or ob.effective_invoice_id.state != 'posted':
            self._acc_set_status(alloc, 'none', pending=True, note=_('Waiting for a posted invoice for the obligation'))
            return False
        ar_account = self._acc_alloc_ar_account(alloc)
        partner = self._acc_partner(ob)
        date = self._acc_date(ctx, 'receipt')
        a = alloc.amount
        move = self._acc_create_move([
            self._acc_line(st.notes_receivable_account_id, partner, debit=a, alloc=alloc,
                           name=_('Receipt of cheque %s', self.cheque_number)),
            self._acc_line(ar_account, partner, credit=a, alloc=alloc,
                           name=_('Receipt of cheque %s', self.cheque_number)),
        ], date, _('Receipt of Cheque'))
        ar_line = move.line_ids.filtered(lambda l: l.account_id == ar_account and l.credit)
        self._acc_reconcile(ar_line, inv_lines)
        self._acc_entry('receipt', alloc, move=move, amount=a, date=date, event=ctx.get('event'))
        self._acc_set_status(alloc, 'booked')
        return True

    def _acc_deposit(self, alloc, ctx):
        st = self._settings()
        partner = self._acc_partner(alloc.obligation_id)
        hold = self._acc_holding_line(alloc)
        if not hold:
            return
        date = self._acc_date(ctx, 'deposit')
        a = alloc.amount
        move = self._acc_create_move([
            self._acc_line(st.under_collection_account_id, partner, debit=a, alloc=alloc,
                           name=_('Cheque %s under collection', self.cheque_number)),
            self._acc_line(st.notes_receivable_account_id, partner, credit=a, alloc=alloc,
                           name=_('Cheque %s under collection', self.cheque_number)),
        ], date, _('Deposit for Collection'))
        nr_credit = move.line_ids.filtered(lambda l: l.account_id == st.notes_receivable_account_id and l.credit)
        self._acc_reconcile(nr_credit, hold)
        self._acc_entry('deposit', alloc, move=move, amount=a, date=date, event=ctx.get('event'))
        self._acc_set_status(alloc, 'uc')

    def _acc_deposit_reverse(self, alloc, ctx):
        st = self._settings()
        partner = self._acc_partner(alloc.obligation_id)
        hold = self._acc_holding_line(alloc)
        if not hold:
            return
        date = self._acc_date(ctx, 'reverse')
        a = abs(hold.amount_residual) or alloc.amount      # المثبت فعلًا في الدفاتر
        move = self._acc_create_move([
            self._acc_line(st.notes_receivable_account_id, partner, debit=a, alloc=alloc,
                           name=_('Cheque %s withdrawn from collection', self.cheque_number)),
            self._acc_line(st.under_collection_account_id, partner, credit=a, alloc=alloc,
                           name=_('Cheque %s withdrawn from collection', self.cheque_number)),
        ], date, _('Withdraw from Collection'))
        uc_credit = move.line_ids.filtered(lambda l: l.account_id == st.under_collection_account_id and l.credit)
        self._acc_reconcile(uc_credit, hold)
        live = self._acc_mark_reversed(alloc, ['deposit'])
        self._acc_entry('deposit_reverse', alloc, move=move, amount=a, date=date, event=ctx.get('event'),
                        reverses=live[:1])
        self._acc_set_status(alloc, 'booked')

    # ── التحصيل ──────────────────────────────────────────────────────
    def _acc_create_payment(self, *, ptype, partner, amount, date, journal, dest_account, memo, alloc=None):
        """ينشئ دفعة ويرحّلها. sudo محدود بإنشاء الدفعة بعد التحقق من الصلاحية والحراسة."""
        self.ensure_one()
        if not journal:
            raise UserError(_('Set the company bank account for the collection / payment (journal).'))
        self._acc_open_period(date)
        vals = {
            'payment_type': ptype, 'partner_type': 'customer' if ptype == 'inbound' else 'supplier',
            'partner_id': partner.id, 'amount': amount, 'currency_id': self.currency_id.id, 'date': date,
            'journal_id': journal.id, 'memo': memo, 'destination_account_id': dest_account.id,
            'octa_cheque_id': self.id,
        }
        with engine():
            pay = self.env['account.payment'].sudo().create(vals)
            if not pay.outstanding_account_id:
                # مع تطبيق المحاسبة الكامل لا يُنشئ أودو قيدًا لدفعة طريقة دفعها بلا «حساب معلّق» (تبقى الدفعة بلا أثر
                # حتى مطابقة كشف البنك)، والمحرك كله قائم على هذا القيد: تسوية الفاتورة وحساب الدفعات المقدمة.
                # نستخدم الحساب المعلّق الافتراضي للشركة، وهو نفس ما يفعله أودو في نسخة الفوترة.
                try:
                    pay.outstanding_account_id = pay._get_outstanding_account(pay.payment_type)
                except UserError:
                    raise UserError(_(
                        'Journal "%s": there is no "Outstanding account" on the payment method and no default account '
                        'for the company, so the collection / payment entry cannot be created. Set it in the journal '
                        'settings.', journal.display_name))
            pay.action_post()
            if not pay.move_id:
                raise UserError(_(
                    'The payment entry could not be created on journal "%s"; check the "Outstanding Account" of the payment method in the journal settings.',
                    journal.display_name))
        return pay

    def _acc_payment_journal(self, ctx):
        att = ctx.get('attempt') or self.attempt_ids.filtered(lambda a: a.state == 'collected')[-1:]
        return att.journal_id or self.journal_id

    def _acc_collection_on_collect(self, alloc, ctx):
        ob = alloc.obligation_id
        if not ob.effective_invoice_id or ob.effective_invoice_id.state != 'posted':
            self._acc_set_status(alloc, 'none', pending=True, note=_('Waiting for a posted invoice for the obligation'))
            return
        date = self._acc_date(ctx, 'collection')
        partner = self._acc_partner(ob)
        ar_account = self._acc_alloc_ar_account(alloc)
        pay = self._acc_create_payment(
            ptype='inbound', partner=partner, amount=alloc.amount, date=date,
            journal=self._acc_payment_journal(ctx), dest_account=ar_account,
            memo=_('Collection of cheque %(n)s — %(o)s', n=self.cheque_number, o=ob.name), alloc=alloc)
        counterpart = pay.move_id.line_ids.filtered(lambda l: l.account_id == ar_account)
        self._acc_reconcile(counterpart, self._acc_invoice_lines(ob))
        self._acc_entry('collection', alloc, move=pay.move_id, payment=pay, amount=alloc.amount, date=date,
                        event=ctx.get('event'))
        self._acc_set_status(alloc, 'paid')

    def _acc_collection_notes(self, alloc, ctx):
        hold = self._acc_holding_line(alloc)
        if not hold:
            return
        date = self._acc_date(ctx, 'collection')
        partner = self._acc_partner(alloc.obligation_id)
        pay = self._acc_create_payment(
            ptype='inbound', partner=partner, amount=alloc.amount, date=date,
            journal=self._acc_payment_journal(ctx), dest_account=hold.account_id,
            memo=_('Collection of cheque %(n)s — %(o)s', n=self.cheque_number, o=alloc.obligation_id.name), alloc=alloc)
        counterpart = pay.move_id.line_ids.filtered(lambda l: l.account_id == hold.account_id)
        with engine():
            counterpart.sudo().write({'octa_allocation_id': alloc.id})
        self._acc_reconcile(counterpart, hold)
        self._acc_entry('collection', alloc, move=pay.move_id, payment=pay, amount=alloc.amount, date=date,
                        event=ctx.get('event'))
        self._acc_set_status(alloc, 'paid')

    # ── الرفض / الرد: عكس الاستلام وإعادة فتح الفاتورة ────────────────
    def _acc_bounce(self, alloc, ctx):
        """Dr العميل / Cr (أوراق قبض أو تحت التحصيل) مع فك تسوية الفاتورة."""
        hold = self._acc_holding_line(alloc)
        ob = alloc.obligation_id
        partner = self._acc_partner(ob)
        receipt_entry = self.env['octa.cheque.entry'].sudo().search([
            ('cheque_id', '=', self.id), ('allocation_id', '=', alloc.id), ('kind', '=', 'receipt'),
            ('reversed', '=', False)], order='id desc', limit=1)
        if not hold or not receipt_entry:
            self._acc_set_status(alloc, 'none', note=_('There is no open entry to reverse'))
            return
        ar_line = receipt_entry.move_id.line_ids.filtered(
            lambda l: l.account_id.account_type in RECV_PAY_TYPES and l.credit and l.octa_allocation_id == alloc)[:1]
        date = self._acc_date(ctx, 'bounce')
        a = abs(hold.amount_residual) or alloc.amount      # المثبت فعلًا في الدفاتر
        with engine():
            ar_line.sudo().remove_move_reconcile()
        move = self._acc_create_move([
            self._acc_line(ar_line.account_id, partner, debit=a, alloc=alloc,
                           name=_('Cheque %s bounced', self.cheque_number)),
            self._acc_line(hold.account_id, partner, credit=a, alloc=alloc,
                           name=_('Cheque %s bounced', self.cheque_number)),
        ], date, _('Cheque bounced / returned'))
        bounce_ar = move.line_ids.filtered(lambda l: l.account_id == ar_line.account_id and l.debit)
        bounce_hold = move.line_ids.filtered(lambda l: l.account_id == hold.account_id and l.credit)
        self._acc_reconcile(bounce_ar, ar_line)
        self._acc_reconcile(bounce_hold, hold)
        live = self._acc_mark_reversed(alloc, ['receipt', 'deposit'])
        self._acc_entry('bounce', alloc, move=move, amount=a, date=date, event=ctx.get('event'),
                        reverses=live[:1])
        self._acc_set_status(alloc, 'none')
        self._acc_sweep(ob)

    # ── التظهير (notes): Dr المورد / Cr أوراق قبض ──────────────────────
    def _acc_endorse(self, recv_allocs, pay_allocs, ctx):
        st = self._settings()
        end = self.endorsement_ids.filtered(lambda e: e.state == 'delivered')[:1]
        supplier = end.supplier_id.commercial_partner_id
        date = self._acc_date(ctx, 'endorse')
        lines, holds = [], []
        total_recv = sum(recv_allocs.mapped('amount'))
        for al in recv_allocs:
            hold = self._acc_holding_line(al)
            if not hold:
                raise UserError(_('The notes receivable line of allocation %s was not found.', al.display_name))
            holds.append((al, hold))
            lines.append(self._acc_line(hold.account_id, self._acc_partner(al.obligation_id), credit=al.amount,
                                        alloc=al, name=_('Endorsement of cheque %s', self.cheque_number)))
        bills = []
        covered = 0.0
        for al in pay_allocs:
            ap_account = self._acc_alloc_ar_account(al)
            if not ap_account:
                raise UserError(_('The vendor due "%s" has no posted invoice; create the vendor bill before the endorsement.',
                                  al.obligation_id.name))
            covered += al.amount
            lines.append(self._acc_line(ap_account, supplier, debit=al.amount, alloc=al,
                                        name=_('Endorsement of cheque %s', self.cheque_number)))
            bills.append(al)
        excess = total_recv - covered
        if float_compare(excess, 0.0, precision_rounding=self.currency_id.rounding) < 0:
            raise UserError(_('The total of the vendor allocations exceeds what is allocated on the customer side.'))
        if float_compare(excess, 0.0, precision_rounding=self.currency_id.rounding) > 0:
            default_ap = supplier.with_company(self.company_id).property_account_payable_id
            lines.append(self._acc_line(default_ap, supplier, debit=excess,
                                        name=_('Credit balance of the company with the vendor (excess endorsement)')))
        move = self._acc_create_move(lines, date, _('Endorse a cheque to a vendor'))
        for al, hold in holds:
            nr_credit = move.line_ids.filtered(lambda l: l.octa_allocation_id == al and l.credit)
            self._acc_reconcile(nr_credit, hold)
        for al in bills:
            ap_debit = move.line_ids.filtered(lambda l: l.octa_allocation_id == al and l.debit)
            self._acc_reconcile(ap_debit, self._acc_invoice_lines(al.obligation_id))
        for al, _hold in holds:
            self._acc_entry('endorse', al, move=move, amount=al.amount, date=date, event=ctx.get('event'))
            self._acc_set_status(al, 'endorsed')
        for al in bills:
            self._acc_entry('endorse', al, move=move, amount=al.amount, date=date, event=ctx.get('event'),
                            suffix='p')

    def _acc_endorse_reverse(self, recv_allocs, ctx):
        """عكس قيد التظهير: Dr أوراق قبض / Cr المورد، وفك تسوية فاتورة المورد؛ فيعود الشيك «محجوزًا» لدى الشركة."""
        st = self._settings()
        Entry = self.env['octa.cheque.entry'].sudo()
        entries = Entry.search([('cheque_id', '=', self.id), ('kind', '=', 'endorse'), ('reversed', '=', False),
                                ('allocation_id', 'in', recv_allocs.ids)])
        date = self._acc_date(ctx, 'reverse')
        for move in entries.move_id:
            nr_lines = move.line_ids.filtered(lambda l: l.credit and l.octa_allocation_id)
            ap_lines = move.line_ids.filtered(lambda l: l.debit)
            with engine():
                ap_lines.sudo().remove_move_reconcile()
            new_lines = []
            for l in nr_lines:
                new_lines.append(self._acc_line(l.account_id, l.partner_id, debit=l.credit, alloc=l.octa_allocation_id,
                                                name=_('Endorsement of cheque %s undone', self.cheque_number)))
            for l in ap_lines:
                new_lines.append(self._acc_line(l.account_id, l.partner_id, credit=l.debit, alloc=l.octa_allocation_id,
                                                name=_('Endorsement of cheque %s undone', self.cheque_number)))
            rev = self._acc_create_move(new_lines, date, _('Undo Endorsement'))
            by_key = {(l.account_id.id, l.octa_allocation_id.id): l for l in rev.line_ids if l.credit}
            for l in ap_lines:
                counter = by_key.get((l.account_id.id, l.octa_allocation_id.id))
                if counter:
                    self._acc_reconcile(counter, l)
            allocs = move.line_ids.octa_allocation_id
            for al in allocs.filtered(lambda a: a.direction == 'receivable'):
                self._acc_mark_reversed(al, ['endorse'])
                self._acc_entry('endorse_reverse', al, move=rev, amount=al.amount, date=date,
                                event=ctx.get('event'))
                self._acc_set_status(al, 'booked')
            for al in allocs.filtered(lambda a: a.direction == 'payable'):
                self._acc_mark_reversed(al, ['endorse'])
            for al in allocs:
                self._acc_sweep(al.obligation_id)

    # ── التظهير (on_collect): قيد مقاصة عند تأكيد المورد التحصيل ────────
    def _acc_clearing(self, recv_allocs, pay_allocs, ctx):
        end = self.endorsement_ids.filtered(lambda e: e.state == 'collected')[:1]
        supplier = end.supplier_id.commercial_partner_id
        date = ctx.get('acc_date') or end.result_date or self.collected_date or ctx.get('date') \
            or fields.Date.context_today(self)
        self._acc_open_period(date)
        for al in recv_allocs:
            if not al.obligation_id.effective_invoice_id or al.obligation_id.effective_invoice_id.state != 'posted':
                self._acc_set_status(al, 'none', pending=True, note=_('Waiting for a posted invoice for the obligation'))
                return
        for al in pay_allocs:
            if not al.obligation_id.effective_invoice_id or al.obligation_id.effective_invoice_id.state != 'posted':
                self._acc_set_status(recv_allocs[:1], 'none', pending=True,
                                     note=_('Waiting for the vendor bill of obligation %s', al.obligation_id.name))
                return
        lines, recv_pairs, pay_pairs = [], [], []
        total_recv = sum(recv_allocs.mapped('amount'))
        for al in recv_allocs:
            ar = self._acc_alloc_ar_account(al)
            lines.append(self._acc_line(ar, self._acc_partner(al.obligation_id), credit=al.amount, alloc=al,
                                        name=_('Clearing of endorsed cheque %s', self.cheque_number)))
            recv_pairs.append(al)
        covered = 0.0
        for al in pay_allocs:
            ap = self._acc_alloc_ar_account(al)
            covered += al.amount
            lines.append(self._acc_line(ap, supplier, debit=al.amount, alloc=al,
                                        name=_('Clearing of endorsed cheque %s', self.cheque_number)))
            pay_pairs.append(al)
        excess = total_recv - covered
        if float_compare(excess, 0.0, precision_rounding=self.currency_id.rounding) > 0:
            default_ap = supplier.with_company(self.company_id).property_account_payable_id
            lines.append(self._acc_line(default_ap, supplier, debit=excess,
                                        name=_('Credit balance of the company with the vendor (excess endorsement)')))
        elif float_compare(excess, 0.0, precision_rounding=self.currency_id.rounding) < 0:
            raise UserError(_('The total of the vendor allocations exceeds what is allocated on the customer side.'))
        move = self._acc_create_move(lines, date, _('Clearing of an Endorsed Cheque'))
        for al in recv_pairs:
            line = move.line_ids.filtered(lambda l: l.octa_allocation_id == al and l.credit)
            self._acc_reconcile(line, self._acc_invoice_lines(al.obligation_id))
            self._acc_entry('clearing', al, move=move, amount=al.amount, date=date, event=ctx.get('event'))
            self._acc_set_status(al, 'paid')
        for al in pay_pairs:
            line = move.line_ids.filtered(lambda l: l.octa_allocation_id == al and l.debit)
            self._acc_reconcile(line, self._acc_invoice_lines(al.obligation_id))
            self._acc_entry('clearing', al, move=move, amount=al.amount, date=date, event=ctx.get('event'),
                            suffix='p')

    # ═════════════════════════ الشيك الصادر ═══════════════════════════════
    def _acc_want_out(self, mode, alloc):
        self.ensure_one()
        if alloc.state != 'active' or self.state in ('draft', 'returned', 'replaced', 'cancelled'):
            return 'none'
        if self.state == 'lost':
            return alloc.acc_status
        if self.state == 'cashed':
            return 'paid'
        if mode == 'on_collect':
            return 'none'
        if self.state in ('open', 'rejected') and self.out_stage == 'delivered':
            return 'issued'
        return 'none'

    def _acc_sync_out(self, mode, ctx):
        self.ensure_one()
        for alloc in self.allocation_ids.filtered(lambda a: a.direction == 'payable' and not a.is_late).sorted('id'):
            want = self._acc_want_out(mode, alloc)
            cur = alloc.acc_status
            if want == cur or cur == 'paid':
                continue
            self._acc_try(alloc, self._acc_step_out, mode, alloc, cur, want, ctx)

    def _acc_step_out(self, mode, alloc, cur, want, ctx):
        ob = alloc.obligation_id
        if mode == 'on_collect':
            if want == 'paid':
                self._acc_cash(alloc, ctx, dest_from_invoice=True)
            return
        if want == 'none':
            if cur == 'issued':
                self._acc_issue_reverse(alloc, ctx)
            return
        if cur == 'none' and want in ('issued', 'paid'):
            if not self._acc_issue(alloc, ctx):
                return
            cur = 'issued'
        if want == 'paid' and cur == 'issued':
            self._acc_cash(alloc, ctx, dest_from_invoice=False)

    def _acc_issue(self, alloc, ctx):
        st = self._settings()
        ob = alloc.obligation_id
        if not ob.effective_invoice_id or ob.effective_invoice_id.state != 'posted':
            self._acc_set_status(alloc, 'none', pending=True, note=_('Waiting for a posted vendor bill for the obligation'))
            return False
        if not st.notes_payable_account_id:
            raise UserError(_('The notes payable account is not set in the settings.'))
        ap_account = self._acc_alloc_ar_account(alloc)
        partner = self._acc_partner(ob)
        date = self._acc_date(ctx, 'issue')
        a = alloc.amount
        move = self._acc_create_move([
            self._acc_line(ap_account, partner, debit=a, alloc=alloc, name=_('Delivery of cheque %s', self.cheque_number)),
            self._acc_line(st.notes_payable_account_id, partner, credit=a, alloc=alloc,
                           name=_('Delivery of cheque %s', self.cheque_number)),
        ], date, _('Delivery of an outgoing cheque'))
        ap_debit = move.line_ids.filtered(lambda l: l.account_id == ap_account and l.debit)
        self._acc_reconcile(ap_debit, self._acc_invoice_lines(ob))
        self._acc_entry('issue', alloc, move=move, amount=a, date=date, event=ctx.get('event'))
        self._acc_set_status(alloc, 'issued')
        return True

    def _acc_issue_reverse(self, alloc, ctx):
        st = self._settings()
        ob = alloc.obligation_id
        entry = self.env['octa.cheque.entry'].sudo().search([
            ('cheque_id', '=', self.id), ('allocation_id', '=', alloc.id), ('kind', '=', 'issue'),
            ('reversed', '=', False)], order='id desc', limit=1)
        if not entry:
            self._acc_set_status(alloc, 'none')
            return
        ap_line = entry.move_id.line_ids.filtered(lambda l: l.debit and l.octa_allocation_id == alloc)[:1]
        np_line = entry.move_id.line_ids.filtered(lambda l: l.credit and l.octa_allocation_id == alloc)[:1]
        partner = self._acc_partner(ob)
        date = self._acc_date(ctx, 'reverse')
        a = abs(np_line.amount_residual) or alloc.amount   # المثبت فعلًا في الدفاتر
        with engine():
            ap_line.sudo().remove_move_reconcile()
        move = self._acc_create_move([
            self._acc_line(np_line.account_id, partner, debit=a, alloc=alloc,
                           name=_('Reversal of outgoing cheque %s', self.cheque_number)),
            self._acc_line(ap_line.account_id, partner, credit=a, alloc=alloc,
                           name=_('Reversal of outgoing cheque %s', self.cheque_number)),
        ], date, _('Reverse an Outgoing Cheque'))
        self._acc_reconcile(move.line_ids.filtered(lambda l: l.account_id == ap_line.account_id and l.credit), ap_line)
        self._acc_reconcile(move.line_ids.filtered(lambda l: l.account_id == np_line.account_id and l.debit), np_line)
        live = self._acc_mark_reversed(alloc, ['issue'])
        self._acc_entry('issue_reverse', alloc, move=move, amount=a, date=date, event=ctx.get('event'),
                        reverses=live[:1])
        self._acc_set_status(alloc, 'none')
        self._acc_sweep(ob)

    def _acc_cash(self, alloc, ctx, dest_from_invoice):
        st = self._settings()
        ob = alloc.obligation_id
        partner = self._acc_partner(ob)
        date = self._acc_date(ctx, 'cash')
        if dest_from_invoice:
            if not ob.effective_invoice_id or ob.effective_invoice_id.state != 'posted':
                self._acc_set_status(alloc, 'none', pending=True, note=_('Waiting for a posted vendor bill for the obligation'))
                return
            dest = self._acc_alloc_ar_account(alloc)
        else:
            dest = st.notes_payable_account_id
        pay = self._acc_create_payment(
            ptype='outbound', partner=partner, amount=alloc.amount, date=date, journal=self.journal_id,
            dest_account=dest, memo=_('Payment of cheque %(n)s — %(o)s', n=self.cheque_number, o=ob.name), alloc=alloc)
        counterpart = pay.move_id.line_ids.filtered(lambda l: l.account_id == dest)
        if dest_from_invoice:
            self._acc_reconcile(counterpart, self._acc_invoice_lines(ob))
        else:
            with engine():
                counterpart.sudo().write({'octa_allocation_id': alloc.id})
            np_line = self.env['account.move.line'].sudo().search([
                ('octa_allocation_id', '=', alloc.id), ('account_id', '=', dest.id), ('credit', '>', 0),
                ('reconciled', '=', False), ('parent_state', '=', 'posted')], order='id desc', limit=1)
            self._acc_reconcile(counterpart, np_line)
        self._acc_entry('cash', alloc, move=pay.move_id, payment=pay, amount=alloc.amount, date=date,
                        event=ctx.get('event'))
        self._acc_set_status(alloc, 'paid')

    # ═════════════════════ تسوية الأرصدة المعلّقة (سداد بديل) ═══════════════
    def _acc_sweep(self, ob):
        """بعد إعادة فتح فاتورة (ارتداد / عكس) تُسوّى أي أرصدة أنشأها السداد البديل لنفس الالتزام: من جهة تخصيص
        السطر، أو — في السداد الثلاثي — من جهة التخصيص المقابل (فاتورة المورد حين يُفك التظهير بعد أن دفع العميل
        للمورد مباشرة)."""
        lines = self.env['octa.cheque.alt.settlement.line'].sudo().search([
            ('state', '=', 'done'), '|', ('obligation_id', '=', ob.id),
            ('counter_allocation_id.obligation_id', '=', ob.id)])
        for l in lines:
            self._acc_sweep_line(l, ob)

    def _acc_sweep_move(self, move):
        for al in move.line_ids.octa_allocation_id:
            if al.obligation_id:
                self._acc_sweep(al.obligation_id)

    def _acc_sweep_line(self, line, ob=None):
        ob = ob or line.obligation_id
        alloc = line.allocation_id if line.allocation_id.obligation_id == ob else line.counter_allocation_id
        inv_lines = self._acc_invoice_lines(ob)
        if not inv_lines:
            return
        credit_lines = self.env['account.move.line']
        if line.payment_id:
            if alloc != line.allocation_id:
                return          # الدفعة النقدية / التحويل تخص جهة تخصيص السطر وحدها
            credit_lines = line.payment_id.move_id.line_ids.filtered(
                lambda l: l.account_id.account_type in RECV_PAY_TYPES and not l.reconciled)
        elif line.move_id:
            credit_lines = line.move_id.line_ids.filtered(
                lambda l: l.account_id.account_type in RECV_PAY_TYPES and not l.reconciled
                and l.octa_allocation_id == alloc)
        credit_lines = credit_lines.filtered(lambda l: l.account_id == inv_lines[:1].account_id)
        if credit_lines:
            self._acc_reconcile(credit_lines, inv_lines)

    # ═════════════════════════ إعادة محاولة الترحيل المعلّق ═════════════════
    acc_pending_count = fields.Integer(string='Pending Postings', compute='_compute_acc_pending', search='_search_acc_pending')

    @api.depends('allocation_ids.acc_pending', 'adv_pending')
    def _compute_acc_pending(self):
        for rec in self:
            rec.acc_pending_count = len(rec.allocation_ids.filtered('acc_pending')) + (1 if rec.adv_pending else 0)

    def _search_acc_pending(self, operator, value):
        pend = self.env['octa.cheque.allocation'].sudo()._search([('acc_pending', '=', True)])
        ids = self.env['octa.cheque.allocation'].sudo().browse(pend).cheque_id.ids
        ids += self.sudo().search([('adv_pending', '=', True)]).ids
        if (operator, value) in (('>', 0), ('>=', 1), ('!=', 0)):
            return [('id', 'in', ids)]
        if (operator, value) in (('=', 0), ('<=', 0), ('<', 1)):
            return [('id', 'not in', ids)]
        return NotImplemented

    def _do_acc_retry(self, *, acc_date=None):
        """يعيد محاولة الترحيل المعلّق (فاتورة لم تُرحَّل بعد / فترة مقفلة). لا يغيّر حالة الشيك التشغيلية."""
        self._require_group('accountant')
        for rec in self:
            if rec._acc_mode() == 'register':
                raise UserError(_('Accounting posting is not enabled for this cheque.'))
            if not rec.allocation_ids.filtered('acc_pending') and not rec.adv_pending:
                raise UserError(_('There is no pending posting on cheque %s.', rec.name))
            rec._acc_sync(acc_date=acc_date)
            left = rec.allocation_ids.filtered('acc_pending')
            if left or rec.adv_pending:
                parts = []
                if left:
                    parts.append(_('%s allocations are still pending after the retry.', len(left)))
                if rec.adv_pending:
                    parts.append(_('Booking of the advance payment / cash withdrawal is still pending: %s', rec.adv_note or ''))
                rec._log('accounting_pending', ' '.join(parts))
            else:
                rec._log('accounting_posted', _('The pending posting is complete.'))

    # ═════════════════════════ الاستدعاءات القديمة (توافق) ════════════════
    def _acc_apply_pending(self):
        self._acc_sync()


# ═══════════════════════════ السداد البديل ═══════════════════════════════════
class OctaChequeAltSettlementAccounting(models.Model):
    _inherit = 'octa.cheque.alt.settlement'

    def _acc_alt_link(self, payment, lines):
        """يربط دفعة قائمة (يملكها المحاسب) بالسداد: تُعلَّم لتُستثنى من «نقد خارج الشيكات»."""
        self.ensure_one()
        with engine():
            payment.sudo().write({'octa_cheque_id': self.cheque_id.id})
            lines.sudo().write({'payment_id': payment.id})
            self.sudo().write({'payment_id': payment.id})
        self.line_ids.mapped('obligation_id').invalidate_recordset()

    def _acc_alt_post(self):
        self.ensure_one()
        self = self.sudo()      # المحرك يعمل بصلاحيته بعد فحص دور المستخدم في action_confirm (انظر _acc_sync)
        ch = self.cheque_id
        mode = ch._acc_mode()
        lines = self.line_ids.filtered(lambda l: l.state == 'done' and not l.payment_id and not l.move_id)
        if lines and mode != 'register' and not self.payment_id:
            ch._acc_open_period(self.date)
        if self.kind in ('cash', 'transfer'):
            if self.payment_id:
                self._acc_alt_link(self.payment_id, lines)
                return
            if mode == 'register':
                return
            for line in lines:
                al = line.allocation_id
                ob = al.obligation_id
                inv = ob.effective_invoice_id
                ptype = 'inbound' if al.direction == 'receivable' else 'outbound'
                partner = ch._acc_partner(ob)
                if inv and inv.state == 'posted':
                    dest = ch._acc_alloc_ar_account(al)
                else:
                    raise UserError(_('Obligation "%s" has no posted invoice; the substitute settlement cannot be posted.', ob.name))
                pay = ch._acc_create_payment(
                    ptype=ptype, partner=partner, amount=line.amount, date=self.date, journal=self.journal_id,
                    dest_account=dest, memo=_('Substitute settlement %(n)s — cheque %(c)s', n=self.name, c=ch.cheque_number),
                    alloc=al)
                counterpart = pay.move_id.line_ids.filtered(lambda l: l.account_id == dest)
                ch._acc_reconcile(counterpart, ch._acc_invoice_lines(ob))
                with engine():
                    line.sudo().write({'payment_id': pay.id})
                ch._acc_entry('alt_payment', al, move=pay.move_id, payment=pay, amount=line.amount, date=self.date)
        elif self.kind == 'tripartite':
            if mode == 'register':
                return
            for line in lines:
                ra, pa = line.allocation_id, line.counter_allocation_id
                if ra.direction == 'payable':
                    ra, pa = pa, ra
                ar = ch._acc_alloc_ar_account(ra)
                ap = ch._acc_alloc_ar_account(pa)
                if not ar or not ap:
                    raise UserError(_('A three-party settlement needs a posted invoice for the customer and a posted bill for the vendor.'))
                move = ch._acc_create_move([
                    ch._acc_line(ap, ch._acc_partner(pa.obligation_id), debit=line.amount, alloc=pa,
                                 name=_('Direct three-party settlement %s', self.name)),
                    ch._acc_line(ar, ch._acc_partner(ra.obligation_id), credit=line.amount, alloc=ra,
                                 name=_('Direct three-party settlement %s', self.name)),
                ], self.date, _('Direct Three-party Settlement'))
                ch._acc_reconcile(move.line_ids.filtered(lambda l: l.octa_allocation_id == ra),
                                  ch._acc_invoice_lines(ra.obligation_id))
                ch._acc_reconcile(move.line_ids.filtered(lambda l: l.octa_allocation_id == pa),
                                  ch._acc_invoice_lines(pa.obligation_id))
                with engine():
                    line.sudo().write({'move_id': move.id})
                ch._acc_entry('clearing', ra, move=move, amount=line.amount, date=self.date, suffix='alt')

    def _acc_alt_unpost(self):
        self.ensure_one()
        self = self.sudo()
        ch = self.cheque_id
        for line in self.line_ids.filtered(lambda l: l.state == 'done'):
            pay = line.payment_id
            if pay:
                if pay.sudo().octa_cheque_id == ch and self.env['octa.cheque.entry'].sudo().search_count(
                        [('payment_id', '=', pay.id), ('kind', '=', 'alt_payment')]):
                    with engine():
                        pay.sudo().action_cancel()
                else:
                    with engine():
                        pay.sudo().write({'octa_cheque_id': False})
            if line.move_id:
                with engine():
                    line.move_id.sudo().button_cancel()
        entries = self.env['octa.cheque.entry'].sudo().search([
            ('cheque_id', '=', ch.id), ('kind', 'in', ('alt_payment', 'clearing')), ('reversed', '=', False),
            ('allocation_id', 'in', self.line_ids.allocation_id.ids), ('idem_key', 'like', '%alt%')])
        with engine():
            entries.write({'reversed': True})
