from . import models


def post_init_hook(env):
    """Give the standard documents (bills, purchase orders...) the same colours, unless they were already chosen."""
    for company in env['res.company'].search([('primary_color', '=', False), ('secondary_color', '=', False)]):
        company.write({
            'primary_color': '#0F2F57',
            'secondary_color': '#1F7FBF',
        })
