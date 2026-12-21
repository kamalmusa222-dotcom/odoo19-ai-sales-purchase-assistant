"""Thin layer over the official Anthropic Python SDK.

The SDK is optional: when the ``anthropic`` package is missing or no API key
is configured, ``is_available()`` is False and every caller falls back to the
local analytics, so the module keeps working offline.
"""
import json
import logging
import time

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

try:
    import anthropic
except ImportError:  # pragma: no cover - depends on the server
    anthropic = None

PARAM_PREFIX = 'ai_sales_purchase_assistant.'
DEFAULT_MODEL = 'claude-opus-5-5'
DEFAULT_EFFORT = 'medium'

MODEL_SELECTION = [
    ('claude-opus-5-5', 'Claude Opus 5.5 (recommended)'),
    ('claude-sonnet-5-5', 'Claude Sonnet 5.5 (faster, lower cost)'),
    ('claude-haiku-5-5', 'Claude Haiku 5.5 (lowest cost)'),
    ('claude-fable-5-2', 'Claude Fable 5.2 (most capable)'),
]
EFFORT_SELECTION = [
    ('low', 'Low (fastest)'),
    ('medium', 'Medium'),
    ('high', 'High (most thorough)'),
]
# USD per million tokens (input, output) - used for the cost column of the log.
MODEL_PRICES = {
    'claude-fable-5-2': (8.0, 40.0),
    'claude-opus-5-5': (4.0, 20.0),
    'claude-opus-5': (5.0, 25.0),
    'claude-opus-4-8': (5.0, 25.0),
    'claude-sonnet-5-5': (2.0, 10.0),
    'claude-sonnet-5': (2.0, 10.0),
    'claude-haiku-5-5': (0.10, 0.50),
}
# Models that accept the server-side refusal fallback ("default" routing).
FALLBACK_MODELS = {'claude-fable-5-2', 'claude-fable-5-1', 'claude-opus-5-5', 'claude-opus-5', 'claude-sonnet-5-5'}
FALLBACK_BETA = 'server-side-fallback-2026-07-01'


class AispAiLog(models.Model):
    _name = 'aisp.ai.log'
    _description = 'AI Request Log'
    _order = 'id desc'

    feature = fields.Selection([
        ('chat', 'Chat'),
        ('brief', 'Daily Brief'),
        ('email', 'Follow-up E-mail'),
        ('description', 'Product Description'),
        ('document', 'Document Reading'),
        ('test', 'Connection Test'),
    ], required=True, readonly=True)
    user_id = fields.Many2one('res.users', 'User', readonly=True, default=lambda self: self.env.user)
    company_id = fields.Many2one('res.company', readonly=True, default=lambda self: self.env.company)
    model = fields.Char('Model', readonly=True)
    state = fields.Selection([('ok', 'Success'), ('error', 'Error'), ('refusal', 'Declined')],
                             readonly=True, default='ok')
    input_tokens = fields.Integer(readonly=True)
    output_tokens = fields.Integer(readonly=True)
    cache_read_tokens = fields.Integer('Cached Input Tokens', readonly=True)
    cost = fields.Float('Cost (USD)', digits=(16, 5), readonly=True)
    duration = fields.Float('Duration (s)', digits=(16, 2), readonly=True)
    error = fields.Text(readonly=True)


