const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const store = require("../lib/news-store");

test("terms and rank match C++, C#, .NET, 5G, and single-char queries", () => {
  assert(store.terms("C++ 编译器优化").includes("c++"));
  assert(store.terms("C# 和 .NET 10 发布").includes("c#"));
  assert(store.terms("C# 和 .NET 10 发布").includes(".net"));
  assert(store.terms("在C++中实现5G协议").includes("c++"));
  assert(store.terms("在C++中实现5G协议").includes("5g"));
  assert(store.terms("锂").includes("锂"));

  const items = [
    { id: "cpp", title: "ISO发布C++26新标准草案", summary: "引入并发特性", ts: "2026-12-02T01:00:00Z" },
    { id: "other", title: "量子芯片新突破", summary: "低温比特", ts: "2026-12-02T02:00:00Z" },
  ];
  assert.equal(store.rank(items, "C++")[0].item.id, "cpp");
});

test("rank handles unknown publication date via discovered_at without NaN sort glitches", () => {
  const items = [
    { id: "older", title: "DeepMind 开源模型进展", summary: "详细测试", ts: "2026-11-01T00:00:00Z" },
    { id: "unknown_new", title: "DeepMind 开源模型进展", summary: "详细测试", ts: "", discovered_at: "2026-12-02T09:00:00Z" },
  ];
  const ranked = store.rank(items, "DeepMind");
  assert.equal(ranked[0].item.id, "unknown_new");
});

test("readIndex uses monthly manifest, prunes by date range, and supports recentIndex limit", async (t) => {
  const fetched = [];
  const manifest = {
    schema: 1,
    version: "v1",
    total: 3,
    months: [
      { month: "2026-12", file: "index/2026-12.json", count: 2, sha256: "a" },
      { month: "2026-11", file: "index/2026-11.json", count: 1, sha256: "b" },
    ],
  };
  const dec = [
    { id: "d1", title: "12月新闻1", ts: "2026-12-02T01:00:00Z", stocks: [{ ticker: "NVDA" }] },
    { id: "d2", title: "12月新闻2", ts: "2026-12-01T01:00:00Z", stocks: [{ ticker: "AAPL" }] },
  ];
  const nov = [
    { id: "n1", title: "11月新闻1", ts: "2026-11-15T01:00:00Z", stocks: [{ ticker: "MSFT" }] },
  ];

  const prevBase = process.env.DATA_BASE_URL;
  process.env.DATA_BASE_URL = "https://example.invalid/main/data/";
  t.after(() => {
    if (prevBase === undefined) delete process.env.DATA_BASE_URL;
    else process.env.DATA_BASE_URL = prevBase;
  });

  t.mock.method(global, "fetch", async (url) => {
    const name = String(url).split("/main/data/")[1];
    fetched.push(name);
    const map = { "index/manifest.json": manifest, "index/2026-12.json": dec, "index/2026-11.json": nov };
    if (!map[name]) return { ok: false, status: 404 };
    return { ok: true, status: 200, json: async () => map[name] };
  });

  // Only Dec should be fetched when limit=2
  const recent = await store.recentIndex(2);
  assert.equal(recent.data.length, 2);
  assert(fetched.includes("index/2026-12.json"));
  assert(!fetched.includes("index/2026-11.json"));

  // Date range strictly in November should fetch Nov shard
  const novOnly = await store.readIndex({ from: "2026-11-01", to: "2026-11-30" });
  assert.equal(novOnly.data.length, 1);
  assert.equal(novOnly.data[0].id, "n1");
  assert(fetched.includes("index/2026-11.json"));
});

test("detail.html normalizes literal backslash-n before splitting paragraphs", () => {
  const html = fs.readFileSync(path.join(__dirname, "..", "detail.html"), "utf8");
  assert.match(html, /replace\(\/\\\\r\\\\n\|\\\\n\/g,\s*"\\n"\)/);
});
