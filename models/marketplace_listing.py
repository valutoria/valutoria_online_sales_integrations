import base64
import io
import logging
import pprint
import time
import urllib.parse as urlparse
from collections import OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

import pytz
import requests
from PIL import Image
from lxml import etree

from odoo import models, fields, api, tools, _
from odoo.addons.valutoria_online_sales_integrations.models.exceptions import MarketplaceException
from odoo.addons.valutoria_online_sales_integrations import shopify, imagehash
from odoo.addons.valutoria_online_sales_integrations.models.graphql_queries import (GET_SPECIFIC_PRODUCT_DATA, GET_MULTIPLE_PRODUCTS, GET_PRODUCT_VARIANT_AFTER_CURSOR,
                                                        GET_PRODUCT_PUBLICATION_AFTER_CURSOR, GET_PRODUCT_IMAGE_AFTER_CURSOR, UPDATE_PRODUCT_DATA, PUBLISH_PRODUCT,
                                                        UNPUBLISH_PRODUCT, GET_PRODUCT_MEDIA, ADD_UPDATE_VARIANT_MEDIA, INVENTORY_BULK_TOGGLE_ACTIVATION,
                                                        INVENTORY_SET_ON_HAND_QUANTITIES)
from odoo.addons.valutoria_online_sales_integrations.models.misc import convert_shopify_datetime_to_utc, extract_numeric_id
from odoo.exceptions import RedirectWarning
from odoo.tools import DEFAULT_SERVER_DATETIME_FORMAT as DF

_logger = logging.getLogger("Teqstars:Shopify")

INVENTORY_MANAGEMENT = [('shopify', 'Track Quantity'), ('dont_track', 'Dont track Inventory')]
FULFILLMENT_SERVICE = [('manual', 'Manual'), ('shopify', 'shopify'), ('gift_card', 'Gift Card')]
PUBLISHED_SCOPE = [('unpublished', 'Unpublished'), ('web', 'Published in Store Only'), ('global', 'Published in Store and POS')]
PAGINATED_RESOURCES = [('variants', 'variantsCount', GET_PRODUCT_VARIANT_AFTER_CURSOR), ('resourcePublications', 'resourcePublicationsCount', GET_PRODUCT_PUBLICATION_AFTER_CURSOR), ('media', 'mediaCount', GET_PRODUCT_IMAGE_AFTER_CURSOR)]

# Bulk Inventory update variables.
BATCH_SIZE = 250  # 500
MAX_WORKERS = 1  # Number of parallel batches inside each mini-job
JOB_DELAY_SECONDS = 2  # Delay between jobs (in seconds)
ENABLE_BATCH_LIMIT = 100  # Enable batch update if listing items are more than this limit
MAX_RETRIES = 1
RETRY_SECONDS = 2


