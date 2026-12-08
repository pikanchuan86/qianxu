"""Prepare source evidence without inventing dates or counting headlines.

supporting_text is pure and requires 80 substantive CJK characters or 80 words
for alphabetic text, after deduplication. prepare_source copies raw; its injectable
fetcher returns text, published_at and updated_at (plus title/url when available).
MedicalXpress/ScienceDaily require full text and fail closed. Explicit previews,
truncation and paywalls require replacement; failed replacement never falls back.
Completeness metadata records observed signals, not proof of completeness or truth.
No credentials, proxies or model calls are used by this module.
"""

import html
import http.client
import ipaddress
import json
import os
import re
import socket
import time
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit


MIN_SOURCE_CHARS = 80
MIN_SOURCE_WORDS = 80
SOURCE_TEXT_LIMIT = 12_000
ARTICLE_TIMEOUT = 15
MAX_ARTICLE_BYTES = 2_000_000
MAX_REDIRECTS = 4
ARTICLE_UA = 'Mozilla/5.0 (compatible; ai-daily-bot/1.0)'


class SourceEvidenceError(ValueError):
    """A stable, non-sensitive reason code suitable for a retry queue."""

    def __init__(self, code, details=None):
        self.code = code
        self.details = details or {}
        super().__init__(code)


def parse_date(value):
    """Parse explicit RFC822/ISO dates, never a URL or the current clock."""
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        try:
            value = re.sub(r'(\.\d{6})\d+(?=Z|[+-]\d{2}:\d{2}|$)', r'\1', value)
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except (TypeError, ValueError, OverflowError):
            return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def normalized_date(value):
    parsed = parse_date(value)
    return parsed.isoformat() if parsed else ''


def is_hacker_news(raw):
    name = str(raw.get('source') or '').strip().casefold()
    return name in ('hacker news', 'hackernews', 'hn', 'hnrss')


def _is_aggregator(raw):
    return is_hacker_news(raw) or str(raw.get('source') or '').casefold().startswith('aihot')


def _noise_element(tag, attrs):
    tokens = set(re.split(r'\s+', (attrs.get('id', '') + ' ' + attrs.get('class', '')).lower()))
    return tag in {'aside', 'button'} or bool(tokens & {
        'sidebar', 'recommended', 'recommendations', 'related', 'related-posts', 'related-articles',
        'related-guides', 'featured-items', 'is-clickable-card', 'article-card', 'post-card',
        'comments', 'comment', 'top-comment', 'author-bio', 'author-bio-container',
        'advertisement', 'ad-container', 'ad-slot', 'sponsored', 'hype-desk-root',
    })


class _TextParser(HTMLParser):
    BLOCKS = {'p', 'div', 'br', 'li', 'section', 'article', 'blockquote', 'h1', 'h2', 'h3', 'tr', 'button'}
    SKIP = {'head', 'script', 'style', 'noscript', 'template', 'svg', 'nav', 'footer', 'h1'}
    VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}

    def __init__(self, keep_controls=False):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skipped = []
        self.keep_controls = keep_controls

    def handle_starttag(self, tag, attrs):
        noise = _noise_element(tag, {k: v or '' for k, v in attrs})
        if tag in self.SKIP or self.skipped or (noise and not (self.keep_controls and tag == 'button')):
            if not self.skipped:
                self.parts.append('\n')
            if tag not in self.VOID:
                self.skipped.append(tag)
            return
        if tag in self.BLOCKS:
            self.parts.append('\n')

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.skipped:
            if tag in self.skipped:
                index = len(self.skipped) - 1 - self.skipped[::-1].index(tag)
                del self.skipped[index:]
            return
        if tag in self.BLOCKS:
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.skipped:
            self.parts.append(data)


def _remove_script_configs(text):
    """Drop bare JS object/array assignments left behind by feed sanitizers.

    Match syntax, not product names; scan quoted strings and nested delimiters
    so a semicolon or closing brace inside an ad description cannot leak it.
    """
    pattern = re.compile(r'(?m)^[ \t]*(?:(?:window|globalThis)\.[\w$]+|(?:var|let|const)\s+[\w$]+)\s*=\s*(?=[{\[])')
    position = 0
    parts = []
    while True:
        match = pattern.search(text, position)
        if not match:
            parts.append(text[position:])
            break
        parts.append(text[position:match.start()])
        index, depth, quote, escaped = match.end(), 0, '', False
        while index < len(text):
            char = text[index]
            if quote:
                if escaped:
                    escaped = False
                elif char == '\\':
                    escaped = True
                elif char == quote:
                    quote = ''
            elif char in ('"', "'", '`'):
                quote = char
            elif char in '{[':
                depth += 1
            elif char in '}]':
                depth -= 1
                if depth == 0:
                    index += 1
                    break
            index += 1
        if depth:
            # Unclosed configuration is not defensible source evidence.
            parts.append('\n')
            break
        if index < len(text) and text[index] == ';':
            index += 1
        parts.append('\n')
        position = index
    return ''.join(parts)


