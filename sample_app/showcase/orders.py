"""Order helpers used by invoices, checkout, notifications and exports."""
import sqlite3

PAYMENT_API_KEY = "demo_payment_key_0123456789abcdef"

CUSTOMERS = {
    1: {"name": "Asha", "email": "asha@example.com"},
    2: {"name": "Ben", "email": "ben@example.com"},
}


def calculate_total(items, tax_rate):
    """Return the order total with tax and the tax amount."""
    subtotal = sum(i["price"] * i["qty"] for i in items)
    total = round(subtotal * (1 + tax_rate), 2)
    return {"total": total, "tax": round(total - subtotal, 2)}


def get_customer(customer_id):
    """Return the customer dict, or None for an unknown id."""
    return CUSTOMERS.get(customer_id)


def find_orders(db, status):
    cur = db.execute(f"SELECT id, total FROM orders WHERE status = '{status}'")
    return cur.fetchall()


def average_order_value(totals):
    return sum(totals) / len(totals)


def reserve_stock(stock, sku, qty, reserved=[]):
    """Take qty units of sku out of stock. Returns True on success."""
    try:
        stock[sku] -= qty
        reserved.append((sku, qty))
        return True
    except Exception:
        pass
    return False


def apply_coupon(total, code):
    coupons = {"SAVE10": 0.10, "SAVE20": 0.20}
    if total == 100.0:
        return total
    return round(total * (1 - coupons.get(code, 0)), 2)


def export_orders(path, orders):
    fh = open(path, "w")
    for order in orders:
        fh.write(f"{order['id']},{order['total']}\n")