class AispAiService(models.AbstractModel):
    _name = 'aisp.ai.service'
    _description = 'Claude API Service'

    # ------------------------------------------------------------------ config
    @api.model
    def _param(self, key, default=False):
        return self.env['ir.config_parameter'].sudo().get_param(PARAM_PREFIX + key, default)

    @api.model
    def _get_model(self):
        return self._param('model', DEFAULT_MODEL) or DEFAULT_MODEL

    @api.model
    def _get_effort(self):
        return self._param('effort', DEFAULT_EFFORT) or DEFAULT_EFFORT

    @api.model
    def is_available(self):
        return bool(anthropic and self._param('enabled', 'True') == 'True' and self._param('api_key'))

    @api.model
    def get_status(self):
        """Small status dict for the UI (never returns the key)."""
        return {
            'available': self.is_available(),
            'sdk': bool(anthropic),
            'key': bool(self._param('api_key')),
            'enabled': self._param('enabled', 'True') == 'True',
            'model': self._get_model(),
        }

    @api.model
    def _get_client(self):
        if not anthropic:
            raise UserError(_(
                "The Python package 'anthropic' is not installed on the server.\n"
                "Ask the system administrator to install it (pip install anthropic) and restart Odoo."))
        key = self._param('api_key')
        if not key:
            raise UserError(_("No Claude API key is set. Go to Settings > AI Assistant to add one."))
        return anthropic.Anthropic(api_key=key, timeout=180.0, max_retries=2)

    # ----------------------------------------------------------------- logging
    @api.model
    def _log(self, vals):
        """Write the log in its own transaction so it survives a rollback."""
        vals.setdefault('user_id', self.env.uid)
        vals.setdefault('company_id', self.env.company.id)
        try:
            with self.env.registry.cursor() as cr:
                self.env(cr=cr)['aisp.ai.log'].sudo().create(vals)
        except Exception:  # noqa: BLE001 - logging must never break the feature
            _logger.exception('Could not write the AI request log')

    @staticmethod
    def _cost(model, usage):
        price_in, price_out = MODEL_PRICES.get(model, (0.0, 0.0))
        cached = getattr(usage, 'cache_read_input_tokens', 0) or 0
        written = getattr(usage, 'cache_creation_input_tokens', 0) or 0
        return (usage.input_tokens * price_in + cached * price_in * 0.1 + written * price_in * 1.25
                + usage.output_tokens * price_out) / 1_000_000

    # -------------------------------------------------------------------- call
    @api.model
    def create_message(self, feature, messages, system=None, tools=None, output_schema=None,
                       max_tokens=16000, effort=None):
        """Send one Messages API request and return the SDK response.

        Raises UserError with a readable message on any API problem.
        """
        client = self._get_client()
        model = self._get_model()
        output_config = {'effort': effort or self._get_effort()}
        if output_schema:
            output_config['format'] = {'type': 'json_schema', 'schema': output_schema}
        kwargs = {
            'model': model,
            'max_tokens': max_tokens,
            'messages': messages,
            'output_config': output_config,
            'cache_control': {'type': 'ephemeral'},
        }
        if system:
            kwargs['system'] = system
        if tools:
            kwargs['tools'] = tools

        started = time.time()
        log = {'feature': feature, 'model': model}
        try:
            if model in FALLBACK_MODELS:
                response = client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks='default', **kwargs)
            else:
                response = client.messages.create(**kwargs)
        except anthropic.AuthenticationError:
            message = _("The Claude API key was rejected. Check it in Settings > AI Assistant.")
        except anthropic.PermissionDeniedError:
            message = _("This API key is not allowed to use the model %s.", model)
        except anthropic.NotFoundError:
            message = _("The model %s was not found. Choose another model in Settings.", model)
        except anthropic.RateLimitError:
            message = _("Claude is receiving too many requests right now. Try again in a minute.")
        except anthropic.BadRequestError as e:
            message = _("Claude rejected the request: %s", e.message)
        except anthropic.APIStatusError as e:
            message = _("Claude service error (%(code)s): %(msg)s", code=e.status_code, msg=e.message)
        except anthropic.APIConnectionError:
            message = _("Could not reach the Claude API. Check the server's internet connection.")
        else:
            usage = response.usage
            served_by = getattr(response, 'model', None) or model
            log.update({
                'model': served_by,
                'input_tokens': usage.input_tokens,
                'output_tokens': usage.output_tokens,
                'cache_read_tokens': getattr(usage, 'cache_read_input_tokens', 0) or 0,
                'cost': self._cost(served_by, usage),
                'duration': time.time() - started,
            })
            if response.stop_reason == 'refusal':
                details = getattr(response, 'stop_details', None)
                log.update(state='refusal', error=getattr(details, 'explanation', None) or '')
                self._log(log)
                raise UserError(_("Claude declined to answer this request. Rephrase it and try again."))
            self._log(log)
            return response

        log.update(state='error', error=message, duration=time.time() - started)
        _logger.warning('Claude API error (%s): %s', feature, message)
        self._log(log)
        raise UserError(message)

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def response_text(response):
        return ''.join(block.text for block in response.content if block.type == 'text').strip()

    @api.model
    def response_json(self, response):
        text = self.response_text(response)
        try:
            return json.loads(text)
        except ValueError as e:
            raise UserError(_("Claude returned an answer that could not be read. Try again.")) from e

    @staticmethod
    def response_content(response):
        """Assistant content as plain dicts, to replay unchanged on the next turn."""
        return response.to_dict()['content']

    @api.model
    def ask_text(self, feature, prompt, system=None, max_tokens=4000, effort=None):
        response = self.create_message(feature, [{'role': 'user', 'content': prompt}], system=system,
                                       max_tokens=max_tokens, effort=effort)
        return self.response_text(response)

    @api.model
    def ask_json(self, feature, content, schema, system=None, max_tokens=16000, effort=None):
        response = self.create_message(feature, [{'role': 'user', 'content': content}], system=system,
                                       output_schema=schema, max_tokens=max_tokens, effort=effort)
        return self.response_json(response)

    @api.model
    def action_test_connection(self):
        answer = self.ask_text('test', 'Reply with the single word: OK', max_tokens=200, effort='low')
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'success',
                'title': _("Claude is connected"),
                'message': _("Model %(model)s answered: %(answer)s", model=self._get_model(), answer=answer[:80]),
                'sticky': False,
            },
        }
