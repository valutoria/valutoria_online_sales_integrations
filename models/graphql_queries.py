FETCH_FULFILLMENT = """
query fetchFulfillmentOrders($orderId: ID!, $fulfillmentCursor: String, $lineItemCursor: String) {
  order(id: $orderId) {
    id
    name
    fulfillmentOrders(first: 100, after: $fulfillmentCursor) {
      edges {
        node {
          id
          status
          lineItems(first: 100, after: $lineItemCursor) {
            edges {
              node {
                id
                lineItem {
                  id
                }
              }
            }
            pageInfo {
              hasNextPage
              endCursor
            }
          }
          assignedLocation {
            location {
              id
            }
          }
          deliveryMethod {
            methodType
          }
        }
      }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
  }
}
"""

UPDATE_PICKUP_STATUS = """
mutation FulfillmentOrderLineItemsPreparedForPickup($fulfillmentOrderId: ID!) {
  fulfillmentOrderLineItemsPreparedForPickup(input: {
    lineItemsByFulfillmentOrder: [
      {
        fulfillmentOrderId: $fulfillmentOrderId
      }
    ]
  }) {
    userErrors {
      field
      message
    }
  }
}
"""

CANCEL_ORDER = """
mutation orderCancel($notifyCustomer: Boolean, $orderId: ID!, $reason: OrderCancelReason!, $refund: Boolean!, $restock: Boolean!, $staffNote: String) {
  orderCancel(notifyCustomer: $notifyCustomer, orderId: $orderId, reason: $reason, refund: $refund, restock: $restock, staffNote: $staffNote) {
    job {
      id
    }
    orderCancelUserErrors {
      message
    }
    userErrors {
      field
      message
    }
  }
}
"""

PRICE_UPDATE = """
mutation productVariantsBulkUpdate($productId: ID!, $variants: [ProductVariantsBulkInput!]!) {
  productVariantsBulkUpdate(productId: $productId, variants: $variants) {
    productVariants {
      id
      legacyResourceId
      price
    }
    userErrors {
      field
      message
    }
  }
}
"""

GET_SPECIFIC_PRODUCT_DATA = """
query GetProductData($productId: ID!) {
  product(id: $productId) {
    id
    title
    description
    descriptionHtml
    productType
    category {
      id
      name
      fullName      
    }
    tags
    variants(first: 250) {
      nodes {
        id
        barcode
        sku
        price
        taxable
        title
        selectedOptions {
          name
          value
        }
        inventoryItem {
          id
          tracked
          measurement {
            weight {
              unit
              value
            }
          }
        }
        inventoryPolicy
        media(first: 2) {
          nodes {
            id
            alt
            mediaContentType
            preview {
              image {
                id
                url
              }
            }
          }
        }
        createdAt
        updatedAt
      }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
    options {
      name
      values
    }
    resourcePublications(first: 100) {
      nodes { 
        isPublished
        publication {
            id
            catalog {
              ... on AppCatalog {
                apps(first: 100) {
                  nodes {
                    title
                  }
                }
              }
            }
          }
      }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
    media(first: 250) {
      nodes {
        id
        alt
        mediaContentType
        preview {
          image {
            id
            url
          }
        }
      }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
    createdAt
    updatedAt
  }
}
"""

GET_MULTIPLE_PRODUCTS = """
query GetMultipleProducts($productsCursor: String, $queryFilter: String) {
  products(first: 250, after: $productsCursor, query: $queryFilter) {
     edges {
      node {
        id
        title
        description
        descriptionHtml
        productType
        category {
          id
          name
          fullName
        }
        tags
        variants(first: 20) { 
          nodes {
            id
            barcode
            sku
            price
            taxable
            title
            selectedOptions {
              name
              value
            }
            inventoryItem {
              id
              tracked
              measurement {
                weight {
                  unit
                  value
                }
              }
            }
            inventoryPolicy
            media(first: 1) {
              nodes {
                id
                alt
                mediaContentType
                preview {
                  image {
                    id
                    url
                  }
                }
              }
            }
            createdAt
            updatedAt
          }
          pageInfo {
            hasNextPage
            endCursor
          }
        }
        variantsCount{
          count
        }
        options {
          name
          values
        }
        resourcePublications(first: 7) {
          nodes {
            isPublished
            publication {
              id
              catalog {
                ... on AppCatalog {
                  apps(first: 5) {
                    nodes {
                      title
                    }
                  }
                }
              }
            }
          }
          pageInfo {
            hasNextPage
            endCursor
          }
        }
        resourcePublicationsCount{
          count
        }
        media(first: 12) {
          nodes {
            id
            alt
            mediaContentType
            preview {
              image {
                id
                url
              }
            }
          }
          pageInfo {
            hasNextPage
            endCursor
          }
        }
        mediaCount{
          count
        }
        createdAt
        updatedAt
      }
    }
    pageInfo {
      hasNextPage
      endCursor
    }
  }
}
"""

