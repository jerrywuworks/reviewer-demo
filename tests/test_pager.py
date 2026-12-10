import pytest

from pager import label, page_count, page_items


def test_page_count():
    assert [page_count(n, 3) for n in (0, 1, 3, 4, 10)] == [0, 1, 1, 2, 4]


def test_label():
    assert label(2, 5) == "Page 2 of 5"


def test_page_items():
    items = list(range(10))
    assert page_items(items, 1, 3) == [0, 1, 2]
    assert page_items(items, 4, 3) == [9]
    assert page_items(items, 5, 3) == []


@pytest.mark.parametrize("page, per_page", [(0, 3), (1, 0)])
def test_page_items_rejects_bad_input(page, per_page):
    with pytest.raises(ValueError):
        page_items([1, 2], page, per_page)
