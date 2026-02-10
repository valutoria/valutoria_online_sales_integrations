import ast
from lxml import etree
from odoo import models, fields, api, _
from odoo.addons.valutoria_online_sales_integrations.models.exceptions import MarketplaceException

EXPORT_QTY_TYPE = [('fix', 'Fix'), ('percentage', 'Percentage')]
CONTINUE_SELLING = [('CONTINUE', 'Allow'), ('DENY', 'Deny')]
WEIGHT_UNIT = [('g', 'Gram'), ('kg', 'KG'), ('oz', 'Oz'), ('lb', 'LB')]
INVENTORY_MANAGEMENT = [('shopify', 'Track Quantity'), ('dont_track', 'Dont track Inventory')]


class MkListingItem(models.Model):
    _name = "mk.listing.item"
    _inherit = ['portal.mixin', 'mail.thread', 'mail.activity.mixin']
    _description = 'Marketplace Listing Items'

    def _compute_sales_price_with_currency(self):
        for record in self:
            mk_instance_id = record.mk_instance_id or record.mk_listing_id.mk_instance_id
            record.sale_price = mk_instance_id.pricelist_id._get_product_price(record.product_id, 1.0, uom=record.product_id.uom_id)
            record.currency_id = mk_instance_id.pricelist_id.currency_id.id or False

    def _get_default_taxable_value(self):
        is_taxable = False
        if self.mk_listing_id:
            is_taxable = self.mk_listing_id.is_taxable
        return is_taxable

    def _get_default_weight_unit(self):
        product_weight_in_lbs_param = self.env['ir.config_parameter'].sudo().get_param('product.weight_in_lbs')
        if product_weight_in_lbs_param == '1':
            return 'lb'
        else:
            return 'kg'

    def _compute_shopify_inventory(self):
        for rec in self:
            location_ids = self.env['shopify.location.ts'].search([('mk_instance_id', '=', rec.mk_instance_id.id), ('is_import_export_stock', '=', True)])
            shopify_current_stock = 0.0
            for shopify_location_id in location_ids:
                location_id = shopify_location_id.location_id or False
                if location_id:
                    variant_quantity = rec.product_id.get_product_stock(rec.export_qty_type, rec.export_qty_value, location_id, rec.mk_instance_id.sudo().stock_field_id.name)
                    shopify_current_stock += variant_quantity
            rec.shopify_current_stock = shopify_current_stock

    # Base fields
    name = fields.Char('Name', required=True)
    sequence = fields.Integer(help="Determine the display order", default=10)
    mk_id = fields.Char("Marketplace Identification", copy=False)
    product_id = fields.Many2one('product.product', string='Product', ondelete='cascade')
    mk_listing_id = fields.Many2one('mk.listing', "Listing", ondelete="cascade")
    mk_instance_id = fields.Many2one('mk.instance', "Instance", ondelete='cascade')
    marketplace = fields.Selection(related="mk_instance_id.marketplace", string='Marketplace')
    default_code = fields.Char('Internal Reference')
    barcode = fields.Char('Barcode', copy=False, help="International Article Number used for product identification.")
    item_create_date = fields.Datetime("Creation Date", readonly=True, index=True)
    item_update_date = fields.Datetime("Updated On", readonly=True)
    is_listed = fields.Boolean("Listed?", copy=False)
    export_qty_type = fields.Selection(EXPORT_QTY_TYPE, string="Export Qty Type")
    export_qty_value = fields.Float("Export Qty Value")
    image_ids = fields.Many2many('mk.listing.image', 'mk_listing_image_listing_rel', 'listing_item_id', 'mk_listing_image_id', string="Images")
    sale_price = fields.Monetary(compute="_compute_sales_price_with_currency", currency_field='currency_id')
    currency_id = fields.Many2one('res.currency', compute="_compute_sales_price_with_currency")

    # Shopify fields
    inventory_item_id = fields.Char('Inventory Item ID')
    shopify_image_id = fields.Char("Shopify Image ID")
    inventory_management = fields.Selection(INVENTORY_MANAGEMENT, default='shopify')
    continue_selling = fields.Selection(CONTINUE_SELLING, help='If true then Customer can place order while product is out of stock.')
    is_taxable = fields.Boolean("Charge tax on this product?", default=_get_default_taxable_value)
    weight_unit = fields.Selection(WEIGHT_UNIT, default=_get_default_weight_unit, help='The unit of measurement that applies to the product variant weight.')
    shopify_last_stock_update_date = fields.Datetime("Shopify Last Stock Updated On", copy=False, help="Date were stock updated to Shopify.")
    shopify_current_stock = fields.Float(string="Inventory", compute="_compute_shopify_inventory")

    @api.depends('name', 'default_code')
    def _compute_display_name(self):
        for record in self:
            if record.default_code:
                display_name = "[%s] %s" % (record.default_code, record.name)
            else:
                display_name = record.name
            record.display_name = display_name

    def get_fields_for_hide(self):
        marketplace_list = self.env['mk.instance'].get_all_marketplace()
        field_dict = {}
        for marketplace in marketplace_list:
            if hasattr(self, '%s_hide_fields' % marketplace):
                field_list = getattr(self, '%s_hide_fields' % marketplace)()
                field_dict.update({marketplace: field_list})
        return field_dict

    def get_page_for_hide(self):
        marketplace_list = self.env['mk.instance'].get_all_marketplace()
        page_dict = {}
        for marketplace in marketplace_list:
            if hasattr(self, '%s_hide_page' % marketplace):
                page_list = getattr(self, '%s_hide_page' % marketplace)()
                page_dict.update({marketplace: page_list})
        return page_dict

    @api.model
    def get_view(self, view_id=None, view_type='form', **options):
        """
        Customizes the view to conditionally hide fields and pages based on the marketplace.
        """
        # Fetch the original view
        ret_val = super(MkListingItem, self).get_view(view_id=view_id, view_type=view_type, **options)
        doc = etree.XML(ret_val['arch'])

        if view_type == 'form':
            # Apply invisibility to pages and fields
            self._apply_invisible_to_pages(doc)
            self._apply_invisible_to_fields(doc)

        # Update the view architecture with the modified XML
        ret_val['arch'] = etree.tostring(doc, encoding='unicode')
        return ret_val

    def _apply_invisible_to_pages(self, doc):
        """
        Applies conditional invisibility to pages in the form view based on marketplace settings.
        Args:
            doc: The XML document (form view) to modify.
        """
        # Get the pages to hide based on marketplace
        need_to_hide_page_list = self.get_page_for_hide()

        for marketplace, page_list in need_to_hide_page_list.items():
            for page in page_list:
                for node in doc.xpath("//page[@name='%s']" % page):
                    self._set_invisibility(node, marketplace)

    def _apply_invisible_to_fields(self, doc):
        """
        Applies conditional invisibility to fields in the form view based on marketplace settings.
        Args:
            doc: The XML document (form view) to modify.
        """
        # Get the fields to hide based on marketplace
        need_to_hide_field_dict = self.get_fields_for_hide()

        for marketplace, field_list in need_to_hide_field_dict.items():
            for field in field_list:
                for node in doc.xpath("//field[@name='%s']" % field):
                    self._set_invisibility(node, marketplace)

    def _set_invisibility(self, node, marketplace):
        """
        Sets the 'invisible' attribute for a given node based on marketplace conditions.
        Args:
            node: The XML node (either a page or a field) to modify.
            marketplace (str): The marketplace condition for setting invisibility.
        """
        # Get the existing 'invisible' attribute
        existing_invisible = node.get("invisible", "")

        # Define the new condition based on the marketplace
        new_condition = f"marketplace == '{marketplace}'"

        # Combine the existing condition with the new condition, if applicable
        if existing_invisible:
            combined_condition = f"{existing_invisible} or {new_condition}"
            node.set("invisible", combined_condition)
        else:
            node.set("invisible", new_condition)

    def create_or_update_pricelist_item(self, variant_price, update_product_price=False, reversal_convert=False, skip_conversion=False):
        self.ensure_one()
        instance_id = self.mk_instance_id or self.mk_listing_id.mk_instance_id
        pricelist_currency = instance_id.pricelist_id.currency_id
        company_currency = self.product_id.product_tmpl_id.currency_id
        if pricelist_currency != company_currency and not skip_conversion:
            if reversal_convert:
                variant_price = company_currency._convert(variant_price, pricelist_currency, instance_id.company_id, fields.Date.today())
            else:
                variant_price = pricelist_currency._convert(variant_price, company_currency, instance_id.company_id, fields.Date.today())
        pricelist_item_id = self.env['product.pricelist.item'].search([('pricelist_id', '=', instance_id.pricelist_id.id), ('product_id', '=', self.product_id.id)], limit=1)
        if not pricelist_item_id:
            instance_id.pricelist_id.write({'item_ids': [(0, 0, {
                'applied_on': '0_product_variant',
                'product_id': self.product_id.id,
                'product_tmpl_id': self.product_id.product_tmpl_id.id,
                'compute_price': 'fixed',
                'fixed_price': variant_price
            })]})
        elif pricelist_item_id and update_product_price:
            pricelist_item_id.write({'compute_price': 'fixed', 'fixed_price': variant_price})
        return True

    def action_change_listing_item_price(self):
        action = self.env.ref('valutoria_online_sales_integrations.action_product_pricelistitem_mk').read()[0]
        custom_view_id = self.env.ref('valutoria_online_sales_integrations.mk_product_pricelist_item_advanced_tree_view') if self.env.user.has_group('product.group_product_pricelist') else False
        if hasattr(self, '%s_action_change_price_view' % self.mk_instance_id.marketplace):
            custom_view_id = getattr(self, '%s_action_change_price_view' % self.mk_instance_id.marketplace)()
        context = self.env.context.copy()
        if 'context' in action and type(action['context']) == str:
            context.update(ast.literal_eval(action['context']))
        else:
            context.update(action.get('context', {}))
        action['context'] = context
        action['context'].update({
            'default_product_tmpl_id': self.product_id.product_tmpl_id.id,
            'default_product_id': self.product_id.id,
            'default_applied_on': '0_product_variant',
            'default_compute_price': 'fixed',
            'default_pricelist_id': self.mk_instance_id.pricelist_id.id,
            'search_default_Variant Rule': 1,
        })
        if custom_view_id:
            views = [(custom_view_id.id, 'list')]
            if self.env.user.has_group('product.group_product_pricelist'):
                views.append((self.env.ref('product.product_pricelist_item_form_view').id, 'form'))
            action['views'] = views
        instance_id = self.mk_instance_id or self.mk_listing_id.mk_instance_id
        action['domain'] = [('pricelist_id', '=', instance_id.pricelist_id.id), ('product_id', '=', self.product_id.id)]
        return action

    def open_shopify_inventory(self):
        return True

    def write(self, values):
        """
        Raise error when user try to add more than one image in listing item and, add listing and listing item id in Newly added images in listing item.
        """
        res = super(MkListingItem, self).write(values)
        for record in self:
            if values.get('image_ids') and len(record.image_ids) > 1 and record.mk_instance_id.marketplace == 'shopify':
                raise MarketplaceException(_("Shopify only accept one image per variant"))

            if values.get('image_ids') and record.image_ids and (not record.image_ids[0].mk_listing_id or not record.image_ids[0].mk_listing_item_ids) and record.mk_instance_id.marketplace == 'shopify':
                record.image_ids[0].mk_listing_id = record.mk_listing_id.id
                record.image_ids[0].mk_listing_item_ids = record.ids
        return res