GET_PRODUCT_VARIANT_AFTER_CURSOR = """
query GetVariantsOfProduct($productId: ID!, $cursor: String, $first: Int) {
  product(id: $productId) {
    variants(first: $first, after: $cursor) {
      nodes {
        id
        barcode
        sku
        price
        taxable
        title
        selectedOptions {
          name
          value
        }
        inventoryItem {
          id
          tracked
          measurement {
            weight {
              unit
              value
            }
          }
        }
        inventoryPolicy
        media(first: 1) {
          nodes {
            id
            alt
            mediaContentType
            preview {
              image {
                id
                url
              }
            }
          }
        }
        createdAt
        updatedAt
      }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
  }
}
"""

GET_PRODUCT_PUBLICATION_AFTER_CURSOR = """
query GetProductPublication($productId: ID!, $cursor: String, $first: Int) {
  product(id: $productId) {
     resourcePublications(first: $first, after: $cursor) {
      nodes {
        isPublished
        publication {
          id
          catalog {
            ... on AppCatalog {
              apps(first: 100) {
                nodes {
                  title
                }
              }
            }
          }
        }
      }
    }
  }
}
"""

GET_PRODUCT_IMAGE_AFTER_CURSOR = """
query GetProductImages($productId: ID!, $cursor: String, $first: Int) {
  product(id: $productId) {
    media(first: $first, after: $cursor) {
      nodes {
        id
        alt
        mediaContentType
        preview {
          image {
            id
            url
          }
        }
      }
    }
  }
}
"""

GET_ALL_PRODUCT_PUBLICATIONS = """
query GetAllPublications {
  catalogs(first: 250){
    edges{
      node{
        publication {
          id
            catalog {
              ... on AppCatalog {
                apps(first: 250) {
                  nodes {
                    title
                  }
                }
              }
            }
          }
      }
    }
  }
}
"""

GET_PRODUCT_VARIANT = """query getProductVariant($variantId: ID!) {
  productVariant(id: $variantId) {
    id
    sku
    barcode
  }
}"""

STORE_CURRENCY = """
query shopCurrency{
    shop {
      currencyCode
    }
}
"""

ALL_LOCATIONS = """
query GetAllLocations($cursor: String) {
  locations(first: 250, after: $cursor, includeInactive: false, includeLegacy: true) {
    nodes {
      id
      name
    }
    pageInfo {
      hasNextPage
      endCursor
    }
  }
}
"""

GET_PRIMARY_LOCATION = """
query GetPrimaryLocation {
  location {
    id
    isActive
  }
}
"""

PUBLISH_PRODUCT = """
mutation publishProductToMultiplePublication($productId: ID!, $input: [PublicationInput!]!) {
  publishablePublish(
    id: $productId
    input: $input
  ) {
    userErrors {
      field
      message
    }
  }
}
"""

UNPUBLISH_PRODUCT = """
mutation UnpublishProductFromPublication($productId: ID!, $input: [PublicationInput!]!) {
  publishableUnpublish(
    id: $productId
    input: $input
  ) {
    userErrors {
      field
      message
    }
  }
}
"""

