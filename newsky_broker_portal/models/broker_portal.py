from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.fields import Domain
from odoo.tools import plaintext2html

from odoo.addons.real_estate.models.states import HOLDING_STATES

from .crm_lead import phone_key

MAX_UNITS = 2500
MAX_CLIENTS_A_DAY = 40
OPEN, ASKED, MINE = 0, 1, 2  # what a unit is for the broker, in the order of the colours of the city


class BrokerPortal(models.AbstractModel):
    """What a broker sees and does.

    A portal user has no right on units, leads or requests. Everything goes through these methods, which read with sudo
    and return a fixed list of facts: never a cost, a customer, a discount request, another broker or a closed unit.
    Every method is private: it is reached only from the controller, with the broker of the connected user.
    """
    _name = 'broker.portal'
    _description = 'Broker Portal'

    def _param(self, name, default):
        value = self.env['ir.config_parameter'].sudo().get_param(f'newsky_broker_portal.{name}')
        return max(int(value), 1) if str(value or '').isdigit() else default

    # ── units ────────────────────────────────────────────────────────
    @api.model
    def _open_units(self, broker, project=None):
        Unit = self.env['product.template'].sudo()
        openings = self.env['broker.opening']._open_to(broker)
        if project:
            openings = openings.filtered(lambda o: o.project_id == project)
        if not openings:
            return Unit
        return Unit.search(openings._unit_domain() & openings._for_sale(), limit=MAX_UNITS)

    def _opening_of(self, broker, unit):
        return next((o for o in self.env['broker.opening']._open_to(broker) if unit.filtered_domain(o._unit_domain())),
                    self.env['broker.opening'].sudo())

    # "in", not "=": in the preview without a broker, what has no broker belongs to the company and is not shown
    def _requests(self, broker):
        return self.env['product.request'].sudo().with_context(active_test=False).search([('broker_id', 'in', broker.ids)])

    def _orders(self, broker):
        return self.env['sale.order'].sudo().search([
            ('broker_id', 'in', broker.ids), ('unit_id', '!=', False), ('state', 'in', HOLDING_STATES)])

    def _get_data(self, broker, project_id=None):
        openings = self.env['broker.opening']._open_to(broker)
        requests, orders = self._requests(broker), self._orders(broker)
        held = requests.filtered(lambda r: r._broker_state() == 'held')
        projects = openings.project_id | held.product_id.re_project_id | orders.unit_id.re_project_id
        project = projects.filtered(lambda p: p.id == project_id) or projects[:1]
        currency = self.env.company.sudo().currency_id
        return {
            'broker': broker.display_name or '',
            'company': self.env.company.sudo().name,
            'currency_id': currency.id,
            'project_id': project.id,
            'projects': [{'id': p.id, 'name': p.name} for p in projects],
            'scene': self._scene(broker, project, requests, held, orders) if project else None,
            'clients': self._clients(broker),
            'requests': self._request_rows(requests),
            'deals': [{'id': o.id, 'unit': o.unit_id.unit_code or o.unit_id.name, 'client': o.partner_id.name,
                       'contracted': o.state in ('down_payment', 'sale'),
                       'date': (o.contract_date or o.reservation_date or o.date_order).strftime('%Y-%m-%d')} for o in orders],
            'protection_days': self._param('protection_days', 30),
            'hold_days': self._param('hold_days', 2),
        }

    def _scene(self, broker, project, requests, held, orders):
        """The buildings that have something for this broker. Their other units are blocks without any information."""
        available = self._open_units(broker, project)
        mine = (held.product_id | orders.unit_id).filtered(lambda u: u.re_project_id == project)
        shown = available | mine
        if not shown:
            return None
        asked = requests.filtered(lambda r: r._broker_state() == 'waiting').product_id
        around = self.env['product.template'].sudo().search(Domain([
            ('is_residential', '=', True), ('re_project_id', '=', project.id), ('building_code', 'in', shown.building_code.ids)]))
        zones, closed = [], 0
        for phase, zone_units in (around | shown).sorted('id').grouped('phase_no').items():
            buildings = []
            for building, members in zone_units.grouped('building_code').items():
                floors = members.grouped('floor')
                rows = []
                for floor in sorted(floors, key=lambda f: f.id or 0):
                    units = []
                    for unit in floors[floor]:
                        if unit in shown:
                            state = MINE if unit in mine else ASKED if unit in asked else OPEN
                            units.append(self._unit_facts(unit, state))
                        else:
                            closed += 1
                            units.append({'id': -closed, 'closed': True, 'state': 3, 'price': 0, 'area': 0, 'type': '', 'code': ''})
                    rows.append({'name': floor.name or '', 'units': units})
                buildings.append({'id': building.id, 'name': building.code or '', 'floors': rows})
            zones.append({'name': phase.name or '', 'buildings': buildings})
        return {'project': project.name, 'project_id': project.id, 'zones': zones, 'known': [], 'hidden': 0,
                'today': fields.Date.context_today(self).isoformat()}

    def _unit_facts(self, unit, state):
        quotes = [self._quote(unit, plan) for plan in self._plans(unit)]
        monthly = [q['monthly'] for q in quotes if q['monthly']]
        return {
            'id': unit.id, 'code': unit.unit_code or unit.name, 'state': state, 'price': unit.list_price,
            'area': unit.total_Area, 'type': unit.unit_type_id.display_name or '', 'rooms': (unit.room or '').strip(),
            'baths': unit.bathrooms, 'finishing': unit.finishing_type_id.name or '',
            'delivery': unit.delivery_date and unit.delivery_date.isoformat(),
            'monthly': min(monthly) if monthly else 0,
            'plans': [{key: q[key] for key in ('id', 'down', 'monthly', 'months', 'total')} for q in quotes],
        }

    # ── payment plans ────────────────────────────────────────────────
    def _plans(self, unit):
        return (unit.payment_plan_id | unit.payment_plan_ids).filtered('payment_line_ids')

    def _quote(self, unit, plan):
        """The plan applied on the unit with the very method that fills an offer, so that both give the same figures."""
        base_price = unit.price_before_discount
        currency = self.env.company.sudo().currency_id
        discount = plan.discount_amount if plan.discount_type == 'amount' else base_price * plan.discount_percentage / 100
        total = unit.list_price - currency.round(discount)
        offer = self.env['sale.order'].sudo().new({'unit_id': unit.id})
        rows, down, monthly, months = [], 0.0, 0.0, 0
        for line in plan.payment_line_ids:
            values = offer._prepare_plan_line(line, total, unit.name)
            count, each = values['no_of_installements'], values['unit_price']
            every = line.value if line.schedule_period == 'month' else line.value / 30
            if line.pay_type in ('contracting', 'reservation'):
                down += each * count
            elif line.pay_type == 'installment' and every:
                monthly = max(monthly, each / every)
                months = max(months, round(every * count))
            rows.append({'type': line.pay_type, 'count': count, 'every': line.value, 'period': line.schedule_period or 'month',
                         'each': currency.round(each), 'percentage': line.percentage, 'total': currency.round(each * count)})
        return {
            'id': plan.id, 'name': plan.name, 'price': total, 'discount': currency.round(discount), 'rows': rows,
            'down': currency.round(down), 'monthly': currency.round(monthly), 'months': months,
            'total': currency.round(sum(row['total'] for row in rows)),
        }

    def _visible_unit(self, broker, unit_id):
        """The unit when this broker may see it now, else an error that does not say whether it exists."""
        unit = self.env['product.template'].sudo().browse(int(unit_id)).exists()
        mine = self._requests(broker).filtered(lambda r: r._broker_state() == 'held').product_id | self._orders(broker).unit_id
        if not unit or (unit not in mine and unit not in self._open_units(broker, unit.re_project_id)):
            raise UserError(_("This unit is no longer available. Choose another one."))
        return unit

    def _get_unit(self, broker, unit_id):
        unit = self._visible_unit(broker, unit_id)
        photos = [f'/broker/photo/unit/{image.id}' for image in unit.image_ids]
        photos += [f'/broker/photo/project/{image.id}' for image in unit.re_project_id.image_ids]
        return {
            'id': unit.id,
            'plans': [self._quote(unit, plan) for plan in self._plans(unit)],
            'extras': [{'name': extra.name.name, 'price': extra.price}
                       for extra in unit.product_utility_ids.filtered(lambda u: not u.included_price)],
            'photos': photos,
            'map_url': unit.re_project_id.map_url if (unit.re_project_id.map_url or '').startswith('https://') else False,
        }

    def _get_photo(self, broker, kind, image_id):
        if kind == 'unit':
            image = self.env['product.image'].sudo().browse(image_id).exists()
            return self._visible_unit(broker, image.product_id.id) and image if image else None
        image = self.env['project.image'].sudo().browse(image_id).exists()
        return image if image and image.project_id in self.env['broker.opening']._open_to(broker).project_id else None

    # ── clients ──────────────────────────────────────────────────────
    def _clients(self, broker):
        today = fields.Date.context_today(self)
        leads = self.env['crm.lead'].sudo().with_context(active_test=False).search(
            [('broker_id', 'in', broker.ids), ('broker_portal', '=', True)], order='id desc', limit=500)
        rows = []
        for lead in leads:
            left = (lead.broker_protected_until - today).days if lead.broker_protected_until else -1
            rows.append({
                'id': lead.id, 'name': lead.contact_name or lead.name, 'phone': lead.phone or lead.mobile or '',
                'project': lead.project_id.name or '', 'date': fields.Date.to_string(lead.create_date.date()),
                'until': fields.Date.to_string(lead.broker_protected_until) if lead.broker_protected_until else False,
                'left': max(left, 0),
                'state': 'closed' if not lead.active else 'won' if lead.stage_id.is_won else 'protected' if left >= 0 else 'expired',
            })
        return rows

    def _request_rows(self, requests):
        rows = []
        for request in requests.sorted('id', reverse=True)[:200]:
            state, unit = request._broker_state(), request.product_id
            rows.append({
                'id': request.id, 'unit_id': unit.id, 'unit': unit.unit_code or unit.name, 
                # a client who moved to another broker is no longer shown to this one
                'client': request.lead_id.contact_name or '' if request.lead_id.broker_id == request.broker_id else '',
                'state': state, 'date': fields.Date.to_string(request.create_date.date()),
                'until': fields.Date.to_string(unit.hold_date + relativedelta(days=max(request.hold_days, 1)))
                if state == 'held' and unit.hold_date else False,
            })
        return rows

    def _known_client(self, broker, key):
        """(the client on file with this phone, may this broker have it).

        The company keeps one lead for each number: a client whose protection is over moves to the next broker.
        """
        found, today = ('phone_keys', 'like', f'|{key}|'), fields.Date.context_today(self)
        leads = self.env['crm.lead'].sudo().search([found])
        for lead in leads - leads.filtered(lambda l: l.broker_id == broker):
            if not lead.broker_id or not lead.broker_protected_until or lead.broker_protected_until >= today:
                return lead, False
            requests = self.env['product.request'].sudo().search([('lead_id', '=', lead.id)])
            if any(request._broker_state() in ('waiting', 'held') for request in requests):
                return lead, False
        partners = self.env['res.partner'].sudo().with_context(active_test=False).search([found])
        known = leads.partner_id | leads.partner_id.commercial_partner_id
        if partners - known or self.env['sale.order'].sudo().search_count([
                ('partner_id', 'child_of', known.ids), ('unit_id', '!=', False),
                ('state', 'in', HOLDING_STATES), ('broker_id', '!=', broker.id)], limit=1):
            return leads[:1], False
        return leads[:1], True

    def _register_client(self, broker, person, values):
        def text(name, size):
            return str(values.get(name) or '').strip()[:size]

        name, phone, note = text('name', 80), text('phone', 25), text('note', 1000)
        key = phone_key(phone)
        if len(name) < 3:
            raise UserError(_("Write the name of the client."))
        if not key:
            raise UserError(_("Write a correct phone number."))
        # two brokers registering one client at the same moment: the second one waits here
        self.env.cr.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f'newsky_broker_{key}',))
        Lead = self.env['crm.lead'].sudo()
        mine = Lead.search([('phone_keys', 'like', f'|{key}|'), ('broker_id', '=', broker.id), ('broker_portal', '=', True)], limit=1)
        today = fields.Date.context_today(self)
        if mine and mine.broker_protected_until and mine.broker_protected_until >= today:
            raise UserError(_("%s is already on your list.", mine.contact_name or mine.name))
        lead, free = self._known_client(broker, key)
        if not free:
            # one answer for every case: it must not say whose client this is
            raise UserError(_("This number is already registered. Ask your contact at the company."))
        if Lead.search_count([('broker_id', '=', broker.id), ('broker_portal', '=', True), (
                'create_date', '>=', fields.Datetime.now() - relativedelta(days=1))]) >= MAX_CLIENTS_A_DAY:
            raise UserError(_("You registered many clients today. Go on tomorrow or call the company."))
        until = today + relativedelta(days=self._param('protection_days', 30))
        unit = self._visible_unit(broker, values['unit_id']) if values.get('unit_id') else self.env['product.template']
        opening = self._opening_of(broker, unit) if unit else self.env['broker.opening']._open_to(broker)[:1]
        manager = opening.user_id or broker.user_id
        details = {
            'name': name, 'contact_name': name, 'type': 'opportunity', 'source': 'indirect',
            'broker_id': broker.id, 'broker_sales_id': person.id if person != broker else False,
            'project_id': (unit.re_project_id or opening.project_id).id, 'unit_id': unit.id,
            'broker_portal': True, 'broker_protected_until': until, 'user_id': manager.id,
        }
        if lead:
            lead.write(details)
            lead.message_post(body=_("Registered again by %s.", broker.display_name))
            if note:
                lead.message_post(body=plaintext2html(note))
        else:
            lead = Lead.with_context(mail_create_nosubscribe=True).create(
                details | {'phone': phone, 'description': plaintext2html(note) if note else False})
        if manager:
            lead.activity_schedule('mail.mail_activity_data_todo', user_id=manager.id,
                                   summary=_("New client from %s", broker.display_name))
        return lead

    # ── hold requests ────────────────────────────────────────────────
    def _request_hold(self, broker, unit_id, lead_id, note=''):
        unit = self._visible_unit(broker, unit_id)
        self.env.cr.execute("SELECT id FROM product_template WHERE id = %s FOR UPDATE", (unit.id,))
        unit.invalidate_recordset(['state', 'customer_id'])
        if unit not in self._open_units(broker, unit.re_project_id):
            raise UserError(_("This unit is no longer available. Choose another one."))
        lead = self.env['crm.lead'].sudo().search([
            ('id', '=', int(lead_id)), ('broker_id', '=', broker.id), ('broker_portal', '=', True)])
        if not lead:
            raise AccessError(_("Choose one of your clients."))
        if not lead.broker_protected_until or lead.broker_protected_until < fields.Date.context_today(self):
            raise UserError(_("The protection of this client is over. Register the client again first."))
        waiting = self._requests(broker).filtered(lambda r: r._broker_state() == 'waiting')
        if unit in waiting.product_id:
            raise UserError(_("You already asked for this unit. Wait for the answer of the company."))
        if len(waiting) >= self._param('max_requests', 5):
            raise UserError(_("Too many of your requests are waiting for an answer."))
        manager = self._opening_of(broker, unit).user_id or lead.user_id or broker.user_id
        request = self.env['product.request'].sudo().create({
            'product_id': unit.id, 'lead_id': lead.id, 'broker_id': broker.id, 'customer_id': lead.partner_id.id,
            'sales_person_id': manager.id, 'hold_days': self._param('hold_days', 2),
            'hold_reason': str(note or '').strip()[:1000] or _("Asked by %s on the broker portal", broker.display_name),
        })
        lead.unit_id = unit
        for user in manager or self._approvers():
            request.activity_schedule('mail.mail_activity_data_todo', user_id=user.id, summary=_(
                "%(broker)s asks to hold %(unit)s", broker=broker.display_name, unit=unit.name))
        return request

    def _approvers(self):
        group = self.env.ref('real_estate_security.group_manager')
        return self.env['res.users'].sudo().search([('share', '=', False), ('all_group_ids', 'in', group.ids)], limit=10)

    def _cancel_request(self, broker, request_id):
        request = self._requests(broker).filtered(lambda r: r.id == int(request_id) and r._broker_state() == 'waiting')
        if not request:
            raise UserError(_("This request was already answered."))
        request.write({'state': 'reject', 'active': False})
        request.message_post(body=_("Withdrawn by the broker."))
        request.activity_unlink(['mail.mail_activity_data_todo'])
