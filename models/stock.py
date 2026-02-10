from odoo import models, fields, _
from odoo.addons.valutoria_online_sales_integrations import shopify
from odoo.addons.valutoria_online_sales_integrations.models.graphql_queries import UPDATE_PICKUP_STATUS, GET_ORDERS_BY_ID
from odoo.addons.valutoria_online_sales_integrations.models.misc import extract_numeric_id


class StockMove(models.Model):
    _inherit = "stock.move"

    def _get_new_picking_values(self):
        res = super(StockMove, self)._get_new_picking_values()
        order_id = self.sale_line_id.order_id
        if order_id.mk_id:
            res.update({'mk_instance_id': order_id.mk_instance_id.id})
            if order_id.updated_in_marketplace:
                res.update({'updated_in_marketplace': True})
        return res

    def _action_assign(self, force_qty=False):
        # Set the instance in drop-ship delivery orders.
        res = super(StockMove, self)._action_assign(force_qty=force_qty)
        picking_ids = self.filtered(lambda x: x.picking_id.sale_id and x.picking_id.sale_id.mk_instance_id and not x.picking_id.mk_instance_id).mapped('picking_id')
        for picking_id in picking_ids:
            picking_id.write({'mk_instance_id': picking_id.sale_id.mk_instance_id.id})
        return res

    def _assign_picking_post_process(self, new=False):
        res = super(StockMove, self)._assign_picking_post_process(new=new)
        if new:
            # Base: set scheduled_date from context
            if self.env.context.get('create_date', False):
                order_id = self.sale_line_id.order_id
                if order_id.mk_id:
                    picking_id = self.mapped('picking_id')
                    picking_id.scheduled_date = self.env.context.get('create_date')

            # Shopify: mark fulfilled orders as updated
            order_id = self.sale_line_id.order_id
            if order_id.marketplace == 'shopify' and order_id.fulfillment_status == 'FULFILLED':
                picking_id = self.mapped('picking_id')
                picking_id and picking_id.write({'updated_in_marketplace': True, 'is_marketplace_exception': False, 'exception_message': False})
        return res


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    updated_in_marketplace = fields.Boolean("Updated in Marketplace?", default=False, copy=False)
    cancel_in_marketplace = fields.Boolean("Cancel in Marketplace", default=False, copy=False)
    mk_instance_id = fields.Many2one('mk.instance', "Marketplace Instance", ondelete='cascade', copy=False)
    marketplace = fields.Selection(related="mk_instance_id.marketplace", string='Marketplace')
    no_of_retry_count = fields.Integer(string="Retry Count", help="No of count that queue went in process.", compute_sudo=True)
    is_marketplace_exception = fields.Boolean(string="Marketplace Exception?", copy=False, help="Technical field to filter out problematic records from update order status process.")
    exception_message = fields.Text(string="Marketplace Exception Message", copy=False)
    is_fbm_order = fields.Boolean(string="Is Fulfillment By Marketplace Order?", copy=False)

    # Shopify fields
    shopify_fulfillment_id = fields.Char(string='Fulfillment ID', copy=False)

    def update_order_status_to_marketplace(self):
        """
        Calling hook type method to update order status. Just need to add hook type method in individual marketplace app.
        :return: True
        """
        if hasattr(self, '%s_update_order_status_to_marketplace' % self.mk_instance_id.marketplace):
            getattr(self, '%s_update_order_status_to_marketplace' % self.mk_instance_id.marketplace)()
        return True

    def _action_done(self):
        res = super(StockPicking, self)._action_done()
        for picking_id in self:
            if picking_id.sale_id.invoice_status == 'invoiced':
                continue
            marketplace_workflow_id = picking_id.sale_id.order_workflow_id
            delivery_lines = picking_id.move_line_ids.filtered(lambda l: l.product_id.invoice_policy == 'delivery')
            if delivery_lines and marketplace_workflow_id and marketplace_workflow_id.is_create_invoice and picking_id.picking_type_id.code == 'outgoing':
                picking_id.sale_id.with_context(manual_validate=True).process_invoice(marketplace_workflow_id)
        return res

    def do_marked_as_updated_in_odoo(self):
        self.ensure_one()
        self.updated_in_marketplace = True
        self.is_marketplace_exception = False

    # Shopify methods

    def shopify_update_order_status_to_marketplace(self):
        self.mk_instance_id.connection_to_shopify()
        self.process_update_order_status_shopify(manual_process=True)
        return True

    def update_pickup_order_status_to_shopify(self, mk_instance_id, fulfillment_order_ids):
        is_fully_updated, error = True, ""
        for fulfillment_order_id in fulfillment_order_ids:

            variables = {
                "fulfillmentOrderId": f"gid://shopify/FulfillmentOrder/{fulfillment_order_id}"
            }
            response = mk_instance_id.execute_graphql_query(UPDATE_PICKUP_STATUS, variables)

            # Parse the response
            if response.get("data") and response["data"]["fulfillmentOrderLineItemsPreparedForPickup"]["userErrors"]:
                errors = response["data"]["fulfillmentOrderLineItemsPreparedForPickup"]["userErrors"]
                error_message = ", ".join(error['message'] for error in errors)
                is_fully_updated = False
                error = f"UPDATE ORDER STATUS: Errors for fulfillment order {fulfillment_order_id}: {error_message}"
        return is_fully_updated, error

    def process_update_order_status_shopify(self, manual_process=False):
        self.ensure_one()
        mk_log_line_dict = self.env.context.get('mk_log_line_dict', {'error': [], 'success': []})
        order_id = self.sale_id
        if not order_id:
            log_message = 'UPDATE ORDER STATUS: There is no Sale Order not linked with this Delivery.'
            not manual_process and mk_log_line_dict['error'].append({'log_message': log_message})
            self.write({'is_marketplace_exception': True, 'exception_message': log_message})
            return False
        if not order_id.mk_id:
            log_message = f'UPDATE ORDER STATUS: Cannot find Marketplace Identification in Sale order {order_id.name}.'
            not manual_process and mk_log_line_dict['error'].append({'log_message': log_message})
            self.write({'is_marketplace_exception': True, 'exception_message': log_message})
            return False
        try:
            variables = {"orderId": f"gid://shopify/Order/{order_id.mk_id}"}
            res = order_id.mk_instance_id.execute_graphql_query(GET_ORDERS_BY_ID, variables)
            shopify_order_dict = res.get('data', {}).get('order', {}) if isinstance(res, dict) else {}
            if not shopify_order_dict:
                log_message = f'UPDATE ORDER STATUS: Order {order_id.name} not found in Shopify using Shopify ID {order_id.mk_id}.'
                self.write({'is_marketplace_exception': True, 'exception_message': log_message})
                not manual_process and mk_log_line_dict['error'].append({'log_message': log_message})
                self.env.cr.commit()
                return False

            if shopify_order_dict.get('cancelledAt') and shopify_order_dict.get('cancelReason'):
                log_message = f'UPDATE ORDER STATUS: Shopify order {order_id.name} is already cancelled in Shopify.'
                self.write({'is_marketplace_exception': True, 'exception_message': log_message})
                not manual_process and mk_log_line_dict['success'].append({'log_message': log_message})
                self.env.cr.commit()
                return False

            if shopify_order_dict.get('displayFulfillmentStatus') == 'FULFILLED':
                self.write({'updated_in_marketplace': True, 'is_marketplace_exception': False, 'exception_message': False})
                order_id.write({'updated_in_marketplace': True})
                not manual_process and mk_log_line_dict['success'].append({'log_message': f'UPDATE ORDER STATUS: Shopify order {order_id.name} is already updated in Shopify.'})
                self.env.cr.commit()
                return True

            if shopify_order_dict.get('displayFinancialStatus') == 'REFUNDED':
                log_message = f'UPDATE ORDER STATUS: You cannot fulfill Shopify order {order_id.name} because it is refunded in Shopify.'
                self.write({'is_marketplace_exception': True, 'exception_message': log_message})
                not manual_process and mk_log_line_dict['success'].append({'log_message': log_message})
                self.env.cr.commit()
                return False

            order_id.fetch_order_fulfillment_location_from_shopify(order_id.mk_instance_id, shopify_order_dict)
            if order_id.is_pickup:
                if shopify_order_dict.get('pickup_status', "") == 'IN_PROGRESS':
                    self.write({'updated_in_marketplace': True, 'is_marketplace_exception': False, 'exception_message': False})
                    order_id.write({'updated_in_marketplace': True})
                    not manual_process and mk_log_line_dict['success'].append({'log_message': 'UPDATE ORDER STATUS: Shopify order {order_id.name} is already updated in Shopify.'})
                    self.env.cr.commit()
                    return True
                fulfillment_order_id_list = [line.get('fulfillment_order_id') for line in shopify_order_dict.get('line_items', {})]
                if not isinstance(fulfillment_order_id_list, list):
                    fulfillment_order_id_list = [fulfillment_order_id_list]
                fulfillment_order_id_list = list(set(fulfillment_order_id_list))
                is_fully_updated, log_message = self.update_pickup_order_status_to_shopify(order_id.mk_instance_id, fulfillment_order_id_list)
                if not is_fully_updated:
                    self.write({'is_marketplace_exception': True, 'exception_message': log_message})
                    not manual_process and mk_log_line_dict['success'].append({'log_message': log_message})
                    self.env.cr.commit()
                    return False
            not order_id.is_pickup and order_id.update_shopify_order_line_location(shopify_order_dict)
            self.process_picking_for_update_order_status_in_shopify(order_id, shopify_order_dict, manual_process)
        except Exception as e:
            not manual_process and mk_log_line_dict['error'].append({'log_message': f'UPDATE ORDER STATUS: Shopify order {order_id.name}, ERROR: {e}.'})
            return False
        if all(order_id.order_line.mapped('move_ids').mapped('picking_id').mapped('updated_in_marketplace')):
            order_id.write({'fulfillment_status': 'FULFILLED', 'updated_in_marketplace': True})
        self.env.cr.commit()
        return True

    def process_picking_for_update_order_status_in_shopify(self, order_id, shopify_order_dict, manual_process=False):
        mk_log_line_dict = self.env.context.get('mk_log_line_dict', {'error': [], 'success': []})
        picking_vals = {'updated_in_marketplace': True, 'is_marketplace_exception': False, 'exception_message': False}
        if not order_id.is_pickup:
            if not order_id.order_line.mapped('mk_id'):
                log_message = f'Cannot update order status because Shopify Order Line ID not found in Order {order_id.name}'
                mk_log_line_dict['error'].append({'log_message': f'UPDATE ORDER STATUS: {log_message}'})
                self.write({'is_marketplace_exception': True, 'exception_message': log_message})
                return False

            fulfillment_result = self.update_fulfillment_value_to_shopify(order_id, shopify_order_dict)
            picking_vals.update({'shopify_fulfillment_id': fulfillment_result.id})

        self.write(picking_vals)
        if not manual_process:
            mk_log_line_dict['success'].append({'log_message': f'UPDATE ORDER STATUS: Successfully updated Shopify order {order_id.name}'})
        return True

    def update_fulfillment_value_to_shopify(self, shopify_order_id, shopify_order_dict):
        mk_log_line_dict = self.env.context.get('mk_log_line_dict', {'error': [], 'success': []})
        line_item_dict = self.shopify_prepare_fulfillment_line_vals(shopify_order_dict)
        if not line_item_dict:
            log_message = f'Order lines not found for Shopify Order {shopify_order_id.name} while trying to update Order status'
            mk_log_line_dict['error'].append({'log_message': f'UPDATE ORDER STATUS: {log_message}'})
            self.write({'is_marketplace_exception': True, 'exception_message': log_message})
            return False

        tracking_info = {"number": self.carrier_tracking_ref or '',
                         "url": self.carrier_tracking_url or '',
                         "company": self.carrier_id and self.carrier_id.shopify_code or self.carrier_id.name or ''}
        for fulfillment_order_id in line_item_dict:
            line_item_list = line_item_dict.get(fulfillment_order_id)
            # location_name_list.append(location_id)
            # thanks to https://stackoverflow.com/a/9427216
            # below line is used to remove duplicate dict because in Kit type product it may be possible that duplicate line dict will be created.
            line_item_list = [dict(t) for t in {tuple(d.items()) for d in line_item_list}]
            try:
                fulfillment_result = shopify.Fulfillment.create({'tracking_info': tracking_info,
                                                                 'line_items_by_fulfillment_order': [{"fulfillment_order_id": fulfillment_order_id,
                                                                                                      "fulfillment_order_line_items": line_item_list}],
                                                                 'notify_customer': shopify_order_id.mk_instance_id.is_notify_customer})
            except Exception as e:
                log_message = f'Error while trying to update Order status of Shopify Order {shopify_order_id}.ERROR: {e}'
                mk_log_line_dict['error'].append({'log_message': f'UPDATE ORDER STATUS: {log_message}'})
                self.write({'is_marketplace_exception': True, 'exception_message': log_message})
                return False
            if fulfillment_result and fulfillment_result.errors and fulfillment_result.errors.errors:
                errors = ",".join(error for error in fulfillment_result.errors.errors.get('base'))
                log_message = f'Shopify Order {shopify_order_id.name} is not updated due to some issue. REASON: {errors}'
                mk_log_line_dict['error'].append({'log_message': f'UPDATE ORDER STATUS: {log_message}'})
                self.write({'is_marketplace_exception': True, 'exception_message': log_message})
                return False
        return fulfillment_result

    def shopify_prepare_fulfillment_line_vals(self, shopify_order_dict):
        self.ensure_one()
        line_item_dict = {}
        mrp = self.mk_instance_id._is_module_installed('mrp')
        # refund_line_item_dict = self._get_shopify_refund_line_ids(shopify_order_dict) # Try to manage removed line or quantity, but as from odoo it many possible that multiple pickings are created for the fulfillment, so we can't manage removed or adjusted (Edited Orders).
        for move in self.move_ids:
            line_mk_id = move.sale_line_id.mk_id and int(move.sale_line_id.mk_id) or False
            if int(move.quantity) > 0 and line_mk_id:
                if mrp and self.env['mrp.bom'].sudo()._bom_find(move.sale_line_id.product_id, bom_type='phantom'):
                    quantity = move.sale_line_id.product_uom_qty
                else:
                    quantity = move.quantity
                # Try to manage removed line or quantity, but as from odoo it many possible that multiple pickings are created for the fulfillment, so we can't manage removed or adjusted (Edited Orders).
                # if refund_line_item_dict.get(line_mk_id):
                #     quantity = quantity - refund_line_item_dict.get(line_mk_id)
                #     if quantity < 1:
                #         continue
                fulfilment_line = [line_item for line_item in shopify_order_dict.get('lineItems').get('nodes', {}) if extract_numeric_id(line_item.get('id')) == line_mk_id]
                if fulfilment_line:
                    fulfillment_order_id = fulfilment_line[0].get('fulfillment_order_id')
                    fulfillment_order_line_item_id = fulfilment_line[0].get('fulfillment_order_line_item_id')
                    if fulfillment_order_id:
                        existing_line_item = line_item_dict.get(fulfillment_order_id)
                        if existing_line_item:
                            existing_line_item.append({'id': fulfillment_order_line_item_id, 'quantity': int(quantity)})
                        else:
                            line_item_dict.update({fulfillment_order_id: [{'id': fulfillment_order_line_item_id, 'quantity': int(quantity)}]})
                    else:
                        line_item_dict.update({fulfillment_order_id: [{'id': fulfillment_order_line_item_id, 'quantity': int(quantity)}]})
        return line_item_dict

    def _send_confirmation_email(self):
        newself = self
        for stock_pick in self.filtered(lambda p: p.company_id.stock_move_email_validation and p.picking_type_id.code == 'outgoing'):
            if stock_pick.sale_id.marketplace == 'shopify' and stock_pick.sale_id.mk_instance_id.is_notify_customer:
                newself -= stock_pick
        return super(StockPicking, newself)._send_confirmation_email()


class StockQuant(models.Model):
    _inherit = 'stock.quant'

    def create_or_update_inventory_quant(self, location_id, product_id, quantity, name="", auto_validate=False):
        inventory_quant = self.search([('location_id', '=', location_id), ('product_id', '=', product_id.id)])
        if inventory_quant:
            inventory_quant.write({'inventory_quantity': quantity})
        else:
            inventory_quant = self.with_context(inventory_mode=True).create({'product_id': product_id.id, 'location_id': location_id, 'inventory_quantity': quantity})
        if auto_validate and product_id.tracking not in ['lot', 'serial']:
            inventory_quant.with_context(inventory_name=name).action_apply_inventory()
        return inventory_quant
