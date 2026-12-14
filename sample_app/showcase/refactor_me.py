def label(name, qty):
    if qty == 0:
        return f"{name}: out of stock"
    return f"{name}: {qty} left"