def _clean_text(value, title='', preserve_markers=False):
    if not isinstance(value, str):
        return ''
    parser = _TextParser(keep_controls=preserve_markers)
    parser.feed(html.unescape(value))
    text = _remove_script_configs(''.join(parser.parts))
    # Retain real anchor labels, discard link targets, image alt text and refs.
    text = re.sub(r'!\[[^\]]*\]\([^)]*\)', '', text)
    text = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', text)
    text = re.sub(r'(?m)^\s*\[[^\]]+\]:\s*\S+.*$', '', text)
    text = re.sub(r'(?i)\b(?:article|comments)\s+url\s*:\s*\S+', '', text)
    text = re.sub(r'(?i)(?:\bpoints|#\s*comments)\s*:\s*[\d,]+', '', text)
    text = re.sub(r'(?i)(?:https?://|ftp://|www\.)[^\s<>\[\]]+', '', text)
    text = re.sub(r'(?im)^\s*(?:article url|comments url|points|#\s*comments)\s*:?\s*$', '', text)
    text = re.sub(r'(?im)^\s*(?:source|来源)\s*[:：][^\n]*$', '', text)
    title_text = _key(_clean_text(title)) if title else ''
    lines = [re.sub(r'\s+', ' ', line).strip(' \t#*_|') for line in text.splitlines()]
    # A title is only removable as an entire block/line. The same words can be
    # the grammatical subject of real evidence (e.g. "Geist Serif is ...").
    ignored = ('null', 'none') if preserve_markers else ('null', 'none', 'more…', 'more...', 'read more')
    return '\n'.join(line for line in lines if line and _key(line) != title_text and line.casefold() not in ignored)


def _substantive_length(text):
    return sum(char.isalnum() for char in text)


def _enough_text(text):
    # This is a minimum evidence budget, not a completeness/factuality claim.
    cjk = len(re.findall(r'[㐀-䶿一-鿿]', text))
    words = len(re.findall(r"[^\W\d_]+(?:['’-][^\W\d_]+)*", text))
    return _substantive_length(text) >= MIN_SOURCE_CHARS and (cjk >= MIN_SOURCE_CHARS or words >= MIN_SOURCE_WORDS)


def _key(text):
    return re.sub(r'\s+', ' ', text).strip().casefold()


def _text_completeness_signals(value):
    text = _clean_text(value, preserve_markers=True)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    signals = []
    # These are UI directives/labels, not a mention of subscriptions in prose.
    paywall = re.compile(
        r'(?i)^(?:please\s+)?(?:subscribe|sign\s?in|log\s?in|register|become (?:a )?(?:member|subscriber))'
        r'(?:\s+now)?\s+(?:to|and)\s+(?:(?:continue|keep)\s+reading|'
        r'(?:read|access|unlock|view)\s+(?:(?:the|this)\s+)?(?:full|complete|rest of the)\s+(?:article|story|report))\b'
        r'|^(?:(?:the|this)\s+)?(?:article|story|content)\s+is\s+(?:only\s+)?(?:available\s+)?(?:to|for)\s+(?:paid\s+)?(?:subscribers|members)\b'
        r'|^(?:订阅|登录|付费|开通会员)(?:后|以|即可)?(?:继续阅读|阅读完整|阅读全文|解锁全文)')
    preview = re.compile(
        r'(?i)^(?:(?:this is|you are reading)\s+(?:only\s+)?(?:a |an )?(?:preview|excerpt)(?:\b|$)'
        r'|(?:(?:article|story)\s+preview(?:\s+only)?|preview\s+only)[.:]?\s*$'
        r'|(?:this |the )?(?:article|story|text) (?:has been|is) (?:truncated|abridged)\b'
        r'|(?:以下|本文|此文)(?:仅为|是)?(?:预览|节选)|全文仅限(?:会员|订阅))')
    for line in lines:
        # Feed serializers may flatten the paywall panel onto the last sentence.
        # Keep quote punctuation attached so a quoted UI example is not a prompt.
        for sentence in re.split(r'(?<=[.!?。！？])\s+', line):
            if paywall.search(sentence):
                signals.append('paywall_prompt')
            if preview.search(sentence):
                signals.append('explicit_preview')
    # Only a trailing standalone CTA is evidence of a feed continuation; a link
    # inside an ordinary sentence or quoted text is not one.
    cta = re.compile(
        r'(?i)^(?:read (?:the )?(?:(?:full|complete) (?:story|article|report)|more)'
        r'|continue reading|keep reading|more|阅读全文|继续阅读|查看全文)'
        r'(?:\s+(?:at|on)\s+[^\n]+)?[.。!！…\s]*$')
    tail = list(lines)
    has_cta = False
    while tail and cta.fullmatch(tail[-1]):
        has_cta = True
        tail.pop()
    if tail:
        # Handle a serializer joining an unfinished sentence and its CTA on one
        # line. A quoted ellipsis is still exempted by the closing-quote check.
        inline_cta = re.search(r'(?i)(?:read (?:the )?(?:(?:full|complete) (?:story|article|report)|more)'
                               r'|continue reading|keep reading|阅读全文|继续阅读|查看全文)', tail[-1])
        if inline_cta and cta.fullmatch(tail[-1][inline_cta.start():]):
            prefix = tail[-1][:inline_cta.start()].rstrip()
            if re.search(r'(?:…|\.{3}|\[(?:…|\.{3})\])["”’»]?[.!?]?$', prefix):
                has_cta = True
                tail[-1] = prefix
    if has_cta:
        signals.append('continuation_cta')
    if tail:
        # A quote that closes after an ellipsis is deliberate quotation, not an
        # unfinished feed sentence. Plain ellipses alone remain ambiguous.
        last = tail[-1]
        closed_quote = bool(re.search(r'(?:…|\.\s*\.\s*\.|\[(?:…|\.{3})\])\s*["”’»][.!?。！？]?$', last))
        if not closed_quote:
            if re.search(r'\[(?:…|\.\s*\.\s*\.)\]\s*$', last):
                signals.append('terminal_omission_marker')
            elif re.search(r'(?:…|\.\s*\.\s*\.)\s*$', last):
                signals.append('terminal_ellipsis')
    return list(dict.fromkeys(signals))


