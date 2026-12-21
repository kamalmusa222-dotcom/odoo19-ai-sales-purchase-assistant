from odoo import models


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    def action_aisp_generate_description(self):
        self.ensure_one()
        return self.env['aisp.text.wizard'].open_for(self, 'description')
