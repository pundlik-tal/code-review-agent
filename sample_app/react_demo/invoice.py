from sample_app.react_demo.pricing import apply_tax


def invoice_line(description, amount):
    return f"{description}: {apply_tax(amount):.2f}"
