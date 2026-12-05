#!/usr/bin/env python3
"""
RSS 抓取(免费、无配额、无 key)。解析国际/中文科技媒体 RSS/Atom,返回新闻列表。
仅用标准库。供 enrich_news.py 调用(再交给配置的模型翻译富化)。
"""

import os
import re
import gzip
import html
import json
from copy import deepcopy
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from source_evidence import is_hacker_news, parse_date

# RSS 源: (source 名, URL, 默认分类兜底[, 单源条数上限])。
# 真正分类由模型判定。已移除长期 404/403/反爬的 AIHOT精选、The Robot Report、36氪，
# 替换为 OpenAI/DeepMind/HuggingFace 官方源、TechXplore/Robotics&Automation 机器人源、极客公园。
FEEDS = [
    # 一手 AI 研究与官方动态(替代失效的 AIHOT精选)
    ("OpenAI Blog", "https://openai.com/news/rss.xml", "人工智能", 5),
    ("DeepMind Blog", "https://deepmind.google/blog/rss.xml", "人工智能", 5),
    ("HuggingFace Blog", "https://huggingface.co/blog/feed.xml", "人工智能", 5),
    # 国际综合科技源
    ("TechCrunch", "https://techcrunch.com/feed/", "人工智能", 15),
    ("The Verge", "https://www.theverge.com/rss/index.xml", "消费电子", 10),
    ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/index", "人工智能", 15),
    ("Wired", "https://www.wired.com/feed/rss", "人工智能", 15),
    ("MIT Tech Review", "https://www.technologyreview.com/feed/", "人工智能", 10),
    ("Engadget", "https://www.engadget.com/rss.xml", "消费电子", 10),
    ("Hacker News", "https://hnrss.org/frontpage", "人工智能", 15),
    ("Tom's Hardware", "https://www.tomshardware.com/feeds/all", "半导体与先进制造", 15),
    ("IEEE Spectrum", "https://spectrum.ieee.org/feeds/feed.rss", "AI 基础设施", 15),
    ("SpaceNews", "https://spacenews.com/feed/", "商业航天", 15),
    # 地缘科技 / 世界新闻(出口管制、国防科技、科技政策、关键资源等由模型精筛)
    ("BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml", "地缘科技", 15),
    ("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml", "地缘科技", 15),
    ("BBC中文", "https://feeds.bbci.co.uk/zhongwen/simp/rss.xml", "地缘科技", 15),
    # 细分板块对口源(量子/机器人/能源/航天/生物; 替代 403 的 The Robot Report)
    ("Quanta", "https://api.quantamagazine.org/feed/", "量子科技", 10),
    ("TechXplore Robotics", "https://techxplore.com/rss-feed/robotics-news/", "机器人", 10),
    ("Robotics & Automation News", "https://roboticsandautomationnews.com/feed/", "机器人", 10),
    ("Electrek", "https://electrek.co/feed/", "未来能源", 15),
    ("Space.com", "https://www.space.com/feeds/all", "商业航天", 15),
    ("ScienceDaily", "https://www.sciencedaily.com/rss/top/science.xml", "新材料", 15),
    ("MedicalXpress", "https://medicalxpress.com/rss-feed/", "生物医药", 15),
    # 中文源(替代反爬的 36氪,并适度收紧 IT之家单轮条数防刷屏)
    ("极客公园", "https://www.geekpark.net/rss", "人工智能", 10),
    ("量子位", "https://www.qbitai.com/feed", "人工智能", 10),
    ("IT之家", "https://www.ithome.com/rss/", "消费电子", 10),
]

PER_FEED = 15        # 默认单源最多取多少条
AIHOT_TAKE = 30      # 保留常量兼容旧测试
UA = os.environ.get("AID_USER_AGENT", "Mozilla/5.0 (compatible; qianxu-bot/1.0)")
TAG_RE = re.compile(r"<[^>]+>")
LAST_SOURCE_STATUS = []


class FeedReturnedHTML(ValueError):
    """The source returned a web page instead of its advertised feed."""


class ArticleParagraph(HTMLParser):
    """IT Home's public article body, excluding navigation and comments."""
    def __init__(self):
        super().__init__()
        self.depth, self.ignored, self.parts = 0, 0, []

    def handle_starttag(self, tag, attrs):
        if tag == 'div':
            if self.depth or dict(attrs).get('id') == 'paragraph':
                self.depth += 1
        if self.depth and tag in ('script', 'style'):
            self.ignored += 1

    def handle_endtag(self, tag):
        if tag == 'div' and self.depth:
            self.depth -= 1
        if tag in ('script', 'style') and self.ignored:
            self.ignored -= 1

    def handle_data(self, data):
        if self.depth and not self.ignored:
            self.parts.append(data)


