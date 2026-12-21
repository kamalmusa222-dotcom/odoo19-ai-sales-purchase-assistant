from odoo import api, fields, models

from .aisp_ai_service import DEFAULT_EFFORT, DEFAULT_MODEL, EFFORT_SELECTION, MODEL_SELECTION, PARAM_PREFIX


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    aisp_ai_enabled = fields.Boolean('Use Claude AI', default=True)
    aisp_api_key = fields.Char('Claude API Key', config_parameter=PARAM_PREFIX + 'api_key',
                               groups='base.group_system')
    aisp_model = fields.Selection(MODEL_SELECTION, 'Claude Model', default=DEFAULT_MODEL,
                                  config_parameter=PARAM_PREFIX + 'model')
    aisp_effort = fields.Selection(EFFORT_SELECTION, 'Reasoning Effort', default=DEFAULT_EFFORT,
                                   config_parameter=PARAM_PREFIX + 'effort')
    aisp_sdk_installed = fields.Boolean(compute='_compute_aisp_sdk_installed')
    aisp_history_days = fields.Integer('Sales History (days)', default=180,
                                       config_parameter=PARAM_PREFIX + 'history_days')
    aisp_service_level = fields.Float('Service Level %', default=95.0,
                                      config_parameter=PARAM_PREFIX + 'service_level')
    aisp_cover_days = fields.Integer('Coverage Target (days)', default=30,
                                     config_parameter=PARAM_PREFIX + 'cover_days')
    aisp_default_lead = fields.Integer('Default Lead Time (days)', default=7,
                                       config_parameter=PARAM_PREFIX + 'default_lead')
    aisp_price_alert_pct = fields.Float('Price Alert Threshold %', default=15.0,
                                        config_parameter=PARAM_PREFIX + 'price_alert_pct')

    def _compute_aisp_sdk_installed(self):
        from . import aisp_ai_service
        for rec in self:
            rec.aisp_sdk_installed = bool(aisp_ai_service.anthropic)

    @api.model
    def get_values(self):
        res = super().get_values()
        res['aisp_ai_enabled'] = self.env['ir.config_parameter'].sudo().get_param(
            PARAM_PREFIX + 'enabled', 'True') == 'True'
        return res

    def set_values(self):
        super().set_values()
        self.env['ir.config_parameter'].sudo().set_param(PARAM_PREFIX + 'enabled', str(bool(self.aisp_ai_enabled)))

    def action_aisp_test_connection(self):
        self.execute()
        return self.env['aisp.ai.service'].action_test_connection()

    def action_aisp_refresh(self):
        self.env['aisp.dashboard']._refresh_company(self.env.company)
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'type': 'success', 'message': self.env._('Analytics recalculated.'), 'sticky': False},
        }
