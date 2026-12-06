"""Fetch a URL and return its readable text for use as research source material."""

from omnigent_client.tools import tool


@tool
def fetch_url(url: str) -> str:
    """Fetch the text content of a URL for research purposes.

    Strips HTML tags and skips script/style/nav/footer blocks.
    Truncates output at 20,000 characters so the context window stays bounded.
    On any error, returns a plain-English error message so the caller can
    report the unreachable source honestly rather than writing from memory.

    :param url: The URL to fetch.
    :returns: Page text prefixed with the source URL, or an error description.
    """
    import urllib.request
    import urllib.error
    from html.parser import HTMLParser

    class _TextExtractor(HTMLParser):
        """Strip tags; skip content inside script / style / nav / footer / head."""

        _SKIP_TAGS = {"script", "style", "nav", "footer", "head", "noscript"}

        def __init__(self):
            super().__init__()
            self._texts: list[str] = []
            self._skip_depth = 0

        def handle_starttag(self, tag, attrs):
            if tag in self._SKIP_TAGS:
                self._skip_depth += 1

        def handle_endtag(self, tag):
            if tag in self._SKIP_TAGS and self._skip_depth > 0:
                self._skip_depth -= 1

        def handle_data(self, data):
            if self._skip_depth == 0:
                stripped = data.strip()
                if stripped:
                    self._texts.append(stripped)

        def get_text(self) -> str:
            return "\n".join(self._texts)

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; blog-writer-fetch/1.0)",
            "Accept": "text/html,text/plain,*/*",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            charset = resp.headers.get_content_charset() or "utf-8"
            text = raw.decode(charset, errors="replace")

            content_type = resp.headers.get_content_type() or ""
            if "html" in content_type:
                extractor = _TextExtractor()
                extractor.feed(text)
                text = extractor.get_text()

            if len(text) > 20_000:
                text = text[:20_000] + "\n\n[truncated — first 20,000 chars shown]"

            return f"Source: {url}\n\n{text}"

    except urllib.error.HTTPError as exc:
        return f"HTTP {exc.code} fetching {url}: {exc.reason}"
    except urllib.error.URLError as exc:
        return f"URL error fetching {url}: {exc.reason}"
    except Exception as exc:  # noqa: BLE001
        return f"Unexpected error fetching {url}: {exc}"
