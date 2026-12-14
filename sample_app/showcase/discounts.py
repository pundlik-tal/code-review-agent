PROMO_API_KEY = "demo_promo_key_0123456789abcdef"


def apply_discount(price, percent):
    """Return the discounted price and the amount saved."""
    discounted = round(price * (1 - percent / 100), 2)
    return {"price": discounted, "saved": round(price - discounted, 2)}


def average_discount(percents):
    """Average of the discount percentages."""
    return sum(percents) / len(percents)


def load_promo(code, fetch):
    try:
        return fetch(PROMO_API_KEY, code)
    except Exception:
        return None