def _signals_incomplete(signals):
    return bool({'paywall_prompt', 'restricted_article', 'explicit_preview', 'terminal_omission_marker',
                 'declared_incomplete'} & set(signals)
                or {'terminal_ellipsis', 'continuation_cta'}.issubset(signals))


def completeness_signals(material):
    """Return local completeness signals from text/HTML or a raw/prepared dict.

    Absence of signals does not prove completeness or truth. Inspect original
    input before truncating to the model budget; a full body outranks its teaser.
    """
    if isinstance(material, str):
        return _text_completeness_signals(material)
    if not isinstance(material, dict):
        return []
    primary = next((material.get(key) for key in ('source_text', 'text', 'content')
                    if isinstance(material.get(key), str) and material.get(key).strip()), '')
    signals = _text_completeness_signals(primary)
    if not _enough_text(_unique_text([primary], limit=None)):
        signals.extend(_text_completeness_signals(material.get('summary') or ''))
    metadata = material.get('source_completeness')
    if isinstance(metadata, dict):
        # Only inherit signals for the selected text, never superseded feed signals.
        signals.extend(signal for signal in metadata.get('signals', []) if isinstance(signal, str))
        if metadata.get('status') == 'incomplete' and not _signals_incomplete(signals):
            signals.append('declared_incomplete')
    return list(dict.fromkeys(signals))


def is_incomplete(material):
    """Whether explicit truncation/preview/paywall evidence requires full text."""
    return _signals_incomplete(completeness_signals(material))


def _unique_text(values, title='', limit=SOURCE_TEXT_LIMIT):
    """Prefer content, suppress duplicate/contained summaries and repeated sentences."""
    texts = []
    for value in values:
        text = _clean_text(value, title)
        key = _key(text)
        if not key or any(key in _key(previous) for previous in texts):
            continue
        texts = [previous for previous in texts if _key(previous) not in key]
        texts.append(text)
    sentences, seen = [], set()
    for text in texts:
        for part in re.split(r'\n+|(?<=[.!?])\s+|(?<=[。！？])', text):
            part = part.strip()
            key = _key(part)
            if key and key not in seen:
                sentences.append(part)
                seen.add(key)
    return '\n'.join(sentences)[:limit].strip()


def _raw_text(raw, limit=SOURCE_TEXT_LIMIT):
    if 'source_text' in raw:
        values = [raw.get('source_text')]
    else:
        content, summary = raw.get('content'), raw.get('summary')
        values = [content, summary]
        if _enough_text(_unique_text([content], limit=None)) and is_incomplete(summary or ''):
            values = [content]
    return _unique_text(values, raw.get('title') or '', limit=limit)


def supporting_text(raw):
    """Return evidence or raise incomplete_source / insufficient_source."""
    signals = completeness_signals(raw)
    if _signals_incomplete(signals):
        raise SourceEvidenceError('incomplete_source', {'source_completeness': {
            'status': 'incomplete', 'signals': signals, 'fetch_reasons': ['incomplete_source']}})
    text = _raw_text(raw)
    if not _enough_text(text):
        raise SourceEvidenceError('insufficient_source')
    return text