class MkListing(models.Model):
    _name = "mk.listing"
    _inherit = ['portal.mixin', 'mail.thread', 'mail.activity.mixin']
    _description = 'Marketplace Listing'

    def _listing_item_count(self):
        for listing in self:
            listing.item_count = len(listing.listing_item_ids)

    # --- Base fields ---
    name = fields.Char('Name', required=True)
    product_tmpl_id = fields.Many2one('product.template', 'Product Template', ondelete='cascade')
    product_category_id = fields.Many2one("product.category", "Product Category")
    listing_item_ids = fields.One2many("mk.listing.item", "mk_listing_id", "Listing Items")
    item_count = fields.Integer("Items", compute='_listing_item_count')
    mk_id = fields.Char("Marketplace Identification", copy=False)
    mk_instance_id = fields.Many2one('mk.instance', "Instance", ondelete='cascade')
    mk_instance_image = fields.Binary(related="mk_instance_id.image_small", string="Marketplace Image", help="Technical field to get the instance image for display purpose.",
                                      store=False)
    marketplace = fields.Selection(related="mk_instance_id.marketplace", string='Marketplace')
    listing_create_date = fields.Datetime("Creation Date", readonly=True, index=True)
    listing_update_date = fields.Datetime("Updated On", readonly=True)
    listing_publish_date = fields.Datetime("Published On", readonly=True)
    description = fields.Html('Description', sanitize_attributes=False)
    is_listed = fields.Boolean("Listed?", copy=False)
    is_published = fields.Boolean("Published", copy=False)
    image_ids = fields.One2many('mk.listing.image', 'mk_listing_id', 'Images')
    number_of_variants_in_mk = fields.Integer("Number of Variants in Marketplace.")

    # --- Shopify fields ---
    fulfillment_service = fields.Selection(FULFILLMENT_SERVICE, string='Fulfillment Service', default='manual')
    shopify_fulfillment_service = fields.Char("Shopify Fulfillment Service", copy=False)
    tag_ids = fields.Many2many("shopify.tags.ts", "shopify_tags_ts_rel", "product_tmpl_id", "tag_id", "Shopify Tags")
    is_taxable = fields.Boolean("Taxable", default=False)
    shopify_image_ids = fields.One2many('shopify.product.image.ts', 'mk_listing_id', 'Shopify Images')
    collection_id = fields.One2many("shopify.collection.ts", "mk_listing_ids", "Collections")
    shopify_product_type_id = fields.Many2one("shopify.product.type.ts", "Product Type", copy=False, ondelete='cascade')
    shopify_product_category_id = fields.Many2one("shopify.product.category.ts", "Shopify Product Category", copy=False, ondelete='cascade')
    shopify_sales_channel_ids = fields.Many2many(comodel_name="shopify.sales.channels.ts", relation="mk_listing_sales_channels_rel", string="Sales Channels",
                                                 help="Sales channels/channels where this product is published.")

    # ==========================================
    # Base methods
    # ==========================================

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
        ret_val = super(MkListing, self).get_view(view_id=view_id, view_type=view_type, **options)
        doc = etree.XML(ret_val['arch'])

        if view_type == 'form':
            # Hide pages and fields for the specified marketplaces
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

    def _marketplace_convert_weight(self, weight, weight_name, reverse=False):
        mk_uom_id = False
        if weight_name == 'lb':
            mk_uom_id = self.env.ref('uom.product_uom_lb')
        elif weight_name == 'kg':
            mk_uom_id = self.env.ref('uom.product_uom_kgm')
        elif weight_name == 'oz':
            mk_uom_id = self.env.ref('uom.product_uom_oz')
        elif weight_name == 'g':
            mk_uom_id = self.env.ref('uom.product_uom_gram')
        elif weight_name == 't':
            mk_uom_id = self.env.ref('uom.product_uom_ton')
        weight_uom_id = self.env['product.template']._get_weight_uom_id_from_ir_config_parameter()
        if mk_uom_id:
            return weight_uom_id._compute_quantity(weight, mk_uom_id, round=False) if reverse else mk_uom_id._compute_quantity(weight, weight_uom_id, round=False)
        return False

    def get_odoo_product_variant_and_listing_item(self, mk_instance_id, variant_id, variant_barcode, variant_sku):
        """
        Finds the corresponding Odoo product variant and listing item for a marketplace instance, variant ID, barcode, and SKU.
        Args:
            mk_instance_id: The marketplace instance object.
            variant_id (str): The variant ID from the marketplace.
            variant_barcode (str): The barcode of the variant.
            variant_sku (str): The SKU of the variant.
        Returns:
            tuple: (odoo_product, listing_item) The Odoo product variant and listing item, if found.
        """
        mk_listing_item_obj, odoo_product_id = self.env['mk.listing.item'], False

        # Find the listing item by variant ID
        listing_item_id = self._search_listing_item_by_mk_id(mk_listing_item_obj, mk_instance_id, variant_id)

        # Handle barcode or SKU-based synchronization
        if mk_instance_id.sync_product_with == 'barcode':
            listing_item_id, odoo_product_id = self._sync_by_barcode(mk_instance_id, variant_barcode, variant_id, listing_item_id)
        elif mk_instance_id.sync_product_with == 'sku':
            listing_item_id, odoo_product_id = self._sync_by_sku(mk_instance_id, variant_sku, variant_id, listing_item_id)
        elif mk_instance_id.sync_product_with == 'barcode_or_sku':
            listing_item_id, odoo_product_id = self._sync_by_barcode_or_sku(mk_instance_id, variant_sku, variant_barcode, variant_id, listing_item_id)

        return odoo_product_id or listing_item_id.product_id, listing_item_id

    def _search_listing_item_by_mk_id(self, mk_listing_item_obj, mk_instance_id, variant_id):
        """Helper method to search for a listing item by variant ID."""
        return mk_listing_item_obj.search([('mk_id', '=', variant_id), ('mk_instance_id', '=', mk_instance_id.id)], limit=1)

    def _sync_by_barcode(self, mk_instance_id, variant_barcode, variant_id, listing_item_id):
        """Handles product synchronization based on the barcode."""
        odoo_product_obj = self.env['product.product']

        if variant_barcode and not listing_item_id:
            listing_item_id = self.env['mk.listing.item'].search(
                [('product_id.barcode', '=', variant_barcode), '|', ('mk_id', '=', variant_id), ('mk_id', '=', False), ('mk_instance_id', '=', mk_instance_id.id)], limit=1)
            if not listing_item_id:
                odoo_product_id = odoo_product_obj.search([('barcode', '=', variant_barcode)], limit=1)
                return listing_item_id, odoo_product_id
        return listing_item_id, False

    def _sync_by_sku(self, mk_instance_id, variant_sku, variant_id, listing_item_id):
        """Handles product synchronization based on the SKU."""
        odoo_product_obj = self.env['product.product']

        if variant_sku and not listing_item_id:
            listing_item_id = self.env['mk.listing.item'].search(
                ['|', ('default_code', '=ilike', variant_sku), ('product_id.default_code', '=ilike', variant_sku), '|', ('mk_id', '=', variant_id), ('mk_id', '=', False),
                 ('mk_instance_id', '=', mk_instance_id.id)], limit=1)
            if not listing_item_id:
                odoo_product_id = odoo_product_obj.search([('default_code', '=ilike', variant_sku)], limit=1)
                return listing_item_id, odoo_product_id
        return listing_item_id, False

    def _sync_by_barcode_or_sku(self, mk_instance_id, variant_sku, variant_barcode, variant_id, listing_item_id):
        """Handles product synchronization based on either barcode or SKU."""
        listing_item_id, odoo_product_id = self._sync_by_sku(mk_instance_id, variant_sku, variant_id, listing_item_id)
        if not listing_item_id and not odoo_product_id:
            listing_item_id, odoo_product_id = self._sync_by_barcode(mk_instance_id, variant_barcode, variant_id, listing_item_id)
        return listing_item_id, odoo_product_id

    def check_for_duplicate_sku_or_barcode_in_marketplace_product(self, sync_product_with, listing_item_validation_dict):
        """
        Main method to check for duplicate SKUs or Barcodes in the marketplace product.
        :param sync_product_with: Specifies whether the product should be synchronized by SKU, barcode, or both.
        :param listing_item_validation_dict: Dictionary containing product variants to validate.
        :return: (Boolean, String) -> Success flag and error message if applicable.
        """
        mk_sku_list, mk_barcode_list, error_message = self._extract_sku_and_barcode(sync_product_with, listing_item_validation_dict)
        if error_message:
            return False, error_message

        # Check duplicates in a marketplace product
        return self._validate_sku_or_barcode(sync_product_with, mk_sku_list, mk_barcode_list, listing_item_validation_dict)

    def _extract_sku_and_barcode(self, sync_product_with, listing_item_validation_dict):
        """
        Helper method to extract SKUs and Barcodes from product variants.
        :param sync_product_with: Specifies whether the product should be synchronized by SKU, barcode, or both.
        :param listing_item_validation_dict: Dictionary containing product variants.
        :return: (List, List) -> Two lists: one for SKUs and another for Barcodes.
        """
        mk_sku_list = []
        mk_barcode_list = []

        for mk_variant in listing_item_validation_dict.get('variants', []):
            if not mk_variant.get('sku') and not mk_variant.get('barcode'):
                return [], [], self._format_error_message("SKU and Barcode not set", listing_item_validation_dict)

            if sync_product_with == 'sku' and not mk_variant.get('sku', False):
                return [], [], self._format_error_message("SKU not set", listing_item_validation_dict)

            elif sync_product_with == 'barcode' and not mk_variant.get('barcode', False):
                return [], [], self._format_error_message("Barcode not set", listing_item_validation_dict)

            mk_variant.get('sku') and mk_sku_list.append(mk_variant.get('sku'))
            mk_variant.get('barcode') and mk_barcode_list.append(mk_variant.get('barcode'))

        return mk_sku_list, mk_barcode_list, False

    def _validate_sku_or_barcode(self, sync_product_with, mk_sku_list, mk_barcode_list, listing_item_validation_dict):
        """
        Validate SKU and Barcode lists and check for duplicates.
        :param sync_product_with: Specifies whether to sync by SKU, Barcode, or both.
        :param mk_sku_list: List of SKUs.
        :param mk_barcode_list: List of Barcodes.
        :param listing_item_validation_dict: Dictionary containing product details.
        :return: (Boolean, String) -> Success flag and error message if applicable.
        """
        count_unique_sku = len(set(mk_sku_list))
        count_unique_barcode = len(set(mk_barcode_list))

        # Check for unique Barcodes (mandatory as Odoo doesn't allow duplicate Barcodes)
        if mk_barcode_list and len(mk_barcode_list) != count_unique_barcode:
            return False, self._format_error_message("Duplicate Barcode found", listing_item_validation_dict)

        # Check for duplicate SKU or Barcode based on sync strategy
        if sync_product_with == 'sku' and len(mk_sku_list) != count_unique_sku:
            return False, self._format_error_message("Duplicate SKU found", listing_item_validation_dict)

        if sync_product_with == 'barcode' and len(mk_barcode_list) != count_unique_barcode:
            return False, self._format_error_message("Duplicate Barcode found", listing_item_validation_dict)

        if sync_product_with == 'barcode_or_sku':
            # If both lists are present, ensure at least one has unique values
            if (mk_barcode_list and len(mk_barcode_list) == count_unique_barcode) or (mk_sku_list and len(mk_sku_list) == count_unique_sku):
                return True, ""
            if len(mk_sku_list) != count_unique_sku:
                return False, self._format_error_message("Duplicate SKU found", listing_item_validation_dict)
            if len(mk_barcode_list) != count_unique_barcode:
                return False, self._format_error_message("Duplicate Barcode found", listing_item_validation_dict)

        return True, ""

    def _format_error_message(self, error_message, listing_item_validation_dict):
        """
        Helper method to format error messages.
        :param error_message: The error message to be formatted.
        :param listing_item_validation_dict: Dictionary containing product details.
        :return: String -> The formatted error message.
        """
        return "IMPORT LISTING: {} in Marketplace Product: {} and Marketplace Listing ID: {}".format(
            error_message, listing_item_validation_dict.get('name'), listing_item_validation_dict.get('id')
        )

    def check_validation_for_import_product(self, sync_product_with, listing_item_validation_dict, product_tmpl_id, existing_odoo_product, existing_mk_product):
        mk_sku_list = []
        mk_barcode_list = []
        for mk_variant in listing_item_validation_dict.get('variants'):
            variant_id = mk_variant.get('id')
            mk_variant.get('sku', False) and mk_sku_list.append(mk_variant.get('sku', False))
            mk_variant.get('barcode', False) and mk_barcode_list.append(mk_variant.get('barcode', False))
            barcode = mk_variant.get('barcode', False)
            listing_item_id = existing_mk_product.get(variant_id, False)
            odoo_product_id = existing_odoo_product.get(variant_id, False)

            # Looking for Odoo product having the same barcode to avoid duplication of Odoo product.
            if barcode:
                if not odoo_product_id and self.env['product.product'].search([('barcode', '=', barcode)]):
                    return False, "IMPORT LISTING: Duplicate Barcode ({}) found in Odoo for Product {} and MK ID: {}".format(barcode, listing_item_validation_dict.get('name'),
                                                                                                                             listing_item_validation_dict.get('id'))
                elif listing_item_id and self.env['product.product'].search([('barcode', '=', barcode), ('id', '!=', listing_item_id.product_id.id)]):
                    return False, "IMPORT LISTING: Duplicate Barcode ({}) found in Odoo for Product {} and MK ID: {}".format(barcode, listing_item_validation_dict.get('name'),
                                                                                                                             listing_item_validation_dict.get('id'))
        return True, ""

    def _find_odoo_product_from_marketplace_attribute(self, mk_attribute_dict, product_tmpl_id):
        domain = [('product_tmpl_id', '=', product_tmpl_id.id)]
        for name, value in mk_attribute_dict.items():
            attribute_id = self.env['product.attribute'].search([('name', '=ilike', name)], limit=1)
            attribute_value_id = self.env['product.attribute.value'].search([('attribute_id', '=', attribute_id.id), ('name', '=ilike', value)], limit=1)
            if attribute_value_id:
                ptav_id = self.env['product.template.attribute.value'].search([
                    ('product_attribute_value_id', '=', attribute_value_id.id), ('attribute_id', '=', attribute_id.id), ('product_tmpl_id', '=', product_tmpl_id.id)], limit=1)
                if ptav_id:
                    domain.append(('product_template_attribute_value_ids', '=', ptav_id.id))
        return self.env['product.product'].search(domain)

    def open_listing_in_marketplace(self):
        self.ensure_one()
        if hasattr(self, '%s_open_listing_in_marketplace' % self.marketplace):
            url = getattr(self, '%s_open_listing_in_marketplace' % self.marketplace)()
            if url:
                client_action = {
                    'type': 'ir.actions.act_url',
                    'name': "Marketplace URL",
                    'target': 'new',
                    'url': url,
                }
                return client_action
        marketplace_values = dict(self.mk_instance_id._fields['marketplace'].selection)
        raise MarketplaceException(_(f"Navigation not available for {marketplace_values.get(self.mk_instance_id.marketplace)} marketplace."))

    def marketplace_published(self):
        if hasattr(self, '%s_published' % self.marketplace):
            getattr(self, '%s_published' % self.marketplace)()
        return True

    def action_open_listing_operation_view(self):
        active_model = self.env.context.get('active_model')
        active_ids = self.env.context.get('active_ids')
        if active_model == 'mk.listing' and active_ids:
            listing = self.env[active_model].browse(active_ids)
            listing_instance = listing.mapped('mk_instance_id')
            # making sure we only open marketplace wise view only if selected listing belongs to single instance.
            if len(listing_instance) == 1:
                if len(set(listing.mapped('is_listed'))) > 1:
                    raise MarketplaceException(
                        "Please ensure that the selected listings are intended for either updating or exporting only. Do not mix exported listings and not exported listings.",
                        "Operation not allowed!")
                if listing[0].is_listed:
                    if hasattr(self, '%s_open_update_listing_view' % listing_instance.marketplace):
                        return getattr(self, '%s_open_update_listing_view' % listing_instance.marketplace)()
                else:
                    if hasattr(self, '%s_open_export_listing_view' % listing_instance.marketplace):
                        return getattr(self, '%s_open_export_listing_view' % listing_instance.marketplace)()
        if listing[0].is_listed:
            action = self.sudo().env.ref('valutoria_online_sales_integrations.action_product_export_to_marketplace').read()[0]
        else:
            action = self.sudo().env.ref('valutoria_online_sales_integrations.action_listing_update_to_marketplace').read()[0]
        context = self.env.context.copy()
        action['context'] = context
        return action

    def get_mk_listing_item(self, mk_instance_id):
        if mk_instance_id.last_stock_update_date:
            where_clause = "sm.write_date >= %s AND "
        else:
            return self.env['mk.listing.item'].search([('mk_instance_id', '=', mk_instance_id.id), ('is_listed', '=', True)])

        query = """
                SELECT mkli.id
                FROM stock_move sm
                JOIN mk_listing_item mkli ON sm.product_id = mkli.product_id
                    AND mkli.is_listed = TRUE
                    AND mkli.mk_instance_id = %s
                WHERE {} state IN ('partially_available', 'assigned', 'done', 'cancel')
                    AND sm.company_id = %s
        """.format(where_clause)
        self.env.cr.execute(query, tuple([mk_instance_id.id, mk_instance_id.last_stock_update_date, mk_instance_id.company_id.id]))
        result = [int(i[0]) for i in self.env.cr.fetchall()]

        mrp = mk_instance_id._is_module_installed('mrp')
        if mrp:
            query = """
            SELECT mkli.id
            FROM (
                SELECT sm.product_id
                FROM stock_move AS sm
                WHERE {} sm.company_id = %s
                  AND sm.state IN ('partially_available', 'assigned', 'done', 'cancel')
                GROUP BY sm.product_id
            ) AS filtered_moves
            JOIN mrp_bom_line AS mbl ON filtered_moves.product_id = mbl.product_id
            JOIN mrp_bom AS mbom ON mbl.bom_id = mbom.id
            JOIN product_product AS pp ON mbom.product_tmpl_id = pp.product_tmpl_id
            JOIN mk_listing_item AS mkli ON pp.id = mkli.product_id AND mkli.is_listed = true AND mkli.mk_instance_id = %s
            GROUP BY mkli.id;
            """.format(where_clause)
            params = [mk_instance_id.last_stock_update_date, mk_instance_id.company_id.id, mk_instance_id.id] if mk_instance_id.last_stock_update_date else [mk_instance_id.company_id.id, mk_instance_id.id]
            self.env.cr.execute(query, tuple(params))
            result += [int(i[0]) for i in self.env.cr.fetchall()]
        return list(set(result))

    def get_mk_listing_item_from_product_variants(self, product_ids, mk_instance_id):
        listing_items = self.env['mk.listing.item'].search([('product_id', 'in', product_ids.ids), ('is_listed', '=', True), ('mk_instance_id', '=', mk_instance_id.id)])
        return listing_items

    def get_mk_listing_item_for_price_update(self, mk_instance_id):
        if mk_instance_id.last_listing_price_update_date:
            pricelist_items = mk_instance_id.pricelist_id.item_ids.filtered(lambda x: x.write_date > mk_instance_id.last_listing_price_update_date and x.applied_on == '0_product_variant')
        else:
            pricelist_items = mk_instance_id.pricelist_id.item_ids.filtered(lambda x: x.applied_on == '0_product_variant')
        listing_items = self.get_mk_listing_item_from_product_variants(pricelist_items.mapped('product_id'), mk_instance_id)
        return listing_items

    def remove_extra_listing_item(self, mk_id_list):
        if mk_id_list:
            mk_log_id = self.env.context.get('mk_log_id', False)
            queue_line_id = self.env.context.get('queue_line_id', False)
            odoo_variant_id_list = [item_id.mk_id for item_id in self.listing_item_ids]
            need_to_remove_id_set = set(mk_id_list) ^ set(odoo_variant_id_list)
            if need_to_remove_id_set:
                need_to_remove_id_list = list(need_to_remove_id_set)
                self.env['mk.listing.item'].search([('mk_id', 'in', need_to_remove_id_list)]).unlink()
                self.env['mk.log'].create_update_log(mk_instance_id=self.mk_instance_id, mk_log_id=mk_log_id, mk_log_line_dict={'success': [
                    {'log_message': 'IMPORT LISTING: {} listing item deleted.'.format(need_to_remove_id_list), 'queue_job_line_id': queue_line_id and queue_line_id.id or False}]})
        return True

    def action_open_listing_view(self):
        if not self.product_tmpl_id:
            return True
        action = {'res_model': 'mk.listing', 'type': 'ir.actions.act_window', 'target': 'current', 'view_mode': 'form', 'res_id': self.id}
        return action

    def _product_exists_in_odoo(self, variant_sku):
        """
        Check if the product with the given SKU exists in Odoo.
        Args:
            variant_sku (str): The product SKU.
        Returns:
            bool: object of product.product
        """
        if not variant_sku:
            return False
        return self.env['product.product'].search([('default_code', '=ilike', variant_sku)], limit=1)

    # ==========================================
    # Shopify methods
    # ==========================================

    def shopify_hide_fields(self):
        return ['listing_publish_date', 'product_category_id']

    def transform_product_webhook_response_to_graphql(self, webhook_response, mk_instance_id=False):
        """
         Task: T5836 - Migrate Shopify to v19
         Transforms a Shopify product webhook response into a dictionary
         that follows the structure of Shopify's GraphQL API product response.
         Args:
            webhook_response (dict): Dictionary containing the Shopify product data received via a REST API webhook.
         Returns:
            graphql_product_dict (dict):  A dictionary formatted similarly to Shopify's GraphQL product response.
        """
        def shopify_utc_iso_format(timestamp_str):
            """
            Helper to convert Shopify's REST timestamp to UTC ISO format (ending in Z).
            Args:
                timestamp_str (str): A datetime string received from a Shopify webhook (e.g., '2025-10-14T09:23:45-04:00').
            Returns:
                date (str): The timestamp converted to UTC in ISO 8601 format (e.g., '2025-10-14T13:23:45Z'), or None if input is invalid.
            """
            if not timestamp_str:
                return None
            dt_object = datetime.fromisoformat(timestamp_str)
            return dt_object.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

        media_nodes = []
        variant_media_map = {}
        for media_item in webhook_response.get('media', []):
            media_node = {
                'id': media_item.get('admin_graphql_api_id'),
                'mediaContentType': media_item.get('media_content_type'),
                'preview': {
                    'image': {
                        'url': media_item.get('preview_image').get('src'),
                    }
                },
            }
            media_nodes.append(media_node)
            for variant_id in media_item.get('variant_ids', []):
                if variant_id not in variant_media_map:
                    variant_media_map[variant_id] = []
                variant_media_map[variant_id].append(media_node)

        # Variants
        variant_nodes = []
        for variant in webhook_response.get('variants'):
            variant_media = variant_media_map.get(variant.get('id'), [])
            inventoryItem = {
                'id': f"gid://shopify/InventoryItem/{variant.get('inventory_item_id')}" if variant.get('inventory_item_id') else None,
                'tracked': False,  # wrong mapping due to not found in webHook
                'measurement': {'weight': {'unit': '', 'value': ''}}  # wrong mapping due to not found in webHook
            }
            selected_options = []
            product_options = webhook_response.get('options', [])
            option_values = [variant.get('option1'), variant.get('option2'), variant.get('option3')]
            for i, option_value in enumerate(option_values):
                if option_value and i < len(product_options):
                    selected_options.append({
                        'name': product_options[i].get('name'),
                        'value': option_value
                    })
            variant_dict = {
                'id': variant.get('admin_graphql_api_id', ''),
                'barcode': variant.get('barcode'),
                'sku': variant.get('sku'),
                'price': variant.get('price'),
                'taxable': variant.get('taxable'),
                'title': variant.get('title'),
                'selectedOptions': selected_options,
                'inventoryItem': inventoryItem,
                'inventoryPolicy': variant.get('inventory_policy').upper(),
                'media': {'nodes': variant_media},
                'createdAt': shopify_utc_iso_format(variant.get('created_at')),
                'updatedAt': shopify_utc_iso_format(variant.get('updated_at'))
            }
            variant_nodes.append(variant_dict)

        # category
        category_payload = webhook_response.get('category', {})
        category = {}
        if category_payload:
            category = {
                'id': category_payload.get('admin_graphql_api_id'),
                'fullName': category_payload.get('full_name'),
                'name': category_payload.get('name'),
            }

        # options
        options = [{'name': option.get('name', ''), 'values': option.get('values', [])} for option in webhook_response.get('options', [])]

        # description (not included!)
        graphql_product_dict = {
            'legacyResourceId': webhook_response.get('id'),
            'id': webhook_response.get('admin_graphql_api_id'),
            'title': webhook_response.get('title'),
            'descriptionHtml': webhook_response.get('body_html'),
            'productType': webhook_response.get('product_type'),
            'category': category,
            'tags': [tag.strip() for tag in webhook_response.get('tags', '').split(',') if tag.strip()] or [],
            'variants': {'nodes': variant_nodes},
            'options': options,
            'media': {'nodes': media_nodes},
            'createdAt': shopify_utc_iso_format(webhook_response.get('created_at')),
            'updatedAt': shopify_utc_iso_format(webhook_response.get('updated_at')),
            'resourcePublications': {'nodes': []},
        }

        return graphql_product_dict

    def action_publish_unpublish_shopify_products(self):
        """
        Task: T5836 - Migrate Shopify to v19
        Opens Shopify product's manage sales channels wizard.
        """
        action = self.env.ref('valutoria_online_sales_integrations.action_shopify_product_publications_wizard').read()[0]
        ctx = self.env.context.copy()
        shopify_sales_channel_ids = self.shopify_sales_channel_ids.ids
        ctx['default_shopify_sales_channel_ids'] = [(6, 0, shopify_sales_channel_ids)]
        ctx.update({'active_record_id': self.id})
        action['context'] = ctx
        return action

    def get_shopify_sales_channels(self, shopify_sales_channel_dict):
        """
        Task: T5836 - Migrate Shopify to v19
        This method processes Shopify publication(sales channel) data (fetched via GraphQL) and ensures that corresponding 'shopify.sales.channels.ts' records exist in Odoo.
        If a publication(sales channel) does not exist, it is created. Finally, it returns the IDs in the format required for setting Many2many shopify publication field in listing.
        Args:
            shopify_sales_channel_dict (dict): Dictionary containing Shopify publication(sales channel) data from the GraphQL API response.
        Returns:
            Dictionary: Returns dictionary which contains 'shopify_sales_channel_ids' to update/set in listing.
        """
        if not shopify_sales_channel_dict:
            return False, []

        shopify_sales_channel_obj = self.env['shopify.sales.channels.ts']
        shopify_sales_channel_list = []

        # Extract the list of publication(sales channel) nodes from the GraphQL response
        channels = shopify_sales_channel_dict.get("nodes", {})
        for channel in channels:
            sales_channel_id = str(extract_numeric_id(channel.get('publication', {}).get('id', '')))
            # Find an existing channel record in 'shopify.sales.channels.ts'.
            shopify_sales_channel_id = shopify_sales_channel_obj.search([("sales_channel_id", "=", sales_channel_id)], limit=1)

            # Create channel record if not found in 'shopify.sales.channels.ts'.
            if not shopify_sales_channel_id:
                publication_nodes = channel.get('publication', {}).get('catalog', {}).get('apps', {}).get('nodes', [])
                # Extract publication name from response (each publication_nodes list contains one record so take first instead of iterate over loop)
                publication_name = publication_nodes and publication_nodes[0].get('title', '')
                if publication_name:
                    shopify_sales_channel_id = shopify_sales_channel_obj.create({"name": publication_name or '', "sales_channel_id": sales_channel_id, })
            shopify_sales_channel_list.append(shopify_sales_channel_id.id)
        return {'shopify_sales_channel_ids': [(6, 0, shopify_sales_channel_list)]}, shopify_sales_channel_list

    def shopify_product_query_filter(self, from_date, to_date, import_date_based_on=None, import_draft_products=False):
        """
        Task: T5836 - Migrate Shopify to v19
        Added this to Generates and returns the filter used in the GraphQL query to import multiple Shopify products.
        Args:
            from_date (datetime): From date to import listing from shopify to odoo.
            to_date (datetime): To date to import listing from shopify to odoo.
            import_date_based_on (str): Indicates based on update date or created date.
            import_draft_products (bool): The boolean value indicate is draft product has been import.
        Returns:
            String (str): String states query filter.
        """
        filters = []
        # Set default to_date to current date if not provided
        to_date = to_date or fields.Datetime.now()
        if from_date:
            from_date = pytz.UTC.localize(from_date)
            to_date = pytz.UTC.localize(to_date)
            # Convert dates to ISO 8601 format (YYYY-MM-DD) as required by the GraphQL query.
            iso_from = from_date.isoformat().replace('+00:00', 'Z')
            iso_to = to_date.isoformat().replace('+00:00', 'Z')
            date_field = 'updated_at' if import_date_based_on == 'updated_at_min' else 'created_at'
            filters.append(f"{date_field}:>='{iso_from}' {date_field}:<='{iso_to}'")
        else:
            status = "DRAFT" if import_draft_products else "ACTIVE"
            filters.append(f"status:{status}")
        return "".join(filters)

    def fetch_all_shopify_products(self, from_listing_date, to_listing_date, mk_instance_id, import_date_based_on='updated_at_min', import_draft_products=False):
        """
        Task: T5836 - Migrate Shopify to v19
        Migrate this method that fetches a list of Shopify products using the GraphQL API based on the provided options.
        - New method parameter added 'mk_instance_id'.
        Args:
            from_listing_date (datetime): From date to import listing from shopify to odoo.
            to_listing_date (datetime): To date to import listing from shopify to odoo.
            mk_instance_id (record): Recordset of mk.instance model.
            import_date_based_on (str): Indicates based on update date or created date.
            import_draft_products (boolean): The boolean value indicate is draft product has been import.
        Returns:
            shopify_product_list (list): A list of dictionaries containing Shopify product data.
        Raises:
            MarketplaceException: If the GraphQL query fails or any error occurs during the API request.
        """
        cursor = None
        shopify_product_list = []
        query_filter = self.shopify_product_query_filter(from_listing_date, to_listing_date, import_date_based_on,
                                                         import_draft_products)  # e.g. 'updated_at:>=2025-07-11 updated_at:<=2025-08-05'

        while True:
            try:
                variables = {"productsCursor": cursor, "queryFilter": query_filter}
                res = mk_instance_id.execute_graphql_query(GET_MULTIPLE_PRODUCTS, variables)
                product_list = res.get('data', {}).get('products', {})

                # Exclude the 'pageInfo' dictionary from the product list, keeping only product entries.
                if product_list:
                    shopify_product_list.extend(product_list[:len(product_list) - 1])
                    page_info = product_list[-1].get('pageInfo', {})
                    if not page_info.get('hasNextPage', False):
                        break

                    cursor = page_info.get('endCursor', None)
            except Exception as e:
                raise MarketplaceException("Failed to fetch Shopify products: %s" % str(e))

        return shopify_product_list

    def mapping_shopify_weight_name(self, shopify_weight_name, reverse=False):
        """
        Task: T5836 - Migrate Shopify to v19
        Added this method to maps Shopify's weight unit name to the corresponding base marketplace weight unit abbreviation.
        If True, map abbreviation -> Shopify name.
        Args:
            shopify_weight_name (str): Shopify weight unit name received from the API response (e.g., 'OUNCES').
            reverse (bool): If True, map abbreviation -> Shopify name. e.g. 'oz'(marketplace weight unit) to 'OUNCES' (shopify weight unit).
        Returns:
            shopify_converted_weight_name (str): Corresponding weight unit abbreviation (e.g., 'oz').
        """
        weight_map = {
            'OUNCES': 'oz',
            'GRAMS': 'g',
            'KILOGRAMS': 'kg',
            'POUNDS': 'lb',
        }
        if not shopify_weight_name:
            return ''

        if reverse:
            reverse_map = {v: k for k, v in weight_map.items()}
            return reverse_map.get(shopify_weight_name, '')

        return weight_map.get(shopify_weight_name, '')

    def prepare_attribute_line_vals(self, shopify_product_dict):
        """
        Task: T5836 - Migrate Shopify to v19
        Migrated from Shopify REST API to GraphQL API.
        """
        product_attribute_obj = self.env['product.attribute']
        product_attribute_value_obj = self.env['product.attribute.value']
        attribute_line_vals = []
        mk_log_id = self.env.context.get('mk_log_id', False)
        queue_line_id = self.env.context.get('queue_line_id', False)
        shopify_variant_list = shopify_product_dict.get("variants", {}).get('nodes', [])
        if len(shopify_variant_list) >= 1:
            for product_attribute_dict in shopify_product_dict.get("options", ""):
                attribute_name = product_attribute_dict.get("name", "")
                attribute_values = product_attribute_dict.get('values', '')
                product_attribute_id = product_attribute_obj.search([("name", "=ilike", attribute_name)], limit=1)
                if product_attribute_id and product_attribute_id.create_variant != 'always':
                    mk_instance_id = self.env.context.get('mk_instance_id') or mk_log_id.mk_instance_id
                    log_message = f"IMPORT LISTING ITEM: The Variants Creation Mode for the attribute {product_attribute_id.name} is not set to 'Instantly.' You will need to create products manually to sync products with {product_attribute_id.name} attribute."
                    self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id,
                                                         mk_log_line_dict={'error': [{'log_message': log_message, 'queue_job_line_id': queue_line_id and queue_line_id.id or False}]})
                    return False
                if not product_attribute_id:
                    product_attribute_id = product_attribute_obj.create({"name": attribute_name})

                product_attribute_value_id_list = []
                for attribute_value in attribute_values:
                    attrib_value = product_attribute_value_obj.search([("attribute_id", "=", product_attribute_id.id), ("name", "=ilike", attribute_value)], limit=1)
                    if not attrib_value:
                        attrib_value = product_attribute_value_obj.with_context(active_id=False).create({"attribute_id": product_attribute_id.id, "name": attribute_value})
                    product_attribute_value_id_list.append(attrib_value.id)

                if product_attribute_value_id_list:
                    attribute_line_ids_data = [0, False, {"attribute_id": product_attribute_id.id, "value_ids": [[6, False, product_attribute_value_id_list]]}]
                    attribute_line_vals.append(attribute_line_ids_data)
        return attribute_line_vals

    def all_variants_have_same_price(self, variant_list):
        """
        Check if all variants in the given list have the same price.

        :param variant_list: List of variant dictionaries containing price information.
        :return: True if all variants have the same price, False otherwise.
        """
        # Extract all the prices from the variants
        prices = [variant_item['price'] for variant_item in variant_list]

        # Check if all prices are the same
        return all(price == prices[0] for price in prices)

    def create_odoo_template_for_shopify_product(self, shopify_product_dict, existing_odoo_product, mk_instance_id, shopify_product_category_id, update_product_price):
        """
        Task: T5836 - Migrate Shopify to v19
        Create or update Odoo product templates based on Shopify product data.
        """
        # Prepare basic product template values
        product_template_vals = self._prepare_product_template_vals(shopify_product_dict, mk_instance_id, shopify_product_category_id)
        if not product_template_vals:
            return False

        # Create product template in Odoo
        odoo_template_obj = self.env["product.template"]
        product_tmpl_id = odoo_template_obj.create(product_template_vals)

        shopify_variant_list = shopify_product_dict.get("variants", {}).get('nodes', [])

        if len(shopify_variant_list) > 1:
            # Handle multiple variants for the created product template
            self._create_variants_for_template(shopify_variant_list, shopify_product_dict, product_tmpl_id, existing_odoo_product, mk_instance_id, update_product_price)
        else:
            # Handle a single variant for the created product template
            self._update_single_variant(shopify_variant_list[0], product_tmpl_id, existing_odoo_product, update_product_price, mk_instance_id)

        return product_tmpl_id

    def _prepare_product_template_vals(self, shopify_product_dict, mk_instance_id, shopify_product_category_id):
        """
        Task: T5836 - Migrate Shopify to v19
        Prepare values for creating a product template in Odoo.
        """
        shopify_product_title = shopify_product_dict.get("title", "")
        attribute_line_vals = self.prepare_attribute_line_vals(shopify_product_dict)

        if not attribute_line_vals:
            return False

        product_template_vals = {
            'name': shopify_product_title,
            'is_storable': True,
            'type': 'consu',
            'attribute_line_ids': attribute_line_vals,
            'description_sale': shopify_product_dict.get("description", ""),
        }

        all_same_price = self.all_variants_have_same_price(shopify_product_dict.get("variants", {}).get('nodes', []))
        if all_same_price:
            template_price = shopify_product_dict.get("variants", {}).get('nodes', []) and shopify_product_dict.get("variants", {}).get('nodes', [])[0]['price']
            product_template_vals['list_price'] = self._convert_price_if_needed(template_price, mk_instance_id)

        if mk_instance_id.is_update_odoo_product_category and shopify_product_category_id:
            odoo_product_category_for_shopify_product = self.env['product.category'].create_or_get_odoo_category_for_shopify_product(shopify_product_category_id)
            product_template_vals.update({'categ_id': odoo_product_category_for_shopify_product.id})

        return product_template_vals

    def _convert_price_if_needed(self, price, mk_instance_id):
        """
        Convert price if the marketplace currency is different from the company's currency.
        """
        if mk_instance_id.pricelist_id.currency_id.id == mk_instance_id.company_id.currency_id.id:
            return float(price)
        else:
            return mk_instance_id.pricelist_id.currency_id._convert(float(price), mk_instance_id.company_id.currency_id, self.env.user.company_id, fields.Date.today())

    def _create_variants_for_template(self, shopify_variant_list, shopify_product_dict, product_tmpl_id, existing_odoo_product, mk_instance_id, update_product_price):
        """
        Task: T5836 - Migrate Shopify to v19
        Create variants for a product template in Odoo.
        """
        for variant_dict in shopify_variant_list:
            shopify_attribute_dict = self._prepare_shopify_attribute_dict(variant_dict, shopify_product_dict)
            odoo_product_id = self._find_odoo_product_from_marketplace_attribute(shopify_attribute_dict, product_tmpl_id)

            # Prepare values for updating the variant
            product_update_vals = {'default_code': variant_dict.get('sku')}
            barcode = variant_dict.get('barcode')
            if barcode:
                product_update_vals.update({'barcode': barcode})

            odoo_product_id.write(product_update_vals)
            existing_odoo_product.update({str(extract_numeric_id(variant_dict.get('id'))): odoo_product_id})

    def _prepare_shopify_attribute_dict(self, variant_dict, shopify_product_dict):
        """
        Task: T5836 - Migrate Shopify to v19
        Prepare Shopify attribute dictionary from variant and product data.
        """
        shopify_attribute_dict = {}
        for attribute_dict in variant_dict.get('selectedOptions', []):
            shopify_attribute_dict.update({attribute_dict.get('name'): attribute_dict.get('value')})
        return shopify_attribute_dict

    def _update_single_variant(self, variant_dict, product_tmpl_id, existing_odoo_product, update_product_price, mk_instance_id):
        """
        Task: T5836 - Migrate Shopify to v19
        Update the values of a single variant product.
        """
        product_tml_update_vals = {'default_code': variant_dict.get('sku')}
        shopify_weight_dict = variant_dict.get('inventoryItem', {}).get('measurement', {}).get('weight', {})
        if variant_dict.get('barcode'):
            product_tml_update_vals.update({'barcode': variant_dict.get('barcode')})

        # Update price if applicable
        price = variant_dict.get('price')
        if price:
            product_tml_update_vals.update({'list_price': self._convert_price_if_needed(price, mk_instance_id)})

        # Convert and update weight if available
        mapping_shopify_weight_name = self.mapping_shopify_weight_name(shopify_weight_dict.get('unit', ''))
        shopify_converted_weight = self.env['mk.listing']._marketplace_convert_weight(shopify_weight_dict.get('value', ''), mapping_shopify_weight_name)

        if shopify_converted_weight and product_tmpl_id:
            product_tml_update_vals.update({'weight': shopify_converted_weight})

        product_tmpl_id.write(product_tml_update_vals)
        existing_odoo_product.update({str(extract_numeric_id(variant_dict.get('id'))): product_tmpl_id.product_variant_ids})

    def shopify_check_is_listing_published(self, shopify_sales_channel_ids_list):
        """
        Task: T5836 - Migrate Shopify to v19
        Added - This method will check weather this product is published on "Online Store" or not.
        Args:
            shopify_sales_channel_ids_list (list): List of sales channel ids in which the current product is published.
        Returns:
            bool: Returns True if listing(product) is published on online store.
        """
        if not shopify_sales_channel_ids_list:
            return False
        channel_id = self.env['shopify.sales.channels.ts'].search([('name', '=', 'Online Store')], limit=1)
        if channel_id and channel_id.id in shopify_sales_channel_ids_list:
            return True
        else:
            return False

    def prepare_marketplace_listing_vals_for_shopify(self, mk_instance_id, shopify_product_dict, odoo_product_id, shopify_product_category_id, shopify_product_type):
        """
        Task: T5836 - Migrate Shopify to v19
        Migrated from Shopify REST API to GraphQL API.
        """
        vals = {}
        mk_id = str(extract_numeric_id(shopify_product_dict.get('id', "")))
        shopify_product_tags = shopify_product_dict.get('tags', [])
        shopify_variant_list = shopify_product_dict.get('variants', {}).get('nodes', [])
        shopify_product_title = shopify_product_dict.get("title", "")
        shopify_product_body_html = shopify_product_dict.get("descriptionHtml", "")
        shopify_product_updated_at = convert_shopify_datetime_to_utc(shopify_product_dict.get("updatedAt", ""))
        shopify_product_created_at = convert_shopify_datetime_to_utc(shopify_product_dict.get("createdAt", ""))

        if shopify_product_category_id:
            vals.update({'shopify_product_category_id': shopify_product_category_id.id})

        vals.update(
            {'name': shopify_product_title,
             'mk_instance_id': mk_instance_id.id,
             'product_tmpl_id': odoo_product_id.product_tmpl_id.id,
             'mk_id': mk_id,
             'listing_create_date': shopify_product_created_at,
             'listing_update_date': shopify_product_updated_at,
             'description': shopify_product_body_html,
             'is_listed': True,
             'number_of_variants_in_mk': len(shopify_variant_list),
             'shopify_product_type_id': shopify_product_type.id if shopify_product_type else False
             })

        shopify_tag_vals = self.prepare_tag_vals(shopify_product_tags)
        if shopify_tag_vals:
            vals.update(shopify_tag_vals)

        # Set publications
        shopify_publications, shopify_sales_channel_ids_list = self.get_shopify_sales_channels(shopify_product_dict.get('resourcePublications', {}))
        shopify_publications and vals.update(shopify_publications)
        is_published = self.shopify_check_is_listing_published(shopify_sales_channel_ids_list)
        vals.update({'is_published': is_published})
        return vals

    def prepare_marketplace_listing_item_vals_for_shopify(self, shopify_product_dict, shopify_variant_dict, mk_instance_id, odoo_product_id, mk_listing_id):
        """
        Task: T5836 - Migrate Shopify to v19
        Migrated from Shopify REST API to GraphQL API.
        """
        variant_title = shopify_product_dict.get("title", "") if shopify_variant_dict.get("title", "") == 'Default Title' else shopify_variant_dict.get("title", "")
        variant_inventory_management = shopify_variant_dict.get('inventoryItem', {}).get('tracked', False)
        shopify_variant_weight_unit = self.mapping_shopify_weight_name(shopify_variant_dict.get('inventoryItem', {}).get('measurement', {}).get('weight', {}).get('unit', ''))
        vals = {
            'name': variant_title,
            'product_id': odoo_product_id.id,
            'default_code': shopify_variant_dict.get("sku", ""),
            'barcode': shopify_variant_dict.get("barcode", ""),
            'mk_listing_id': mk_listing_id.id,
            'mk_id': str(extract_numeric_id(shopify_variant_dict.get("id", ""))),
            'mk_instance_id': mk_instance_id.id,
            'item_create_date': convert_shopify_datetime_to_utc(shopify_variant_dict.get("createdAt", "")),
            'item_update_date': convert_shopify_datetime_to_utc(shopify_variant_dict.get("updatedAt", "")),
            'is_listed': True,
            'is_taxable': shopify_variant_dict.get('taxable'),
            'inventory_item_id': str(extract_numeric_id(shopify_variant_dict.get('inventoryItem', {}).get('id', ''))),
            'continue_selling': shopify_variant_dict.get("inventoryPolicy", ""),
            'weight_unit': shopify_variant_weight_unit
        }
        if variant_inventory_management:
            vals.update({'inventory_management': 'shopify'})
        else:
            vals.update({'inventory_management': 'dont_track'})
        return vals

    def prepare_tag_vals(self, shopify_product_tags):
        """
        Task: T5836 - Migrate Shopify to v19
        Migrated from Shopify REST API to GraphQL API.
        """
        shopify_tag_obj = self.env['shopify.tags.ts']
        shopify_tag_list = []
        sequence = 1
        for tag in shopify_product_tags:
            if len(tag) < 1:
                continue
            shopify_tag_id = shopify_tag_obj.search([('name', '=', tag.strip())], limit=1)
            if not shopify_tag_id:
                shopify_tag_id = shopify_tag_obj.create({'name': tag.strip(), 'sequence': sequence})
                sequence += 1
            shopify_tag_list.append(shopify_tag_id.id)
        return {'tag_ids': [(6, 0, shopify_tag_list)]}

    def _set_missing_shopify_media_ids(self, shopify_image_response_vals):
        """
        Task: T5836 - Migrate Shopify to v19
        write missing media_id for existing images(in existing listing) by comparing with Shopify images.
        used same method to set media_id while importing or exporting shopify product media.
        Args:
            shopify_image_response_vals (dict): Dictionary contains specific shopify product media.
        Returns:
            True (bool): Returns true on successful.
        """
        try:
            mk_listing_image = self.env['mk.listing.image']
            scope = self.env.context.get('scope', '')

            images_without_media_domain = [
                ('media_id', '=', False),
                ('mk_id', '!=', False),  # only in existing listing do not consider new added
                ('mk_listing_id', '=', self.id)
            ]

            # for first time doesn't have media id and existing if(not have media_id and mk_id for (if user add new image then exclude that))
            images_without_media = mk_listing_image.search(images_without_media_domain)
            if not images_without_media:
                return True

            # Build dict {hash -> shopify_media_id}
            shopify_hash_map = {}
            for image in shopify_image_response_vals:
                if image.get('mediaContentType', '') != 'IMAGE':
                    continue

                image_url = ''
                if scope == 'import':
                    image_url = image.get('preview').get('image', {}).get('url', '')
                elif scope == 'export':
                    image_url = image.get('image', {}).get('url', '')  # at the time of import
                if not image_url:
                    continue

                shopify_image_id = str(extract_numeric_id(image.get('id', "")))

                response = requests.get(image_url, stream=True, verify=True, timeout=10)
                if response.status_code == 200:
                    image = base64.b64encode(response.content)
                    img = Image.open(io.BytesIO(base64.b64decode(image)))
                    shopify_hash_map[str(imagehash.phash(img))] = shopify_image_id

            if shopify_hash_map:
                #  Now try to map existing images
                for img_rec in images_without_media:
                    if not img_rec.image:
                        continue
                    local_img = Image.open(io.BytesIO(base64.b64decode(img_rec.image)))
                    local_hash = str(imagehash.phash(local_img))

                    shopify_media_id = shopify_hash_map.get(local_hash)
                    if shopify_media_id:
                        img_rec.write({
                            "media_id": shopify_media_id,
                        })
            return True

        except Exception as e:
            _logger.error("Error while setting missing Shopify media IDs: %s", str(e))
            return False

    def sync_product_image_from_shopify(self, mk_instance_id, shopify_product_dict):
        """
        Task: T5836 - Migrate Shopify to v19
        Migrate this method to GraphQL API.
        Also remove an image from listing if it removed from shopify.
        Args:
            mk_instance_id (recordset): Recordset of mk.instance model,
            shopify_product_dict (dictionary): Dictionary holds shopify product data.
        Returns:
            True (boolean): Returns True.
        """
        shopify_image_response_vals = shopify_product_dict.get('media', {}).get('nodes', [])
        self.with_context(scope='import')._set_missing_shopify_media_ids(shopify_image_response_vals)
        shopify_variant_list = shopify_product_dict.get('variants', {}).get('nodes', [])

        # Map shopify image id with list of shopify variant id
        shopify_image_to_variant_map = {}  # e.g. {28240604987445: [44172041748533], 28540929867829: [44172041715765]}  imageId:variant list
        for variant in shopify_variant_list:
            variant_id = str(extract_numeric_id(variant.get("id", "")))
            for variant_media in variant.get("media", {}).get('nodes', []):
                image_id = str(extract_numeric_id(variant_media.get("id", "")))  # MediaImage
                if image_id and variant_media.get('mediaContentType', '') == 'IMAGE':
                    shopify_image_to_variant_map.setdefault(image_id, []).append(variant_id)

        mk_listing_image = self.env['mk.listing.image']
        mk_listing_item_obj = self.env['mk.listing.item']
        processed_shopify_image_ids = []

        for position, image in enumerate(shopify_image_response_vals, start=1):
            # Include only image type
            if image.get('mediaContentType', '') != 'IMAGE':
                continue

            image_res = image.get('preview', {}).get('image', {})
            image_url = image_res.get('url', '') if image_res else ''
            if image_url:
                shopify_image_id = str(extract_numeric_id(image.get('id', "")))  # MediaImage
                variant_ids = shopify_image_to_variant_map.get(shopify_image_id, [])

                mk_listing_item_ids = mk_listing_item_obj.search([('mk_instance_id', '=', mk_instance_id.id), ('mk_id', 'in', variant_ids)])
                listing_image_id = mk_listing_image.search([('media_id', '=', shopify_image_id)])

                image_binary = base64.b64encode(requests.get(image_url).content)
                shopify_alt_text = image.get('alt', '')
                vals = {
                    'url': image_url,
                    'name': self.name,
                    'mk_id': shopify_image_id,
                    'media_id': shopify_image_id,
                    'sequence': position,
                    'image': image_binary,
                    'mk_listing_id': self.id,
                    'shopify_alt_text': shopify_alt_text,
                    'mk_listing_item_ids': [(6, 0, mk_listing_item_ids.ids)],
                }
                if listing_image_id:
                    listing_image_id.write(vals)
                else:
                    mk_listing_image.create(vals)

                for listing_item in mk_listing_item_ids:
                    listing_item.product_id.write({'image_1920': image_binary})

                if position == 1:
                    self.product_tmpl_id.write({'image_1920': image_binary})

                processed_shopify_image_ids.append(shopify_image_id)

        need_to_remove_shopify_listing_image_ids = self.env['mk.listing.image'].search(
            [('mk_listing_id', '=', self.id), ('media_id', 'not in', processed_shopify_image_ids), ('mk_id', '!=', False)])

        need_to_remove_shopify_listing_image_ids and need_to_remove_shopify_listing_image_ids.unlink()
        return True

    def get_existing_mk_listing_and_odoo_product(self, shopify_variant_list, mk_instance_id):
        """
        Task: T5836 - Migrate Shopify to v19
        Migrated from Shopify REST API to GraphQL API.
        """
        existing_mk_product = {}
        existing_odoo_product = {}
        odoo_product_template = self.env['product.template']
        for variant_dict in shopify_variant_list:
            variant_id = str(extract_numeric_id(variant_dict.get("id", "")))
            odoo_product_id, listing_item_id = self.get_odoo_product_variant_and_listing_item(mk_instance_id, variant_id, variant_dict.get("barcode", ""), variant_dict.get("sku", ""))
            if odoo_product_id:
                odoo_product_template |= odoo_product_id.product_tmpl_id
                existing_odoo_product.update({variant_id: odoo_product_id})
            elif listing_item_id and not odoo_product_id:
                existing_odoo_product.update({variant_id: listing_item_id.product_id})
            listing_item_id and existing_mk_product.update({variant_id: listing_item_id})
        return existing_mk_product, existing_odoo_product, odoo_product_template

    def shopify_create_listing_item_in_odoo(self, odoo_product_template, mk_instance_id, shopify_product_dict, variant_dict, existing_odoo_product, shopify_product_category_id, update_product_price, variant_sequence, shopify_product_type):
        """
        Task: T5836 - Migrate Shopify to v19
        Migrated from Shopify REST API to GraphQL API.
        - The method parameter product_category_id has been replaced with shopify_product_category_id,
        - New method parameter added 'shopify_product_type'.
        """
        mk_listing_id = self
        variant_id = str(extract_numeric_id(variant_dict.get("id", "")))
        variant_sku = variant_dict.get("sku") or False
        variant_barcode = variant_dict.get("barcode") or False
        odoo_product_id = existing_odoo_product.get(variant_id, False)
        mk_log_id = self.env.context.get('mk_log_id', False)
        queue_line_id = self.env.context.get('queue_line_id', False)
        mk_listing_item_obj = self.env['mk.listing.item']
        if not mk_listing_id:
            if not odoo_product_template and not mk_instance_id.is_create_products:
                log_message = f"IMPORT LISTING: Odoo Product not found for Shopify Product : {shopify_product_dict.get('title', '')} and SKU: {variant_sku} and Barcode : {variant_barcode}"
                self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id,
                                                     mk_log_line_dict={'error': [{'log_message': log_message, 'queue_job_line_id': queue_line_id and queue_line_id.id or False}]})
                return mk_listing_item_obj, mk_listing_id, 'break'
            if not odoo_product_template:
                # Method parameter product_category_id has been replaced with shopify_product_category_id.
                odoo_product_template = self.with_context(mk_instance_id=mk_instance_id).create_odoo_template_for_shopify_product(shopify_product_dict, existing_odoo_product, mk_instance_id,
                                                                                                                                  shopify_product_category_id, update_product_price)
                if not odoo_product_template:
                    return mk_listing_item_obj, mk_listing_id, 'break'
                odoo_product_id = existing_odoo_product.get(variant_id, False)
            if not odoo_product_id:
                log_message = f"IMPORT LISTING ITEM: Odoo Product {odoo_product_template.name} found but Odoo Product Variant not found for Shopify Product Variant : {shopify_product_dict.get('title', '')} and SKU: {variant_sku} and Barcode : {variant_barcode} " \
                              "This may be due to SKU or Barcode not configured properly on the Shopify. "
                self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id,
                                                     mk_log_line_dict={'error': [{'log_message': log_message, 'queue_job_line_id': queue_line_id and queue_line_id.id or False}]})
                return mk_listing_item_obj, mk_listing_id, 'continue'
            # New method parameter added 'shopify_product_type' and method parameter product_category_id has been replaced with shopify_product_category_id.
            shopify_product_template_vals = self.prepare_marketplace_listing_vals_for_shopify(mk_instance_id, shopify_product_dict, odoo_product_id, shopify_product_category_id,
                                                                                              shopify_product_type)
            mk_listing_id = self.create(shopify_product_template_vals)
            log_message = f'IMPORT LISTING: {mk_listing_id.name} successfully created'
            self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id,
                                                 mk_log_line_dict={'success': [{'log_message': log_message, 'queue_job_line_id': queue_line_id and queue_line_id.id or False}]})
        if not odoo_product_id:
            if not mk_instance_id.is_create_products:
                log_message = f"IMPORT LISTING ITEM: Odoo Product Variant not found for Shopify Product Variant : {shopify_product_dict.get('title', '')} and SKU: {variant_sku} and Barcode : {variant_barcode}"
                self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id,
                                                     mk_log_line_dict={'error': [{'log_message': log_message, 'queue_job_line_id': queue_line_id and queue_line_id.id or False}]})
                return mk_listing_item_obj, mk_listing_id, 'continue'
            if odoo_product_template.attribute_line_ids:
                shopify_attribute_ids = self.env["product.attribute"]
                odoo_attributes = odoo_product_template.attribute_line_ids.attribute_id
                for attribute in shopify_product_dict.get('options'):
                    attribute_id = self.env["product.attribute"].search([('name', '=ilike', attribute["name"]), ('create_variant', '=', 'always')], limit=1)
                    shopify_attribute_ids |= attribute_id
                if odoo_attributes != shopify_attribute_ids or len(odoo_attributes) != len(shopify_product_dict.get('options')):
                    log_message = f"IMPORT LISTING ITEM: Odoo attribute ({','.join(odoo_attributes.mapped('name'))}) isn't matching with Shopify attribute ({','.join(shopify_attribute_ids.mapped('name'))}) for Shopify Product : {shopify_product_dict.get('title', '')}"
                    self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id,
                                                         mk_log_line_dict={'error': [{'log_message': log_message, 'queue_job_line_id': queue_line_id and queue_line_id.id or False}]})
                    return mk_listing_item_obj, mk_listing_id, 'break'
                else:
                    shopify_attribute_dict = {}
                    for attribute_dict in variant_dict.get('selectedOptions', []):
                        shopify_attribute_dict.update({attribute_dict.get('name'): attribute_dict.get('value')})
                    self.env['product.template.attribute.line'].create_or_update_ptal(shopify_attribute_dict, odoo_product_template)
                    odoo_product_id = self._find_odoo_product_from_marketplace_attribute(shopify_attribute_dict, odoo_product_template)
                    odoo_prod_vals = {'default_code': variant_sku}
                    if variant_barcode:
                        odoo_prod_vals.update({'barcode': variant_barcode})
                    odoo_product_id.write(odoo_prod_vals)
            if not odoo_product_id:
                log_message = f"IMPORT LISTING ITEM: Non Variation Odoo Product {odoo_product_template.name} found. \n1. You have to add Attribute and Values in Odoo Product.\n2. Set Sku and " \
                              "Barcode According to the Shopify Variants.\n3. Try to re-sync again."
                self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id,
                                                     mk_log_line_dict={'error': [{'log_message': log_message, 'queue_job_line_id': queue_line_id and queue_line_id.id or False}]})
                return mk_listing_item_obj, mk_listing_id, 'continue'
                # shopify_attribute_dict = {}
                # for index, attribute_dict in enumerate(shopify_product_dict.get('options'), start=1):
                #     attribute_value = variant_dict.get("option{}".format(index))
                #     shopify_attribute_dict.update({attribute_dict.get('name'): attribute_value})
                # attribute_line_vals = self.prepare_attribute_line_vals(shopify_product_dict)
                # self.env['product.template.attribute.line'].create_or_update_ptal(shopify_attribute_dict, odoo_product_template, attribute_line_vals)
                # odoo_product_id = self._find_odoo_product_from_marketplace_attribute(shopify_attribute_dict, odoo_product_template)
                # odoo_prod_vals = {'default_code': variant_sku}
                # if variant_barcode:
                #     odoo_prod_vals.update({'barcode': variant_barcode})
                # odoo_product_id.write(odoo_prod_vals)
        mk_listing_item_vals = self.prepare_marketplace_listing_item_vals_for_shopify(shopify_product_dict, variant_dict, mk_instance_id, odoo_product_id, mk_listing_id)
        mk_listing_item_vals.update({'sequence': variant_sequence})
        shopify_weight_dict = variant_dict.get('inventoryItem', {}).get('measurement', {}).get('weight', {})
        mapping_shopify_weight_name = self.mapping_shopify_weight_name(shopify_weight_dict.get('unit', ''))
        shopify_converted_weight = mk_listing_id._marketplace_convert_weight(shopify_weight_dict.get('value', ''), mapping_shopify_weight_name)
        if shopify_converted_weight and odoo_product_id and not odoo_product_id.weight:
            odoo_product_id.weight = shopify_converted_weight
        listing_item_id = mk_listing_item_obj.create(mk_listing_item_vals)
        self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id, mk_log_line_dict={
            'success': [{'log_message': f'IMPORT LISTING ITEM: {mk_listing_id.name} ({listing_item_id.mk_id}) successfully created',
                         'queue_job_line_id': queue_line_id and queue_line_id.id or False}]})
        return listing_item_id, mk_listing_id, 'success'

    def create_shopify_product_category(self, shopify_product_category_dict):
        """
        Task: T5836 - Migrate Shopify to v19
        Added this method to recursively creates or gets Shopify product categories based on a Shopify category name.

        shopify_product_category_dict(dict) : A dictionary containing Shopify category details.
        parent(recordset) : The Shopify product category recordset.
        """
        shopify_product_category_obj = self.env['shopify.product.category.ts']
        category_id = shopify_product_category_dict.get('id', '').split('/')[-1]  # e.g. shopify_product_category_dict.get('id', '') : 'gid://shopify/TaxonomyCategory/ap-1'
        category_name = shopify_product_category_dict.get('name', '')
        parent = False

        full_name = shopify_product_category_dict.get('fullName', '')
        category_parts = [category.strip() for category in full_name.split('>')]

        for name in category_parts:
            domain = ['|', ('shopify_category_id', '=ilike', category_id), ('name', '=ilike', name)]
            if parent:
                domain.append(('parent_id', '=', parent.id))
            else:
                domain.append(('parent_id', '=', False))

            category = shopify_product_category_obj.search(domain, limit=1)

            if not category:
                category = self.env['shopify.product.category.ts'].create({
                    'name': name,
                    'parent_id': parent.id if parent else False,
                })
                if category_name == name.strip():
                    category.write({'shopify_category_id': category_id})
            parent = category

        return parent

    def get_shopify_product_category(self, shopify_product_category_dict):
        """
        Task: T5836 - Migrate Shopify to v19
        Added this method to search or create shopify category in 'shopify.product.category.ts' and return recordset of shopify product category.

        shopify_product_category_dict(dict) : A dictionary containing Shopify category details.
        recordset : The Shopify product category recordset.
        """
        if not shopify_product_category_dict:
            return False

        shopify_category_id = shopify_product_category_dict.get('id', '').split('/')[-1] # e.g. shopify_product_category_dict.get('id', '') : 'gid://shopify/TaxonomyCategory/ap-1'
        shopify_category_name = shopify_product_category_dict.get('name', '')
        shopify_category = self.env['shopify.product.category.ts'].search(['|', ('shopify_category_id', '=ilike', shopify_category_id), ('name', '=ilike', shopify_category_name)], limit=1)
        if shopify_category:
            if not shopify_category.shopify_category_id:
                shopify_category.write({'shopify_category_id':shopify_category_id})
            return shopify_category
        return self.create_shopify_product_category(shopify_product_category_dict)

    def get_shopify_product_type(self, shopify_product_type):
        """
        Task: T5836 - Migrate Shopify to v19
        Added this method to search or create shopify product type in 'shopify.product.type.ts' model and return recordset of shopify product type.

        shopify_product_type(str) : String indicates shopify product type.
        recordset : The Shopify product type recordset.
        """
        if not shopify_product_type:
            return False
        shopify_product_type_obj = self.env['shopify.product.type.ts']
        shopify_product_type_id = shopify_product_type_obj.search([('name', '=ilike', shopify_product_type)], limit=1)
        if not shopify_product_type_id:
            shopify_product_type_id = shopify_product_type_obj.create({'name': shopify_product_type})
        return shopify_product_type_id

    def _create_update_shopify_listing_item(self, shopify_product_dict, existing_mk_product, existing_odoo_product, odoo_product_template, mk_instance_id, update_product_price=False):
        """
        Task: T5836 - Migrate Shopify to v19
        Migrated from Shopify REST API to GraphQL API.
        - Updated the logic to get or set the Shopify product category in the listing based on the Shopify category, instead of using the Shopify product type.
        - Additionally, the Shopify product type is now set in the listing.
        """
        mk_listing_id = self
        mk_log_id = self.env.context.get('mk_log_id', False)
        queue_line_id = self.env.context.get('queue_line_id', False)
        shopify_variant_list = shopify_product_dict.get('variants', {}).get('nodes', [])
        shopify_product_category_dict = shopify_product_dict.get('category', {})
        shopify_product_category_id = self.get_shopify_product_category(shopify_product_category_dict)
        shopify_product_type = self.get_shopify_product_type(shopify_product_dict.get('productType', ""))

        listing_updated = False
        # enumerate() is used to set variant sequence.
        for variant_sequence, variant_dict in enumerate(shopify_variant_list, start=1):
            variant_id = str(extract_numeric_id(variant_dict.get('id', "")))
            variant_sku = variant_dict.get("sku") or False
            variant_barcode = variant_dict.get("barcode") or False
            variant_price = variant_dict.get('price')
            listing_item_id = existing_mk_product.get(variant_id, False)
            odoo_product_id = existing_odoo_product.get(variant_id, False)
            if not listing_item_id:
                listing_item_id, mk_listing_id, continue_break = mk_listing_id.shopify_create_listing_item_in_odoo(odoo_product_template, mk_instance_id, shopify_product_dict, variant_dict,
                                                                                                                   existing_odoo_product, shopify_product_category_id, update_product_price,
                                                                                                                   variant_sequence, shopify_product_type)
                if continue_break == 'break':
                    break
                if continue_break == 'continue':
                    continue
            else:
                if not listing_updated:
                    listing_vals = self.prepare_marketplace_listing_vals_for_shopify(mk_instance_id, shopify_product_dict, odoo_product_id or listing_item_id.product_id,
                                                                                     shopify_product_category_id, shopify_product_type)
                    mk_listing_id.write(listing_vals)
                    listing_updated = True
                mk_listing_item_vals = self.prepare_marketplace_listing_item_vals_for_shopify(shopify_product_dict, variant_dict, mk_instance_id,
                                                                                              odoo_product_id or listing_item_id.product_id, mk_listing_id)
                listing_item_id.write(mk_listing_item_vals)
                shopify_weight_dict = shopify_variant_list[0].get('inventoryItem', {}).get('measurement', {}).get('weight', {})
                mapping_shopify_weight_name = self.mapping_shopify_weight_name(shopify_weight_dict.get('unit', ''))
                shopify_converted_weight = mk_listing_id._marketplace_convert_weight(shopify_weight_dict.get('value', ''), mapping_shopify_weight_name)
                if shopify_converted_weight and odoo_product_id and not odoo_product_id.weight:
                    odoo_product_id.weight = shopify_converted_weight
                odoo_product_vals = {}
                if not odoo_product_id.default_code:
                    odoo_product_vals.update({'default_code': variant_sku})
                if not odoo_product_id.barcode:
                    odoo_product_vals.update({'barcode': variant_barcode})
                odoo_product_vals and odoo_product_id.write(odoo_product_vals)
                self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id, operation_type='import', mk_log_line_dict={'success': [
                    {'log_message': f'IMPORT LISTING ITEM: {listing_item_id.display_name} successfully updated', 'queue_job_line_id': queue_line_id and queue_line_id.id or False}]})
            update_product_price = True if not existing_mk_product else update_product_price
            listing_item_id.create_or_update_pricelist_item(float(variant_price), update_product_price=update_product_price, skip_conversion=True)
        return mk_listing_id

    def create_update_shopify_product(self, shopify_product_dict, mk_instance_id, update_product_price=False, is_update_existing_products=True):
        """
        Task: T5836 - Migrate Shopify to v19
        Migrated from Shopify REST API to GraphQL API.
        Creates or updates a Shopify product in Odoo, handling synchronization of the product, variants, and images.
        Args:
            shopify_product_dict (dict): The Shopify product data.
            mk_instance_id: The marketplace instance object.
            update_product_price (bool): Whether to update the product price.
            is_update_existing_products (bool): Whether to update existing products.
        Returns:
            mk_listing_id: The updated or created listing.
        """
        mk_log_id = self.env.context.get('mk_log_id', False)
        queue_line_id = self.env.context.get('queue_line_id', False)
        mk_id = str(extract_numeric_id(shopify_product_dict.get('id', "")))
        shopify_variant_list = shopify_product_dict.get('variants',{}).get('nodes',[])
        mk_instance_id.connection_to_shopify()

        # After executing the main GraphQL query, there's a possibility of receiving partial data
        # For example, if a product has 10 variants but the query limit is set to 6, only 6 variants will be returned initially.
        # This logic handles such cases by performing an additional query to fetch the remaining variant data and appending it to the existing product dictionary.
        if queue_line_id:
            self.get_all_remaining_shopify_product_data(shopify_product_dict, mk_instance_id)
            shopify_variant_list = shopify_product_dict.get('variants', {}).get('nodes', [])

        # Check if listing already exists and skip if updates are disabled
        mk_listing_id = self.search([('mk_instance_id', '=', mk_instance_id.id), ('mk_id', '=', mk_id)])
        if mk_listing_id and not is_update_existing_products:
            log_message = f"IMPORT LISTING: Skipped {mk_listing_id.name} as it already exists!"
            self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id,
                                                 mk_log_line_dict={'success': [{'log_message': log_message, 'queue_job_line_id': queue_line_id and queue_line_id.id or False}]})
            return mk_listing_id

        # Validate SKUs and barcodes to avoid duplicates
        listing_item_validation_dict = {
            'name': shopify_product_dict.get('title'),
            'id': mk_id,
            'variants': [{'sku': variant.get('sku'), 'barcode': variant.get('barcode'), 'id': str(extract_numeric_id(variant.get('id','')))} for variant in shopify_variant_list]
        }
        validated, log_message = self.check_for_duplicate_sku_or_barcode_in_marketplace_product(mk_instance_id.sync_product_with, listing_item_validation_dict)
        if not validated:
            self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id,
                                                 mk_log_line_dict={'error': [{'log_message': log_message, 'queue_job_line_id': queue_line_id and queue_line_id.id or False}]})
            return False

        # Fetch existing marketplace and Odoo products
        existing_mk_product, existing_odoo_product, odoo_product_template = self.get_existing_mk_listing_and_odoo_product(shopify_variant_list, mk_instance_id)

        # Handle missing Odoo product templates
        if not odoo_product_template and mk_listing_id:
            odoo_product_template = mk_listing_id.product_tmpl_id

        # If listing exists but products are missing, update the listing
        if not mk_listing_id and existing_mk_product:
            listing_item_id = list(existing_mk_product.values())[0] if existing_mk_product.values() else None
            if listing_item_id:
                mk_listing_id = listing_item_id.mk_listing_id

        # Ensure only one Odoo product template is found
        if len(odoo_product_template) > 1:
            log_message = f"IMPORT LISTING: Found multiple Odoo Products ({', '.join([x.name for x in odoo_product_template])}) for Shopify Product: {shopify_product_dict.get('title', '')}."
            self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id,
                                                 mk_log_line_dict={'error': [{'log_message': log_message, 'queue_job_line_id': queue_line_id and queue_line_id.id or False}]})
            return False

        # Validate the product for import
        validated, log_message = self.check_validation_for_import_product(mk_instance_id.sync_product_with, listing_item_validation_dict, odoo_product_template, existing_odoo_product,
                                                                          existing_mk_product)
        if not validated:
            self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id,
                                                 mk_log_line_dict={'error': [{'log_message': log_message, 'queue_job_line_id': queue_line_id and queue_line_id.id or False}]})
            return False

        # Create or update the Shopify listing
        mk_listing_id = mk_listing_id._create_update_shopify_listing_item(shopify_product_dict, existing_mk_product, existing_odoo_product, odoo_product_template, mk_instance_id,
                                                                          update_product_price)

        # Remove extra listing items if variant count has changed
        if len(shopify_variant_list) != mk_listing_id.item_count:
            mk_id_list = [str(extract_numeric_id(variant.get('id'))) for variant in shopify_variant_list]
            mk_listing_id.remove_extra_listing_item(mk_id_list)

        # Synchronize images if applicable
        if mk_instance_id.is_sync_images and is_update_existing_products and mk_listing_id:
            mk_listing_id.sync_product_image_from_shopify(mk_instance_id, shopify_product_dict)

        return mk_listing_id
    def _fetch_shopify_paginated_nodes(self, mk_instance_id, product_id, page_info, initial_nodes_list, total_count, graphql_query, result_key):
        """
        Task: T5836 - Migrate Shopify to v19
        Added - Helper function to fetch and append paginated nodes from a Shopify GraphQL endpoint.
        Args:
            mk_instance_id: The instance used to execute the GraphQL query.
            product_id (str): The ID of the Shopify product. e.g. 'gid://shopify/Product/7638833201205'
            page_info (dict): The pageInfo dictionary from the initial GraphQL response.
            initial_nodes_list (list): The list of nodes(actual data of resource) from the initial response.
            total_count (int): The total number of resource(e.g. variants, media).
            graphql_query (str): The GraphQL query string to execute.
            result_key (str): The key in the GraphQL response for which we want get its remaining data.(e.g., 'variants', 'media').
        Returns:
            list: A list containing all nodes (initial + fetched).
        """
        if not page_info.get('hasNextPage', False):
            return initial_nodes_list

        limit = total_count - len(initial_nodes_list)
        if limit <= 0:
            return initial_nodes_list

        variables = {
            "productId": product_id,
            "cursor": page_info.get('endCursor', ""),
            "first": limit
        }

        try:
            res = mk_instance_id.execute_graphql_query(graphql_query, variables)
            product_data = res.get('data', {}).get('product', {}) if isinstance(res, dict) else {}
            if product_data:
                remaining_nodes_list = product_data.get(result_key, {}).get('nodes', [])
                return initial_nodes_list + remaining_nodes_list
        except Exception as e:
            _logger.error(f"An error occurred while fetching paginated {result_key}: {e}")

        return initial_nodes_list

    def shopify_fetch_and_update_resource(self, shopify_product_dict, mk_instance_id, product_id, resource_key, count_key, graphql_query):
        """
        Task: T5836 - Migrate Shopify to v19
        Added - A common function to fetch any paginated resource and update the main dictionary.
        Args:
            shopify_product_dict (dict):Dictionary that holds shopify product details.
            product_id (str): Shopify product id. e.g.'gid://shopify/Product/7638833201205'
            mk_instance_id (recordset): Recordset of mk.instance.
            resource_key (str): String that represent resource key. e.g. 'variants'
            count_key (str): String that represent the count key. e.g. 'variant'
            graphql_query (str): String that represents the GraphQL query.
        """
        # Get response data of specific key e.g. variant, media from product dictionary
        resource_data = shopify_product_dict.get(resource_key, {})
        if not resource_data:
            return

        initial_nodes = resource_data.get('nodes', [])
        page_info = resource_data.get('pageInfo', {})
        total_count = shopify_product_dict.get(count_key, {}).get('count', 0)

        # Call the generic worker to get all nodes
        all_nodes = self._fetch_shopify_paginated_nodes(
            mk_instance_id,
            product_id,
            page_info,
            initial_nodes,
            total_count,
            graphql_query,
            resource_key
        )

        # Update the dictionary if new nodes were fetched
        if len(all_nodes) > len(initial_nodes):
            shopify_product_dict[resource_key]['nodes'] = all_nodes

    def get_all_remaining_shopify_product_data(self, shopify_product_dict, mk_instance_id):
        """
        Task: T5836 - Migrate Shopify to v19
        Added - It loops through a predefine list which contain count key,query and key of which want to get remaining data e.g.variants, media. calling a single common function.
        Args:
            shopify_product_dict (dictionary): The product dictionary from Shopify.
            mk_instance_id (recordset): Recordset of mk.instance model.
        Returns:
            dict: The updated shopify_product_dict with all nodes fetched.
        """
        product_id = shopify_product_dict.get('id', "")
        if not product_id:
            return shopify_product_dict

        # Loop through the resource configurations and fetch data for each one
        for resource_key, count_key, graphql_query in PAGINATED_RESOURCES:
            self.shopify_fetch_and_update_resource(
                shopify_product_dict,
                mk_instance_id,
                product_id,
                resource_key,
                count_key,
                graphql_query
            )

        return shopify_product_dict

    def show_shopify_sales_channel_action_required_warning(self, mk_instance_id):
        """
        Task: T5986 - Populate New Sales Channel Field for Existing Entries
        Args:
            mk_instance_id: Recordset of mk.instance.
        Raises:
            RedirectWarning: Raise a validation error when, after migration, the user first tries to update listings without assigning sales channels to all listings.
        """
        mk_instance_form_view_id = self.env.ref('valutoria_online_sales_integrations.marketplace_instance_form_view').id
        action_data = {
            'view_mode': 'form',
            'name': _('Project Task'),
            'res_model': 'mk.instance',
            'type': 'ir.actions.act_window',
            'domain': [('id', '=', mk_instance_id.id)],
            'views': [[mk_instance_form_view_id, 'form']],
            'res_id': mk_instance_id.id
        }
        error_msg = _(
            f'You cannot perform listing operations on the instance {mk_instance_id.name} right now. Since you are migrating from an older version to a newer one, please click the ‘Apply Sales Channels To Existing Listings’ button and keep pressing it until the button disappears. This ensures that sales channels are applied to all existing listings.\n')
        raise RedirectWarning(error_msg, action_data, "Open Instance")

    def shopify_import_listings(self, mk_instance_id, from_listing_date, to_listing_date, mk_listing_id=False, update_product_price=False, update_existing_product=False, import_draft_products=False):
        """
        Task: T5836 - Migrate Shopify to v19
        Task: T5986 - Populate New Sales Channel Field for Existing Entries
        Migrated from Shopify REST API to GraphQL API.
        Imports Shopify listings into Odoo, handling product creation or updates based on marketplace data.
        Migrated from Shopify REST API to GraphQL API.
        Raise a validation error when, after migration, the user first tries to update listings without assigning sales channels to all listings.
        Args:
            mk_instance_id: The marketplace instance object.
            from_listing_date (datetime): The start date for importing listings.
            to_listing_date (datetime): The end date for importing listings.
            mk_listing_id (str, optional): If provided, only this listing will be imported.
            update_product_price (bool): Whether to update product prices.
            update_existing_product (bool): Whether to update existing products.
            import_draft_products (bool): Whether to import draft products.
        Returns:
            dict: The action to open the listing or log view.
        """
        if mk_instance_id.need_sync_shopify_sales_channels:
            self.show_shopify_sales_channel_action_required_warning(mk_instance_id)

        res_id_list, product_list, action = [], [], False
        mk_instance_id.connection_to_shopify()
        mk_log_id = self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, operation_type='import')

        # Handle specific listings if provided
        if mk_listing_id:
            product_list = self._fetch_single_listings(mk_instance_id, mk_listing_id, mk_log_id)
            return self._process_imported_products(mk_instance_id, product_list, mk_log_id, update_product_price, update_existing_product)

        # Fetch listings in bulk for date range
        shopify_product_list = self.fetch_all_shopify_products(from_listing_date, to_listing_date, mk_instance_id, import_date_based_on=self.env.context.get('import_date_based_on', 'updated_at_min'), import_draft_products=import_draft_products)
        if shopify_product_list:
            self._queue_import_jobs(mk_instance_id, shopify_product_list, update_product_price, update_existing_product, res_id_list)

        mk_instance_id.last_listing_import_date = fields.Datetime.now()
        #TODO unlink not works
        if not mk_log_id.log_line_ids and mk_log_id:
            mk_log_id.unlink()
        if res_id_list:
            action = mk_instance_id.action_open_model_view(res_id_list, 'mk.queue.job', 'Shopify Listing Queue')
        return action

    def _fetch_single_listings(self, mk_instance_id, mk_listing_id, mk_log_id):
        """
        Task: T5836 - Migrate Shopify to v19
        Migrated from Shopify REST API to GraphQL API.
        Fetches and processes a single listing from Shopify.
        """
        product_list = []

        for product in ''.join(mk_listing_id.split()).split(','):
            try:
                variables = {"productId": f"gid://shopify/Product/{product}"}
                res = mk_instance_id.execute_graphql_query(GET_SPECIFIC_PRODUCT_DATA, variables)
                product_vals = res.get('data', {}).get('product', {}) if isinstance(res, dict) else {}
                if product_vals:
                    product_list.append(product_vals)
                if not product_vals:
                    mk_listing = self.search([('mk_id', '=', product), ('mk_instance_id', '=', mk_instance_id.id)])
                    if mk_listing:
                        log_message = f"IMPORT LISTING: Listing {mk_listing.display_name} deleted from Odoo as it is not exist in Shopify!"
                        mk_listing.unlink()
                        self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id, mk_log_line_dict={'success': [{'log_message': log_message}]})
            except Exception as e:
                log_message = f"IMPORT LISTING: Error while importing listing. ERROR: {e}"
                self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id, mk_log_line_dict={'error': [{'log_message': log_message}]})

        return product_list

    def _process_imported_products(self, mk_instance_id, product_list, mk_log_id, update_product_price, update_existing_product):
        """
        Task: T5836 - Migrate Shopify to v19
        Migrated from Shopify REST API to GraphQL API.
        Processes imported products, updating or creating Shopify listings.
        """
        res_id_list = []
        mk_log_line_dict = self.env.context.get('mk_log_line_dict', {'error': [], 'success': []})

        for shopify_product_dict in product_list:
            mk_listing_id = self.with_context(mk_log_line_dict=mk_log_line_dict, mk_log_id=mk_log_id).create_update_shopify_product(
                shopify_product_dict, mk_instance_id, update_product_price=update_product_price, is_update_existing_products=update_existing_product)
            mk_listing_id and res_id_list.append(mk_listing_id.id)
            if mk_listing_id and mk_instance_id.is_sync_images:
                mk_listing_id.sync_product_image_from_shopify(mk_instance_id, shopify_product_dict)

        if not mk_log_id.log_line_ids and not self.env.context.get('log_id', False):
            mk_log_id.unlink()
        if res_id_list:
            return mk_instance_id.action_open_model_view(res_id_list, 'mk.listing', 'Shopify Listing')
        if mk_log_id.exists():
            return mk_instance_id.action_open_model_view(mk_log_id.ids, 'mk.log', 'Log')
        return product_list

    def _queue_import_jobs(self, mk_instance_id, shopify_product_list, update_product_price, update_existing_product, res_id_list):
        """
        Task: T5836 - Migrate Shopify to v19
        Migrated from Shopify REST API to GraphQL API.
        Queues Shopify product imports as background jobs.
        """
        batch_size = mk_instance_id.queue_batch_limit or 100
        for shopify_products in tools.split_every(batch_size, shopify_product_list):
            queue_id = mk_instance_id.with_context(update_product_price=update_product_price, update_existing_product=update_existing_product).action_create_queue(type='product')
            for shopify_product_dict in shopify_products:
                line_vals = {
                    'mk_id': str(extract_numeric_id(shopify_product_dict.get('id', ''))) or '',
                    'state': 'draft',
                    'name': shopify_product_dict.get('title', '').strip(),
                    'data_to_process': pprint.pformat(shopify_product_dict),
                    'mk_instance_id': mk_instance_id.id,
                }
                queue_id.action_create_queue_lines(line_vals)
            res_id_list.append(queue_id.id)

    def prepare_location_wise_inventory_level(self, shopify_inventory_levels):
        location_wise_inventory_dict = {}
        for inventory_level in shopify_inventory_levels:
            inventory_level = inventory_level.to_dict()
            location_mk_id = inventory_level.get('location_id')
            if location_mk_id in location_wise_inventory_dict:
                location_wise_inventory_dict[location_mk_id].append(inventory_level)
            else:
                location_wise_inventory_dict.update({location_mk_id: [inventory_level]})
        return location_wise_inventory_dict

    def create_process_inventory_adjustment(self, inventory_level_list, mk_instance_id, shopify_location_id, mk_log_id):
        product_variant_ids, inventory_line_list, quant_obj = self.env['product.product'], [], self.env['stock.quant']
        for inventory_level in inventory_level_list:
            inventory_item_id = inventory_level.get('inventory_item_id')
            qty = inventory_level.get('available', 0) or 0
            shopify_product = self.env['mk.listing.item'].search(
                [('product_id.is_storable', '=', True), ('product_id.tracking', '=', 'none'), ('is_listed', '=', True), ('inventory_item_id', '=', inventory_item_id), ('mk_instance_id', '=', mk_instance_id.id)], limit=1)
            if shopify_product:
                odoo_product_id = shopify_product.product_id
                if not any([line[2].get('product_id') == odoo_product_id.id for line in inventory_line_list]):
                    product_variant_ids += odoo_product_id
                    quant_obj.create_or_update_inventory_quant(shopify_location_id.location_id.id, odoo_product_id, qty, name="Inventory ({} on {})".format(mk_instance_id.name, datetime.now().strftime(DF)), auto_validate=mk_instance_id.is_validate_adjustment)
                    log_message = "IMPORT STOCK: Product {} updated to {} quantity with {} location.".format(odoo_product_id.display_name, qty, shopify_location_id.location_id.display_name)
                    self.env['mk.log'].create_update_log(mk_log_id=mk_log_id, mk_log_line_dict={'success': [{'log_message': log_message}]})
        return inventory_line_list, product_variant_ids

    def fetch_all_shopify_inventory_level(self, mk_instance_id, shopify_loc_mk_ids):
        try:
            shopify_inventory_level_list, page_info = [], False
            while 1:
                if mk_instance_id.last_stock_import_date:
                    if page_info:
                        page_wise_inventory_list = shopify.InventoryLevel().find(page_info=page_info, limit=250)
                    else:
                        page_wise_inventory_list = shopify.InventoryLevel().find(updated_at_min=mk_instance_id.last_stock_import_date, location_ids=','.join(shopify_loc_mk_ids), limit=250)
                else:
                    if page_info:
                        page_wise_inventory_list = shopify.InventoryLevel().find(page_info=page_info, limit=250)
                    else:
                        page_wise_inventory_list = shopify.InventoryLevel().find(location_ids=','.join(shopify_loc_mk_ids), limit=250)
                page_url = page_wise_inventory_list.next_page_url
                parsed = urlparse.parse_qs(page_url)
                page_info = parsed.get('page_info', False) and parsed.get('page_info', False)[0] or False
                shopify_inventory_level_list += page_wise_inventory_list
                if not page_info:
                    break
            return shopify_inventory_level_list
        except Exception as e:
            raise MarketplaceException(e)

    def shopify_import_stock(self, mk_instance_id):
        mk_log_id = self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, operation_type='import')
        product_template_ids = self.search([('mk_instance_id', '=', mk_instance_id.id), ('is_listed', '=', True)])
        if product_template_ids:
            mk_instance_id.connection_to_shopify()
            location_ids = self.env['shopify.location.ts'].search([('mk_instance_id', '=', mk_instance_id.id), ('is_import_export_stock', '=', True)])
            if not location_ids:
                log_message = "IMPORT STOCK: Please enable at list one Shopify Location for import/export inventory from menu (Marketplaces > Shopify > Configuration > Locations)."
                self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id, mk_log_line_dict={'error': [{'log_message': log_message}]})
                return False

            for location_id in location_ids:
                warehouse_id = location_id.order_warehouse_id or False
                odoo_location_id = location_id.location_id or False
                if not warehouse_id or not odoo_location_id:
                    log_message = "IMPORT STOCK: Warehouse / Location is not set for Shopify Location {}. Please set from Marketplace > Shopify > Locations".format(
                        location_id.name)
                    self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id, mk_log_line_dict={'error': [{'log_message': log_message}]})
                    return False

            shopify_loc_mk_ids = location_ids.mapped('shopify_location_id')
            shopify_inventory_levels = self.fetch_all_shopify_inventory_level(mk_instance_id, shopify_loc_mk_ids)
            location_wise_inventory_dict = self.prepare_location_wise_inventory_level(shopify_inventory_levels)

            for location_mk_id, inventory_level_list in location_wise_inventory_dict.items():
                try:
                    shopify_location_id = self.env['shopify.location.ts'].search([('shopify_location_id', '=', location_mk_id), ('mk_instance_id', '=', mk_instance_id.id)])
                    self.create_process_inventory_adjustment(inventory_level_list, mk_instance_id, shopify_location_id, mk_log_id)
                except Exception as e:
                    log_message = "IMPORT STOCK: Error while Import Stock. ERROR: {}".format(e)
                    self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id, mk_log_line_dict={'error': [{'log_message': log_message}]})
                    return False
            if not mk_log_id.log_line_ids and not self.env.context.get('log_id', False):
                mk_log_id.unlink()
            mk_instance_id.last_stock_import_date = fields.Datetime.now()
        return True

    def prepare_update_shopify_variant_input(self, variants, operation_wizard):
        """
        Task: T5836 - Migrate Shopify to v19
        While update/export shopify product, this method will prepare the variant input for query.
        Args:
            variants (list): List that holds dictionary of each variant input.
            operation_wizard (recordset): Recordset of mk.operation.
        Returns:
            variants (list): List of dictionary which holds variant input.
        """
        is_set_price = operation_wizard.is_set_price
        is_update_product = operation_wizard.is_update_product
        is_set_quantity = operation_wizard.is_set_quantity

        location_ids = self.env['shopify.location.ts'].search([('mk_instance_id', '=', self.mk_instance_id.id), ('is_import_export_stock', '=', True)])
        if not location_ids:
            raise MarketplaceException(
                _("Error while trying to export Inventory, ERROR: Please enable at list one Shopify Location for import/export inventory from menu (Marketplaces > Shopify > Configuration > Locations)."))

        for listing_item_id in self.listing_item_ids.sorted(key='sequence'):
            variant_vals = {}
            if is_set_price or is_update_product or is_set_quantity:
                option_values = []
                # For non variant product
                if not self.product_tmpl_id.attribute_line_ids:
                    option_values.append({'optionName': "Title", 'name': "Default Title"})
                else:
                    for atts in listing_item_id.product_id.product_template_attribute_value_ids:
                        option_values.append({
                            "optionName": atts.attribute_id.name,
                            "name": atts.name,
                        })
                if option_values:
                    variant_vals["optionValues"] = option_values

            if is_update_product or is_set_quantity:
                if listing_item_id.mk_id:
                    variant_vals.update({'id': f"gid://shopify/ProductVariant/{listing_item_id.mk_id}"})
                variant_vals.update({
                    'taxable': listing_item_id.is_taxable or False,
                    'inventoryItem': {
                        #  GraphQL doesn't provide inventory_management, we manage it by tracking field
                        'tracked': True if listing_item_id.inventory_management == 'shopify' else False,
                        'measurement': {'weight': {
                            'unit': self.mapping_shopify_weight_name(listing_item_id.weight_unit, True),
                            'value': self._marketplace_convert_weight(listing_item_id.product_id.weight, listing_item_id.weight_unit, reverse=True) or 0.0,
                        }
                        }
                    }
                })
                if listing_item_id.default_code:
                    variant_vals.update({'sku': listing_item_id.default_code})
                if listing_item_id.barcode or listing_item_id.product_id.barcode:
                    variant_vals.update({'barcode': listing_item_id.barcode or listing_item_id.product_id.barcode})
                if listing_item_id.continue_selling == 'CONTINUE':
                    variant_vals.update({'inventoryPolicy': 'CONTINUE'})
                else:
                    variant_vals.update({'inventoryPolicy': 'DENY'})

            if is_set_price:
                if self.mk_instance_id.is_export_product_sale_price:
                    listing_item_id.create_or_update_pricelist_item(listing_item_id.product_id.lst_price, update_product_price=True, reversal_convert=True)
                variant_price = self.mk_instance_id.pricelist_id.with_context(uom=listing_item_id.product_id.uom_id.id)._get_product_price(listing_item_id.product_id, 1.0)
                variant_vals.update({'price': variant_price})
                if listing_item_id.mk_id:
                    variant_vals.update({'id': f"gid://shopify/ProductVariant/{listing_item_id.mk_id}"})

            if variant_vals:
                variants.append(variant_vals)
        return variants

    def filter_unused_shopify_option_input_values(self,productOptions, variants):
        """
        Task: T5836 - Migrate Shopify to v19
        Added - This method Filter productOptions values containing only the values that are actually used in the variants.
        Args:
            productOptions (list): A list of product options(attribute) input.
            variants (list):  A list of variants input.
        Returns:
            product_set_input (dict):  Filtered productOptions values containing only the values that are actually used in the variants.
            Any unused values (and entire unused options) will be removed.
        """
        # Collect all used option values grouped by optionName from variant.
        used_values = {}
        for v in variants:
            for opt in v.get("optionValues", []):
                used_values.setdefault(opt["optionName"], set()).add(opt["name"])

        filtered_options_input = []
        for opt in productOptions:
            name = opt["name"]
            if name in used_values:
                valid_vals = [val for val in opt["values"] if val["name"] in used_values[name]]
                if valid_vals:  # keep option only used in variant.
                    filtered_options_input.append({"name": name, "values": valid_vals})
        return filtered_options_input

    def prepare_update_shopify_options_input(self, product_set_input):
        """
        Task: T5836 - Migrate Shopify to v19
        While update/export shopify product, this method will prepare the attribute(option) input for 'UPDATE_PRODUCT_DATA' mutation.
        Args:
            product_set_input (dict): Dictionary that holds 'UPDATE_PRODUCT_DATA' input.
        Returns:
            product_set_input (dict): Updated `product_set_input` dictionary with the product options (attributes).
        """
        attribute_list = []
        # varint input
        variants = product_set_input.get('variants')

        # attribute_position = 1
        attribute_line_ids = self.product_tmpl_id.attribute_line_ids
        # Non variant product
        if not attribute_line_ids:
            attribute_list = [{'name': "Title", 'values': [{'name': "Default Title"}]}]
            product_set_input.update({'productOptions': attribute_list})
            return product_set_input

        for attribute_line_id in attribute_line_ids:
            attribute_id = attribute_line_id.attribute_id
            attribute_name_list = []
            for val in attribute_line_id.value_ids.mapped('name'):
                attribute_name_list.append({'name': val})
            attribute_list.append({'name': attribute_id.name, 'values': attribute_name_list})

        if attribute_list and variants:
            filtered_attribute_list = self.filter_unused_shopify_option_input_values(attribute_list,variants)
            product_set_input.update({'productOptions': filtered_attribute_list})
        return product_set_input

    def update_odoo_shopify_product(self, new_shopify_product):
        """
        Task: T5836 - Migrate Shopify to v19
        Migrated from Shopify REST API to GraphQL API.
        """
        self.ensure_one()

        updated_at = convert_shopify_datetime_to_utc(new_shopify_product.get('updatedAt', ""))
        created_at = convert_shopify_datetime_to_utc(new_shopify_product.get('createdAt', ""))

        variants = new_shopify_product.get('variants', {}).get('nodes', [])
        listing_vals = {
            'listing_update_date': updated_at,
            'listing_create_date': created_at,
            'mk_id': str(extract_numeric_id(new_shopify_product.get('id', ""))),
            'is_listed': True,
            'number_of_variants_in_mk': len(variants),
        }
        self.write(listing_vals)

        for shopify_variant_dict in variants:
            variant_id = str(extract_numeric_id(shopify_variant_dict.get("id", "")))
            odoo_product_variant_id, shopify_variant_id = self.get_odoo_product_variant_and_listing_item(self.mk_instance_id, variant_id,
                                                                                                         shopify_variant_dict.get('barcode'), shopify_variant_dict.get('sku'))
            if shopify_variant_id:
                shopify_variant_id.write({'mk_id': variant_id,
                                          'inventory_item_id': str(extract_numeric_id(shopify_variant_dict.get('inventoryItem', {}).get('id', ''))),
                                          'is_listed': True,
                                          'item_update_date': convert_shopify_datetime_to_utc(shopify_variant_dict.get("updatedAt")),
                                          'item_create_date': convert_shopify_datetime_to_utc(shopify_variant_dict.get("createdAt"))})

        return True

    def update_listing_item_qty_in_shopify(self,mk_log_id,mk_log_line_dict):
        """
        Task: T5836 - Migrate Shopify to v19
        Added - During Export/Update product in shopify this method will set the qty(Inventory) at specific location in shopify for specific product.
        Args:
            mk_log_id (recordSet): RecordSet of mk.log.
            mk_log_line_dict (dict): Dictionary that holds log line data.
        """
        self.ensure_one()
        mk_instance_id = self.mk_instance_id

        location_ids = self.env['shopify.location.ts'].search([('mk_instance_id', '=', mk_instance_id.id), ('is_import_export_stock', '=', True)])
        if not location_ids:
            raise MarketplaceException(
                _("Error while trying to export Inventory, ERROR: Please enable at list one Shopify Location for import/export inventory from menu (Marketplaces > Shopify > Configuration > Locations)."))

        for location in location_ids:
            if not location.location_id:
                raise MarketplaceException(_(f"Please set Warehouse and Location in the Shopify Location {location.name}. Marketplaces > Shopify > Configuration > Locations "))

        filtered_listing_item_ids = self.listing_item_ids.filtered(lambda x: x.inventory_management == 'shopify')
        formated_listing_items = self.prepare_bulk_inventory_update_vals(mk_instance_id, filtered_listing_item_ids, location_ids)
        self.with_context(manual_operation=True).run_bulk_shopify_inventory_update_perfect(mk_instance_id, formated_listing_items, mk_log_id, mk_log_line_dict)

    def _fetch_shopify_product_media(self):
        """
        Task: T5836 - Migrate Shopify to v19
        Fetch current product media from Shopify.
         Returns:
            Response (list): List of shopify media.
        """
        variables = {"productId": f"gid://shopify/Product/{self.mk_id}"}
        product_media_res = self.mk_instance_id.execute_graphql_query(GET_PRODUCT_MEDIA, variables)
        return product_media_res.get('data', {}).get('product', {}).get('media', {}).get('nodes', []) if product_media_res and product_media_res.get('data',{}).get('product', {}) and product_media_res.get('data', {}).get('product', {}).get('media', {}) else []

    def _prepare_variable_update_listing_images_in_shopify(self, shopify_product_media):
        """
        Task: T5836 - Migrate Shopify to v19
        Prepares the input for updating/exporting product-level images (listing images) in Shopify.
        Args:
            shopify_product_media (list): List of current product media from Shopify's GraphQL response.
        Returns:
            list: A list of dictionaries representing the formatted image input for the Shopify 'UPDATE_PRODUCT_DATA' mutation.
        """
        all_input_update_or_add_media = []  # file input accept either id or url.

        # Keep non-image media as-it-is (video, external_video, 3d)
        for media in shopify_product_media:
            media_type = media.get("mediaContentType")
            if media_type in ("VIDEO", "EXTERNAL_VIDEO", "MODEL_3D"):
                all_input_update_or_add_media.append({
                    "id": media.get("id")
                })

        # Get media_id only for images from shopify response
        shopify_media_ids = {str(extract_numeric_id(m['id'])) for m in shopify_product_media if m.get('mediaContentType', '') == 'IMAGE'}
        for pos, img in enumerate(self.image_ids):
            # Set the media_id for existing images.
            if not img.media_id and shopify_media_ids:
                self.with_context(scope='export')._set_missing_shopify_media_ids(shopify_product_media)

            #  Skip if this image is linked to variant(s) and image is newly created → handle in variant mutation
            #  existing variant image removed from product level images(listing images) then it also remove from variant, so exclude only newly created variant images
            #  because it also added through the variant mutation(to remove redundancy exclude newly added variant image)
            if not img.media_id and img in self.listing_item_ids.mapped("image_ids"):
                continue

            # All images removed from shopify, but all new added from odoo
            if not shopify_product_media and img.image:
                all_input_update_or_add_media.append({
                    "alt": img.shopify_alt_text or "",
                    "originalSource": img.url,
                    "contentType": "IMAGE"
                })
            else:
                # Update image variable
                if img.media_id in shopify_media_ids:
                    all_input_update_or_add_media.append({
                        'id': f"gid://shopify/MediaImage/{img.media_id}",
                        "alt": img.shopify_alt_text or "",
                        "contentType": "IMAGE"
                    })

                # Create new image variable
                elif not img.media_id and img.image:
                    all_input_update_or_add_media.append({
                        "alt": img.shopify_alt_text or "",
                        "originalSource": img.url,
                        "contentType": "IMAGE"
                    })
        return all_input_update_or_add_media

    def _prepare_variable_update_listing_item_images_in_shopify(self, shopify_variant_res):
        """
        Task: T5836 - Migrate Shopify to v19
        Prepares the input for updating/exporting variant-level images (listing item images) in Shopify.
        Args:
            shopify_variant_res (list): Shopify GraphQL response containing variants response with their media.
        Returns:
            - list: Variant image update/create inputs (for linking variants to images).
            - list: New media inputs (for creating new media objects in Shopify).
        """
        # Create a mapping from shopify variant media response: {variant_id: [image media id]}
        shopify_variant_media_map = {str(extract_numeric_id(variant.get('id'))): [str(extract_numeric_id(m.get('id'))) for m in variant.get('media', {}).get('nodes', []) if m.get('mediaContentType', '') == 'IMAGE'] for variant in shopify_variant_res}

        variant_media_inputs = []
        variant_input = []

        for variant in self.listing_item_ids:
            shopify_variant_id = variant.mk_id
            media_ids_for_variant = shopify_variant_media_map.get(shopify_variant_id, [])
            for img in variant.image_ids:
                # update listing item image
                if img.media_id and str(img.media_id) in media_ids_for_variant:
                    variant_input.append({
                        "id": f"gid://shopify/ProductVariant/{shopify_variant_id}",
                        "mediaId": f"gid://shopify/MediaImage/{img.media_id}"
                    })
                # create new listing item image
                elif not img.media_id:
                    variant_input.append({
                        "id": f"gid://shopify/ProductVariant/{shopify_variant_id}",
                        "mediaSrc": img.url,
                    })
                    variant_media_inputs.append({
                        "originalSource": img.url,
                        "alt": img.shopify_alt_text or "",
                        "mediaContentType": "IMAGE"
                    })
        return variant_input, variant_media_inputs

    def _update_listing_item_images_in_shopify(self, variant_input, variant_media_inputs):
        """
        Task: T5836 - Migrate Shopify to v19
        Executes the Shopify mutation to update variant-level images (listing item images) in shopify.
        Args:
            variant_input (list): Variant-level image inputs for update/create (links variant to image).
            variant_media_inputs (list): New media inputs to create Shopify media objects.
        Returns:
            dict | bool: Shopify GraphQL API response if successful, otherwise False when errors occur.
        """
        variables = {
            "productId": f"gid://shopify/Product/{self.mk_id}",
            "variants": variant_input,
            "media": variant_media_inputs
        }

        res = self.mk_instance_id.execute_graphql_query(ADD_UPDATE_VARIANT_MEDIA, variables)
        user_errors = res.get('data', {}).get('productVariantsBulkUpdate', {}).get('userErrors', [])
        for err in user_errors:
            message = err.get("message")
            log_message = f"❌ Listing Item Image update failed for Product ({self.mk_id}) for Shopify Instance '{self.mk_instance_id.name}': {message}"
            _logger.error(log_message)
            return False

        return res

    def update_shopify_product_variant_image_ts(self, updated_shopify_product_res):
        """
        Task: T5836 - Migrate Shopify to v19
        Added this method to export/update variant images in shopify.
        Args:
            updated_shopify_product_res (dict): Dictionary containing the updated product detail.
        """
        # updated_shopify_product_res response return only media_id if updated (it doesn't include the updated media)
        if updated_shopify_product_res:
            shopify_variant_res = updated_shopify_product_res.get('variants', {}).get('nodes', [])

            # prepare a variable to update listing item images
            variant_input, variant_media_inputs = self._prepare_variable_update_listing_item_images_in_shopify(shopify_variant_res)

            # if variant having image
            if variant_input or variant_media_inputs:
                # call api that update the listing item images
                self._update_listing_item_images_in_shopify(variant_input, variant_media_inputs)

    def _set_shopify_media_ids_for_new_images(self, shopify_product_media_after_update):
        """
        Task: T5836 - Migrate Shopify to v19
        Set media_id for newly created images in (listing + listing items).
        Uses the Shopify product media response which includes product and variant images to find
        matching images by comparing hashes.
        Args:
            shopify_product_media_after_update (list): Shopify GraphQL response containing product media (including variant images).
        Returns:
            bool: True if processing is successful, False if an error occurs.
        """
        try:
            mk_listing_image = self.env['mk.listing.image']
            # Need to add listing item bcz in already imported listing newly image does not have listing id.
            new_images = mk_listing_image.search([
                ('media_id', '=', False),
                '|',
                ('mk_listing_id', '=', self.id),
                ('mk_listing_item_ids', 'in', self.listing_item_ids.ids)
            ])
            if not new_images:
                return True
            # Build hash -> media_id map from Shopify response
            shopify_hash_map = {}  # e.g. [{image_hash('efgsh'):media_id(76854)}
            for media in shopify_product_media_after_update:
                media_id = str(extract_numeric_id(media.get("id", "")))
                image_url = media.get("image", {}).get("url") if media.get('image') != None else False
                if not (media_id and image_url):
                    continue
                resp = requests.get(image_url, stream=True, verify=True, timeout=10)
                if resp.status_code == 200:
                    img = Image.open(io.BytesIO(resp.content))
                    shopify_hash_map[str(imagehash.phash(img))] = media_id

            # Match Odoo new images with Shopify images
            for img_rec in new_images:
                if not img_rec.image:
                    continue
                local_img = Image.open(io.BytesIO(base64.b64decode(img_rec.image)))
                local_hash = str(imagehash.phash(local_img))
                shopify_media_id = shopify_hash_map.get(local_hash)
                if shopify_media_id:
                    img_rec.write({"media_id": shopify_media_id})

            return True

        except Exception as e:
            _logger.error("Error while setting Shopify media IDs for new images: %s", str(e))
            return False

    def prepare_update_vals_for_shopify_template_input(self, product_set_input):
        """
        Task: T5836 - Migrate Shopify to v19
        Prepares the product template input values for the Shopify `UPDATE_PRODUCT_DATA` mutation.
        That Updates/Export the basic product details such as title, description, tags, type, category, and vendor.
        Args:
            product_set_input (dict): Dictionary that holds 'UPDATE_PRODUCT_DATA' input.
        Returns:
            dict: Updated `product_set_input` dictionary with product level input values.
        """
        product_set_input.update({
            'descriptionHtml': self.description or '',
            'title': self.name,
            'tags': [tag.name or '' for tag in self.tag_ids],
            'productType': self.shopify_product_type_id.name or '',
            'category': f"gid://shopify/TaxonomyCategory/{self.shopify_product_category_id.shopify_category_id}" if self.shopify_product_category_id.shopify_category_id else None,
        })
        if self.product_tmpl_id.seller_ids:
            product_set_input.update({'vendor': self.product_tmpl_id.seller_ids[0].display_name})
        return product_set_input

    def _sync_shopify_product_publication(self, operation_wizard, mk_instance_id, mk_log_line_dict):
        """
        Task: T5836 - Migrate Shopify to v19
        Added - During product export or update to Shopify, this method manages on specific sales channels and updates listing fields (listing_update_date, shopify_sales_channel_ids) accordingly.
        Args:
            operation_wizard (recordset): Recordset of mk.operation.
            mk_instance_id (recordset): Recordset of mk.instance.
            mk_log_line_dict (dict): Dictionary that holds log line data.
        """
        publication_ids = operation_wizard.shopify_sales_channel_ids.mapped('sales_channel_id')
        # Prepare variables for query
        input_list = [{"publicationId": f"gid://shopify/Publication/{sales_channel_id}"} for sales_channel_id in publication_ids]
        variables = {"productId": f"gid://shopify/Product/{self.mk_id}", "input": input_list}

        # publish/unpublish product
        is_publishing = operation_wizard.is_publish_or_unpublish
        query = PUBLISH_PRODUCT if is_publishing else UNPUBLISH_PRODUCT
        log_message_word = "publish" if is_publishing else "unpublish"

        res = mk_instance_id.execute_graphql_query(query, variables=variables)
        # Identify mutation name to get its error
        update_sales_channel_response_key = 'publishablePublish' if is_publishing else 'publishableUnpublish'
        user_errors = res.get("data", {}).get(update_sales_channel_response_key, {}).get("userErrors", [])

        if user_errors:
            for err in user_errors:
                message = err.get("message")
                log_message = f"Failed to {log_message_word} Product({self.mk_id}): {message}"
                mk_log_line_dict['error'].append({'log_message': f'EXPORT/UPDATE LISTING: {log_message}'})

        if not user_errors:
            variables = {"productId": f"gid://shopify/Product/{self.mk_id}"}
            res = mk_instance_id.execute_graphql_query(GET_SPECIFIC_PRODUCT_DATA, variables)
            shopify_product = res.get('data', {}).get('product', {}) if isinstance(res, dict) else {}

            updated_at = convert_shopify_datetime_to_utc(shopify_product.get('updatedAt', ""))
            shopify_sales_channel_ids,shopify_sales_channel_ids_list = self.get_shopify_sales_channels(shopify_product.get('resourcePublications', {}))
            listing_vals = {
                'listing_update_date': updated_at,
            }
            shopify_sales_channel_ids and listing_vals.update(shopify_sales_channel_ids)
            is_published = self.shopify_check_is_listing_published(shopify_sales_channel_ids_list)
            listing_vals.update({'is_published': is_published})
            self.write(listing_vals)
            mk_log_line_dict['success'].append({'log_message': f'EXPORT/UPDATE LISTING: Product {self.name}({self.mk_id}) has been {log_message_word}ed successfully'})

    def shopify_export_product_limit(self):
        """
        Checking for maximum product export limit to prevent user's process.

        :return: True if selected product isn't more than limit.
        :rtype: bool
        :raise MarketplaceException:
                * if selected products are more than given limit.
        """
        max_limit = 80
        if self and len(self) > max_limit:
            raise MarketplaceException(_("System will not permits to send out more then 80 items all at once. Please select just 80 items for export."))
        return True

    def shopify_execute_export_or_update_listing_to_mk(self, mk_instance_id, variables, mk_log_line_dict):
        """
        Task: T5836 - Migrate Shopify to v19
        Added - Executes the Shopify `UPDATE_PRODUCT_DATA` mutation to either export a new product or update an existing product on Shopify.
        Handles error cases returned by Shopify and logs them accordingly in Odoo.
        Args:
            mk_instance_id (recordset): Recordset of mk.instance.
            variables (dict): Variables to pass to the GraphQL mutation.
            mk_log_line_dict (dict): Dictionary that holds log line data.
        Returns:
            tuple:
                - bool: True if the update/export succeeded, False otherwise.
                - dict: The Shopify API response.
        """
        res = mk_instance_id.execute_graphql_query(UPDATE_PRODUCT_DATA, variables)
        user_errors = res.get("data", {}).get("productSet", {}).get("userErrors", []) if res.get("data", {}).get("productSet", {}) else []
        errors = res.get('errors') or []
        if not user_errors and not errors:
            return True, res

        product_set_input = variables.get("input", {})
        for err in user_errors:
            code = err.get("code")
            message = err.get("message")

            if code == "INVALID_METAFIELD_VALUE_FOR_LINKED_OPTION":
                # When all attribute removed in odoo and try to update in shopify
                if any(i.get('name') == 'Title' for i in product_set_input.get('productOptions', [])):
                    log_message = f"Product({self.mk_id}) update failed for Shopify Instance {mk_instance_id.name}: All product attributes were removed. Shopify requires at least one attribute value for product. Please add at least one attribute and try again."
                else:
                    # Options are included, but not properly variant included.
                    log_message = f"Product({self.mk_id}) update failed for Shopify Instance {mk_instance_id.name}: The option was included, but no variant uses it. Please create a variant with this attribute before updating Shopify."
                mk_log_line_dict['error'].append({'log_message': f'UPDATE/EXPORT LISTING: {log_message}'})
            else:
                log_message = f"Product({self.mk_id}) update failed for Shopify Instance {mk_instance_id.name}: {message}"
                mk_log_line_dict['error'].append({'log_message': f'UPDATE/EXPORT LISTING: {log_message}'})

        for err in errors:
            log_message = err.get('message')
            _logger.error(f"Error while update/export product {self.name}({self.mk_id}): {log_message}")

        return False, res

    def shopify_export_listing_to_mk(self, operation_wizard):
        """
        Task: T5836 - Migrate Shopify to v19
        Task: T5986 - Populate New Sales Channel Field for Existing Entries
        Migrated from Shopify REST API to GraphQL API.
        Raise a validation error when, after migration, the user first tries to export listings without assigning sales channels to all listings.
        """
        if self.mk_instance_id.need_sync_shopify_sales_channels:
            self.show_shopify_sales_channel_action_required_warning(self.mk_instance_id)

        # Added this validation because if a user forgot to set Warehouse and Stock Location in the Shopify Location, then as per the code sequence product will be created.
        # However, while going to export qty, it will raise the error and Odoo product didn't update even after it is created in Shopify.
        location_ids = self.env['shopify.location.ts'].search([('mk_instance_id', '=', self.mk_instance_id.id), ('is_import_export_stock', '=', True)])
        if not location_ids:
            raise MarketplaceException(_("Please enable at list one Shopify Location for import/export inventory from menu (Marketplaces > Shopify > Configuration > Locations)."))
        for shopify_location_id in location_ids:
            warehouse_id = shopify_location_id.order_warehouse_id or False
            if not warehouse_id:
                raise MarketplaceException(_(f"Please set Warehouse and Location in the Shopify Location {shopify_location_id.name}. Marketplaces > Shopify > Configuration > Locations "))

        self.mk_instance_id.connection_to_shopify()
        mk_instance_id = self.mk_instance_id

        mk_log_id = self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, operation_type='export')
        mk_log_line_dict = self.env.context.get('mk_log_line_dict', {'error': [], 'success': []})

        for listing_id in self:
            if not listing_id.product_tmpl_id._check_barcode_and_sku(listing_id.mk_instance_id):
                raise MarketplaceException(_(f"Product : {listing_id.name} Internal Reference (SKU) or Barcode is missing in some product(s)! \n\nPlease set the unique internal reference or Barcode in all variants as per your Instance Configuration."))

            try:
                product_set_input = {}
                variants = []

                if operation_wizard.is_set_images:
                    # First set listing level images (in case of export pass empty list)
                    listing_media_input = listing_id._prepare_variable_update_listing_images_in_shopify([])
                    product_set_input.update({'files': listing_media_input})

                if operation_wizard.is_update_product:
                    listing_id.prepare_update_vals_for_shopify_template_input(product_set_input)

                listing_id.prepare_update_shopify_variant_input(variants, operation_wizard)

                if variants:
                    product_set_input.update({'variants': variants})

                if operation_wizard.is_update_product or operation_wizard.is_set_price or operation_wizard.is_set_quantity:
                    listing_id.prepare_update_shopify_options_input(product_set_input)

                variables = {"input": product_set_input, "synchronous": True, "identifier": None}

                success, final_res = listing_id.shopify_execute_export_or_update_listing_to_mk(mk_instance_id, variables, mk_log_line_dict)

                if success:
                    shopify_product = final_res.get('data', {}).get('productSet', {}).get('product', {})
                    if not shopify_product:
                        _logger.warning(f"Successfully product: {listing_id.name} created, but no product data was returned in the response.")
                    else:
                        product_id = extract_numeric_id(shopify_product.get('id', ''))
                        mk_log_line_dict['success'].append({'log_message': f"EXPORT LISTING: Successfully created product {listing_id.name}({product_id})"})

                        listing_id.update_odoo_shopify_product(shopify_product)

                        if operation_wizard.is_set_quantity and listing_id.product_tmpl_id.is_storable:
                            listing_id.update_listing_item_qty_in_shopify(mk_log_id, mk_log_line_dict)

                        if operation_wizard.is_set_images:
                            # export listing item images after product creation
                            listing_id.update_shopify_product_variant_image_ts(shopify_product)
                            time.sleep(1)
                            # At least one image does not have media_id
                            if not all(listing_id.image_ids.mapped('media_id')):
                                shopify_product_media_after_update = listing_id._fetch_shopify_product_media()
                                listing_id._set_shopify_media_ids_for_new_images(shopify_product_media_after_update)

                        # After creating the product set sales channel
                        if operation_wizard.shopify_sales_channel_ids:
                            listing_id._sync_shopify_product_publication(operation_wizard, mk_instance_id, mk_log_line_dict)
                else:
                    mk_log_line_dict['error'].append({'log_message': f'EXPORT LISTING: Failed to set product details for product {listing_id.name}'})
            except Exception as e:
                _logger.error(f"An error occurred while export the product details !! {e}")
                if mk_log_id and mk_log_line_dict:
                    mk_log_line_dict['error'].append({'log_message': f'EXPORT LISTING: Failed to create product {listing_id.name}'})
            self.env.cr.commit()
        if mk_log_line_dict:
            self._handle_shopify_log_creation(mk_instance_id, mk_log_id, mk_log_line_dict)
        if mk_log_id.exists():
            return mk_instance_id.action_open_model_view(mk_log_id.ids, 'mk.log', 'Log')
        return True

    def shopify_update_listing_to_mk(self, operation_wizard):
        """
        Task: T5836 - Migrate Shopify to v19
        Task: T5986 - Populate New Sales Channel Field for Existing Entries
        Migrated from Shopify REST API to GraphQL API.
        Raise a validation error when, after migration, the user first tries to update listings without assigning sales channels to all listings.
        """
        if self.mk_instance_id.need_sync_shopify_sales_channels:
            self.show_shopify_sales_channel_action_required_warning(self.mk_instance_id)

        location_ids = self.env['shopify.location.ts'].search([('mk_instance_id', '=', self.mk_instance_id.id), ('is_import_export_stock', '=', True)])
        if not location_ids and operation_wizard.is_set_quantity :
            raise MarketplaceException(_("Please enable at list one Shopify Location for import/export inventory from menu (Marketplaces > Shopify > Configuration > Locations)."))
        for shopify_location_id in location_ids:
            warehouse_id = shopify_location_id.order_warehouse_id or False
            if not warehouse_id and operation_wizard.is_set_quantity:
                raise MarketplaceException(_(f"Please set Warehouse and Location in the Shopify Location {shopify_location_id.name}. Marketplaces > Shopify > Configuration > Locations "))

        self.mk_instance_id.connection_to_shopify()
        mk_instance_id = self.mk_instance_id
        for listing_batch in tools.split_every(50, self, piece_maker=list):
            for listing_id in listing_batch:
                try:
                    variables = {"productId": f"gid://shopify/Product/{listing_id.mk_id}"}
                    res = mk_instance_id.execute_graphql_query(GET_SPECIFIC_PRODUCT_DATA, variables)
                    shopify_product = res.get('data', {}).get('product', {}) if isinstance(res, dict) else {}
                    if not shopify_product:
                        listing_id.unlink()
                        continue

                    product_set_input = {}
                    variants = []
                    mk_log_id = self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, operation_type='export')
                    mk_log_line_dict = self.env.context.get('mk_log_line_dict', {'error': [], 'success': []})

                    if operation_wizard.is_set_images:
                        # First set listing level images (in case of update pass shopify media response)
                        shopify_product_media = listing_id._fetch_shopify_product_media()
                        # Prepare a variable for update the listing image
                        listing_media_inputs = listing_id._prepare_variable_update_listing_images_in_shopify(shopify_product_media)
                        product_set_input.update({'files': listing_media_inputs})

                    if operation_wizard.is_update_product:
                        listing_id.prepare_update_vals_for_shopify_template_input(product_set_input)

                    listing_id.prepare_update_shopify_variant_input(variants, operation_wizard)
                    if variants:
                        product_set_input.update({'variants': variants})

                    if operation_wizard.is_update_product or operation_wizard.is_set_price or operation_wizard.is_set_quantity:
                        listing_id.prepare_update_shopify_options_input(product_set_input)

                    if operation_wizard.shopify_sales_channel_ids:
                        listing_id._sync_shopify_product_publication(operation_wizard, mk_instance_id, mk_log_line_dict)

                    if not product_set_input:
                        listing_id._handle_shopify_log_creation(mk_instance_id, mk_log_id, mk_log_line_dict)
                        continue

                    variables = {"input": product_set_input, "synchronous": True, "identifier": {"id": f"gid://shopify/Product/{listing_id.mk_id}"}}

                    success, final_res = listing_id.shopify_execute_export_or_update_listing_to_mk(mk_instance_id, variables, mk_log_line_dict)

                    if success:
                        shopify_product = final_res.get('data', {}).get('productSet', {}).get('product', {})
                        if not shopify_product:
                            _logger.warning(f"Product update for {listing_id.mk_id} succeeded, but no product data was returned in the response.")
                        else:
                            listing_id.update_odoo_shopify_product(shopify_product)

                            if operation_wizard.is_set_quantity and listing_id.product_tmpl_id.is_storable:
                                listing_id.update_listing_item_qty_in_shopify(mk_log_id, mk_log_line_dict)

                            if operation_wizard.is_set_images:
                                # Export listing item images after product creation
                                listing_id.update_shopify_product_variant_image_ts(shopify_product)
                                time.sleep(1)

                                # Set media_id in newly created images.
                                if not all(listing_id.image_ids.mapped('media_id')):
                                    shopify_product_media_after_update = listing_id._fetch_shopify_product_media()
                                    listing_id._set_shopify_media_ids_for_new_images(shopify_product_media_after_update)

                        mk_log_line_dict['success'].append({'log_message': f'UPDATE LISTING: Successfully updated product {listing_id.name}({listing_id.mk_id}).'})
                    else:
                        mk_log_line_dict['error'].append({'log_message': f'UPDATE LISTING: Failed to updated product details for product {listing_id.name}({listing_id.mk_id})'})
                    listing_id._handle_shopify_log_creation(mk_instance_id, mk_log_id, mk_log_line_dict)
                except Exception as e:
                    _logger.error(f"An error occurred while update the product on shopify !! {e}")
                    if not mk_log_line_dict and mk_log_id:
                        mk_log_id.unlink()
                    elif mk_log_id and mk_log_line_dict:
                        mk_log_line_dict['error'].append({'log_message': f'UPDATE LISTING: Failed to updated product {listing_id.name}({listing_id.mk_id})'})
                        listing_id._handle_shopify_log_creation(mk_instance_id, mk_log_id, mk_log_line_dict)
            self.env.cr.commit()
        return True

    def cron_auto_export_stock(self, mk_instance_id):
        mk_instance_id = self.env['mk.instance'].browse(mk_instance_id)
        if mk_instance_id.state != 'confirmed':
            return True
        self.update_stock_in_shopify_ts(mk_instance_id)
        return True

    def get_shopify_listing_items(self, mk_instance_id, product_ids):
        return self.env['mk.listing.item'].search([('product_id', 'in', product_ids.ids), ('mk_instance_id', '=', mk_instance_id.id)], order='shopify_last_stock_update_date')

    def update_stock_in_shopify_ts(self, mk_instance_ids):
        """
        Update stock in Shopify for specified Shopify instances.

        :param mk_instance_ids: List or single instance of Shopify instances to update stock.
        :type mk_instance_ids: Record of the Shopify instance
        :return: True if the update process completes successfully.
        :rtype: bool
        """
        if not isinstance(mk_instance_ids, list):
            mk_instance_ids = [mk_instance_ids]
        for mk_instance_id in mk_instance_ids:
            mk_log_id = self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, operation_type='export')
            mk_log_line_dict = {'error': [], 'success': []}

            # Retrieve Shopify locations for the current instance that support import/export of stock
            location_ids = self.env['shopify.location.ts'].search([('mk_instance_id', '=', mk_instance_id.id), ('is_import_export_stock', '=', True)])
            if not location_ids:
                self._handle_shopify_no_location_found(mk_instance_id, mk_log_id, mk_log_line_dict)
                continue

            for location_id in location_ids:
                if not location_id.location_id:
                    log_message = f"Warehouse/Stock Location is not set for Odoo Shopify Location {location_id.name}"
                    mk_log_line_dict['error'].append({'log_message': f'EXPORT STOCK: {log_message}'})
                    location_ids -= location_id

            listing_item_ids = self.get_mk_listing_item(mk_instance_id)

            # If this is the first time we're exporting inventory, we need to skip listing items that already have a stock export date set.
            # This is because there might be hundreds of listing items to export, and due to server limitations, only some of them might be successfully exported in one go.
            # As a result, already exported items could be re-exported unintentionally in the next attempt.
            # To avoid this, we filter out listing items that already have a 'shopify_last_stock_update_date' set.
            if not mk_instance_id.last_stock_update_date:
                listing_item_ids = listing_item_ids.filtered(lambda x: not x.shopify_last_stock_update_date)

            new_listing_item_ids = self._get_filtered_shopify_listing_items(listing_item_ids, mk_instance_id, mk_log_id, mk_log_line_dict)
            if not new_listing_item_ids:
                continue

            # Add a logger message with the count of listing items and locations
            logger_message = _(f"🚀 Started inventory export for {len(new_listing_item_ids)} listing items across {len(location_ids)} locations for instance {mk_instance_id.name}")
            _logger.info(logger_message)

            # Establish connection to Shopify
            mk_instance_id.connection_to_shopify()

            if (len(new_listing_item_ids) * len(location_ids)) >= ENABLE_BATCH_LIMIT:
                formated_listing_items = self.prepare_bulk_inventory_update_vals(mk_instance_id, new_listing_item_ids, location_ids)
                self.run_bulk_shopify_inventory_update_perfect(mk_instance_id, formated_listing_items, mk_log_id, mk_log_line_dict)
        return True

    def prepare_bulk_inventory_update_vals(self, mk_instance_id, new_listing_item_ids, shopify_location_ids):
        item_list = []
        for item in new_listing_item_ids:
            if not item.inventory_item_id:
                continue
            for shopify_location in shopify_location_ids:
                quantity = int(item.product_id.get_product_stock(item.export_qty_type, item.export_qty_value, shopify_location.location_id, mk_instance_id.stock_field_id.name))
                item_list.append({
                    'inventoryItemId': f"gid://shopify/InventoryItem/{item.inventory_item_id}",
                    'locationId': f"gid://shopify/Location/{shopify_location.shopify_location_id}",
                    'quantity': 0 if quantity < 0 else quantity,
                })
        return item_list

    def update_inventory_batch(self, batch_updates, mk_instance_id, mk_log_line_dict):
        """
        Task: T5836 - Migrate Shopify to v19
        Migrated from Shopify REST API to GraphQL API.
        """
        variables = {
            "input": {
                "reason": "restock",
                "setQuantities": batch_updates
            }
        }
        mk_instance_id.connection_to_shopify()
        result = mk_instance_id.execute_graphql_query(INVENTORY_SET_ON_HAND_QUANTITIES, variables)
        user_errors = result.get('data', {}).get('inventorySetOnHandQuantities', {}).get('userErrors', []) or result.get('errors', [])

        failed_items = []
        is_error = False
        for error in user_errors:
            is_error = True
            field_path = error.get('field', [])
            message = error.get('message')
            if error.get('extensions', {}).get('code'):
                return is_error, [{'error': message, 'code': error.get('extensions', {}).get('code')}]
            elif isinstance(field_path, list) and len(field_path) >= 3 and str(field_path[2]).isdigit():
                idx = int(field_path[2])
                if 0 <= idx < len(batch_updates):
                    item = batch_updates[idx]
                    item['error'] = message
                    failed_items.append(item)
                    log_message = f"❌ Inventory Export Failed Item Details: InventoryItemId={item['inventoryItemId']}, LocationId={item['locationId']}, Qty={item['quantity']}, Error={message}"
                    _logger.warning(log_message)
                    mk_log_line_dict['error'].append({'log_message': f'EXPORT STOCK: {log_message}'})
        return is_error, failed_items

    def batch_inventory_updates(self, updates, batch_size):
        """Split a flat list of inventory update dicts into batches without splitting any single item's updates.

        This function groups all update entries by their `inventoryItemId` (preserving the original order
        of appearance), then assembles batches of up to `batch_size` entries each, ensuring that all
        updates for a given `inventoryItemId` remain together in the same batch.

        If a single `inventoryItemId` has more updates than `batch_size`, that entire group will occupy
        its own (oversized) batch rather than being split across multiple batches.
        Args:
            updates (List[Dict]): List of inventory update dictionaries. Each dict must contain at least:
                - 'inventoryItemId': str, a Shopify GID for the inventory item
                - 'locationId':      str, a Shopify GID for the location
                - 'quantity':        int, the new on-hand quantity
            batch_size (int): Maximum number of update entries per batch.
        Returns:
            List[List[Dict]]: A list of batches, where each batch is a list of update dicts and no
            two dicts for the same `inventoryItemId` appear in different batches.
        """
        # 1) Group by inventoryItemId, preserving order
        id_map = OrderedDict()
        for u in updates:
            id_map.setdefault(u['inventoryItemId'], []).append(u)

        # 2) Build batches without splitting any one ID’s group
        batches = []
        current_batch = []
        current_count = 0

        for item_id, group in id_map.items():
            group_size = len(group)

            # If adding this entire group would overflow the batch, flush the current batch first
            if current_count + group_size > batch_size and current_batch:
                batches.append(current_batch)
                current_batch = []
                current_count = 0

            # Add the whole group
            current_batch.extend(group)
            current_count += group_size

        # Flush any remaining
        if current_batch:
            batches.append(current_batch)

        return batches

    def verify_inventory_stock_location(self, failed_items, mk_instance_id, mk_log_line_dict):
        """
        Task: T5836 - Migrate Shopify to v19
        Added this method to groups failed locations by inventory item and activates them via the Shopify GraphQL inventoryBulkToggleActivation mutation.
        Returns:
            set: A set of tuples, where each tuple contains a successfully activated (inventoryItemId, locationId) pair.
        """
        # Group locations that need activation by their inventory item ID.
        grouped_failures = defaultdict(list)
        for item in failed_items:
            if item.get('error') == 'The specified inventory item is not stocked at the location.':
                grouped_failures[item['inventoryItemId']].append(item['locationId'])

        # If there are no items to activate, exit early with an empty set.
        if not grouped_failures:
            return set()

        _logger.info(f"Attempting to activate inventory for {len(grouped_failures)} unique items across various locations.")

        # Initialize a set to store successfully activated (item, location) pairs.
        successfully_activated_items = set()

        # Iterate over each inventory item that has locations to be activated.
        for item_id, location_ids in grouped_failures.items():
            unique_location_ids = list(set(location_ids))
            updates = [{"locationId": loc_id, "activate": True} for loc_id in unique_location_ids]

            variables = {
                "inventoryItemId": item_id,
                "inventoryItemUpdates": updates
            }

            try:
                result = mk_instance_id.execute_graphql_query(INVENTORY_BULK_TOGGLE_ACTIVATION, variables)
                payload = result.get('data', {}).get('inventoryBulkToggleActivation', {})
                user_errors = payload.get('userErrors', [])

                if user_errors:
                    for error in user_errors:
                        log_message = f"Failed to activate inventory for {item_id}: {error.get('message')} for field {error.get('field')}"
                        _logger.warning(log_message)
                        mk_log_line_dict['error'].append({'log_message': f'INVENTORY ACTIVATE: {log_message}'})
                else:
                    log_message = f"Successfully activated inventory locations for item {item_id}."
                    _logger.info(log_message)
                    mk_log_line_dict['success'].append({'log_message': f'INVENTORY ACTIVATE: {log_message}'})

                    # Use the faster, optimized method to update the set
                    successfully_activated_items.update((item_id, loc_id) for loc_id in unique_location_ids)

            except Exception as e:
                log_message = f"GraphQL call failed while activating inventory for {item_id}: {e}"
                _logger.warning(log_message)
                mk_log_line_dict['error'].append({'log_message': f'INVENTORY ACTIVATE: {log_message}'})

        # Log the final outcome.
        if successfully_activated_items:
            _logger.info(f"✅ Successfully activated inventory at {len(successfully_activated_items)} item-location pairs.")
        if len(successfully_activated_items) < sum(len(locs) for locs in grouped_failures.values()):
            _logger.warning("⚠️ Some inventory locations failed to activate.")

        return successfully_activated_items

    def run_bulk_shopify_inventory_update_perfect(self, mk_instance_id, inventory_updates, mk_log_id, mk_log_line_dict):
        """
        Task: T5836 - Migrate Shopify to v19
        Include the functionality to groups failed locations by inventory item and activates them via the Shopify GraphQL inventoryBulkToggleActivation mutation.
        """
        batches = self.batch_inventory_updates(inventory_updates, BATCH_SIZE)
        total_batches = len(batches)
        completed_batches = 0
        failed_batches = []
        now = fields.Datetime.now()
        manual_operation = self.env.context.get('manual_operation', False)

        # === Worker function ===
        def process_batch(batch, attempt=1):
            clean_batch = []
            try:
                is_error, failed_items = self.update_inventory_batch(batch, mk_instance_id, mk_log_line_dict)
                if is_error:
                    if [item for item in failed_items if item.get('code')]:
                        failed_batches.append(batch)
                        return failed_items

                    inv_item_ids = [extract_numeric_id(item['inventoryItemId']) for item in failed_items if 'specified inventory item could not be found' in item.get('error', '')]
                    listing_items = self.env['mk.listing.item'].search([('mk_instance_id', '=', mk_instance_id.id), ('inventory_item_id', 'in', inv_item_ids)])
                    listing_items and listing_items.unlink()

                    activated_items = failed_items and self.verify_inventory_stock_location(failed_items, mk_instance_id, mk_log_line_dict)

                    # build a set of failed keys
                    failed_keys = {(f.get('inventoryItemId'), f.get('locationId')) for f in failed_items if f.get('inventoryItemId') and f.get('locationId')}

                    # keep only those not in failed_keys
                    clean_batch = [item for item in batch if (item['inventoryItemId'], item['locationId']) not in failed_keys]

                    # keep only those in failed_keys
                    retry_clean_batch = [item for item in batch if (item['inventoryItemId'], item['locationId']) in activated_items]

                    for item in retry_clean_batch:
                        item.pop('error', None)

                    if clean_batch and not activated_items and attempt <= MAX_RETRIES:
                        _logger.info(f"🔁 Excluded failed inventory items; retrying batch(Attempt {attempt}/{MAX_RETRIES}) in {RETRY_SECONDS} seconds...")
                        time.sleep(RETRY_SECONDS)
                        return process_batch(clean_batch, attempt + 1)
                    elif retry_clean_batch and activated_items and attempt <= MAX_RETRIES:
                        _logger.info(f"🔁 Retry inventory items; retrying batch(Attempt {attempt}/{MAX_RETRIES}) in {RETRY_SECONDS} seconds...")
                        time.sleep(RETRY_SECONDS)
                        return process_batch(retry_clean_batch + clean_batch, attempt + 1)
                    else:
                        log_message = f"❌ Batch permanently failed after {MAX_RETRIES} retries."
                        _logger.warning(log_message)
                        mk_log_line_dict['error'].append({'log_message': f'EXPORT STOCK: {log_message}'})
                        failed_batches.append(batch)
                    failed_batches.append(batch)
                return clean_batch or batch
            except Exception as e:
                log_message = f"❌ Batch crashed permanently: {e}"
                _logger.warning(log_message)
                mk_log_line_dict['error'].append({'log_message': f'EXPORT STOCK: {log_message}'})
                failed_batches.append(batch)
                return []

        # 4) Dispatch with ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            future_map = {executor.submit(process_batch, b): b for b in batches}
            for fut in as_completed(future_map):
                try:
                    success_items = fut.result()
                except Exception as e:
                    _logger.error(f"A batch future raised an unhandled exception: {e}")
                    failed_batches.append(future_map[fut])
                    success_items = []

                if isinstance(success_items, list) and success_items and [item for item in success_items if item.get('code')]:
                    code = [item for item in success_items if item.get('code')][0].get('code')
                    error = [item for item in success_items if item.get('code')][0].get('error')
                    log_message = f"❌ Batch permanently failed with Code={code} Error={error}"
                    _logger.warning(log_message)
                    mk_log_line_dict['error'].append({'log_message': f'EXPORT STOCK: {log_message}'})
                    success_item.append(False)
                    break

                if success_items:
                    inventory_item_ids = [extract_numeric_id(item['inventoryItemId']) for item in success_items]
                    listing_items = self.env['mk.listing.item'].search([('mk_instance_id', '=', mk_instance_id.id), ('inventory_item_id', 'in', inventory_item_ids)])
                    _logger.info(f"✅ Successfully updated {len(set(inventory_item_ids))} items...")
                    listing_items.write({'shopify_last_stock_update_date': now})
                    for success_item in success_items:
                        log_message = f"EXPORT STOCK: ✅ Inventory Export Succeeded: InventoryItemId={success_item.get('inventoryItemId')}, LocationId={success_item.get('locationId')}, Qty={success_item.get('quantity')}"
                        mk_log_line_dict['success'].append({'log_message': log_message})

                completed_batches += 1
                if not manual_operation:
                    self._handle_shopify_log_creation(mk_instance_id, mk_log_id, mk_log_line_dict)
                    mk_log_line_dict = {'error': [], 'success': []}
                self.env.cr.commit()
                _percent = (completed_batches / total_batches) * 100
                _logger.info(f"BulkInventoryExport: {completed_batches}/{total_batches} batches processed ({_percent:.1f}%)")

        # 5) Write back timestamps and cleanup
        if not failed_batches and not manual_operation:
            mk_instance_id.write({'last_stock_update_date': now})
        elif failed_batches:
            message = f"BulkExport: {len(failed_batches)} of {total_batches} batches failed to process completely. The instance's last stock update date will not be updated to allow for reprocessing."
            _logger.error(message)

    def _get_filtered_shopify_listing_items(self, listing_item_ids, mk_instance_id, mk_log_id, mk_log_line_dict):
        """
        Filtered listing items based on inventory management and last stock update date. Returns False if no qualifying items are found.
        """
        if isinstance(listing_item_ids, list):
            listing_item_ids = self.env['mk.listing.item'].browse(listing_item_ids)

        # Filter listing items based on inventory management and shopify_last_stock_update_date is not set.
        new_listing_item_ids = self.env['mk.listing.item'].search(
            [('shopify_last_stock_update_date', '=', False), ('is_listed', '=', True), ('inventory_management', '=', 'shopify'), ('mk_instance_id', '=', mk_instance_id.id),
             ('product_id.is_storable', '=', True)])

        # Filter listing items based on inventory management.
        new_listing_item_ids |= listing_item_ids.filtered(lambda x: x.inventory_management == 'shopify')

        # If no records are found, update last_stock_update_date and handle log creation.
        if not new_listing_item_ids:
            mk_instance_id.last_stock_update_date = fields.Datetime.now()
            self._handle_shopify_log_creation(mk_instance_id, mk_log_id, mk_log_line_dict)
            return False
        return new_listing_item_ids

    def _handle_shopify_log_creation(self, mk_instance_id, mk_log_id, mk_log_line_dict):
        """
        Creates or updates a log entry for Shopify-related operations.

        :param mk_instance_id: Record of the Shopify instance
        :param mk_log_id: Record of Log
        :param mk_log_line_dict: Dictionary containing log details (error and success)
        """
        self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id, mk_log_line_dict=mk_log_line_dict)
        if not mk_log_id.log_line_ids:
            mk_log_id.unlink()

    def _handle_shopify_no_location_found(self, mk_instance_id, mk_log_id, mk_log_line_dict):
        """
        Handles the scenario when no location is found for a Shopify Instance during the stock update.
        """
        log_message = f"No location found for Shopify Instance {mk_instance_id.name} at the time of Import stock!"
        mk_log_line_dict['error'].append({'log_message': f'EXPORT STOCK: {log_message}'})
        self._handle_shopify_log_creation(mk_instance_id, mk_log_id, mk_log_line_dict)

    def cron_auto_import_stock(self, mk_instance_id):
        mk_instance_id = self.env['mk.instance'].browse(mk_instance_id)
        if mk_instance_id.state == 'confirmed':
            self.shopify_import_stock(mk_instance_id)
        return True

    def cron_auto_update_product_price(self, mk_instance_id):
        mk_instance_id = self.env['mk.instance'].browse(mk_instance_id)
        if mk_instance_id.state == 'confirmed':
            self.shopify_update_product_price(mk_instance_id)
        return True

    def shopify_open_export_listing_view(self):
        action = self.env.ref('valutoria_online_sales_integrations.action_product_export_to_marketplace').sudo().read()[0]
        action['name'] = _("Export Product to Shopify")
        action['views'] = [(self.env.ref('valutoria_online_sales_integrations.mk_operation_export_listing_to_shopify_view').sudo().id, 'form')]
        ctx = self.env.context.copy()
        ctx['default_is_set_price'] = True
        ctx['default_is_set_quantity'] = True
        ctx['default_is_set_images'] = True
        ctx['default_is_publish_or_unpublish'] = True
        action['context'] = ctx
        return action

    def shopify_open_update_listing_view(self):
        action = self.env.ref('valutoria_online_sales_integrations.action_listing_update_to_marketplace').sudo().read()[0]
        action['name'] = _("Update Listings in Shopify")
        action['views'] = [(self.env.ref('valutoria_online_sales_integrations.mk_operation_update_listing_to_shopify_view').sudo().id, 'form')]
        ctx = self.env.context.copy()
        active_id = ctx.get('active_id')
        if active_id:
            mk_listing = self.browse(active_id)
            shopify_sales_channel_ids = mk_listing.shopify_sales_channel_ids.ids
            ctx['default_shopify_sales_channel_ids'] = [(6, 0, shopify_sales_channel_ids)]
        action['context'] = ctx
        return action

    def shopify_open_listing_in_marketplace(self):
        marketplace_url = self.mk_instance_id.shop_url + '/admin/products/' + self.mk_id
        return marketplace_url

    def update_listing_item_price_to_shopify(self, listing_item_id, variant_price):
        shopify_variant = shopify.Variant({'price': variant_price, 'id': listing_item_id.mk_id, 'product_id': listing_item_id.mk_listing_id.mk_id})
        shopify_variant.save()
        return shopify_variant

    def shopify_update_product_price(self, mk_instance_ids):
        if not isinstance(mk_instance_ids, list):
            mk_instance_ids = [mk_instance_ids]
        for mk_instance_id in mk_instance_ids:
            mk_log_id = self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, operation_type='export')
            mk_log_line_dict = {'error': [], 'success': []}
            mk_instance_id.connection_to_shopify()
            listing_item_ids = self.get_mk_listing_item_for_price_update(mk_instance_id)
            for listing_item_id in listing_item_ids:
                if not listing_item_id.mk_id:
                    continue
                if mk_instance_id.is_export_product_sale_price:
                    listing_item_id.create_or_update_pricelist_item(listing_item_id.product_id.lst_price, update_product_price=True, reversal_convert=True)
                variant_price = mk_instance_id.pricelist_id.with_context(uom=listing_item_id.product_id.uom_id.id)._get_product_price(listing_item_id.product_id, 1.0)
                try:
                    self.update_listing_item_price_to_shopify(listing_item_id, variant_price)
                except Exception as e:
                    log_message = "Error while trying to update price for Shopify Product Variant: {}, ERROR: {}.".format(listing_item_id.name, e)
                    mk_log_line_dict['error'].append({'log_message': 'UPDATE PRICE: {}'.format(log_message)})
                    continue
                log_message = "Successfully Updated {} price of {} Listing in Shopify.".format(variant_price, listing_item_id.name)
                mk_log_line_dict['success'].append({'log_message': 'UPDATE PRICE: {}'.format(log_message)})
            mk_instance_id.last_listing_price_update_date = fields.Datetime.now()
            self.env['mk.log'].create_update_log(mk_instance_id=mk_instance_id, mk_log_id=mk_log_id, mk_log_line_dict=mk_log_line_dict)
            if not mk_log_id.log_line_ids:
                mk_log_id.unlink()
        return True
    
