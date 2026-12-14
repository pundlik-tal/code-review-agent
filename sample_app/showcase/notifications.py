from sample_app.showcase.orders import get_customer


def order_email(customer_id, order_id):
    customer = get_customer(customer_id)
    return customer["email"], f"Your order {order_id} is confirmed, {customer['name']}."
