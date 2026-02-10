import logging

from odoo import fields, models
from odoo.addons.valutoria_online_sales_integrations.models.exceptions import MarketplaceException
from odoo.addons.valutoria_online_sales_integrations.models.graphql_queries import REFUND_ORDER

_logger = logging.getLogger(__name__)

RESTOCK_TYPE = [('NO_RESTOCK', 'No Restock'),
                ('CANCEL', 'Cancel'),
                ('RETURN', 'Return')]


class AccountPaymentRegister(models.TransientModel):
    _inherit = 'account.payment.register'

    is_shopify_refund = fields.Boolean("Refund in Shopify")
    is_notify_customer = fields.Boolean("Notify Customer?", help="Shopify will send email to customer regarding refund order.")
    refund_description = fields.Char("Refund Description")
    available_to_refund_amount = fields.Monetary(string='Total Available to refund')
    shopify_order_payment_ids = fields.One2many('shopify.order.payment', 'account_payment_id', string="Payment")
    shopify_restock_type = fields.Selection(RESTOCK_TYPE, "Restock Type", default="NO_RESTOCK", help="How this refund line item affects inventory levels. \n "
                                                                                                     "Valid values : \n"
                                                                                                     "No Restock : Refunding these items won't affect inventory. The number of fulfillable units for this line item will remain unchanged. For example, a refund payment can be issued but no items will be returned or made available for sale again. \n"
                                                                                                     "Cancel : The items have not yet been fulfilled. The canceled quantity will be added back to the available count. The number of fulfillable units for this line item will decrease. \n"
                                                                                                     "Return : The items were already delivered, and will be returned to the merchant. The returned quantity will be added back to the available count. The number of fulfillable units for this line item will remain unchanged.")

    def action_create_payments(self):
        payments = super().action_create_payments()
        if not self.is_shopify_refund:
            return payments
        total_refund_amount = sum(self.shopify_order_payment_ids.mapped('refund_amount'))
        if total_refund_amount != self.amount:
            raise MarketplaceException(
                f"⚠️ The refund amount({total_refund_amount}) you are attempting to process in Shopify does not match the amount({self.amount}) you are trying to register in Odoo. Please ensure both amounts are identical before proceeding.")
        active_id = self.env.context.get('active_id')
        credit_note_id = self.env['account.move'].browse(active_id)
        order_id = credit_note_id.invoice_line_ids.sale_line_ids.order_id

        refund_vals = order_id.prepare_shopify_refund_data(credit_note_id, self.shopify_order_payment_ids, self.is_notify_customer, self.refund_description, self.shopify_restock_type)
        try:
            order_id.mk_instance_id.connection_to_shopify()
            variables = {'input': refund_vals}
            response = order_id.mk_instance_id.execute_graphql_query(REFUND_ORDER, variables)
            refund_data = response.get('data', {}).get('refundCreate', {}).get('refund', {})
            user_errors = response.get('data', {}).get('refundCreate', {}).get("userErrors", [])
        except Exception as e:
            raise MarketplaceException(f"⚠️ Something went wrong while creating a refund in Shopify for order {order_id.name} : {e}")

        if "errors" in response or user_errors or refund_data is None:
            if user_errors:
                raise MarketplaceException(f"Refund Error: {', '.join([e['message'] for e in user_errors])}")
            elif refund_data is None:
                raise MarketplaceException(f"⚠️ Refund Error: Refund not created and no userErrors provided.")
            else:
                raise MarketplaceException(response.get('errors')[0].get('message'))

        order_id.post_shopify_refund_update(total_refund_amount, response)
        if order_id.shopify_financial_status == 'REFUNDED':
            credit_note_id.write({'is_refunded_in_mk': True})

        return payments

    def _create_payments(self):
        """
        Payment creation process to sync payment status with Shopify.
        Returns:
            recordset: The created payments
        """
        res = super(AccountPaymentRegister, self.with_context(is_paid_form_register_payment_wizard=True))._create_payments()
        SHOPIFY_PAYMENT_STATE = ('PAID', 'REFUNDED', 'PARTIALLY_REFUNDED', 'VOIDED')
        for pay in res:
            order_ids = pay.reconciled_invoice_ids.line_ids.sale_line_ids.order_id.filtered(
                lambda o: o.marketplace == "shopify" and o.shopify_financial_status not in SHOPIFY_PAYMENT_STATE and o.mk_instance_id.mark_order_paid_from_odoo)
            for order_id in order_ids:
                order_id.process_shopify_order_payment_status()
        return res
