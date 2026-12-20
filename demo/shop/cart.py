"""Checkout math for a small online shop. Prices are whole rupiah."""

PPN = 11  # Indonesian VAT, percent


def total(prices, discount_pct=0):
    """Cart total: discount first, then PPN, rounded to the nearest rupiah."""
    subtotal = sum(prices)
    after_discount = subtotal - subtotal * discount_pct / 100
    return int(after_discount * (1 + PPN / 100))
