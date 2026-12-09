TAX_RATES = {"IN": 0.18, "GB": 0.20, "US": 0.07}


def apply_tax(amount, country):
    """Return the amount with the country's tax added."""
    return round(amount * (1 + TAX_RATES[country]), 2)
