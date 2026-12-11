from pager import page_items, page_count


def test_first_page_starts_at_first_item():
    items = list(range(10))
    assert page_items(items, 1, 3) == [0, 1, 2], "page 1 should return the first per_page items, docstring says pages count from 1"


def test_last_page_not_empty():
    items = list(range(10))
    last = page_count(len(items), 3)
    assert page_items(items, last, 3) == [9], "last page (page == page_count) should contain the remaining items but is wrong/empty"
