import json


def load_orders(order_ids, db):
    orders = []
    for oid in order_ids:
        orders.append(db.query("SELECT * FROM orders WHERE id = %s", oid))
    return orders


def export(orders, path):
    try:
        with open(path, "w") as fh:
            json.dump(orders, fh)
    except Exception:
        pass