class _ArticleParser(_TextParser):
    """Track candidate body ownership; an article card is not the page article."""

    def __init__(self):
        # Preserve access prompts inside controls until completeness is checked.
        super().__init__(keep_controls=True)
        self.meta, self.scripts = {}, []
        self.canonical, self.page_headings = '', []
        self.json_buffer, self.heading = None, None
        self.elements, self.active, self.bodies = [], [], []

    def handle_starttag(self, tag, attrs):
        attrs = {key.lower(): value or '' for key, value in attrs}
        if tag == 'meta':
            key = (attrs.get('property') or attrs.get('name') or attrs.get('itemprop', '')).lower()
            self.meta.setdefault(key, attrs.get('content', ''))
        if tag == 'link' and attrs.get('rel', '').lower() == 'canonical':
            self.canonical = attrs.get('href', '')
        if tag == 'script' and attrs.get('type', '').lower().split(';')[0] == 'application/ld+json':
            self.json_buffer = []
        if tag in ('h1', 'h2', 'h3') and not self.skipped:
            self.heading = {'tag': tag, 'parts': [], 'owners': list(self.active), 'links': [],
                            'leading': {id(item): _substantive_length(''.join(self.parts[item['start']:])) < 40
                                        for item in self.active}}
        if tag == 'a' and self.heading and attrs.get('href'):
            self.heading['links'].append(attrs['href'])
        if tag not in self.VOID:
            self.elements.append(tag)
        super().handle_starttag(tag, list(attrs.items()))
        identifiers = set(re.split(r'\s+', (attrs.get('id', '') + ' ' + attrs.get('class', '')).lower()))
        if 'articlebody' in attrs.get('itemprop', '').lower().split() or identifiers & {
                'paragraph', 'story_text', 'article-body', 'article__body', 'article-content',
                'entry-content', 'story-body', 'article__content', 'post-content'}:
            priority = 3
        elif tag == 'article':
            priority = 2
        elif tag == 'main':
            priority = 1
        else:
            priority = 0
        if priority and not self.skipped:
            owner = next((item for item in reversed(self.active) if item['tag'] == 'article'), None)
            candidate = {'tag': tag, 'depth': len(self.elements), 'priority': priority,
                         'start': len(self.parts), 'headings': [], 'owner': owner,
                         'in_main': 'main' in self.elements, 'child_articles': False}
            if tag == 'article':
                for parent in self.active:
                    parent['child_articles'] = True
            self.active.append(candidate)

    def handle_data(self, data):
        if self.json_buffer is not None:
            self.json_buffer.append(data)
        if self.heading and (not self.skipped or self.skipped[0] == 'h1'):
            self.heading['parts'].append(data)
        super().handle_data(data)

    def handle_endtag(self, tag):
        if tag == 'script' and self.json_buffer is not None:
            try:
                self.scripts.append(json.loads(''.join(self.json_buffer)))
            except (ValueError, RecursionError):
                pass
            self.json_buffer = None
        if self.heading and self.heading['tag'] == tag:
            heading = {'tag': tag, 'text': _clean_text(''.join(self.heading['parts'])),
                       'links': self.heading['links']}
            for candidate in self.heading['owners']:
                # Do not attribute a nested recommendation's heading to its parent.
                if candidate is self.heading['owners'][-1] or tag == 'h1':
                    candidate['headings'].append({**heading, 'leading': self.heading['leading'][id(candidate)]})
            if tag == 'h1' and heading['text']:
                self.page_headings.append(heading['text'])
            self.heading = None
        if tag in self.elements:
            index = len(self.elements) - 1 - self.elements[::-1].index(tag)
            while self.active and self.active[-1]['depth'] > index:
                candidate = self.active.pop()
                candidate['text'] = ''.join(self.parts[candidate['start']:])
                self.bodies.append(candidate)
            del self.elements[index:]
        super().handle_endtag(tag)

    def close(self):
        super().close()
        for candidate in self.active:
            candidate['text'] = ''.join(self.parts[candidate['start']:])
            self.bodies.append(candidate)
        self.active.clear()


def _json_nodes(value):
    # Iterative traversal avoids pathological JSON recursion on untrusted pages.
    pending = [value]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            yield node
            pending.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            pending.extend(reversed(node))


_TRACKING_QUERY = frozenset({
    'utm_source', 'utm_medium', 'utm_campaign', 'utm_term', 'utm_content', 'utm_id',
    'fbclid', 'gclid', 'mc_cid', 'mc_eid', 'traffic_source', 'at_medium', 'at_campaign',
})


