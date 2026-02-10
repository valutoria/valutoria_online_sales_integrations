from datetime import timedelta

from odoo import api, models, fields, tools, _
from odoo.exceptions import UserError
from odoo.addons.valutoria_online_sales_integrations.models.exceptions import MarketplaceException

SHOPIFY_OPERATIONS = [('import', 'Import'),
                      ('export', 'Export')]

SHOPIFY_IMPORT_OPERATIONS = [('import_customers', 'Import Customers'),
                             ('import_orders', 'Import Orders'),
                             ('import_listings', 'Import Listings'),
                             ('import_stock', 'Import Inventory'),
                             ('import_payout_report', 'Import Payout Report'),
                             ('import_collections', 'Import Collections')]

SHOPIFY_EXPORT_OPERATIONS = [('export_listings', 'Export Listings'),
                             ('update_listings', 'Update Listings'),
                             ('update_prices', 'Export Prices'),
                             ('update_stock', 'Export Inventory'),
                             ('update_order_status', 'Export Tracking Details'),
                             ('export_collections', 'Export Collections'),
                             ('update_collections', 'Update Collections')]


class MarketplaceOperation(models.TransientModel):
    _name = "mk.operation"
    _description = "Marketplace Operation"

    def _get_default_from_date(self):
        mk_instance_id = self.env.context.get('active_id')
        mk_instance_id = self.env['mk.instance'].search([('id', '=', mk_instance_id)], limit=1)
        from_date = mk_instance_id.last_order_sync_date if mk_instance_id.last_order_sync_date else fields.Datetime.now() - timedelta(3)
        from_date = fields.Datetime.to_string(from_date)
        return from_date

    def _get_default_to_date(self):
        to_date = fields.Datetime.now()
        to_date = fields.Datetime.to_string(to_date)
        return to_date

    def _get_default_marketplace(self):
        if 'default_marketplace_instance_id' in self.env.context:
            instance_id = self.env.context.get('active_id', False)
        else:
            instance_id = self.env['mk.instance'].search([('state', '=', 'confirmed')], limit=1).id
        return instance_id

    def _get_default_marketplaces(self):
        if 'default_marketplace_instance_id' in self.env.context:
            instance_ids = self.env.context.get('active_ids', False)
        else:
            instance_ids = self.env['mk.instance'].search([('state', '=', 'confirmed')]).ids
        return instance_ids if len(instance_ids) == 1 else False

    def _get_default_listing_from_date(self):
        mk_instance_id = self.env.context.get('active_id')
        mk_instance_id = self.env['mk.instance'].search([('id', '=', mk_instance_id)], limit=1)
        from_date = mk_instance_id.last_listing_import_date if mk_instance_id.last_listing_import_date else fields.Datetime.now() - timedelta(30)
        from_date = fields.Datetime.to_string(from_date)
        return from_date

    def _get_default_listing_to_date(self):
        to_date = fields.Datetime.now()
        to_date = fields.Datetime.to_string(to_date)
        return to_date

    def _get_default_payout_from_date(self):
        mk_instance_id = self.env.context.get('active_id')
        mk_instance_id = self.env['mk.instance'].search([('id', '=', mk_instance_id)], limit=1)
        from_date = mk_instance_id.payout_report_last_sync_date if mk_instance_id.payout_report_last_sync_date else fields.Datetime.now() - timedelta(3)
        from_date = fields.Date.to_string(from_date)
        return from_date

    def _get_default_payout_to_date(self):
        to_date = fields.Datetime.now().date()
        to_date = fields.Date.to_string(to_date)
        return to_date

    # Base fields
    mk_instance_ids = fields.Many2many("mk.instance", 'mk_instance_operation_rel', 'instance_id', 'operation_id', string="Marketplaces", domain=[('state', '=', 'confirmed')],
                                       default=_get_default_marketplaces)
    mk_instance_id = fields.Many2one("mk.instance", string="Marketplace", domain=[('state', '=', 'confirmed')], default=_get_default_marketplace)
    marketplace = fields.Selection(related="mk_instance_id.marketplace", string='Marketplace Name')

    # Marketplace Import Fields
    import_customers = fields.Boolean("Import Customers")
    import_products = fields.Boolean("Import Listing")
    is_create_product = fields.Boolean("Auto Create Product?", help="create a new Odoo product if not found.")
    update_existing_product = fields.Boolean("Update Existing Listing?", help="If True than it will update listing and listing item.")
    update_product_price = fields.Boolean("Update Price?", help="If True than it will update price in instance's pricelist.")
    import_stock = fields.Boolean("Import Stock")
    import_orders = fields.Boolean("Import Sale Orders")
    from_date = fields.Datetime("From Date", default=_get_default_from_date)
    to_date = fields.Datetime("To Date", default=_get_default_to_date)
    mk_listing_id = fields.Char("Marketplace Listing ID", help="Used to import specific Product from Marketplace using Marketplace ID.")
    mk_order_id = fields.Char("Marketplace Order ID", help="Used to import specific Order from Marketplace using Marketplace ID.")

    # Marketplace Export Fields
    is_update_order_status = fields.Boolean("Update Order Status")
    is_set_price = fields.Boolean("Set Price?")
    is_set_quantity = fields.Boolean("Set Quantity?")
    is_update_product = fields.Boolean("Update Detail?", default=True)
    is_publish_in_store = fields.Boolean("Publish in Store?")
    is_set_images = fields.Boolean("Set Images?")
    is_export_products = fields.Boolean("Export Products?")
    is_update_products = fields.Boolean("Update Products?")

    restricted_operation = fields.Boolean("Restricted Operation?", help="Technical field to hide process button in some use case.")
    cron_message = fields.Char("Cron/Schedule Action Message")

    # Shopify Operation Fields
    shopify_operations = fields.Selection(SHOPIFY_OPERATIONS, string="Shopify Operation", default='import')

    # Shopify Import Fields
    import_collections = fields.Boolean("Import Collections")
    shopify_import_operations = fields.Selection(SHOPIFY_IMPORT_OPERATIONS, string="Shopify Import Operation", default='import_customers')
    from_listing_date = fields.Datetime("Shopify From Listing Date", default=_get_default_listing_from_date)
    to_listing_date = fields.Datetime("Shopify To Listing Date", default=_get_default_listing_to_date)
    import_date_based_on = fields.Selection([("created_at_min", "Create Date"), ("updated_at_min", "Update Date")], default="updated_at_min", string="Based On")

    # Shopify Export Fields
    is_export_collection = fields.Boolean("Export Collections?")
    is_update_collection = fields.Boolean("Update Collections?")
    shopify_export_operations = fields.Selection(SHOPIFY_EXPORT_OPERATIONS, string="Shopify Export Operation", default='export_listings')

    # Shopify Payout Fields
    from_payout_date = fields.Date("Shopify From Payout Date", default=_get_default_payout_from_date)
    to_payout_date = fields.Date("Shopify To Payout Date", default=_get_default_payout_to_date)

    # Shopify Customer Fields
    mk_customer_id = fields.Char("Marketplace Customer ID", help="Used to import specific Customer from Marketplace using Marketplace ID.")

    # Shopify Customer Fields
    shopify_import_draft_products = fields.Boolean("Import Only Draft Products?", help="When enabled, connector will only import draft products from Shopify.")

    #shopify publications
    shopify_sales_channel_ids = fields.Many2many(
        comodel_name="shopify.sales.channels.ts",
        string="Sales Channels",
        relation="mk_operation_shopify_sales_channel_wizard_rel",
        help="Select the Shopify sales channels (publications)."
    )

    #  publish or unpublish
    is_publish_or_unpublish = fields.Boolean(string="Publish/Unpublish",help="Enable to publish the product to the sales channels selected above. Disable to unpublish it from those sales channels.")

    @api.model
    def default_get(self, default_fields):
        res = super(MarketplaceOperation, self).default_get(default_fields)
        active_model = self.env.context.get('active_model')
        active_ids = self.env.context.get('active_ids')
        if active_model == 'mk.listing' and active_ids:
            listing = self.env[active_model].browse(active_ids)
            if len(listing.mapped('mk_instance_id')) > 1:
                raise UserError(_('Operation not allowed! Make sure selected listing belongs to only one instance'))
        return res

    def do_import_operations(self):
        if not self.mk_instance_id:
            raise UserError(_("Please select marketplace instance to process."))
        instance = self.mk_instance_id
        if self.import_customers:
            if hasattr(self.env['res.partner'], '%s_import_customers' % instance.marketplace):
                getattr(self.env['res.partner'], '%s_import_customers' % instance.marketplace)(instance)
        if self.import_products:
            if hasattr(self.env['mk.listing'], '%s_import_listings' % instance.marketplace):
                getattr(self.env['mk.listing'], '%s_import_listings' % instance.marketplace)(instance, mk_listing_id=self.mk_listing_id, update_product_price=self.update_product_price,
                                                                                             update_existing_product=self.update_existing_product)
        if self.import_orders:
            if hasattr(self.env['sale.order'], '%s_import_orders' % instance.marketplace):
                getattr(self.env['sale.order'].with_context(from_import_screen=True), '%s_import_orders' % instance.marketplace)(instance, self.from_date, self.to_date,
                                                                                                                                 mk_order_id=self.mk_order_id)
        if self.import_stock:
            if hasattr(self.env['mk.listing'], '%s_import_stock' % instance.marketplace):
                getattr(self.env['mk.listing'], '%s_import_stock' % instance.marketplace)(instance)

    def do_export_operations(self):
        if not self.mk_instance_id:
            raise UserError(_("Please select marketplace instance to process."))
        instance = self.mk_instance_id
        if self.is_export_products:
            self.export_listing_to_mk()
        if self.is_update_products:
            self.update_listing_to_mk()
        if self.is_set_price:
            if hasattr(self.env['mk.listing'], '%s_set_price' % instance.marketplace):
                getattr(self.env['mk.listing'], '%s_set_price' % instance.marketplace)(instance)
        if self.is_set_quantity:
            if hasattr(self.env['mk.listing'], '%s_set_quantity' % instance.marketplace):
                getattr(self.env['mk.listing'], '%s_set_quantity' % instance.marketplace)(instance)
        if self.is_set_images:
            if hasattr(self.env['mk.listing'], '%s_set_images' % instance.marketplace):
                getattr(self.env['mk.listing'], '%s_set_images' % instance.marketplace)(instance)
        if self.is_update_order_status:
            if hasattr(self.env['sale.order'], '%s_update_order_status' % instance.marketplace):
                getattr(self.env['sale.order'], '%s_update_order_status' % instance.marketplace)(instance)

    def mk_add_to_listing(self):
        self.ensure_one()
        product_template_obj = self.env['product.template']
        product_active_ids = self.env.context.get('active_ids', [])
        odoo_template_ids = product_template_obj.search([('id', 'in', product_active_ids)])
        if not odoo_template_ids:
            raise UserError(_("Something went wrong! Odoo isn't able to identify selected products or please select product again."))
        listing_ids = self.env['mk.listing']
        for instance in self.mk_instance_ids:
            for product_template in odoo_template_ids:
                if not product_template._check_barcode_and_sku(instance):
                    raise UserError(_("Product : {} Internal Reference (SKU) or Barcode is missing in some product(s)! \n\nPlease set the unique internal reference or Barcode in all variants as per your Instance Configuration.".format(product_template.name)))
                listing_ids |= product_template.create_or_update_listing(instance)
        if listing_ids:
            action = self.sudo().env.ref('valutoria_online_sales_integrations.action_marketplace_listing_all').read()[0]
            action['domain'] = [('id', 'in', listing_ids.ids)]
            return action
        return True

    def export_listing_to_mk(self):
        self.ensure_one()
        mk_listing_obj = self.env['mk.listing']
        if self.env.context.get('active_model') == 'mk.listing' and self.env.context.get('active_ids', []):
            listing_to_export = mk_listing_obj.search([('id', 'in', self.env.context.get('active_ids', [])), ('is_listed', '=', False)])
        else:
            listing_to_export = mk_listing_obj.search([('mk_instance_id', '=', self.mk_instance_id.id), ('is_listed', '=', False)])
        if not listing_to_export:
            raise UserError(_("Could not find any listing for export."))
        if len(listing_to_export.mapped('mk_instance_id')) > 1:
            raise UserError(_("Operation not allowed! Make sure selected listing belongs to only one instance."))
        instance_id = listing_to_export[0].mk_instance_id
        if listing_to_export[0].mk_instance_id.state != 'confirmed':
            raise UserError(_("You can export a listing only with a confirmed instance. Please ensure the instance is confirmed before exporting the listing."))
        if hasattr(listing_to_export, '%s_export_product_limit' % instance_id.marketplace):
            getattr(listing_to_export, '%s_export_product_limit' % instance_id.marketplace)()
        if hasattr(listing_to_export, '%s_export_listing_to_mk' % instance_id.marketplace):
            return getattr(listing_to_export, '%s_export_listing_to_mk' % instance_id.marketplace)(self)
        return True

    def update_listing_to_mk(self):
        self.ensure_one()
        mk_listing_obj = self.env['mk.listing']
        if self.env.context.get('active_model') == 'mk.listing' and self.env.context.get('active_ids', []):
            listing_to_update = mk_listing_obj.search([('id', 'in', self.env.context.get('active_ids', [])), ('is_listed', '=', True)])
        else:
            listing_to_update = mk_listing_obj.search([('mk_instance_id', '=', self.mk_instance_id.id), ('is_listed', '=', True)])
        if not listing_to_update:
            raise UserError(_("Could not find any listing for update."))
        if len(listing_to_update.mapped('mk_instance_id')) > 1:
            raise UserError(_("Operation not allowed! Make sure selected listing belongs to only one instance."))
        if listing_to_update[0].mk_instance_id.state != 'confirmed':
            raise UserError(_("You can update a listing only with a confirmed instance. Please ensure the instance is confirmed before updating the listing."))
        mk_instance_id = listing_to_update.mk_instance_id
        if hasattr(listing_to_update, '%s_update_listing_to_mk' % mk_instance_id.marketplace):
            return getattr(listing_to_update, '%s_update_listing_to_mk' % mk_instance_id.marketplace)(self)
        return True

    def _get_active_cron_operation_wise(self):
        if hasattr(self, '%s_get_active_cron_operation_wise' % self.mk_instance_id.marketplace):
            return getattr(self, '%s_get_active_cron_operation_wise' % self.mk_instance_id.marketplace)()
        return {}

    def _check_process_cron_job(self, cron):
        with self.pool.cursor() as new_cr:
            self = self.with_env(self.env(cr=new_cr))
            with tools.mute_logger('odoo.sql_db'):
                self.env.cr.execute("SELECT id FROM ir_cron WHERE id = %s FOR UPDATE NOWAIT", (cron.id,))
            self.env.cr.rollback()
        difference = cron.nextcall - fields.Datetime.now()
        diff_days = difference.days
        if not diff_days < 0 and cron.active:
            days = diff_days * 1440 if diff_days > 0 else 0
            minutes = int(difference.seconds / 60) + days
            self.cron_message = _("Selected operation is scheduled to be executed by an automated scheduler, and the next scheduled run for this process will occur in {} minute(s).".format(minutes))
        return True

    def do_check_cron_status(self, operation_type, operation):
        cron_dict = self._get_active_cron_operation_wise()
        self.restricted_operation = False
        self.cron_message = False
        if self.marketplace in cron_dict:
            if operation_type in cron_dict[self.marketplace]:
                operation_cron_dict = cron_dict[self.marketplace][operation_type]
                if operation in operation_cron_dict:
                    for cron in operation_cron_dict[operation]:
                        try:
                            self._check_process_cron_job(cron)
                        except Exception:
                            self.restricted_operation = True
                            self.cron_message = _("Restricted! The execution of this cron task is in progress. Proceeding with this action may result in duplicate records.")
                            return False

    @api.onchange("shopify_operations", "shopify_import_operations", "shopify_export_operations")
    def onchange_shopify_operations(self):
        if not self.mk_instance_id:
            raise True
        if self.marketplace == 'shopify':
            if self.shopify_operations == 'import':
                selected_operation = self.shopify_import_operations
            else:
                selected_operation = self.shopify_export_operations
            self.do_check_cron_status(self.shopify_operations, selected_operation)

    def do_shopify_operations(self):
        instance = self.mk_instance_id
        if not instance:
            raise MarketplaceException(_("Please select marketplace instance to process."))

        if self.shopify_operations == 'import':
            action = self.handle_shopify_import_operations(instance)
        else:
            action = self.handle_shopify_export_operations(instance)
        return action

    def handle_shopify_import_operations(self, instance):
        action = {}
        if self.shopify_import_operations == 'import_customers':
            action = self.env['res.partner'].shopify_import_customers(instance, mk_customer_id=self.mk_customer_id)
        if self.shopify_import_operations == 'import_listings':
            action = self.env['mk.listing'].with_context(import_date_based_on=self.import_date_based_on).shopify_import_listings(
                instance, self.from_listing_date, self.to_listing_date, mk_listing_id=self.mk_listing_id, update_product_price=self.update_product_price,
                update_existing_product=self.update_existing_product, import_draft_products=self.shopify_import_draft_products)
        if self.shopify_import_operations == 'import_stock':
            self.env['mk.listing'].shopify_import_stock(instance)
        if self.shopify_import_operations == 'import_orders':
            action = self.env['sale.order'].with_context(from_import_screen=True).shopify_import_orders(instance, self.from_date, self.to_date, mk_order_id=self.mk_order_id)
        if self.shopify_import_operations == 'import_collections':
            action = self.env['shopify.collection.ts'].import_shopify_collections(instance)
        if self.shopify_import_operations == 'import_payout_report':
            action = self.env['shopify.payout'].shopify_import_payout_report(instance, self.from_payout_date, self.to_payout_date)
        if action and type(action) == dict:
            return action
        return action

    def handle_shopify_export_operations(self, instance):
        if self.shopify_export_operations == 'export_listings':
            self.is_set_price = True
            self.is_update_product = True
            self.is_set_images = True
            return self.export_listing_to_mk()
        if self.shopify_export_operations == 'update_listings':
            return self.update_listing_to_mk()
        if self.shopify_export_operations == 'update_prices':
            self.is_update_product = False
            self.is_set_price = True
            self.update_listing_to_mk()
        if self.shopify_export_operations == 'update_stock':
            self.env["mk.listing"].update_stock_in_shopify_ts(instance)
        if self.shopify_export_operations == 'update_order_status':
            self.env['sale.order'].shopify_update_order_status(instance)
        if self.shopify_export_operations == 'export_collections':
            collection_obj = self.env["shopify.collection.ts"]
            collection_domain = [('mk_instance_id', '=', instance.id), ('exported_in_shopify', '=', False)]
            collection_ids = collection_obj.search(collection_domain)
            collection_ids and collection_ids.export_collection_to_shopify_ts()
        if self.shopify_export_operations == 'update_collections':
            collection_obj = self.env["shopify.collection.ts"]
            collection_domain = [('mk_instance_id', '=', instance.id), ('exported_in_shopify', '=', True)]
            collection_ids = collection_obj.search(collection_domain)
            collection_ids and collection_ids.update_collection_to_shopify_ts()
        return True

    def shopify_get_active_cron_operation_wise(self):
        ir_cron_sudo = self.env['ir.cron'].sudo().with_context(active_test=False)
        mk_instance_id = self.mk_instance_id
        return {
            'shopify': {
                'import': {
                    'import_orders': ir_cron_sudo.search([('code', '=', f"model.cron_auto_import_shopify_orders({mk_instance_id.id})")]),
                    'import_payout_report': ir_cron_sudo.search([('code', '=', f"model.cron_auto_import_shopify_payout_report({mk_instance_id.id})")]),
                    'import_stock': ir_cron_sudo.search([('code', '=', f"model.cron_auto_import_stock({mk_instance_id.id})")])
                },
                'export': {
                    'update_order_status': ir_cron_sudo.search([('code', '=', f"model.cron_auto_update_order_status({mk_instance_id.id})")]),
                    'update_stock': ir_cron_sudo.search([('code', '=', f"model.cron_auto_export_stock({mk_instance_id.id})")]),
                    'update_prices': ir_cron_sudo.search([('code', '=', f"model.cron_auto_update_product_price({mk_instance_id.id})")])
                },
            }
        }
