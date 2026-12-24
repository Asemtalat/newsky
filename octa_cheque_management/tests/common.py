# -*- coding: utf-8 -*-
import contextlib
from datetime import timedelta

from odoo import Command, fields, models
from odoo.exceptions import UserError
from odoo.addons.account.tests.common import AccountTestInvoicingCommon

GROUPS = {
    'reader': 'octa_cheque_management.group_cheque_reader',
    'custodian': 'octa_cheque_management.group_cheque_custodian',
    'accountant': 'octa_cheque_management.group_cheque_accountant',
    'approver': 'octa_cheque_management.group_cheque_approver',
    'manager': 'octa_cheque_management.group_cheque_manager',
}


class ChequeCase(AccountTestInvoicingCommon):
    """قاعدة اختبارات الشيكات: شركة بدليل حسابات عام، مواقع وبنوك ومستخدمون بأدوار منفصلة."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._use_arabic()
        # مستخدم الاختبار (غير superuser) يأخذ دور مدير الشيكات ليمر على فحوص الصلاحيات الحقيقية
        cls.env.user.group_ids += cls.env.ref('octa_cheque_management.group_cheque_manager')
        env = cls.env
        cls.company = env.company
        cls.Cheque = env['octa.cheque']
        cls.Ob = env['octa.cheque.obligation']
        cls.today = fields.Date.context_today(cls.Cheque)
        cls.settings = env['octa.cheque.settings'].for_company(cls.company)
        cls.loc = env['octa.cheque.location'].create({'name': 'خزنة 1'})
        cls.loc2 = env['octa.cheque.location'].create({'name': 'خزنة 2'})
        cls.settings.default_location_id = cls.loc
        cls.bank_a = env['res.bank'].create({'name': 'بنك أ'})
        cls.bank_b = env['res.bank'].create({'name': 'بنك ب'})
        cls.bank_mine = env['res.bank'].create({'name': 'بنك الشركة'})
        cls.journal = cls.company_data['default_journal_bank']
        cls.cust = cls.partner_a
        cls.cust2 = cls.partner_b
        cls.supplier = env['res.partner'].create({'name': 'مورد اختبار', 'company_id': False})
        cls.supplier2 = env['res.partner'].create({'name': 'مورد ثانٍ', 'company_id': False})
        cls.users = {}
        for key, xid in GROUPS.items():
            cls.users[key] = cls._mk_user('chq_' + key, xid)
        cls._n = 0

    @classmethod
    def _use_arabic(cls):
        """The messages are checked in Arabic: this also proves that the Arabic translation is complete."""
        lang = cls.env['res.lang'].with_context(active_test=False).search([('code', '=', 'ar_001')])
        if not lang.active:
            cls.env['res.lang']._activate_and_install_lang('ar_001')
        cls.env = cls.env(context=dict(cls.env.context, lang='ar_001'))
        for name, value in list(vars(cls).items()):
            if isinstance(value, models.BaseModel):
                setattr(cls, name, value.with_env(cls.env))
        cls.company_data = {
            key: value.with_env(cls.env) if isinstance(value, models.BaseModel) else value
            for key, value in cls.company_data.items()}

    @classmethod
    def _mk_user(cls, login, *xmlids):
        groups = [cls.env.ref('base.group_user').id] + [cls.env.ref(x).id for x in xmlids]
        return cls.env['res.users'].with_context(no_reset_password=True).create({
            'name': login, 'login': login, 'password': login + '_pw!x9',
            'group_ids': [Command.set(groups)],
            'company_id': cls.company.id, 'company_ids': [Command.set(cls.company.ids)],
        })

    # ── مساعدات ──────────────────────────────────────────────────────
    @contextlib.contextmanager
    def fails(self, exc=UserError, regex=None):
        """مثل assertRaisesRegex لكن مع savepoint يتراجع عن أي كتابة جزئية (assertRaises الأصلي فقط يفعل ذلك)."""
        with self.assertRaises(exc) as cm:
            yield cm
        if regex:
            self.assertRegex(str(cm.exception), regex)

    def flush(self):
        """يحاكي حدود الطلبات: يكتب التغييرات المؤجلة قبل الخطوة التالية."""
        self.env.flush_all()

    def d(self, offset=0):
        return self.today + timedelta(days=offset)

    def mk_ob(self, partner=None, amount=100000.0, days=30, direction='receivable', desc='قسط', **kw):
        vals = {'partner_id': (partner or (self.cust if direction == 'receivable' else self.supplier)).id,
                'direction': direction, 'amount_manual': amount, 'manual_due_date': self.d(days),
                'description': desc}
        vals.update(kw)
        return self.Ob.create(vals)

    def mk_cheque(self, number=None, amount=100000.0, partner=None, allocs=None, bank=None, account=None,
                  date_offset=-5, **kw):
        """bank / account: None = قيمة افتراضية، False = بدون (لاختبار البيانات الناقصة)."""
        self._n += 1
        bank = self.bank_a if bank is None else bank
        if account is None:
            account = '9%07d' % self._n
        vals = {
            'direction': 'in', 'partner_id': (partner or self.cust).id, 'amount': amount,
            'cheque_number': number or '%06d' % (1000 + self._n), 'cheque_date': self.d(date_offset),
            'drawee_bank_id': bank.id if bank else False, 'drawer_account_no': account or False,
            'location_id': self.loc.id,
        }
        if allocs:
            vals['allocation_ids'] = [Command.create({'obligation_id': ob.id, 'amount': amt}) for ob, amt in allocs]
        vals.update(kw)
        return self.Cheque.create(vals)

    def mk_open(self, **kw):
        ch = self.mk_cheque(**kw)
        ch.action_approve_receipt()
        self.flush()
        return ch

    def present(self, ch, offset=0, **kw):
        ch._do_present(bank=self.bank_mine, journal=self.journal, date=self.d(offset), **kw)
        self.flush()

    def reject(self, ch, offset=0, text='رصيد غير كافٍ', **kw):
        ch._do_reject(date=self.d(offset), reason_text=text, **kw)
        self.flush()

    def back_from_bank(self, ch):
        ch._do_withdraw_confirm(location=self.loc)
        self.flush()

    def collect(self, ch, offset=0, **kw):
        ch._do_collect(date=self.d(offset), **kw)
        self.flush()

    def alt(self, cheque, parts, kind='cash', **kw):
        """سداد بديل مُقَرّ: parts = [(allocation, amount)]."""
        vals = {'cheque_id': cheque.id, 'kind': kind, 'date': self.d(0),
                'line_ids': [Command.create({'allocation_id': a.id, 'amount': amt}) for a, amt in parts]}
        if kind in ('cash', 'transfer') and not kw.get('payment_id') and not kw.get('journal_id'):
            vals['payment_pending'] = True
        vals.update(kw)
        s = self.env['octa.cheque.alt.settlement'].create(vals)
        s.action_confirm()
        self.flush()
        return s

    # ── الصادر والدفاتر ─────────────────────────────────────────────
    def mk_book(self, frm='000100', to='000109', activate=True, journal=None, bank=None):
        book = self.env['octa.cheque.book'].create({
            'journal_id': (journal or self.journal).id, 'bank_id': (bank or self.bank_mine).id,
            'number_from': frm, 'number_to': to,
        })
        if activate:
            book.action_activate()
        return book

    def mk_out(self, partner=None, amount=50000.0, allocs=None, date_offset=0, book=None, **kw):
        if book is None:
            if not getattr(self, '_book', None):
                self._book = self.mk_book()
            book = self._book
        vals = {
            'direction': 'out', 'partner_id': (partner or self.supplier).id, 'amount': amount,
            'cheque_date': self.d(date_offset), 'journal_id': self.journal.id,
        }
        if book:
            vals['book_id'] = book.id
        if allocs:
            vals['allocation_ids'] = [Command.create({'obligation_id': ob.id, 'amount': amt}) for ob, amt in allocs]
        vals.update(kw)
        return self.Cheque.create(vals)

    def deliver_out(self, ch, offset=0):
        """يمر بدورة الإصدار كاملة حتى التسليم."""
        ch.action_approve_issue()
        ch._do_write_out()
        ch._do_sign_out(signatory='المفوض')
        ch._do_deliver_out(date=self.d(offset), receiver='مندوب المورد')
        self.flush()
        return ch

    def endorse(self, cheque, supplier, lines, user=None, **kw):
        vals = {'cheque_id': cheque.id, 'supplier_id': supplier.id, 'date': self.d(0),
                'line_ids': [Command.create({'obligation_id': ob.id, 'amount': amt}) for ob, amt in lines]}
        vals.update(kw)
        model = self.env['octa.cheque.endorsement']
        if user:
            model = model.with_user(user)
        e = model.create(vals)
        e.action_deliver()
        self.flush()
        return e

    def mk_repl(self, olds, news, partner=None, direction='in', reason='العميل طلب استبدال الشيك', **kw):
        """news = [{'amount':..,'allocs':[(ob, amt)], 'number':.., 'date_offset':..} | {'cheque': موجود, 'allocs': ..}]"""
        lines = []
        for n in news:
            if n.get('cheque'):
                vals = {'cheque_id': n['cheque'].id}
            else:
                self._n += 1
                vals = {'cheque_number': n.get('number') or '%06d' % (7000 + self._n),
                        'cheque_date': self.d(n.get('date_offset', 10)), 'amount': n['amount'],
                        'drawee_bank_id': self.bank_a.id, 'drawer_account_no': '8%07d' % self._n}
                if direction == 'out':
                    vals['journal_id'] = self.journal.id
            vals['alloc_ids'] = [Command.create({'obligation_id': ob.id, 'amount': amt})
                                 for ob, amt in n.get('allocs', [])]
            lines.append(Command.create(vals))
        rep = self.env['octa.cheque.replacement'].create({
            'direction': direction, 'partner_id': (partner or (self.cust if direction == 'in' else self.supplier)).id,
            'old_cheque_ids': [Command.set(olds.ids)], 'reason': reason, 'new_line_ids': lines,
            'date': self.d(0), **kw})
        return rep

    # ── المحاسبة ────────────────────────────────────────────────────
    @classmethod
    def _mk_account(cls, name, code, account_type='asset_current', reconcile=True):
        return cls.env['account.account'].create({
            'name': name, 'code': code, 'account_type': account_type, 'reconcile': reconcile})

    def setup_accounting(self, mode, under_collection=True, **extra):
        """يكمل إعدادات الشركة للسياسة المطلوبة ثم يفعّل الترحيل."""
        if not hasattr(self, '_acc_nr'):
            self._acc_nr = self._mk_account('أوراق قبض', '110901')
            self._acc_uc = self._mk_account('شيكات تحت التحصيل', '110902')
            self._acc_np = self._mk_account('أوراق دفع', '210901', 'liability_current')
        vals = {
            'accounting_mode': mode, 'journal_id': self.company_data['default_journal_misc'].id,
            'notes_receivable_account_id': self._acc_nr.id if mode == 'notes' else False,
            'notes_payable_account_id': self._acc_np.id if mode == 'notes' else False,
            'under_collection_account_id': self._acc_uc.id if (mode == 'notes' and under_collection) else False,
        }
        vals.update(extra)
        self.settings.write(vals)
        self.settings.posting_enabled = True
        self.assertEqual(self.settings.effective_mode, mode, self.settings.config_status)

    def mk_invoice(self, partner=None, amount=100000.0, kind='out', post=True, date_offset=-30):
        move_type = 'out_invoice' if kind == 'out' else 'in_invoice'
        partner = partner or (self.cust if kind == 'out' else self.supplier)
        inv = self.env['account.move'].create({
            'move_type': move_type, 'partner_id': partner.id, 'invoice_date': self.d(date_offset),
            'date': self.d(date_offset),
            'invoice_line_ids': [Command.create({
                'name': 'بند', 'quantity': 1, 'price_unit': amount, 'tax_ids': [Command.clear()],
                'account_id': self.company_data['default_account_revenue' if kind == 'out'
                                                else 'default_account_expense'].id})],
        })
        if post:
            inv.action_post()
        return inv

    def mk_ob_inv(self, kind='out', amount=100000.0, partner=None, post=True, days=30, **kw):
        """التزام مربوط بفاتورة (عميل أو مورد)."""
        inv = self.mk_invoice(partner=partner, amount=amount, kind=kind, post=post)
        ob = self.Ob.create({
            'partner_id': inv.partner_id.id, 'direction': 'receivable' if kind == 'out' else 'payable',
            'source_kind': 'invoice', 'invoice_id': inv.id, 'manual_due_date': self.d(days),
            'amount_manual': amount, 'description': 'فاتورة', **kw})
        return ob, inv

    def assert_balanced(self, moves):
        for m in moves:
            self.assertEqual(m.state, 'posted', m.name)
            self.assertEqual(round(sum(m.line_ids.mapped('debit')) - sum(m.line_ids.mapped('credit')), 4), 0,
                             'قيد غير متزن %s' % m.name)
            self.assertEqual(m.company_id, self.company)
            self.assertEqual(m.currency_id, self.company.currency_id)

    def live_entries(self, ch, kind=None):
        return ch.entry_ids.filtered(lambda e: not e.reversed and (not kind or e.kind == kind))

    def alloc_of(self, cheque, ob):
        return cheque.allocation_ids.filtered(lambda a: a.obligation_id == ob and a.state == 'active')[:1]

    def events(self, ch):
        return [e.event_type for e in ch.event_ids.sorted('id')]
