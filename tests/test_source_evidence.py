import io
import json
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fetch_rss as rss
import source_evidence as evidence


BODY = ('Researchers compared two independently measured samples and reported the observed differences. '
        'The report describes the methods, the number of observations, and the limitations of the analysis. '
        'Each instrument was calibrated before collection, and a separate operator checked the recorded values. '
        'The team published the sampling conditions so that other laboratories could repeat the experiment. '
        'Measurements were collected over several sessions rather than relying on a single reading. '
        'The authors explain that the measured effect may depend on the preparation procedure and cannot yet '
        'be generalized to production equipment. They recommend additional independent measurements before '
        'deciding whether the result supports a practical engineering change.')
OLD = '2017-03-04T10:30:00+00:00'
NEW = '2026-10-30T09:00:00+00:00'


def raw(**overrides):
    item = {'title': 'A report on a measured experiment', 'content': BODY, 'summary': BODY,
            'url': 'https://example.org/report', 'source': 'Example', 'published_at': OLD,
            'updated_at': '', 'discovered_at': NEW, 'date_basis': 'feed_published', '_ts': OLD}
    item.update(overrides)
    return item


class OfflineTest(unittest.TestCase):
    def setUp(self):
        # A missed mock is a test failure, never an accidental real request.
        for target in ('socket.getaddrinfo', 'socket.socket', 'urllib.request.urlopen'):
            guard = patch(target, side_effect=AssertionError('HTTP/DNS must be mocked'))
            guard.start()
            self.addCleanup(guard.stop)

    def assert_code(self, code, function, *args, **kwargs):
        with self.assertRaises(evidence.SourceEvidenceError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)


