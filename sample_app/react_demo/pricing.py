TAX_RATE = 0.18


def apply_tax(amount):
    """Return the amount with tax added."""
    return round(amount * (1 + TAX_RATE), 2)
