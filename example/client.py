import httpx


def make_url():
    return str(httpx.Request("GET", "https://example.org/", params={"page": 2}).url)