class SourceEvidenceTests(OfflineTest):
    def test_valid_material_passes_and_input_is_not_mutated(self):
        item = raw(content='<p>' + BODY + '</p>')
        before = dict(item)
        fetcher = Mock(side_effect=AssertionError('No full text needed'))
        prepared = evidence.prepare_source(item, fetcher)
        self.assertEqual(item, before)
        self.assertIsNot(prepared, item)
        self.assertEqual(prepared['source_kind'], 'feed')
        self.assertEqual(prepared['_ts'], OLD)
        self.assertEqual(prepared['source_text'], evidence.supporting_text(item))
        self.assertNotIn('<p>', prepared['source_text'])
        self.assertNotIn(item['title'], prepared['source_text'])
        fetcher.assert_not_called()

    def test_different_valid_source_material_is_not_a_fixed_fact_allowlist(self):
        for content in (
                'Engineers released an open design for a battery enclosure. The specification lists the material '
                'composition, operating conditions and mechanical test results with their measurement uncertainty. '
                'It also provides assembly drawings and describes how the fasteners connect each panel to the frame. '
                'The team tested the enclosure at several temperatures and recorded the changes in dimensions. '
                'A separate laboratory will repeat the vibration tests before the design is used in a vehicle. '
                'The current document describes a prototype and makes no claim about commercial availability. '
                'Future revisions will include the remaining water ingress and corrosion test results.',
                '研究人员对不同环境条件下的材料性能进行了对照实验，并详细记录了测试设备、采样方式和观测结果。'
                '实验报告同时说明样本数量有限，当前结果还需要在其他生产条件下重复验证，不能直接推断所有实际应用的表现。'):
            with self.subTest(content=content[:15]):
                prepared = evidence.prepare_source(raw(content=content, summary=''), Mock())
                self.assertGreaterEqual(sum(char.isalnum() for char in prepared['source_text']), 80)

    def test_duplicate_short_summary_and_content_do_not_pass(self):
        short = 'A small experiment reported an uncertain preliminary result.'
        self.assert_code('insufficient_source', evidence.supporting_text,
                         raw(content=short, summary='<p>' + short + '</p>'))
        self.assert_code('insufficient_source', evidence.supporting_text,
                         raw(content=(short + '\n') * 20, summary=''))

    def test_overlapping_summary_does_not_inflate_length(self):
        short = 'A small experiment reported an uncertain preliminary result.'
        self.assert_code('insufficient_source', evidence.supporting_text,
                         raw(summary=short[:35], content=short))

    def test_title_of_one_hundred_characters_is_not_support(self):
        title = 'Study investigates uncertain findings in preliminary animal models ' * 2
        self.assertGreaterEqual(len(title), 100)
        self.assert_code('insufficient_source', evidence.supporting_text,
                         raw(title=title, content='<h1>' + title + '</h1>', summary=title))

    def test_links_hn_metadata_and_html_noise_are_not_support(self):
        material = ('<p>Article URL: <a href="https://example.org/' + 'x' * 120 + '">https://example.org/' +
                    'x' * 120 + '</a></p><p>Comments URL: https://news.ycombinator.com/item?id=123</p>'
                    '<p>Points: 123</p><p># Comments: 456</p><script>' + BODY + '</script><style>' + BODY + '</style>')
        self.assert_code('insufficient_source', evidence.supporting_text, raw(summary=material, content=material))
        self.assert_code('insufficient_source', evidence.supporting_text,
                         raw(summary='', content=('https://example.org/' + 'a' * 130 + ' ') * 10))

    def test_hn_metadata_removed_but_actual_body_retained(self):
        prepared = evidence.prepare_source(raw(content=BODY + '\nArticle URL: https://example.org/report\n'
                                              'Comments URL: https://news.ycombinator.com/item?id=123\n'
                                              'Points: 123\n# Comments: 456', summary=''), Mock())
        for unwanted in ('Article URL', 'Comments URL', 'Points', '# Comments', 'https://'):
            self.assertNotIn(unwanted, prepared['source_text'])

    def test_escaped_markup_markdown_and_repeated_body_are_cleaned(self):
        material = '&lt;p&gt;' + BODY + '&lt;/p&gt; [reference](https://example.org/ref)'
        text = evidence.supporting_text(raw(content=material, summary=BODY))
        self.assertNotIn('https://', text)
        self.assertNotIn('<p>', text)
        self.assertEqual(text.count('Researchers compared'), 1)

    def test_long_content_keeps_tail_after_1400_chars(self):
        content = ' '.join(f'Observation {index} describes separately recorded evidence.' for index in range(50))
        content += ' The final paragraph explains a limitation found only at the end.'
        prepared = evidence.prepare_source(raw(content=content, summary=''), Mock())
        self.assertGreater(len(prepared['source_text']), 1400)
        self.assertIn('limitation found only at the end', prepared['source_text'])
        huge = ' '.join(f'Measurement {index} was collected under a separate condition.' for index in range(600))
        self.assertLessEqual(len(evidence.supporting_text(raw(content=huge, summary=''))), 12000)

    def test_missing_publication_stays_empty_even_with_updated_and_dated_url(self):
        prepared = evidence.prepare_source(raw(published_at='', _ts='', updated_at=NEW,
                                              url='https://example.org/2024/03/21/report'), Mock())
        self.assertEqual(prepared['published_at'], '')
        self.assertEqual(prepared['_ts'], '')
        self.assertEqual(prepared['date_basis'], 'unknown')
        self.assertEqual(prepared['updated_at'], NEW)

    def test_ordinary_legacy_retry_date_is_supported(self):
        prepared = evidence.prepare_source(raw(published_at=''), Mock())
        self.assertEqual(prepared['published_at'], OLD)
        self.assertEqual(prepared['date_basis'], 'feed_published')

    def test_aihot_explicit_publication_is_retained_but_legacy_timestamp_is_not(self):
        fetcher = Mock(side_effect=AssertionError('Explicit publication already provided'))
        prepared = evidence.prepare_source(raw(source='AIHOT精选'), fetcher)
        self.assertEqual(prepared['published_at'], OLD)
        self.assertEqual(prepared['_ts'], OLD)
        fetcher.assert_not_called()
        prepared = evidence.prepare_source(raw(source='AIHOT精选', published_at='', _ts=NEW),
                                           Mock(return_value={'text': BODY, 'published_at': '', 'updated_at': ''}))
        self.assertEqual(prepared['published_at'], '')
        self.assertEqual(prepared['_ts'], '')

    def test_unknown_basis_with_legacy_feed_date_becomes_feed_published(self):
        prepared = evidence.prepare_source(raw(published_at='', date_basis='unknown'), Mock())
        self.assertEqual(prepared['published_at'], OLD)
        self.assertEqual(prepared['date_basis'], 'feed_published')

    def test_hn_old_article_uses_original_date_and_always_fetches(self):
        fetcher = Mock(return_value={'text': BODY, 'published_at': OLD, 'updated_at': ''})
        prepared = evidence.prepare_source(raw(source='Hacker News', _ts=NEW, published_at=NEW), fetcher)
        fetcher.assert_called_once_with('https://example.org/report')
        self.assertEqual(prepared['_ts'], OLD)
        self.assertEqual(prepared['published_at'], OLD)
        self.assertEqual(prepared['discovered_at'], NEW)
        self.assertEqual(prepared['date_basis'], 'article_published')
        self.assertEqual(prepared['source_kind'], 'article')

    def test_hn_no_original_date_does_not_use_submission_or_modification(self):
        fetcher = Mock(return_value={'text': BODY, 'published_at': '', 'updated_at': NEW})
        prepared = evidence.prepare_source(raw(source='Hacker News', _ts=NEW, published_at=NEW,
                                              discovered_at=''), fetcher)
        self.assertEqual(prepared['published_at'], '')
        self.assertEqual(prepared['_ts'], '')
        self.assertEqual(prepared['updated_at'], NEW)
        self.assertEqual(prepared['discovered_at'], NEW)
        self.assertEqual(prepared['date_basis'], 'unknown')

    def test_hn_fetch_failure_with_real_feed_material_keeps_unknown_date(self):
        prepared = evidence.prepare_source(raw(source='Hacker News', published_at=NEW, _ts=NEW),
                                           Mock(side_effect=TimeoutError('secret-query-key')))
        self.assertEqual(prepared['_ts'], '')
        self.assertEqual(prepared['source_fetch_error'], 'source_fetch_failed')
        self.assertEqual(prepared['source_kind'], 'feed')
        self.assertNotIn('secret-query-key', repr(prepared))

    def test_insufficient_feed_requires_successful_article(self):
        prepared = evidence.prepare_source(raw(content='Only a short excerpt.', summary=''),
                                           Mock(return_value={'text': BODY, 'published_at': OLD, 'updated_at': NEW}))
        self.assertEqual(prepared['source_kind'], 'article')
        self.assertEqual(prepared['updated_at'], NEW)
        self.assert_code('insufficient_source', evidence.prepare_source,
                         raw(content='Only a short excerpt.', summary=''), Mock(side_effect=TimeoutError()))

    def test_default_fetcher_is_used_when_not_injected(self):
        with patch.object(evidence, 'fetch_article', return_value={'text': BODY, 'published_at': OLD, 'updated_at': ''}) as fetcher:
            evidence.prepare_source(raw(source='Hacker News'))
        fetcher.assert_called_once()

    def test_medical_summary_requires_full_article_and_fails_closed(self):
        for source in ('MedicalXpress', 'ScienceDaily'):
            with self.subTest(source=source):
                item = raw(source=source, content=BODY, summary=BODY)
                fetcher = Mock(return_value={'text': BODY + ' Additional original limitations are given.',
                                             'published_at': OLD, 'updated_at': NEW})
                prepared = evidence.prepare_source(item, fetcher)
                fetcher.assert_called_once()
                self.assertEqual(prepared['source_kind'], 'article')
                for broken in (Mock(side_effect=TimeoutError()), Mock(return_value={'text': ''})):
                    self.assert_code('full_text_required', evidence.prepare_source, item, broken)

    def test_medical_domain_requires_full_text_even_if_feed_is_aggregated(self):
        self.assert_code('full_text_required', evidence.prepare_source,
                         raw(url='https://medicalxpress.com/news/2020-02-report.html'),
                         Mock(side_effect=TimeoutError()))


