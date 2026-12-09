PRODUCTS = {
    "A1": {"name": "Keyboard", "price": 40.0},
    "B2": {"name": "Mouse", "price": 15.0},
}


class UnknownProduct(Exception):
    pass


def find_product(sku):
    """Return the product for a SKU, or None if there is none."""
    return PRODUCTS.get(sku)
