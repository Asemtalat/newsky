# -*- coding: utf-8 -*-
# from odoo import http


# class ArcherInstallmentPenalty(http.Controller):
#     @http.route('/archer_installment_penalty/archer_installment_penalty', auth='public')
#     def index(self, **kw):
#         return "Hello, world"

#     @http.route('/archer_installment_penalty/archer_installment_penalty/objects', auth='public')
#     def list(self, **kw):
#         return http.request.render('archer_installment_penalty.listing', {
#             'root': '/archer_installment_penalty/archer_installment_penalty',
#             'objects': http.request.env['archer_installment_penalty.archer_installment_penalty'].search([]),
#         })

#     @http.route('/archer_installment_penalty/archer_installment_penalty/objects/<model("archer_installment_penalty.archer_installment_penalty"):obj>', auth='public')
#     def object(self, obj, **kw):
#         return http.request.render('archer_installment_penalty.object', {
#             'object': obj
#         })
