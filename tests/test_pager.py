from pager import label, page_count, visible_pages


def test_page_count():
    assert [page_count(n, 3) for n in (0, 1, 3, 4, 10)] == [0, 1, 1, 2, 4]


def test_label():
    assert label(2, 5) == "Page 2 of 5"


def test_visible_pages():
    assert visible_pages(5, 10) == [3, 4, 5, 6, 7]
    assert visible_pages(1, 10) == [1, 2, 3]
    assert visible_pages(5, 10, skip=[4]) == [3, 5, 6, 7]