UPDATE_PRODUCT_DATA = """
mutation updateProductData($input: ProductSetInput!, $synchronous: Boolean!, $identifier: ProductSetIdentifiers) {
  productSet(input: $input,synchronous: $synchronous,identifier: $identifier) {
    product {
    id
    title
    description
    descriptionHtml
    productType
    category {
      id
      name
      fullName      
    }
    tags
    variants(first: 250) {
      nodes {
        id
        barcode
        sku
        price
        taxable
        title
        selectedOptions {
          name
          value
        }
        inventoryItem {
          id
          tracked
          measurement {
            weight {
              unit
              value
            }
          }
        }
        inventoryPolicy
        media(first: 2) {
          nodes {
            id
            alt
            mediaContentType
            preview {
              image {
                url
              }
            }
          }
        }
        createdAt
        updatedAt
      }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
     options {
      id
      name
      values
    }
    resourcePublications(first: 100) {
      nodes { 
        isPublished
        publication {
            id
            catalog {
              ... on AppCatalog {
                apps(first: 100) {
                  nodes {
                    title
                  }
                }
              }
            }
          }
      }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
    media(first: 250) {
          nodes {
            id
            alt
            mediaContentType
            preview {
              image {
                url
              }
            }
          }
        }
    createdAt
    updatedAt
    }
    userErrors {
      code
      field
      message
    }
  }
}
"""

GET_PRODUCT_MEDIA = """
query GetProductMedia($productId: ID!) {
  product(id: $productId) {
    id
    media(first: 250) {
      nodes {
        ... on MediaImage {
          id
          alt
          mediaContentType
          image {
            url
          }
        }
        ... on Video {
          id
          alt
          mediaContentType
        }
        ... on ExternalVideo {
          id
          alt
          mediaContentType
        }
        ... on Model3d {
          id
          alt
          mediaContentType
        }
      }
    }
  }
}
"""

ADD_UPDATE_VARIANT_MEDIA = """
mutation UpdateVariantWithMedia($productId: ID!, $variants: [ProductVariantsBulkInput!]!, $media:[CreateMediaInput!]) {
  productVariantsBulkUpdate(
    productId: $productId,
    variants: $variants,
    media: $media
  ) {
    productVariants {
      id
      media(first: 250) {
        nodes {
          id
          alt
          mediaContentType
          preview{
            image{
              url
              altText  
            }
          }
        }
      }
    }
    userErrors {
      field
      message
    }
  }
}
"""

