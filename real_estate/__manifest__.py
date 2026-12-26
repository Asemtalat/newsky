# -*- coding: utf-8 -*-
{
    'name': "Real Estate",
    'sequence': 1,

    'summary': """ This module manage realestate full cycle...
          """,

    'description': """ This module manage realestate full cycle.
       """,

    'author': "Octa-Tech",
    'website': '',

    # Categories can be used to filter modules in modules listing
    # Check https://github.com/odoo/odoo/blob/master/odoo/addons/base/module/module_data.xml
    # for the full list
    'category': 'Uncategorized',
    'version': '19.0.1.2.0',
    'license': 'LGPL-3',

    # any module necessary for this one to work correctly
    'depends': [
        'web',
        'base',
        'product',
        'sale',
        'account_accountant',
        'account',
        'account_payment',
        'crm',
        'sale_management',
        'sale_crm',
        'realestate_project',
        'payment_analytic_account',
        'project_phase_building_floor',
        'analytic',
        'utm',
        'partner_custom',
        'sales_team',
        'real_estate_security',
        'web_notify'
    ],

    # always loaded
    'data': [
        'security/discount_security.xml',
        'security/realestate_security.xml',
        'security/accounting_security.xml',
        'security/ir.model.access.csv',
        'views/account_account.xml',
        'views/account_invoice.xml',
        'views/crm_lead.xml',
        'views/project_category.xml',
        'views/unit_type.xml',
        'views/attached_area.xml',
        'views/sale_report_templates.xml',
        'views/payment_plan.xml',
        'views/product_template.xml',
        'views/sale_order.xml',
        'views/automated_function.xml',
        'views/image_preview.xml',
        'views/account_payment.xml',
        'views/res_partner.xml',
        'views/crm_team.xml',
        'views/privilege.xml',
        'views/utility.xml',
        'views/project_inherit.xml',
        'views/product_area_building_views.xml',
        'wizard/unit_update.xml',
        'wizard/reserve_request_wizard.xml',
        'wizard/offer_discount_request.xml',
        'data/sequence.xml',
        'data/reservation_method.xml',
        'views/users.xml',
        'views/project.xml',
        'views/phase.xml',
        'views/eoi_request.xml',
        'views/utm.xml',
        'views/attach.xml',
        'reports/reservation_temp.xml',
        'wizard/update_price_wizard.xml',
        'views/product_history.xml',
        'views/layers.xml',
        'views/overview.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'real_estate/static/src/overview/**/*',
        ],
    },
    'images': [
        'static/description/icon.png'
    ],
    # only loaded in demonstration mode
    'demo': [
        # 'demo/demo.xml',
    ],
}
