# -*- coding: utf-8 -*-
{
    'name': "Lead Assign",
    'sequence': 1,

    'summary': """ this module manage lead assigning to salesperson
      """,

    'description': """
        Long description of module's purpose
    """,

    'author': "Archer Solutions",
    'website': 'www.archer.solutions',
    

    # Categories can be used to filter modules in modules listing
    # Check https://github.com/odoo/odoo/blob/master/odoo/addons/base/module/module_data.xml
    # for the full list
    'category': 'Uncategorized',
    'version': '19.0.1.0.0',
    'license': 'LGPL-3',

    # any module necessary for this one to work correctly
    'depends': ['base',
                'crm',
                'sale_crm'],

    # always loaded
    'data': [
        'security/ir.model.access.csv',
        'views/views.xml',
        'views/crm_stage_view.xml',
    ],
    # only loaded in demonstration mode
    'demo': [
        # 'demo/demo.xml',
    ],
}
