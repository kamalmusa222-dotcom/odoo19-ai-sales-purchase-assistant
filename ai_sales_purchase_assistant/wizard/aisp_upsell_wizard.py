from odoo import _, api, fields, models
from odoo.exceptions import UserError


class AispUpsellWizard(models.TransientModel):
    _name = 'aisp.upsell.wizard'
    _description = 'AI Cross-sell Suggestions'

    order_id = fields.Many2one('sale.order', required=True, ondelete='cascade')
    line_ids = fields.One2many('aisp.upsell.wizard.line', 'wizard_id', 'Suggestions')
    has_suggestions = fields.Boolean(compute='_compute_has_suggestions')

    @api.depends('line_ids')
    def _compute_has_suggestions(self):
        for wiz in self:
            wiz.has_suggestions = bool(wiz.line_ids)

    def _load_suggestions(self):
        self.ensure_one()
        order = self.order_id
        products = order.order_line.product_id
        suggestions = self.env['aisp.product.affinity'].suggest_for_products(
            products, limit=8, company=order.company_id) if products else []
        if not suggestions:
            # no basket rules: fall back to the customer's own best sellers not yet on the order
            rows = self.env['sale.report']._read_group(
                [('commercial_partner_id', '=', order.partner_id.commercial_partner_id.id), ('state', '=', 'sale'),
                 ('product_id', 'not in', products.ids)],
                ['product_id'], ['product_uom_qty:sum'], order='product_uom_qty:sum desc', limit=5)
            self.line_ids = [fields.Command.create({
                'product_id': p.id, 'reason': _('This customer bought it before (%s units)', round(q, 2)),
                'quantity': 1.0}) for p, q in rows if p and p.sale_ok]
            return
        self.line_ids = [fields.Command.create({
            'product_id': product.id,
            'confidence': confidence,
            'lift': lift,
            'reason': _('%(pct)s%% of customers who bought %(src)s also bought it',
                        pct=round(confidence), src=source.display_name),
            'quantity': 1.0,
        }) for product, confidence, lift, source in suggestions]

    def action_add(self):
        self.ensure_one()
        selected = self.line_ids.filtered('selected')
        if not selected:
            raise UserError(_('Tick the products to add.'))
        if self.order_id.state not in ('draft', 'sent'):
            raise UserError(_('Products can only be added to a quotation.'))
        self.order_id.write({'order_line': [fields.Command.create({
            'product_id': line.product_id.id, 'product_uom_qty': line.quantity}) for line in selected]})
        return {'type': 'ir.actions.act_window_close'}


class AispUpsellWizardLine(models.TransientModel):
    _name = 'aisp.upsell.wizard.line'
    _description = 'AI Cross-sell Suggestion'

    wizard_id = fields.Many2one('aisp.upsell.wizard', required=True, ondelete='cascade')
    selected = fields.Boolean('Add')
    product_id = fields.Many2one('product.product', required=True)
    price = fields.Float(related='product_id.lst_price', string='Price')
    quantity = fields.Float(default=1.0, digits='Product Unit')
    confidence = fields.Float('Confidence %', digits=(16, 0))
    lift = fields.Float(digits=(16, 2))
    reason = fields.Char()
