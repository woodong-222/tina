import asyncio
import unittest
from unittest.mock import patch

from utils import blog_utils


class _Content:
    def __init__(self, body: bytes):
        self.body = body

    async def iter_chunked(self, size: int):
        for start in range(0, len(self.body), size):
            yield self.body[start:start + size]


class _Response:
    def __init__(self, body: str = "", *, status: int = 200, content_type: str = "text/html"):
        self.status = status
        self.content_type = content_type
        self.content = _Content(body.encode())

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FailingResponse:
    async def __aenter__(self):
        raise asyncio.TimeoutError

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _Session:
    def __init__(self, response, *, timeout):
        self.response = response
        self.timeout = timeout
        self.requests = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def get(self, url, **kwargs):
        self.requests.append((url, kwargs))
        return self.response


class PostThumbnailTests(unittest.IsolatedAsyncioTestCase):
    async def test_resolves_relative_og_image_without_following_article_redirects(self):
        response = _Response('<meta content="/images/cover.png" property="og:image">')
        sessions = []

        def session_factory(*, timeout):
            session = _Session(response, timeout=timeout)
            sessions.append(session)
            return session

        with patch.object(blog_utils.aiohttp, "ClientSession", side_effect=session_factory):
            image = await blog_utils.fetch_post_thumbnail("https://writer.tistory.com/12")

        self.assertEqual(image, "https://writer.tistory.com/images/cover.png")
        self.assertEqual(sessions[0].timeout.total, 3)
        self.assertEqual(sessions[0].requests, [
            ("https://writer.tistory.com/12", {"allow_redirects": False}),
        ])

    async def test_prefers_secure_og_image_for_velog(self):
        response = _Response(
            '<meta property="og:image" content="http://cdn.example.com/cover.png">'
            '<meta property="og:image:secure_url" content="//cdn.example.com/secure.png">'
        )
        with patch.object(
            blog_utils.aiohttp, "ClientSession",
            side_effect=lambda *, timeout: _Session(response, timeout=timeout),
        ):
            image = await blog_utils.fetch_post_thumbnail("https://velog.io/@writer/post")

        self.assertEqual(image, "https://cdn.example.com/secure.png")

    async def test_returns_none_when_metadata_is_absent_or_page_is_unavailable(self):
        cases = (
            _Response("<html><title>글</title></html>"),
            _Response(status=503),
            _Response("not html", content_type="text/plain"),
            _FailingResponse(),
        )
        for response in cases:
            with self.subTest(response=type(response).__name__), patch.object(
                blog_utils.aiohttp, "ClientSession",
                side_effect=lambda *, timeout: _Session(response, timeout=timeout),
            ):
                self.assertIsNone(await blog_utils.fetch_post_thumbnail("https://writer.tistory.com/12"))

    async def test_rejects_unsafe_article_and_image_urls(self):
        factory_calls = 0

        def session_factory(*, timeout):
            nonlocal factory_calls
            factory_calls += 1
            return _Session(
                _Response('<meta property="og:image" content="javascript:alert(1)">'),
                timeout=timeout,
            )

        with patch.object(blog_utils.aiohttp, "ClientSession", side_effect=session_factory):
            self.assertIsNone(await blog_utils.fetch_post_thumbnail("http://writer.tistory.com/12"))
            self.assertIsNone(await blog_utils.fetch_post_thumbnail("https://user:pass@writer.tistory.com/12"))
            self.assertIsNone(await blog_utils.fetch_post_thumbnail("https://velog.io/@writer"))
            self.assertIsNone(await blog_utils.fetch_post_thumbnail("https://writer.tistory.com/12"))

        self.assertEqual(factory_calls, 1)

    async def test_rejects_metadata_beyond_the_bounded_page_size(self):
        response = _Response(
            "x" * (blog_utils._MAX_THUMBNAIL_PAGE_BYTES + 1)
            + '<meta property="og:image" content="https://cdn.example.com/late.png">'
        )
        with patch.object(
            blog_utils.aiohttp, "ClientSession",
            side_effect=lambda *, timeout: _Session(response, timeout=timeout),
        ):
            image = await blog_utils.fetch_post_thumbnail("https://writer.tistory.com/12")

        self.assertIsNone(image)

    async def test_reads_early_metadata_on_large_pages_and_skips_a_malformed_secure_url(self):
        response = _Response(
            '<meta property="og:image:secure_url" content="https://[invalid">'
            '<meta property="og:image" content="https://cdn.example.com/cover.png?width=100&amp;v=1">'
            + "x" * blog_utils._MAX_THUMBNAIL_PAGE_BYTES
        )
        with patch.object(
            blog_utils.aiohttp, "ClientSession",
            side_effect=lambda *, timeout: _Session(response, timeout=timeout),
        ):
            image = await blog_utils.fetch_post_thumbnail("https://writer.tistory.com/12")

        self.assertEqual(image, "https://cdn.example.com/cover.png?width=100&v=1")


if __name__ == "__main__":
    unittest.main()