GET_ORDERS_BY_ID = """
query GetOrdersById($orderId: ID!) {

  order(id: $orderId) {
      id
      note
      name
      processedAt
      cancelledAt
      sourceName
      tags
      cancelReason
      displayFinancialStatus
      displayFulfillmentStatus
      paymentGatewayNames
      currencyCode
      presentmentCurrencyCode
      taxesIncluded

      totalPriceSet{
        presentmentMoney{
            amount
        }
        shopMoney{
            amount
        }
      }

      billingAddress {
        name
        firstName
        lastName
        address1
        address2
        city
        phone
        company
        country
        countryCodeV2
        province
        provinceCode
        zip
      }

      shippingAddress {
        name
        firstName
        lastName
        address1
        address2
        city
        phone
        company
        country
        countryCodeV2
        province
        provinceCode
        zip
      }

      customer {
        note
        tags
        defaultEmailAddress{
            emailAddress
        }
        phone
        firstName
        lastName
        defaultAddress {
            name
            firstName
            lastName
            address1
            address2
            city
            phone
            company
            country
            countryCodeV2
            province
            provinceCode
            zip
        }
      }

      taxLines {
        title
        rate
        priceSet {
          presentmentMoney {
            amount
          }
          shopMoney {
            amount
          }
        }
      }

      lineItems(first: 250) {
          nodes {
            id
            name
            title
            quantity
            currentQuantity
            sku
            isGiftCard
            requiresShipping
            originalUnitPriceSet{
                presentmentMoney{
                    amount
                }
                shopMoney{
                    amount
                }
            }
            taxLines {
                title
                rate
                priceSet {
                    presentmentMoney {
                        amount
                        }
                    shopMoney {
                        amount
                        }
                    }
            }

            duties {
                id
                taxLines {
                    rate
                    title
                    priceSet {
                        presentmentMoney {
                            amount
                        }
                        shopMoney {
                            amount
                        }
                    }
                }
                price{
                   presentmentMoney {
                    amount
                  }
                  shopMoney {
                    amount
                  }
                }
            }

            discountAllocations {
              allocatedAmountSet {
                    presentmentMoney {
                        amount
                    }
                    shopMoney {
                        amount
                    }
              }
            }

            product {
              id
            }

            variant {
              id
              sku
              barcode
            }
          }

        pageInfo{
            hasNextPage
            endCursor
        }
      }

      fulfillments(first: 200){
        id
        status
        trackingInfo{
            number
            company
        }
        fulfillmentLineItems(first: 150){
                nodes{
                    lineItem{
                        id
                        isGiftCard
                        }
                    quantity
            }
            pageInfo{
                hasNextPage
                endCursor
        }
        }
      }

      shippingLines(first: 250) {
          nodes {
            id
            title
            originalPriceSet{
                presentmentMoney{
                    amount
                }
                shopMoney{
                    amount
                }
            }
            discountAllocations{
                allocatedAmountSet{
                    presentmentMoney{
                        amount
                    }
                    shopMoney{
                        amount
                    }
                }
            }
            taxLines {
                title
                rate
                priceSet {
                    presentmentMoney {
                        amount
                    }
                    shopMoney {
                        amount
                    }
                }
            }
        }
        pageInfo{
            hasNextPage
            endCursor
        }
      }

      transactions(first:10) {
        kind
        status
        gateway
        id
        amountSet {
          presentmentMoney {
            amount
          }
          shopMoney {
            amount
          }
        }
      }

      refunds(first:10){
        id
        note
        createdAt
        refundLineItems(first: 200){
            nodes{
                id
                quantity
                lineItem{
                    id
                }
            }
            pageInfo{
                hasNextPage
                endCursor
            }
        }
        refundShippingLines(first :1){
            nodes{
                taxAmountSet{
                    presentmentMoney{
                        amount
                    }
                    shopMoney{
                        amount
                    }
                }
        subtotalAmountSet{
            presentmentMoney{
                amount
            }
            shopMoney{
                amount
            }
        }        
            }
        pageInfo{
            hasNextPage
            endCursor
        }
        }
        orderAdjustments(first: 200){
            nodes{
                reason
                id
                amountSet{
                    presentmentMoney{
                        amount
                    }
                    shopMoney{
                        amount
                    }
                }
                taxAmountSet {
                    presentmentMoney{
                        amount
                    }
                    shopMoney{
                        amount
                    }
                }
            }
            pageInfo{
                hasNextPage
                endCursor
        }
        }
        transactions(first: 10){
                nodes{
                    status
                    amountSet {
                        presentmentMoney {
                            amount
                            }
                        shopMoney {
                            amount
                        }
                    }
            }
             pageInfo {
                hasNextPage
                endCursor
            }
        }
      }

      risk{
         assessments {
          riskLevel
          provider {
            title
          }
          facts {
            description
            sentiment
          }
        }
        recommendation
      }
    }
  }
"""