def _same_article_url(left, right):
    def identity(value):
        parsed = urlsplit(value)
        qs = sorted((k.lower(), v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
                    if k.lower() not in _TRACKING_QUERY)
        # Publishers sometimes emit http schema IDs or strip tracking params in canonical URLs.
        return ((parsed.hostname or '').lower().removeprefix('www.'), parsed.path.rstrip('/'), urlencode(qs))
    try:
        return bool(left and right) and identity(left) == identity(right)
    except ValueError:
        return False


def _title_tokens(title):
    stop = {'a', 'an', 'and', 'are', 'as', 'at', 'be', 'by', 'for', 'from', 'has', 'have', 'how',
            'in', 'is', 'it', 'its', 'of', 'on', 'or', 'that', 'the', 'their', 'this', 'to', 'was',
            'what', 'when', 'which', 'who', 'will', 'with', 's', 'new', 'introducing'}
    return {word for word in re.findall(r'[^\W_]+', html.unescape(title).casefold()) if word not in stop}


def _titles_match(expected, actual):
    left, right = _title_tokens(expected), _title_tokens(actual)
    if not left or not right:
        return _key(expected) == _key(actual)
    return len(left & right) / min(len(left), len(right)) >= 0.6


def _body_matches_title(title, text):
    """A lexical identity guard, not a semantic claim validator."""
    tokens = _title_tokens(title)
    if not tokens:
        return True
    if re.search(r'[㐀-䶿一-鿿]', title):
        # Do not invent a CJK tokenizer or cross-language equivalence here.
        return True
    shared = tokens & _title_tokens(text)
    return len(shared) >= min(2, len(tokens)) and len(shared) / len(tokens) >= 0.2


def _body_identity(candidate, title, url, article_count):
    if candidate['child_articles']:
        return False
    owner = candidate if candidate['tag'] == 'article' else candidate['owner']
    if owner:
        headings = owner['headings']
        heading = next((item for item in headings if item['tag'] == 'h1'),
                       next((item for item in headings if item['leading'] and item['links']), None))
        if heading:
            if title and not _titles_match(title, heading['text']):
                return False
            if url and heading['links'] and not any(_same_article_url(url, urljoin(url, link)) for link in heading['links']):
                return False
        elif article_count > 1:
            return False
    return True


def parse_article(document, url=''):
    """Extract the current article, never prefer a sidebar by selector priority."""
    parser = _ArticleParser()
    parser.feed(document)
    parser.close()
    title = parser.meta.get('og:title') or parser.meta.get('twitter:title') or next(iter(parser.page_headings), '')
    title = _clean_text(title)
    canonical = urljoin(url, parser.canonical or parser.meta.get('og:url', ''))
    if url and canonical and not _same_article_url(url, canonical):
        req_parts, can_parts = urlsplit(url), urlsplit(canonical)
        can_slug = _title_tokens(can_parts.path.replace('-', ' ').replace('/', ' '))
        req_slug = _title_tokens(req_parts.path.replace('-', ' ').replace('/', ' '))
        title_toks = _title_tokens(title)
        syndicated_match = (
            bool(req_parts.hostname)
            and bool(can_parts.hostname)
            and req_parts.hostname.lower() != can_parts.hostname.lower()
            and bool(can_slug)
            and bool(can_slug & req_slug)
            and bool(can_slug & title_toks)
        )
        if not syndicated_match:
            raise SourceEvidenceError('source_identity_mismatch')
    candidates = []
    for script in parser.scripts:
        for node in _json_nodes(script):
            types = node.get('@type', [])
            types = [types] if isinstance(types, str) else types
            if not isinstance(types, list):
                continue
            is_article = any(str(kind).lower().rsplit('/', 1)[-1] in (
                'article', 'newsarticle', 'scholarlyarticle', 'report', 'blogposting',
                'medicalscholarlyarticle', 'techarticle', 'analysisnewsarticle') for kind in types)
            if not is_article and not isinstance(node.get('articleBody'), str):
                continue
            identity = node.get('url') or node.get('mainEntityOfPage') or node.get('@id') or ''
            if isinstance(identity, dict):
                identity = identity.get('@id') or identity.get('url') or ''
            identity = urljoin(url, identity) if isinstance(identity, str) else ''
            matches = _same_article_url(identity, url)
            headline = node.get('headline') or ''
            if url and identity and not matches:
                continue
            if title and headline and not _titles_match(title, headline):
                continue
            if not matches and not headline:
                continue
            candidates.append((matches, bool(node.get('articleBody')), node))
    article = max(candidates, key=lambda item: item[:2])[2] if candidates else {}
    title = title or _clean_text(article.get('headline') or '')
    published = normalized_date(article.get('datePublished'))
    updated = normalized_date(article.get('dateModified'))
    if not published:
        published = next((date for key in ('article:published_time', 'datepublished', 'citation_publication_date',
                                           'dc.date.issued', 'dcterms.issued', 'pubdate')
                          if (date := normalized_date(parser.meta.get(key)))), '')
    if not updated:
        updated = next((date for key in ('article:modified_time', 'datemodified', 'dc.date.modified', 'dcterms.modified')
                        if (date := normalized_date(parser.meta.get(key)))), '')
    selected_material = article.get('articleBody') or ''
    text = _unique_text([selected_material], title, limit=None)
    if text and title and not _body_matches_title(title, text):
        text, selected_material = '', ''
    signals = completeness_signals(selected_material)
    # A truncated JSON-LD body may coexist with the complete visible article.
    if not _enough_text(text) or _signals_incomplete(signals):
        bodies = []
        article_count = sum(body['tag'] == 'article' for body in parser.bodies)
        for body in parser.bodies:
            if not _body_identity(body, title, url, article_count):
                continue
            cleaned = _unique_text([body['text']], title, limit=None)
            if title and not _body_matches_title(title, cleaned):
                continue
            bodies.append((body['in_main'], body['priority'], len(cleaned), cleaned, body['text']))
        if bodies:
            selected = max(bodies, key=lambda item: item[:3])
            text, selected_material = selected[3:]
            signals = completeness_signals(selected_material)
    restricted = article.get('isAccessibleForFree')
    if restricted is False or (isinstance(restricted, str) and restricted.casefold() == 'false'):
        signals.append('restricted_article')
    # Also inspect explicit access prompts outside the selected body (e.g. the
    # subscription panel replacing a paywalled tail), but not unrelated CTAs.
    signals.extend(signal for signal in completeness_signals(''.join(parser.parts))
                   if signal in ('paywall_prompt', 'explicit_preview'))
    signals = list(dict.fromkeys(signals))
    metadata = {'status': 'incomplete' if _signals_incomplete(signals) else 'no_known_incompleteness',
                'signals': signals, 'model_text_limited': len(text) > SOURCE_TEXT_LIMIT}
    if _signals_incomplete(signals):
        raise SourceEvidenceError('incomplete_source', {'source_completeness': metadata})
    return {'text': text[:SOURCE_TEXT_LIMIT].strip(), 'title': title,
            'published_at': published, 'updated_at': updated,
            'url': url, 'canonical_url': canonical, 'source_completeness': metadata}


def _public_target(url):
    """Resolve once, reject every non-public result, and return pinned addresses."""
    if not isinstance(url, str) or len(url) > 8192 or re.search(r'[\s\\\x00-\x1f\x7f]', url):
        raise SourceEvidenceError('unsafe_source_url')
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or '').rstrip('.').encode('idna').decode('ascii').lower()
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    except (ValueError, UnicodeError):
        raise SourceEvidenceError('unsafe_source_url') from None
    if parsed.scheme not in ('http', 'https') or not host or parsed.username is not None or parsed.password is not None:
        raise SourceEvidenceError('unsafe_source_url')
    if port != (443 if parsed.scheme == 'https' else 80) or '%' in host or host == 'localhost' or host.endswith(('.localhost', '.local', '.internal')):
        raise SourceEvidenceError('unsafe_source_url')
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        if '.' not in host:
            raise SourceEvidenceError('unsafe_source_url') from None
        try:
            addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError:
            raise SourceEvidenceError('source_dns_failed') from None
    else:
        addresses = [(socket.AF_INET6 if literal.version == 6 else socket.AF_INET, socket.SOCK_STREAM,
                      socket.IPPROTO_TCP, '', (host, port, 0, 0) if literal.version == 6 else (host, port))]
    if not addresses:
        raise SourceEvidenceError('source_dns_failed')
    for _, _, _, _, address in addresses:
        try:
            ip = ipaddress.ip_address(address[0])
            public = ip.is_global and not ip.is_multicast and not ip.is_reserved
            if isinstance(ip, ipaddress.IPv6Address):
                # Exclude transition mechanisms that can tunnel a private IPv4.
                public = public and not (ip.ipv4_mapped or ip.sixtofour or ip.teredo)
                public = public and ip not in ipaddress.ip_network('64:ff9b::/96')
        except ValueError:
            public = False
        if not public:
            raise SourceEvidenceError('unsafe_source_url')
    return parsed, host, port, addresses


