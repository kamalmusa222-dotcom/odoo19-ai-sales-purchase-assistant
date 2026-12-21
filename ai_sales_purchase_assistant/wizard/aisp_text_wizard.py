from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_amount, html2plaintext, plaintext2html

from ..models import aisp_markdown

EMAIL_SYSTEM = """You write short, warm, professional B2B sales e-mails for the salesperson of {company}. \
Write in {language}. Tone: {tone}. Use only the facts given. Return JSON with "subject" and "body"; the body is \
plain text with paragraphs separated by blank lines, ending with the salesperson's name. No placeholders."""

DESCRIPTION_SYSTEM = """You write product descriptions for sales quotations and the online shop of {company}. \
Write in {language}. Tone: {tone}. 60-120 words: one benefit-led opening sentence, then three to five short \
bullet points ("- ") with features. Use only the facts given; do not invent certifications or specifications. \
Return JSON with "subject" (a short tagline) and "body" (the description)."""

SCHEMA = {
    'type': 'object',
    'properties': {'subject': {'type': 'string'}, 'body': {'type': 'string'}},
    'required': ['subject', 'body'],
    'additionalProperties': False,
}


class AispTextWizard(models.TransientModel):
    _name = 'aisp.text.wizard'
    _description = 'AI Writing Assistant'

    mode = fields.Selection([('email', 'Follow-up E-mail'), ('description', 'Product Description')], required=True)
    res_model = fields.Char(required=True)
    res_id = fields.Integer(required=True)
    language = fields.Selection([('ar', 'Arabic'), ('en', 'English')], required=True,
                                default=lambda self: 'ar' if (self.env.lang or '').startswith('ar') else 'en')
    tone = fields.Selection([('friendly', 'Friendly'), ('formal', 'Formal'), ('persuasive', 'Persuasive'),
                             ('short', 'Very short')], default='friendly', required=True)
    instructions = fields.Char('Extra Instructions', help='For example: mention the 5% discount until Thursday.')
    subject = fields.Char()
    body = fields.Html(sanitize=True)
    source = fields.Selection([('ai', 'Claude AI'), ('template', 'Template')], readonly=True)
    ai_available = fields.Boolean(compute='_compute_ai_available')

    def _compute_ai_available(self):
        available = self.env['aisp.ai.service'].is_available()
        for wiz in self:
            wiz.ai_available = available

    @api.model
    def open_for(self, record, mode):
        wizard = self.create({'mode': mode, 'res_model': record._name, 'res_id': record.id})
        wizard._fill_template()
        return {
            'type': 'ir.actions.act_window',
            'name': _('AI Follow-up E-mail') if mode == 'email' else _('AI Product Description'),
            'res_model': self._name,
            'res_id': wizard.id,
            'view_mode': 'form',
            'target': 'new',
        }

    def _record(self):
        return self.env[self.res_model].browse(self.res_id).exists()

    # ------------------------------------------------------------- facts
    def _email_facts(self, order):
        partner = order.partner_id
        lines = '\n'.join('- %s x %s = %s' % (l.product_uom_qty, l.product_id.display_name,
                                             format_amount(self.env, l.price_subtotal, order.currency_id))
                          for l in order.order_line.filtered(lambda l: not l.display_type)[:15])
        status = {'draft': 'quotation not yet sent', 'sent': 'quotation sent, waiting for the customer',
                  'sale': 'confirmed order', 'cancel': 'cancelled'}.get(order.state, order.state)
        commercial = partner.commercial_partner_id
        return (
            f"Customer: {partner.name} ({commercial.name})\nDocument: {order.name}, {status}\n"
            f"Date: {order.date_order.date()}  Valid until: {order.validity_date or '-'}\n"
            f"Total: {format_amount(self.env, order.amount_total, order.currency_id)}\nLines:\n{lines}\n"
            f"Customer segment: {commercial.aisp_segment or 'unknown'}; days since last order: "
            f"{commercial.aisp_recency}\nSalesperson: {order.user_id.name or self.env.user.name}\n"
            f"Extra instructions: {self.instructions or '-'}"
        )

    def _description_facts(self, product):
        attrs = ', '.join('%s: %s' % (l.attribute_id.name, ', '.join(l.value_ids.mapped('name')))
                          for l in product.attribute_line_ids)
        return (
            f"Product: {product.name}\nCategory: {product.categ_id.complete_name}\n"
            f"Internal reference: {product.default_code or '-'}\nAttributes: {attrs or '-'}\n"
            f"Current description: {html2plaintext(product.description_sale or product.description or '') or '-'}\n"
            f"Extra instructions: {self.instructions or '-'}"
        )

    # --------------------------------------------------------- generation
    def _fill_template(self):
        """Local text, used when Claude is not configured and as a starting point."""
        record = self._record()
        is_ar = self.language == 'ar'
        if self.mode == 'email':
            name = record.partner_id.name
            if is_ar:
                subject = 'متابعة عرض السعر %s' % record.name
                body = (f"السلام عليكم {name}،\n\nنشكركم على اهتمامكم. نود متابعة عرض السعر {record.name} "
                        f"بقيمة {format_amount(self.env, record.amount_total, record.currency_id)}.\n\n"
                        "هل لديكم أي استفسار أو ترغبون في تعديل الكميات؟ يسعدنا خدمتكم.\n\n"
                        f"مع التحية،\n{record.user_id.name or self.env.user.name}")
            else:
                subject = 'Following up on %s' % record.name
                body = (f"Dear {name},\n\nThank you for your interest. I am following up on quotation {record.name} "
                        f"for {format_amount(self.env, record.amount_total, record.currency_id)}.\n\n"
                        "Do you have any questions, or would you like to adjust the quantities? "
                        f"We are happy to help.\n\nBest regards,\n{record.user_id.name or self.env.user.name}")
        else:
            subject = record.name
            body = record.description_sale or record.name
        self.write({'subject': subject, 'body': plaintext2html(body), 'source': 'template'})

    def action_generate(self):
        self.ensure_one()
        service = self.env['aisp.ai.service']
        if not service.is_available():
            raise UserError(_('Claude is not configured. Add an API key in Settings > AI Assistant.'))
        record = self._record()
        language = dict(self._fields['language'].selection)[self.language]
        tone = dict(self._fields['tone'].selection)[self.tone]
        if self.mode == 'email':
            system = EMAIL_SYSTEM.format(company=record.company_id.name, language=language, tone=tone)
            facts = self._email_facts(record)
        else:
            system = DESCRIPTION_SYSTEM.format(company=self.env.company.name, language=language, tone=tone)
            facts = self._description_facts(record)
        data = service.ask_json(self.mode, facts, SCHEMA, system=system, max_tokens=4000, effort='low')
        body = data.get('body', '')
        html = plaintext2html(body) if self.mode == 'email' else aisp_markdown.to_html(body)
        self.write({'subject': data.get('subject', ''), 'body': html, 'source': 'ai'})
        return self._reopen()

    def _reopen(self):
        return {
            'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id,
            'view_mode': 'form', 'target': 'new', 'name': self.env.context.get('dialog_name') or _('AI Writing'),
        }

    def action_template(self):
        self._fill_template()
        return self._reopen()

    def action_apply(self):
        self.ensure_one()
        record = self._record()
        if self.mode == 'email':
            if not record.partner_id.email:
                raise UserError(_('The customer has no e-mail address.'))
            record.message_post(body=Markup(self.body or ''), subject=self.subject,
                                partner_ids=record.partner_id.ids, message_type='comment',
                                subtype_xmlid='mail.mt_comment')
        else:
            record.description_sale = html2plaintext(self.body or '')
        return {'type': 'ir.actions.act_window_close'}

    def action_insert_note(self):
        self.ensure_one()
        self._record().message_post(body=Markup(self.body or ''), subject=self.subject,
                                    subtype_xmlid='mail.mt_note')
        return {'type': 'ir.actions.act_window_close'}
