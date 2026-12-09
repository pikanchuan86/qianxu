const fs = require("fs/promises");
const path = require("path");

const cache = new Map();
const pending = new Map();
const TTL = 8000;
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

const CN_WIRE_SOURCES = new Set(["IT之家", "极客公园", "量子位", "开源中国", "Solidot", "cnBeta", "少数派"]);
const TIER1_SOURCES = new Set([
  "OpenAI Blog",
  "DeepMind Blog",
  "HuggingFace Blog",
  "NVIDIA Blog",
  "Google AI Blog",
  "AWS News",
  "Cloudflare Blog",
  "GitHub Blog",
  "arXiv AI",
  "arXiv Robotics",
  "MIT Tech Review",
  "IEEE Spectrum",
  "Quanta",
  "Nature",
  "Nature News",
  "SpaceNews",
  "Spaceflight Now",
  "TechCrunch",
  "Ars Technica",
  "Wired",
  "ScienceDaily",
  "MedicalXpress",
  "TechXplore Robotics",
  "Electrek",
  "InsideEVs",
  "Hacker News",
  "Space.com",
  "Tom's Hardware",
  "Phoronix",
  "ServeTheHome",
  "ZDNet",
  "CNET News",
  "The Next Web",
  "New Atlas",
  "Hackaday",
  "Robotics & Automation News",
  "BBC World",
  "BBC中文",
  "Al Jazeera",
  "CNBC Tech",
  "CNBC World",
  "SiliconANGLE",
  "SemiEngineering",
  "The Hacker News",
  "Dark Reading",
  "SecurityWeek",
  "CleanTechnica",
  "9to5Mac",
]);
const FRONTIER_CATEGORIES = new Set([
  "人工智能",
  "AI 基础设施",
  "半导体与先进制造",
  "量子科技",
  "商业航天",
  "脑机接口",
  "机器人",
  "生物医药",
  "新材料",
]);
const HIGH_SIGNAL_TITLE_RE =
  /突破|发布|开源|量产|获批|融资|收购|禁令|制裁|国标|芯片|大模型|算力|临床|核聚变|核反应堆|发射|研究|报告|标准|世界模型|芯片|晶圆|光刻|量子|脑机|autonomous|breakthrough|open[- ]source|launch|fda|billion|million|benchmark/i;
const LOW_SIGNAL_TITLE_RE =
  /开售|元起|配色|真机|晒|吉尼斯|壁纸|外观|预售|首销|优惠|国补|手办|保护壳|启动参数|图赏|限量/i;

function computeSignal(item, nowMs = Date.now()) {
  const explicit = Number(item.importance);
  let base = Number.isFinite(explicit) && explicit >= 1 && explicit <= 5 ? explicit : 3.0;
  const src = String(item.source || "");
  if (TIER1_SOURCES.has(src)) base += 1.05;
  else if (src === "IT之家") base -= 1.15;
  else if (CN_WIRE_SOURCES.has(src)) base += 0.1;

  if (FRONTIER_CATEGORIES.has(item.category)) base += 0.5;
  else if (item.category === "消费电子") base -= 0.45;

  const strongStocks = (item.stocks || []).filter((s) => s && s.ticker && s.confidence !== "low");
  if (strongStocks.length) base += 0.35;
  if (item.whyItMatters || (Array.isArray(item.takeaways) && item.takeaways.length)) base += 0.25;

  const title = String(item.title || "");
  if (HIGH_SIGNAL_TITLE_RE.test(title)) base += 0.35;
  if (LOW_SIGNAL_TITLE_RE.test(title)) base -= 0.95;

  const ts = dateMs(item);
  const ageHours = ts ? Math.max(0, (nowMs - ts) / 3600000) : 36;
  const recency = Math.exp(-ageHours / 6);
  const freshBoost = ageHours <= 1.5 ? 1.18 : ageHours <= 3 ? 1.08 : 1.0;
  const score = Math.max(0.1, base) * (0.18 + 0.82 * recency) * freshBoost;
  const tier = base >= 4.45 ? "S" : base >= 3.55 ? "A" : "B";
  return { base, score: Math.round(score * 1000) / 1000, tier };
}

