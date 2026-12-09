"""Short labels for an order's city / phone / address errors (user,
2026-12-09): the Orders page shows just "City Issue", "Number Issue" or
"Address Issue" - never a sentence - for any error about the customer's
city, phone or address: Approve's checks, the couriers' bookings, and a
courier refusing a booking over one of them. A courier's full refusal
still goes to the server log (see short_label)."""

import logging

logger = logging.getLogger(__name__)

CITY_ISSUE = "City Issue"
NUMBER_ISSUE = "Number Issue"
ADDRESS_ISSUE = "Address Issue"
LABELS = (CITY_ISSUE, NUMBER_ISSUE, ADDRESS_ISSUE)

# A courier's message with any of these is about the store's own setup
# (its pickup / origin city or address, its keys) or the network - not the
# customer's details - so it keeps its full text.
_NOT_CUSTOMER = (
    "origin", "pickup", "shipper", "from_city", "return", "warehouse", "email",
    "api key", "secret", "token", "could not reach", "didn't answer", "connection",
)
_NUMBER_WORDS = ("phone", "mobile", "customer_contact", "customer contact", "contact number", "contact no")


def label_for(message):
    """"City Issue" / "Number Issue" / "Address Issue" (comma-joined when a
    courier's message names more than one) when it's about the customer's
    city, phone or address, else None."""
    text = str(message or "").lower()
    if not text or any(word in text for word in _NOT_CUSTOMER):
        return None
    found = []
    if "city" in text or "cities" in text:
        found.append(CITY_ISSUE)
    if any(word in text for word in _NUMBER_WORDS):
        found.append(NUMBER_ISSUE)
    if "address" in text:
        found.append(ADDRESS_ISSUE)
    return ", ".join(found) or None


def short_label(message, *, order_number=""):
    """label_for for a courier's refusal of `order_number`'s booking - the
    full message is logged when it's shortened, so the detail isn't lost.
    Callers fall back to their usual sentence on None."""
    label = label_for(message)
    if label:
        logger.info("order %s: %s (courier said: %s)", order_number, label, message)
    return label


def approve_error(problems):
    """Approve's refusal from approval_checks' problems: "City Issue,
    Number Issue" when every problem is a short label, else the usual
    "Can't approve - ..." with all of them."""
    if all(problem in LABELS for problem in problems):
        return ", ".join(problems)
    return "Can't approve - " + "; ".join(problems)
