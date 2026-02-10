from odoo import fields, models, _
from odoo.addons.valutoria_online_sales_integrations.models.exceptions import MarketplaceException
from odoo.addons.valutoria_online_sales_integrations.models.graphql_queries import REFUND_ORDER

RESTOCK_TYPE = [('NO_RESTOCK', 'No Restock'),
                ('CANCEL', 'Cancel'),
                ('RETURN', 'Return')]


class ShopifyPaymentRefund(models.TransientModel):
    _name = 'shopify.payment.refund'
    _description = 'Shopify Payment Refund'

    is_notify_customer = fields.Boolean("Notify Customer?", help="Shopify will send email to customer regarding refund order.")
    refund_description = fields.Char("Refund Description")
    company_id = fields.Many2one('res.company')
    available_to_refund_amount = fields.Monetary(string='Total Available to refund')
    currency_id = fields.Many2one('res.currency', string="Company Currency", related='company_id.currency_id')
    shopify_order_payment_ids = fields.One2many('shopify.order.payment', 'payment_refund_id', string="Shopify Order Payments")
    shopify_restock_type = fields.Selection(RESTOCK_TYPE, "Restock Type", default="NO_RESTOCK", help="How this refund line item affects inventory levels. \n "
                                                                                                     "Valid values : \n"
                                                                                                     "No Restock : Refunding these items won't affect inventory. The number of fulfillable units for this line item will remain unchanged. For example, a refund payment can be issued but no items will be returned or made available for sale again. \n"
                                                                                                     "CANCEL : The items have not yet been fulfilled. The canceled quantity will be added back to the available count. The number of fulfillable units for this line item will decrease. \n"
                                                                                                     "RETURN : The items were already delivered, and will be returned to the merchant. The returned quantity will be added back to the available count. The number of fulfillable units for this line item will remain unchanged.")

    def action_do_shopify_refund(self):
        """
        Creates a refund for a Shopify order based on the selected credit note.

        This method checks that refund amounts are entered, gathers the related
        sale order, prepares the refund data, and sends a refund request to Shopify
        via GraphQL. It handles API responses and updates the order accordingly
        in Odoo. On success, it returns a confirmation message for the Rainbow.

        Raises:
            MarketplaceException: If no refund amount is entered or
                       Shopify returns user errors.
        Returns:
            dict: Rainbow effect indicating a successful refund.

    """
        active_id = self.env.context.get('active_id')
        credit_note_id = self.env['account.move'].browse(active_id)
        if not sum(self.shopify_order_payment_ids.mapped('refund_amount')) > 0.0:
            raise MarketplaceException(_("Please enter a refund amount before proceeding with the refund."))
        order_id = credit_note_id.invoice_line_ids.sale_line_ids.order_id

        refund_vals = order_id.prepare_shopify_refund_data(credit_note_id, self.shopify_order_payment_ids.filtered(lambda x: x.refund_amount > 0), self.is_notify_customer,
                                                           self.refund_description, self.shopify_restock_type)
        try:
            order_id.mk_instance_id.connection_to_shopify()
            variables = {'input': refund_vals}
            response = order_id.mk_instance_id.execute_graphql_query(REFUND_ORDER, variables)
            refund_data = response.get('data', {}).get('refundCreate', {}).get('refund', {})
            user_errors = response.get('data', {}).get('refundCreate', {}).get("userErrors", [])
        except Exception as e:
            raise MarketplaceException(f"Something went wrong while creating a refund in Shopify for order {order_id.name} : {e}")

        if "errors" in response or user_errors or refund_data is None:
            if user_errors:
                raise MarketplaceException(f"Refund Error: {', '.join([e['message'] for e in user_errors])}")
            elif refund_data is None:
                raise MarketplaceException(f"Refund Error: Refund not created and no userErrors provided.")
            else:
                raise MarketplaceException(response.get('errors')[0].get('message'))

        order_id.post_shopify_refund_update(sum(self.shopify_order_payment_ids.mapped('refund_amount')), response)
        return {
            'effect': {
                'fadeout': 'slow',
                'message': "Yeah! Order Refunded Successfully.",
                'img_url': '/web/static/img/smile.svg',
                'type': 'rainbow_man',
            }
        }