const BEARISH_RE =
  /起诉|诉讼|指控|罚款|制裁|禁令|管制|停产|召回|裁员|下跌|暴跌|亏损|下滑|承压|受阻|冲击|竞争加剧|替代|取代|威胁|流失|终止|取消|推迟|延迟|漏洞|攻击|关停|泄密|调查|反垄断|走私|负面|利空|压力|警告|削弱|缩水|被查/i;
const BULLISH_RE =
  /投资|融资|获批|订单|合同|中标|创.{0,4}新高|增长|暴涨|大涨|营收.{0,6}增|突破|量产|领先|合作|绑定|赋能|降本|提效|受益|扩张|扩产|超预期|首款|发布|推出|开源|份额.{0,4}(?:破|升|增)|获.{0,4}证|推进|商业化|利好|推动|加速|强劲|解锁/i;

function normalizeImpact(raw) {
  const v = String(raw || "").trim().toLowerCase();
  if (v === "bullish" || v === "positive" || v === "利好") return "bullish";
  if (v === "bearish" || v === "negative" || v === "利空") return "bearish";
  if (v === "neutral" || v === "中性") return "neutral";
  return "";
}

function inferStockImpact(stock, item) {
  const explicit = normalizeImpact(stock && stock.impact);
  if (explicit) return explicit;
  const reason = String((stock && stock.reason) || "");
  const context = reason || [item && item.title, item && item.whyItMatters].filter(Boolean).join(" ");
  const bear = BEARISH_RE.test(context);
  const bull = BULLISH_RE.test(context);
  if (bear && !bull) return "bearish";
  if (bull && !bear) return "bullish";
  if (bear && bull) {
    // When both appear in reason, check title/reason polarity balance
    const title = String((item && item.title) || "");
    if (BEARISH_RE.test(title) && !BULLISH_RE.test(title)) return "bearish";
    if (BULLISH_RE.test(title) && !BEARISH_RE.test(title)) return "bullish";
    return "neutral";
  }
  return "neutral";
}

function decorateStocks(item) {
  if (!item || !Array.isArray(item.stocks) || !item.stocks.length) return item;
  return {
    ...item,
    stocks: item.stocks.map((s) =>
      s && typeof s === "object" ? { ...s, impact: inferStockImpact(s, item) } : s,
    ),
  };
}

function decorateSignal(item, nowMs = Date.now()) {
  const sig = computeSignal(item, nowMs);
  return decorateStocks({ ...item, signalTier: sig.tier, signalScore: sig.score });
}

function rankSignal(items, nowMs = Date.now()) {
  const scored = items.map((n) => {
    const sig = computeSignal(n, nowMs);
    return { item: decorateStocks({ ...n, signalTier: sig.tier, signalScore: sig.score }), score: sig.score };
  });
  scored.sort((a, b) => b.score - a.score || dateMs(b.item) - dateMs(a.item));

  // Diversity interleaving for top 48 slots so no high-volume wire floods the hero feed.
  const top = [];
  const deferred = [];
  const srcCount = new Map();
  let lastSource = "";
  let streak = 0;

  for (const entry of scored) {
    if (top.length >= 48) {
      deferred.push(entry.item);
      continue;
    }
    const src = String(entry.item.source || "");
    const cap = top.length < 12 ? 2 : (src === "IT之家" ? 7 : 8);
    const count = srcCount.get(src) || 0;
    if (count >= cap || (src && src === lastSource && streak >= 2)) {
      deferred.push(entry.item);
      continue;
    }
    top.push(entry.item);
    srcCount.set(src, count + 1);
    if (src === lastSource) streak++;
    else {
      lastSource = src;
      streak = 1;
    }
  }
  return top.concat(deferred);
}

