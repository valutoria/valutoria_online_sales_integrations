import pprint
import logging
import datetime
from odoo.exceptions import UserError
from odoo import models, fields, api, _
from odoo.tools.misc import split_every
from odoo.tools.safe_eval import safe_eval
from dateutil.relativedelta import relativedelta
from psycopg2 import OperationalError
from odoo.addons.valutoria_online_sales_integrations.models.graphql_queries import GET_ORDERS_BY_ID, GET_CUSTOMERS, GET_SPECIFIC_PRODUCT_DATA
from odoo.addons.valutoria_online_sales_integrations.models.misc import log_traceback_for_exception

_logger = logging.getLogger("Teqstars:Base Marketplace")


class MkQueueJob(models.Model):
    _name = "mk.queue.job"
    _inherit = ['portal.mixin', 'mail.thread', 'mail.activity.mixin']
    _description = 'Marketplace Queue Job'
    _order = "id desc"

    @api.depends('mk_queue_line_ids.state')
    def _compute_queue_line_counts_and_state(self):
        for queue in self:
            mk_queue_line_ids = queue.mk_queue_line_ids
            queue.total_count = len(mk_queue_line_ids)
            queue.draft_count = len(mk_queue_line_ids.filtered(lambda x: x.state == 'draft'))
            queue.processed_count = len(mk_queue_line_ids.filtered(lambda x: x.state == 'processed'))
            queue.cancelled_count = len(mk_queue_line_ids.filtered(lambda x: x.state == 'cancelled'))
            queue.failed_count = len(mk_queue_line_ids.filtered(lambda x: x.state == 'failed'))
            queue.listing_count = len(mk_queue_line_ids.mk_listing_id)
            queue.order_count = len(mk_queue_line_ids.order_id)
            if all(line.state == 'processed' or line.state == 'cancelled' for line in mk_queue_line_ids):
                queue.state = 'processed'
            elif all(line.state == 'draft' for line in mk_queue_line_ids):
                queue.state = 'draft'
            elif all(line.state == 'failed' for line in mk_queue_line_ids):
                queue.state = 'failed'
            else:
                queue.state = 'partial_processed'

    name = fields.Char('Name', readonly=True, required=True, default=lambda self: _('New'))
    mk_instance_id = fields.Many2one('mk.instance', "Instance", ondelete='cascade', required=True)
    type = fields.Selection([('customer', 'Customer Import'), ('product', 'Product Import'), ('order', 'Order Import'), ('return', 'Return'), ('shipment', 'Shipment')], required=True)
    state = fields.Selection([('draft', 'Draft'), ('partial_processed', 'Partial Processed'), ('processed', 'Processed'), ('failed', 'Failed')],
        default='draft', compute="_compute_queue_line_counts_and_state", store=True)
    mk_queue_line_ids = fields.One2many("mk.queue.job.line", "queue_id", string="Queue Lines", copy=False)
    mk_log_id = fields.Many2one('mk.log', string="Logs")
    total_count = fields.Integer(string='Total Count', compute='_compute_queue_line_counts_and_state', compute_sudo=True, store=True)
    draft_count = fields.Integer(string='Draft Count', compute='_compute_queue_line_counts_and_state', compute_sudo=True, store=True)
    processed_count = fields.Integer(string='Processed Count', compute='_compute_queue_line_counts_and_state', compute_sudo=True, store=True)
    cancelled_count = fields.Integer(string='Cancelled Count', compute='_compute_queue_line_counts_and_state', compute_sudo=True, store=True)
    failed_count = fields.Integer(string='Fail Count', compute='_compute_queue_line_counts_and_state', compute_sudo=True, store=True)
    no_of_retry_count = fields.Integer(string="Retry Count", help="No of count that queue went in process.", compute_sudo=True, store=True)
    listing_count = fields.Integer(string='Listing Count', compute='_compute_queue_line_counts_and_state', compute_sudo=True, store=True)
    order_count = fields.Integer(string='Order Count', compute='_compute_queue_line_counts_and_state', compute_sudo=True, store=True)
    update_product_price = fields.Boolean("Update Price?", help="If True than it will update price in instance's pricelist.")
    update_existing_product = fields.Boolean("Update Existing Listing?", help="If True than product detail will be updated.")
    queue_line_name = fields.Char(related="mk_queue_line_ids.name", string="Queue Line Name")
    queue_line_id = fields.Char(related="mk_queue_line_ids.mk_id", string="Queue Line ID")

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals['name'] == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('mk.queue.job') or _('New')
        return super().create(vals_list)

    def action_create_queue_lines(self, line_vals):
        self.ensure_one()
        queue_job_line_obj = self.env['mk.queue.job.line']

        if not line_vals:
            return queue_job_line_obj

        # Searching for existing line where created to import same before this request and updating the state to cancelled.
        existing_lines = queue_job_line_obj.search([('mk_id', '=', line_vals.get('mk_id')), ('state', 'in', ['draft', 'failed']), ('queue_id.type', '=', self.type)])
        if existing_lines:
            existing_lines.write({'state': 'cancelled'})
        line_vals.update({'queue_id': self.id})
        queue_ids = existing_lines.mapped('queue_id')
        for queue_id in queue_ids:
            if all(line.state == 'processed' or line.state == 'cancelled' for line in queue_id.mk_queue_line_ids):
                queue_id.manage_queue_activity('cancel')
        return queue_job_line_obj.create(line_vals)

    def action_view_queue_lines(self):
        action = self.env.ref('valutoria_online_sales_integrations.action_queue_job_line_all').read()[0]
        context = {}
        if self.env.context.get('show_draft', False):
            context.update({'search_default_draft': 1})
        elif self.env.context.get('show_processed', False):
            context.update({'search_default_processed': 1})
        elif self.env.context.get('show_failed', False):
            context.update({'search_default_failed': 1})
        elif self.env.context.get('show_cancelled', False):
            context.update({'search_default_cancelled': 1})
        action['context'] = context
        return action

    def action_view_queue_listings(self):
        action = self.sudo().env.ref('valutoria_online_sales_integrations.action_marketplace_listing_all').read()[0]
        action['domain'] = [('id', 'in', self.mk_queue_line_ids.mk_listing_id.ids)]
        return action

    def action_view_queue_orders(self):
        action = self.sudo().env.ref('valutoria_online_sales_integrations.action_marketplace_orders').read()[0]
        action['domain'] = [('id', 'in', self.mk_queue_line_ids.order_id.ids)]
        return action

    def action_click_on_retry_count(self):
        return True

    def _check_cron_running_status(self):
        try:
            process_queue_cron_id = self.env.ref('valutoria_online_sales_integrations.mk_process_queue_job')
            self.env['mk.operation']._check_process_cron_job(process_queue_cron_id)
        except Exception:
            cron_message = _("Restricted! The processing of Queue Job is already running. Proceeding with this action may result in duplicate records.")
            raise UserError(cron_message)
        return True

    def do_process(self, cron=False):
        self.ensure_one()
        # Check if schedule action is already running.
        if not cron and not self._check_cron_running_status():
            return False
        if not self.mk_log_id:
            mk_log_id = self.env['mk.log'].create_update_log(mk_instance_id=self.mk_instance_id, operation_type='import')
            self.mk_log_id = mk_log_id.id
        else:
            mk_log_id = self.mk_log_id
        self.env.cr.commit()
        mk_log_line_dict = self.env.context.get('mk_log_line_dict', {'error': [], 'success': []})
        if hasattr(self, '%s_%s_queue_process' % (self.mk_instance_id.marketplace, self.type)):
            getattr(self.with_context({'mk_log_line_dict': mk_log_line_dict, 'hide_notification': not cron}),
                    '%s_%s_queue_process' % (self.mk_instance_id.marketplace, self.type))()
            if all(line.state == 'processed' for line in self.mk_queue_line_ids):
                self.manage_queue_activity('complete')
            if all(line.state == 'processed' or line.state == 'cancelled' for line in self.mk_queue_line_ids):
                self.manage_queue_activity('cancel')
        if not mk_log_id.log_line_ids:
            mk_log_id.unlink()
        return True

    def cron_do_process(self):
        for record in self.search(
                [('state', 'not in', ['failed', 'processed']), '|', ('no_of_retry_count', '<', 3), ('no_of_retry_count', '=', False), ('mk_instance_id.state', '=', 'confirmed')],
                order='id'):
            try:
                salesperson_user_id = record.mk_instance_id.salesperson_user_id
                if salesperson_user_id:
                    record.with_user(salesperson_user_id).do_process(cron=True)
                else:
                    record.do_process(cron=True)
            except Exception as e:
                record.message_post(body='Facing issue while process Queue {}, ERROR: {}'.format(record.name, e))
            finally:
                if record.no_of_retry_count == 2 and record.failed_count:
                    record.create_activity_action(
                        "System tried 3 times to process queue but something went wrong! Therefor, Manual attention needed to process failed queue lines.")
                record.no_of_retry_count += 1
            self.env.cr.commit()
        return True

    def action_mark_as_complete(self):
        queue_line_ids = self.mk_queue_line_ids.filtered(lambda x: x.state in ['draft', 'failed'])
        for line in queue_line_ids:
            line.write({'state': 'cancelled'})
        self.message_post(body=_("Queue lines were manually set to cancelled : %s") % (', '.join(queue_line_ids.mapped('mk_id'))))
        self.manage_queue_activity('cancel')
        return True

    def create_activity_action(self, activity_note):
        mail_activity_obj = self.env['mail.activity']
        mk_instance_id, model_id, date_deadline = self.mk_instance_id, False, False
        activity_date_deadline_range_type = mk_instance_id.activity_date_deadline_range_type
        activity_date_deadline_range = mk_instance_id.activity_date_deadline_range
        activity_type_id = mk_instance_id.mk_activity_type_id
        model_id = self.env['ir.model'].search([('model', '=', 'mk.queue.job')]).id
        if activity_type_id and activity_date_deadline_range_type:
            date_deadline = fields.Date.context_today(mk_instance_id) + relativedelta(**{activity_date_deadline_range_type: activity_date_deadline_range})
            queue_activity_user_ids = self.activity_ids.user_id.ids
            for user_id in mk_instance_id.activity_user_ids:
                if not any(user_id.id == existing_user_id for existing_user_id in queue_activity_user_ids):
                    vals = {'activity_type_id': activity_type_id.id,
                            'note': activity_note,
                            'res_id': self.id,
                            'user_id': user_id.id,
                            'res_model_id': model_id,
                            'date_deadline': date_deadline}
                    try:
                        mail_activity_obj.create(vals)
                    except Exception as e:
                        _logger.error("Error while creating activity, ERROR: {}".format(e))

    def do_retry_failed(self):
        if not self.mk_log_id:
            mk_log_id = self.env['mk.log'].create_update_log(mk_instance_id=self.mk_instance_id, operation_type='import')
            self.mk_log_id = mk_log_id.id
        else:
            mk_log_id = self.mk_log_id
        if hasattr(self, '%s_%s_retry_failed_queue' % (self.mk_instance_id.marketplace, self.type)):
            getattr(self.with_context(mk_log_id=mk_log_id), '%s_%s_retry_failed_queue' % (self.mk_instance_id.marketplace, self.type))()
        if all(line.state == 'processed' for line in self.mk_queue_line_ids):
            self.manage_queue_activity('complete')
        return True

    @api.autovacuum
    def _do_queue_clean(self):
        try:
            threshold = datetime.datetime.now() - relativedelta(days=10)
            self.env.cr.execute("SELECT id FROM mk_queue_job WHERE create_date < %s and state = 'processed'", (threshold,))
            res = self.env.cr.fetchall()
            mk_queue_job_ids = [res_id[0] for res_id in res]
            for mk_queue_job_batch in split_every(100, mk_queue_job_ids, piece_maker=tuple):
                mk_queue_job_batch = tuple(mk_queue_job_batch)
                self.env.cr.execute("DELETE FROM mail_message WHERE model='mk.queue.job' AND res_id IN %s", (mk_queue_job_batch,))
                self.env.cr.execute("DELETE FROM mk_queue_job WHERE id IN %s", (mk_queue_job_batch,))
        except Exception as e:
            _logger.error('Error while cleaning queue job log: {} '.format(e))

    def manage_queue_activity(self, action):
        """
        Manage queue activities based on the specified action.

        :param action: A string that determines the action to be performed on the queue activities.
                       Acceptable values are 'complete' to mark activities as done or 'cancel' to delete them.
        :return: True if the action was performed, False otherwise.
        """
        model_id = self.env['ir.model'].search([('model', '=', 'mk.queue.job')]).id

        # Search for mail activities related to the current record and model
        activity_ids = self.env['mail.activity'].search([('res_id', '=', self.id), ('res_model_id', '=', model_id)])
        if activity_ids:
            if action == 'complete':
                activity_ids.action_done()  # Mark activities as completed
            elif action == 'cancel':
                activity_ids.unlink()  # Delete activities
        return True

    # Shopify methods

    def validate_api_graphql_data(self, line, import_data):
        type = self.type
        if type == 'customer' and any(key in import_data for key in ['default_address', 'first_name', 'last_name']):
            log_message = f"PROCESS CUSTOMER: Old data format detected. This queue line uses the deprecated REST API. The connector now uses GraphQL. Marked as 'failed' \u2014 please  \U0001f501 Retry Failed Lines."
            self.env['mk.log'].create_update_log(mk_log_id=line.queue_id.mk_log_id, mk_instance_id=self.mk_instance_id,
                                                 mk_log_line_dict={'error': [{'log_message': log_message, 'queue_job_line_id': line and line.id or False}]})
            line.write({'state': 'failed', 'processed_date': fields.Datetime.now()})
            return False

        return True

    def shopify_customer_queue_process(self, draft_queue_line_id=None):
        res_partner_obj = self.env['res.partner']
        draft_queue_line_ids = draft_queue_line_id if draft_queue_line_id else self.mk_queue_line_ids.filtered(lambda x: x.state in ['draft', 'failed'])
        for line in draft_queue_line_ids:
            customer_name = ''
            try:
                customer_dict = safe_eval(line.data_to_process)
                customer_name = customer_dict.get('name')
                if not self.validate_api_graphql_data(line, customer_dict):
                    continue
                with self.env.cr.savepoint():
                    partner_id = res_partner_obj.with_context(queue_line_id=line, mk_log_id=line.queue_id.mk_log_id).create_update_shopify_customers(customer_dict, self.mk_instance_id)
                if partner_id:
                    line.write({'state': 'processed', 'processed_date': fields.Datetime.now()})
                else:
                    line.write({'state': 'failed', 'processed_date': fields.Datetime.now()})

            except OperationalError:
                self.env.cr.rollback()
            except Exception as e:
                log_traceback_for_exception()
                self.env.cr.rollback()
                log_message = f"PROCESS CUSTOMER: Error while processing Marketplace Customer {customer_name}, ERROR: {e}"
                self.env['mk.log'].create_update_log(mk_log_id=line.queue_id.mk_log_id, mk_instance_id=self.mk_instance_id,
                                                     mk_log_line_dict={'error': [{'log_message': log_message, 'queue_job_line_id': line and line.id or False}]})
                line.write({'state': 'failed', 'processed_date': fields.Datetime.now()})
            self._cr.commit()

        return True

    def shopify_order_queue_process(self, skip_api_call=None, draft_queue_line_id=None):
        sale_order_obj, mk_instance_id, shopify_location_obj = self.env['sale.order'], self.mk_instance_id, self.env['shopify.location.ts']
        draft_queue_line_ids = draft_queue_line_id if draft_queue_line_id else self.mk_queue_line_ids.filtered(lambda x: x.state in ['draft', 'failed'])
        if not skip_api_call:
            shopify_location_obj.import_location_from_shopify(mk_instance_id)
        for line in draft_queue_line_ids:
            order_name = ''
            try:
                shopify_order_dict = safe_eval(line.data_to_process)
                order_name = shopify_order_dict.get('name')
                with self.env.cr.savepoint():
                    order_id = sale_order_obj.with_context(queue_line_id=line, skip_queue_change_state=True, mk_log_id=line.queue_id.mk_log_id).process_import_order_from_shopify_ts(shopify_order_dict, mk_instance_id)
                if order_id:
                    line.write({'state': 'processed', 'processed_date': fields.Datetime.now(), 'order_id': order_id.id if order_id and not isinstance(order_id, bool) else False})
                else:
                    line.write({'state': 'failed', 'processed_date': fields.Datetime.now()})
            except OperationalError:
                self.env.cr.rollback()
            except Exception as e:
                log_traceback_for_exception()
                self.env.cr.rollback()
                log_message = f"PROCESS ORDER: Error while processing Marketplace Order {order_name}, ERROR: {e}"
                self.env['mk.log'].create_update_log(mk_log_id=line.queue_id.mk_log_id, mk_instance_id=mk_instance_id,
                                                     mk_log_line_dict={'error': [{'log_message': log_message, 'queue_job_line_id': line and line.id or False}]})
                line.write({'state': 'failed', 'processed_date': fields.Datetime.now()})
            self.env.cr.commit()
        if not self.env.context.get('hide_notification', False):
            error_count = self.env['mk.queue.job.line'].search_count([('state', '=', 'failed'), ('id', 'in', draft_queue_line_ids.ids)])
            success_count = self.env['mk.queue.job.line'].search_count([('state', '=', 'processed'), ('id', 'in', draft_queue_line_ids.ids)])
            mk_instance_id.send_smart_notification('is_order_create', 'error', error_count)
            mk_instance_id.send_smart_notification('is_order_create', 'success', success_count)
            if error_count:
                self.create_activity_action("Please check queue job for its fail reason.")

    def shopify_product_queue_process(self, draft_queue_line_id=None):
        """
        Task: T5986 - Populate New Sales Channel Field for Existing Entries
        Raise a validation error when, after migration, the user first tries to update listings without assigning sales channels to all listings.
        """
        mk_instance_id, listing_obj = self.mk_instance_id, self.env['mk.listing']
        if mk_instance_id.need_sync_shopify_sales_channels:
            listing_obj.show_shopify_sales_channel_action_required_warning(self.mk_instance_id)
        draft_queue_line_ids = draft_queue_line_id if draft_queue_line_id else self.mk_queue_line_ids.filtered(lambda x: x.state in ['draft', 'failed'])
        for line in draft_queue_line_ids:
            product_name = ''
            try:
                shopify_product_dict = safe_eval(line.data_to_process)
                product_name = shopify_product_dict.get('name')
                mk_listing_id = self.env['mk.listing'].search([('mk_instance_id', '=', mk_instance_id.id), ('mk_id', '=', line.mk_id)])
                is_update_existing_products = True if not mk_listing_id else line.queue_id.update_existing_product
                update_product_price = True if not mk_listing_id else line.queue_id.update_product_price
                with self.env.cr.savepoint():
                    mk_listing_id = listing_obj.with_context(queue_line_id=line, mk_log_id=line.queue_id.mk_log_id).create_update_shopify_product(shopify_product_dict, mk_instance_id, update_product_price=update_product_price, is_update_existing_products=is_update_existing_products)
                if mk_listing_id:
                    line.write({'state': 'processed', 'processed_date': fields.Datetime.now(), 'mk_listing_id': mk_listing_id.id if mk_listing_id and not isinstance(mk_listing_id, bool) else False})
                else:
                    line.write({'state': 'failed', 'processed_date': fields.Datetime.now()})
            except OperationalError:
                self.env.cr.rollback()
            except Exception as e:
                log_traceback_for_exception()
                self.env.cr.rollback()
                log_message = f"PROCESS LISTING: Error while processing Marketplace Listing {product_name}, ERROR: {e}"
                self.env['mk.log'].create_update_log(mk_log_id=line.queue_id.mk_log_id, mk_instance_id=mk_instance_id,
                                                     mk_log_line_dict={'error': [{'log_message': log_message, 'queue_job_line_id': line and line.id or False}]})
                line.write({'state': 'failed', 'processed_date': fields.Datetime.now()})

            self._cr.commit()
        if not self.env.context.get('hide_notification', False):
            success_count = self.env['mk.queue.job.line'].search_count([('state', '=', 'processed'), ('id', 'in', draft_queue_line_ids.ids)])
            error_count = self.env['mk.queue.job.line'].search_count([('state', '=', 'failed'), ('id', 'in', draft_queue_line_ids.ids)])
            mk_instance_id.send_smart_notification('is_product_import', 'error', error_count)
            mk_instance_id.send_smart_notification('is_product_import', 'success', success_count)

    def shopify_product_retry_failed_queue(self):
        failed_queue_line_ids = self.mk_queue_line_ids.filtered(lambda ql: ql.state == 'failed')
        failed_queue_line_ids and failed_queue_line_ids.shopify_product_retry_failed_queue()
        return True

    def shopify_order_retry_failed_queue(self):
        failed_queue_line_ids = self.mk_queue_line_ids.filtered(lambda ql: ql.state == 'failed')
        failed_queue_line_ids and failed_queue_line_ids.shopify_order_retry_failed_queue()
        return True

    def shopify_customer_retry_failed_queue(self):
        failed_queue_line_ids = self.mk_queue_line_ids.filtered(lambda ql: ql.state == 'failed')
        failed_queue_line_ids and failed_queue_line_ids.shopify_customer_retry_failed_queue()
        return True


