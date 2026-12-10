"""Split a list of items into pages."""


def page_count(n_items, per_page):
    """How many pages are needed to show n_items, per_page at a time."""
    return (n_items + per_page - 1) // per_page


def label(page, total):
    return f"Page {page} of {total}"
