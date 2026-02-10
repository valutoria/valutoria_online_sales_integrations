from odoo import models, fields, _
from odoo.addons.valutoria_online_sales_integrations.models.exceptions import MarketplaceException
from odoo.addons.valutoria_online_sales_integrations.models.graphql_queries import (PUBLISH_PRODUCT, UNPUBLISH_PRODUCT, GET_SPECIFIC_PRODUCT_DATA)
from odoo.addons.valutoria_online_sales_integrations.models.misc import convert_shopify_datetime_to_utc


class ShopifySalesChannelsWizard(models.TransientModel):
    _name = "shopify.sales.channels.wizard"
    _description = "Publish/Unpublish Product Publications Wizard"

    shopify_sales_channel_ids = fields.Many2many(
        comodel_name="shopify.sales.channels.ts",
        string="Sales Channels",
        relation="shopify_sales_channels_wizard_rel",
        help="Select the Shopify sales channels where this product should be published or unpublished."
    )

    def action_manage_shopify_sales_channels(self):
        """
        Task: T4887 - Migrate Shopify REST API to Graphql API
        Publishes or unpublishes a Shopify product based on context flags (indicating whether the product should be published or unpublished),
        then updates the local listing with the latest publish date, update date, and publication scope from Shopify.
        Raises:
            MarketplaceException: If the GraphQL query fails to publish/unpublish product or any error occurs during the API request.
        """
        active_id = self.env.context.get('active_record_id')
        mk_listing = self.env['mk.listing'].browse(active_id)
        product_id = mk_listing.mk_id
        mk_instance_id = mk_listing.mk_instance_id
        try:
            if mk_instance_id.state == 'confirmed':
                mk_instance_id.connection_to_shopify()
                sales_channels_ids = self.shopify_sales_channel_ids.mapped('sales_channel_id')

                # Prepare variables for query
                input_list = [{"publicationId": f"gid://shopify/Publication/{sales_channel_id}"} for sales_channel_id in sales_channels_ids]
                variables = {"productId": f"gid://shopify/Product/{product_id}", "input": input_list}

                # publish/unpublish product
                if self.env.context.get("publish_shopify_product", False):
                    mk_instance_id.execute_graphql_query(PUBLISH_PRODUCT, variables=variables)

                elif self.env.context.get("unpublish_shopify_product", False):
                    mk_instance_id.execute_graphql_query(UNPUBLISH_PRODUCT, variables=variables)

                # Fetch updated product data
                variables = {"productId": f"gid://shopify/Product/{product_id}"}
                res = mk_instance_id.execute_graphql_query(GET_SPECIFIC_PRODUCT_DATA, variables)
                result_dict = res.get('data', {}).get('product', {}) if isinstance(res, dict) else {}
                if result_dict:
                    updated_at = convert_shopify_datetime_to_utc(result_dict.get('updatedAt', ""))
                    shopify_sales_channel_ids, shopify_sales_channel_ids_list = mk_listing.get_shopify_sales_channels(result_dict.get('resourcePublications', {}))
                    listing_vals = {
                        'listing_update_date': updated_at,
                    }
                    shopify_sales_channel_ids and listing_vals.update(shopify_sales_channel_ids)

                    is_published = mk_listing.shopify_check_is_listing_published(shopify_sales_channel_ids_list)
                    listing_vals.update({'is_published': is_published})

                    # Update the listing with updated values
                    mk_listing.write(listing_vals)
        except Exception as e:
            raise MarketplaceException(_(f"Failed to publish/unpublish product on Shopify: {e}"))