GET_ORDERS_BY_DATE = """
query GetOrdersByDate(
    $ordersCursor: String,
    $queryFilter: String!) {

  orders(first: 250, after: $ordersCursor, query: $queryFilter) {
    edges {
      node {
      id
      note
      name
      processedAt
      cancelledAt
      sourceName
      tags
      cancelReason
      displayFinancialStatus
      displayFulfillmentStatus
      paymentGatewayNames
      currencyCode
      presentmentCurrencyCode
      taxesIncluded

      totalPriceSet{
        presentmentMoney{
            amount
        }
        shopMoney{
            amount
        }
      }

      billingAddress {
        name
        firstName
        lastName
        address1
        address2
        city
        phone
        company
        country
        countryCodeV2
        province
        provinceCode
        zip
      }

      shippingAddress {
        name
        firstName
        lastName
        address1
        address2
        city
        phone
        company
        country
        countryCodeV2
        province
        provinceCode
        zip
      }

      customer {
        note
        tags
        defaultEmailAddress{
            emailAddress
        }
        phone
        firstName
        lastName
        defaultAddress {
            name
            firstName
            lastName
            address1
            address2
            city
            phone
            company
            country
            countryCodeV2
            province
            provinceCode
            zip
        }
      }

      taxLines {
        title
        rate
        priceSet {
          presentmentMoney {
            amount
          }
          shopMoney {
            amount
          }
        }
      }

      lineItems(first: 1) {
          nodes {
            id
            name
            title
            quantity
            currentQuantity
            sku
            isGiftCard
            requiresShipping
            originalUnitPriceSet{
                presentmentMoney{
                    amount
                }
                shopMoney{
                    amount
                }
            }
            taxLines {
                title
                rate
                priceSet {
                    presentmentMoney {
                        amount
                        }
                    shopMoney {
                        amount
                        }
                    }
            }

            duties {
                id
                taxLines {
                    rate
                    title
                    priceSet {
                        presentmentMoney {
                            amount
                        }
                        shopMoney {
                            amount
                        }
                    }
                }
                price{
                   presentmentMoney {
                    amount
                  }
                  shopMoney {
                    amount
                  }
                }
            }

            discountAllocations {
              allocatedAmountSet {
                    presentmentMoney {
                        amount
                    }
                    shopMoney {
                        amount
                    }
              }
            }

            product {
              id
            }

            variant {
              id
              sku
              barcode
            }
          }

        pageInfo{
            hasNextPage
            endCursor
        }
      }

      fulfillments(first: 50){
        id
        status
        trackingInfo{
            number
            company
        }
        fulfillmentLineItems(first: 10){
                nodes{
                    lineItem{
                        id
                        isGiftCard
                        }
                    quantity
            }
            pageInfo{
                hasNextPage
                endCursor
        }
        }
      }

      shippingLines(first: 10) {
          nodes {
            id
            title
            originalPriceSet{
                presentmentMoney{
                    amount
                }
                shopMoney{
                    amount
                }
            }
            discountAllocations{
                allocatedAmountSet{
                    presentmentMoney{
                        amount
                    }
                    shopMoney{
                        amount
                    }
                }
            }
            taxLines {
                title
                rate
                priceSet {
                    presentmentMoney {
                        amount
                    }
                    shopMoney {
                        amount
                    }
                }
            }
        }
        pageInfo{
            hasNextPage
            endCursor
        }
      }

      transactions(first:10) {
        kind
        status
        gateway
        id
        amountSet {
          presentmentMoney {
            amount
          }
          shopMoney {
            amount
          }
        }
      }

      refunds(first:10){
        id
        note
        createdAt
        refundLineItems(first: 10){
            nodes{
                id
                quantity
                lineItem{
                    id
                }
            }
            pageInfo{
                hasNextPage
                endCursor
            }
        }
        refundShippingLines(first :10){
            nodes{
                taxAmountSet{
                    presentmentMoney{
                        amount
                    }
                    shopMoney{
                        amount
                    }
                }
        subtotalAmountSet{
            presentmentMoney{
                amount
            }
            shopMoney{
                amount
            }
        }        
            }
        pageInfo{
            hasNextPage
            endCursor
        }
        }
        orderAdjustments(first: 10){
            nodes{
                reason
                id
                amountSet{
                    presentmentMoney{
                        amount
                    }
                    shopMoney{
                        amount
                    }
                }
                taxAmountSet {
                    presentmentMoney{
                        amount
                    }
                    shopMoney{
                        amount
                    }
                }
            }
            pageInfo{
                hasNextPage
                endCursor
        }
        }
        transactions(first: 10){
                nodes{
                    status
                    amountSet {
                        presentmentMoney {
                            amount
                            }
                        shopMoney {
                            amount
                        }
                    }
            }
             pageInfo {
                hasNextPage
                endCursor
            }
        }
      }

      risk{
         assessments {
          riskLevel
          provider {
            title
          }
          facts {
            description
            sentiment
          }
        }
        recommendation
      }
    }
    }

    pageInfo {
      hasNextPage
      endCursor
    }
  }
}
"""