def fetch_ithome_text(url):
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=15) as response:
        parser = ArticleParagraph()
        parser.feed(response.read(2_000_000).decode('utf-8', 'replace'))
    return clean_text(' '.join(parser.parts), 3200)


def clean_text(s, limit=240):
    if not s:
        return ""
    s = html.unescape(str(s))
    s = TAG_RE.sub("", s)
    s = re.sub(r"\s+", " ", s)
    s = s.strip()
    if s.lower() == "null":
        return ""
    return s[:limit]


def node_text(node):
    """读取 RSS/Atom 节点文本,兼容 CDATA 和 HTML 子节点。"""
    if node is None:
        return ""
    return "".join(node.itertext())


def node_markup(node):
    """Keep XHTML block boundaries until source_evidence removes markup."""
    if node is None:
        return ''
    parts = [node.text or '']
    for child in node:
        copy = deepcopy(child)
        copy.tail = None
        for element in copy.iter():
            element.tag = strip_ns(element.tag)
        parts.append(ET.tostring(copy, encoding='unicode'))
        parts.append(child.tail or '')
    return ''.join(parts)


def article_link(entry, base_url):
    """Select RSS text link or Atom alternate HTML, never Atom self/enclosure."""
    base_url = urljoin(base_url, entry.get('{http://www.w3.org/XML/1998/namespace}base', ''))
    candidates = []
    for node in entry:
        if strip_ns(node.tag) != 'link':
            continue
        relation = node.get('rel', 'alternate').lower()
        kind = node.get('type', '').lower().split(';', 1)[0]
        if relation != 'alternate' or kind not in ('', 'text/html', 'application/xhtml+xml'):
            continue
        value = node.get('href') or node_text(node).strip()
        if not value:
            continue
        local_base = urljoin(base_url, node.get('{http://www.w3.org/XML/1998/namespace}base', ''))
        link = urljoin(local_base, value)
        try:
            if urlsplit(link).scheme not in ('http', 'https') or not urlsplit(link).hostname:
                continue
        except ValueError:
            continue
        candidates.append((kind in ('text/html', 'application/xhtml+xml'), link))
    return max(candidates, key=lambda pair: pair[0])[1] if candidates else ''


def first_node(d, *names):
    """Element 不能直接用 or 串联,无子节点的 Element 会被判为 False。"""
    for name in names:
        if name in d:
            return d[name]
    return None


