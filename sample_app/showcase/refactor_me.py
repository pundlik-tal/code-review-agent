def label(name, qty):
    if qty == 0:
        return name + ": out of stock"
    else:
        return name + ": " + str(qty) + " left"