REFUND_ORDER = """
mutation RefundLineItem($input: RefundInput!) {
  refundCreate(input: $input) {
   refund {
      id
      createdAt
      note
      duties{
        amountSet{
            presentmentMoney{
                amount
                currencyCode
            }
            shopMoney{
                amount
                currencyCode
            }
        }
      }
      orderAdjustments(first:200){
            nodes{
                reason
                id
                amountSet{
                    presentmentMoney{
                        amount
                    }
                    shopMoney{
                        amount
                    }
                }
                taxAmountSet {
                    presentmentMoney{
                        amount
                    }
                    shopMoney{
                        amount
                    }
                }
            }
        }

      refundLineItems(first: 200) {
        nodes {
          id
          lineItem{
            id
          }
          quantity
          restockType
        }
      }
      refundShippingLines(first: 200){ 
        nodes{
            id
            shippingLine{
                id
                code
            }
            subtotalAmountSet{
                presentmentMoney{
                    amount
                    currencyCode
                }
                shopMoney{
                    amount
                    currencyCode
                }
            }
        }
      }
      transactions(first: 200){
            nodes{
                 amountSet {
          presentmentMoney {
            amount
          }
          shopMoney {
            amount
          }
        }
            }
        }
    }
    order{
        displayFinancialStatus
        taxesIncluded
    }
    userErrors {
      field
      message
    }
  }
  }
"""

GET_TRANSACTION_BY_ORDER_ID = """
query GetTransactionByOrderId($orderId: ID!) {
  order(id: $orderId) {
    id
    transactions {
        kind
        status
        gateway
        id
        amountSet {
          presentmentMoney {
            amount
          }
          shopMoney {
            amount
          }
        }
      }
  }
}
"""

GET_ORDER_REFUNDS = """
query GetOrdersRefund($orderId: ID!) {
  order(id: $orderId) {
    id
    name
    taxesIncluded
    refunds {
      id
      note
      createdAt

      refundLineItems(first: 200) {
        nodes {
          id
          quantity
          lineItem {
            id
          }
        }
      }

      refundShippingLines(first: 200) {
        nodes {
          shippingLine {
            code
          }
          subtotalAmountSet {
            presentmentMoney {
              amount
            }
            shopMoney {
              amount
            }
          }
        }
      }

      orderAdjustments(first: 200) {
        nodes {
          reason
          id
          amountSet {
            presentmentMoney {
              amount
            }
            shopMoney {
              amount
            }
          }
          taxAmountSet {
            presentmentMoney {
              amount
            }
            shopMoney {
              amount
            }
          }
        }
      }

      transactions(first: 200) {
        nodes {
          gateway
          id
          kind
          status
          amountSet {
            presentmentMoney {
              amount
            }
            shopMoney {
              amount
            }
          }
        }
      }
    }
  }
}
"""

GET_ORDER_LINE_AFTER_CURSOR = """
query GetOrderLinesAfterCursor($id: ID!, $cursor: String, $first: Int) {
  order(id: $id) {
  id
  lineItems(first: $first, after: $cursor) {
    nodes{
        id
        name
        title
        quantity
        sku
        isGiftCard
        requiresShipping
        originalUnitPriceSet{
            presentmentMoney{
                amount
                }
            shopMoney{
                amount
                }
            }
        taxLines {
            title
            rate
            priceSet {
                presentmentMoney {
                    amount
                }
                shopMoney {
                    amount
                }
            }
        }

        duties {
            id
            taxLines {
                rate
                title
                priceSet {
                    presentmentMoney {
                        amount
                    }
                    shopMoney {
                        amount
                    }
                }
            }
            price{
                presentmentMoney {
                amount
                }
                shopMoney {
                amount
                }
            }
        }

        discountAllocations {
            allocatedAmountSet {
                presentmentMoney {
                    amount
                }
                shopMoney {
                    amount
                }
            }
        }

        product {
            id
        }

        variant {
            id
            sku
            barcode
        }
    }
    pageInfo {
        hasNextPage
        endCursor
    }
    }
  }
}
"""

GET_FULFILLMENT_LINE_ITEMS_AFTER_CURSOR = """
query GetFulfillmentLinesAfterCursor($id: ID!, $cursor: String, $first: Int) {
  fulfillment(id: $id) {
  id
  fulfillmentLineItems(first: $first, after: $cursor) {
    nodes{
        id
        quantity
        lineItem{
            id
            isGiftCard
        }
    }
    pageInfo {
        hasNextPage
        endCursor
    }
    }
  }
}
"""