def relative_time(dt):
    if not dt:
        return "发布时间未知"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    delta = datetime.now(timezone.utc) - dt
    mins = int(delta.total_seconds() // 60)
    if mins < 1:
        return "刚刚"
    if mins < 60:
        return f"{mins}分钟前"
    if mins < 1440:
        return f"{mins // 60}小时前"
    return f"{mins // 1440}天前"


def strip_ns(tag):
    return tag.split("}", 1)[1] if "}" in tag else tag


IMG_RE = re.compile(r'<img[^>]+src=["\']([^"\']+)["\']', re.I)
IMG_EXT = ('.jpg', '.jpeg', '.png', '.webp', '.gif')


def find_image(e, *html_texts):
    """从条目里找一张配图:media:content/thumbnail、enclosure(image)、或正文首个 <img>。"""
    for c in e:
        t = strip_ns(c.tag)
        u = c.get('url') or c.get('href') or ''
        typ = (c.get('type') or '') + (c.get('medium') or '')
        if t in ('content', 'thumbnail') and u and ('image' in typ or u.lower().split('?')[0].endswith(IMG_EXT)):
            return u
        if t == 'enclosure' and u and 'image' in (c.get('type') or ''):
            return u
    for h in html_texts:
        if h:
            m = IMG_RE.search(h)
            if m and m.group(1).startswith('http'):
                return m.group(1)
    return ''


def fetch_feed(source, url, default_cat, limit=PER_FEED):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/atom+xml, */*"})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw_bytes = r.read()
        if (getattr(r, 'headers', None) and (r.headers.get('Content-Encoding') or '').lower() == 'gzip') or raw_bytes[:2] == b'\x1f\x8b':
            raw_bytes = gzip.decompress(raw_bytes)
        xml = raw_bytes.decode('utf-8', 'replace').lstrip('\ufeff')
        if re.match(r'\s*(?:<!doctype\s+html\b|<html\b)', xml, re.I):
            raise FeedReturnedHTML('来源返回网页或验证页,不是 RSS')
        # Some feeds contain bare ampersands or XML 1.0 control characters.
        xml = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', xml)
        xml = re.sub(r'&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[\da-fA-F]+;)', '&amp;', xml)
        root = ET.fromstring(xml)
        if strip_ns(root.tag).lower() == 'html':
            raise FeedReturnedHTML('来源返回网页或验证页,不是 RSS')

    items = []
    fetched_at = datetime.now(timezone.utc).isoformat()
    base_url = urljoin(url, root.get('{http://www.w3.org/XML/1998/namespace}base', ''))
    entries = [n for n in root.iter() if strip_ns(n.tag) in ('item', 'entry')]
    for e in entries[:limit]:
        d = {strip_ns(c.tag): c for c in e}
        title = clean_text(node_text(d.get('title')), 200)
        link = article_link(e, base_url)
        # Atom content and RSS content:encoded may contain the whole article.
        # Exclude media:content (image metadata) even though it shares a local name.
        body_node = next((c for c in e if strip_ns(c.tag) == 'encoded'), None)
        if body_node is None:
            body_node = next((c for c in e if strip_ns(c.tag) == 'content'
                              and c.tag in ('content', '{http://www.w3.org/2005/Atom}content')), None)
        summary_node = first_node(d, 'description', 'summary')
        raw_html = node_markup(summary_node)
        raw_body = node_markup(body_node)
        # Preserve source markup/boundaries for evidence cleaning. Do not
        # discard body after the first 1400 chars or duplicate a short summary.
        summary = raw_html or raw_body
        content = raw_body or raw_html
        image = find_image(e, raw_html, raw_body)
        published = next((parsed for name in ('pubDate', 'published')
                          if (parsed := parse_date(node_text(d.get(name))))), None)
        updated = parse_date(node_text(d.get('updated')))
        hn = is_hacker_news({'source': source})
        discovered = published.isoformat() if hn and published else fetched_at
        if hn:
            # HN timestamps describe submission, not the linked article.
            published, updated = None, None
        if not title or not link:
            continue
        items.append({
            'title': title,
            'summary': summary,
            'content': content,
            'url': link,
            'image': image,
            'source': source,
            'time': relative_time(published),
            '_ts': published.isoformat() if published else '',
            'published_at': published.isoformat() if published else '',
            'updated_at': updated.isoformat() if updated else '',
            'discovered_at': discovered,
            'date_basis': 'feed_published' if published else 'unknown',
            'category': default_cat,
            'tags': [],
        })
    return items


def fetch_aihot_items(take=AIHOT_TAKE):
    """历史 AIHOT 抓取解析器(生产已停用该 404 接口,保留供单元测试覆盖)。"""
    url = f"https://aihot.virxact.com/api/public/items?mode=selected&take={take}"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json, */*"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read().decode("utf-8"))

    items = []
    fetched_at = datetime.now(timezone.utc).isoformat()
    for it in (data.get('items') or [])[:take]:
        title = clean_text(it.get('title') or it.get('title_en') or '', 220)
        link = (it.get('url') or it.get('sourceUrl') or it.get('permalink') or '').strip()
        if not title or not link:
            continue
        source_name = clean_text(it.get('source') or it.get('sourceName') or 'AIHOT', 120)
        summary = it.get('summary') or ''
        # generatedAt describes the aggregate, never the original publication.
        published = parse_date(it.get('publishedAt') or '')
        updated = parse_date(it.get('updatedAt') or '')
        discovered = parse_date(it.get('generatedAt') or '')
        items.append({
            'title': title,
            'summary': summary,
            'content': it.get('content') or summary,
            'url': link,
            'image': '',
            'source': 'AIHOT精选',
            'original_source': source_name,
            'time': relative_time(published),
            '_ts': published.isoformat() if published else '',
            'published_at': published.isoformat() if published else '',
            'updated_at': updated.isoformat() if updated else '',
            'discovered_at': discovered.isoformat() if discovered else fetched_at,
            'date_basis': 'feed_published' if published else 'unknown',
            'category': '人工智能',
            'tags': [],
        })
    return items


def fetch_all():
    LAST_SOURCE_STATUS.clear()
    per_feed = []
    for entry in FEEDS:
        source, url, cat = entry[0], entry[1], entry[2]
        limit = entry[3] if len(entry) > 3 else PER_FEED
        try:
            got = fetch_feed(source, url, cat, limit=limit)
            got.sort(key=lambda x: x.get("_ts") or x.get("discovered_at") or "", reverse=True)
            print(f"  ✅ {source}: {len(got)} 条")
            per_feed.append(got)
            LAST_SOURCE_STATUS.append({'source': source, 'ok': True, 'count': len(got)})
        except Exception as e:
            LAST_SOURCE_STATUS.append({'source': source, 'ok': False, 'error': type(e).__name__})
            print(f"  ⚠️ {source} 抓取失败: {e}")
    # 各源轮流取(round-robin),避免高频源刷屏,首页来源更均衡
    all_items = []
    for i in range(max((len(f) for f in per_feed), default=0)):
        for f in per_feed:
            if i < len(f):
                all_items.append(f[i])
    print(f"总计 RSS 抓到 {len(all_items)} 条")
    return all_items


if __name__ == "__main__":
    for n in fetch_all()[:10]:
        print(f"[{n['source']}] {n['title']}  ({n['time']})")
