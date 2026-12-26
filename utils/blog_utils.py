import asyncio
import json
import re
import logging
import aiohttp
import feedparser
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import SplitResult, unquote, urljoin, urlsplit

from utils.time_utils import get_kst_now, KST
import database as db

logger = logging.getLogger(__name__)

_IGNORE_PATTERNS = ('/category', '/tag', '/guestbook', '/manage', '/pages/')

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_ENTITIES = {
    "&nbsp;": " ", "&amp;": "&", "&lt;": "<", "&gt;": ">",
    "&quot;": '"', "&#39;": "'", "&apos;": "'",
}
_MAX_RETRY_PAGE_BYTES = 2 * 1024 * 1024
_MAX_THUMBNAIL_PAGE_BYTES = 256 * 1024
_VELOG_POST_STATE_RE = re.compile(r"<script(?:\s[^>]*)?>\s*window\.__APOLLO_STATE__\s*=\s*")
_BLOCK_TAGS = {
    "address", "blockquote", "br", "dd", "div", "dt", "figcaption", "figure", "h1", "h2",
    "h3", "h4", "h5", "h6", "hr", "li", "p", "pre", "section", "td", "th", "tr",
}
_IGNORED_TAGS = {"aside", "noscript", "script", "style", "svg", "template"}


def extract_entry_content(entry) -> str:
    """RSS entry에서 본문을 평문으로 추출. 없으면 빈 문자열 반환."""
    raw = ""
    content = entry.get("content")
    if content:
        try:
            val = content[0].get("value", "")
            raw = val if isinstance(val, str) else ""
        except (IndexError, AttributeError, TypeError):
            raw = ""
    if not raw:
        val = entry.get("summary", "")
        raw = val if isinstance(val, str) else ""
    if not raw:
        return ""

    text = _TAG_RE.sub(" ", raw)
    for ent, ch in _ENTITIES.items():
        text = text.replace(ent, ch)
    return _WS_RE.sub(" ", text).strip()


class _TistoryArticleParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.body: list[str] = []
        self.depth = 0
        self.complete = False
        self.ignored: list[str] = []

    def handle_starttag(self, tag, attrs):
        if self.complete:
            return
        if not self.depth:
            classes = dict(attrs).get("class") or ""
            if tag == "div" and "tt_article_useless_p_margin" in classes.split():
                self.depth = 1
            return
        if tag == "div":
            self.depth += 1
        if tag in _IGNORED_TAGS:
            self.ignored.append(tag)
        elif not self.ignored and tag in _BLOCK_TAGS:
            self.body.append(" ")

    def handle_endtag(self, tag):
        if not self.depth:
            return
        if self.ignored and tag == self.ignored[-1]:
            self.ignored.pop()
        elif not self.ignored and tag in _BLOCK_TAGS:
            self.body.append(" ")
        if tag == "div":
            self.depth -= 1
            self.complete = not self.depth

    def handle_data(self, data):
        if self.depth and not self.ignored:
            self.body.append(data)

    def text(self) -> str:
        return _WS_RE.sub(" ", "".join(self.body)).strip() if self.complete else ""


def _extract_tistory_article(markup: str) -> str:
    parser = _TistoryArticleParser()
    parser.feed(markup)
    parser.close()
    return parser.text()


def _extract_velog_article(markup: str, username: str, slug: str) -> str:
    # Velog renders the exact post's Markdown in its server-side Apollo cache.
    match = _VELOG_POST_STATE_RE.search(markup)
    if not match:
        return ""
    params = json.dumps({"url_slug": slug, "username": username}, ensure_ascii=False, separators=(",", ":"))
    try:
        state, _ = json.JSONDecoder().raw_decode(markup, match.end())
        entry = state["ROOT_QUERY"][f"post({params})"]
        post = state[entry["id"]]
        if post.get("is_private") or post.get("is_temp") or post.get("url_slug") != slug:
            return ""
        body = post["body"]
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
        return ""
    if not isinstance(body, str):
        return ""
    if post.get("is_markdown") is False:
        return extract_entry_content({"summary": body})
    return _WS_RE.sub(" ", body).strip()