class SourceRepairTests(OfflineTest):
    def test_title_is_removed_only_as_a_standalone_line_or_heading(self):
        content = ('<h1>Geist Serif</h1><p>Geist Serif</p><p>Geist Serif is a display typeface. '
                   'The team introduces Geist Serif as another member of its font family.</p>' + BODY)
        text = evidence.supporting_text(raw(title='Geist Serif', content=content, summary=''))
        self.assertNotIn('\nGeist Serif\n', '\n' + text + '\n')
        self.assertIn('Geist Serif is a display typeface.', text)
        self.assertIn('introduces Geist Serif as another member', text)

    def test_bare_nested_ad_configuration_is_not_evidence(self):
        config = '''window.HYPE_DESK_CONFIG = {
            productTitle: "Unrelated phone",
            description: "A quote with a }; delimiter and semicolon; inside",
            nested: {offers: [{price: 100, title: "Another product"}]}
        };'''
        text = evidence.supporting_text(raw(content='<p>' + BODY + '</p>' + config + '<p>Final source paragraph.</p>', summary=''))
        for unwanted in ('HYPE_DESK', 'productTitle', 'Unrelated phone', 'Another product', 'offers:'):
            self.assertNotIn(unwanted, text)
        self.assertIn('Final source paragraph.', text)
        self.assert_code('insufficient_source', evidence.supporting_text, raw(content=config, summary=''))

    def test_short_english_over_eighty_characters_requires_article(self):
        short = 'Researchers measured an experimental sample and reported preliminary observations with important remaining limitations.'
        self.assertGreater(sum(char.isalnum() for char in short), 80)
        item = raw(content=short, summary=short)
        self.assert_code('insufficient_source', evidence.supporting_text, item)
        fetcher = Mock(return_value={'text': BODY, 'published_at': OLD, 'updated_at': ''})
        prepared = evidence.prepare_source(item, fetcher)
        fetcher.assert_called_once()
        self.assertEqual(prepared['source_kind'], 'article')
        self.assert_code('insufficient_source', evidence.prepare_source, item, Mock(side_effect=TimeoutError()))
        self.assert_code('insufficient_source', evidence.prepare_source, item,
                         Mock(return_value={'text': short, 'published_at': OLD}))

    def test_repeated_short_article_cannot_meet_new_word_floor(self):
        short = 'Researchers measured an experimental sample and reported uncertain results.'
        self.assert_code('insufficient_source', evidence.prepare_source, raw(content=short, summary=short),
                         Mock(return_value={'text': (short + '\n') * 20, 'published_at': OLD}))

    def test_wrong_article_is_rejected_even_if_feed_and_article_are_long(self):
        item = raw(source='Hacker News', title='Volkswagen pauses Golf EV development',
                   content='Volkswagen is pausing the Golf EV project. ' + BODY)
        wrong = {'text': 'LiveWire says its electric motorcycle business may not survive. ' + BODY,
                 'title': 'LiveWire warns its motorcycle business may not survive', 'url': item['url']}
        self.assert_code('source_identity_mismatch', evidence.prepare_source, item, Mock(return_value=wrong))
        wrong['title'] = item['title']
        self.assert_code('source_identity_mismatch', evidence.prepare_source, item, Mock(return_value=wrong))
        wrong.pop('title')
        self.assert_code('source_identity_mismatch', evidence.prepare_source, item, Mock(return_value=wrong))

    def test_main_body_beats_longer_sidebar_card(self):
        url = 'https://example.org/golf'
        title = 'Volkswagen pauses Golf EV development'
        main = 'Volkswagen is pausing development of the Golf EV. ' + BODY
        unrelated = 'LiveWire may not survive as an electric motorcycle business. ' + BODY
        document = ('<meta property="og:title" content="' + title + '"><link rel="canonical" href="' + url + '">'
                    '<main><h1>' + title + '</h1><div class="post-content"><p>' + main + '</p></div>'
                    '<aside class="sidebar"><article><div class="article__content">' + unrelated * 3 + '</div></article></aside></main>')
        article = evidence.parse_article(document, url)
        self.assertIn('Volkswagen is pausing', article['text'])
        self.assertNotIn('LiveWire', article['text'])
        self.assertTrue(evidence._enough_text(article['text']))

    def test_unlabelled_recommendation_with_different_heading_cannot_win(self):
        title = 'Volkswagen pauses Golf EV development'
        main = 'Volkswagen is pausing development of the Golf EV. ' + BODY
        wrong = 'LiveWire reports an uncertain future. ' + BODY
        document = ('<meta property="og:title" content="' + title + '"><main>'
                    '<article><h1>' + title + '</h1><p>' + main + '</p></article>'
                    '<article><h2><a href="/livewire">LiveWire warns it may not survive</a></h2>'
                    '<div class="article__content">' + wrong * 2 + '</div></article></main>')
        article = evidence.parse_article(document, 'https://example.org/golf')
        self.assertIn('Volkswagen is pausing', article['text'])
        self.assertNotIn('LiveWire', article['text'])
        only_card = ('<meta property="og:title" content="' + title + '"><main><article>'
                     '<h2><a href="/livewire">LiveWire warns it may not survive</a></h2><p>' + wrong + '</p></article></main>')
        self.assertEqual(evidence.parse_article(only_card, 'https://example.org/golf')['text'], '')

    def test_related_subtree_comments_and_ads_are_not_in_main_evidence(self):
        document = ('<main><div class="post-content"><p>' + BODY + '</p>'
                    '<div class="top-comment">A reader invented this claim.</div>'
                    '<section class="related-posts">A recommended unrelated article.</section>'
                    '<div class="ad-slot">Buy an unrelated device.</div></div></main>')
        article = evidence.parse_article(document, 'https://example.org/report')
        for unwanted in ('invented', 'recommended', 'Buy an unrelated'):
            self.assertNotIn(unwanted, article['text'])

    def test_later_section_anchor_is_not_the_article_identity(self):
        document = ('<meta property="og:title" content="Introducing Geist Serif"><article>'
                    '<p>Geist Serif is a new display typeface. ' + BODY + '</p>'
                    '<h2><a href="#same-system">Same system, new voice</a></h2>'
                    '<p>Geist Serif remains the subject of this paragraph.</p></article>')
        article = evidence.parse_article(document, 'https://example.org/geist-serif')
        self.assertIn('Geist Serif is a new display typeface.', article['text'])
        self.assertIn('Geist Serif remains', article['text'])

    def test_canonical_different_article_is_explicit_error(self):
        document = '<link rel="canonical" href="https://example.org/other"><article>' + BODY + '</article>'
        self.assert_code('source_identity_mismatch', evidence.parse_article, document, 'https://example.org/requested')

    def test_wrong_jsonld_body_cannot_override_matching_main_article(self):
        title = 'Volkswagen pauses Golf EV development'
        ld = {'@type': 'NewsArticle', 'headline': 'LiveWire warns of uncertainty',
              'articleBody': 'LiveWire reports an uncertain future. ' + BODY}
        document = ('<meta property="og:title" content="' + title + '"><script type="application/ld+json">'
                    + json.dumps(ld) + '</script><main><div class="post-content">'
                    'Volkswagen is pausing development of the Golf EV. ' + BODY + '</div></main>')
        article = evidence.parse_article(document, 'https://example.org/golf')
        self.assertIn('Volkswagen is pausing', article['text'])
        self.assertNotIn('LiveWire', article['text'])