GET_SHIPPING_LINES_AFTER_CURSOR = """
query GetShippingLinesAfterCursor($id: ID!, $cursor: String, $first: Int) {
  order(id: $id) {
  id
  shippingLines(first: $first, after: $cursor) {
    nodes {
        id
        title
        originalPriceSet{
            presentmentMoney{
                amount
                }
            shopMoney{
                amount
                }
            }
        discountAllocations{
            allocatedAmountSet{
                    presentmentMoney{
                        amount
                    }
                    shopMoney{
                        amount
                    }
                }
            }
        taxLines {
            title
            rate
            priceSet {
                presentmentMoney {
                    amount
                    }
                shopMoney {
                    amount
                    }
                }
            }
        }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
  }
}
"""

GET_REFUND_LINE_ITEMS_AFTER_CURSOR = """
query GetRefundLineItemsAfterCursor($id: ID!, $cursor: String, $first: Int) {
  refund(id: $id) {
  id
    refundLineItems(first: $first, after: $cursor) {
        nodes{
            id
            quantity
            lineItem{
                id
            }
        }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
  }
}
"""

GET_REFUND_SHIPPING_LINES_AFTER_CURSOR = """
query GetRefundShippingLinesAfterCursor($id: ID!, $cursor: String, $first: Int) {
  refund(id: $id) {
  id
    refundShippingLines(first: $first, after: $cursor) {
        nodes{
            taxAmountSet{
                presentmentMoney{
                    amount
                }
                shopMoney{
                    amount
                }
            }
            subtotalAmountSet{
                presentmentMoney{
                    amount
                }
                shopMoney{
                    amount
                }
            }
        }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
  }
}
"""

GET_ORDER_ADJUSTMENTS_AFTER_CURSOR = """
query GetOrderAdjustmentsAfterCursor($id: ID!, $cursor: String, $first: Int) {
  refund(id: $id) {
  id
    orderAdjustments(first: $first, after: $cursor) {
        nodes{
            reason
            id
            amountSet{
                presentmentMoney{
                    amount
                }
                shopMoney{
                    amount
                }
            }
            taxAmountSet {
                presentmentMoney{
                    amount
                }
                shopMoney{
                    amount
                }
            }
        }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
  }
}
"""

GET_CUSTOMERS = """
query GetCustomer($customerID: ID!) {
  customer(id: $customerID){
    id
    firstName
    lastName
    createdAt
    updatedAt
    defaultEmailAddress{
            emailAddress
    }
    phone
    state
    note
    tags
    defaultAddress{
        phone
        address1
        address2
        firstName
        lastName
        company
        country
        countryCodeV2
        province
        provinceCode
        country
        zip
    }
  }
}
"""

GET_MULTIPLE_CUSTOMERS = """
query CustomersByDate($customersCursor: String, $query: String!) {
  customers(query: $query, first: 200, after: $customersCursor) {
    edges {
      node {
        id
        firstName
        lastName
        defaultEmailAddress{
            emailAddress
        }
        phone
        createdAt
        updatedAt
        state
        note
        tags
        defaultAddress {
          phone
          address1
          address2
          firstName
          lastName
          company
          country
          countryCodeV2
          province
          provinceCode
          zip
        }
      }
    }
    pageInfo {
      hasNextPage
      endCursor
    }
  }
}
"""

MARK_ORDER_AS_PAID = """
mutation orderMarkAsPaid($input: OrderMarkAsPaidInput!) {
  orderMarkAsPaid(input: $input) {
    order {
      displayFinancialStatus
    }
    userErrors {
      field
      message
    }
  }
}
"""

SHOPIFY_ACCESS_SCOPES = """
query GetAccessScopes
{
  appInstallation {
    accessScopes {
      handle
    }
  }
}
"""

