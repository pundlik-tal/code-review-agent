def apply_discount(price, percent):
    """Return the price after taking `percent` off."""
    return round(price * (1 - percent / 100), 2)


def average_discount(percents):
    """Average of the discount percentages."""
    return sum(percents) / len(percents)