class SourceCompletenessTests(OfflineTest):
    def incomplete_feed(self, **overrides):
        item = raw(content='<p>' + BODY + ' The report warns about th …</p>'
                   '<p><a href="https://example.org/report">Read the full story at Example.</a></p>',
                   summary='The report reflects many […]')
        item.update(overrides)
        return item

    def test_long_feed_with_truncation_and_cta_requires_full_article(self):
        item = self.incomplete_feed()
        self.assertTrue(evidence._enough_text(evidence._raw_text(item)))
        self.assertTrue(evidence.is_incomplete(item))
        self.assertEqual(evidence.completeness_signals(item), ['continuation_cta', 'terminal_ellipsis'])
        self.assert_code('incomplete_source', evidence.supporting_text, item)
        fetcher = Mock(return_value={'text': BODY, 'published_at': OLD, 'updated_at': ''})
        prepared = evidence.prepare_source(item, fetcher)
        fetcher.assert_called_once()
        self.assertEqual(prepared['source_kind'], 'article')
        self.assertEqual(prepared['source_completeness']['status'], 'no_known_incompleteness')
        self.assertEqual(prepared['source_completeness']['fetch_reasons'], ['incomplete_feed'])
        self.assertEqual(prepared['source_completeness']['signals'], [])
        self.assertIn('terminal_ellipsis', prepared['source_completeness']['feed_signals'])
        self.assertFalse(evidence.is_incomplete(prepared))

    def test_incomplete_feed_failure_never_falls_back_even_for_medical(self):
        for source in ('Example', 'MedicalXpress'):
            for fetcher in (Mock(side_effect=TimeoutError('secret-token')),
                            Mock(return_value={'text': 'A short report.'}), Mock(return_value=None)):
                with self.subTest(source=source, fetcher=fetcher):
                    with self.assertRaises(evidence.SourceEvidenceError) as caught:
                        evidence.prepare_source(self.incomplete_feed(source=source), fetcher)
                    error = caught.exception
                    self.assertEqual(error.code, 'incomplete_source')
                    self.assertEqual(error.details['source_completeness']['status'], 'incomplete')
                    self.assertIn('incomplete_feed', error.details['source_completeness']['fetch_reasons'])
                    self.assertNotIn('secret-token', repr(error.details))

    def test_incomplete_article_never_falls_back_to_sufficient_feed(self):
        for article in (
                {'text': BODY + '\nThe analysis continues […]'},
                {'text': BODY + '\nSubscribe to continue reading'},
                {'text': BODY + '\nThis is a preview of the full article.'}):
            with self.subTest(article=article['text'][-70:]):
                fetcher = Mock(return_value=article)
                with self.assertRaises(evidence.SourceEvidenceError) as caught:
                    evidence.prepare_source(raw(source='Hacker News'), fetcher)
                self.assertEqual(caught.exception.code, 'incomplete_source')
                self.assertTrue(caught.exception.details['source_completeness']['article_signals'])

    def test_frozen_s04_feed_and_old_prepared_are_both_incomplete(self):
        # Exact source paragraphs from the frozen 2026-10-31 S04 input, no HTTP.
        first = ('Pope Leo XIV says AI systems should be "disarmed," adding that humans '
                 '"have the responsibility to guide, change and, when necessary, reject its applications." '
                 "In Friday's Papal Address, Pope Leo encourages United Nations member states to "
                 '"take concrete steps toward banning lethal autonomous weapons" during their meeting in Geneva next month.')
        second = ('The address reflects many of the ideas Pope Leo laid out in his first major papal document '
                  'in May, which highlighted "safeguarding the human person in the time of artificial intelligence." '
                  'In line with his encyclical, Pope Leo tells participants that "Machines are tools, not persons," '
                  'and warns about th …')
        summary = first + ' The address reflects many [&#8230;]'
        content = ('<p>' + first + '</p><p>' + second + '</p><p><a href="https://www.theverge.com/ai-artificial-intelligence/1023188/pope-leo-disarm-ai">'
                   'Read the full story at The Verge.</a></p>')
        item = raw(content=content, summary=summary,
                   title='Pope Leo calls for the disarmament of AI: ‘Machines are tools, not persons’')
        prepared = {**item, 'source_text': first + '\n' + second + '\nRead the full story at The Verge.\nThe address reflects many […]'}
        for value in (item, prepared):
            self.assertTrue(evidence._enough_text(evidence._raw_text(value)))
            self.assertTrue(evidence.is_incomplete(value))
            self.assert_code('incomplete_source', evidence.prepare_source, value, Mock(side_effect=TimeoutError()))

    def test_flattened_paywall_and_continuation_are_detected(self):
        for suffix in (' Subscribe to continue reading', ' This is a preview of the full article.',
                       ' The report warns about th … Read the full story at Example.'):
            with self.subTest(suffix=suffix):
                self.assertTrue(evidence.is_incomplete(BODY + suffix))
        self.assertFalse(evidence.is_incomplete(BODY + ' The author said, “We are still measuring …” Read more'))

    def test_parse_error_signals_survive_prepare_source(self):
        error = evidence.SourceEvidenceError('incomplete_source', {'source_completeness': {
            'status': 'incomplete', 'signals': ['paywall_prompt']}})
        with self.assertRaises(evidence.SourceEvidenceError) as caught:
            evidence.prepare_source(raw(source='MedicalXpress'), Mock(side_effect=error))
        self.assertEqual(caught.exception.code, 'incomplete_source')
        self.assertEqual(caught.exception.details['source_completeness']['article_signals'], ['paywall_prompt'])
        self.assertEqual(caught.exception.details['fetch_error'], 'incomplete_source')

    def test_existing_error_code_constructor_remains_compatible(self):
        error = evidence.SourceEvidenceError('insufficient_source')
        self.assertEqual(str(error), 'insufficient_source')
        self.assertEqual(error.code, 'insufficient_source')
        self.assertEqual(error.details, {})

    def test_complete_quote_with_ellipsis_and_cta_is_not_rejected(self):
        for quote in ('The scientist said, “We are still measuring …”',
                      'The scientist said, "We are still measuring [...]".',
                      'The scientist said, “We are still measuring […]”.'):
            for cta in ('Read more', 'Read the full story at Example.'):
                with self.subTest(quote=quote, cta=cta):
                    item = raw(content=BODY + '\n' + quote + '\n' + cta, summary='')
                    self.assertFalse(evidence.is_incomplete(item))
                    fetcher = Mock(side_effect=AssertionError('Complete quote must not trigger fetching'))
                    prepared = evidence.prepare_source(item, fetcher)
                    self.assertEqual(prepared['source_kind'], 'feed')
                    fetcher.assert_not_called()

    def test_read_more_alone_or_plain_ellipsis_alone_is_not_proof(self):
        for suffix in ('\nRead more', '\nRead the full story at Example.', '\nResearch continues …'):
            with self.subTest(suffix=suffix):
                item = raw(content=BODY + suffix, summary='')
                self.assertFalse(evidence.is_incomplete(item))
                prepared = evidence.prepare_source(item, Mock(side_effect=AssertionError('No fetch')))
                self.assertEqual(prepared['source_completeness']['status'], 'no_known_incompleteness')
                self.assertNotIn('complete', prepared['source_completeness']['status'].split())

    def test_ellipsis_inside_quote_or_sentence_is_not_terminal_truncation(self):
        item = raw(content=BODY + '\nThe source says “one […] of several observations” in its conclusion. '
                   'Additional evidence … remains uncertain.\nRead more', summary='')
        self.assertFalse(evidence.is_incomplete(item))
        self.assertEqual(evidence.completeness_signals(item), ['continuation_cta'])

    def test_terminal_bracket_omission_and_explicit_preview_are_incomplete(self):
        for suffix in ('The analysis reflects many […]', 'The analysis reflects many [...]',
                       'This is a preview of the complete report.', 'Article preview',
                       'The article has been truncated for this feed.', '本文仅为预览，阅读全文请访问网站。'):
            with self.subTest(suffix=suffix):
                self.assertTrue(evidence.is_incomplete(BODY + '\n' + suffix))

    def test_paywall_directives_and_mentions_are_distinct(self):
        for line in ('Subscribe to continue reading', 'Sign in to read the full article',
                     'This article is only available to subscribers.', '订阅后阅读全文'):
            with self.subTest(line=line):
                self.assertTrue(evidence.is_incomplete(BODY + '\n' + line))
        for line in ('The company discussed a subscription plan in its quarterly report.',
                     'The interface displays “Subscribe to continue reading” as an example.',
                     'Subscribe to our newsletter for updates.', 'A preview of the next experiment follows.'):
            with self.subTest(line=line):
                self.assertFalse(evidence.is_incomplete(BODY + '\n' + line))

    def test_complete_body_does_not_append_its_truncated_summary(self):
        item = raw(content=BODY, summary=BODY[:150] + ' […]')
        self.assertFalse(evidence.is_incomplete(item))
        prepared = evidence.prepare_source(item, Mock(side_effect=AssertionError('No fetch')))
        self.assertNotIn('[…]', prepared['source_text'])
        self.assertEqual(prepared['source_text'], evidence._unique_text([BODY]))

    def test_incomplete_primary_body_is_not_hidden_by_complete_summary(self):
        item = self.incomplete_feed(summary=BODY)
        self.assertTrue(evidence.is_incomplete(item))
        self.assert_code('incomplete_source', evidence.prepare_source, item, Mock(side_effect=TimeoutError()))

    def test_incomplete_marker_beyond_model_limit_is_still_checked(self):
        long_text = ' '.join(f'Observation {index} documents a distinct experimental condition.' for index in range(400))
        self.assertGreater(len(long_text), evidence.SOURCE_TEXT_LIMIT)
        item = raw(content=long_text + '\nThe conclusion continues […]', summary='')
        self.assertTrue(evidence.is_incomplete(item))
        self.assert_code('incomplete_source', evidence.prepare_source, item, Mock(side_effect=TimeoutError()))
        prepared = evidence.prepare_source(raw(content=long_text, summary=''), Mock())
        self.assertTrue(prepared['source_completeness']['model_text_limited'])

    def test_article_html_paywall_button_is_not_lost_by_cleaning(self):
        document = '<article><p>' + BODY + '</p><button>Subscribe to continue reading</button></article>'
        with self.assertRaises(evidence.SourceEvidenceError) as caught:
            evidence.parse_article(document, 'https://example.org/report')
        self.assertEqual(caught.exception.code, 'incomplete_source')
        self.assertIn('paywall_prompt', caught.exception.details['source_completeness']['signals'])

    def test_article_subscription_panel_outside_body_is_still_detected(self):
        document = ('<main><div class="post-content">' + BODY + '</div>'
                    '<div class="subscription-panel">Sign in to read the full article</div></main>')
        self.assert_code('incomplete_source', evidence.parse_article, document, 'https://example.org/report')

    def test_jsonld_access_restriction_belongs_to_current_article(self):
        data = {'@type': 'NewsArticle', 'url': 'https://example.org/report', 'headline': 'A report',
                'articleBody': BODY, 'isAccessibleForFree': False}
        document = '<script type="application/ld+json">' + json.dumps(data) + '</script>'
        with self.assertRaises(evidence.SourceEvidenceError) as caught:
            evidence.parse_article(document, 'https://example.org/report')
        self.assertEqual(caught.exception.code, 'incomplete_source')
        self.assertIn('restricted_article', caught.exception.details['source_completeness']['signals'])
        data['url'] = 'https://example.org/unrelated'
        document = '<script type="application/ld+json">' + json.dumps(data) + '</script><article>' + BODY + '</article>'
        self.assertEqual(evidence.parse_article(document, 'https://example.org/report')['source_completeness']['status'],
                         'no_known_incompleteness')

    def test_complete_visible_body_can_replace_truncated_jsonld_body(self):
        data = {'@type': 'NewsArticle', 'url': 'https://example.org/report', 'headline': 'A report',
                'articleBody': BODY + ' The conclusion […]'}
        document = '<script type="application/ld+json">' + json.dumps(data) + '</script><article>' + BODY + '</article>'
        article = evidence.parse_article(document, 'https://example.org/report')
        self.assertNotIn('[…]', article['text'])
        self.assertEqual(article['source_completeness']['status'], 'no_known_incompleteness')

    def test_fetched_metadata_cannot_hide_prior_truncation(self):
        for metadata in ({'status': 'incomplete', 'signals': ['terminal_omission_marker']}, {'status': 'incomplete'}):
            article = {'text': BODY, 'source_completeness': metadata}
            self.assert_code('incomplete_source', evidence.prepare_source, raw(source='Hacker News'), Mock(return_value=article))


