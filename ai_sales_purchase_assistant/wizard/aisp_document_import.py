import base64
import json

from odoo import _, api, fields, models
from odoo.exceptions import UserError

EXTRACT_SYSTEM = """You read vendor quotations, proforma invoices and price lists. Extract exactly what the \
document says; never guess missing values (use an empty string or 0). Quantities and prices are numbers. \
unit_price is the price per unit before tax and without discount; discount is a percentage."""

EXTRACT_SCHEMA = {
    'type': 'object',
    'properties': {
        'vendor_name': {'type': 'string'},
        'vendor_vat': {'type': 'string'},
        'vendor_email': {'type': 'string'},
        'document_number': {'type': 'string'},
        'document_date': {'type': 'string', 'description': 'YYYY-MM-DD or empty'},
        'currency': {'type': 'string', 'description': 'ISO code such as SAR, USD or empty'},
        'lines': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'product_code': {'type': 'string'},
                    'description': {'type': 'string'},
                    'quantity': {'type': 'number'},
                    'unit_price': {'type': 'number'},
                    'discount': {'type': 'number'},
                },
                'required': ['product_code', 'description', 'quantity', 'unit_price', 'discount'],
                'additionalProperties': False,
            },
        },
    },
    'required': ['vendor_name', 'vendor_vat', 'vendor_email', 'document_number', 'document_date', 'currency',
                 'lines'],
    'additionalProperties': False,
}

MIME = {
    'pdf': 'application/pdf', 'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
    'webp': 'image/webp', 'gif': 'image/gif',
}


