import logging
import threading

import psycopg2
from odoo.http import request
from odoo.modules.registry import Registry

from odoo import api, http, SUPERUSER_ID
from odoo.addons.valutoria_online_sales_integrations.models.misc import log_traceback_for_exception, extract_numeric_id

_logger = logging.getLogger("Teqstars:Shopify")


class ShopifyWebhook(http.Controller):

    @http.route('/shopify/webhook/notification/<string:db_name>/<int:mk_instance_id>/<string:access_token>/', type='jsonrpc', auth="public", csrf=False)
    def shopify_webhook_process(self, db_name, mk_instance_id, access_token, **kwargs):
        """
        TASK T6079 : First, check whether the webhook type in Shopify odoo instance  is active. If it is active, process the webhook and apply Shopify changes in Odoo.
                     If the webhook is inactive in Odoo, skip processing and do not apply any changes in Odoo.
        """
        # Extract webhook type from the request headers
        webhook_type = request.httprequest.headers.get('X-Shopify-Topic', False)
        # Extract response data from the request
        response_data = request.get_json_data() or {}

        # Create a new thread to handle the webhook processing
        if webhook_type:
            find_active_webhook_shopify = request.env['shopify.webhook.ts'].sudo().search([('mk_instance_id', '=', mk_instance_id), ('webhook_event', '=', webhook_type), ('active_webhook', '=', True), ])
            if find_active_webhook_shopify:
                order_thread = threading.Thread(target=self.create_and_process_webhook_request, args=(db_name, mk_instance_id, access_token, webhook_type, response_data))
                order_thread.start()
                return {'status': 'Successfully processed.'}

    def create_and_process_webhook_request(self, db_name, mk_instance_id, access_token, webhook_type, response_data):
        try:
            # Access the database registry for the specified database
            db_registry = Registry(db_name)
            with db_registry.cursor() as cr:
                # Create a new Odoo environment
                env = api.Environment(cr, SUPERUSER_ID, {})
                mk_instance_id = env['mk.instance'].browse(int(mk_instance_id))


                # Validate the webhook request
                validated, error_message = self._validate_webhook(mk_instance_id, access_token, webhook_type)
                if not validated:
                    return error_message

                response = self.transform_webhook_response(webhook_type, env, mk_instance_id, response_data) or response_data

                mk_log_id = None
                mk_log_line_dict = env.context.get('mk_log_line_dict', {'error': [], 'success': []})
                try:
                    # Create or update the log for the webhook processing
                    mk_log_id = env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, operation_type='webhook')
                    # Process the webhook response
                    self.process_webhook_response(env, webhook_type, response, mk_instance_id, mk_log_id)
                except Exception as e:
                    # Handle exceptions that occur during webhook processing
                    log_traceback_for_exception()
                    self._handle_exception(env, mk_instance_id, mk_log_id, webhook_type, e)
                finally:
                    # If no log lines were created, remove the log entry
                    env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id, operation_type='webhook', mk_log_line_dict=mk_log_line_dict)
                    if mk_log_id and not mk_log_id.log_line_ids:
                        mk_log_id.unlink()
        except psycopg2.Error as e:
            # Log any database-related errors
            _logger.error(f"SHOPIFY WEBHOOK RECEIVE: Error while Processing webhook request. ERROR: {e}")

    def _validate_webhook(self, mk_instance_id, access_token, webhook_type):
        # Validate the access token against the instance's webhook UUID
        if mk_instance_id.webhook_uuid and access_token and mk_instance_id.webhook_uuid != access_token:
            error_msg = "SHOPIFY WEBHOOK RECEIVE: Error while Processing webhook request. ERROR: Invalid Access Token"
            _logger.error(error_msg)
            return False, error_msg
        # Ensure the instance is in a confirmed state before processing
        if mk_instance_id.state != 'confirmed':
            error_msg = f'Instance {mk_instance_id.name} is not in Confirmed State.'
            _logger.warning(error_msg)
            return False, error_msg
        # Ensure the webhook event type is configured for the instance
        if not mk_instance_id.webhook_ids.filtered(lambda webhook: webhook.webhook_event == webhook_type):
            error_msg = f'Webhook Event Type {webhook_type} is not configured in Instance {mk_instance_id.name}.'
            _logger.warning(error_msg)
            return False, error_msg
        return True, "Success"

    def _handle_exception(self, env, mk_instance_id, mk_log_id, webhook_type, exception):
        # Log the exception details for the webhook processing
        log_message = f"Error while processing Shopify webhook {webhook_type}, ERROR: {exception}."
        mk_log_line_dict = env.context.get('mk_log_line_dict', {'error': [], 'success': []})
        mk_log_line_dict['error'].append({'log_message': f'WEBHOOK PROCESS: {log_message}'})
        # Update the log with the error information
        env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id, mk_log_line_dict=mk_log_line_dict)

    def shopify_process_fulfillment(self, existing_order_id, response, mk_log_id):
        # Update the fulfillment status of the order
        fulfillment_status = response.get('displayFulfillmentStatus')
        update_order_dict = {'fulfillment_status': fulfillment_status}
        # Confirm the order if it is in draft or sent state
        if existing_order_id.state in ["draft", "sent"]:
            existing_order_id.action_confirm()
        # Automatically validate the delivery order for Shopify
        existing_order_id.with_context(operation_type='webhook', mk_log_id=mk_log_id).auto_validate_shopify_delivery_order(response.get('fulfillments'))
        # Check if all pickings have been updated in the marketplace
        if all(existing_order_id.order_line.mapped('move_ids').mapped('picking_id').mapped('updated_in_marketplace')):
            update_order_dict.update({'updated_in_marketplace': True})
        # Write the updated order information
        existing_order_id.write(update_order_dict)
        return existing_order_id

    def process_webhook_response(self, env, webhook_type, response, mk_instance_id, mk_log_id):
        mk_instance_id.connection_to_shopify()
        mk_log_line_dict = env.context.get('mk_log_line_dict', {'error': [], 'success': []})
        # Define the handlers for different webhook types
        webhook_handlers = {
            'customers/create': lambda: env['res.partner'].with_context(operation_type='webhook', mk_log_line_dict=mk_log_line_dict, mk_log_id=mk_log_id).import_shopify_customer_records(response, mk_instance_id),
            'products/create': lambda: env['mk.listing'].with_context(operation_type='webhook', mk_log_line_dict=mk_log_line_dict, mk_log_id=mk_log_id).create_update_shopify_product(response, mk_instance_id, update_product_price=True),
            'products/update': lambda: self._handle_product_update(env, response, mk_instance_id, mk_log_line_dict),
            'products/delete': lambda: self._handle_product_delete(env, response, mk_instance_id, mk_log_line_dict),
            'orders/updated': lambda: self._handle_order_update(env, response, mk_instance_id, mk_log_id),
            'orders/create': lambda: self._handle_order_create(env, response, mk_instance_id, mk_log_id)
        }
        # Call the appropriate handler for the webhook type
        if webhook_type in webhook_handlers:
            webhook_handlers[webhook_type]()

    def transform_webhook_response(self, webhook_type, env, mk_instance_id, response):
        webhook_handlers = {
            'customers/create': env['res.partner'].transform_customer_webhook_response_to_graphql,
            'products/create': env['mk.listing'].transform_product_webhook_response_to_graphql,
            'products/update': env['mk.listing'].transform_product_webhook_response_to_graphql,
            'orders/updated': env['sale.order'].transform_shopify_order_webhook_response_to_graphql,
            'orders/create': env['sale.order'].transform_shopify_order_webhook_response_to_graphql
        }
        # Call the appropriate handler for the webhook type
        handler = webhook_handlers.get(webhook_type, False)
        return handler(response, mk_instance_id) if handler else False

    def _handle_product_update(self, env, response, mk_instance_id, mk_log_line_dict):
        # Handle product updates by finding the corresponding listing and updating it
        mk_listing_obj = env['mk.listing']
        listing_id = mk_listing_obj.search([('mk_id', '=', response.get('legacyResourceId')), ('mk_instance_id', '=', mk_instance_id.id)])
        if listing_id:
            mk_listing_obj.with_context(operation_type='webhook', mk_log_line_dict=mk_log_line_dict).create_update_shopify_product(response, mk_instance_id, update_product_price=True,
                                                                                                         is_update_existing_products=True)

    def _handle_product_delete(self, env, response, mk_instance_id, mk_log_line_dict):
        # Handle product deletions by finding the listing and unlinking it
        mk_listing_obj = env['mk.listing']
        listing_id = mk_listing_obj.search([('mk_id', '=', response.get('id')), ('mk_instance_id', '=', mk_instance_id.id)])
        listing_name = listing_id.name
        if listing_id:
            listing_id.unlink()
            # Log the successful deletion of the listing
            log_message = f"Successfully Deleted Listing. Listing Name: {listing_name}, Listing ID: {response.get('id')}"
            mk_log_line_dict['success'].append({'log_message': f'DELETE PRODUCT: {log_message}'})

    def _handle_order_update(self, env, response, mk_instance_id, mk_log_id):
        # Handle order updates by finding the existing order and processing it
        mk_log_line_dict = env.context.get('mk_log_line_dict', {'error': [], 'success': []})
        mk_id = extract_numeric_id(response.get('id'))
        existing_order_id = env['sale.order'].search([('mk_id', '=', mk_id), ('mk_instance_id', '=', mk_instance_id.id)])
        if not existing_order_id:
            _logger.warning(f"SHOPIFY WEBHOOK RECEIVE: Existing Order {mk_id} not found while process while Processing webhook request.")
            return False
        env['sale.order'].with_context(operation_type='webhook', mk_log_id=mk_log_id, mk_log_line_dict=mk_log_line_dict).process_import_order_from_shopify_ts(response, mk_instance_id)
        fulfillment_status = response.get('displayFulfillmentStatus')
        if fulfillment_status in ['PARTIAL', 'FULFILLED']:
            try:
                # Validate and process the Shopify order
                existing_order_id._validate_and_process_shopify_order(response)
                # Process fulfillment for the order
                self.shopify_process_fulfillment(existing_order_id, response, mk_log_id)
                # Process any refunds from Shopify
                existing_order_id.with_context(skip_check_transaction=True)._process_shopify_refund_in_odoo(response)
                # Update order tags if provided in the response
                shopify_tag_vals = existing_order_id.prepare_order_tag_vals(response.get('tags'))
                if shopify_tag_vals and response.get('tags'):
                    existing_order_id.write(shopify_tag_vals)
            except Exception as e:
                # Log any exceptions that occur during order update processing
                log_traceback_for_exception()
                self._handle_exception(env, mk_instance_id, mk_log_id, 'orders/updated', e)

    def _handle_order_create(self, env, response, mk_instance_id, mk_log_id):
        # Handle order creation by finding and creating the order
        mk_log_line_dict = env.context.get('mk_log_line_dict', {'error': [], 'success': []})
        mk_id = extract_numeric_id(response.get('id'))

        existing_order_id = env['sale.order'].search([('mk_id', '=', mk_id), ('mk_instance_id', '=', mk_instance_id.id)])
        if not existing_order_id:
            existing_order_id = env['sale.order'].with_context(operation_type='webhook', mk_log_id=mk_log_id, mk_log_line_dict=mk_log_line_dict).process_import_order_from_shopify_ts(response, mk_instance_id)
        fulfillment_status = response.get('displayFulfillmentStatus')
        if fulfillment_status in ['PARTIAL', 'FULFILLED'] and existing_order_id:
            try:
                # Process fulfillment for the newly created order
                self.shopify_process_fulfillment(existing_order_id, response, mk_log_id)
            except Exception as e:
                # Log any exceptions that occur during order creation processing
                log_traceback_for_exception()
                self._handle_exception(env, mk_instance_id, mk_log_id, 'orders/create', e)
