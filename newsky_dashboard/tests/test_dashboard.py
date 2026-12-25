import json
from datetime import timedelta

from odoo import Command, fields
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tools import json_default


@tagged('post_install', '-at_install')
class TestDashboard(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Dashboard = cls.env['newsky.dashboard'].with_context(lang='en_US')
        cls.project = cls.env['real.estate.project'].create({'name': 'Dashboard project', 'code': 'DSH'})
        cls.phase = cls.env['project.phase'].create({'name': 'Dashboard zone', 'project_id': cls.project.id})
        cls.units = cls.env['product.template'].create([{
            'name': f'DSH-{i}', 'unit_code': f'DSH-{i}', 'is_residential': True, 're_project_id': cls.project.id,
            'phase_no': cls.phase.id, 'list_price': 1000 * (i + 1), 'state': state,
        } for i, state in enumerate(('sale', 'sale', 'pending', 'sold', 'blocked'))])
        cls.partner = cls.env['res.partner'].create({'name': 'Dashboard customer', 'phone': '01099887766'})

    def _data(self, user=None):
        Dashboard = self.Dashboard.with_user(user) if user else self.Dashboard
        return Dashboard.get_data(self.project.id)

    def test_units_by_state(self):
        data = self._data()
        states = {s['key']: s['count'] for s in data['units']['states']}
        self.assertEqual(states, {'available': 2, 'reserved': 1, 'sold': 1, 'blocked': 1})
        self.assertEqual(data['units']['total'], 5)
        for state in data['units']['states']:
            self.assertEqual(self.env['product.template'].search_count(state['action']['domain']), state['count'])
        drawn = [u for z in data['scene']['zones'] for b in z['buildings'] for f in b['floors'] for u in f['units']]
        self.assertEqual(sorted(u['id'] for u in drawn), sorted(self.units.ids))

    def test_every_unit_state_has_a_group(self):
        from ..models.dashboard import GROUP_OF_STATE
        states = {key for key, _label in self.env['product.template']._fields['state']._description_selection(self.env)}
        self.assertEqual(states, set(GROUP_OF_STATE))

    def test_contract_and_installments(self):
        today = fields.Date.context_today(self.Dashboard)
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id, 'unit_id': self.units[3].id, 'contract_date': today,
            'order_line': [Command.create({'product_id': self.units[3].product_variant_id.id, 'price_unit': 900, 'tax_ids': False})],
        })
        order.state = 'sale'
        self.env['account.move'].create([{
            'move_type': 'out_invoice', 'partner_id': self.partner.id, 'sale_order': order.id, 'unit_id': self.units[3].id,
            'invoice_date_due': due, 'invoice_payment_term_id': False,
            'invoice_line_ids': [Command.create({'name': 'Installment', 'price_unit': amount, 'tax_ids': False})],
        } for due, amount in ((today - timedelta(days=40), 300), (today, 200), (today + timedelta(days=400), 400))])
        data = self._data()
        kpis = {k['key']: k['value'] for k in data['kpis']}
        self.assertEqual(kpis['contracts'], 900)
        self.assertEqual(kpis['overdue'], 300)
        self.assertEqual(kpis['remaining'], 900)
        self.assertEqual([row['amount'] for row in data['money']['aging']], [0, 300, 0, 0])
        self.assertEqual(data['money']['months'][0]['amount'], 200)
        self.assertEqual(sum(m['amount'] for m in data['money']['months']), 200)
        self.assertEqual(data['sales_months'][-1]['amount'], 900)

    def test_scene_facts(self):
        """The city shows on each unit the same money as the rest of the dashboard, and only what the user may read."""
        today = fields.Date.context_today(self.Dashboard)
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id, 'unit_id': self.units[3].id, 'contract_date': today,
            'order_line': [Command.create({'product_id': self.units[3].product_variant_id.id, 'price_unit': 900, 'tax_ids': False})],
        })
        order.state = 'sale'
        self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': self.partner.id, 'sale_order': order.id, 'unit_id': self.units[3].id,
            'invoice_date_due': today - timedelta(days=10), 'invoice_payment_term_id': False,
            'invoice_line_ids': [Command.create({'name': 'Installment', 'price_unit': 300, 'tax_ids': False})],
        })

        def facts(data):
            return {u['id']: u for z in data['scene']['zones'] for b in z['buildings'] for f in b['floors'] for u in f['units']}
        data = self._data()
        unit = facts(data)[self.units[3].id]
        self.assertEqual((unit['signed'], unit['order_id'], unit['due'], unit['late'], unit['late_days']),
                         (today.isoformat(), order.id, 300, 300, 10))
        self.assertFalse(unit.get('paid'))
        self.assertEqual(sum(u.get('late', 0) for u in facts(data).values()), data['money']['overdue']['amount'])
        self.assertEqual(set(data['scene']['known']), {'delivery', 'signed', 'paid', 'demand'})
        plain = self._data(new_test_user(self.env, 'dash_plain2', groups='base.group_user'))
        self.assertFalse({'paid', 'demand'} & set(plain['scene']['known']))
        for unit in facts(plain).values():
            self.assertFalse({'due', 'late', 'demand'} & set(unit))

    def test_no_project_filter_and_json(self):
        data = self.Dashboard.get_data()
        self.assertFalse(data['project_id'])
        json.dumps(data, default=json_default)
        for row in data['todo'] + data['kpis']:
            self.assertIn(row['action']['res_model'], self.env)

    def test_rights(self):
        """The dashboard shows a user nothing they could not open: sections without access are left out."""
        plain = new_test_user(self.env, 'dash_plain', groups='base.group_user')
        data = self._data(plain)
        self.assertIsNone(data['money'])
        self.assertIsNone(data['crm'])
        self.assertIsNone(data['cheques'])
        seller = new_test_user(self.env, 'dash_seller', groups='real_estate_security.group_user')
        self.env['crm.lead'].create({'name': 'Of someone else', 'type': 'opportunity', 'user_id': self.env.ref('base.user_admin').id,
                                     'team_id': False, 'project_id': self.project.id})
        data = self._data(seller)
        self.assertEqual(data['crm']['open'], self.env['crm.lead'].with_user(seller).search_count(
            [('project_id', '=', self.project.id)]))
