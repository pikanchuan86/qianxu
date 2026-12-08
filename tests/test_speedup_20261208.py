import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

import data_transaction as tx
import enrich_news as news
import fetch_rss as rss


LONG_EN_A = (
    'Researchers at OpenAI and AWS published an extensive technical benchmark detailing a new '
    'distributed inference compiler optimized for high-throughput enterprise workloads. '
    'The engineering paper documents memory bandwidth scheduling, kernel fusion, and latency '
    'distributions across sixty-four accelerator nodes in production test clusters, along with '
    'open reproducible profiling traces and hardware utilization metrics for cloud developers.'
)
LONG_EN_B = (
    'Robotics engineers at a European university demonstrated a lightweight wearable exoskeleton '
    'that reduces lower-limb muscle activation during sit-to-stand transitions in controlled trials. '
    'Across fifteen peer-reviewed laboratory studies involving adult volunteers, powered rigid '
    'actuators lowered peak quadriceps effort while maintaining stable balance and joint alignment '
    'without obstructing normal walking trajectories during multi-hour endurance evaluations.'
)


class _FakeResp(io.BytesIO):
    def __init__(self, payload, headers=None):
        super().__init__(payload)
        self.headers = headers or {}


class SpeedupTests(unittest.TestCase):
    def test_rss_304_cache_hit_skips_xml_parsing(self):
        xml = b'<rss><channel><item><title>AI Chip</title><link>https://example.org/a</link></item></channel></rss>'
        slot = {}
        with patch('urllib.request.urlopen', return_value=_FakeResp(xml, {'ETag': '"v1"'})):
            first = rss.fetch_feed('Test', 'https://example.org/feed', '人工智能', cache_entry=slot)
        self.assertEqual(len(first), 1)
        self.assertEqual(slot['etag'], '"v1"')
        self.assertFalse(slot['hit'])

        err_304 = urllib.error.HTTPError('https://example.org/feed', 304, 'Not Modified', {}, None)
        with patch('urllib.request.urlopen', side_effect=err_304) as req_mock:
            second = rss.fetch_feed('Test', 'https://example.org/feed', '人工智能', cache_entry=slot)
        self.assertEqual(second[0]['title'], 'AI Chip')
        self.assertTrue(slot['hit'])
        sent_req = req_mock.call_args[0][0]
        self.assertEqual(sent_req.get_header('If-none-match'), '"v1"')

    def test_video_and_sports_urls_excluded_in_zero_ms(self):
        self.assertTrue(news.editorial_exclusion_reason(
            'Floods leave families facing harsh conditions',
            'https://www.aljazeera.com/video/newsfeed/2026/12/2/floods',
        ))
        self.assertTrue(news.editorial_exclusion_reason(
            'MLB lockout begins',
            'https://www.bbc.co.uk/sport/baseball/articles/123',
        ))
        self.assertEqual(news.editorial_exclusion_reason(
            'NVIDIA announces next-gen inference chip',
            'https://techcrunch.com/2026/12/08/nvidia-chip/',
        ), '')

    def test_batch_triage_filters_noise_and_fails_open_on_error(self):
        cands = [
            {'source': 'TechCrunch', 'title': 'OpenAI launches compiler', 'url': 'https://e.org/0', 'summary': 'AI'},
            {'source': 'Al Jazeera', 'title': 'City hosts food festival', 'url': 'https://e.org/1', 'summary': 'Food'},
            {'source': 'IT之家', 'title': '小米联名手机壳开售', 'url': 'https://e.org/2', 'summary': '周边'},
            {'source': 'SpaceNews', 'title': 'New reusable rocket test', 'url': 'https://e.org/3', 'summary': 'Rocket'},
        ]
        reply = json.dumps({'keep': [0, 3], 'skip': {'1': '美食活动', '2': '手机壳周边'}}, ensure_ascii=False)
        with patch.object(news, 'call_model', return_value=reply) as model:
            kept, skipped = news.triage_candidates(cands)
        self.assertEqual(model.call_count, 1)
        self.assertEqual([x['url'] for x in kept], ['https://e.org/0', 'https://e.org/3'])
        self.assertEqual([x['url'] for x in skipped], ['https://e.org/1', 'https://e.org/2'])

        # Fail-open when triage fails
        with patch.object(news, 'call_model', side_effect=TimeoutError('slow')):
            kept_fb, skipped_fb = news.triage_candidates(cands)
        self.assertEqual(len(kept_fb), 4)
        self.assertEqual(skipped_fb, [])

    def test_batch_enrichment_packs_multiple_articles_and_falls_back_missing_item(self):
        prepared = [
            {
                'title': 'OpenAI and AWS publish inference compiler',
                'source': 'OpenAI Blog',
                'source_text': LONG_EN_A,
                'url': 'https://example.org/a',
                'published_at': '2026-12-08T01:00:00+00:00',
                'discovered_at': '2026-12-08T02:00:00+00:00',
                'date_basis': 'feed_published',
                'time': '1小时前',
            },
            {
                'title': 'Wearable exoskeleton cuts muscle load',
                'source': 'TechXplore Robotics',
                'source_text': LONG_EN_B,
                'url': 'https://example.org/b',
                'published_at': '2026-12-08T01:00:00+00:00',
                'discovered_at': '2026-12-08T02:00:00+00:00',
                'date_basis': 'feed_published',
                'time': '1小时前',
            },
        ]
        batch_reply = json.dumps({
            'items': [
                {
                    'idx': 0, 'skip': False,
                    'title': 'OpenAI与AWS发布分布式推理编译器基准',
                    'summary': 'OpenAI与AWS联合发布分布式推理编译器基准，优化多节点内存带宽调度与算子融合。',
                    'body': '研究团队在64节点测试集群上评测了新的分布式推理编译器。\\n\\n论文同步公开了性能剖析轨迹与硬件利用率指标。',
                    'category': 'AI 基础设施', 'tags': ['推理优化', '算力'],
                    'stocks': [{'name': '亚马逊', 'ticker': 'AMZN', 'reason': 'AWS参与发布', 'confidence': 'high'}],
                },
                # Intentionally omit idx=1 to verify automatic single-item fallback!
            ]
        }, ensure_ascii=False)
        single_reply = json.dumps({
            'skip': False,
            'title': '可穿戴外骨骼在实验室评估中降低下肢肌肉负荷',
            'summary': '欧洲高校团队展示轻量化可穿戴外骨骼，在受控试验中降低站坐转换时的下肢肌肉激活水平。',
            'body': '研究汇总15项实验室评估，显示动力刚性驱动装置可降低股四头肌峰值负荷。\n\n设备在多小时耐力评估中保持了步态稳定与关节对齐。',
            'category': '机器人', 'tags': ['外骨骼', '机器人'], 'stocks': [],
        }, ensure_ascii=False)
        with patch.object(news, 'call_model', side_effect=[batch_reply, single_reply]) as model:
            outs = news.enrich_batch_prepared(prepared)
        self.assertEqual(model.call_count, 2)
        self.assertEqual([o['status'] for o in outs], ['success', 'success'])
        self.assertNotIn('\\n', outs[0]['item']['body'])
        self.assertIn('\n\n', outs[0]['item']['body'])
        self.assertEqual(outs[1]['item']['category'], '机器人')

    def test_low_retry_errors_exhaust_in_two_attempts(self):
        q = {}
        raw = {'url': 'https://example.org/stub', 'title': 'Stub'}
        news.update_retry(q, raw, {'status': 'retry', 'error': 'insufficient_source'})
        self.assertFalse(q['https://example.org/stub']['exhausted'])
        news.update_retry(q, raw, {'status': 'retry', 'error': 'insufficient_source'})
        self.assertTrue(q['https://example.org/stub']['exhausted'])

    def test_verify_manifest_detects_tampering_and_hardlink_rollback_preserves_live(self):
        before = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            try:
                os.chdir(root)
                items = [
                    {
                        'id': f'{i:016x}', 'title': f'测试标题{i}', 'summary': '这是一条用于事务校验测试的完整中文摘要内容。',
                        'body': '第一段正文说明测试场景与数据完整性校验。\n\n第二段正文确认硬链接暂存回滚不破坏原文件。',
                        'category': '人工智能', 'tags': ['AI'], 'source': 'TechCrunch', 'time': '刚刚',
                        'ts': '2026-12-08T01:00:00+00:00', 'url': f'https://example.org/{i}', 'image': '', 'stocks': [],
                    }
                    for i in range(1, 13)
                ]
                news.persist_batch(items, {'text': 'ok', 'highlights': []}, {}, {'items': {}}, [], added=12,
                                   sources=[{'source': 'TechCrunch', 'ok': True, 'count': 12}])
                self.assertEqual(tx.verify_manifest(root, minimum=10)['total'], 12)

                # Simulated crash during staged write must keep live intact
                with self.assertRaises(RuntimeError):
                    with tx.staged_cwd(root):
                        news._write_data(items + [{**items[0], 'id': f'{99:016x}', 'url': 'https://example.org/99'}],
                                         {'text': 'new', 'highlights': []})
                        raise RuntimeError('crash before install')
                self.assertEqual(tx.verify_manifest(root, minimum=10)['total'], 12)

                # Tampering with live shard must fail verify_manifest
                (root / 'data/feed.json').write_text('{}', encoding='utf-8')
                with self.assertRaises(tx.BatchValidationError):
                    tx.verify_manifest(root, minimum=10)
            finally:
                os.chdir(before)


if __name__ == '__main__':
    unittest.main()
