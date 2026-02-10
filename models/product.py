import hashlib

from odoo import models, fields, _
from odoo.exceptions import RedirectWarning
from odoo.addons.valutoria_online_sales_integrations.models.exceptions import MarketplaceException


class ProductTemplate(models.Model):
    _inherit = "product.template"

    mk_listing_ids = fields.One2many('mk.listing', 'product_tmpl_id', string="Listing")

    def prepare_vals_for_create_listing(self, instance):
        self.ensure_one()
        vals = {
            'name': self.name,
            'mk_instance_id': instance.id,
            'product_tmpl_id': self.id,
            'description': self.description_sale,
            'product_category_id': self.categ_id.id
        }
        if hasattr(self, '%s_prepare_vals_for_create_listing' % instance.marketplace):
            vals.update(getattr(self, '%s_prepare_vals_for_create_listing' % instance.marketplace)(instance))
        return vals

    def prepare_vals_for_update_listing(self, instance):
        self.ensure_one()
        vals = {
            'name': self.name,
            'product_category_id': self.categ_id.id,
        }
        if hasattr(self, '%s_prepare_vals_for_update_listing' % instance.marketplace):
            vals.update(getattr(self, '%s_prepare_vals_for_update_listing' % instance.marketplace)(instance))
        return vals

    def create_or_update_listing_image(self, listing_id):
        if not self.image_1920:
            return True
        listing_image_obj = self.env['mk.listing.image']
        image_hex = hashlib.md5(self.image_1920).hexdigest()
        listing_image_id = listing_image_obj.search([('image_hex', '=', image_hex), ('mk_listing_id', '=', listing_id.id)], limit=1)
        if listing_image_id:
            return True
        listing_image_obj.create({'name': listing_id.name, 'image': self.image_1920, 'mk_listing_id': listing_id.id, })
        return True

    def create_or_update_listing(self, instance):
        self.ensure_one()
        listing_obj = self.env['mk.listing']
        listing_id = listing_obj.search([('mk_instance_id', '=', instance.id), ('product_tmpl_id', '=', self.id)])
        if not listing_id:
            vals = self.prepare_vals_for_create_listing(instance)
            listing_id = listing_obj.create(vals)
        else:
            vals = self.prepare_vals_for_update_listing(instance)
            listing_id.write(vals)
        # self.create_or_update_listing_image(listing_id)
        sequence = 1
        possible_combinations = self._get_possible_combinations()
        combinations = [combination for combination in possible_combinations]
        for combination in combinations:
            product_variant_id = self._get_variant_for_combination(combination)
            product_variant_id.create_or_update_listing_item(instance, sequence, listing_id)
            sequence += 1

        # Shopify: Ensure product_template_image_ids attribute exists before syncing images
        if hasattr(self, 'product_template_image_ids'):
            self.handle_listing_images(listing_id)

        return listing_id

    def toggle_active(self):
        res = super(ProductTemplate, self).toggle_active()
        for product_id in self:
            if product_id.active == False and product_id.mk_listing_ids:
                product_id.mk_listing_ids.unlink()
        return res

    def write(self, vals):
        res = super(ProductTemplate, self).write(vals)
        if 'list_price' in vals:
            for listing_item_id in self.mapped('mk_listing_ids').mapped('listing_item_ids'):
                mk_instance_id = listing_item_id.mk_instance_id
                variant_price = vals.get('list_price')
                if mk_instance_id.is_export_product_sale_price and variant_price > 0:
                    listing_item_id.create_or_update_pricelist_item(variant_price, update_product_price=True, reversal_convert=True)
        return res

    def _check_barcode_and_sku(self, mk_instance_id):
        """
        Check barcode and sku set in product variant based on the configuration of barcode or sku.
        Args:
          self: The product template to check.
          mk_instance_id: instance to get configuration
        Returns:
          True if the barcode and sku are set and match the configuration, False otherwise.
        """
        self.ensure_one()
        is_validate = True
        sync_product_with = mk_instance_id.sync_product_with
        for product_variant_id in self.product_variant_ids:
            barcode = product_variant_id.barcode
            sku = product_variant_id.default_code

            # Check if barcode and sku are set.
            if not barcode and not sku:
                is_validate = False
                break

            # Check if barcode or sku match the configuration.
            if sync_product_with == 'barcode_or_sku' and not sku and not barcode:
                is_validate = False
                break

            elif sync_product_with == 'sku' and not sku:
                is_validate = False
                break

            elif sync_product_with == 'barcode' and not barcode:
                is_validate = False
                break
        return is_validate

    # Shopify methods

    def shopify_export_product_limitation(self):
        """
        Checking for maximum product export limit to prevent user's process.

        :return: True if selected product isn't more than limit.
        :rtype: bool
        :raise MarketplaceException:
                * if selected product more than given limit.
        """
        max_limit = 80
        if self and len(self) > max_limit:
            raise MarketplaceException(_("System won't allows to export more then 80 products at a time. Please select only 80 product for export."))
        return True

    def shopify_prepare_vals_for_create_listing(self, mk_instance_id):
        """
        Task: T5836 - Migrate Shopify to v19
        Migrated from Shopify REST API to GraphQL API.
        """
        vals = {}
        if hasattr(self, 'website_description'):
            description = getattr(self, 'website_description')
        else:
            description = self.description_sale
        description and vals.update({'description': description})
        if self.product_tag_ids:
            shopify_tag_vals = self.env['mk.listing'].prepare_tag_vals(','.join(self.product_tag_ids.mapped('name')))
            vals.update(shopify_tag_vals)
        if self.categ_id.shopify_category_id:
            shopify_category_id = self.env['shopify.product.category.ts'].search([('shopify_category_id', '=ilike', self.categ_id.shopify_category_id)])
            vals.update({'shopify_product_category_id': shopify_category_id.id})
        return vals

    def handle_listing_images(self, listing_id):
        """
        Handle listing images by checking existing images and adding new ones if they do not already exist.

        Args:
            listing_id (obj): The listing to sync images for.
        """
        new_images = []
        listing_image_obj = self.env['mk.listing.image']

        # Collect all existing image hashes for the listing in a set for quick lookup
        existing_images = listing_image_obj.search([('mk_listing_id', '=', listing_id.id)])
        existing_image_hashes = {img.image_hex for img in existing_images}

        for product_template_image in self.product_template_image_ids:
            image_hash = hashlib.md5(product_template_image.image_1920).hexdigest()

            # Check if the image already exists in the listing
            if image_hash in existing_image_hashes:
                continue

            # If not, prepare a new image record to be created
            new_images.append({
                'name': product_template_image.name,
                'image': product_template_image.image_1920,
                'mk_listing_id': listing_id.id,
                'image_hex': image_hash
            })

        # Batch create new images
        if new_images:
            listing_image_obj.create(new_images)


