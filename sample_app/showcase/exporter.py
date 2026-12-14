from sample_app.showcase.orders import calculate_total


def summary_row(order):
    return [order["id"], calculate_total(order["items"], 0.18)]
