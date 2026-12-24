# -*- coding: utf-8 -*-
"""لوحة المتابعة (§16): ثماني بطاقات تشغيلية، ومرشحات الفترة والبنك والعملة، وكل بطاقة تفتح سجلاتها نفسها
وبالعدد ذاته، ولا تُجمع عملتان في رقم واحد، ولا تتجاوز اللوحة صلاحيات الدور ولا حدود الشركة."""
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError
from odoo.tests import tagged

from .common import ChequeCase

KEYS = ['at_company', 'bank_keep', 'presented', 'due_soon', 'rejected', 'endorsed', 'out_open', 'alt_circulating']


@tagged('post_install', '-at_install', 'octa_cheque')
class TestDashboard(ChequeCase):
    """المجموعة المشتركة (`_fixture`) تغطي كل بطاقة بشيك أو اثنين، ولكل شيك مفتاح نصي للمقارنة بالمتوقع:

    safe      وارد قائم بالخزنة، تاريخه ماضٍ          guarantee  شيك ضمان بالخزنة، تاريخه بعد 3 أيام
    soon      وارد قائم بالخزنة، يستحق بعد 3 أيام      keep       وارد مستقبلي محفوظ بالبنك (حفظ فقط)
    presented وارد مقدَّم للتحصيل                       rejected   وارد مرفوض (100,000) سُدّد منه 60,000 نقدًا
    endorsed  وارد مظهَّر لمورد ولم يتأكد                out        صادر مُسلَّم للمورد ويستحق اليوم
    """

    # ── مساعدات ─────────────────────────────────────────────────────
    def data(self, user=None, **filters):
        model = self.Cheque.with_user(user) if user else self.Cheque
        return model.get_dashboard_data(filters)

    @staticmethod
    def card(data, key):
        return next(c for c in data['cards'] if c['key'] == key)

    def counts(self, user=None, **filters):
        return {c['key']: c['count'] for c in self.data(user, **filters)['cards']}

    def iso(self, offset):
        return fields.Date.to_string(self.d(offset))

    def count_in(self, card, currency=None):
        cur = (currency or self.company.currency_id).id
        return sum(r['count'] for r in card['by_currency'] if r['currency_id'] == cur)

    def amount_in(self, card, currency=None):
        cur = (currency or self.company.currency_id).id
        return sum(r['amount'] for r in card['by_currency'] if r['currency_id'] == cur)

    def _other_currency(self):
        cur = self.env.ref('base.EUR') if self.company.currency_id.name != 'EUR' else self.env.ref('base.USD')
        if not cur.active:
            cur.active = True
        return cur

    def _fixture(self):
        self.settings.alert_days = 7
        self.before = self.data()                    # الأرقام قبل المجموعة؛ المقارنة بالفرق لا بالمطلق
        F = {}
        ob = self.mk_ob(amount=100000, desc='قسط بالخزنة')
        F['safe'] = self.mk_open(amount=100000, allocs=[(ob, 100000)], date_offset=-5)
        F['guarantee'] = self.mk_cheque(amount=20000, purpose='guarantee', guarantee_note='ضمان تنفيذ', date_offset=3)
        F['guarantee'].action_approve_receipt()
        ob = self.mk_ob(amount=30000, desc='قسط قريب')
        F['soon'] = self.mk_open(amount=30000, allocs=[(ob, 30000)], date_offset=3)
        ob = self.mk_ob(amount=40000, desc='قسط محفوظ بالبنك')
        F['keep'] = self.mk_open(amount=40000, allocs=[(ob, 40000)], date_offset=20)
        F['keep']._do_bank_keep(bank=self.bank_mine, journal=self.journal, date=self.d(0))
        ob = self.mk_ob(amount=50000, desc='قسط مقدَّم')
        F['presented'] = self.mk_open(amount=50000, allocs=[(ob, 50000)], date_offset=-4)
        self.present(F['presented'])
        self.rej_ob = self.mk_ob(amount=100000, desc='قسط مرفوض')
        F['rejected'] = self.mk_open(amount=100000, allocs=[(self.rej_ob, 100000)], date_offset=-3)
        self.present(F['rejected'])
        self.reject(F['rejected'])
        self.alt(F['rejected'], [(self.alloc_of(F['rejected'], self.rej_ob), 60000)], kind='cash')
        c_ob = self.mk_ob(amount=70000, desc='قسط مظهَّر')
        s_ob = self.mk_ob(partner=self.supplier, direction='payable', amount=70000, desc='مستحق مورد')
        F['endorsed'] = self.mk_open(amount=70000, allocs=[(c_ob, 70000)], date_offset=-2)
        self.endorse(F['endorsed'], self.supplier, [(s_ob, 70000)])
        o_ob = self.mk_ob(partner=self.supplier, direction='payable', amount=50000, desc='مستحق صادر')
        F['out'] = self.deliver_out(self.mk_out(amount=50000, allocs=[(o_ob, 50000)], date_offset=0))
        self.flush()
        return F

    @staticmethod
    def expected(**override):
        """ما تفتحه كل بطاقة من المجموعة بلا مرشحات؛ يمكن استبدال بطاقة بعينها."""
        base = {
            'at_company': {'safe', 'guarantee', 'soon'}, 'bank_keep': {'keep'}, 'presented': {'presented'},
            'due_soon': {'soon', 'out'}, 'rejected': {'rejected'}, 'endorsed': {'endorsed'},
            'out_open': {'out'}, 'alt_circulating': {'rejected'},
        }
        base.update(override)
        return base

    def assert_cards(self, F, expected, **filters):
        """يطابق ما تفتحه كل بطاقة (بالنطاق الذي ترسله اللوحة نفسها) مع المتوقع من شيكات المجموعة،
        ويتأكد أن عدّاد البطاقة يساوي عدد السجلات التي تفتحها. ما لم يُذكر في expected فمتوقعه فارغ."""
        data = self.data(**filters)
        by_id = {rec.id: key for key, rec in F.items()}
        self.assertEqual([c['key'] for c in data['cards']], KEYS)
        for card in data['cards']:
            recs = self.Cheque.search(card['domain'])
            got = {by_id[i] for i in recs.ids if i in by_id}
            self.assertEqual(got, set(expected.get(card['key'], ())), 'بطاقة %s بالمرشحات %s' % (card['key'], filters))
            self.assertEqual(card['count'], len(recs), 'عدّاد %s لا يطابق السجلات التي تفتحها' % card['key'])

    # ── البطاقات ────────────────────────────────────────────────────
    def test_01_eight_cards_in_a_fixed_order_with_a_tone_and_a_hint(self):
        data = self.data()
        self.assertEqual([c['key'] for c in data['cards']], KEYS)
        tones = {c['key']: c['tone'] for c in data['cards']}
        for c in data['cards']:
            self.assertIn(c['tone'], ('green', 'amber', 'red'), c['key'])
            self.assertTrue(c['label'] and c['hint'], c['key'])
        # الأحمر للرفض والخطر فقط، وليست كل البطاقات خضراء
        self.assertEqual((tones['rejected'], tones['alt_circulating']), ('red', 'red'))
        self.assertGreater(len(set(tones.values())), 1)
        self.assertEqual(data['company_currency'], self.company.currency_id.id)
        self.assertIsInstance(data['accounting_pending'], int)
        self.assertTrue(data['banks'])

    def test_01b_cards_are_grouped_in_two_sections_each_with_an_icon(self):
        """التصميم: قسم «أين الأوراق الآن» وقسم «تحتاج متابعة»، لكل بطاقة أيقونة؛ لا شيء من الثماني في «أخرى».
        التقسيم للعرض فقط: ترتيب البطاقات في البيانات لم يتغيّر (اختبار 01)."""
        sections = {}
        for card in self.data()['cards']:
            self.assertTrue(card['icon'].startswith('fa-'), card['key'])
            sections.setdefault(card['section'], set()).add(card['key'])
        self.assertEqual(sections, {
            'where': {'at_company', 'bank_keep', 'presented', 'endorsed'},
            'attention': {'due_soon', 'rejected', 'alt_circulating', 'out_open'},
        })

    def test_01c_a_card_added_by_another_module_lands_in_other_with_a_neutral_icon(self):
        original = type(self.Cheque)._dashboard_cards

        def with_extra(model):
            return original(model) + [('x_extra', 'بطاقة إضافية', [('id', '=', 0)], 'green', 'من مديول آخر')]

        with patch.object(type(self.Cheque), '_dashboard_cards', with_extra):
            data = self.data()
        card = self.card(data, 'x_extra')
        self.assertEqual((card['section'], card['icon'], card['count']), ('other', 'fa-circle-o', 0))
        # بطاقات المديول نفسها لم تتحرك من مكانها
        self.assertEqual([c['key'] for c in data['cards']][:len(KEYS)], KEYS)

    def test_02_each_card_opens_exactly_its_own_records(self):
        F = self._fixture()
        self.assert_cards(F, self.expected())

    def test_03_counts_and_amounts_are_the_facts_of_the_fixture(self):
        F = self._fixture()
        after = self.data()
        expected = {    # (عدد، مبلغ بعملة الشركة)
            'at_company': (3, 100000 + 20000 + 30000),
            'bank_keep': (1, 40000),
            'presented': (1, 50000),
            'due_soon': (2, 30000 + 50000),
            'rejected': (1, 40000),            # المتبقي غير المسدد بديلًا، وليس قيمة الورقة 100,000
            'endorsed': (1, 70000),
            'out_open': (1, 50000),
            'alt_circulating': (1, 100000),
        }
        self.assertEqual(set(expected), set(KEYS))
        for key, (n, amount) in expected.items():
            b, a = self.card(self.before, key), self.card(after, key)
            self.assertEqual(a['count'] - b['count'], n, key)
            self.assertAlmostEqual(self.amount_in(a) - self.amount_in(b), amount, msg=key)
        self.assertTrue(F)

    # ── المرشحات ────────────────────────────────────────────────────
    def test_04_period_filter_works_on_the_effective_due_date(self):
        F = self._fixture()
        # فترة مستقبلية: لا ماضٍ ولا الصادر المستحق اليوم
        self.assert_cards(F, {'at_company': {'guarantee', 'soon'}, 'bank_keep': {'keep'}, 'due_soon': {'soon'}},
                          date_from=self.iso(1), date_to=self.iso(30))
        # فترة ماضية: ما استحق قبل اليوم فقط
        self.assert_cards(F, {'at_company': {'safe'}, 'presented': {'presented'}, 'rejected': {'rejected'},
                              'endorsed': {'endorsed'}, 'alt_circulating': {'rejected'}},
                          date_from=self.iso(-30), date_to=self.iso(-1))
        # يوم واحد: الصادر المستحق اليوم وحده، والحدّان شاملان
        self.assert_cards(F, {'due_soon': {'out'}, 'out_open': {'out'}},
                          date_from=self.iso(0), date_to=self.iso(0))
        # حدّ واحد يكفي
        self.assert_cards(F, {'bank_keep': {'keep'}}, date_from=self.iso(10))
        self.assert_cards(F, {'at_company': {'safe'}, 'presented': {'presented'}}, date_to=self.iso(-4))

    def test_05_bank_filter_covers_the_banks_of_incoming_and_the_book_bank_of_outgoing(self):
        F = self._fixture()
        # بنك الشركة: ما حازه أو حصّله للشركة (الوارد) ودفتر شيكاتها (الصادر)
        self.assert_cards(F, {'bank_keep': {'keep'}, 'presented': {'presented'}, 'due_soon': {'out'},
                              'rejected': {'rejected'}, 'out_open': {'out'}, 'alt_circulating': {'rejected'}},
                          bank_id=self.bank_mine.id)
        # البنك المسحوب عليه: الوارد المسحوب عليه فقط، فلا يخص الصادر
        self.assert_cards(F, self.expected(due_soon={'soon'}, out_open=set()), bank_id=self.bank_a.id)
        # بنك لا علاقة له بأي شيك، سواء وصلت القيمة رقمًا أو نصًا من قائمة الاختيار
        self.assert_cards(F, {}, bank_id=self.bank_b.id)
        self.assert_cards(F, {}, bank_id=str(self.bank_b.id))

    def test_06_filters_combine(self):
        F = self._fixture()
        self.assert_cards(F, {'bank_keep': {'keep'}}, bank_id=self.bank_mine.id, date_from=self.iso(10))
        self.assert_cards(F, {'presented': {'presented'}, 'rejected': {'rejected'}, 'alt_circulating': {'rejected'}},
                          bank_id=self.bank_mine.id, date_to=self.iso(-1))
        self.assert_cards(F, {}, bank_id=self.bank_b.id, date_from=self.iso(-30), date_to=self.iso(30))

    def test_07_currencies_are_never_added_together(self):
        F = self._fixture()
        cur = self._other_currency()
        company_cur = self.company.currency_id
        F['fx'] = self.mk_open(amount=5000, currency_id=cur.id, date_offset=-1)
        after = self.data()
        card, before = self.card(after, 'at_company'), self.card(self.before, 'at_company')
        self.assertEqual(self.count_in(card, cur) - self.count_in(before, cur), 1)
        self.assertAlmostEqual(self.amount_in(card, cur) - self.amount_in(before, cur), 5000)
        # عملة الشركة كما كانت: لم يُضَف إليها اليورو
        self.assertAlmostEqual(self.amount_in(card) - self.amount_in(before), 150000)
        self.assertEqual(card['count'], sum(r['count'] for r in card['by_currency']))
        self.assertGreaterEqual(len({r['currency_id'] for r in card['by_currency']}), 2)
        self.assertLessEqual({cur.id, company_cur.id}, {c['id'] for c in after['currencies']})
        # مرشح العملة: ورقة اليورو وحدها، ثم عملة الشركة بدونها
        self.assert_cards(F, {'at_company': {'fx'}}, currency_id=cur.id)
        self.assert_cards(F, self.expected(), currency_id=company_cur.id)
        self.assert_cards(F, {'at_company': {'fx'}}, currency_id=str(cur.id))

    def test_08_empty_filters_from_the_screen_mean_no_filter(self):
        self._fixture()
        everything = self.counts()
        self.assertEqual(self.counts(date_from='', date_to='', bank_id='', currency_id=''), everything)
        self.assertEqual(self.counts(unknown_filter='x'), everything)

    # ── معنى البطاقات عبر دورة الحياة ──────────────────────────────────
    def test_09_rejected_clears_when_settled_but_the_paper_stays_traced_until_it_is_recovered(self):
        F = self._fixture()
        rej = F['rejected']
        self.assertEqual(rej.economic_remaining, 40000)
        self.alt(rej, [(self.alloc_of(rej, self.rej_ob), 40000)], kind='transfer')
        self.assertEqual((rej.state, rej.economic_remaining), ('rejected', 0), 'السداد البديل لا يمحو الرفض')
        # لم يعد «مرفوضًا غير مسوى»، لكن أصل الورقة لدى البنك فيبقى «مسدد بديلًا وأصله متداول»
        self.assert_cards(F, self.expected(rejected=set()))
        # باسترداد الأصل من البنك يغلق التتبع
        self.back_from_bank(rej)
        self.assert_cards(F, self.expected(rejected=set(), alt_circulating=set()))
        self.assertEqual(rej.state, 'rejected')

    def test_10_a_cheque_moves_between_cards_as_it_is_kept_presented_and_rejected(self):
        F = self._fixture()
        ob = self.mk_ob(amount=25000, desc='قسط ينتقل')
        mv = F['moving'] = self.mk_open(amount=25000, allocs=[(ob, 25000)], date_offset=-1)
        self.assert_cards(F, self.expected(at_company={'safe', 'guarantee', 'soon', 'moving'}))
        mv._do_bank_keep(bank=self.bank_mine, journal=self.journal, date=self.d(0))
        self.flush()
        self.assert_cards(F, self.expected(bank_keep={'keep', 'moving'}))          # حفظ بالبنك ≠ تقديم
        mv._do_present(bank=self.bank_mine, journal=self.journal, date=self.d(0))
        self.flush()
        self.assert_cards(F, self.expected(presented={'presented', 'moving'}))
        self.reject(mv)
        self.assertEqual((mv.state, mv.economic_remaining), ('rejected', 25000))
        self.assert_cards(F, self.expected(rejected={'rejected', 'moving'}))

    # ── القائمة القادمة ───────────────────────────────────────────────
    def test_11_upcoming_list_is_ordered_by_due_date_and_follows_the_filters(self):
        F = self._fixture()
        key_of = {rec.id: key for key, rec in F.items()}

        def upcoming(**filters):
            rows = self.data(**filters)['upcoming']
            dates = [r['due_date_eff'] for r in rows]
            self.assertEqual(dates, sorted(dates), 'مرتبة بتاريخ الاستحقاق')
            return [key_of[r['id']] for r in rows if r['id'] in key_of]

        # الضمان والماضي والمرفوض والمظهَّر ليست «قادمة»
        self.assertEqual(upcoming(), ['out', 'soon', 'keep'])
        self.assertEqual(upcoming(bank_id=self.bank_mine.id), ['out', 'keep'])
        self.assertEqual(upcoming(date_to=self.iso(5)), ['out', 'soon'])
        self.assertEqual(upcoming(currency_id=self._other_currency().id), [])
        first = [r for r in self.data()['upcoming'] if r['id'] == F['out'].id][0]
        self.assertEqual(first['due_date_eff'], self.iso(0))
        self.assertEqual(first['partner'], self.supplier.display_name)
        self.assertEqual(first['direction'], 'out')

    # ── الصلاحيات والشركات ─────────────────────────────────────────────
    def test_12_every_cheque_role_sees_the_same_numbers_and_a_plain_user_none(self):
        self._fixture()
        mine = self.counts()
        for role, user in self.users.items():
            self.assertEqual(self.counts(user=user), mine, role)
        plain = self._mk_user('chq_plain_dash')
        with self.assertRaises(AccessError):
            self.Cheque.with_user(plain).get_dashboard_data({})

    def test_13_a_user_of_another_company_sees_nothing_of_ours(self):
        self._fixture()
        co2 = self.setup_other_company(name='شركة اللوحة الثانية')['company']
        user2 = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'مستخدم لوحة الشركة الثانية', 'login': 'chq_dash_company2', 'password': 'chq_dash_company2_pw!x9',
            'group_ids': [Command.set([self.env.ref('base.group_user').id,
                                       self.env.ref('octa_cheque_management.group_cheque_manager').id])],
            'company_id': co2.id, 'company_ids': [Command.set(co2.ids)],
        })
        self.assertEqual(self.counts(user=user2), {k: 0 for k in KEYS})
        self.assertFalse(self.data(user=user2)['upcoming'])
        # ولا يستطيع أن يطلب شركتنا بالسياق
        with self.assertRaises(AccessError):
            self.Cheque.with_user(user2).with_context(allowed_company_ids=[self.company.id]).get_dashboard_data({})