def _validate_public_post_url(url: str) -> tuple[SplitResult, re.Match[str] | None] | None:
    """재처리가 허용된 티스토리·벨로그 공개 글 URL을 검증."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443):
            return None
    except ValueError:
        return None
    host = parsed.hostname or ""
    if host == "velog.io":
        path = re.fullmatch(r"/@([^/]+)/([^/]+)/?", parsed.path)
        if not path:
            return None
    elif not re.fullmatch(r"[a-z0-9-]+\.tistory\.com", host) or not parsed.path.strip("/"):
        return None
    else:
        path = None
    return parsed, path


async def fetch_retry_post_content(url: str) -> str:
    """RSS에 남지 않은 티스토리·벨로그 공개 글의 원문 본문을 가져옴."""
    validated = _validate_public_post_url(url)
    if not validated:
        return ""
    _, path = validated

    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.get(url, allow_redirects=False) as response:
                if response.status != 200 or response.content_type != "text/html":
                    return ""
                body = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    body.extend(chunk)
                    if len(body) > _MAX_RETRY_PAGE_BYTES:
                        return ""
        markup = body.decode("utf-8", errors="replace")
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        return ""
    if path is not None:
        return _extract_velog_article(markup, unquote(path[1]), unquote(path[2]))
    return _extract_tistory_article(markup)


class _PostThumbnailParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.images: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        if tag != "meta":
            return
        values = {key.lower(): value for key, value in attrs if key and isinstance(value, str)}
        property_name = (values.get("property") or values.get("name") or "").lower()
        content = values.get("content", "").strip()
        if property_name in {"og:image", "og:image:secure_url"} and content:
            self.images.setdefault(property_name, content)


def _normalize_thumbnail_url(raw_url: str, article_url: str) -> str | None:
    if not raw_url or any(ord(char) < 32 or char.isspace() for char in raw_url):
        return None
    try:
        resolved = urljoin(article_url, raw_url)
        parsed = urlsplit(resolved)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        if parsed.username or parsed.password:
            return None
        parsed.port
    except ValueError:
        return None
    return resolved


async def fetch_post_thumbnail(url: str) -> str | None:
    """공개 글에 선언된 대표 이미지 주소를 반환."""
    if not _validate_public_post_url(url):
        return None
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as session:
            async with session.get(url, allow_redirects=False) as response:
                if response.status != 200 or response.content_type != "text/html":
                    return None
                body = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    remaining = _MAX_THUMBNAIL_PAGE_BYTES - len(body)
                    body.extend(chunk[:remaining])
                    if len(body) == _MAX_THUMBNAIL_PAGE_BYTES:
                        break
        parser = _PostThumbnailParser()
        parser.feed(body.decode("utf-8", errors="replace"))
        parser.close()
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        return None
    for property_name in ("og:image:secure_url", "og:image"):
        image = _normalize_thumbnail_url(parser.images.get(property_name, ""), url)
        if image:
            return image
    return None


def normalize_tistory_url(raw_url: str) -> str | None:
    """티스토리 URL을 정규화. 유효하지 않으면 None 반환."""
    match = re.search(r'(?:www\.)?([a-z0-9-]+)\.tistory\.com', raw_url.lower())
    if not match or match.group(1) == "www":
        return None
    return f"https://{match.group(1)}.tistory.com"


def normalize_velog_url(raw_url: str) -> str | None:
    """벨로그 URL을 정규화. 유효하지 않으면 None 반환."""
    match = re.search(r'velog\.io/@([a-zA-Z0-9_.-]+)', raw_url, re.IGNORECASE)
    if not match:
        return None
    return f"https://velog.io/@{match.group(1)}"


def normalize_blog_url(raw_url: str) -> str | None:
    """티스토리 또는 벨로그 URL 정규화. 둘 다 아니면 None 반환."""
    return normalize_tistory_url(raw_url) or normalize_velog_url(raw_url)


def get_rss_url(blog_url: str) -> str:
    """블로그 URL로부터 RSS URL 반환."""
    if "velog.io/@" in blog_url:
        username = blog_url.split("/@")[1].rstrip("/")
        return f"https://v2.velog.io/rss/@{username}"
    return f"{blog_url}/rss"


async def check_url_accessible(url: str) -> tuple[bool, int | None]:
    """URL 접근 가능 여부 확인. (성공여부, HTTP상태코드) 반환."""
    async with aiohttp.ClientSession() as session:
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                return resp.status == 200, resp.status
        except Exception:
            return False, None


_PUB_DATE_PATTERNS = [
    r'<meta\s+property=["\']article:published_time["\']\s+content=["\']([^"\']+)["\']',
    r'<meta\s+content=["\']([^"\']+)["\']\s+property=["\']article:published_time["\']',
]


def parse_published_at_from_html(html: str) -> str | None:
    """HTML 문자열에서 article:published_time 메타 태그로 작성일을 파싱. 실패 시 None 반환."""
    for pattern in _PUB_DATE_PATTERNS:
        match = re.search(pattern, html, re.IGNORECASE)
        if match:
            try:
                dt = datetime.fromisoformat(match.group(1))
                return dt.strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                pass
    return None



async def fetch_post_meta(session: aiohttp.ClientSession, url: str) -> tuple[str, str | None]:
    """포스트 URL에서 제목과 작성일을 한 번의 요청으로 추출. (title, published_at | None) 반환."""
    title = "이전 글"
    published_str = None
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=5)) as resp:
            if resp.status == 200:
                html = await resp.text()
                title_match = re.search(r'<meta\s+property="og:title"\s+content="([^"]+)"', html, re.IGNORECASE)
                if title_match:
                    title = title_match.group(1).replace('&#39;', "'").replace('&quot;', '"')
                published_str = parse_published_at_from_html(html)
    except Exception:
        pass
    return title, published_str


_VELOG_GRAPHQL_URL = "https://v2.velog.io/graphql"
_VELOG_POSTS_QUERY = """
query GetPosts($username: String!, $cursor: ID) {
  posts(username: $username, cursor: $cursor) {
    id
    title
    released_at
    url_slug
  }
}
"""


async def _fetch_velog_all_posts(username: str) -> list[dict]:
    """벨로그 GraphQL API로 전체 글 목록을 페이지네이션하여 반환."""
    posts = []
    cursor = None
    async with aiohttp.ClientSession() as session:
        while True:
            payload = {
                "query": _VELOG_POSTS_QUERY,
                "variables": {"username": username, "cursor": cursor},
            }
            try:
                async with session.post(_VELOG_GRAPHQL_URL, json=payload, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    data = await resp.json()
            except Exception as e:
                logger.error("벨로그 GraphQL 요청 실패 [%s]: %s", username, e)
                break
            page_posts = data.get("data", {}).get("posts", [])
            if not page_posts:
                break
            posts.extend(page_posts)
            cursor = page_posts[-1]["id"]
            if len(page_posts) < 20:
                break
    return posts


async def scan_and_save_existing_posts(member: dict, blog_url: str) -> int:
    """RSS + 사이트맵(티스토리) 또는 GraphQL(벨로그)로 기존 글을 스캔하여 is_initial=True로 저장. 처리된 글 수 반환."""
    blog_url = blog_url.rstrip("/")
    count = 0

    if "velog.io/@" in blog_url:
        username = blog_url.split("/@")[1]
        logger.debug("벨로그 기존 글 스캔 시작: [%s] %s", member.get("discord_name", "?"), blog_url)
        added_links: set[str] = set()

        # RSS 먼저 저장 → RSS 모니터가 사용하는 URL 형식과 100% 일치 보장
        rss_url = f"https://v2.velog.io/rss/@{username}"
        loop = asyncio.get_running_loop()
        feed = await loop.run_in_executor(None, feedparser.parse, rss_url)
        for entry in feed.entries:
            link = unquote(entry.get("link", "").strip())
            if not link or link in added_links:
                continue
            title = entry.get("title", "제목 없음").strip()
            try:
                if entry.get("published_parsed"):
                    utc_dt = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc)
                    published_str = utc_dt.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S")
                else:
                    published_str = get_kst_now().strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                published_str = get_kst_now().strftime("%Y-%m-%d %H:%M:%S")
            saved = await db.add_post(member["id"], title, link, published_str, is_initial=True)
            added_links.add(link)
            if saved:
                count += 1

        # GraphQL로 RSS에 없는 과거 글 보완
        velog_posts = await _fetch_velog_all_posts(username)
        for p in velog_posts:
            link = f"https://velog.io/@{username}/{p['url_slug']}"
            if link in added_links:
                continue
            title = p.get("title") or "제목 없음"
            try:
                published_str = p["released_at"][:19].replace("T", " ")
            except Exception:
                published_str = get_kst_now().strftime("%Y-%m-%d %H:%M:%S")
            saved = await db.add_post(member["id"], title, link, published_str, is_initial=True)
            added_links.add(link)
            if saved:
                count += 1

        logger.debug("벨로그 스캔 완료: [%s] 총 %d편 저장", member.get("discord_name", "?"), count)
        return count

    rss_url = f"{blog_url}/rss"
    sitemap_url = f"{blog_url}/sitemap.xml"
    added_links: set[str] = set()

    logger.debug("기존 글 스캔 시작: [%s] %s", member.get("discord_name", "?"), blog_url)

    # feedparser는 동기 라이브러리이므로 이벤트 루프를 블로킹하지 않도록 executor에서 실행
    loop = asyncio.get_running_loop()
    feed = await loop.run_in_executor(None, feedparser.parse, rss_url)
    for entry in feed.entries:
        link = entry.get("link", "").strip()
        if not link or link in added_links:
            continue
        title = entry.get("title", "제목 없음").strip()
        try:
            if entry.get("published_parsed"):
                # feedparser는 항상 UTC로 반환 → KST로 변환 후 저장
                utc_dt = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc)
                published_str = utc_dt.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S")
            else:
                published_str = get_kst_now().strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            published_str = get_kst_now().strftime("%Y-%m-%d %H:%M:%S")
        saved = await db.add_post(member["id"], title, link, published_str, is_initial=True)
        added_links.add(link)
        if saved:
            count += 1

    logger.debug("RSS 스캔 완료: [%s] %d편", member.get("discord_name", "?"), count)

    # 사이트맵으로 RSS가 놓친 과거 글 보완
    async with aiohttp.ClientSession() as session:
        try:
            async with session.get(sitemap_url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status == 200:
                    xml_data = await resp.text()
                    root = ET.fromstring(xml_data)
                    NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
                    for url_elem in root.findall(f"{NS}url"):
                        link = url_elem.findtext(f"{NS}loc")
                        if not link:
                            continue
                        if (
                            link in added_links
                            or any(p in link for p in _IGNORE_PATTERNS)
                            or "/m/" in link
                            or link == blog_url
                        ):
                            continue

                        # 페이지에서 제목과 실제 작성일 추출 (lastmod는 수정일이라 부정확)
                        title, published_str = await fetch_post_meta(session, link)
                        if not published_str:
                            lastmod = url_elem.findtext(f"{NS}lastmod")
                            try:
                                published_dt = datetime.fromisoformat(lastmod) if lastmod else get_kst_now()
                                published_str = published_dt.strftime("%Y-%m-%d %H:%M:%S")
                            except Exception:
                                published_str = get_kst_now().strftime("%Y-%m-%d %H:%M:%S")

                        saved = await db.add_post(
                            member["id"], title, link,
                            published_str,
                            is_initial=True
                        )
                        added_links.add(link)
                        if saved:
                            count += 1
        except Exception as e:
            logger.error("사이트맵 스캔 실패 [%s]: %s", member.get("discord_name", "?"), e)

    logger.debug("스캔 완료: [%s] 총 %d편 저장", member.get("discord_name", "?"), count)
    return count
