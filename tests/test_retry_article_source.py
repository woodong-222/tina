import json
import unittest
from unittest.mock import MagicMock, patch

from utils import blog_utils


class RetryArticleSourceTests(unittest.IsolatedAsyncioTestCase):
    def test_tistory_only_extracts_complete_article_container(self):
        markup = """
            <p>메뉴</p>
            <div class="tt_article_useless_p_margin contents_style">
              <p>실험 &amp; 결과</p><div><p>자세한 내용 <b>설명</b></p></div>
              <aside>관련 글</aside><script>스크립트</script><svg><text>이미지 제목</text></svg>
            </div>
            <p>댓글</p>
        """
        self.assertEqual(blog_utils._extract_tistory_article(markup), "실험 & 결과 자세한 내용 설명")
        self.assertEqual(blog_utils._extract_tistory_article("<p>블로그 목록</p>"), "")
        self.assertEqual(
            blog_utils._extract_tistory_article('<div class="tt_article_useless_p_margin"><p>잘린 응답</p>'),
            "",
        )

    def test_velog_matches_requested_post_in_published_apollo_state(self):
        state = {
            "ROOT_QUERY": {'post({"url_slug":"테스트","username":"someone"})': {"id": "Post:article"}},
            "Post:article": {
                "url_slug": "테스트", "body": "## 배경\n\n실험 결과", "is_markdown": True,
            },
            "Comment:1": {"body": "댓글 내용"},
        }
        markup = '<script>window.__APOLLO_STATE__=' + json.dumps(state) + ';</script>'
        self.assertEqual(blog_utils._extract_velog_article(markup, "someone", "테스트"), "## 배경 실험 결과")
        self.assertEqual(blog_utils._extract_velog_article(markup, "someone_else", "테스트"), "")
        self.assertEqual(blog_utils._extract_velog_article(markup, "someone", "다른-글"), "")
        state["Post:article"]["is_private"] = True
        markup = '<script>window.__APOLLO_STATE__=' + json.dumps(state) + ';</script>'
        self.assertEqual(blog_utils._extract_velog_article(markup, "someone", "테스트"), "")

    async def test_fetch_rejects_unsupported_urls_before_requesting(self):
        with patch.object(blog_utils.aiohttp, "ClientSession") as client:
            for url in (
                "https://blog.tistory.com.example.org/1", "http://blog.tistory.com/1",
                "https://example.org@blog.tistory.com/1", "https://blog.tistory.com:9000/1",
                "https://velog.io/@someone", "https://blog.tistory.com/",
            ):
                with self.subTest(url=url):
                    self.assertEqual(await blog_utils.fetch_retry_post_content(url), "")
            client.assert_not_called()

    async def test_fetch_reads_article_but_does_not_follow_redirect(self):
        url = "https://blog.tistory.com/1"
        with patch.object(blog_utils.aiohttp, "ClientSession") as client:
            session = client.return_value.__aenter__.return_value
            session.get = MagicMock()
            response = session.get.return_value.__aenter__.return_value
            response.status = 200
            response.content_type = "text/html"
            response.content = MagicMock()
            response.content.iter_chunked.return_value.__aiter__.return_value = [
                b'<div class="tt_article_useless_p_margin"><p>Article</p>', b'</div>',
            ]
            self.assertEqual(await blog_utils.fetch_retry_post_content(url), "Article")
            session.get.assert_called_once_with(url, allow_redirects=False)

            response.content.iter_chunked.reset_mock()
            response.status = 302
            self.assertEqual(await blog_utils.fetch_retry_post_content(url), "")
            response.content.iter_chunked.assert_not_called()