def _pinned_socket(addresses, timeout):
    for family, socktype, protocol, _, address in addresses:
        connection = socket.socket(family, socktype, protocol)
        try:
            connection.settimeout(timeout)
            connection.connect(address)
            return connection
        except OSError:
            connection.close()
    raise SourceEvidenceError('source_connect_failed')


_PROXY_PREFERRED_HOSTS = set()


def _system_proxy(scheme):
    proxies = urllib.request.getproxies()
    raw = proxies.get(scheme) or proxies.get('https') or proxies.get('http') or ''
    if not raw:
        return None
    parsed = urlsplit(raw if '://' in raw else 'http://' + raw)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or not parsed.port:
        return None
    return parsed.hostname, parsed.port


def _open_connection(parsed, host, port, addresses, timeout, via_proxy=None):
    if via_proxy is not None:
        proxy_host, proxy_port = via_proxy
        if parsed.scheme == 'https':
            connection = http.client.HTTPSConnection(proxy_host, port=proxy_port, timeout=timeout)
            connection.set_tunnel(host, port)
            target = urlunsplit(('', '', parsed.path or '/', parsed.query, ''))
            return connection, target
        connection = http.client.HTTPConnection(proxy_host, port=proxy_port, timeout=timeout)
        return connection, urlunsplit((parsed.scheme, f'{host}:{port}' if port != 80 else host, parsed.path or '/', parsed.query, ''))
    connection_type = http.client.HTTPSConnection if parsed.scheme == 'https' else http.client.HTTPConnection
    connection = connection_type(host, port=port, timeout=timeout)
    connection._create_connection = lambda _address, timeout, _source=None: _pinned_socket(addresses, timeout)
    target = urlunsplit(('', '', parsed.path or '/', parsed.query, ''))
    return connection, target


