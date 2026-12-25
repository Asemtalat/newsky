import json
from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import Form, HttpCase, new_test_user, tagged

from odoo.addons.customers_care.tests import test_contract_cycle


@tagged('post_install', '-at_install')
class TestBrokerPortal(test_contract_cycle.TestContractCycle):
    """A broker sees the units opened to him and his own clients. Nothing else, whatever he asks for."""
    allow_inherited_tests_method = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['broker.opening'].search([]).active = False
        cls.Portal = cls.env['broker.portal']
        cls.broker, cls.rival = cls.env['res.partner'].create([
            {'name': 'Broker One', 'broker': True, 'phone': '01211111111'},
            {'name': 'Broker Two', 'broker': True, 'phone': '01222222222'}])
        cls.broker_user = new_test_user(cls.env, 'broker_one', groups='base.group_portal', partner_id=cls.broker.id)
        cls.broker.name = 'Broker One'
        cls.hidden_building = cls.env['project.building'].create({'code': 'SECRETB', 'project_id': cls.project.id})
        cls.neighbour = cls._create_unit('NEIGHBOUR')
        cls.far = cls.env['product.template'].create({
            'name': 'x', 'type': 'service', 'is_residential': True, 're_project_id': cls.project.id,
            'building_code': cls.hidden_building.id, 'unit_code': 'FARAWAY', 'state': 'sale', 'total_Area': 50, 'meter_price': 777})
        cls.unit.payment_plan_id = cls.plan
        cls.opening = cls.env['broker.opening'].create({
            'name': 'Open', 'project_id': cls.project.id, 'scope': 'unit', 'unit_ids': cls.unit.ids, 'broker_ids': cls.broker.ids})

    def _units(self, broker=None):
        scene = self.Portal._get_data(self.broker if broker is None else broker)['scene']
        return [u for z in scene['zones'] for b in z['buildings'] for f in b['floors'] for u in f['units']] if scene else []

    def _client(self, broker=None, phone='01055555555', **values):
        broker = broker or self.broker
        return self.Portal._register_client(broker, broker, {'name': 'Client X', 'phone': phone, **values})

    # ── what is seen ─────────────────────────────────────────────────
    def test_only_open_units(self):
        units = self._units()
        self.assertEqual([u['id'] for u in units if not u.get('closed')], self.unit.ids)
        closed = [u for u in units if u.get('closed')]
        self.assertEqual(len(closed), 1, "the neighbour is a block without a name")
        text = json.dumps(self.Portal._get_data(self.broker))
        for secret in ('NEIGHBOUR', 'FARAWAY', 'SECRETB', 'Broker Two', 'Customer A'):
            self.assertNotIn(secret, text)
        self.assertFalse(self._units(self.rival))

    def test_preview_without_a_broker(self):
        """Offers without a broker belong to the company, not to "no broker"."""
        self.opening.broker_ids = False
        self._reserve(self._create_offer(unit=self.neighbour))
        self.env['product.request'].create({'product_id': self.far.id, 'hold_reason': 'x'})
        data = self.Portal._get_data(self.env['res.partner'])
        self.assertEqual((data['clients'], data['requests'], data['deals']), ([], [], []))
        self.assertEqual([u['id'] for u in self._units(self.env['res.partner']) if not u.get('closed')], self.unit.ids)

    def test_opening_follows_dates_and_state(self):
        today = fields.Date.context_today(self.env.user)
        self.opening.write({'date_from': today - timedelta(days=5), 'date_to': today - timedelta(days=1)})
        self.assertFalse(self._units())
        self.opening.date_to = False
        self.assertTrue(self._units())
        self.unit.sudo().state = 'blocked'
        self.assertFalse(self._units())

    def test_closed_unit_by_its_id(self):
        for unit in (self.neighbour, self.far):
            with self.assertRaises(UserError):
                self.Portal._get_unit(self.broker, unit.id)
        lead = self._client()
        with self.assertRaises(UserError):
            self.Portal._request_hold(self.broker, self.far.id, lead.id)

    def test_quote_is_the_offer(self):
        """The broker announces the figures of the real offer."""
        for discount in ({'discount_type': 'percentage', 'discount_percentage': 0},
                         {'discount_type': 'percentage', 'discount_percentage': 5}, {'discount_type': 'amount', 'discount_amount': 30000}):
            with self.subTest(**discount):
                self.plan.write(discount)
                quote = self.Portal._get_unit(self.broker, self.unit.id)['plans'][0]
                order = self._create_offer()
                self.assertAlmostEqual(quote['total'], order.amount_total, 2)
                self.assertEqual([row['each'] for row in quote['rows']], [round(line.price_unit, 2) for line in order.order_line])
                order.unlink()

    # ── clients ──────────────────────────────────────────────────────
    def test_client_is_protected(self):
        lead = self._client()
        self.assertEqual((lead.broker_id, lead.source, lead.user_id), (self.broker, 'indirect', self.opening.user_id))
        for phone in ('01055555555', '+20 105 555 5555', '00201055555555'):
            with self.assertRaises(UserError) as taken:
                self._client(self.rival, phone)
            self.assertNotIn(self.broker.name, str(taken.exception))
        with self.assertRaises(UserError):
            self._client()  # twice by the same broker
        lead.sudo().broker_protected_until = fields.Date.context_today(lead) - timedelta(days=1)
        moved = self._client(self.rival)
        self.assertEqual((moved, moved.broker_id), (lead, self.rival), "one lead for each number")
        self.assertFalse(self.Portal._get_data(self.broker)['clients'])

    def test_client_with_a_waiting_request_does_not_move(self):
        lead = self._client()
        self.Portal._request_hold(self.broker, self.unit.id, lead.id)
        lead.sudo().broker_protected_until = fields.Date.context_today(lead) - timedelta(days=1)
        with self.assertRaises(UserError):
            self._client(self.rival)
        self.assertEqual(self._client(), lead, "his own broker may renew")

    def test_client_of_the_company(self):
        self.env['crm.lead'].create({'name': 'Direct', 'phone': '01066666666'})
        with self.assertRaises(UserError):
            self._client(phone='01066666666')
        with self.assertRaises(UserError) as taken:
            self._client(phone=self.customer.phone)
        self.assertNotIn(self.customer.phone, str(taken.exception), "the same answer for every client on file")
        for wrong in ({'phone': '12'}, {'name': 'a'}):
            with self.assertRaises(UserError):
                self._client(**wrong)

    def test_clients_of_another_broker(self):
        self._client(phone='01077777777')
        self.assertFalse(self.Portal._get_data(self.rival)['clients'])
        self.assertEqual(len(self.Portal._get_data(self.broker)['clients']), 1)

    # ── holds ────────────────────────────────────────────────────────
    def test_hold(self):
        lead = self._client()
        request = self.Portal._request_hold(self.broker, self.unit.id, lead.id)
        self.assertEqual(self.unit.state, 'sale', "a request alone takes nothing")
        self.assertIn(self.opening.user_id, request.activity_ids.user_id)
        self.assertEqual(self._units()[0]['state'], 1)
        with self.assertRaises(UserError):
            self.Portal._request_hold(self.broker, self.unit.id, lead.id)
        request.action_approve_request()
        self.assertEqual((self.unit.state, self.unit.customer_id), ('hold', lead.partner_id))
        self.assertEqual(lead.partner_id.name, 'Client X')
        self.assertEqual(next(u for u in self._units() if not u.get('closed'))['state'], 2)
        self.assertEqual(self.Portal._get_data(self.broker)['requests'][0]['state'], 'held')
        # the other broker does not see it even when the unit is open to everybody
        self.opening.broker_ids = False
        self.assertFalse(self._units(self.rival))
        self.unit.sudo().hold_date = fields.Date.context_today(self.unit) - timedelta(days=3)
        self.env['product.request']._release_expired_holds()
        self.assertEqual(self.unit.state, 'sale')
        self.assertEqual(self.Portal._get_data(self.broker)['requests'][0]['state'], 'ended')

    def test_hold_needs_own_client(self):
        self.opening.broker_ids = False
        lead = self._client(self.rival)
        with self.assertRaises(AccessError):
            self.Portal._request_hold(self.broker, self.unit.id, lead.id)
        request = self.Portal._request_hold(self.rival, self.unit.id, lead.id)
        with self.assertRaises(UserError):
            self.Portal._cancel_request(self.broker, request.id)
        self.Portal._cancel_request(self.rival, request.id)
        self.assertEqual(request._broker_state(), 'refused')

    def test_first_approved_wins(self):
        self.opening.broker_ids = False
        first = self.Portal._request_hold(self.broker, self.unit.id, self._client().id)
        second = self.Portal._request_hold(self.rival, self.unit.id, self._client(self.rival, '01088888888').id)
        second.action_approve_request()
        self.assertEqual((first._broker_state(), second._broker_state()), ('refused', 'held'))

    # ── rights ───────────────────────────────────────────────────────
    def test_no_direct_access(self):
        """The portal user reaches nothing by the general API."""
        self._client()
        for model in ('product.template', 'crm.lead', 'product.request', 'broker.opening', 'sale.order'):
            with self.subTest(model):
                Model = self.env[model].with_user(self.broker_user)
                try:
                    self.assertFalse(Model.search([]))
                except AccessError:
                    pass
        self.assertEqual(self.broker_user._broker(), self.broker)
        self.broker.broker = False
        self.assertFalse(self.broker_user._broker())

    def test_views(self):
        for view, record in (('broker_opening_form', self.opening), ('partner_form_broker_portal', self.broker)):
            Form(record, view=None if view.startswith('partner') else f'newsky_broker_portal.{view}')


