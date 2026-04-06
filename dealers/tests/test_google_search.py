"""Basic tests for the google_search module.

Note: these tests perform a real HTTP request to Google. They may be flaky
or blocked by Google for high frequency requests. Use sparingly.
"""
from modules.google_search import search


def test_search_returns_list():
    res = search('site:autotrader.co.uk/dealers auckland', num_results=1, sleep=1.0)
    assert isinstance(res, list)
    # If Google blocked us, we may get an empty list; that's acceptable for CI
    if res:
        first = res[0]
        assert 'title' in first and 'link' in first and 'snippet' in first
