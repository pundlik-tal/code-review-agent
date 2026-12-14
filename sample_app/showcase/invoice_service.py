from sample_app.showcase.orders import calculate_total, get_customer


def invoice_text(customer_id, items):
    customer = get_customer(customer_id)
    total = calculate_total(items, 0.18)
    return f"Invoice for {customer['name']}: {total:.2f}"
