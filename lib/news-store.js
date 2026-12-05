const fs = require("fs/promises");
const path = require("path");

const cache = new Map();
const pending = new Map();
const TTL = 60000;
const ARCHIVE_TTL = 600000;
const CACHE_MAX = 120;

function remoteBase() {
  const base = String(process.env.DATA_BASE_URL || "").trim();
  if (!base) return "";
  return base.endsWith("/") ? base : base + "/";
}

async function readData(name, ttl = TTL) {
  const previous = cache.get(name);
  if (previous && Date.now() - previous.at < ttl) return previous.value;
  if (pending.has(name)) return pending.get(name);
  const task = (async () => {
    let value,
      stale = false;
    const rawBase = remoteBase();
    if (process.env.AID_LOCAL_DATA === "1" || !rawBase) {
      value = JSON.parse(
        await fs.readFile(path.join(__dirname, "..", "data", name), "utf8"),
      );
    } else {
      try {
        const response = await fetch(rawBase + name, {
          signal: AbortSignal.timeout(10000),
        });
        if (!response.ok) throw new Error("News data HTTP " + response.status);
        value = await response.json();
      } catch (error) {
        stale = true;
        if (previous) value = previous.value.data;
        else
          value = JSON.parse(
            await fs.readFile(path.join(__dirname, "..", "data", name), "utf8"),
          );
      }
    }
    const result = { data: value, stale };
    if (cache.size >= CACHE_MAX) cache.delete(cache.keys().next().value);
    cache.set(name, { at: Date.now(), value: result });
    return result;
  })().finally(() => pending.delete(name));
  pending.set(name, task);
  return task;
}

function monthFromDate(value) {
  if (!value) return null;
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  return value.slice(0, 7);
}

async function readIndex(options = {}) {
  const fromMonth = monthFromDate(options.from);
  const toMonth = monthFromDate(options.to);
  const limit = Number.isFinite(options.limit) && options.limit > 0 ? options.limit : 0;

  let manifestRes;
  try {
    manifestRes = await readData("index/manifest.json", TTL);
  } catch {
    manifestRes = null;
  }

  const months = manifestRes?.data?.months;
  if (!Array.isArray(months) || !months.length) {
    return readData("index.json", TTL);
  }

  const latestMonth = months[0]?.month;
  const selected = months.filter((entry) => {
    const m = entry.month;
    if (!m || !entry.file) return false;
    if (fromMonth || toMonth) {
      if (m === "unknown") return false;
      if (fromMonth && m < fromMonth) return false;
      if (toMonth && m > toMonth) return false;
    }
    return true;
  });

  if (limit > 0) {
    const rows = [];
    let stale = Boolean(manifestRes.stale);
    for (const entry of selected) {
      const ttl = entry.month === latestMonth ? TTL : ARCHIVE_TTL;
      const part = await readData(entry.file, ttl);
      if (part.stale) stale = true;
      if (Array.isArray(part.data)) rows.push(...part.data);
      if (rows.length >= limit) break;
    }
    return { data: rows.slice(0, limit), stale };
  }

  const parts = await Promise.all(
    selected.map((entry) =>
      readData(entry.file, entry.month === latestMonth ? TTL : ARCHIVE_TTL),
    ),
  );
  const rows = [];
  let stale = Boolean(manifestRes.stale);
  for (const part of parts) {
    if (part.stale) stale = true;
    if (Array.isArray(part.data)) rows.push(...part.data);
  }
  return { data: rows, stale };
}

async function recentIndex(limit = 1500) {
  return readIndex({ limit });
}

