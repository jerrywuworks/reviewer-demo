"""Split a list of items into pages."""


def page_count(n_items, per_page):
    """How many pages are needed to show n_items, per_page at a time."""
    return (n_items + per_page - 1) // per_page


def label(page, total):
    return f"Page {page} of {total}"


def visible_pages(page, total, window=2, skip=[]):
    """Page numbers to show in a pager around `page`, leaving out any listed in `skip`."""
    lo, hi = max(1, page - window), min(total, page + window)
    return [p for p in range(lo, hi + 1) if p not in skip]


def pages_needed(n_items, per_page):
    """How many pages it takes to show n_items, per_page at a time."""
    return (n_items + per_page - 1) // per_page