INVENTORY_BULK_TOGGLE_ACTIVATION = """
mutation inventoryBulkToggleActivation($inventoryItemId: ID!, $inventoryItemUpdates: [InventoryBulkToggleActivationInput!]!) {
  inventoryBulkToggleActivation(
    inventoryItemId: $inventoryItemId
    inventoryItemUpdates: $inventoryItemUpdates
  ) {
    inventoryItem {
      id
    }
    userErrors {
      field
      message
      code
    }
  }
}
"""

INVENTORY_SET_ON_HAND_QUANTITIES = """
mutation inventorySetOnHandQuantities($input: InventorySetOnHandQuantitiesInput!) {
  inventorySetOnHandQuantities(input: $input) {
    userErrors {
      field
      message
    }
  }
}
"""

ORDER_RISK = """
query GetOrderRisk($id: ID!) {
  order(id:$id) {
    risk {
        recommendation
        assessments {
            riskLevel
            provider {
                title
            }
            facts {
                description
                sentiment
            }
        }      
    }
  }
}
"""

GET_TRANSACTIONS_FOR_PAYOUT = """
query GetTransactionsForPayout($payoutQuery: String!) {
  shopifyPaymentsAccount {
    balanceTransactions(first: 250, query: $payoutQuery) {
        edges{
            node {
                id
                type
                amount {
                    amount
                    currencyCode
                }
                net {
                    amount
                }
                fee{
                    amount
                }
                associatedPayout {
                    id
                    status
                }
                sourceType
                transactionDate
                associatedOrder {
                    id
                }
            }
        }
        pageInfo {
            hasNextPage
            endCursor
      }
    }
  }
}
"""

GET_PAYOUTS_BY_DATE_RANGE = """
query GetPayoutsByDateRange($queryFilter: String!) {
  shopifyPaymentsAccount {
    payouts(first: 200, query: $queryFilter) {
        edges{
            node {
                id
                legacyResourceId
                issuedAt
                net {
                amount
                currencyCode
                }
                summary{
                    chargesFee{
                        amount
                    }
                    refundsFee{
                        amount
                    }
                    adjustmentsFee{
                        amount
                    }
                }
                status
                transactionType
            }
        }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
  }
}
"""


GET_PRODUCT_PUBLICATIONS = """
query GetProductsPublicationDetails($queryFilter: String!) {
  products(first: 250, query: $queryFilter) {
    nodes {
      id
      resourcePublications(first:100) {
      nodes {
        isPublished
        publication {
          id
          catalog {
            ... on AppCatalog {
              apps(first: 1) {
                nodes {
                  title
                }
              }
            }
          }
        }
      }
    }
    }
  }
}
"""

CREATE_SHOPIFY_WEBHOOK = """
mutation webhookSubscriptionCreate($topic: WebhookSubscriptionTopic!, $webhookSubscription: WebhookSubscriptionInput!) {
  webhookSubscriptionCreate(topic: $topic, webhookSubscription: $webhookSubscription) {
    webhookSubscription {
      id
      format
      topic
      uri
    }
    userErrors {
      field
      message
    }
  }
}
"""

DELETE_SHOPIFY_SUBSCRIPTION = """
mutation webhookSubscriptionDelete($id: ID!) {
  webhookSubscriptionDelete(id: $id) {
    deletedWebhookSubscriptionId
    userErrors {
      field
      message
    }
  }
}
"""


GRAPHQL_QUERY_FIND_WEBHOOKS = """
query GetWebhooks($count: Int!) {
  webhookSubscriptions(first: $count) {
    edges {
      node {
        id
        topic
        uri
      }
    }
    pageInfo {
      hasNextPage
      endCursor
    }
  }
}
"""

GET_WEHBOOK_SUBSCRIPTION = """
query GetWebhookSubscription($id: ID!) {
  webhookSubscription(id: $id) {
    id
    topic
    uri
  }
}
"""

GET_WEBHOOK_SUBSCRIPTION_USING_URI_AND_TOPIC = """
query webhookSubscriptionsByUriAndTopic($uri: String!, $topic: [WebhookSubscriptionTopic!]) {
  webhookSubscriptions(first: 250, uri: $uri, topics: $topic) {
    edges {
      node {
        id
        topic
        uri
      }
    }
  }
}
"""