class ProductProduct(models.Model):
    _inherit = "product.product"

    mk_listing_item_ids = fields.One2many('mk.listing.item', 'product_id', string="Listing Items")

    def prepare_vals_for_create_listing_item(self, instance, sequence, listing_id):
        self.ensure_one()
        vals = {
            'name': self.with_context(display_default_code=False).display_name,
            'sequence': sequence,
            'mk_instance_id': instance.id,
            'product_id': self.id,
            'default_code': self.default_code,
            'mk_listing_id': listing_id.id
        }
        if hasattr(self, '%s_prepare_vals_for_create_listing_item' % instance.marketplace):
            vals.update(getattr(self, '%s_prepare_vals_for_create_listing_item' % instance.marketplace)(instance))
        return vals

    def prepare_vals_for_update_listing_item(self, instance, sequence, listing_id):
        self.ensure_one()
        vals = {
            'sequence': sequence,
            'default_code': self.default_code,
        }
        if hasattr(self, '%s_prepare_vals_for_update_listing_item' % instance.marketplace):
            vals.update(getattr(self, '%s_prepare_vals_for_update_listing_item' % instance.marketplace)(instance))
        return vals

    def create_or_update_listing_image(self, listing_item_id):
        if not self.image_1920:
            return True
        listing_image_obj = self.env['mk.listing.image']
        image_hex = hashlib.md5(self.image_1920).hexdigest()
        listing_image_id = listing_image_obj.search([('image_hex', '=', image_hex), ('mk_listing_item_ids', 'in', listing_item_id.ids)], limit=1)
        if listing_image_id:
            return True
        listing_image_obj.create(
            {'name': listing_item_id.name, 'image': self.image_1920, 'mk_listing_id': listing_item_id.mk_listing_id.id, 'mk_listing_item_ids': [(6, 0, listing_item_id.ids)]})
        return True

    def create_or_update_listing_item(self, instance, sequence, listing_id):
        self.ensure_one()
        listing_item_obj = self.env['mk.listing.item']
        listing_item_id = listing_item_obj.search([('mk_instance_id', '=', instance.id), ('product_id', '=', self.id)])
        if not listing_item_id:
            vals = self.prepare_vals_for_create_listing_item(instance, sequence, listing_id)
            listing_item_id = listing_item_obj.create(vals)
            listing_item_id.create_or_update_pricelist_item(float(self.lst_price), update_product_price=False, reversal_convert=True)
        else:
            vals = self.prepare_vals_for_update_listing_item(instance, sequence, listing_id)
            listing_item_id.write(vals)
            pricelist_item_id = self.env['product.pricelist.item'].search([('pricelist_id', '=', instance.pricelist_id.id), ('product_id', '=', listing_item_id.product_id.id)],
                                                                          limit=1)
            if not pricelist_item_id:
                listing_item_id.create_or_update_pricelist_item(float(self.lst_price), reversal_convert=True)
        self.create_or_update_listing_image(listing_item_id)
        return listing_item_id

    def get_product_stock(self, export_qty_type, export_qty_value, location_id, stock_type):
        product_id = self.with_context(location=location_id.ids)
        stock = getattr(product_id, stock_type)
        if stock > 0:
            if export_qty_type == 'percentage':
                quantity = (stock * export_qty_value) / 100
                if quantity >= stock:
                    return stock
                else:
                    return quantity
            elif export_qty_type == 'fix':
                if export_qty_value >= stock:
                    return stock
                else:
                    return export_qty_value
        return stock

    def toggle_active(self):
        res = super(ProductProduct, self).toggle_active()
        for product_id in self:
            if product_id.active == False and product_id.mk_listing_item_ids:
                product_id.mk_listing_item_ids.unlink()
        return res

    def write(self, vals):
        if vals.get('active', '') == False:
            self._validate_variant_archive()
        res = super(ProductProduct, self).write(vals)
        if 'list_price' in vals:
            for listing_item_id in self.mapped('mk_listing_item_ids'):
                mk_instance_id = listing_item_id.mk_instance_id
                variant_price = vals.get('list_price')
                if mk_instance_id.is_export_product_sale_price and variant_price > 0:
                    listing_item_id.create_or_update_pricelist_item(variant_price, update_product_price=True, reversal_convert=True)
        return res

    def _validate_variant_archive(self):
        for variant_id in self:
            listing_item_ids = self.env['mk.listing.item'].search([('product_id', '=', variant_id.id)])
            if listing_item_ids:
                listings = listing_item_ids.mapped('mk_listing_id')
                listing_form_view = self.env.ref('valutoria_online_sales_integrations.mk_listing_form_view')
                listing_tree_view = self.env.ref('valutoria_online_sales_integrations.mk_listing_tree_view')

                action_data = {
                    'view_mode': 'list',
                    'name': _('Listing'),
                    'res_model': 'mk.listing',
                    'type': 'ir.actions.act_window',
                    'domain': [('id', 'in', listings.ids)],
                    'views': [[listing_tree_view.id, 'list'], [listing_form_view.id, 'form']],
                    'target': 'current',
                }
                if len(listings) == 1:
                    action_data['views'] = [(listing_form_view.id, 'form')]
                    action_data['res_id'] = listings.id

                error_msg = _(f'You cannot archive a product that is already linked to a listing. Please delete the below listing(s) first in order to archive the product.\n')
                error_msg += ''.join(f'    - [{listing.mk_instance_id.name}] {listing.name}\n' for listing in listings)
                raise RedirectWarning(error_msg, action_data, "Open Listing(s)")

    # Shopify methods

    def shopify_prepare_vals_for_update_listing_item(self, mk_instance_id):
        return {'barcode': self.barcode}

    def convert_weight_uom_for_shopify(self):
        default_uom_id = self.env['product.template']._get_weight_uom_id_from_ir_config_parameter()
        if default_uom_id == self.env.ref('uom.product_uom_lb'):
            return 'lb'
        elif default_uom_id == self.env.ref('uom.product_uom_oz'):
            return 'oz'
        elif default_uom_id == self.env.ref('uom.product_uom_kgm'):
            return 'kg'
        elif default_uom_id == self.env.ref('uom.product_uom_gram'):
            return 'g'
        raise MarketplaceException(_("Unsupported Weight UOM for Shopify. Supported weight UOM: g, kg, oz, and lb"))

    def shopify_prepare_vals_for_create_listing_item(self, mk_instance_id):
        vals = {'weight_unit': self.convert_weight_uom_for_shopify()}
        if self.type == 'consu' and not self.is_storable:
            vals.update({'inventory_management': 'dont_track'})
        if self.barcode:
            vals.update({'barcode': self.barcode})
        return vals


class ProductTemplateAttributeLine(models.Model):
    _inherit = 'product.template.attribute.line'

    def create_or_update_ptal(self, attribute_dict, product_tmpl_id):
        for name, value in attribute_dict.items():
            ptal_id = self.env['product.template.attribute.line'].search([('product_tmpl_id', '=', product_tmpl_id.id), ('attribute_id.name', '=ilike', name)])
            if not ptal_id:
                # product_tmpl_id.write({'attribute_line_ids': attribute_line_vals})
                # ptal_id = self.search([('product_tmpl_id', '=', product_tmpl_id.id), ('attribute_id.name', '=ilike', name)])
                return False
            attribute_value_id = self.env['product.attribute.value'].search([('name', '=ilike', value), ('attribute_id', '=', ptal_id.attribute_id.id)], limit=1)
            if not attribute_value_id:
                attribute_value_id = self.env['product.attribute.value'].create({'name': value, 'attribute_id': ptal_id.attribute_id.id})
            if attribute_value_id not in ptal_id.value_ids:
                ptal_id.write({'value_ids': [(4, attribute_value_id.id, False)]})
        return True
