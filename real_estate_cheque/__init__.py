from . import models
from . import wizard


def post_init_hook(env):
    """Contracts signed before the installation get their cheque obligations too."""
    env['sale.order']._cron_re_cheque_sync()