@tagged('post_install', '-at_install')
class TestBrokerPages(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.project = cls.env['real.estate.project'].create({'name': 'Web project', 'code': 'WEB'})
        cls.unit = cls.env['product.template'].create({
            'name': 'WEB-1', 'unit_code': 'WEB-1', 'is_residential': True, 're_project_id': cls.project.id, 'state': 'sale'})
        cls.broker = cls.env['res.partner'].create({'name': 'Web broker', 'broker': True})
        cls.env['broker.opening'].search([]).active = False
        cls.env['broker.opening'].create({'name': 'Web', 'project_id': cls.project.id, 'broker_ids': cls.broker.ids})
        new_test_user(cls.env, 'web_broker', groups='base.group_portal', partner_id=cls.broker.id)
        cls.broker.name = 'Web broker'  # the helper renames the contact
        new_test_user(cls.env, 'web_customer', groups='base.group_portal')
        new_test_user(cls.env, 'web_sales', groups='real_estate_security.group_user')
        new_test_user(cls.env, 'web_manager', groups='real_estate_security.group_manager')
        new_test_user(cls.env, 'web_team', groups='base.group_user,real_estate_security.group_sales_team_manager_menu')

    def _rpc(self, route, **params):
        return self.url_open(route, data=json.dumps({'params': params}), headers={'Content-Type': 'application/json'}).json()

    def test_broker(self):
        self.authenticate('web_broker', 'web_broker')
        page = self.url_open('/broker')
        self.assertIn('newskyBroker', page.text)
        self.assertEqual(page.headers['Cache-Control'], 'no-store')
        data = self._rpc('/broker/data')['result']
        self.assertEqual(data['broker'], 'Web broker')
        self.assertIn('/broker', self.url_open('/my').text)
        # asking for a preview does not turn a broker into someone else
        other = self.env['res.partner'].create({'name': 'Other broker', 'broker': True})
        self.assertEqual(self._rpc('/broker/data', preview=other.id)['result']['broker'], 'Web broker')

    def test_others(self):
        for login, end in (('web_customer', '/my'), ('web_sales', '/odoo')):
            self.authenticate(login, login)
            page = self.url_open('/broker', allow_redirects=False)
            self.assertTrue(page.headers['Location'].endswith(end), login)
            self.assertIn('error', self._rpc('/broker/data'))
            self.assertIn('error', self._rpc('/broker/data', preview=self.broker.id))
        self.authenticate(None, None)
        self.assertIn('/web/login', self.url_open('/broker', allow_redirects=False).headers['Location'])

    def test_preview_changes_nothing(self):
        self.authenticate('web_team', 'web_team')
        self.assertIn('newskyBroker', self.url_open('/broker?preview=0').text, "what every broker sees")
        self.assertEqual(self._rpc('/broker/data', preview=0)['result']['clients'], [])
        self.authenticate('web_manager', 'web_manager')
        self.assertIn('newskyBroker', self.url_open(f'/broker?preview={self.broker.id}').text)
        self.assertEqual(self._rpc('/broker/data', preview=self.broker.id)['result']['broker'], 'Web broker')
        answer = self._rpc('/broker/client', preview=self.broker.id, values={'name': 'Nobody', 'phone': '01012312312'})
        self.assertIn('error', answer)
        self.assertFalse(self.env['crm.lead'].search_count([('contact_name', '=', 'Nobody')]))
