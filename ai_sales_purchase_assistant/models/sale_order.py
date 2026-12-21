from odoo import _, api, fields, models


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    aisp_segment = fields.Selection(related='partner_id.commercial_partner_id.aisp_segment',
                                    string='Customer Segment')
    aisp_churn_risk = fields.Float(related='partner_id.commercial_partner_id.aisp_churn_risk',
                                   string='Churn Risk %')
    aisp_payment_risk = fields.Selection(related='partner_id.commercial_partner_id.aisp_payment_risk',
                                         string='Payment Risk')
    aisp_overdue_amount = fields.Float(related='partner_id.commercial_partner_id.aisp_overdue_amount',
                                       string='Customer Overdue')
    aisp_suggestion_count = fields.Integer('AI Suggestions', compute='_compute_aisp_suggestion_count')

    @api.depends('order_line.product_id', 'company_id')
    def _compute_aisp_suggestion_count(self):
        Affinity = self.env['aisp.product.affinity']
        for order in self:
            products = order.order_line.product_id
            order.aisp_suggestion_count = len(Affinity.suggest_for_products(
                products, company=order.company_id)) if products else 0

    def action_aisp_upsell(self):
        self.ensure_one()
        wizard = self.env['aisp.upsell.wizard'].create({'order_id': self.id})
        wizard._load_suggestions()
        return {
            'type': 'ir.actions.act_window',
            'name': _('AI Cross-sell Suggestions'),
            'res_model': 'aisp.upsell.wizard',
            'res_id': wizard.id,
            'view_mode': 'form',
            'target': 'new',
        }

    def action_aisp_followup_email(self):
        self.ensure_one()
        return self.env['aisp.text.wizard'].open_for(self, 'email')