class FeedDateTests(OfflineTest):
    def fetch(self, xml, source='Example'):
        with patch('urllib.request.urlopen', return_value=io.BytesIO(xml.encode())):
            return rss.fetch_feed(source, 'https://example.org/feed', 'AI')

    def test_atom_alternate_html_published_then_updated(self):
        xml = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Report</title>'
               '<link rel="alternate" type="text/html" href="https://example.org/report"/>'
               '<link rel="self" type="application/atom+xml" href="https://example.org/entry.xml"/>'
               '<link rel="enclosure" type="image/jpeg" href="https://example.org/photo.jpg"/>'
               '<published>2017-03-04T10:30:00Z</published><updated>2026-10-30T09:00:00Z</updated>'
               '<summary>Short excerpt.</summary><content type="html">&lt;p&gt;' + BODY + '&lt;/p&gt;</content>'
               '</entry></feed>')
        item = self.fetch(xml)[0]
        self.assertEqual(item['url'], 'https://example.org/report')
        self.assertEqual(item['published_at'], OLD)
        self.assertEqual(item['updated_at'], NEW)
        self.assertEqual(item['_ts'], OLD)
        self.assertEqual(item['date_basis'], 'feed_published')
        self.assertIn(BODY, item['content'])
        self.assertEqual(evidence.prepare_source(item, Mock())['source_kind'], 'feed')

    def test_atom_only_self_has_no_article_link(self):
        self.assertEqual(self.fetch('<feed><entry><title>Report</title><link rel="self" '
                                    'href="https://example.org/entry.xml"/></entry></feed>'), [])

    def test_atom_relative_alternate_and_xhtml_content(self):
        xml = ('<feed xmlns="http://www.w3.org/2005/Atom" xml:base="https://example.org/news/">'
               '<entry><title>Report</title><link href="old-report"/><updated>2026-10-30T09:00:00Z</updated>'
               '<content type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml"><p>' + BODY +
               '</p><p>Another observation.</p></div></content></entry></feed>')
        item = self.fetch(xml)[0]
        self.assertEqual(item['url'], 'https://example.org/news/old-report')
        self.assertEqual(item['published_at'], '')
        self.assertEqual(item['_ts'], '')
        self.assertEqual(item['updated_at'], NEW)
        self.assertEqual(item['time'], '发布时间未知')
        self.assertIn('Another observation', evidence.supporting_text(item))

    def test_pubdate_precedes_published_and_updated(self):
        xml = ('<rss><channel><item><title>Report</title><link>https://example.org/report</link>'
               '<pubDate>Sat, 04 Mar 2017 10:30:00 GMT</pubDate><published>2026-10-29T09:00:00Z</published>'
               '<updated>2026-10-30T09:00:00Z</updated></item></channel></rss>')
        item = self.fetch(xml)[0]
        self.assertEqual(item['published_at'], OLD)
        self.assertEqual(item['updated_at'], NEW)

    def test_invalid_pubdate_falls_back_to_published_not_updated(self):
        xml = ('<rss><channel><item><title>Report</title><link>https://example.org/report</link>'
               '<pubDate>unknown</pubDate><published>2017-03-04T10:30:00Z</published>'
               '<updated>2026-10-30T09:00:00Z</updated></item></channel></rss>')
        self.assertEqual(self.fetch(xml)[0]['_ts'], OLD)

    def test_hn_feed_time_is_discovery_not_publication(self):
        xml = ('<rss><channel><item><title>Report</title><link>https://example.org/report</link>'
               '<pubDate>Fri, 30 Oct 2026 09:00:00 GMT</pubDate></item></channel></rss>')
        item = self.fetch(xml, 'Hacker News')[0]
        self.assertEqual(item['discovered_at'], NEW)
        self.assertEqual(item['published_at'], '')
        self.assertEqual(item['_ts'], '')
        prepared = evidence.prepare_source(item, lambda _: {'text': BODY, 'published_at': OLD, 'updated_at': ''})
        self.assertEqual(prepared['published_at'], OLD)

    def test_rss_content_encoded_not_truncated_or_overwritten_by_media(self):
        body = ' '.join(f'Observation {i} is explicitly stated in the report.' for i in range(50))
        xml = ('<rss xmlns:content="http://purl.org/rss/1.0/modules/content/" '
               'xmlns:media="http://search.yahoo.com/mrss/"><channel><item><title>Report</title>'
               '<link>https://example.org/report</link><description>Excerpt.</description>'
               '<content:encoded><![CDATA[<p>' + body + '</p>]]></content:encoded>'
               '<media:content url="https://example.org/photo.jpg" type="image/jpeg"/>'
               '</item></channel></rss>')
        item = self.fetch(xml)[0]
        self.assertIn('Observation 49', item['content'])
        self.assertGreater(len(item['content']), 1400)
        self.assertEqual(item['image'], 'https://example.org/photo.jpg')

    def test_aihot_generated_timestamp_is_not_publication(self):
        data = {'items': [{'title': 'Report', 'url': 'https://example.org/report', 'summary': BODY,
                           'source': 'Example', 'generatedAt': NEW}]}
        with patch('urllib.request.urlopen', return_value=io.BytesIO(json.dumps(data).encode())):
            item = rss.fetch_aihot_items()[0]
        self.assertEqual(item['published_at'], '')
        self.assertEqual(item['_ts'], '')
        self.assertEqual(item['date_basis'], 'unknown')
        self.assertEqual(item['discovered_at'], NEW)
        self.assertNotIn('来源:', item['content'])