class AispDocumentImport(models.TransientModel):
    _name = 'aisp.document.import'
    _description = 'AI Vendor Document Reader'

    file = fields.Binary('Document', required=True)
    filename = fields.Char()
    state = fields.Selection([('upload', 'Upload'), ('review', 'Review')], default='upload')
    partner_id = fields.Many2one('res.partner', 'Vendor')
    vendor_name = fields.Char('Vendor on Document', readonly=True)
    partner_ref = fields.Char('Vendor Reference')
    date_document = fields.Date('Document Date')
    currency_id = fields.Many2one('res.currency', default=lambda self: self.env.company.currency_id)
    line_ids = fields.One2many('aisp.document.import.line', 'wizard_id', 'Lines')
    unmatched_count = fields.Integer(compute='_compute_unmatched_count')
    ai_available = fields.Boolean(compute='_compute_ai_available')

    def _compute_ai_available(self):
        available = self.env['aisp.ai.service'].is_available()
        for wiz in self:
            wiz.ai_available = available

    @api.depends('line_ids.product_id')
    def _compute_unmatched_count(self):
        for wiz in self:
            wiz.unmatched_count = len(wiz.line_ids.filtered(lambda l: not l.product_id))

    def _content_block(self):
        ext = (self.filename or '').rsplit('.', 1)[-1].lower()
        mime = MIME.get(ext)
        if not mime:
            raise UserError(_('Upload a PDF or an image (PNG, JPG, WEBP).'))
        data = self.file.decode() if isinstance(self.file, bytes) else self.file
        if len(base64.b64decode(data)) > 25 * 1024 * 1024:
            raise UserError(_('The file is larger than 25 MB.'))
        kind = 'document' if mime == 'application/pdf' else 'image'
        return {'type': kind, 'source': {'type': 'base64', 'media_type': mime, 'data': data}}

    def action_extract(self):
        self.ensure_one()
        service = self.env['aisp.ai.service']
        if not service.is_available():
            raise UserError(_('Reading documents needs Claude. Add an API key in Settings > AI Assistant.'))
        content = [self._content_block(),
                   {'type': 'text', 'text': 'Extract the vendor, document details and every product line.'}]
        data = service.ask_json('document', content, EXTRACT_SCHEMA, system=EXTRACT_SYSTEM)
        partner = self._match_vendor(data)
        currency = self.env['res.currency'].search([('name', '=', (data.get('currency') or '').upper())], limit=1)
        lines = []
        for item in data.get('lines', []):
            product = self._match_product(item, partner)
            lines.append(fields.Command.create({
                'description': item.get('description') or item.get('product_code') or '?',
                'product_code': item.get('product_code') or False,
                'product_id': product.id if product else False,
                'quantity': item.get('quantity') or 1.0,
                'price_unit': item.get('unit_price') or 0.0,
                'discount': item.get('discount') or 0.0,
            }))
        try:
            doc_date = fields.Date.to_date(data.get('document_date')) if data.get('document_date') else False
        except ValueError:
            doc_date = False
        self.write({
            'state': 'review',
            'vendor_name': data.get('vendor_name'),
            'partner_id': partner.id if partner else False,
            'partner_ref': data.get('document_number') or False,
            'date_document': doc_date,
            'currency_id': (currency or self.env.company.currency_id).id,
            'line_ids': [fields.Command.clear()] + lines,
        })
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id,
                'view_mode': 'form', 'target': 'new', 'name': _('Review Extracted Document')}

    def _match_vendor(self, data):
        Partner = self.env['res.partner']
        vat = (data.get('vendor_vat') or '').replace(' ', '')
        if vat:
            partner = Partner.search([('vat', 'ilike', vat)], limit=1)
            if partner:
                return partner.commercial_partner_id
        email = data.get('vendor_email')
        if email:
            partner = Partner.search([('email', '=ilike', email)], limit=1)
            if partner:
                return partner.commercial_partner_id
        name = (data.get('vendor_name') or '').strip()
        if name:
            partner = Partner.search([('name', 'ilike', name), ('is_company', '=', True)], limit=1) or \
                Partner.search([('name', 'ilike', name)], limit=1)
            return partner.commercial_partner_id
        return Partner

    def _match_product(self, item, partner):
        Product = self.env['product.product']
        code = (item.get('product_code') or '').strip()
        if code:
            if partner:
                info = self.env['product.supplierinfo'].search([
                    ('partner_id', '=', partner.id), ('product_code', '=', code)], limit=1)
                if info:
                    return info.product_id or info.product_tmpl_id.product_variant_id
            product = Product.search(['|', ('default_code', '=', code), ('barcode', '=', code)], limit=1)
            if product:
                return product
        desc = (item.get('description') or '').strip()
        if desc:
            if partner:
                info = self.env['product.supplierinfo'].search([
                    ('partner_id', '=', partner.id), ('product_name', 'ilike', desc)], limit=1)
                if info:
                    return info.product_id or info.product_tmpl_id.product_variant_id
            return Product.search([('name', 'ilike', desc), ('purchase_ok', '=', True)], limit=1)
        return Product

    def action_create_rfq(self):
        self.ensure_one()
        if not self.partner_id:
            raise UserError(_('Choose the vendor.'))
        lines = self.line_ids.filtered('product_id')
        if not lines:
            raise UserError(_('Match at least one line to a product.'))
        order = self.env['purchase.order'].create({
            'partner_id': self.partner_id.id,
            'partner_ref': self.partner_ref,
            'currency_id': self.currency_id.id,
            'origin': _('AI document reader'),
            'order_line': [fields.Command.create({
                'product_id': l.product_id.id, 'product_qty': l.quantity, 'name': l.description,
            }) for l in lines],
        })
        for line, src in zip(order.order_line.sorted('id'), lines):
            line.write({'price_unit': src.price_unit, 'discount': src.discount})
        unmatched = self.line_ids - lines
        if unmatched:
            order.message_post(body=_('Lines not matched to a product: %s',
                                      ', '.join(unmatched.mapped('description'))))
        if self.file:
            self.env['ir.attachment'].create({
                'name': self.filename or 'document', 'datas': self.file,
                'res_model': 'purchase.order', 'res_id': order.id})
        return {'type': 'ir.actions.act_window', 'res_model': 'purchase.order', 'res_id': order.id,
                'view_mode': 'form', 'views': [(False, 'form')]}


class AispDocumentImportLine(models.TransientModel):
    _name = 'aisp.document.import.line'
    _description = 'AI Extracted Document Line'

    wizard_id = fields.Many2one('aisp.document.import', required=True, ondelete='cascade')
    description = fields.Char(required=True)
    product_code = fields.Char('Vendor Code')
    product_id = fields.Many2one('product.product', 'Product', domain=[('purchase_ok', '=', True)])
    quantity = fields.Float(digits='Product Unit', default=1.0)
    price_unit = fields.Float('Unit Price', digits='Product Price')
    discount = fields.Float('Discount %', digits='Discount')
