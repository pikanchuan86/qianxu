const test = require("node:test");
const assert = require("node:assert/strict");
const store = require("../lib/news-store");
const handler = require("../api/news");

test("signal view ranks frontier primary sources above consumer fluff and enforces diversity", () => {
  const now = Date.parse("2026-12-09T09:00:00Z");
  const items = [
    {
      id: "0000000000000001",
      title: "某品牌新机配色开售 2999 元起真机图赏",
      category: "消费电子",
      source: "IT之家",
      ts: "2026-12-09T08:55:00Z",
    },
    {
      id: "0000000000000002",
      title: "OpenAI 发布新一代多模态推理模型并开源核心评测集",
      category: "人工智能",
      source: "OpenAI Blog",
      importance: 5,
      whyItMatters: "推动代码与科学推理成本大幅下降",
      stocks: [{ name: "微软", ticker: "MSFT", confidence: "high" }],
      ts: "2026-12-09T07:00:00Z",
    },
    {
      id: "0000000000000003",
      title: "MIT 物理学家确认中微子激光关键突破",
      category: "量子科技",
      source: "ScienceDaily",
      ts: "2026-12-09T06:00:00Z",
    },
  ];
  const ranked = store.filterView(items, "signal", now);
  assert.equal(ranked[0].id, "0000000000000002");
  assert.equal(ranked[0].signalTier, "S");
  assert.equal(ranked[ranked.length - 1].id, "0000000000000001");
});

test("global view filters out Chinese wire sources cleanly", () => {
  const items = [
    { id: "a1", title: "国内快讯", source: "IT之家", ts: "2026-12-09T08:00:00Z" },
    { id: "a2", title: "Global AI", source: "TechCrunch", ts: "2026-12-09T07:00:00Z" },
    { id: "a3", title: "国内媒体", source: "量子位", ts: "2026-12-09T06:00:00Z" },
  ];
  const out = store.filterView(items, "global");
  assert.deepEqual(out.map((x) => x.id), ["a2"]);
});

test("computePulse summarizes hot stocks, categories, and global ratio", () => {
  const items = [
    { id: "1", source: "TechCrunch", category: "人工智能", tags: ["大模型", "开源"], stocks: [{ name: "英伟达", ticker: "NVDA", confidence: "high" }] },
    { id: "2", source: "IT之家", category: "人工智能", tags: ["大模型"], stocks: [{ name: "英伟达", ticker: "NVDA", confidence: "medium" }] },
    { id: "3", source: "Ars Technica", category: "半导体与先进制造", tags: ["2nm"], stocks: [{ name: "台积电", ticker: "TSM", confidence: "high" }] },
  ];
  const pulse = store.computePulse(items);
  assert.equal(pulse.globalRatio, 67);
  assert.equal(pulse.hotStocks[0].ticker, "NVDA");
  assert.equal(pulse.hotStocks[0].count, 2);
  assert.equal(pulse.hotCategories[0].category, "人工智能");
});

test("buildTimeline and timeline API return chronologically ordered related history", async (t) => {
  const target = {
    id: "aaaaaaaaaaaaaaaa",
    title: "英伟达发布新一代 Blackwell Ultra 算力集群",
    tags: ["英伟达", "算力"],
    stocks: [{ name: "英伟达", ticker: "NVDA", confidence: "high" }],
    ts: "2026-12-09T08:00:00Z",
  };
  const idx = [
    target,
    { id: "bbbbbbbbbbbbbbbb", title: "英伟达 Q3 数据中心营收暴涨", tags: ["英伟达"], stocks: [{ name: "英伟达", ticker: "NVDA" }], ts: "2026-11-20T08:00:00Z" },
    { id: "cccccccccccccccc", title: "英伟达与台积电扩大 CoWoS 封装产能", tags: ["英伟达", "台积电"], stocks: [{ name: "英伟达", ticker: "NVDA" }], ts: "2026-10-15T08:00:00Z" },
    { id: "dddddddddddddddd", title: "南极企鹅迁徙路线最新研究", tags: ["生态"], stocks: [], ts: "2026-12-01T08:00:00Z" },
  ];
  t.mock.method(store, "article", async (id) => (id === target.id ? target : null));
  t.mock.method(store, "recentIndex", async () => ({ data: idx, stale: false }));

  let payload;
  await handler(
    { method: "GET", query: { timeline: "1", id: target.id } },
    {
      setHeader() {},
      status(code) {
        assert.equal(code, 200);
        return this;
      },
      json(v) {
        payload = v;
      },
    },
  );
  assert.equal(payload.item.id, target.id);
  assert.deepEqual(payload.timeline.map((x) => x.id), ["bbbbbbbbbbbbbbbb", "cccccccccccccccc"]);
});

test("latest view sorts strictly chronologically newest-first and infers bullish/bearish stock impacts", () => {
  const items = [
    {
      id: "old1",
      title: "美国起诉芯片走私案涉英伟达产品",
      source: "TechCrunch",
      ts: "2026-12-09T08:00:00Z",
      stocks: [{ name: "英伟达", ticker: "NVDA", reason: "因芯片走私案遭司法部指控与合规调查" }],
    },
    {
      id: "new1",
      title: "Rivian 解锁 Uber 2.5 亿美元投资推进自动驾驶商业化",
      source: "TechCrunch",
      ts: "2026-12-09T14:30:00Z",
      stocks: [{ name: "Uber", ticker: "UBER", reason: "战略投资与自动驾驶商业化合作推进" }],
    },
  ];
  const out = store.filterView(items, "latest");
  assert.deepEqual(out.map((x) => x.id), ["new1", "old1"]);
  assert.equal(out[0].stocks[0].impact, "bullish");
  assert.equal(out[1].stocks[0].impact, "bearish");
});