class ArticleParsingTests(OfflineTest):
    def test_meta_dates_and_article_body(self):
        document = ('<html><head><meta property="article:published_time" content="' + OLD + '">'
                    '<meta property="article:modified_time" content="' + NEW + '"></head>'
                    '<nav>Menu menu menu</nav><article><h1>A report on a measured experiment</h1><p>' + BODY + '</p>'
                    '<script>bad code</script></article><footer>Footer noise</footer></html>')
        article = evidence.parse_article(document, 'https://example.org/2026/10/30/report')
        self.assertEqual(article['published_at'], OLD)
        self.assertEqual(article['updated_at'], NEW)
        self.assertIn('Researchers compared', article['text'])
        for unwanted in ('Menu', 'A report on a measured experiment', 'bad code', 'Footer'):
            self.assertNotIn(unwanted, article['text'])

    def test_jsonld_graph_article_dates_not_site_dates(self):
        data = {'@graph': [{'@type': 'WebSite', 'name': 'Site', 'datePublished': NEW},
                           {'@type': 'NewsArticle', 'url': 'https://example.org/report',
                            'headline': 'A report', 'datePublished': OLD, 'dateModified': NEW, 'articleBody': BODY}]}
        article = evidence.parse_article('<script type="application/ld+json">' + json.dumps(data) + '</script>',
                                         'https://example.org/report')
        self.assertEqual(article['published_at'], OLD)
        self.assertEqual(article['updated_at'], NEW)
        self.assertIn('Researchers compared', article['text'])

    def test_jsonld_unrelated_recommendation_is_not_original_article(self):
        data = {'@type': 'NewsArticle', 'url': 'https://other.example.org/recommended', 'datePublished': NEW,
                'articleBody': BODY}
        article = evidence.parse_article('<script type="application/ld+json">' + json.dumps(data) + '</script>'
                                         '<article>' + BODY + '</article>', 'https://example.org/report')
        self.assertEqual(article['published_at'], '')

    def test_modified_and_url_date_do_not_invent_publication(self):
        article = evidence.parse_article('<meta name="dateModified" content="' + NEW + '"><article>' + BODY + '</article>',
                                         'https://example.org/2017/03/04/report')
        self.assertEqual(article['published_at'], '')
        self.assertEqual(article['updated_at'], NEW)

    def test_known_medical_body_containers_and_no_description_fallback(self):
        for element in ('<div id="story_text">', '<div class="article__content">', '<div itemprop="articleBody">'):
            article = evidence.parse_article(element + '<p>' + BODY + '</p></div><p>Outside.</p>')
            self.assertIn('Researchers compared', article['text'])
            self.assertNotIn('Outside', article['text'])
        article = evidence.parse_article('<meta name="description" content="' + BODY + '"><nav>' + BODY + '</nav>')
        self.assertEqual(article['text'], '')


