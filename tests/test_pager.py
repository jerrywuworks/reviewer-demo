from pager import label, page_count


def test_page_count():
    assert [page_count(n, 3) for n in (0, 1, 3, 4, 10)] == [0, 1, 1, 2, 4]


def test_label():
    assert label(2, 5) == "Page 2 of 5"
