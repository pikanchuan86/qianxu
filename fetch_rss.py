#!/usr/bin/env python3
"""
RSS 抓取(免费、无配额、无 key)。支持多源并发抓取与 HTTP 304 条件缓存。
仅用标准库。供 enrich_news.py 调用(再交给配置的模型翻译富化)。
"""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
import gzip
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlsplit
import xml.etree.ElementTree as ET

from source_evidence import is_hacker_news, parse_date

# RSS 源: (source 名, URL, 默认分类兜底[, 单源条数上限])。
FEEDS = [
    # 一手 AI 研究与官方动态
    ("OpenAI Blog", "https://openai.com/news/rss.xml", "人工智能", 8),
    ("DeepMind Blog", "https://deepmind.google/blog/rss.xml", "人工智能", 8),
    ("HuggingFace Blog", "https://huggingface.co/blog/feed.xml", "人工智能", 8),
    ("NVIDIA Blog", "https://blogs.nvidia.com/feed/", "半导体与先进制造", 8),
    ("Google AI Blog", "https://blog.google/technology/ai/rss/", "人工智能", 8),
    ("AWS News", "https://aws.amazon.com/blogs/aws/feed/", "AI 基础设施", 10),
    ("Cloudflare Blog", "https://blog.cloudflare.com/rss/", "网络安全", 8),
    ("GitHub Blog", "https://github.blog/feed/", "人工智能", 8),
    ("arXiv AI", "https://rss.arxiv.org/rss/cs.AI", "人工智能", 10),
    ("arXiv Robotics", "https://rss.arxiv.org/rss/cs.RO", "机器人", 8),
    # 国际综合科技源
    ("TechCrunch", "https://techcrunch.com/feed/", "人工智能", 20),
    ("The Verge", "https://www.theverge.com/rss/index.xml", "消费电子", 15),
    ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/index", "人工智能", 15),
    ("Wired", "https://www.wired.com/feed/rss", "人工智能", 15),
    ("MIT Tech Review", "https://www.technologyreview.com/feed/", "人工智能", 10),
    ("Engadget", "https://www.engadget.com/rss.xml", "消费电子", 12),
    ("Hacker News", "https://hnrss.org/frontpage", "人工智能", 20),
    ("Tom's Hardware", "https://www.tomshardware.com/feeds/all", "半导体与先进制造", 15),
    ("Phoronix", "https://www.phoronix.com/rss.php", "半导体与先进制造", 15),
    ("ServeTheHome", "https://www.servethehome.com/feed/", "AI 基础设施", 10),
    ("ZDNet", "https://www.zdnet.com/news/rss.xml", "人工智能", 15),
    ("CNET News", "https://www.cnet.com/rss/news/", "消费电子", 15),
    ("The Next Web", "https://thenextweb.com/feed", "人工智能", 10),
    ("IEEE Spectrum", "https://spectrum.ieee.org/feeds/feed.rss", "AI 基础设施", 15),
    ("SpaceNews", "https://spacenews.com/feed/", "商业航天", 15),
    ("Spaceflight Now", "https://spaceflightnow.com/feed/", "商业航天", 10),
    # 高频实时科技/财经/半导体/安全快讯源
    ("CNBC Tech", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=19854910", "人工智能", 15),
    ("CNBC World", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100727362", "地缘科技", 12),
    ("SiliconANGLE", "https://siliconangle.com/feed/", "AI 基础设施", 15),
    ("SemiEngineering", "https://semiengineering.com/feed/", "半导体与先进制造", 10),
    ("The Hacker News", "https://feeds.feedburner.com/TheHackersNews", "网络安全", 12),
    ("Dark Reading", "https://www.darkreading.com/rss.xml", "网络安全", 10),
    ("SecurityWeek", "https://feeds.feedburner.com/securityweek", "网络安全", 10),
    ("CleanTechnica", "https://cleantechnica.com/feed/", "未来能源", 12),
    ("InsideEVs", "https://insideevs.com/rss/news/all/", "未来能源", 15),
    ("9to5Mac", "https://9to5mac.com/feed/", "消费电子", 12),
    # 地缘科技 / 世界新闻
    ("BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml", "地缘科技", 15),
    ("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml", "地缘科技", 15),
    ("BBC中文", "https://feeds.bbci.co.uk/zhongwen/simp/rss.xml", "地缘科技", 15),
    # 细分板块对口源(量子/机器人/能源/航天/生物)
    ("Quanta", "https://api.quantamagazine.org/feed/", "量子科技", 10),
    ("Nature News", "https://www.nature.com/nature.rss", "生物医药", 10),
    ("New Atlas", "https://newatlas.com/index.rss", "机器人", 15),
    ("Hackaday", "https://hackaday.com/blog/feed/", "机器人", 10),
    ("TechXplore Robotics", "https://techxplore.com/rss-feed/robotics-news/", "机器人", 10),
    ("Robotics & Automation News", "https://roboticsandautomationnews.com/feed/", "机器人", 10),
    ("Electrek", "https://electrek.co/feed/", "未来能源", 15),
    ("Space.com", "https://www.space.com/feeds/all", "商业航天", 15),
    ("ScienceDaily", "https://www.sciencedaily.com/rss/top/science.xml", "新材料", 15),
    ("MedicalXpress", "https://medicalxpress.com/rss-feed/", "生物医药", 15),
    # 中文源
    ("极客公园", "https://www.geekpark.net/rss", "人工智能", 12),
    ("量子位", "https://www.qbitai.com/feed", "人工智能", 12),
    ("开源中国", "https://www.oschina.net/news/rss", "人工智能", 15),
    ("Solidot", "https://www.solidot.org/index.rss", "人工智能", 15),
    ("cnBeta", "https://www.cnbeta.com.tw/backend.php", "消费电子", 15),
    ("少数派", "https://sspai.com/feed", "消费电子", 10),
    ("IT之家", "https://www.ithome.com/rss/", "消费电子", 10),
]

PER_FEED = 15
AIHOT_TAKE = 30
FETCH_WORKERS = int(os.environ.get('AID_FETCH_WORKERS', '24'))
FETCH_TIMEOUT = int(os.environ.get('AID_FETCH_TIMEOUT', '10'))
_DOMAIN_LOCKS = {}
_DOMAIN_LOCK_GUARD = threading.Lock()
_DOMAIN_LAST_AT = {}
_POLITE_GROUPS = {
    'techxplore.com': ('sciencex', 1.2),
    'medicalxpress.com': ('sciencex', 1.2),
    'phys.org': ('sciencex', 1.2),
}
_SOURCE_MIN_INTERVAL_SEC = {
    'MedicalXpress': 900,
    'TechXplore Robotics': 900,
    'OpenAI Blog': 300,
    'DeepMind Blog': 300,
    'HuggingFace Blog': 300,
    'Wired': 300,
    'MIT Tech Review': 300,
    'IEEE Spectrum': 300,
    'SpaceNews': 300,
    'Quanta': 300,
    'Robotics & Automation News': 300,
    'ScienceDaily': 300,
    'SemiEngineering': 300,
    'NVIDIA Blog': 300,
    'Google AI Blog': 300,
    'AWS News': 300,
    'Cloudflare Blog': 300,
    'GitHub Blog': 300,
    'Nature News': 300,
    'arXiv AI': 900,
    'arXiv Robotics': 900,
    'ServeTheHome': 300,
    'Spaceflight Now': 300,
    '少数派': 300,
}
RSS_CACHE_FILE = os.environ.get('AID_RSS_CACHE', '.rss_cache.json')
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


def _read_rss_cache(path=RSS_CACHE_FILE):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_rss_cache(cache, path=RSS_CACHE_FILE):
    try:
        p = Path(path)
        tmp = p.with_suffix(p.suffix + '.tmp')
        tmp.write_text(json.dumps(cache, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
        os.replace(tmp, p)
    except OSError:
        pass


def _polite_wait(url):
    host = (urlsplit(url).hostname or '').lower().removeprefix('www.')
    spec = _POLITE_GROUPS.get(host)
    if not spec:
        return
    group, gap = spec
    with _DOMAIN_LOCK_GUARD:
        lock = _DOMAIN_LOCKS.setdefault(group, threading.Lock())
    with lock:
        now = time.monotonic()
        wait = gap - (now - _DOMAIN_LAST_AT.get(group, 0.0))
        if wait > 0:
            time.sleep(wait)
        _DOMAIN_LAST_AT[group] = time.monotonic()


def fetch_feed(source, url, default_cat, limit=PER_FEED, *, cache_entry=None):
    min_interval = _SOURCE_MIN_INTERVAL_SEC.get(source, 0)
    if (
        min_interval > 0
        and isinstance(cache_entry, dict)
        and cache_entry.get('items')
        and (time.time() - float(cache_entry.get('fetched_at') or 0)) < min_interval
    ):
        cache_entry['hit'] = True
        return list(cache_entry['items'])[:limit]
    _polite_wait(url)
    headers = {
        "User-Agent": UA,
        "Accept": "application/rss+xml, application/atom+xml, */*",
    }
    if isinstance(cache_entry, dict) and cache_entry.get('items'):
        if cache_entry.get('etag'):
            headers['If-None-Match'] = cache_entry['etag']
        if cache_entry.get('last_modified'):
            headers['If-Modified-Since'] = cache_entry['last_modified']
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as r:
            raw_bytes = r.read()
            resp_headers = getattr(r, 'headers', None)
            if (resp_headers and (resp_headers.get('Content-Encoding') or '').lower() == 'gzip') or raw_bytes[:2] == b'\x1f\x8b':
                raw_bytes = gzip.decompress(raw_bytes)
            xml = raw_bytes.decode('utf-8', 'replace').lstrip('\ufeff')
            etag = resp_headers.get('ETag', '') if resp_headers else ''
            last_modified = resp_headers.get('Last-Modified', '') if resp_headers else ''
    except urllib.error.HTTPError as exc:
        if exc.code == 304 and isinstance(cache_entry, dict) and cache_entry.get('items'):
            cache_entry['hit'] = True
            return list(cache_entry['items'])[:limit]
        raise

    if re.match(r'\s*(?:<!doctype\s+html\b|<html\b)', xml, re.I):
        raise FeedReturnedHTML('来源返回网页或验证页,不是 RSS')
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
        body_node = next((c for c in e if strip_ns(c.tag) == 'encoded'), None)
        if body_node is None:
            body_node = next((c for c in e if strip_ns(c.tag) == 'content'
                              and c.tag in ('content', '{http://www.w3.org/2005/Atom}content')), None)
        summary_node = first_node(d, 'description', 'summary')
        raw_html = node_markup(summary_node)
        raw_body = node_markup(body_node)
        summary = raw_html or raw_body
        content = raw_body or raw_html
        image = find_image(e, raw_html, raw_body)
        published = next((parsed for name in ('pubDate', 'published')
                          if (parsed := parse_date(node_text(d.get(name))))), None)
        updated = parse_date(node_text(d.get('updated')))
        hn = is_hacker_news({'source': source})
        discovered = published.isoformat() if hn and published else fetched_at
        if hn:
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
    if isinstance(cache_entry, dict):
        cache_entry.update(etag=etag, last_modified=last_modified, items=items, hit=False, fetched_at=time.time())
    return items


def fetch_aihot_items(take=AIHOT_TAKE):
    """历史 AIHOT 抓取解析器(生产已停用,保留供单元测试覆盖)。"""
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


def fetch_all(*, use_cache=True):
    LAST_SOURCE_STATUS.clear()
    t0 = time.monotonic()
    cache = _read_rss_cache() if use_cache else {}

    def _one(entry):
        source, url, cat = entry[0], entry[1], entry[2]
        limit = entry[3] if len(entry) > 3 else PER_FEED
        slot = dict(cache.get(url) or {}) if use_cache else None
        try:
            got = fetch_feed(source, url, cat, limit=limit, cache_entry=slot)
            got.sort(key=lambda x: x.get("_ts") or x.get("discovered_at") or "", reverse=True)
            hit = bool(slot and slot.get('hit'))
            return source, url, got, slot, hit, None
        except Exception as exc:
            return source, url, [], slot, False, exc

    workers = min(max(1, FETCH_WORKERS), max(1, len(FEEDS)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(_one, FEEDS))

    per_feed = []
    cache_dirty = False
    hits = 0
    for source, url, got, slot, hit, err in results:
        if err is None:
            tag = " (304)" if hit else ""
            if hit:
                hits += 1
            elif use_cache and isinstance(slot, dict) and (
                slot.get('etag') or slot.get('last_modified') or source in _SOURCE_MIN_INTERVAL_SEC
            ):
                cache[url] = {
                    'etag': slot.get('etag', ''),
                    'last_modified': slot.get('last_modified', ''),
                    'fetched_at': slot.get('fetched_at') or time.time(),
                    'items': got,
                }
                cache_dirty = True
            print(f"  ✅ {source}: {len(got)} 条{tag}")
            per_feed.append(got)
            LAST_SOURCE_STATUS.append({'source': source, 'ok': True, 'count': len(got)})
        else:
            LAST_SOURCE_STATUS.append({'source': source, 'ok': False, 'error': type(err).__name__})
            print(f"  ⚠️ {source} 抓取失败: {err}")

    if use_cache and cache_dirty:
        _write_rss_cache(cache)

    # 各源轮流取(round-robin),避免高频源刷屏
    all_items = []
    for i in range(max((len(f) for f in per_feed), default=0)):
        for f in per_feed:
            if i < len(f):
                all_items.append(f[i])
    ok_cnt = sum(1 for s in LAST_SOURCE_STATUS if s['ok'])
    print(f"总计 RSS 抓到 {len(all_items)} 条 ({ok_cnt}/{len(LAST_SOURCE_STATUS)} 成功, 304 缓存 {hits} 路, 耗时 {time.monotonic() - t0:.1f}s)")
    return all_items


if __name__ == "__main__":
    for n in fetch_all()[:10]:
        print(f"[{n['source']}] {n['title']}  ({n['time']})")
