const store = require("../lib/news-store");

module.exports = async function (req, res) {
  if (req.method !== "GET") return res.status(405).json({ error: "GET only" });
  const q =
    req.query ||
    Object.fromEntries(new URL(req.url, "http://local").searchParams);
  res.setHeader(
    "Cache-Control",
    "public, max-age=10, s-maxage=10, stale-while-revalidate=30",
  );
  try {
    if (q.symbols === "1") {
      const { data } = await store.recentIndex(1500);
      return res.status(200).json({
        symbols: [
          ...new Set(
            data
              .flatMap((n) => (n.stocks || []).map((s) => s.ticker))
              .filter(Boolean),
          ),
        ],
      });
    }
    if (q.timeline === "1" && q.id) {
      const rawItem = await store.article(String(q.id));
      if (!rawItem) return res.status(404).json({ error: "未找到这条资讯" });
      const item = store.decorateStocks(rawItem);
      const { data: idx } = await store.recentIndex(4500);
      const timeline = store.buildTimeline(item, idx, Math.min(16, Math.max(4, parseInt(q.limit, 10) || 10)));
      return res.status(200).json({ item, timeline });
    }
    if (q.id) {
      const rawItem = await store.article(String(q.id));
      const item = rawItem ? store.decorateStocks(rawItem) : null;
      return res
        .status(item ? 200 : 404)
        .json(item ? { item } : { error: "未找到这条资讯" });
    }
    const [feed, status] = await Promise.all([
      store.readData("feed.json"),
      store.readData("status.json"),
    ]);
    if (q.status === "1")
      return res
        .status(200)
        .json({
          ...status.data,
          stale: status.stale,
          version: feed.data.version,
        });
    const offset = Math.max(0, Math.min(100000, parseInt(q.offset, 10) || 0));
    const limit = Math.max(1, Math.min(60, parseInt(q.limit, 10) || 40));
    let items;
    const archived = Boolean(q.q || q.archive === "1" || q.from || q.to || q.source);
    if (archived) {
      items = await store.search(String(q.q || "").slice(0, 200), q);
      if (q.view === "global") items = store.filterView(items, "global");
      else if (q.view) items = items.map((n) => store.decorateStocks(n));
    } else {
      items = feed.data.items.filter(
        (n) => !q.category || n.category === q.category,
      );
      if (q.view) items = store.filterView(items, q.view);
    }
    return res.status(200).json({
      items: items.slice(offset, offset + limit),
      total: items.length,
      archiveTotal: feed.data.total,
      categoryTotal: q.category ? (feed.data.categories[q.category] || 0) : feed.data.total,
      scope: archived ? "archive" : "recent",
      view: q.view || "latest",
      nextOffset: offset + limit < items.length ? offset + limit : null,
      digest: feed.data.digest,
      pulse: store.computePulse(feed.data.items),
      categories: feed.data.categories,
      sources: feed.data.sources,
      version: feed.data.version,
      status: { ...status.data, stale: status.stale || feed.stale },
    });
  } catch (error) {
    if (error instanceof RangeError) return res.status(400).json({ error: error.message });
    return res.status(503).json({ error: "资讯暂时无法加载，请稍后重试。" });
  }
};
