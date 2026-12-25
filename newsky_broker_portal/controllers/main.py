from werkzeug.exceptions import NotFound

from odoo import _, http
from odoo.exceptions import AccessError
from odoo.http import request

from odoo.addons.portal.controllers.portal import CustomerPortal
from odoo.addons.portal.controllers.web import Home

# whoever opens units to the brokers may check what they see
PREVIEW_GROUPS = ('real_estate_security.group_manager', 'real_estate_security.group_sales_team_manager_menu')


class BrokerHome(Home):

    def _login_redirect(self, uid, redirect=None):
        user = request.env['res.users'].sudo().browse(uid)
        if not redirect and user.share and user._broker():
            redirect = '/broker'
        return super()._login_redirect(uid, redirect=redirect)


class BrokerPortalHome(CustomerPortal):

    def _prepare_portal_layout_values(self):
        return super()._prepare_portal_layout_values() | {'is_broker': bool(request.env.user._broker())}


class BrokerPortal(http.Controller):
    """The only door of the brokers. The broker always comes from the connected user, never from the request."""

    def _who(self, preview=None):
        """(broker, is it a preview). A preview is for the managers and changes nothing."""
        user = request.env.user
        if preview is not None and user._is_internal() and any(user.has_group(group) for group in PREVIEW_GROUPS):
            broker = request.env['res.partner'].sudo().browse(int(preview)).exists()
            return broker if broker.broker else request.env['res.partner'], True
        return user._broker() if user.share else request.env['res.partner'], False

    def _broker(self, preview=None, change=False):
        broker, is_preview = self._who(preview)
        if is_preview and change:
            raise AccessError(_("This is a preview: only the broker can do this."))
        if not broker and not is_preview:
            raise AccessError(_("This page is for brokers."))
        return broker

    @property
    def _portal(self):
        return request.env['broker.portal']

    @http.route('/broker', type='http', auth='user', methods=['GET'])
    def broker(self, preview=None, project=None, **kw):
        preview = preview if preview is None or str(preview).isdigit() else None
        broker, is_preview = self._who(preview)
        if not broker and not is_preview:
            return request.redirect('/my' if request.env.user.share else '/odoo')
        lang = request.env['res.lang']._lang_get(request.env.user.lang or request.env.lang)
        languages = request.env['res.lang'].sudo().get_installed()
        response = request.render('newsky_broker_portal.broker_app', {
            'rtl': lang.direction == 'rtl',
            'props': {
                'preview': int(preview) if is_preview else False,
                'project': int(project) if str(project or '').isdigit() else False,
                'languages': [{'code': code, 'name': name.split(' / ')[-1].split(' (')[0], 'current': code == lang.code} for code, name in languages],
            },
            'html_data': {'lang': lang.code.replace('_', '-'), 'dir': lang.direction},
        })
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        return response

    @http.route('/broker/data', type='jsonrpc', auth='user')
    def data(self, project_id=None, preview=None):
        return self._portal._get_data(self._broker(preview), int(project_id or 0))

    @http.route('/broker/unit', type='jsonrpc', auth='user')
    def unit(self, unit_id, preview=None):
        return self._portal._get_unit(self._broker(preview), unit_id)

    @http.route('/broker/client', type='jsonrpc', auth='user')
    def client(self, values, preview=None):
        broker = self._broker(preview, change=True)
        lead = self._portal._register_client(broker, request.env.user.sudo().partner_id, values)
        return {'id': lead.id, 'clients': self._portal._clients(broker)}

    @http.route('/broker/hold', type='jsonrpc', auth='user')
    def hold(self, unit_id, lead_id, note='', preview=None):
        self._portal._request_hold(self._broker(preview, change=True), unit_id, lead_id, note)
        return True

    @http.route('/broker/hold/cancel', type='jsonrpc', auth='user')
    def hold_cancel(self, request_id, preview=None):
        self._portal._cancel_request(self._broker(preview, change=True), request_id)
        return True

    @http.route('/broker/lang', type='jsonrpc', auth='user')
    def lang(self, code):
        """The language of the user himself."""
        if code in dict(request.env['res.lang'].sudo().get_installed()):
            request.env.user.sudo().lang = code
        return True

    @http.route('/broker/photo/<any(unit,project):kind>/<int:image_id>', type='http', auth='user', methods=['GET'])
    def photo(self, kind, image_id, preview=None, **kw):
        preview = preview if str(preview or '').isdigit() else None
        image = self._portal._get_photo(self._broker(preview), kind, image_id)
        if not image:
            raise NotFound()
        return request.env['ir.binary'].sudo()._get_image_stream_from(image, 'image', width=1280, height=960).get_response()
