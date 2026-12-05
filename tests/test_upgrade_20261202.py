from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import data_transaction as tx
import enrich_news as news
import fetch_rss as rss
from news_export import read_json
from scripts import run_local_grok_update as runner
from source_evidence import SourceEvidenceError


def make_article(idx, *, month='2026-12', day=2, source='TechCrunch', title=None, summary=None, body=None):
    return {
        'id': f'{idx:016x}',
        'title': title or f'第{idx}条测试前沿科技报道',
        'summary': summary or f'这是第{idx}条测试摘要内容，涵盖人工智能与芯片最新技术进展。',
        'body': body or f'第一段详细描述第{idx}条前沿科技新闻的技术背景与实验数据。\n\n第二段补充产业影响与后续计划。',
        'category': '人工智能',
        'tags': ['AI', '算力'],
        'source': source,
        'time': '刚刚',
        'ts': f'{month}-{day:02d}T09:00:00+08:00',
        'url': f'https://example.org/news/{idx}',
        'image': '',
        'stocks': [{'name': '英伟达', 'ticker': 'NVDA', 'reason': '算力需求直接相关', 'confidence': 'high'}],
    }


LONG_SOURCE = (
    'Researchers at DeepMind published detailed technical benchmarks for CellGemma, '
    'a new open biological foundation model designed to predict cellular responses to targeted compounds. '
    'The engineering team evaluated the architecture across forty-two independent laboratory assay benchmarks '
    'and released model weights, preprocessing scripts, and reproducibility notes for academic researchers. '
    'According to the publication, preclinical laboratory validation remains necessary before any clinical workflow '
    'adoption, and external medical institutes will conduct independent replication studies throughout next year '
    'to measure safety, generalization, and dosage sensitivity across diverse tissue types.'
)