function filterView(items, view, nowMs = Date.now()) {
  const mode = String(view || "").toLowerCase();
  if (mode === "signal") return rankSignal(items, nowMs);
  if (mode === "global") {
    return items
      .filter((n) => !CN_WIRE_SOURCES.has(String(n.source || "")))
      .slice()
      .sort((a, b) => dateMs(b) - dateMs(a))
      .map((n) => decorateSignal(n, nowMs));
  }
  if (mode === "latest" || mode === "wire") {
    return items
      .slice()
      .sort((a, b) => dateMs(b) - dateMs(a))
      .map((n) => decorateSignal(n, nowMs));
  }
  return items;
}

function computePulse(items) {
  const slice = (items || []).slice(0, 240);
  const stockMap = new Map();
  const catMap = new Map();
  const tagMap = new Map();
  let globalCount = 0;
  for (const n of slice) {
    if (!CN_WIRE_SOURCES.has(String(n.source || ""))) globalCount++;
    if (n.category) catMap.set(n.category, (catMap.get(n.category) || 0) + 1);
    for (const t of n.tags || []) {
      const clean = String(t || "").trim();
      if (clean && clean.length >= 2 && clean.length <= 12) {
        tagMap.set(clean, (tagMap.get(clean) || 0) + 1);
      }
    }
    const seenTicker = new Set();
    for (const s of n.stocks || []) {
      if (!s || !s.ticker || s.confidence === "low" || seenTicker.has(s.ticker)) continue;
      seenTicker.add(s.ticker);
      const imp = inferStockImpact(s, n);
      const cur = stockMap.get(s.ticker) || {
        ticker: s.ticker,
        name: s.name || s.ticker,
        count: 0,
        bull: 0,
        bear: 0,
      };
      cur.count++;
      if (imp === "bullish") cur.bull++;
      else if (imp === "bearish") cur.bear++;
      if (!cur.name && s.name) cur.name = s.name;
      stockMap.set(s.ticker, cur);
    }
  }
  const total = slice.length || 1;
  const hotStocks = [...stockMap.values()]
    .map((s) => ({
      ticker: s.ticker,
      name: s.name,
      count: s.count,
      impact: s.bull > s.bear ? "bullish" : s.bear > s.bull ? "bearish" : "neutral",
    }))
    .sort((a, b) => b.count - a.count)
    .slice(0, 10);
  const hotCategories = [...catMap.entries()]
    .map(([category, count]) => ({ category, count, pct: Math.round((count / total) * 100) }))
    .sort((a, b) => b.count - a.count)
    .slice(0, 6);
  const hotTags = [...tagMap.entries()]
    .map(([tag, count]) => ({ tag, count }))
    .sort((a, b) => b.count - a.count)
    .slice(0, 12);
  return {
    sampleSize: slice.length,
    globalRatio: Math.round((globalCount / total) * 100),
    hotStocks,
    hotCategories,
    hotTags,
  };
}

function buildTimeline(target, indexRows, limit = 10) {
  if (!target) return [];
  const seeds = [];
  for (const s of target.stocks || []) {
    if (s && s.confidence !== "low") {
      if (s.name) seeds.push(s.name);
      if (s.ticker) seeds.push(s.ticker);
    }
  }
  for (const t of (target.tags || []).slice(0, 3)) {
    if (t) seeds.push(t);
  }
  if (!seeds.length && target.title) seeds.push(target.title);
  const query = seeds.join(" ");
  const ranked = rank(indexRows || [], query);
  const seenTitles = new Set([String(target.title || "").trim()]);
  const picked = [];
  for (const entry of ranked) {
    const it = entry.item;
    if (!it || it.id === target.id) continue;
    const ttl = String(it.title || "").trim();
    if (!ttl || seenTitles.has(ttl)) continue;
    if (entry.score < 5) continue;
    seenTitles.add(ttl);
    picked.push(it);
    if (picked.length >= limit * 2) break;
  }
  picked.sort((a, b) => dateMs(b) - dateMs(a));
  return picked.slice(0, limit);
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
  computeSignal,
  rankSignal,
  filterView,
  computePulse,
  buildTimeline,
  inferStockImpact,
  decorateStocks,
  CN_WIRE_SOURCES,
};
