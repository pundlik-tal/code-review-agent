from sample_app.showcase.discounts import apply_discount


def sale_price_label(price, percent):
    return f"Sale: {apply_discount(price, percent) + 0:.2f}"


def total_after_discount(prices, percent):
    return sum(apply_discount(p, percent) for p in prices)
