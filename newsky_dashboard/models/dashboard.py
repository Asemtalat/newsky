from collections import defaultdict
from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models

# The unit states of the module, gathered in the four groups a manager thinks in
UNIT_GROUPS = {
    'available': ('sale',),
    'reserved': ('hold', 'pending', 'booked'),
    'sold': ('contract', 'deal', 'sold'),
    'blocked': ('blocked', 'under_review'),
}
GROUP_OF_STATE = {state: group for group, states in UNIT_GROUPS.items() for state in states}
CONTRACT_STATES = ('sale', 'down_payment')
RESERVATION_STATES = ('request_reserve', 'sales_reserve_approve', 'pending', 'reservation')
CANCELLING_STATES = ('cancel_request', 'sales_director_cancel', 'accounting_approve', 'cfo_cancel')
MAX_SCENE_UNITS = 2500
TOP = 6


class NewskyDashboard(models.AbstractModel):
    _name = 'newsky.dashboard'
    _description = 'Real Estate Dashboard'

    # Every figure is read with the rights of the user: the record rules decide what is counted, and a section whose
    # documents the user may not read is left out (None).

    @api.model
    def get_data(self, project_id=False):
        project_id = int(project_id or 0)
        projects = self.env['real.estate.project'].search([])
        if project_id not in projects.ids:
            project_id = False
        currency = self.env.company.currency_id
        self = self.with_context(ns_rates={})
        units = self._units(project_id)
        orders = self._orders(project_id)
        contracts = orders.filtered(lambda o: o.state in CONTRACT_STATES) if orders is not None else None
        money = self._money(project_id)
        cheques = self._cheques(project_id)
        crm = self._crm(project_id)
        return {
            'currency_id': currency.id,
            'currency': currency.name,
            'project_id': project_id,
            'projects': [{'id': p.id, 'name': p.display_name} for p in projects],
            'units': self._units_summary(units),
            'scene': self._scene(units, project_id, orders),
            'kpis': self._kpis(units, orders, contracts, money, crm),
            'insights': self._insights(units, contracts, money),
            'sales_months': self._sales_months(contracts),
            'money': money,
            'cheques': cheques,
            'rankings': self._rankings(units, contracts),
            'teams': self._teams(contracts),
            'crm': crm,
            'todo': self._todo(project_id, money, cheques),
            'latest': self._latest(orders),
        }

    # ── helpers ──────────────────────────────────────────────────────
    def _may_read(self, *names):
        return all(self.env[name].has_access('read') for name in names)

    def _convert(self, amount, currency):
        """Amount in the currency of the company, at today's rate."""
        company = self.env.company
        if not currency or currency == company.currency_id:
            return amount or 0.0
        rates = self.env.context.get('ns_rates', {})
        if currency.id not in rates:
            rates[currency.id] = currency._get_conversion_rate(
                currency, company.currency_id, company, fields.Date.context_today(self))
        return (amount or 0.0) * rates[currency.id]

    def _open(self, kind, name, domain):
        """Window action listing the records behind a figure, on the screens of the real estate module."""
        model, context = {
            'unit': ('product.template', {'list_view_ref': 'real_estate.product_template_tree_view_inherit'}),
            'contract': ('sale.order', {'list_view_ref': 'customers_care.contract_tree_view',
                                        'form_view_ref': 'customers_care.contract_form_view'}),
            'offer': ('sale.order', {'list_view_ref': 'real_estate.sale_order_view_tree2',
                                     'form_view_ref': 'real_estate.sale_order_view_tree_inherit_crm'}),
            'invoice': ('account.move', {'default_move_type': 'out_invoice'}),
            'lead': ('crm.lead', {'default_type': 'opportunity'}),
        }.get(kind, (kind, {}))
        return {
            'type': 'ir.actions.act_window', 'name': name, 'res_model': model, 'domain': domain,
            'views': [[False, 'list'], [False, 'form']], 'context': dict(context, create=False), 'target': 'current',
        }

    def _month_label(self, day):
        return day.strftime('%Y-%m')

    # ── units ────────────────────────────────────────────────────────
    def _unit_domain(self, project_id):
        domain = ['|', '|', ('is_residential', '=', True), ('is_composite', '=', True), ('is_land', '=', True)]
        return domain + ([('re_project_id', '=', project_id)] if project_id else [])

    def _units(self, project_id):
        if not self._may_read('product.template'):
            return None
        return self.env['product.template'].search_fetch(
            self._unit_domain(project_id),
            ['name', 'unit_code', 'state', 'total_amout', 'total_Area', 're_project_id', 'phase_no', 'building_code',
             'floor', 'unit_type_id', 'finishing_type_id', 'delivery_date'], order='id')

    def _group(self, unit):
        return GROUP_OF_STATE.get(unit.state, 'blocked')

    def _group_labels(self):
        _ = self.env._
        return {'available': _('Available'), 'reserved': _('Reserved'), 'sold': _('Sold'), 'blocked': _('Blocked')}

    def _count_states(self, units):
        counts = dict.fromkeys(UNIT_GROUPS, 0)
        values = dict.fromkeys(UNIT_GROUPS, 0.0)
        for unit in units:
            group = self._group(unit)
            counts[group] += 1
            values[group] += unit.total_amout
        return counts, values

    def _units_summary(self, units):
        if units is None:
            return None
        _ = self.env._
        labels = self._group_labels()
        counts, values = self._count_states(units)
        zones = []
        for zone, members in units.grouped(lambda u: (u.re_project_id, u.phase_no)).items():
            project, phase = zone
            zone_counts, zone_values = self._count_states(members)
            name = phase.display_name or _('Without a zone')
            if len(units.re_project_id) > 1 and project:
                name = f'{project.display_name} · {name}'
            zones.append({
                'key': f'{project.id}-{phase.id}', 'label': name, 'total': len(members), 'counts': zone_counts,
                'value': sum(zone_values.values()),
                'action': self._open('unit', name, [('id', 'in', members.ids)]),
            })
        return {
            'total': len(units),
            'value': sum(values.values()),
            'states': [{
                'key': key, 'label': labels[key], 'count': counts[key], 'value': values[key],
                'action': self._open('unit', labels[key], [('id', 'in', units.filtered(
                    lambda u, key=key: self._group(u) == key).ids)]),
            } for key in UNIT_GROUPS],
            'zones': sorted(zones, key=lambda z: -z['total']),
        }

    def _unit_facts(self, units, orders):
        """What is known of each unit besides its own form: its contract, what was paid, what is late, who asked for it.

        A fact the user may not read is absent from the result, so that the model does not offer that view.
        """
        facts = {unit.id: {'delivery': unit.delivery_date and unit.delivery_date.isoformat()} for unit in units}
        known = ['delivery']
        if orders is not None:
            known.append('signed')
            for order in orders.filtered(lambda o: o.unit_id in units):
                fact = facts[order.unit_id.id]
                if order.state in CONTRACT_STATES and 'signed' not in fact:
                    fact.update(signed=self._order_day(order).isoformat(), customer=order.partner_id.display_name,
                                order_id=order.id, order=order.name, value=self._order_value(order))
                elif order.state in RESERVATION_STATES and 'reserved' not in fact:
                    day = order.reservation_date or order.date_order
                    fact['reserved'] = fields.Datetime.context_timestamp(self, day).date().isoformat()
                    fact.setdefault('customer', order.partner_id.display_name)
        if self._may_read('account.move'):
            known.append('paid')
            today = fields.Date.context_today(self)
            Move = self.env['account.move']
            domain = [('sale_order', '!=', False), ('unit_id', 'in', units.ids), ('move_type', '=', 'out_invoice'),
                      ('state', '!=', 'cancel'), ('payment_state', '!=', 'reversed')]
            for unit, currency, posted, total, residual in Move._read_group(
                    domain, ['unit_id', 'currency_id', 'state'], ['amount_total:sum', 'amount_residual:sum']):
                fact = facts[unit.id]
                fact['due'] = fact.get('due', 0) + self._convert(total, currency)
                if posted == 'posted':
                    fact['paid'] = fact.get('paid', 0) + self._convert(total - residual, currency)
            for unit, currency, residual, oldest in Move._read_group(
                    domain + [('amount_residual', '>', 0), ('invoice_date_due', '<', today)],
                    ['unit_id', 'currency_id'], ['amount_residual:sum', 'invoice_date_due:min']):
                fact = facts[unit.id]
                fact['late'] = fact.get('late', 0) + self._convert(residual, currency)
                fact['late_days'] = max(fact.get('late_days', 0), (today - oldest).days)
        if self._may_read('crm.lead') and orders is not None:
            known.append('demand')
            for unit, count in self.env['crm.lead']._read_group([('unit_id', 'in', units.ids)], ['unit_id'], ['__count']):
                facts[unit.id]['demand'] = count
            for order in orders.filtered(lambda o: o.unit_id in units and o.state in ('draft', 'sent') and not o.opportunity_id):
                fact = facts[order.unit_id.id]
                fact['demand'] = fact.get('demand', 0) + 1
        return facts, known

    def _scene(self, units, project_id, orders=None):
        """The buildings of one project, floor by floor, for the 3D model."""
        if not units:
            return None
        by_project = units.grouped('re_project_id')
        project = self.env['real.estate.project'].browse(project_id) if project_id else \
            max((p for p in by_project if p), key=lambda p: len(by_project[p]), default=None)
        if not project or project not in by_project:
            return None
        units = by_project[project]
        drawn = units[:MAX_SCENE_UNITS]
        facts, known = self._unit_facts(drawn, orders)
        states = list(UNIT_GROUPS)
        zones = []
        for phase, zone_units in drawn.grouped('phase_no').items():
            buildings = []
            for building, members in zone_units.grouped('building_code').items():
                floors = members.grouped('floor')
                buildings.append({
                    'id': building.id, 'name': building.code or '',
                    'floors': [{
                        'name': floor.name or '',
                        'units': [{
                            'id': u.id, 'code': u.unit_code or u.name, 'state': states.index(self._group(u)),
                            'price': u.total_amout, 'area': u.total_Area, 'type': u.unit_type_id.display_name or '',
                            **facts[u.id],
                        } for u in floors[floor]],
                    } for floor in sorted(floors, key=lambda f: f.id or 0)],
                })
            zones.append({'name': phase.display_name or '', 'buildings': buildings})
        return {'project': project.display_name, 'zones': zones, 'known': known,
                'today': fields.Date.context_today(self).isoformat(), 'hidden': max(len(units) - MAX_SCENE_UNITS, 0)}

    # ── contracts ────────────────────────────────────────────────────
    def _orders(self, project_id):
        if not self._may_read('sale.order'):
            return None
        domain = [('unit_id', '!=', False)]
        if project_id:
            domain.append(('unit_id.re_project_id', '=', project_id))
        return self.env['sale.order'].search_fetch(
            domain, ['name', 'state', 'partner_id', 'unit_id', 'amount_total', 'currency_id', 'user_id', 'team_id',
                     'broker_id', 'source', 'payment_plan_id', 'contract_date', 'date_order', 'sign_state',
                     'reservation_date', 'opportunity_id'],
            order='date_order desc, id desc')

    def _order_day(self, order):
        return order.contract_date or fields.Datetime.context_timestamp(self, order.date_order).date()

    def _order_value(self, order):
        return self._convert(order.amount_total, order.currency_id)

    def _sales_months(self, contracts):
        if contracts is None:
            return None
        _ = self.env._
        first = fields.Date.context_today(self).replace(day=1) - relativedelta(months=11)
        months = {self._month_label(first + relativedelta(months=i)): {'ids': [], 'amount': 0.0} for i in range(12)}
        for order in contracts:
            month = months.get(self._month_label(self._order_day(order)))
            if month is not None:
                month['ids'].append(order.id)
                month['amount'] += self._order_value(order)
        return [{
            'month': key, 'count': len(m['ids']), 'amount': m['amount'],
            'action': self._open('contract', _('Contracts'), [('id', 'in', m['ids'])]),
        } for key, m in months.items()]

    def _rank(self, kind, title, records, key, value, empty):
        """Top values of ``key``, the rest folded in "Other"."""
        _ = self.env._
        groups = defaultdict(lambda: [0.0, []])
        for record in records:
            group = groups[key(record) or empty]
            group[0] += value(record)
            group[1].append(record.id)
        rows = sorted(groups.items(), key=lambda g: (g[0] == empty, -g[1][0]))
        if len(rows) > TOP + 1:
            rest = rows[TOP:]
            rows = rows[:TOP] + [(_('Other'), [sum(g[1][0] for g in rest), [i for g in rest for i in g[1][1]]])]
        return [{
            'label': label, 'amount': amount, 'count': len(ids), 'action': self._open(kind, f'{title}: {label}', [('id', 'in', ids)]),
        } for label, (amount, ids) in rows]

    def _rankings(self, units, contracts):
        _ = self.env._
        cards = []

        def add(key, title, hint, icon, tone, rows, unit='money'):
            if rows:
                cards.append({'key': key, 'title': title, 'hint': hint, 'icon': icon, 'tone': tone, 'rows': rows, 'unit': unit})
        if contracts:
            sources = dict(self.env['sale.order']._fields['source']._description_selection(self.env))
            value = self._order_value
            by_value = _('Value of the signed contracts')
            for key, title, icon, tone, getter, empty in (
                ('seller', _('Best Salespeople'), 'fa-trophy', 'blue', lambda o: o.user_id.name, _('Without a salesperson')),
                ('type', _('Sales by Unit Type'), 'fa-home', 'teal', lambda o: o.unit_id.unit_type_id.display_name, _('Not set')),
                ('plan', _('Payment Plans Customers Choose'), 'fa-calendar', 'violet', lambda o: o.payment_plan_id.display_name, _('Without a plan')),
                ('source', _('Where Sales Come From'), 'fa-bullhorn', 'orange', lambda o: sources.get(o.source), _('Not set')),
                ('broker', _('Brokers'), 'fa-handshake-o', 'pink', lambda o: o.broker_id.display_name, _('Without a broker')),
            ):
                add(key, title, by_value, icon, tone, self._rank('contract', title, contracts, getter, value, empty))
        if units:
            prices = []
            for unit_type, members in units.filtered(lambda u: u.total_Area).grouped('unit_type_id').items():
                area = sum(members.mapped('total_Area'))
                label = unit_type.display_name or _('Not set')
                prices.append({'label': label, 'amount': sum(members.mapped('total_amout')) / area, 'count': len(members),
                               'action': self._open('unit', label, [('id', 'in', members.ids)])})
            add('price', _('Average Price per m²'), _('Price of the units divided by their area'), 'fa-area-chart', 'cyan',
                sorted(prices, key=lambda r: -r['amount']))
            available = units.filtered(lambda u: self._group(u) == 'available')
            add('finishing', _('Available Units by Finishing'), _('Value of the units still for sale'), 'fa-paint-brush', 'green',
                self._rank('unit', _('Available Units by Finishing'), available, lambda u: u.finishing_type_id.display_name,
                           lambda u: u.total_amout, _('Not set')))
            sold = units.filtered(lambda u: self._group(u) == 'sold')
            deliveries = []
            for year, members in sold.grouped(lambda u: str(u.delivery_date.year) if u.delivery_date else '').items():
                label = year or _('Without a delivery date')
                deliveries.append((year or '9999', {
                    'label': label, 'amount': len(members), 'count': len(members),
                    'action': self._open('unit', _('Deliveries %s', label), [('id', 'in', members.ids)])}))
            add('delivery', _('Sold Units to Deliver'), _('Number of sold units by delivery year'), 'fa-key', 'indigo',
                [row for _year, row in sorted(deliveries, key=lambda d: d[0])], 'count')
        return cards

    def _teams(self, contracts):
        if contracts is None or not self._may_read('crm.team'):
            return None
        _ = self.env._
        this_month = self._month_label(fields.Date.context_today(self))
        rows = []
        for team, members in contracts.grouped('team_id').items():
            if not team:
                continue
            month = members.filtered(lambda o: self._month_label(self._order_day(o)) == this_month)
            rows.append({
                'id': team.id, 'label': team.display_name, 'people': len(team.member_ids),
                'leader': team.user_id.name or '', 'target': team.invoiced_target or 0,
                'month': sum(map(self._order_value, month)), 'amount': sum(map(self._order_value, members)),
                'count': len(members), 'action': self._open('contract', team.display_name, [('id', 'in', members.ids)]),
            })
        return sorted(rows, key=lambda r: -r['amount'])

    # ── installments ─────────────────────────────────────────────────
    def _money(self, project_id):
        """Installments of the contracts. An installment not posted yet counts as due, as on the contract statement."""
        if not self._may_read('account.move'):
            return None
        _ = self.env._
        Move = self.env['account.move']
        today = fields.Date.context_today(self)
        domain = [('sale_order', '!=', False), ('sale_order.unit_id', '!=', False), ('move_type', '=', 'out_invoice'),
                  ('state', '!=', 'cancel'), ('payment_state', '!=', 'reversed')]
        if project_id:
            domain.append(('sale_order.unit_id.re_project_id', '=', project_id))

        def total(extra):
            count = amount = 0
            for currency, number, residual in Move._read_group(
                    domain + extra, ['currency_id'], ['__count', 'amount_residual:sum']):
                count += number
                amount += self._convert(residual, currency)
            return {'count': count, 'amount': amount}
        collected = sum(
            self._convert(full - residual, currency) for currency, full, residual in Move._read_group(
                domain + [('state', '=', 'posted')], ['currency_id'], ['amount_total:sum', 'amount_residual:sum']))
        unpaid = [('amount_residual', '>', 0)]
        late = unpaid + [('invoice_date_due', '<', today)]
        overdue = total(late)
        overdue['action'] = self._open('invoice', _('Overdue Installments'), domain + late)
        aging = []
        for label, newest, oldest in (
                (_('1 – 30 days'), 1, 30), (_('31 – 60 days'), 31, 60), (_('61 – 90 days'), 61, 90),
                (_('More than 90 days'), 91, None)):
            extra = unpaid + [('invoice_date_due', '<=', today - timedelta(days=newest))]
            if oldest:
                extra.append(('invoice_date_due', '>=', today - timedelta(days=oldest)))
            aging.append(dict(total(extra), label=label, action=self._open('invoice', label, domain + extra)))
        months = []
        for i in range(12):
            start = today.replace(day=1) + relativedelta(months=i)
            extra = unpaid + [('invoice_date_due', '>=', max(start, today)),
                              ('invoice_date_due', '<', start + relativedelta(months=1))]
            months.append(dict(total(extra), month=self._month_label(start),
                               action=self._open('invoice', _('Expected Installments'), domain + extra)))
        remaining = total(unpaid)
        remaining['action'] = self._open('invoice', _('Remaining Installments'), domain + unpaid)
        penalty = total([('is_penalty', '=', True)])
        penalty['action'] = self._open('invoice', _('Late Penalties'), domain + [('is_penalty', '=', True)])
        next90 = total(unpaid + [('invoice_date_due', '>=', today), ('invoice_date_due', '<=', today + timedelta(days=90))])
        return {'collected': collected, 'overdue': overdue, 'aging': aging, 'months': months, 'remaining': remaining,
                'penalty': penalty, 'next90': next90}

    # ── cheques ──────────────────────────────────────────────────────
    def _cheques(self, project_id):
        if not self._may_read('octa.cheque', 'octa.cheque.allocation'):
            return None
        currencies = self.env['res.currency']
        data = self.env['octa.cheque'].get_dashboard_data({'re_project_id': project_id} if project_id else {})
        return [{
            'key': card['key'], 'label': card['label'], 'hint': card['hint'], 'icon': card['icon'], 'tone': card['tone'],
            'section': card['section'], 'count': card['count'],
            'amount': sum(self._convert(r['amount'], currencies.browse(r['currency_id'])) for r in card['by_currency']),
            'action': self._open('octa.cheque', card['label'], card['domain']),
        } for card in data['cards'] if card['key'] in ('at_company', 'bank_keep', 'presented', 'endorsed', 'due_soon', 'rejected')]

    # ── opportunities ────────────────────────────────────────────────
    def _crm(self, project_id):
        if not self._may_read('crm.lead'):
            return None
        _ = self.env._
        Lead = self.env['crm.lead'].with_context(active_test=False)
        base = [('project_id', '=', project_id)] if project_id else []
        opened = base + [('active', '=', True)]
        lost = base + [('active', '=', False), ('probability', '=', 0)]
        stages = {stage.id: (count, amount) for stage, count, amount in Lead._read_group(
            opened, ['stage_id'], ['__count', 'expected_revenue:sum'])}
        funnel = [{
            'label': stage.name, 'count': stages.get(stage.id, (0, 0))[0], 'amount': stages.get(stage.id, (0, 0))[1],
            'action': self._open('lead', stage.name, opened + [('stage_id', '=', stage.id)]),
        } for stage in self.env['crm.stage'].search([], order='sequence, id')]

        def rows(domain, field, empty):
            found = Lead._read_group(domain, [field], ['__count', 'expected_revenue:sum'])
            return [{
                'label': record.display_name or empty, 'count': count, 'amount': amount,
                'action': dict(self._open('lead', record.display_name or empty, domain + [(field, '=', record.id)]),
                               context={'active_test': False, 'create': False}),
            } for record, count, amount in sorted(found, key=lambda r: -r[1])[:TOP]]
        return {
            'open': sum(count for count, _amount in stages.values()),
            'value': sum(amount for _count, amount in stages.values()),
            'action': self._open('lead', _('Opportunities'), opened),
            'funnel': funnel,
            'sources': rows(base, 'source_id', _('Not set')),
            'lost': rows(lost, 'lost_reason_id', _('No reason given')),
        }

    # ── figures at the top ───────────────────────────────────────────
    def _kpis(self, units, orders, contracts, money, crm):
        _ = self.env._
        cards = []

        def add(key, label, icon, tone, value, kind, note, action):
            cards.append({'key': key, 'label': label, 'icon': icon, 'tone': tone, 'value': value, 'kind': kind,
                          'note': note, 'action': action})
        if units is not None:
            counts, values = self._count_states(units)
            available = units.filtered(lambda u: self._group(u) == 'available')
            add('stock', _('Value of Available Units'), 'fa-building', 'teal', values['available'], 'money',
                _('%s units for sale', counts['available']), self._open('unit', _('Available Units'), [('id', 'in', available.ids)]))
        if contracts is not None:
            add('contracts', _('Signed Contracts'), 'fa-file-text-o', 'blue', sum(map(self._order_value, contracts)), 'money',
                _('%s contracts', len(contracts)), self._open('contract', _('Contracts'), [('id', 'in', contracts.ids)]))
            reserved = orders.filtered(lambda o: o.state in RESERVATION_STATES)
            add('reservations', _('Reservations'), 'fa-bookmark', 'orange', sum(map(self._order_value, reserved)), 'money',
                _('%s reservations not contracted yet', len(reserved)),
                self._open('offer', _('Reservations'), [('id', 'in', reserved.ids)]))
            offers = orders.filtered(lambda o: o.state in ('draft', 'sent'))
            add('offers', _('Open Offers'), 'fa-paper-plane', 'violet', sum(map(self._order_value, offers)), 'money',
                _('%s offers with customers', len(offers)), self._open('offer', _('Offers'), [('id', 'in', offers.ids)]))
        if money is not None:
            add('collected', _('Collected from Installments'), 'fa-money', 'green', money['collected'], 'money',
                _('Paid on posted installments'), money['remaining']['action'])
            add('remaining', _('Remaining Installments'), 'fa-calendar-check-o', 'indigo', money['remaining']['amount'], 'money',
                _('%s installments', money['remaining']['count']), money['remaining']['action'])
            add('overdue', _('Overdue'), 'fa-exclamation-triangle', 'red', money['overdue']['amount'], 'money',
                _('%s installments past their date', money['overdue']['count']), money['overdue']['action'])
        if crm is not None:
            add('crm', _('Opportunities'), 'fa-users', 'pink', crm['open'], 'count',
                _('Customers in the sales pipeline'), crm['action'])
        return cards

    def _insights(self, units, contracts, money):
        """What the figures say, in words. Each sentence needs enough data behind it, otherwise it is left out."""
        _ = self.env._
        found = []

        def add(icon, tone, text):
            found.append({'icon': icon, 'tone': tone, 'text': text})

        def percent(part, whole):
            return round(100 * part / whole) if whole else 0
        if units:
            counts, _values = self._count_states(units)
            zones = [(phase, len(members), self._count_states(members)[0]['sold'])
                     for phase, members in units.grouped('phase_no').items() if phase]
            if len(zones) > 1 and counts['sold']:
                best = max(zones, key=lambda z: z[2] / z[1])
                worst = min(zones, key=lambda z: z[2] / z[1])
                if best[2] / best[1] > worst[2] / worst[1]:
                    add('fa-line-chart', 'green', _(
                        '%(zone)s sells fastest: %(rate)s%% of its units are sold, against %(low)s%% in %(other)s.',
                        zone=best[0].display_name, rate=percent(best[2], best[1]),
                        low=percent(worst[2], worst[1]), other=worst[0].display_name))
            if contracts:
                since = fields.Date.context_today(self) - relativedelta(months=6)
                recent = len(contracts.filtered(lambda o: self._order_day(o) > since))
                if recent and counts['available']:
                    add('fa-hourglass-half', 'violet', _(
                        'At the pace of the last 6 months (%(pace)s contracts a month), the %(units)s available units need '
                        'about %(months)s months to sell.', pace=round(recent / 6, 1), units=counts['available'],
                        months=round(counts['available'] / (recent / 6))))
        if contracts:
            total = sum(map(self._order_value, contracts))
            sellers = contracts.filtered('user_id').grouped('user_id')
            if total and len(sellers) > 1:
                best = max(sellers, key=lambda u: sum(map(self._order_value, sellers[u])))
                add('fa-trophy', 'blue', _(
                    '%(name)s brought %(rate)s%% of the value of the contracts.', name=best.name,
                    rate=percent(sum(map(self._order_value, sellers[best])), total)))
            brokered = contracts.filtered('broker_id')
            if total and brokered:
                add('fa-handshake-o', 'pink', _(
                    'Brokers brought %(rate)s%% of the value of the contracts (%(count)s of %(all)s contracts).',
                    rate=percent(sum(map(self._order_value, brokered)), total), count=len(brokered), all=len(contracts)))
            unsigned = contracts.filtered(lambda o: o.sign_state == 'not_signed')
            if unsigned:
                add('fa-pencil-square-o', 'orange', _('%s contracts are not signed by the customer yet.', len(unsigned)))
        if money:
            due = money['collected'] + money['overdue']['amount']
            if money['overdue']['amount']:
                add('fa-exclamation-triangle', 'red', _(
                    '%(rate)s%% of what fell due until today is still not collected (%(count)s installments).',
                    rate=percent(money['overdue']['amount'], due), count=money['overdue']['count']))
            if money['remaining']['amount'] and money['next90']['amount']:
                add('fa-calendar', 'teal', _(
                    '%(count)s installments fall due in the next 90 days: %(rate)s%% of everything still to be collected.',
                    count=money['next90']['count'], rate=percent(money['next90']['amount'], money['remaining']['amount'])))
        return found

    # ── follow-up ────────────────────────────────────────────────────
    def _todo(self, project_id, money, cheques):
        _ = self.env._
        rows = []
        now = fields.Datetime.now()

        def add(kind, label, icon, tone, domain, path):
            model = self._open(kind, label, [])['res_model']
            if not self._may_read(model):
                return
            if project_id and path:
                domain = domain + [(path, '=', project_id)]
            rows.append({'label': label, 'icon': icon, 'tone': tone, 'count': self.env[model].search_count(domain),
                         'action': self._open(kind, label, domain)})
        unit_path = 'unit_id.re_project_id'
        contract = [('unit_id', '!=', False)]
        add('offer', _('Reservations waiting for approval'), 'fa-bookmark', 'orange',
            contract + [('state', 'in', ('request_reserve', 'sales_reserve_approve', 'pending'))], unit_path)
        add('offer', _('Reservations expiring within 7 days'), 'fa-clock-o', 'red',
            contract + [('state', 'in', RESERVATION_STATES), ('unreserve_date', '>=', now),
                        ('unreserve_date', '<=', now + timedelta(days=7))], unit_path)
        add('discount.request', _('Discounts waiting for approval'), 'fa-percent', 'violet',
            [('state', 'in', ('first_approval', 'second_approval'))], unit_path)
        add('product.request', _('Unit hold requests'), 'fa-hand-paper-o', 'cyan',
            [('state', '=', 'request')], 'product_id.re_project_id')
        add('arch.eoi.request', _('Expressions of interest to validate'), 'fa-star', 'amber', [('state', '=', 'draft')], 'project_id')
        add('contract', _('Contracts not signed yet'), 'fa-pencil-square-o', 'blue',
            contract + [('state', 'in', CONTRACT_STATES), ('sign_state', '=', 'not_signed')], unit_path)
        add('contract', _('Cancellations in progress'), 'fa-ban', 'red', contract + [('state', 'in', CANCELLING_STATES)], unit_path)
        if money:
            rows.append({'label': _('Late penalties charged'), 'icon': 'fa-gavel', 'tone': 'pink',
                         'count': money['penalty']['count'], 'action': money['penalty']['action']})
        for card in cheques or []:
            if card['key'] in ('due_soon', 'rejected'):
                rows.append({'label': _('Cheques due soon') if card['key'] == 'due_soon' else _('Rejected cheques'),
                             'icon': card['icon'], 'tone': 'amber' if card['key'] == 'due_soon' else 'red',
                             'count': card['count'], 'action': card['action']})
        return rows

    def _latest(self, orders):
        if orders is None:
            return None
        states = dict(self.env['sale.order']._fields['state']._description_selection(self.env))
        return [{
            'id': order.id, 'name': order.name, 'customer': order.partner_id.display_name,
            'unit': order.unit_id.display_name, 'seller': order.user_id.name or '',
            'date': fields.Date.to_string(self._order_day(order)), 'amount': self._order_value(order),
            'state': states.get(order.state, ''),
            'tone': 'blue' if order.state in CONTRACT_STATES else 'orange' if order.state in RESERVATION_STATES else
                    'red' if order.state in CANCELLING_STATES + ('cancel',) else 'slate',
            'action': dict(self._open('contract' if order.state in CONTRACT_STATES else 'offer', order.name, []),
                           res_id=order.id, views=[[False, 'form']]),
        } for order in orders.sorted(lambda o: (self._order_day(o), o.id), reverse=True)[:8]]
