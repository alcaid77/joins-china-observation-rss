
import re
import logging
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse, parse_qs, urlencode, urlunparse

import requests
from bs4 import BeautifulSoup
from feedgen.feed import FeedGenerator

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

BASE = "https://chinese.joins.com"
LIST_URL = (
    BASE + "/news/articleList.html"
    "?sc_section_code=S1N5&view_type=sm"
)
FEED_TITLE = "中央日报中文版 - 中国观察"
FEED_LINK = LIST_URL
FEED_DESCRIPTION = "韩国中央日报中文版中国观察栏目新闻"
MAX_PAGES = 5
MAX_ITEMS = 50

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/132.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

session = requests.Session()
session.headers.update(HEADERS)


def get_soup(url):
    response = session.get(url, timeout=30)
    response.raise_for_status()
    response.encoding = response.apparent_encoding or "utf-8"
    return BeautifulSoup(response.text, "html.parser")


def clean_text(value):
    return re.sub(r"\s+", " ", value or "").strip()


def get_listing_links(page):
    params = {
        "sc_section_code": "S1N5",
        "view_type": "sm",
        "page": page,
    }
    url = BASE + "/news/articleList.html?" + urlencode(params)

    logging.info("读取栏目第 %s 页：%s", page, url)
    soup = get_soup(url)

    links = []
    seen = set()

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()

        if not re.search(r"articleView\.html.*idxno=", href):
            continue

        full_url = urljoin(BASE, href)
        parsed = urlparse(full_url)
        idxno = parse_qs(parsed.query).get("idxno", [""])[0]

        if not idxno or idxno in seen:
            continue

        seen.add(idxno)
        links.append(full_url)

    logging.info("本页找到 %s 篇文章链接", len(links))
    return links


def get_meta(soup, selectors):
    for selector in selectors:
        node = soup.select_one(selector)
        if node:
            value = (
                node.get("content", "")
                or node.get("datetime", "")
                or node.get_text(" ", strip=True)
            )
            value = clean_text(value)
            if value:
                return value
    return ""


def get_article_body(soup):
    selectors = [
        "#article-view-content-div",
        ".article-view-content",
        ".article-body",
        ".view-cont",
        ".article-content",
        "#articleBody",
        ".news-content",
        "article",
    ]

    for selector in selectors:
        node = soup.select_one(selector)
        if not node:
            continue

        for bad in node.select(
            "script, style, iframe, figure, "
            ".ad, .advertisement, .related-articles"
        ):
            bad.decompose()

        paragraphs = [
            clean_text(p.get_text(" ", strip=True))
            for p in node.find_all(["p", "div"])
        ]

        paragraphs = [
            p for p in paragraphs
            if len(p) >= 20
        ]

        # 去除重复段落
        result = []
        seen = set()

        for p in paragraphs:
            if p not in seen:
                seen.add(p)
                result.append(p)

        if result:
            return result

        text = clean_text(node.get_text(" ", strip=True))
        if len(text) > 100:
            return [text]

    return []


