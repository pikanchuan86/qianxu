import json
import unittest
from pathlib import Path
from unittest import mock

import enrich_news as en


class IntelligenceUXTest(unittest.TestCase):
    def test_fluff_titles_are_excluded_without_harming_real_tech(self):
        self.assertTrue(en.editorial_exclusion_reason("小鹏GX超级增程创吉尼斯纪录，跨越6035米海拔高度差"))
        self.assertTrue(en.editorial_exclusion_reason("雷军晒小米18标准版徕卡2亿大底潜望长焦镜头模组"))
        self.assertTrue(en.editorial_exclusion_reason("新品旗舰真机图赏：全新配色亮相"))
        self.assertEqual(en.editorial_exclusion_reason("台积电2nm N2试产良率超预期，苹果英伟达预订2027产能"), "")
        self.assertEqual(en.editorial_exclusion_reason("OpenAI 发布新一代多模态推理模型"), "")

    def test_build_article_preserves_importance_why_and_takeaways(self):
        raw = {
            "title": "TSMC 2nm yield exceeds target",
            "source": "TechCrunch",
            "url": "https://example.com/tsmc-n2",
            "published_at": "2026-12-09T06:00:00+00:00",
            "discovered_at": "2026-12-09T06:05:00+00:00",
            "date_basis": "feed_published",
            "source_kind": "feed",
        }
        out = {
            "skip": False,
            "title": "台积电2nm试产良率超预期",
            "summary": "台积电2nm N2制程在2026年第四季度试产良率超过内部目标5个百分点以上。",
            "body": "台积电告知供应链合作伙伴，其2nm N2制程采用GAA纳米片晶体管架构，试产良率超出预期。\n\n苹果、英伟达与AMD已预订2026年底至2027年初期量产晶圆产能。",
            "category": "半导体与先进制造",
            "tags": ["台积电", "2nm"],
            "importance": 5,
            "whyItMatters": "直接决定2027年头部AI芯片的能效与产能供给格局。",
            "takeaways": ["N2试产良率超目标5个百分点", "苹果/英伟达/AMD已锁定首批产能"],
            "stocks": [{"name": "台积电", "ticker": "TSM", "impact": "bullish", "reason": "N2制程量产主体", "confidence": "high"}],
        }
        art = en._build_article_from_output(out, raw, "TSMC 2nm source text " * 20)
        self.assertIsNotNone(art)
        self.assertEqual(art["importance"], 5)
        self.assertEqual(art["whyItMatters"], "直接决定2027年头部AI芯片的能效与产能供给格局。")
        self.assertEqual(len(art["takeaways"]), 2)
        self.assertEqual(art["stocks"][0]["impact"], "bullish")
        self.assertEqual(en.normalize_impact("利空"), "bearish")
        self.assertEqual(en.normalize_impact("中性"), "neutral")
        self.assertIn("importance", en.LIST_KEYS)
        self.assertIn("whyItMatters", en.LIST_KEYS)
        self.assertIn("takeaways", en.LIST_KEYS)

    def test_digest_pool_balances_high_volume_sources(self):
        items = []
        for i in range(15):
            items.append({
                "id": f"{i:016x}",
                "title": f"IT之家快讯 {i}",
                "source": "IT之家",
                "category": "消费电子",
                "ts": f"2026-12-09T08:{i:02d}:00+00:00",
            })
        for i in range(6):
            items.append({
                "id": f"{100 + i:016x}",
                "title": f"OpenAI Breakthrough {i}",
                "source": "OpenAI Blog",
                "category": "人工智能",
                "importance": 5,
                "ts": f"2026-12-09T07:{i:02d}:00+00:00",
            })
        pool = en._digest_pool(items, limit=10)
        ithome_cnt = sum(1 for n in pool if n["source"] == "IT之家")
        openai_cnt = sum(1 for n in pool if n["source"] == "OpenAI Blog")
        self.assertLessEqual(ithome_cnt, 4)
        self.assertGreaterEqual(openai_cnt, 5)


if __name__ == "__main__":
    unittest.main()
