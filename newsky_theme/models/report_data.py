from odoo import _, fields, models
from odoo.addons.octa_cheque_management.models.common import join_list


def pay_type_labels(env):
    """Names of the installment types on the documents, in the user's language."""
    _ = env._
    return {
        'reservation': _('Reservation Payment'),
        'contracting': _('Contracting Payment'),
        'installment': _('Installment'),
        'delivery': _('Delivery Payment'),
        'maintenance': _('Maintenance'),
        'eoi': _('Expression of Interest'),
        'waiver': _('Waiver Fees'),
        'penalties': _('Late Penalty'),
    }


class ResPartner(models.Model):
    _inherit = 'res.partner'

    def _ns_national_id(self):
        return self.partner_national_id or self.per_id or self.national_no or ''

    def _ns_address(self):
        return join_list(
            self.env, [part for part in (self.street, self.street2, self.city, self.country_id.name) if part])


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def _ns_pay_type(self, pay_type):
        return pay_type_labels(self.env).get(pay_type, '')

    def _ns_schedule(self):
        """Payment schedule of the contract with what was collected on each installment.

        sudo: a salesperson prints the schedule of their contract without access to the invoices.
        """
        self.ensure_one()
        today = fields.Date.context_today(self)
        rows = []
        labels = pay_type_labels(self.env)
        statuses = {'paid': _('Settled'), 'late': _('Late'), 'partial': _('Partially Paid'), 'next': _('Upcoming')}
        for line in self.order_line.filtered(lambda l: not l.display_type).sorted(
                lambda l: (l.start_date or fields.Date.from_string('9999-12-31'), l.id)):
            invoice = line.sudo().install_inv_id
            amount = line.price_total
            open_invoice = invoice.state == 'posted'
            paid = amount - amount * invoice.amount_residual / invoice.amount_total \
                if open_invoice and invoice.amount_total else 0
            paid = self.currency_id.round(paid)
            due = line.start_date
            if open_invoice and self.currency_id.is_zero(amount - paid):
                status = 'paid'
            elif due and due < today:
                status = 'late'
            elif paid:
                status = 'partial'
            else:
                status = 'next'
            label = labels.get(line.pay_type, line.name)
            if line.pay_type == 'installment' and line.install_seq:
                label = f'{label} {line.install_seq}'
            count = line.no_of_installements or 1
            rows.append({
                'label': label, 'utility': line.product_utility_ids.name.name or '', 'count': count, 'due': due,
                'percentage': line.percentage, 'amount': amount, 'paid': paid, 'residual': amount - paid,
                'status': status, 'status_label': statuses[status],
            })
        return rows

    def _ns_unallocated_payments(self):
        """Collected from the customer on this contract but not matched with an installment yet."""
        self.ensure_one()
        total = 0
        for payment in self.env['account.payment'].sudo().search([
                ('so_id', '=', self.id), ('payment_type', '=', 'inbound'), ('state', 'in', ('in_process', 'paid'))]):
            if payment.move_id:
                lines = payment.move_id.line_ids.filtered(lambda l: l.account_id == payment.destination_account_id)
                total += -sum(lines.mapped('amount_residual_currency'))
            elif not payment.invoice_ids:
                total += payment.amount
        return total


class AccountMove(models.Model):
    _inherit = 'account.move'

    def _get_name_invoice_report(self):
        self.ensure_one()
        if self.unit_id and self.move_type in ('out_invoice', 'out_refund'):
            return 'newsky_theme.invoice_document'
        return super()._get_name_invoice_report()

    def _ns_title(self):
        if self.move_type == 'out_refund':
            return _('Credit Note')
        if self.utility_invoice:
            return _('Utility Invoice')
        label = pay_type_labels(self.env).get(self.pay_type)
        if self.pay_type == 'penalties' and not self.origin_move_id:
            label = _('Cancellation Penalty')
        if self.pay_type == 'installment' and self.install_seq:
            label = _('Installment %s', self.install_seq)
        return _('%s Invoice', label) if label else _('Invoice')

    def _ns_draft(self):
        return _('Draft')

    def _ns_line_label(self, line):
        """Description of a line with the installment type in the reader's language.

        The line itself keeps the text it was created with ("contract / customer / Installment").
        """
        name = line.name or line.product_id.display_name or ''
        head, sep, last = name.rpartition(' / ')
        for code, _name in self.env['res.lang'].get_installed():
            for key, label in self.sale_order.with_context(lang=code)._installment_type_labels().items():
                if label == last:
                    return head + sep + self.sale_order._installment_type_labels()[key]
        return name


class AccountPayment(models.Model):
    _inherit = 'account.payment'

    def _ns_title(self):
        return _('Receipt Voucher') if self.payment_type == 'inbound' else _('Payment Voucher')

    def _ns_draft(self):
        return _('Draft')

    def _ns_pay_type(self):
        return pay_type_labels(self.env).get(self.pay_type, '')


class IrActionsReport(models.Model):
    _inherit = 'ir.actions.report'

    def _prepare_html(self, html, report_model=False):
        """The header of the NewSky documents is lower than the standard one: do not leave a gap below it.

        The orders and invoices share their report with the ordinary (non unit) ones, so the paper format
        of the report cannot be changed for all of them.
        """
        bodies, res_ids, header, footer, paper_args = super()._prepare_html(html, report_model=report_model)
        if bodies and all('article ns-doc' in body for body in bodies):
            paper = self.env.ref('newsky_theme.paperformat_newsky', raise_if_not_found=False)
            if paper:
                paper_args = {
                    'data-report-margin-top': paper.margin_top,
                    'data-report-margin-bottom': paper.margin_bottom,
                    'data-report-header-spacing': paper.header_spacing,
                    'data-report-dpi': paper.dpi,
                    **paper_args,
                }
        return bodies, res_ids, header, footer, paper_args