def fetch_article(url):
    """Fetch bounded public HTML, pin DNS and validate every redirect.

    Validates public IP before connecting; uses configured system proxy directly
    when AID_FETCH_VIA_PROXY=1 or after a domain fails direct connect, preserving
    all SSRF, size, content-type, redirect and no-credential limits.
    """
    deadline = time.monotonic() + ARTICLE_TIMEOUT
    current = url
    prefer_proxy_global = os.environ.get('AID_FETCH_VIA_PROXY', '0') == '1'
    headers = {
        'User-Agent': ARTICLE_UA,
        'Accept': 'text/html, application/xhtml+xml',
        'Accept-Encoding': 'identity',
        'Connection': 'close',
    }
    for redirect in range(MAX_REDIRECTS + 1):
        parsed, host, port, addresses = _public_target(current)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SourceEvidenceError('source_timeout')
        proxy = _system_proxy(parsed.scheme)
        host_key = host.lower()
        if proxy and (prefer_proxy_global or host_key in _PROXY_PREFERRED_HOSTS):
            attempts = [(proxy, remaining), (None, min(remaining, 2.5))]
        elif proxy:
            attempts = [(None, min(remaining, 2.5)), (proxy, remaining)]
        else:
            attempts = [(None, remaining)]
        response = None
        connection = None
        last_exc = None
        for via_proxy, attempt_timeout in attempts:
            rem = min(attempt_timeout, deadline - time.monotonic())
            if rem <= 0:
                last_exc = SourceEvidenceError('source_timeout')
                break
            conn, target = _open_connection(parsed, host, port, addresses, rem, via_proxy=via_proxy)
            try:
                conn.request('GET', target, headers=headers)
                response = conn.getresponse()
                connection = conn
                if via_proxy is not None:
                    _PROXY_PREFERRED_HOSTS.add(host_key)
                last_exc = None
                break
            except SourceEvidenceError as exc:
                conn.close()
                if exc.code == 'source_connect_failed' and via_proxy is None and proxy:
                    last_exc = exc
                    continue
                raise
            except (TimeoutError, socket.timeout, OSError, ValueError, http.client.HTTPException) as exc:
                conn.close()
                last_exc = exc
                continue
        if response is None:
            if isinstance(last_exc, SourceEvidenceError):
                raise last_exc
            if isinstance(last_exc, (TimeoutError, socket.timeout)):
                raise SourceEvidenceError('source_timeout') from None
            raise SourceEvidenceError('source_fetch_failed') from None
        try:
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader('Location')
                if not location or redirect == MAX_REDIRECTS:
                    raise SourceEvidenceError('source_redirect_limit')
                current = urljoin(current, location)
                continue
            if response.status != 200:
                raise SourceEvidenceError('source_http_error')
            content_type = response.getheader('Content-Type', '').lower()
            if content_type.split(';')[0].strip() not in ('text/html', 'application/xhtml+xml'):
                raise SourceEvidenceError('source_not_html')
            if response.getheader('Content-Encoding', 'identity').lower() not in ('identity', ''):
                raise SourceEvidenceError('source_encoding_unsupported')
            length = response.getheader('Content-Length', '')
            if length.isdigit() and int(length) > MAX_ARTICLE_BYTES:
                raise SourceEvidenceError('source_too_large')
            chunks, size = [], 0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SourceEvidenceError('source_timeout')
                if connection.sock is not None:
                    connection.sock.settimeout(remaining)
                chunk = response.read1(min(65_536, MAX_ARTICLE_BYTES + 1 - size))
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_ARTICLE_BYTES:
                    raise SourceEvidenceError('source_too_large')
                chunks.append(chunk)
            charset = re.search(r'charset\s*=\s*[\"\']?([\w-]+)', content_type)
            encoding = charset.group(1) if charset else 'utf-8'
            try:
                document = b''.join(chunks).decode(encoding, 'replace')
            except LookupError:
                raise SourceEvidenceError('source_encoding_unsupported') from None
            return parse_article(document, current)
        except SourceEvidenceError:
            raise
        except (TimeoutError, socket.timeout):
            raise SourceEvidenceError('source_timeout') from None
        except (OSError, ValueError, http.client.HTTPException):
            raise SourceEvidenceError('source_fetch_failed') from None
        finally:
            connection.close()
    raise SourceEvidenceError('source_redirect_limit')


def _requires_full_text(raw):
    name = str(raw.get('source') or '').replace(' ', '').casefold()
    try:
        host = (urlsplit(raw.get('url') or '').hostname or '').lower().rstrip('.')
    except ValueError:
        host = ''
    medical = name in ('medicalxpress', 'sciencedaily') or any(
        host == domain or host.endswith('.' + domain) for domain in ('medicalxpress.com', 'sciencedaily.com'))
    return medical or bool(raw.get('requires_full_text'))