class MkQueueJobLine(models.Model):
    _name = "mk.queue.job.line"
    _description = 'Queue Line'

    name = fields.Char(string="Name", required=True)
    mk_id = fields.Char("Marketplace ID", copy=False)
    state = fields.Selection([('draft', 'Draft'), ('processed', 'Processed'), ("cancelled", "Cancelled"), ('failed', 'Failed')], default='draft')
    queue_id = fields.Many2one("mk.queue.job", string="Queue", ondelete='cascade', required=True)
    log_line_ids = fields.One2many("mk.log.line", "queue_job_line_id", string="Log Lines")
    mk_instance_id = fields.Many2one('mk.instance', string='Instance', related='queue_id.mk_instance_id', store=False)
    processed_date = fields.Datetime("Processed At", readonly=True)
    data_to_process = fields.Text("Data", copy=False)
    order_id = fields.Many2one("sale.order", string="Order", copy=False, default=False)
    mk_listing_id = fields.Many2one("mk.listing", string="Listing", copy=False, default=False)

    def do_retry_failed(self):
        if not self.queue_id.mk_log_id:
            mk_log_id = self.env['mk.log'].create_update_log(mk_instance_id=self.mk_instance_id, operation_type='import')
            self.queue_id.mk_log_id = mk_log_id.id
        else:
            mk_log_id = self.queue_id.mk_log_id
        if hasattr(self, '%s_%s_retry_failed_queue' % (self.queue_id.mk_instance_id.marketplace, self.queue_id.type)):
            getattr(self.with_context(mk_log_id=mk_log_id), '%s_%s_retry_failed_queue' % (self.queue_id.mk_instance_id.marketplace, self.queue_id.type))()
        if all(line.state == 'processed' for line in self.queue_id.mk_queue_line_ids):
            self.queue_id.manage_queue_activity('complete')
        return True

    def do_open_record(self):
        record = self.order_id or self.mk_listing_id
        if not record:
            return True
        action = {'res_model': record._name, 'type': 'ir.actions.act_window', 'target': 'current'}
        action.update({'view_mode': 'form', 'res_id': record.id})
        return action

    # Shopify methods

    def shopify_product_retry_failed_queue(self):
        """
        Task: T5836 - Migrate Shopify to v19
        Migrated from Shopify REST API to GraphQL API.
        """
        queue_id = self.mapped('queue_id')
        queue_id.mk_instance_id.connection_to_shopify()
        for line in self.filtered(lambda x: x.mk_id):
            variables = {"productId": f"gid://shopify/Product/{line.mk_id}"}
            product_res = queue_id.mk_instance_id.execute_graphql_query(GET_SPECIFIC_PRODUCT_DATA, variables)
            shopify_product_dict = product_res.get('data', {}).get('product', {}) if isinstance(product_res, dict) else {}
            line.write({'state': 'draft', 'data_to_process': pprint.pformat(shopify_product_dict)})
            line.queue_id.with_context(hide_notification=True).shopify_product_queue_process(draft_queue_line_id=line)
        return True

    def shopify_order_retry_failed_queue(self):
        queue_id = self.mapped('queue_id')
        queue_id.mk_instance_id.connection_to_shopify()
        for line in self.filtered(lambda x: x.mk_id):
            variables = {"orderId": f"gid://shopify/Order/{line.mk_id}"}
            res = queue_id.mk_instance_id.execute_graphql_query(GET_ORDERS_BY_ID, variables)
            order_vals = res.get('data', {}).get('order', {}) if isinstance(res, dict) else {}
            line.write({'state': 'draft', 'data_to_process': pprint.pformat(order_vals)})
            line.queue_id.with_context(hide_notification=True).shopify_order_queue_process(skip_api_call=True, draft_queue_line_id=line)
        return True

    def shopify_customer_retry_failed_queue(self):
        queue_id = self.mapped('queue_id')
        queue_id.mk_instance_id.connection_to_shopify()
        for line in self.filtered(lambda x: x.mk_id):
            variables = {"customerID": f"gid://shopify/Customer/{line.mk_id}"}
            res = self.queue_id.mk_instance_id.execute_graphql_query(GET_CUSTOMERS, variables)
            customers = res.get('data', {}).get('customer', {}) if isinstance(res, dict) else {}
            line.write({'state': 'draft', 'data_to_process': pprint.pformat(customers)})
            line.queue_id.with_context(hide_notification=True).shopify_customer_queue_process(draft_queue_line_id=line)
        return True
