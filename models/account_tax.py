from odoo import models, api


class AccountTax(models.Model):
    _inherit = 'account.tax'

    @api.model
    def _get_tax_totals_summary(self, base_lines, currency, company, cash_rounding=None):
        """
        Set Shopify Discount Line for Invoice total.
        """
        for base_line in base_lines:
            record = base_line.get('record', False)
            if record and record._name == 'account.move.line':
                shopify_discount_amount = len(record.sale_line_ids) == 1 and record.sale_line_ids.shopify_discount_amount or False
                shopify_discount_amount and base_line.update({'shopify_discount_amount': shopify_discount_amount / record.sale_line_ids.product_uom_qty})
        res = super(AccountTax, self)._get_tax_totals_summary(base_lines, currency, company, cash_rounding=cash_rounding)
        return res

    def _prepare_base_line_for_taxes_computation(self, record, **kwargs):
        """
        Set Shopify Discount Line for Invoice total.
        """
        res = super()._prepare_base_line_for_taxes_computation(record, **kwargs)
        record = res.get('record', False)
        if isinstance(record, models.Model) and record._name == 'account.move.line':
            if len(record.sale_line_ids) == 1 and record.sale_line_ids.discount:
                shopify_discount_amount = record.sale_line_ids.shopify_discount_amount or 0.0
                product_uom_qty = record.sale_line_ids.product_uom_qty
                if product_uom_qty:
                    res['shopify_discount_amount'] = shopify_discount_amount / product_uom_qty
                else:
                    res['shopify_discount_amount'] = 0.0
        return res

    @api.model
    def _add_tax_details_in_base_line(self, base_line, company, rounding_method=None):
        """
        Override this method to pass shopify_discount_amount
        """
        price_unit_after_discount = base_line['price_unit'] * (1 - (base_line['discount'] / 100.0))
        if base_line.get('shopify_discount_amount', False):
            price_unit_after_discount = base_line['price_unit'] - base_line.get('shopify_discount_amount')
        taxes_computation = base_line['tax_ids']._get_tax_details(
            price_unit=price_unit_after_discount,
            quantity=base_line['quantity'],
            precision_rounding=base_line['currency_id'].rounding,
            rounding_method=rounding_method or company.tax_calculation_rounding_method,
            product=base_line['product_id'],
            special_mode=base_line['special_mode'],
        )
        rate = base_line['rate']
        tax_details = base_line['tax_details'] = {
            'raw_total_excluded_currency': taxes_computation['total_excluded'],
            'raw_total_excluded': taxes_computation['total_excluded'] / rate if rate else 0.0,
            'raw_total_included_currency': taxes_computation['total_included'],
            'raw_total_included': taxes_computation['total_included'] / rate if rate else 0.0,
            'taxes_data': [],
        }
        if company.tax_calculation_rounding_method == 'round_per_line':
            tax_details['raw_total_excluded'] = company.currency_id.round(tax_details['raw_total_excluded'])
            tax_details['raw_total_included'] = company.currency_id.round(tax_details['raw_total_included'])
        for tax_data in taxes_computation['taxes_data']:
            tax_amount = tax_data['tax_amount'] / rate if rate else 0.0
            base_amount = tax_data['base_amount'] / rate if rate else 0.0
            if company.tax_calculation_rounding_method == 'round_per_line':
                tax_amount = company.currency_id.round(tax_amount)
                base_amount = company.currency_id.round(base_amount)
            tax_details['taxes_data'].append({
                **tax_data,
                'raw_tax_amount_currency': tax_data['tax_amount'],
                'raw_tax_amount': tax_amount,
                'raw_base_amount_currency': tax_data['base_amount'],
                'raw_base_amount': base_amount,
            })
