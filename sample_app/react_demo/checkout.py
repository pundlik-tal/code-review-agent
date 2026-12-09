from sample_app.react_demo.pricing import apply_tax


def checkout_total(cart):
    subtotal = sum(item["price"] * item["qty"] for item in cart)
    return apply_tax(subtotal)
