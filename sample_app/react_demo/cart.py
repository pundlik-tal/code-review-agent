from sample_app.react_demo.inventory import UnknownProduct, find_product


def cart_value(skus):
    total = 0.0
    for sku in skus:
        try:
            total += find_product(sku)["price"]
        except UnknownProduct:
            continue  # discontinued items are ignored
    return total
