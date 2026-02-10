import json
import logging
import re
import traceback

import dateutil
from pytz import timezone

_logger = logging.getLogger("Teqstars:Shopify")


def convert_shopify_datetime_to_utc(datetime):
    converted_datetime = ""
    if datetime:
        datetime = dateutil.parser.parse(datetime)
        converted_datetime = datetime.astimezone(timezone('UTC')).strftime('%Y-%m-%d %H:%M:%S')
    return converted_datetime or False


def log_traceback_for_exception():
    _logger.error(traceback.format_exc())


def extract_numeric_id(gid):
    """
    Given a Shopify GID like:
        'gid://shopify/Product/8133669617876'
        'gid://shopify/ProductVariant/45642651959508'
    returns the trailing numeric ID as an integer.

    If the GID is malformed or missing, returns None.
    """
    if not isinstance(gid, str):
        return None
    match = re.search(r'/([^/]+)$', gid)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def process_response(response):
    """
    Include the page information in response.
    """

    # Function to process and format the GraphQL response dynamically
    def traverse_json(data):
        if isinstance(data, dict):
            if 'edges' in data:
                nodes = [traverse_json(edge['node']) for edge in data['edges']]
                if 'pageInfo' in data:
                    return nodes + [{'pageInfo': data['pageInfo']}]
                return nodes

            result = {}
            for key, value in data.items():
                if isinstance(value, (dict, list)):
                    result[key] = traverse_json(value)
                else:
                    result[key] = value
            return result
        elif isinstance(data, list):
            return [traverse_json(item) for item in data]
        else:
            return data

    return traverse_json(json.loads(response))
