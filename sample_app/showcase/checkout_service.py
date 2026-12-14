from sample_app.showcase.orders import calculate_total


def can_checkout(items, wallet_balance):
    return calculate_total(items, 0.18) <= wallet_balance


def amount_to_charge(items):
    return calculate_total(items, 0.18) * 100
