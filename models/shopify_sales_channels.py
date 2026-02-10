from odoo import models, fields, _
from odoo.addons.valutoria_online_sales_integrations.models.exceptions import MarketplaceException
from odoo.addons.valutoria_online_sales_integrations.models.graphql_queries import GET_ALL_PRODUCT_PUBLICATIONS
from odoo.addons.valutoria_online_sales_integrations.models.misc import extract_numeric_id


class ShopifySalesChannels(models.Model):
    _name = "shopify.sales.channels.ts"
    _description = "Shopify Sales Channels"

    name = fields.Char("Name", required=True)
    sales_channel_id = fields.Char("Sales Channel ID", required=True)

    def import_shopify_sales_channels(self, mk_instance_id):
        """
        Task: T4887 - Migrate Shopify REST API to Graphql API
        This method will import all publications(sales channel) from shopify to 'shopify.sales.channels.ts' model.
        Args:
            mk_instance_id (record): Recordset of mk.instance model.
        Raises:
            MarketplaceException: If the GraphQL query fails or any error occurs during the API request.
        """
        try:
            res = mk_instance_id.execute_graphql_query(GET_ALL_PRODUCT_PUBLICATIONS)
            if res:
                sales_channels = res.get("data", {}) and res.get("data", {}).get("catalogs", [])
                for channel in sales_channels:
                    sales_channel_id = str(extract_numeric_id(channel.get('publication', {}).get('id', '')))
                    channel_nodes = channel.get('publication', {}).get('catalog', {}).get('apps', {}).get('nodes', [])
                    channel_name = channel_nodes and channel_nodes[0].get('title', '')
                    existing_publication = self.search([("sales_channel_id", "=", sales_channel_id)], limit=1)
                    if not existing_publication and channel_name:
                        self.create({
                            "name": channel_name or '',
                            "sales_channel_id": sales_channel_id,
                        })
        except Exception as e:
            raise MarketplaceException(_(f"Error while importing the shopify sales channel: {e}"))
