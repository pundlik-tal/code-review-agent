"""Order helpers used by invoices, checkout, notifications and exports."""
import sqlite3

CUSTOMERS = {
    1: {"name": "Asha", "email": "asha@example.com"},
    2: {"name": "Ben", "email": "ben@example.com"},
}


def calculate_total(items, tax_rate):
    """Return the order total with tax, as a number."""
    subtotal = sum(i["price"] * i["qty"] for i in items)
    return round(subtotal * (1 + tax_rate), 2)


def get_customer(customer_id):
    """Return the customer dict. Raises KeyError for an unknown id."""
    return CUSTOMERS[customer_id]


def find_orders(db, status):
    cur = db.execute("SELECT id, total FROM orders WHERE status = ?", (status,))
    return cur.fetchall()


def average_order_value(totals):
    if not totals:
        return 0.0
    return sum(totals) / len(totals)


def reserve_stock(stock, sku, qty):
    """Take qty units of sku out of stock. Returns True on success."""
    if stock.get(sku, 0) < qty:
        return False
    stock[sku] -= qty
    return True


def apply_coupon(total, code):
    coupons = {"SAVE10": 0.10, "SAVE20": 0.20}
    return round(total * (1 - coupons.get(code, 0)), 2)


def export_orders(path, orders):
    with open(path, "w", encoding="utf-8") as fh:
        for order in orders:
            fh.write(f"{order['id']},{order['total']}\n")
