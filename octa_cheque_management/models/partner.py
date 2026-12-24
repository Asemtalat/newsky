# -*- coding: utf-8 -*-
"""أزرار الشيكات على بطاقة العميل / المورد (عدّادات وفتح القوائم وإنشاء محضر استلام)."""
from odoo import api, fields, models, _


class ResPartner(models.Model):
    _inherit = 'res.partner'

    octa_cheque_in_count = fields.Integer(string='Incoming Cheques', compute='_compute_octa_cheque_counts')
    octa_cheque_out_count = fields.Integer(string='Outgoing Cheques', compute='_compute_octa_cheque_counts')
    octa_endorsement_count = fields.Integer(string='Endorsements', compute='_compute_octa_cheque_counts')
    octa_cheque_open_count = fields.Integer(string='Open Cheques', compute='_compute_octa_cheque_counts')
    octa_cheque_collected_count = fields.Integer(string='Collected Cheques', compute='_compute_octa_cheque_counts')
    octa_cheque_rejected_count = fields.Integer(string='Rejected Cheques', compute='_compute_octa_cheque_counts')
    octa_cheque_endorsed_count = fields.Integer(string='Endorsed Cheques', compute='_compute_octa_cheque_counts')

    @api.depends_context('uid', 'allowed_company_ids')
    def _compute_octa_cheque_counts(self):
        Cheque = self.env['octa.cheque']
        Endorse = self.env['octa.cheque.endorsement']
        can_cheque = Cheque.has_access('read')
        can_endorse = Endorse.has_access('read')
        for partner in self:
            partner.octa_cheque_in_count = Cheque.search_count(
                [('partner_id', 'child_of', partner.id), ('direction', '=', 'in')]) if can_cheque and partner.id else 0
            partner.octa_cheque_out_count = Cheque.search_count(
                [('partner_id', 'child_of', partner.id), ('direction', '=', 'out')]) if can_cheque and partner.id else 0
            partner.octa_endorsement_count = Endorse.search_count(
                [('supplier_id', 'child_of', partner.id)]) if can_endorse and partner.id else 0
            for key in Cheque.STATUS_BUCKETS:
                partner['octa_cheque_%s_count' % key] = Cheque.search_count(
                    [('partner_id', 'child_of', partner.id)] + Cheque._status_bucket_domain(key)
                ) if can_cheque and partner.id else 0

    def action_octa_open_cheques(self):
        self.ensure_one()
        direction = self.env.context.get('octa_direction', 'in')
        title = _('Incoming Cheques — %s', self.display_name) if direction == 'in' \
            else _('Outgoing Cheques — %s', self.display_name)
        return {
            'type': 'ir.actions.act_window', 'name': title, 'res_model': 'octa.cheque',
            'view_mode': 'list,form', 'views': [(False, 'list'), (False, 'form')],
            'domain': [('partner_id', 'child_of', self.id), ('direction', '=', direction)],
            'context': {'default_partner_id': self.id, 'default_direction': direction},
        }

    def action_octa_open_cheques_bucket(self):
        """شيكات العميل الواردة حسب الحالة (قائمة / محصّلة / مرفوضة / مظهَّرة) من أزرار بطاقته."""
        self.ensure_one()
        Cheque = self.env['octa.cheque']
        Cheque.check_access('read')
        bucket = self.env.context.get('octa_bucket')
        domain = Cheque._status_bucket_domain(bucket)
        return {
            'type': 'ir.actions.act_window',
            'name': _('Cheques %(b)s — %(p)s', b=Cheque._status_bucket_label(bucket), p=self.display_name),
            'res_model': 'octa.cheque', 'view_mode': 'list,form', 'views': [(False, 'list'), (False, 'form')],
            'domain': [('partner_id', 'child_of', self.id)] + domain,
            'context': {'default_partner_id': self.id, 'default_direction': 'in'},
        }

    def action_octa_open_endorsements(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Endorsements — %s', self.display_name),
            'res_model': 'octa.cheque.endorsement', 'view_mode': 'list,form',
            'views': [(False, 'list'), (False, 'form')],
            'domain': [('supplier_id', 'child_of', self.id)],
            'context': {'create': False},
        }

    def action_octa_new_receipt_batch(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Cheque Receipt'),
            'res_model': 'octa.cheque.receipt.batch', 'view_mode': 'form', 'views': [(False, 'form')],
            'context': {'default_partner_id': self.commercial_partner_id.id},
        }

    def action_octa_open_statement(self):
        """يفتح معالج الكشوف مضبوطًا على هذا الشريك (عميل أو مورد حسب تعاملاته)."""
        self.ensure_one()
        partner = self.commercial_partner_id
        kind = 'supplier' if partner.supplier_rank and not partner.customer_rank else 'customer'
        Ob = self.env['octa.cheque.obligation']
        if Ob.has_access('read'):
            # التعاملات الفعلية أصدق من تصنيف الشريك: التزامات دائنة فقط = مورد، ومدينة فقط = عميل
            base = [('partner_id.commercial_partner_id', '=', partner.id)]
            has_rec = Ob.search_count(base + [('direction', '=', 'receivable')], limit=1)
            has_pay = Ob.search_count(base + [('direction', '=', 'payable')], limit=1)
            if has_pay and not has_rec:
                kind = 'supplier'
            elif has_rec and not has_pay:
                kind = 'customer'
        return {
            'type': 'ir.actions.act_window', 'name': _('Cheque Statement — %s', partner.display_name),
            'res_model': 'octa.cheque.report.wizard', 'view_mode': 'form', 'views': [(False, 'form')],
            'target': 'new', 'context': {'default_partner_id': partner.id, 'default_kind': kind},
        }
