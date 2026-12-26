{
    'name': 'NewSky Real Estate Dashboard',
    'summary': 'Live 3D dashboard of the projects, units, contracts, collections, cheques and sales pipeline',
    'version': '19.0.3.0.0',
    'category': 'Hidden',
    'author': 'OCTA TECH',
    'license': 'LGPL-3',
    'depends': ['newsky_theme', 'customers_care', 'real_estate_crm'],
    'data': [
        'views/menus.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'newsky_dashboard/static/src/loader.js',
        ],
        # fetched when the dashboard is opened
        'newsky_dashboard.assets_dashboard': [
            ('include', 'web._assets_helpers'),
            ('include', 'web._assets_backend_helpers'),
            'web/static/src/scss/pre_variables.scss',
            'web/static/lib/bootstrap/scss/_variables.scss',
            'web/static/lib/bootstrap/scss/_variables-dark.scss',
            'web/static/lib/bootstrap/scss/_maps.scss',
            'newsky_dashboard/static/src/scss/dashboard.scss',
            'newsky_dashboard/static/src/js/*.js',
            'newsky_dashboard/static/src/xml/dashboard.xml',
        ],
    },
    'installable': True,
}