function terms(text) {
  const input = String(text || "").toLowerCase();
  const chunks = [];
  const symbolRe =
    /(?<![a-z0-9_])(c\+\+|c#|f#|\.net|node\.js|next\.js|vue\.js|3d|5g|6g|ai|xr|ar|vr|ev|l4)(?![a-z0-9_+#])/gi;
  for (const match of input.matchAll(symbolRe)) {
    chunks.push(match[1].toLowerCase());
  }
  const segmenter = new Intl.Segmenter("zh-CN", { granularity: "word" });
  const stop = new Set([
    "今天",
    "最近",
    "现在",
    "什么",
    "哪些",
    "这个",
    "那个",
    "这篇",
    "新闻",
    "资讯",
    "一下",
    "如何",
    "为什么",
    "有什么",
    "有没有",
    "影响",
    "进展",
    "情况",
    "请问",
    "帮我",
    "以及",
    "还有",
    "一下子",
  ]);
  for (const part of segmenter.segment(input)) {
    if (part.isWordLike && part.segment.length >= 2 && !stop.has(part.segment))
      chunks.push(part.segment);
  }
  for (const alias of [
    "英伟达",
    "半导体",
    "脑机接口",
    "人工智能",
    "商业航天",
    "比亚迪",
    "机器人",
  ]) {
    if (input.includes(alias)) chunks.push(alias);
  }
  if (/英伟达|nvidia|\bnvda\b/.test(input))
    chunks.push("英伟达", "nvidia", "nvda");
  if (/微软|microsoft|\bmsft\b/.test(input))
    chunks.push("微软", "microsoft", "msft");
  if (/苹果|apple|\baapl\b/.test(input)) chunks.push("苹果", "apple", "aapl");
  if (!chunks.length) {
    const trimmed = input.trim();
    if (trimmed && !stop.has(trimmed)) chunks.push(trimmed);
  }
  return [...new Set(chunks)].slice(0, 30);
}

function dateMs(item) {
  const ms = Date.parse(item.ts || item.published_at || item.discovered_at || "");
  return Number.isFinite(ms) ? ms : 0;
}

function rank(items, query) {
  const needles = terms(query);
  if (!needles.length) return [];
  return items
    .map((n) => {
      const title = String(n.title || "").toLowerCase();
      const summary = String(n.summary || "").toLowerCase();
      const labels = [
        n.category,
        ...(n.tags || []),
        ...(n.stocks || []).flatMap((s) => [s.name, s.ticker]),
      ]
        .join(" ")
        .toLowerCase();
      const score = needles.reduce(
        (score, t) =>
          score +
          (title.includes(t) ? 8 : 0) +
          (summary.includes(t) ? 3 : 0) +
          (labels.includes(t) ? 2 : 0),
        0,
      );
      return { item: n, score };
    })
    .filter((x) => x.score > 0)
    .sort((a, b) => b.score - a.score || dateMs(b.item) - dateMs(a.item));
}

async function article(id) {
  if (!/^[a-f0-9]{16}$/.test(String(id))) return null;
  const result = await readData("articles/" + id.slice(0, 2) + ".json");
  return result.data[id] || null;
}

function dateStart(value) {
  if (!value) return null;
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) throw new RangeError("日期格式无效");
  const utc = Date.parse(value + "T00:00:00Z");
  if (!Number.isFinite(utc) || new Date(utc).toISOString().slice(0, 10) !== value)
    throw new RangeError("日期无效");
  return utc - 8 * 60 * 60 * 1000;
}

function filterItems(data, query, options = {}) {
  const from = dateStart(options.from), to = dateStart(options.to);
  if (from !== null && to !== null && from > to)
    throw new RangeError("起始日期不能晚于截止日期");
  let items = data.filter(
    (n) =>
      (!options.category || n.category === options.category) &&
      (!options.source || n.source === options.source) &&
      (from === null || Date.parse(n.ts) >= from) &&
      (to === null || Date.parse(n.ts) < to + 86400000),
  );
  if (query) items = rank(items, query).map((x) => x.item);
  return items;
}

async function search(query, options = {}) {
  // Validate dates before fetching shards so invalid ranges fail fast.
  const from = dateStart(options.from), to = dateStart(options.to);
  if (from !== null && to !== null && from > to)
    throw new RangeError("起始日期不能晚于截止日期");
  const { data } = await readIndex(options);
  return filterItems(data, query, options);
}

module.exports = {
  readData,
  readIndex,
  recentIndex,
  terms,
  rank,
  article,
  dateStart,
  filterItems,
  search,
};