class HTTPResponse:
    def __init__(self, body=b'', status=200, **headers):
        self.status = status
        self.headers = {'Content-Type': 'text/html; charset=utf-8', **headers}
        self.body = io.BytesIO(body)

    def getheader(self, key, default=None):
        return self.headers.get(key, default)

    def read1(self, size):
        return self.body.read(size)


class PublicFetchTests(OfflineTest):
    def mock_http(self, response):
        connection = Mock()
        connection.getresponse.return_value = response
        dns = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('93.184.216.34', 443))]
        return connection, patch('socket.getaddrinfo', return_value=dns), patch('http.client.HTTPSConnection', return_value=connection)

    def test_public_html_and_transport_limits(self):
        document = ('<meta property="article:published_time" content="' + OLD + '"><article>' + BODY + '</article>').encode()
        connection, dns, https = self.mock_http(HTTPResponse(document))
        with dns, https as factory:
            result = evidence.fetch_article('https://example.org/report')
        self.assertEqual(result['published_at'], OLD)
        self.assertIn('Researchers compared', result['text'])
        self.assertLessEqual(factory.call_args.kwargs['timeout'], evidence.ARTICLE_TIMEOUT)
        self.assertEqual(connection.request.call_args.args, ('GET', '/report'))
        headers = connection.request.call_args.kwargs['headers']
        self.assertNotIn('Authorization', headers)
        self.assertNotIn('Cookie', headers)
        self.assertEqual(headers['Accept-Encoding'], 'identity')
        connection.close.assert_called_once()

    def test_pinned_socket_does_not_resolve_host_a_second_time(self):
        addresses = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('93.184.216.34', 443))]
        sock = Mock()
        with patch('socket.socket', return_value=sock), patch('socket.getaddrinfo') as resolve:
            self.assertIs(evidence._pinned_socket(addresses, 3), sock)
        resolve.assert_not_called()
        sock.connect.assert_called_once_with(('93.184.216.34', 443))
        sock.settimeout.assert_called_once_with(3)

    def test_private_local_non_http_and_userinfo_urls_are_refused(self):
        for url in ('file:///etc/passwd', 'http://localhost/a', 'http://test.local/a', 'http://127.0.0.1/a',
                    'http://10.0.0.1/a', 'http://169.254.169.254/a', 'http://192.168.1.10/a',
                    'http://[::1]/a', 'http://[::ffff:127.0.0.1]/a', 'https://224.0.0.1/a',
                    'https://user:password@example.org/a', 'https://example.org:9443/a',
                    'https://example.org/\nHeader: secret', 'https://example.org\\@127.0.0.1/a'):
            with self.subTest(url=url):
                self.assert_code('unsafe_source_url', evidence.fetch_article, url)

    def test_dns_with_any_private_address_is_refused(self):
        addresses = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('93.184.216.34', 443)),
                     (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('10.0.0.4', 443))]
        with patch('socket.getaddrinfo', return_value=addresses), patch('http.client.HTTPSConnection') as connection:
            self.assert_code('unsafe_source_url', evidence.fetch_article, 'https://example.org/report')
        connection.assert_not_called()

    def test_redirect_to_private_url_is_revalidated(self):
        connection, dns, https = self.mock_http(HTTPResponse(status=302, Location='http://127.0.0.1/private'))
        with dns, https as factory:
            self.assert_code('unsafe_source_url', evidence.fetch_article, 'https://example.org/report')
        factory.assert_called_once()
        connection.close.assert_called_once()

    def test_redirect_to_public_url_is_fetched_with_fresh_resolution(self):
        first = HTTPResponse(status=302, Location='/actual-report')
        second = HTTPResponse(('<article>' + BODY + '</article>').encode())
        connection, dns, https = self.mock_http(first)
        connection.getresponse.side_effect = [first, second]
        with dns as resolve, https:
            result = evidence.fetch_article('https://example.org/redirect')
        self.assertEqual(result['url'], 'https://example.org/actual-report')
        self.assertEqual(resolve.call_count, 2)
        self.assertEqual(connection.request.call_count, 2)

    def test_http_status_type_encoding_and_size_fail_closed(self):
        for response, code in (
                (HTTPResponse(status=403), 'source_http_error'),
                (HTTPResponse(**{'Content-Type': 'application/octet-stream'}), 'source_not_html'),
                (HTTPResponse(**{'Content-Encoding': 'gzip'}), 'source_encoding_unsupported'),
                (HTTPResponse(**{'Content-Length': str(evidence.MAX_ARTICLE_BYTES + 1)}), 'source_too_large'),
                (HTTPResponse(b'x' * (evidence.MAX_ARTICLE_BYTES + 1)), 'source_too_large')):
            with self.subTest(code=code):
                _, dns, https = self.mock_http(response)
                with dns, https:
                    self.assert_code(code, evidence.fetch_article, 'https://example.org/report')

    def test_timeout_is_stable_and_does_not_expose_error_message(self):
        connection, dns, https = self.mock_http(HTTPResponse())
        connection.getresponse.side_effect = TimeoutError('authorization=secret')
        with dns, https:
            self.assert_code('source_timeout', evidence.fetch_article, 'https://example.org/report')


if __name__ == '__main__':
    unittest.main()
