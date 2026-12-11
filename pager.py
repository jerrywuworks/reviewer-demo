"""Split a list of items into pages."""


def page_count(n_items, per_page):
    """How many pages are needed to show n_items, per_page at a time."""
    return -(-n_items // per_page)


def page_items(items, page, per_page):
    """The items on page number `page`, counting from 1."""
    start = (page - 1) * per_page
    return items[start:start + per_page]


def label(page, total, short=False, upper=False):
    text = f"{page}/{total}" if short else f"Page {page} of {total}"
    return text.upper() if upper else text