class UpgradeTests(unittest.TestCase):
    def test_multiline_and_singleline_normalization_fixes_literal_newlines(self):
        raw = '第一段内容。\\n\\n第二段内容。\\r\\n\\r\\n\\r\\n第三段内容。  '
        self.assertEqual(news.normalize_multiline(raw), '第一段内容。\n\n第二段内容。\n\n第三段内容。')
        self.assertEqual(news.normalize_singleline('标题\\n换行\n测试'), '标题 换行 测试')

    def test_feeds_replaced_dead_sources_and_throttled_ithome(self):
        names = [entry[0] for entry in rss.FEEDS]
        for dead in ('AIHOT精选', 'The Robot Report', '36氪'):
            self.assertNotIn(dead, names)
        for added in ('OpenAI Blog', 'DeepMind Blog', 'HuggingFace Blog',
                      'TechXplore Robotics', 'Robotics & Automation News', '极客公园'):
            self.assertIn(added, names)
        ithome = next(entry for entry in rss.FEEDS if entry[0] == 'IT之家')
        self.assertLessEqual(ithome[3], 10)

    def test_retry_queue_prunes_only_expired_exhausted_entries(self):
        now_ts = 10_000_000
        queue = {
            'https://old-dead': {'exhausted': True, 'failedAt': now_ts - 8 * 86400},
            'https://legacy-dead': {'exhausted': True, 'nextAttemptAt': now_ts - 10 * 86400},
            'https://recent-dead': {'exhausted': True, 'failedAt': now_ts - 2 * 86400},
            'https://active-retry': {'exhausted': False, 'failedAt': now_ts - 30 * 86400},
        }
        pruned = news.prune_retry_queue(queue, now_ts=now_ts, ttl_sec=7 * 86400)
        self.assertEqual(pruned, 2)
        self.assertEqual(sorted(queue.keys()), ['https://active-retry', 'https://recent-dead'])

    def test_digest_refresh_throttling(self):
        t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone(timedelta(hours=8)))
        prev = {'text': '今日综述', 'highlights': ['a'], 'generatedAt': t0.isoformat(), 'totalAtGeneration': 100}
        self.assertFalse(news.should_refresh_digest(prev, 105, now_dt=t0 + timedelta(minutes=20)))
        self.assertTrue(news.should_refresh_digest(prev, 115, now_dt=t0 + timedelta(minutes=20)))
        self.assertTrue(news.should_refresh_digest(prev, 101, now_dt=t0 + timedelta(minutes=65)))
        self.assertTrue(news.should_refresh_digest(prev, 101, now_dt=t0 + timedelta(hours=15)))  # next Beijing day
        self.assertTrue(news.should_refresh_digest({}, 101, now_dt=t0))

    def test_sharded_transaction_and_monthly_index_roundtrip_and_guards(self):
        before = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            try:
                os.chdir(root)
                items = [
                    make_article(i, month='2026-12', day=2) for i in range(1, 8)
                ] + [
                    make_article(i, month='2026-11', day=28) for i in range(8, 13)
                ]
                digest = {'text': '综述', 'highlights': [items[0]['id']], 'generatedAt': news.now_iso(), 'totalAtGeneration': len(items)}
                news.persist_batch(items, digest, {}, {'items': {}}, ['https://example.org/news/1'], added=len(items),
                                   sources=[{'source': 'TechCrunch', 'ok': True, 'count': 12}])
                # No legacy monolithic files created
                for legacy in ('news_data_latest.js', 'news_data_list.js', 'news_bodies.json', 'news_chat_index.json'):
                    self.assertFalse((root / legacy).exists())
                # Sharded monthly index & manifest exist and validate
                manifest = read_json(root / 'data/index/manifest.json', {})
                self.assertEqual([m['month'] for m in manifest['months']], ['2026-12', '2026-11'])
                self.assertEqual(manifest['total'], 12)
                summary = tx.validate_exports(root, require_manifest=True, minimum=10)
                self.assertEqual(summary['total'], 12)
                self.assertEqual(read_json(root / 'data/status.json', {})['state'], 'ok')

                # Dropping an archived ID must fail and preserve live data
                with self.assertRaises(tx.BatchValidationError):
                    news.write_data(items[:-1], digest)
                self.assertEqual(tx.validate_exports(root, require_manifest=True)['total'], 12)

                # Corrupting derived index fails normal validation, but repair_exports rebuilds from shards
                (root / 'data/index/2026-12.json').write_text('corrupt!', encoding='utf-8')
                with self.assertRaises(tx.BatchValidationError):
                    tx.validate_exports(root)
                repaired_items, repaired_digest = tx.read_archive(root)
                news.write_data(repaired_items, repaired_digest, repair_exports=True)
                self.assertEqual(tx.validate_exports(root, require_manifest=True)['total'], 12)
            finally:
                os.chdir(before)

    def test_validate_git_revision_rejects_corrupt_head_even_when_worktree_fixed(self):
        def git(cwd, *args):
            return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout
        before = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            try:
                os.chdir(root)
                git(root, 'init', '--initial-branch=main')
                git(root, 'config', 'user.name', 'test')
                git(root, 'config', 'user.email', 'test@example.com')
                items = [make_article(i) for i in range(1, 13)]
                news.persist_batch(items, {'text': 'ok', 'highlights': []}, {}, {'items': {}}, [], added=12,
                                   sources=[{'source': 'TechCrunch', 'ok': True, 'count': 12}])
                # Corrupt index in committed HEAD
                (root / 'data/index/2026-12.json').write_text('[]\n', encoding='utf-8')
                git(root, 'add', 'data', 'seen_urls.json', 'retry_queue.json')
                git(root, 'commit', '-m', 'bad snapshot')
                # Fix worktree without committing
                news.write_data(items, {'text': 'ok', 'highlights': []}, repair_exports=True)
                with patch.object(runner, 'REPO_DIR', root):
                    with self.assertRaises(tx.BatchValidationError):
                        runner.validate_git_revision('HEAD', require_manifest=False, minimum=10)
            finally:
                os.chdir(before)

    def test_isolated_checkout_refuses_production_runner(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(runner, 'REPO_DIR', Path(tmp).resolve()):
                with self.assertRaises(RuntimeError):
                    runner.main()

    def test_premodel_guards_and_literal_newline_cleanup_in_enrich(self):
        deal = {'title': 'Google Nest Thermostat is $60 off today', 'url': 'https://example.org/deal', 'source': 'The Verge'}
        with patch.object(news, 'call_model') as model:
            res = news.process_one(deal)
        self.assertEqual(res['status'], 'excluded')
        model.assert_not_called()

        conflict = {
            'title': '英特尔工厂事故预计影响Q3与Q4营收',
            'summary': '',
            'content': (
                '据当地半导体产业链最新通报，英特尔位于以色列基里亚特加特的Fab28晶圆厂近日发生气体管线意外事故并触发应急停机流程。'
                '财务分析师测算认为，事故将导致第四季度和2027年第一季度各减少营收3亿美元。'
                '目前厂区工程师正逐项排查洁净室光刻与刻蚀机台状态，管理层尚未公布完整复产时间表与保险理赔细节。'
            ),
            'url': 'https://example.org/conflict',
            'source': 'IT之家',
            'published_at': '2026-12-02T08:00:00+08:00',
        }
        with patch.object(news, 'call_model') as model:
            res = news.process_one(conflict)
        self.assertEqual(res['status'], 'excluded')
        model.assert_not_called()

        # Deterministic incomplete_source -> excluded (no infinite retry)
        with patch.object(news, 'prepare_source', side_effect=SourceEvidenceError('incomplete_source')):
            self.assertEqual(news.process_one({'title': 'Truncated', 'url': 'https://example.org/t'})['status'], 'excluded')
        # Transient timeout -> retry
        with patch.object(news, 'prepare_source', side_effect=SourceEvidenceError('source_timeout')):
            self.assertEqual(news.process_one({'title': 'Timeout', 'url': 'https://example.org/to'})['status'], 'retry')

        # Valid model response with literal \n\n gets normalized; provenance stays compact (no raw source_text)
        raw_hn = {
            'title': 'DeepMind releases CellGemma biological model',
            'summary': LONG_SOURCE,
            'content': LONG_SOURCE,
            'url': 'https://deepmind.google/blog/cellgemma',
            'source': 'DeepMind Blog',
            'published_at': '',
            'discovered_at': '2026-12-02T09:00:00+00:00',
            'date_basis': 'unknown',
        }
        model_json = json.dumps({
            'skip': False,
            'title': 'DeepMind发布CellGemma生物基础模型\\n测试版',
            'summary': 'DeepMind发布开源生物基础模型CellGemma，用于预测细胞对靶向化合物的响应。',
            'body': 'DeepMind发布开源生物基础模型CellGemma，在42项实验室基准上完成评估。\\n\\n研究团队强调仍需临床前验证，外部医学机构将于明年开展独立复现。',
            'category': '生物医药',
            'tags': ['DeepMind', '生物医药'],
            'stocks': [{'name': 'Alphabet', 'ticker': 'GOOGL', 'reason': 'DeepMind为旗下研究机构', 'confidence': 'high'}],
        }, ensure_ascii=False)
        with patch.object(news, 'call_model', return_value=model_json):
            out = news.process_one(raw_hn)
        self.assertEqual(out['status'], 'success')
        item = out['item']
        self.assertNotIn('\\n', item['body'])
        self.assertIn('\n\n', item['body'])
        self.assertEqual(item['ts'], '')
        self.assertEqual(item['time'], '发布时间未知')
        self.assertGreater(news.ts_key(item), 0)
        self.assertNotIn('source_text', item['provenance'])

    def test_cross_source_near_duplicate_detection(self):
        existing = [
            make_article(
                1, source='Al Jazeera',
                title='美国议员指责黄仁勋对芯片安全风险故意视而不见',
                summary='美国议员批评英伟达CEO黄仁勋在芯片技术与国家安全风险问题上表现出故意视而不见的态度，涉及所谓间谍关联指控。',
            ),
            make_article(
                2, source='TechCrunch',
                title='英伟达发布Q4财报营收超预期增长65%',
                summary='英伟达公布最新季度财报，数据中心芯片需求推动营收大幅增长。',
            ),
        ]
        candidates = [
            # True duplicate of existing[0] from BBC World -> must be dropped
            make_article(
                10, source='BBC World',
                title='共和党指控黄仁勋听证会回避涉华间谍案有意盲目',
                summary='美国共和党议员指责 Nvidia 首席执行官黄仁勋在国会听证会上回避问题，并对涉及中国间谍案件的事件表现出故意盲目。',
            ),
            # Distinct Nvidia story (different topic) -> must be kept
            make_article(
                11, source='Wired',
                title='英伟达推出新一代开源机器人仿真物理引擎',
                summary='英伟达宣布开源面向人形机器人训练的新一代高速物理仿真框架，支持多GPU并行渲染。',
            ),
            # Same-batch duplicate pair: keep longer body (TechCrunch) and drop shorter stub (IT之家)
            make_article(
                12, source='IT之家',
                title='破产的Character.AI拟千万美元出售2100万用户数据',
                summary='已申请破产保护的Character.AI计划以约1000万美元出售其用户对话与注册数据。',
                body='简短消息。' * 15,
            ),
            make_article(
                13, source='TechCrunch',
                title='破产的Character.AI拟千万美元出售用户数据',
                summary='破产中的AI聊天初创公司Character.AI拟在法庭拍卖中以约1000万美元出售2100万用户数据。',
                body='详细深度报道内容，包含法庭文件、隐私监管机构回应及债权人清单。' * 20,
            ),
        ]
        kept, dropped = news.filter_cross_source_duplicates(candidates, existing)
        kept_ids = {n['id'] for n in kept}
        dropped_ids = {n['id'] for n in dropped}
        self.assertEqual(kept_ids, {f'{11:016x}', f'{13:016x}'})
        self.assertEqual(dropped_ids, {f'{10:016x}', f'{12:016x}'})

    def test_gzip_rss_and_cross_domain_syndicated_canonical(self):
        import gzip
        import io
        import source_evidence as se
        xml = b'<rss><channel><item><title>CellGemma Update</title><link>https://deepmind.google/blog/cellgemma/</link></item></channel></rss>'
        with patch('urllib.request.urlopen', return_value=io.BytesIO(gzip.compress(xml))):
            items = rss.fetch_feed('DeepMind Blog', 'https://deepmind.google/blog/rss.xml', '人工智能')
        self.assertEqual(items[0]['title'], 'CellGemma Update')

        doc = (
            '<link rel="canonical" href="https://blog.google/ai/deepmind/cellgemma/">'
            '<meta property="og:title" content="CellGemma: Predicting cell responses">'
            '<article><p>' + LONG_SOURCE + '</p></article>'
        )
        parsed = se.parse_article(doc, 'https://deepmind.google/blog/cellgemma-predicting-cell-responses/')
        self.assertIn('CellGemma', parsed['text'])

        # Tracking params (?utm_source=..., ?at_medium=RSS) must not break canonical matching
        tracked = se.parse_article(
            '<link rel="canonical" href="https://blog.google/ai/cellgemma/">'
            '<meta property="og:title" content="CellGemma"><article><p>' + LONG_SOURCE + '</p></article>',
            'https://blog.google/ai/cellgemma/?utm_source=deepmind.google&at_medium=RSS',
        )
        self.assertIn('CellGemma', tracked['text'])

        # Unrelated cross-domain canonical must still fail closed
        bad_doc = (
            '<link rel="canonical" href="https://other.example/completely-different-story">'
            '<meta property="og:title" content="CellGemma: Predicting cell responses">'
            '<article><p>' + LONG_SOURCE + '</p></article>'
        )
        with self.assertRaises(SourceEvidenceError):
            se.parse_article(bad_doc, 'https://deepmind.google/blog/cellgemma-predicting-cell-responses/')

        # Standalone UI "Preview" tab (e.g. Markdown comment box) must not trigger explicit_preview
        hf_doc = (
            '<meta property="og:title" content="CellGemma: Predicting cell responses">'
            '<article><p>' + LONG_SOURCE + '</p></article>'
            '<div><button>Write</button><button>Preview</button></div>'
        )
        hf_parsed = se.parse_article(hf_doc, 'https://huggingface.co/blog/allenai/cellgemma')
        self.assertIn('CellGemma', hf_parsed['text'])


if __name__ == '__main__':
    unittest.main()