def make_body_summary(paragraphs):
    """
    原生摘要缺失时，使用正文多个段落形成内容概述。
    不直接截取正文中的单独一句话。
    """
    if not paragraphs:
        return "暂无可用文章摘要。"

    selected = []

    # 结合正文开头、中段和结尾，避免只取某一句话
    candidates = []

    if len(paragraphs) <= 4:
        candidates = paragraphs
    else:
        candidates = [
            paragraphs[0],
            paragraphs[1],
            paragraphs[len(paragraphs) // 2],
            paragraphs[-1],
        ]

    for paragraph in candidates:
        paragraph = clean_text(paragraph)
        if len(paragraph) >= 20 and paragraph not in selected:
            selected.append(paragraph)

    summary = " ".join(selected)
    return summary[:450].rstrip() + ("…" if len(summary) > 450 else "")


def get_native_summary(soup, title):
    selectors = [
        'meta[property="og:description"]',
        'meta[name="description"]',
        'meta[name="twitter:description"]',
    ]

    summary = get_meta(soup, selectors)

    if not summary:
        return ""

    if len(summary) < 25:
        return ""

    if summary.strip("。.!！ ") == title.strip("。.!！ "):
        return ""

    return summary


def get_article(url):
    try:
        soup = get_soup(url)

        title = get_meta(soup, [
            'meta[property="og:title"]',
            'meta[name="title"]',
        ])

        if not title:
            node = soup.select_one(
                ".article-head-title, "
                ".article-title, "
                "h1, "
                ".view-title"
            )
            if node:
                title = clean_text(node.get_text(" ", strip=True))

        if not title:
            logging.warning("无法识别文章标题：%s", url)
            return None

        # 清除网站标题后缀
        title = re.sub(r"\s*[-|｜].*$", "", title).strip()

        paragraphs = get_article_body(soup)

        # 优先使用网页原生摘要
        summary = get_native_summary(soup, title)

        if summary:
            logging.info("使用网页原生摘要：%s", title)
        else:
            summary = make_body_summary(paragraphs)
            logging.info("使用正文多段概述：%s", title)

        published = get_meta(soup, [
            'meta[property="article:published_time"]',
            "time[datetime]",
            ".article-date",
            ".byline",
        ])

        date_match = re.search(
            r"(20\d{2})[.\-/年]\s*(\d{1,2})[.\-/月]\s*(\d{1,2})",
            published
        )

        if date_match:
            try:
                dt = datetime(
                    int(date_match.group(1)),
                    int(date_match.group(2)),
                    int(date_match.group(3)),
                    tzinfo=timezone.utc
                )
            except ValueError:
                dt = datetime.now(timezone.utc)
        else:
            dt = datetime.now(timezone.utc)

        return {
            "title": title,
            "link": url,
            "summary": summary,
            "published": dt,
        }

    except Exception as e:
        logging.warning("文章抓取失败 %s：%s", url, e)
        return None


def main():
    logging.info("=" * 55)
    logging.info("开始抓取中央日报中文版 - 中国观察")
    logging.info("=" * 55)

    article_urls = []
    seen_urls = set()

    for page in range(1, MAX_PAGES + 1):
        try:
            links = get_listing_links(page)

            if not links:
                logging.info("本页没有更多文章，停止翻页")
                break

            for link in links:
                if link not in seen_urls:
                    seen_urls.add(link)
                    article_urls.append(link)

            if len(article_urls) >= MAX_ITEMS:
                break

        except Exception as e:
            logging.error("栏目第 %s 页读取失败：%s", page, e)
            break

    logging.info("共发现 %s 个文章链接", len(article_urls))

    if not article_urls:
        raise RuntimeError(
            "没有找到文章链接，请检查网站栏目页面或网页结构"
        )

    fg = FeedGenerator()
    fg.title(FEED_TITLE)
    fg.link(href=FEED_LINK, rel="alternate")
    fg.link(
        href="https://raw.githubusercontent.com/"
             "alcaid77/joins-china-observation-rss/"
             "refs/heads/main/feed.xml",
        rel="self"
    )
    fg.description(FEED_DESCRIPTION)
    fg.language("zh-CN")
    fg.generator("GitHub Actions RSS Generator")

    success = 0
    seen_ids = set()

    for url in article_urls:
        if success >= MAX_ITEMS:
            break

        item = get_article(url)

        if not item:
            continue

        idxno = parse_qs(urlparse(url).query).get(
            "idxno", [url]
        )[0]

        if idxno in seen_ids:
            continue

        seen_ids.add(idxno)

        entry = fg.add_entry()
        entry.id(url)
        entry.title(item["title"])
        entry.link(href=url)
        entry.description(item["summary"])
        entry.pubDate(item["published"])

        success += 1
        logging.info("成功添加 %s：%s", success, item["title"])

    if success == 0:
        raise RuntimeError("文章详情页全部抓取失败，RSS 未生成")

    fg.rss_file("feed.xml", pretty=True)

    logging.info("=" * 55)
    logging.info("RSS 生成成功，共 %s 篇文章", success)
    logging.info("=" * 55)


if __name__ == "__main__":
    main()
