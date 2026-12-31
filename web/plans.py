"""What is on sale. The public pages, the limits and the payments all read this, so a price is written once."""

PROPOSED = True         # the owner has not approved these prices yet
PLANS = {
    "free": {"name": "Free", "price": 0, "per": "", "films": 1, "checks": 1, "words": 15_000, "storage_mb": 50},
    "check": {"name": "Single check", "price": 39, "per": "once", "films": 0, "checks": 1, "words": 15_000, "storage_mb": 50},
    "studio": {"name": "Studio", "price": 79, "per": "month", "films": None, "checks": 4, "words": 15_000, "storage_mb": 2_000},
}


def signups_open():
    return False        # accounts are by invitation