def prepare_source(raw, fetcher=None):
    """Return a copied raw with cleaned content, source_text and explicit dates.

    date_basis is feed_published, article_published, or unknown. A legacy _ts is
    accepted only for non-aggregators without a usable explicit published_at.
    Fetch failure falls back only to sufficient feed without incompleteness
    signals when full text is not required. Explicitly incomplete input or fetched
    articles fail with incomplete_source; errors carry source_completeness details.
    Successful metadata says no_known_incompleteness, never asserts truth/fullness.
    """
    result = dict(raw)
    aggregate = _is_aggregator(raw)
    published = normalized_date(raw.get('published_at'))
    basis = 'article_published' if raw.get('date_basis') == 'article_published' else 'feed_published'
    if is_hacker_news(raw) and basis != 'article_published':
        published = ''
    if not published and not aggregate:
        published = normalized_date(raw.get('_ts'))
        basis = 'feed_published'
    updated = normalized_date(raw.get('updated_at'))
    if is_hacker_news(raw) and basis != 'article_published':
        updated = ''
    discovered = normalized_date(raw.get('discovered_at'))
    if not discovered and aggregate:
        discovered = normalized_date(raw.get('_ts'))
    discovered = discovered or datetime.now(timezone.utc).isoformat()
    feed_text = _raw_text(raw)
    feed_signals = completeness_signals(raw)
    feed_incomplete = _signals_incomplete(feed_signals)
    full_text = _requires_full_text(raw)
    feed_sufficient = _enough_text(feed_text)
    fetch_reasons = []
    if feed_incomplete:
        fetch_reasons.append('incomplete_feed')
    if not feed_sufficient:
        fetch_reasons.append('insufficient_feed')
    if full_text:
        fetch_reasons.append('full_text_required')
    if is_hacker_news(raw):
        fetch_reasons.append('aggregator_original')
    elif aggregate and not published:
        fetch_reasons.append('missing_original_date')
    source_text, source_kind = feed_text, 'feed'
    source_completeness = {
        'status': 'incomplete' if feed_incomplete else 'no_known_incompleteness',
        'signals': list(feed_signals), 'feed_signals': list(feed_signals),
        'article_signals': [], 'fetch_reasons': fetch_reasons,
        'model_text_limited': len(_raw_text(raw, limit=None)) > SOURCE_TEXT_LIMIT,
    }
    result.pop('source_fetch_error', None)
    if fetch_reasons:
        error = ''
        try:
            article = (fetcher or fetch_article)(raw.get('url') or '')
            if not isinstance(article, dict):
                raise SourceEvidenceError('source_invalid_response')
            article_signals = completeness_signals(article)
            source_completeness['article_signals'] = article_signals
            if _signals_incomplete(article_signals):
                raise SourceEvidenceError('incomplete_source')
            unbounded_text = _unique_text([article.get('text')], raw.get('title') or '', limit=None)
            article_text = unbounded_text[:SOURCE_TEXT_LIMIT].strip()
            title, article_title = raw.get('title') or '', article.get('title') or ''
            if title and article_title and not _titles_match(title, article_title):
                raise SourceEvidenceError('source_identity_mismatch')
            if article.get('url') and raw.get('url') and not _same_article_url(article['url'], raw['url']):
                if not (title and article_title and _titles_match(title, article_title)):
                    raise SourceEvidenceError('source_identity_mismatch')
            if _enough_text(article_text) and title and not _body_matches_title(title, article_text):
                raise SourceEvidenceError('source_identity_mismatch')
            article_published = normalized_date(article.get('published_at'))
            article_updated = normalized_date(article.get('updated_at'))
            if article_published:
                published, basis = article_published, 'article_published'
            if article_updated:
                updated = article_updated
            if _enough_text(article_text):
                source_text, source_kind = article_text, 'article'
                article_metadata = article.get('source_completeness') or {}
                source_completeness.update(
                    status='no_known_incompleteness', signals=article_signals,
                    model_text_limited=(len(unbounded_text) > SOURCE_TEXT_LIMIT
                                        or bool(article_metadata.get('model_text_limited'))))
            else:
                error = 'insufficient_source'
        except SourceEvidenceError as exc:
            error = exc.code
            metadata = exc.details.get('source_completeness', {})
            if isinstance(metadata, dict) and metadata.get('signals'):
                source_completeness['article_signals'] = metadata['signals']
        except Exception:
            # Never copy URLs, keys or potentially sensitive exception messages.
            error = 'source_fetch_failed'
        if error:
            details = {'source_completeness': source_completeness, 'fetch_error': error}
            if error == 'source_identity_mismatch':
                source_completeness['status'] = 'unverified'
                raise SourceEvidenceError(error, details)
            if feed_incomplete or error == 'incomplete_source':
                source_completeness.update(status='incomplete', signals=list(dict.fromkeys(
                    feed_signals + source_completeness['article_signals'])))
                raise SourceEvidenceError('incomplete_source', details)
            if full_text:
                raise SourceEvidenceError('full_text_required', details)
            if not feed_sufficient:
                raise SourceEvidenceError('insufficient_source', details)
            result['source_fetch_error'] = error
    result.update(content=source_text, source_text=source_text, source_kind=source_kind,
                  source_completeness=source_completeness,
                  published_at=published, updated_at=updated, discovered_at=discovered,
                  date_basis=(basis if published else 'unknown'), _ts=published)
    result['source_text'] = supporting_text(result)
    result['content'] = result['source_text']
    return result
