from datetime import timedelta

from odoo import _, api, fields, models


class PurchaseOrderLine(models.Model):
    _inherit = 'purchase.order.line'

    aisp_hist_price = fields.Monetary('Historical Avg. Price', compute='_compute_aisp_price_check', store=True,
                                      help='Average unit price paid for this product over the last 12 months, '
                                           'in this order\'s currency.')
    aisp_price_deviation = fields.Float('Price Deviation %', compute='_compute_aisp_price_check', store=True,
                                        digits=(16, 1))
    aisp_price_alert = fields.Boolean('Price Alert', compute='_compute_aisp_price_check', store=True)

    @api.depends('product_id', 'price_unit', 'currency_id', 'product_uom_id')
    def _compute_aisp_price_check(self):
        threshold = float(self.env['ir.config_parameter'].sudo().get_param(
            'ai_sales_purchase_assistant.price_alert_pct', 15) or 15)
        since = fields.Datetime.now() - timedelta(days=365)
        for line in self:
            line.aisp_hist_price = 0.0
            line.aisp_price_deviation = 0.0
            line.aisp_price_alert = False
            if not line.product_id or line.display_type or not line.price_unit:
                continue
            domain = [
                ('product_id', '=', line.product_id.id), ('order_id.state', '=', 'purchase'),
                ('order_id.date_order', '>=', since), ('product_qty', '>', 0),
                ('company_id', '=', (line.company_id or self.env.company).id),
            ]
            if isinstance(line.id, int):
                domain.append(('id', '!=', line.id))
            history = self.sudo().search(domain, limit=200, order='id desc')
            if not history:
                continue
            company = line.company_id or self.env.company
            currency = line.currency_id or company.currency_id
            total_qty, total_value = 0.0, 0.0
            for h in history:
                unit = h.price_subtotal / h.product_qty
                if h.product_uom_id != h.product_id.uom_id:
                    unit = h.product_uom_id._compute_price(unit, h.product_id.uom_id)
                unit = h.currency_id._convert(unit, currency, company, h.order_id.date_order.date())
                total_qty += h.product_qty
                total_value += unit * h.product_qty
            avg = total_value / total_qty if total_qty else 0.0
            if line.product_uom_id and line.product_uom_id != line.product_id.uom_id:
                avg = line.product_id.uom_id._compute_price(avg, line.product_uom_id)
            line.aisp_hist_price = avg
            if avg:
                line.aisp_price_deviation = (line.price_unit - avg) / avg * 100.0
                line.aisp_price_alert = line.aisp_price_deviation > threshold


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    aisp_vendor_grade = fields.Selection(related='partner_id.commercial_partner_id.aisp_vendor_grade',
                                         string='Vendor Grade')
    aisp_vendor_score = fields.Float(related='partner_id.commercial_partner_id.aisp_vendor_score',
                                     string='Vendor Score')
    aisp_price_alert_count = fields.Integer('Price Alerts', compute='_compute_aisp_price_alert_count')

    @api.depends('order_line.aisp_price_alert')
    def _compute_aisp_price_alert_count(self):
        for order in self:
            order.aisp_price_alert_count = len(order.order_line.filtered('aisp_price_alert'))

    def action_aisp_cheaper_vendors(self):
        self.ensure_one()
        products = self.order_line.product_id
        return {
            'type': 'ir.actions.act_window',
            'name': _('Vendor Prices for these Products'),
            'res_model': 'product.supplierinfo',
            'view_mode': 'list,form',
            'domain': [('product_tmpl_id', 'in', products.product_tmpl_id.ids)],
            'context': {'search_default_groupby_product': 1},
        }
