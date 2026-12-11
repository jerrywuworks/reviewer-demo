from pager import page_items


def test_first_page_returns_first_items():
    items = list(range(10))
    result = page_items(items, 1, 3)
    assert result == [0, 1, 2], f"page 1 should return the first items [0, 1, 2], got {result}"


def test_last_page_not_empty():
    items = list(range(10))
    result = page_items(items, 4, 3)
    assert result == [9], f"last page (4) should return [9], got {result}"
