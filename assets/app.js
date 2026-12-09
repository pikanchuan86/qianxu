(function (global) {
  "use strict";
  var cats = [
    "人工智能",
    "AI 基础设施",
    "半导体与先进制造",
    "机器人",
    "商业航天",
    "生物医药",
    "量子科技",
    "未来能源",
    "新材料",
    "脑机接口",
    "网络安全",
    "消费电子",
    "地缘科技",
  ];

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function safeUrl(s) {
    if (!String(s || "").trim() || s === "#") return "";
    try {
      var base = typeof location !== "undefined" ? location.href : "https://example.com/";
      var u = new URL(s, base);
      return /^https?:$/.test(u.protocol) ? u.href : "";
    } catch (e) {
      return "";
    }
  }

  function icon(name) {
    return (
      '<span class="ui-icon" aria-hidden="true" style="--icon:url(/assets/icons/' +
      name +
      '.svg)"></span>'
    );
  }

  function dateLabel(ts) {
    if (!ts) return "";
    var d = new Date(ts);
    return isNaN(+d)
      ? ""
      : d.toLocaleString("zh-CN", {
          timeZone: "Asia/Shanghai",
          month: "2-digit",
          day: "2-digit",
          hour: "2-digit",
          minute: "2-digit",
        });
  }

  function clockLabel(ts) {
    if (!ts) return "--:--";
    var d = new Date(ts);
    if (isNaN(+d)) return "--:--";
    return d.toLocaleString("zh-CN", {
      timeZone: "Asia/Shanghai",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  }

  function updateHealth(s, now) {
    var checked = Date.parse(s.checkedAt);
    if (!Number.isFinite(checked) || (now == null ? Date.now() : now) - checked >= 25 * 60000)
      return { state: "stalled", label: "更新停滞" };
    if (s.state === "error" || s.error) return { state: "error", label: "更新异常" };
    if (
      s.stale ||
      s.state === "partial" ||
      s.pendingRetries > 0 ||
      s.exhaustedRetries > 0 ||
      (s.sources || []).some(function (source) {
        return !source.ok;
      })
    )
      return { state: "partial", label: "部分异常" };
    return { state: "ok", label: "检查正常" };
  }

  function relTime(ts) {
    if (!ts) return "";
    var mins = Math.max(0, Math.floor((Date.now() - Date.parse(ts)) / 60000));
    if (!Number.isFinite(mins)) return "";
    return mins < 1
      ? "刚刚"
      : mins < 60
        ? mins + "分钟前"
        : mins < 1440
          ? Math.floor(mins / 60) + "小时前"
          : dateLabel(ts);
  }

  function readMinutes(body, summary) {
    var chars = String(body || summary || "").replace(/\s+/g, "").length;
    var mins = Math.max(1, Math.round(chars / 380));
    return "约 " + mins + " 分钟";
  }

  function signalBadgeHTML(n) {
    if (!n) return "";
    var imp = Number(n.importance);
    var tier = n.signalTier || (imp >= 5 ? "S" : imp >= 4 ? "A" : "");
    if (tier === "S" || imp >= 5) {
      return '<span class="sig-badge sig-s" title="高信号重磅情报">S 级重磅</span>';
    }
    if (tier === "A" || imp === 4) {
      return '<span class="sig-badge sig-a" title="高价值科技进展">精选</span>';
    }
    return "";
  }

  function initTheme() {
    try {
      var s = localStorage.getItem("theme");
      document.documentElement.dataset.theme =
        s || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
      var fs = localStorage.getItem("aid-font-scale") || "md";
      document.documentElement.dataset.fontScale = fs;
    } catch (e) {}
  }

  function toggleTheme() {
    var s = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = s;
    try {
      localStorage.setItem("theme", s);
    } catch (e) {}
  }

  function getFontScale() {
    try {
      return localStorage.getItem("aid-font-scale") || "md";
    } catch (e) {
      return "md";
    }
  }

  function setFontScale(scale) {
    var next = ["sm", "md", "lg"].indexOf(scale) >= 0 ? scale : "md";
    try {
      document.documentElement.dataset.fontScale = next;
      localStorage.setItem("aid-font-scale", next);
    } catch (e) {}
    return next;
  }

  async function request(params, signal) {
    var controller = new AbortController();
    var timer = setTimeout(function () {
      controller.abort();
    }, 22000);
    if (signal)
      signal.addEventListener(
        "abort",
        function () {
          controller.abort();
        },
        { once: true },
      );
    try {
      var r = await fetch("/api/news?" + new URLSearchParams(params || {}), {
        signal: controller.signal,
      });
      var d = await r.json();
      if (!r.ok) throw new Error(d.error || "资讯加载失败");
      return d;
    } finally {
      clearTimeout(timer);
    }
  }

  var articles = new Map();
  var articlePending = new Map();
  async function getArticle(id) {
    var key = String(id);
    if (articles.has(key)) return articles.get(key);
    if (articlePending.has(key)) return articlePending.get(key);
    var p = request({ id: key })
      .then(function (d) {
        if (d && d.item) articles.set(key, d.item);
        return d && d.item;
      })
      .finally(function () {
        articlePending.delete(key);
      });
    articlePending.set(key, p);
    return p;
  }

  var timelines = new Map();
  async function getTimeline(id) {
    var key = String(id);
    if (timelines.has(key)) return timelines.get(key);
    var d = await request({ timeline: "1", id: key, limit: 8 });
    var list = (d && d.timeline) || [];
    timelines.set(key, list);
    if (d && d.item && !articles.has(key)) articles.set(key, d.item);
    return list;
  }

  var quoteCache = new Map();
  var QUOTE_TTL = 45000;
  async function fetchQuotes(tickers) {
    var clean = Array.from(
      new Set(
        (tickers || [])
          .map(function (t) {
            return String(t || "").trim().toUpperCase();
          })
          .filter(Boolean),
      ),
    );
    var out = {};
    var missing = [];
    var now = Date.now();
    clean.forEach(function (sym) {
      var hit = quoteCache.get(sym);
      if (hit && now - hit.at < QUOTE_TTL) out[sym] = hit.val;
      else missing.push(sym);
    });
    if (!missing.length) return out;
    try {
      var ctrl = new AbortController();
      var tm = setTimeout(function () {
        ctrl.abort();
      }, 6000);
      var res = await fetch("/api/quote?symbol=" + encodeURIComponent(missing.join(",")), {
        signal: ctrl.signal,
      }).finally(function () {
        clearTimeout(tm);
      });
      if (!res.ok) return out;
      var data = await res.json();
      (data.quotes || []).forEach(function (q) {
        if (q && q.symbol) {
          var sym = String(q.symbol).toUpperCase();
          quoteCache.set(sym, { at: Date.now(), val: q });
          out[sym] = q;
        }
      });
    } catch (e) {}
    return out;
  }

  function coverHTML(n, opts) {
    var img = safeUrl(n.image);
    if (!img) return "";
    try {
      if (new URL(img).hostname === "img.ithome.com")
        img = "/api/image?id=" + encodeURIComponent(n.id);
    } catch (e) {}
    return (
      '<div class="cover"><img class="photo" ' +
      (opts && opts.eager ? 'fetchpriority="high"' : 'loading="lazy"') +
      ' decoding="async" src="' +
      esc(img) +
      '" alt="" onerror="this.parentElement.remove()"></div>'
    );
  }

  function strongStocks(n) {
    return (n.stocks || []).filter(function (s) {
      return s && s.name && s.confidence !== "low";
    });
  }

  function highlightNumbers(text) {
    var safe = esc(text);
    return safe.replace(
      /(?:US\$|\$|€|£|¥|HK\$)?\d+(?:[.,]\d+)?(?:\s*(?:%|个百分点|万亿|千亿|百亿|十亿|亿|百万|万|千|倍|nm|μm|GWh|MWh|kWh|MW|GW|kW|GB|TB|PB|MB|GHz|MHz|ms|秒|分钟|小时|天|年|美元|欧元|港元|人民币|元|万台|万辆|万人|家|座|台|颗|公里|伏|°C|℃|马力|牛·米|B|M|K))+/gi,
      function (m) {
        return '<mark class="num-hi">' + m + "</mark>";
      },
    );
  }

  function hydrateInlineQuotes(rootEl) {
    if (!rootEl) return;
    var slots = rootEl.querySelectorAll("[data-inline-q]");
    if (!slots.length) return;
    var tickers = [];
    slots.forEach(function (el) {
      var tk = String(el.dataset.inlineQ || "").trim().toUpperCase();
      if (tk && tickers.indexOf(tk) < 0) tickers.push(tk);
    });
    if (!tickers.length) return;
    fetchQuotes(tickers.slice(0, 30)).then(function (quotes) {
      slots.forEach(function (el) {
        var tk = String(el.dataset.inlineQ || "").trim().toUpperCase();
        var q = quotes[tk];
        if (!q || typeof q.changePercent !== "number") return;
        var up = q.changePercent >= 0;
        el.className = "st-chg " + (up ? "up" : "down");
        el.textContent = (up ? "+" : "") + q.changePercent.toFixed(2) + "%";
      });
    });
  }

  function stockImpactMeta(s) {
    var imp = String((s && s.impact) || "").toLowerCase();
    if (imp === "bullish") return { cls: "bullish", label: "利好" };
    if (imp === "bearish") return { cls: "bearish", label: "利空" };
    return { cls: "neutral", label: "相关" };
  }

  function stockTag(s) {
    if (!s || !s.name) return "";
    var meta = stockImpactMeta(s);
    var badge =
      '<span class="imp-tag ' +
      meta.cls +
      '">' +
      meta.label +
      "</span>";
    var inner =
      badge +
      '<span class="st-nm">' +
      esc(s.name) +
      "</span>" +
      (s.ticker
        ? ' <span class="tk">' +
          esc(s.ticker) +
          '</span><span class="st-chg" data-inline-q="' +
          esc(s.ticker) +
          '"></span>'
        : "");
    if (!s.ticker) {
      return (
        '<span class="stock-pill ' +
        meta.cls +
        '" title="' +
        esc(s.reason || s.name) +
        '">' +
        inner +
        "</span>"
      );
    }
    return (
      '<a class="stock-pill ' +
      meta.cls +
      '" href="stock.html?symbol=' +
      encodeURIComponent(s.ticker) +
      '" data-ticker="' +
      esc(s.ticker) +
      '" title="' +
      esc((meta.label !== "相关" ? "[" + meta.label + "] " : "") + (s.reason || s.name)) +
      '">' +
      inner +
      "</a>"
    );
  }

  function storage(key, value) {
    try {
      if (arguments.length > 1) localStorage.setItem(key, JSON.stringify(value));
      else return JSON.parse(localStorage.getItem(key) || "null");
    } catch (e) {}
    return null;
  }

  function bookmarks() {
    return storage("aid-bookmarks") || [];
  }

  function toggleBookmark(n) {
    if (!n || !n.id) return false;
    var list = bookmarks();
    var exists = list.some(function (x) {
      return x.id === n.id;
    });
    list = list.filter(function (x) {
      return x.id !== n.id;
    });
    if (!exists)
      list.unshift({
        id: n.id,
        title: n.title,
        summary: n.summary,
        category: n.category,
        source: n.source,
        ts: n.ts,
        stocks: n.stocks || [],
        importance: n.importance,
        whyItMatters: n.whyItMatters,
        takeaways: n.takeaways,
      });
    storage("aid-bookmarks", list.slice(0, 300));
    return !exists;
  }

  function isBookmarked(id) {
    return bookmarks().some(function (n) {
      return n.id === id;
    });
  }

  function readSet() {
    return new Set(storage("aid-read") || []);
  }

  function markRead(id) {
    if (!id) return;
    var list = storage("aid-read") || [];
    if (list.indexOf(id) < 0) list.push(id);
    storage("aid-read", list.slice(-2000));
  }

  function markAllRead(ids) {
    var list = storage("aid-read") || [];
    var set = new Set(list);
    (ids || []).forEach(function (id) {
      if (id && !set.has(id)) {
        set.add(id);
        list.push(id);
      }
    });
    storage("aid-read", list.slice(-2000));
  }

  function isRead(id) {
    return (storage("aid-read") || []).indexOf(id) >= 0;
  }

  function deepDivePrompts(news) {
    var subject = (strongStocks(news)[0] && strongStocks(news)[0].name) || news.category || "这项技术";
    return [
      {
        label: "拆解核心技术突破",
        q: "请用清晰简洁的要点，拆解这篇报道里最核心的技术/事实突破是什么，和此前方案相比有哪些实质变化？",
      },
      {
        label: "产业链与受益标的",
        q: "基于这篇报道，梳理对" + subject + "及上下游产业链的实质影响，涉及哪些关键公司或赛道机会？",
      },
      {
        label: "竞品对比与风险",
        q: "把这篇进展放到全球同行竞争格局里看，目前处于什么位置？落地还面临哪些关键不确定性或风险？",
      },
    ];
  }

  function renderIntelligenceBody(container, news, bodyText, opts) {
    opts = opts || {};
    var rawBody =
      (bodyText && String(bodyText).trim()) || (news.body && String(news.body).trim()) || "";
    if (rawBody) rawBody = rawBody.replace(/\\r\\n|\\n/g, "\n");
    var fallbackBody = news.summary || "这条资讯的正文暂未整理完成，可先查看原文报道。";
    var paras = rawBody ? rawBody.split(/\n+/).filter(function (p) { return p.trim(); }) : [fallbackBody];

    var html = "";
    html += '<div class="intel-header">';
    html += '<div class="article-meta">';
    html += '<span class="chip">' + esc(news.category) + "</span>";
    html += signalBadgeHTML(news);
    if (news.source) html += '<span class="meta-source">' + esc(news.source) + "</span>";
    var timeText = relTime(news.ts) || news.time;
    if (timeText) {
      html +=
        '<span class="dot"></span><time datetime="' +
        esc(news.ts || "") +
        '" title="' +
        esc(dateLabel(news.ts)) +
        '">' +
        esc(timeText) +
        "</time>";
    }
    html += '<span class="dot"></span><span class="read-time">' + esc(readMinutes(rawBody, news.summary)) + "</span>";
    html += "</div>";
    html += "<h1>" + esc(news.title) + "</h1>";
    html += "</div>";

    // 3-Second Intelligence Card
    var takeaways = Array.isArray(news.takeaways) ? news.takeaways.filter(Boolean) : [];
    var why = news.whyItMatters ? String(news.whyItMatters).trim() : "";
    if (why || takeaways.length || news.summary) {
      html += '<section class="intel-brief" aria-label="3秒情报提要">';
      html += '<div class="intel-brief-head"><span class="intel-kicker">3 秒读懂</span>';
      html += '<div class="font-switch" role="group" aria-label="字号调节">';
      var curScale = getFontScale();
      [["sm", "小"], ["md", "中"], ["lg", "大"]].forEach(function (pair) {
        html +=
          '<button type="button" class="font-btn' +
          (curScale === pair[0] ? " active" : "") +
          '" data-scale="' +
          pair[0] +
          '">' +
          pair[1] +
          "</button>";
      });
      html += "</div></div>";
      if (why) {
        html += '<div class="intel-why"><strong>核心影响</strong><span>' + esc(why) + "</span></div>";
      }
      if (takeaways.length) {
        html += '<ul class="intel-points">';
        takeaways.forEach(function (pt) {
          html += "<li>" + highlightNumbers(pt) + "</li>";
        });
        html += "</ul>";
      } else if (news.summary) {
        html += '<p class="intel-summary">' + highlightNumbers(news.summary) + "</p>";
      }
      html += "</section>";
    }

    html += coverHTML(news, { eager: true });

    html += '<div class="article-body">';
    if (opts.loadingBody && !rawBody) {
      html +=
        '<div class="skeleton-lines"><div class="skel-line"></div><div class="skel-line"></div><div class="skel-line short"></div></div>';
    } else {
      paras.forEach(function (p) {
        html += "<p>" + esc(p.trim()) + "</p>";
      });
    }
    html += "</div>";

    // Inline Live Stock Quotes Box
    var stocks = strongStocks(news);
    var weak = (news.stocks || []).filter(function (s) {
      return s && s.name && s.confidence === "low";
    });
    if (stocks.length) {
      html += '<section class="stockbox"><div class="stockbox-head"><h3>关联标的 · 利好利空与实时行情</h3><span class="stockbox-note">AI 推断 · 非投资建议</span></div>';
      stocks.forEach(function (s) {
        var meta = stockImpactMeta(s);
        var href = s.ticker ? "stock.html?symbol=" + encodeURIComponent(s.ticker) : "stock.html";
        html +=
          '<a class="row stock-live-row" href="' +
          href +
          '" data-ticker="' +
          esc(s.ticker || "") +
          '"><div class="stock-live-main"><div class="stock-live-top"><span class="imp-pill ' +
          meta.cls +
          '">' +
          (meta.cls === "neutral" ? "中性" : meta.label) +
          '</span><span class="nm">' +
          esc(s.name) +
          "</span>" +
          (s.ticker ? ' <span class="stock-pill rel">' + esc(s.ticker) + "</span>" : "") +
          "</div>" +
          (s.reason ? '<div class="stock-reason">' + esc(s.reason) + "</div>" : "") +
          '</div><div class="stock-live-quote" data-quote-slot="' +
          esc(s.ticker || "") +
          '">' +
          (s.ticker ? '<span class="q-loading">行情…</span>' : "") +
          "</div></a>";
      });
      html += "</section>";
    }
    if (weak.length) {
      html +=
        '<details class="weak-stocks"><summary>弱关联标的 ' +
        weak.length +
        ' 个</summary><div class="stockbox" style="margin-top:8px">';
      weak.forEach(function (s) {
        var href = s.ticker ? "stock.html?symbol=" + encodeURIComponent(s.ticker) : "stock.html";
        html +=
          '<a class="row" href="' +
          href +
          '"><div><span class="nm">' +
          esc(s.name) +
          "</span>" +
          (s.ticker ? ' <span class="stock-pill rel">' + esc(s.ticker) + "</span>" : "") +
          (s.reason ? '<div class="stock-reason">' + esc(s.reason) + "</div>" : "") +
          "</div></a>";
      });
      html += "</div></details>";
    }

    // 1-Click AI Deep-Dive Chips
    var prompts = deepDivePrompts(news);
    html += '<section class="deepdive-box">';
    html += '<div class="deepdive-head"><span>AI 深度追问</span><small>一键结合 34,000+ 历史归档与联网检索回答</small></div>';
    html += '<div class="deepdive-chips">';
    prompts.forEach(function (p, i) {
      html +=
        '<button type="button" class="deepdive-chip" data-prompt-idx="' +
        i +
        '">' +
        icon("message-circle") +
        "<span>" +
        esc(p.label) +
        "</span></button>";
    });
    html += "</div></section>";

    // Action Bar
    var sourceUrl = safeUrl(news.url);
    html += '<div class="article-actions">';
    if (sourceUrl) {
      html +=
        '<a class="action-pill primary" href="' +
        esc(sourceUrl) +
        '" target="_blank" rel="noopener noreferrer">查看原文 ↗</a>';
    }
    html +=
      '<button type="button" class="action-pill" data-action="save">' +
      icon("bookmark") +
      "<span>" +
      (isBookmarked(news.id) ? "已收藏" : "收藏") +
      "</span></button>";
    html +=
      '<button type="button" class="action-pill" data-action="share">' +
      icon("share-2") +
      "<span>分享</span></button>";
    if (opts.inDrawer) {
      html +=
        '<a class="action-pill" href="detail.html?id=' +
        encodeURIComponent(news.id) +
        '">独立页</a>';
    }
    html += "</div>";

    // Historical Evolution Timeline
    html +=
      '<section class="timeline-section" data-timeline-box hidden><div class="timeline-head"><h2>事件演进时间轴</h2><span>检索全库历史脉络</span></div><div class="timeline-list" data-timeline-list></div></section>';

    container.innerHTML = html;

    var cov = container.querySelector(".cover");
    if (cov) {
      cov.style.aspectRatio = "16 / 9";
      cov.style.marginBottom = "18px";
    }

    // Bind font switcher
    container.querySelectorAll(".font-btn").forEach(function (btn) {
      btn.onclick = function () {
        var next = setFontScale(btn.dataset.scale);
        container.querySelectorAll(".font-btn").forEach(function (b) {
          b.classList.toggle("active", b.dataset.scale === next);
        });
      };
    });

    // Bind AI deep-dive chips
    container.querySelectorAll(".deepdive-chip").forEach(function (btn) {
      btn.onclick = function () {
        var p = prompts[Number(btn.dataset.promptIdx)];
        if (p) openChat({ focus: news, prompt: p.q });
      };
    });

    // Bind save & share
    var saveBtn = container.querySelector('[data-action="save"]');
    if (saveBtn) {
      saveBtn.onclick = function () {
        var active = toggleBookmark(news);
        saveBtn.classList.toggle("selected", active);
        saveBtn.querySelector("span").textContent = active ? "已收藏" : "收藏";
        if (opts.onBookmarkChange) opts.onBookmarkChange(news.id, active);
      };
      saveBtn.classList.toggle("selected", isBookmarked(news.id));
    }

    var shareBtn = container.querySelector('[data-action="share"]');
    if (shareBtn) {
      shareBtn.onclick = async function () {
        var shareUrl = new URL("detail.html?id=" + encodeURIComponent(news.id), location.href).href;
        try {
          if (navigator.share) {
            await navigator.share({ title: news.title, url: shareUrl });
          } else {
            await navigator.clipboard.writeText(shareUrl);
            shareBtn.querySelector("span").textContent = "已复制";
            setTimeout(function () {
              if (shareBtn.querySelector("span")) shareBtn.querySelector("span").textContent = "分享";
            }, 1800);
          }
        } catch (e) {}
      };
    }

    // Hydrate live inline stock quotes
    var tickers = stocks.map(function (s) { return s.ticker; }).filter(Boolean);
    if (tickers.length) {
      fetchQuotes(tickers).then(function (quotes) {
        container.querySelectorAll("[data-quote-slot]").forEach(function (slot) {
          var sym = String(slot.dataset.quoteSlot || "").toUpperCase();
          var q = quotes[sym];
          if (!q) {
            slot.innerHTML = '<span class="q-na">查看行情 →</span>';
            return;
          }
          var up = q.changePercent >= 0;
          var sign = up ? "+" : "";
          slot.innerHTML =
            '<span class="q-p">' +
            esc(q.currency || "") +
            Number(q.price).toFixed(2) +
            '</span><span class="q-c ' +
            (up ? "up" : "down") +
            '">' +
            sign +
            Number(q.changePercent).toFixed(2) +
            "%</span>";
        });
      });
    }

    // Hydrate vertical historical evolution timeline
    var tlBox = container.querySelector("[data-timeline-box]");
    var tlList = container.querySelector("[data-timeline-list]");
    if (tlBox && tlList && news.id) {
      getTimeline(news.id)
        .then(function (rows) {
          if (!rows || !rows.length) {
            tlBox.hidden = true;
            return;
          }
          tlList.innerHTML = rows
            .map(function (r) {
              return (
                '<a class="tl-item" href="detail.html?id=' +
                encodeURIComponent(r.id) +
                '" data-tl-id="' +
                esc(r.id) +
                '"><span class="tl-dot" aria-hidden="true"></span><div class="tl-body"><div class="tl-meta"><time>' +
                esc(dateLabel(r.ts) || "早期归档") +
                "</time><span>" +
                esc(r.source || "") +
                '</span></div><strong class="tl-title">' +
                esc(r.title) +
                "</strong></div></a>"
              );
            })
            .join("");
          tlBox.hidden = false;
          if (opts.onOpenArticle) {
            tlList.querySelectorAll("[data-tl-id]").forEach(function (a) {
              a.onclick = function (e) {
                if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
                e.preventDefault();
                var target = rows.find(function (x) { return x.id === a.dataset.tlId; });
                if (target) opts.onOpenArticle(target);
              };
            });
          }
        })
        .catch(function () {
          tlBox.hidden = true;
        });
    }
  }

  // === Zero-Latency Quick Reader Drawer ===
  var readerState = { list: [], index: -1, current: null, onStateChange: null, ticket: 0 };

  function ensureReaderUI() {
    if (document.getElementById("readerDrawer")) return;
    var mask = document.createElement("div");
    mask.id = "readerMask";
    mask.className = "reader-mask";
    var drawer = document.createElement("aside");
    drawer.id = "readerDrawer";
    drawer.className = "reader-drawer";
    drawer.setAttribute("role", "dialog");
    drawer.setAttribute("aria-modal", "true");
    drawer.setAttribute("aria-label", "快速阅读");
    drawer.hidden = true;
    drawer.innerHTML =
      '<div class="reader-progress" id="readerProgress"></div>' +
      '<div class="reader-head">' +
      '<div class="reader-nav-group">' +
      '<button type="button" class="icon-btn" id="readerPrev" title="上一篇 (K)" aria-label="上一篇">' + icon("arrow-left") + "</button>" +
      '<span class="reader-counter" id="readerCounter"></span>' +
      '<button type="button" class="icon-btn reader-next-ico" id="readerNext" title="下一篇 (J)" aria-label="下一篇">' + icon("arrow-left") + "</button>" +
      "</div>" +
      '<div class="reader-head-right">' +
      '<button type="button" class="reader-ask-btn" id="readerAsk">' + icon("message-circle") + "<span>问 AI</span></button>" +
      '<button type="button" class="icon-btn" id="readerClose" title="关闭 (Esc)" aria-label="关闭">' + icon("x") + "</button>" +
      "</div></div>" +
      '<div class="reader-scroll" id="readerScroll"><article class="article reader-article" id="readerBody"></article></div>' +
      '<div class="reader-foot">' +
      '<button type="button" class="reader-foot-btn" id="readerFootPrev">← 上一篇</button>' +
      '<span class="reader-kbd-hint">J / K 切换 · A 问 AI · Esc 关闭</span>' +
      '<button type="button" class="reader-foot-btn primary" id="readerFootNext">下一篇 →</button>' +
      "</div>";
    document.body.append(mask, drawer);

    mask.onclick = closeReader;
    document.getElementById("readerClose").onclick = closeReader;
    document.getElementById("readerPrev").onclick = function () { stepReader(-1); };
    document.getElementById("readerNext").onclick = function () { stepReader(1); };
    document.getElementById("readerFootPrev").onclick = function () { stepReader(-1); };
    document.getElementById("readerFootNext").onclick = function () { stepReader(1); };
    document.getElementById("readerAsk").onclick = function () {
      if (readerState.current) openChat({ focus: readerState.current });
    };
    var scroller = document.getElementById("readerScroll");
    var bar = document.getElementById("readerProgress");
    scroller.addEventListener("scroll", function () {
      var max = scroller.scrollHeight - scroller.clientHeight;
      var pct = max > 0 ? Math.min(100, Math.max(0, (scroller.scrollTop / max) * 100)) : 0;
      bar.style.width = pct + "%";
    });
  }

  function updateReaderNav() {
    var hasList = readerState.list.length > 0 && readerState.index >= 0;
    var hasPrev = hasList && readerState.index > 0;
    var hasNext = hasList && readerState.index < readerState.list.length - 1;
    ["readerPrev", "readerFootPrev"].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.disabled = !hasPrev;
    });
    ["readerNext", "readerFootNext"].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.disabled = !hasNext;
    });
    var counter = document.getElementById("readerCounter");
    if (counter) {
      counter.textContent = hasList ? readerState.index + 1 + " / " + readerState.list.length : "";
    }
  }

  function prefetchNeighbors() {
    if (readerState.index < 0) return;
    [readerState.index + 1, readerState.index - 1].forEach(function (idx) {
      var target = readerState.list[idx];
      if (target && target.id) {
        getArticle(target.id).catch(function () {});
      }
    });
  }

  function stepReader(delta) {
    if (readerState.index < 0) return;
    var nextIdx = readerState.index + delta;
    if (nextIdx < 0 || nextIdx >= readerState.list.length) return;
    openReader(readerState.list[nextIdx], {
      list: readerState.list,
      index: nextIdx,
      onStateChange: readerState.onStateChange,
    });
  }

  function openReader(stub, ctx) {
    if (!stub || !stub.id) return;
    ensureReaderUI();
    ctx = ctx || {};
    var ticket = ++readerState.ticket;
    if (Array.isArray(ctx.list)) {
      readerState.list = ctx.list;
      readerState.index =
        typeof ctx.index === "number"
          ? ctx.index
          : ctx.list.findIndex(function (x) { return x.id === stub.id; });
    }
    if (ctx.onStateChange) readerState.onStateChange = ctx.onStateChange;
    readerState.current = stub;
    markRead(stub.id);
    if (readerState.onStateChange) readerState.onStateChange("read", stub.id);

    var drawer = document.getElementById("readerDrawer");
    var mask = document.getElementById("readerMask");
    var bodyEl = document.getElementById("readerBody");
    var scroller = document.getElementById("readerScroll");
    document.getElementById("readerProgress").style.width = "0%";
    scroller.scrollTop = 0;

    drawer.hidden = false;
    document.body.classList.add("reader-open");
    mask.classList.add("open");
    requestAnimationFrame(function () {
      drawer.classList.add("open");
    });

    updateReaderNav();
    var cached = articles.get(String(stub.id));
    var initial = cached ? Object.assign({}, stub, cached) : stub;
    renderIntelligenceBody(bodyEl, initial, initial.body || "", {
      inDrawer: true,
      loadingBody: !initial.body,
      onBookmarkChange: function (id, active) {
        if (readerState.onStateChange) readerState.onStateChange("bookmark", id, active);
      },
      onOpenArticle: function (target) {
        openReader(target, { list: readerState.list, index: -1, onStateChange: readerState.onStateChange });
      },
    });

    if (!initial.body) {
      getArticle(stub.id)
        .then(function (full) {
          if (ticket !== readerState.ticket || !full) return;
          var merged = Object.assign({}, stub, full);
          readerState.current = merged;
          renderIntelligenceBody(bodyEl, merged, merged.body || "", {
            inDrawer: true,
            onBookmarkChange: function (id, active) {
              if (readerState.onStateChange) readerState.onStateChange("bookmark", id, active);
            },
            onOpenArticle: function (target) {
              openReader(target, { list: readerState.list, index: -1, onStateChange: readerState.onStateChange });
            },
          });
        })
        .catch(function () {});
    }
    prefetchNeighbors();
  }

  function closeReader() {
    var drawer = document.getElementById("readerDrawer");
    if (!drawer || drawer.hidden) return;
    drawer.classList.remove("open");
    drawer.hidden = true;
    var mask = document.getElementById("readerMask");
    if (mask) mask.classList.remove("open");
    document.body.classList.remove("reader-open");
  }

  function isReaderOpen() {
    var drawer = document.getElementById("readerDrawer");
    return Boolean(drawer && !drawer.hidden);
  }

  // === Global Command Palette (⌘K / /) ===
  var cmdState = { timer: null, serial: 0, symbols: [], hotTags: [], hotStocks: [], onSelectArticle: null, onApplyQuery: null };

  function ensureCmdUI() {
    if (document.getElementById("cmdDialog")) return;
    var mask = document.createElement("div");
    mask.id = "cmdMask";
    mask.className = "cmd-mask";
    var box = document.createElement("section");
    box.id = "cmdDialog";
    box.className = "cmd-dialog";
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-modal", "true");
    box.setAttribute("aria-label", "全局瞬搜");
    box.hidden = true;
    box.innerHTML =
      '<div class="cmd-input-row">' +
      icon("search") +
      '<input type="search" id="cmdInput" placeholder="搜索 34,000+ 历史情报、公司名或股票代码（如 NVDA / C++ / 量子）" autocomplete="off" />' +
      '<button type="button" class="icon-btn" id="cmdClose" aria-label="关闭">' + icon("x") + "</button>" +
      "</div>" +
      '<div class="cmd-body" id="cmdBody"></div>' +
      '<div class="cmd-foot"><span>Enter 搜索全库</span><span>Esc 关闭</span></div>';
    document.body.append(mask, box);

    mask.onclick = closeCommandPalette;
    document.getElementById("cmdClose").onclick = closeCommandPalette;
    var input = document.getElementById("cmdInput");
    input.oninput = function () {
      clearTimeout(cmdState.timer);
      var q = input.value.trim();
      if (!q) {
        renderCmdIdle();
        return;
      }
      cmdState.timer = setTimeout(function () {
        runCmdSearch(q);
      }, 180);
    };
    input.onkeydown = function (e) {
      if (e.key === "Escape") {
        closeCommandPalette();
      } else if (e.key === "Enter") {
        var q = input.value.trim();
        if (q && cmdState.onApplyQuery) {
          closeCommandPalette();
          cmdState.onApplyQuery(q);
        }
      }
    };
  }

  function renderCmdIdle() {
    var body = document.getElementById("cmdBody");
    if (!body) return;
    var html = "";
    if (cmdState.hotStocks.length) {
      html += '<div class="cmd-group"><div class="cmd-group-title">今日热议标的 · 点击直达行情</div><div class="cmd-pills">';
      cmdState.hotStocks.slice(0, 8).forEach(function (s) {
        html +=
          '<a class="cmd-stock-pill" href="stock.html?symbol=' +
          encodeURIComponent(s.ticker) +
          '"><strong>' +
          esc(s.name) +
          "</strong><span>" +
          esc(s.ticker) +
          " · " +
          s.count +
          "</span></a>";
      });
      html += "</div></div>";
    }
    if (cmdState.hotTags.length) {
      html += '<div class="cmd-group"><div class="cmd-group-title">高频热词 · 一键检索</div><div class="cmd-pills">';
      cmdState.hotTags.slice(0, 10).forEach(function (t) {
        html +=
          '<button type="button" class="cmd-tag-pill" data-cmd-q="' +
          esc(t.tag) +
          '">' +
          esc(t.tag) +
          "</button>";
      });
      html += "</div></div>";
    }
    if (!html) {
      html = '<div class="cmd-empty">输入关键词搜索全库历史资讯或上市公司代码</div>';
    }
    body.innerHTML = html;
    body.querySelectorAll("[data-cmd-q]").forEach(function (btn) {
      btn.onclick = function () {
        var q = btn.dataset.cmdQ;
        document.getElementById("cmdInput").value = q;
        runCmdSearch(q);
      };
    });
  }

  async function runCmdSearch(q) {
    var ticket = ++cmdState.serial;
    var body = document.getElementById("cmdBody");
    body.innerHTML = '<div class="cmd-empty">正在检索全库…</div>';
    var upper = q.toUpperCase();
    var matchedStocks = cmdState.hotStocks
      .filter(function (s) {
        return s.ticker.toUpperCase().includes(upper) || String(s.name || "").toLowerCase().includes(q.toLowerCase());
      })
      .slice(0, 4);
    if (!matchedStocks.length && cmdState.symbols.length) {
      matchedStocks = cmdState.symbols
        .filter(function (sym) { return sym.toUpperCase().includes(upper); })
        .slice(0, 4)
        .map(function (sym) { return { ticker: sym, name: sym }; });
    }
    try {
      var res = await request({ q: q, limit: 8 });
      if (ticket !== cmdState.serial) return;
      var html = "";
      if (matchedStocks.length) {
        html += '<div class="cmd-group"><div class="cmd-group-title">直达标的</div><div class="cmd-pills">';
        matchedStocks.forEach(function (s) {
          html +=
            '<a class="cmd-stock-pill" href="stock.html?symbol=' +
            encodeURIComponent(s.ticker) +
            '"><strong>' +
            esc(s.name) +
            "</strong><span>" +
            esc(s.ticker) +
            " →</span></a>";
        });
        html += "</div></div>";
      }
      var list = res.items || [];
      html +=
        '<div class="cmd-group"><div class="cmd-group-title">匹配情报（共 ' +
        (res.total || 0) +
        ' 条）' +
        (res.total > list.length
          ? '<button type="button" class="cmd-all-btn" id="cmdViewAll">在首页查看全部 →</button>'
          : "") +
        "</div>";
      if (!list.length) {
        html += '<div class="cmd-empty">未找到包含“' + esc(q) + '”的归档报道</div>';
      } else {
        list.forEach(function (it, idx) {
          html +=
            '<a class="cmd-row" href="detail.html?id=' +
            encodeURIComponent(it.id) +
            '" data-cmd-idx="' +
            idx +
            '"><div class="cmd-row-title">' +
            esc(it.title) +
            '</div><div class="cmd-row-meta"><span>' +
            esc(it.category || "") +
            "</span><span>" +
            esc(it.source || "") +
            "</span><time>" +
            esc(dateLabel(it.ts)) +
            "</time></div></a>";
        });
      }
      html += "</div>";
      body.innerHTML = html;
      var viewAll = document.getElementById("cmdViewAll");
      if (viewAll) {
        viewAll.onclick = function () {
          closeCommandPalette();
          if (cmdState.onApplyQuery) cmdState.onApplyQuery(q);
        };
      }
      body.querySelectorAll("[data-cmd-idx]").forEach(function (a) {
        a.onclick = function (e) {
          if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
          var target = list[Number(a.dataset.cmdIdx)];
          if (target && cmdState.onSelectArticle) {
            e.preventDefault();
            closeCommandPalette();
            cmdState.onSelectArticle(target, list);
          }
        };
      });
    } catch (e) {
      if (ticket === cmdState.serial) {
        body.innerHTML = '<div class="cmd-empty">' + esc(e.message || "检索失败") + "</div>";
      }
    }
  }

  function openCommandPalette(opts) {
    ensureCmdUI();
    opts = opts || {};
    if (opts.hotStocks) cmdState.hotStocks = opts.hotStocks;
    if (opts.hotTags) cmdState.hotTags = opts.hotTags;
    if (opts.onSelectArticle) cmdState.onSelectArticle = opts.onSelectArticle;
    if (opts.onApplyQuery) cmdState.onApplyQuery = opts.onApplyQuery;
    if (!cmdState.symbols.length) {
      request({ symbols: "1" })
        .then(function (d) {
          cmdState.symbols = (d && d.symbols) || [];
        })
        .catch(function () {});
    }
    var dialog = document.getElementById("cmdDialog");
    var mask = document.getElementById("cmdMask");
    dialog.hidden = false;
    mask.classList.add("open");
    document.body.classList.add("cmd-open");
    var input = document.getElementById("cmdInput");
    input.value = opts.initialQuery || "";
    if (input.value.trim()) runCmdSearch(input.value.trim());
    else renderCmdIdle();
    requestAnimationFrame(function () {
      dialog.classList.add("open");
      input.focus();
    });
  }

  function closeCommandPalette() {
    var dialog = document.getElementById("cmdDialog");
    if (!dialog || dialog.hidden) return;
    dialog.classList.remove("open");
    dialog.hidden = true;
    var mask = document.getElementById("cmdMask");
    if (mask) mask.classList.remove("open");
    document.body.classList.remove("cmd-open");
  }

  function isCmdOpen() {
    var dialog = document.getElementById("cmdDialog");
    return Boolean(dialog && !dialog.hidden);
  }

  // === Streaming AI Chat Drawer ===
  var busy = false,
    seed = null,
    history = [],
    controller = null,
    lastQuestion = "",
    lastFocus = null;

  function markdown(el, text) {
    if (global.marked && global.DOMPurify) {
      el.innerHTML = DOMPurify.sanitize(marked.parse(text), {
        FORBID_TAGS: ["img", "style", "iframe", "form", "input"],
      });
      el.querySelectorAll("a").forEach(function (a) {
        if (!safeUrl(a.getAttribute("href"))) a.removeAttribute("href");
        else {
          a.target = "_blank";
          a.rel = "noopener noreferrer";
        }
      });
    } else el.textContent = text;
  }

  function addMsg(cls, text) {
    var d = document.createElement("div");
    d.className = "chat-msg " + cls;
    d.textContent = text;
    document.getElementById("chatMsgs").appendChild(d);
    return d;
  }

  function scrollChat() {
    var box = document.getElementById("chatMsgs");
    if (box) box.scrollTop = box.scrollHeight;
  }

  function resetChat() {
    if (controller) controller.abort();
    history = [];
    document.getElementById("chatMsgs").replaceChildren();
    lastQuestion = "";
    document.getElementById("chatRetry").hidden = true;
  }

  function ensureChatUI() {
    if (document.getElementById("chatPanel")) return;
    var mask = document.createElement("div");
    mask.id = "chatMask";
    mask.className = "chat-mask";
    var panel = document.createElement("section");
    panel.id = "chatPanel";
    panel.className = "chat-panel";
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");
    panel.setAttribute("aria-labelledby", "chatTitle");
    panel.hidden = true;
    panel.innerHTML =
      '<div class="chat-head"><strong id="chatTitle">问 AI</strong><span id="chatFocus" class="sub"></span><button class="icon-btn" id="chatNew" title="新对话" aria-label="新对话">' +
      icon("rotate-ccw") +
      '</button><button class="icon-btn" id="chatClose" title="关闭" aria-label="关闭">' +
      icon("x") +
      '</button></div><div class="chat-msgs" id="chatMsgs" aria-live="polite"></div><div class="chat-status" id="chatStatus" role="status"></div><button id="chatRetry" class="text-btn" hidden>重试</button><form class="chat-input" id="chatForm"><textarea id="chatInput" rows="2" maxlength="1000" placeholder="问问这篇报道，或今天的科技进展" aria-label="问题"></textarea><button id="chatSend" class="icon-btn send" type="submit" title="发送" aria-label="发送">' +
      icon("arrow-up") +
      '</button><button id="chatStop" class="icon-btn" type="button" title="停止" aria-label="停止" hidden>' +
      icon("square") +
      "</button></form>";
    document.body.append(mask, panel);
    document.getElementById("chatClose").onclick = closeChat;
    mask.onclick = closeChat;
    document.getElementById("chatNew").onclick = resetChat;
    document.getElementById("chatStop").onclick = function () {
      controller && controller.abort();
    };
    document.getElementById("chatRetry").onclick = function () {
      sendChat(lastQuestion);
    };
    document.getElementById("chatForm").onsubmit = function (e) {
      e.preventDefault();
      sendChat();
    };
    document.getElementById("chatInput").onkeydown = function (e) {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        sendChat();
      }
    };
    panel.onkeydown = function (e) {
      if (e.key === "Escape") closeChat();
      if (e.key === "Tab") {
        var focusable = Array.from(panel.querySelectorAll("button,textarea,a[href]")).filter(function (n) {
          return !n.hidden && !n.disabled && n.getClientRects().length;
        });
        var first = focusable[0],
          last = focusable.at(-1);
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    function viewport() {
      if (global.visualViewport) {
        panel.style.bottom =
          Math.max(0, innerHeight - visualViewport.height - visualViewport.offsetTop) + "px";
        panel.style.maxHeight = Math.max(180, visualViewport.height - 12) + "px";
      }
    }
    if (global.visualViewport) {
      visualViewport.addEventListener("resize", viewport);
      visualViewport.addEventListener("scroll", viewport);
    }
  }

  async function sendChat(retry) {
    if (busy) return;
    var input = document.getElementById("chatInput");
    var q = retry || input.value.trim();
    if (!q) return;
    var preceding = history.slice();
    lastQuestion = q;
    if (!retry) addMsg("me", q);
    input.value = "";
    busy = true;
    controller = new AbortController();
    document.getElementById("chatSend").hidden = true;
    document.getElementById("chatStop").hidden = false;
    document.getElementById("chatRetry").hidden = true;
    var status = document.getElementById("chatStatus");
    status.textContent = "正在连接";
    var reply = addMsg("ai", "");
    var answer = "",
      completed = false;
    try {
      var headers = {
        "content-type": "application/json",
        accept: "text/event-stream",
      };
      try {
        var token = localStorage.getItem("chat_token");
        if (token) headers["x-chat-token"] = token;
      } catch (e) {}
      var r = await fetch("/api/chat", {
        method: "POST",
        headers: headers,
        signal: controller.signal,
        body: JSON.stringify({
          question: q,
          focusId: seed && seed.id,
          history: preceding,
        }),
      });
      if (!r.ok) {
        var error = await r.json();
        throw new Error(error.error || "请求失败");
      }
      if (!String(r.headers.get("content-type")).includes("text/event-stream")) {
        var data = await r.json();
        if (!data.answer) throw new Error(data.error || "未收到回答");
        answer = data.answer;
        completed = true;
        markdown(reply, answer);
      } else {
        var reader = r.body.getReader(),
          decoder = new TextDecoder(),
          buffer = "";
        function event(chunk) {
          var lines = chunk.split("\n");
          var type = (lines.find(function (l) { return l.startsWith("event:"); }) || "").slice(6).trim();
          var payload = lines
            .filter(function (l) { return l.startsWith("data:"); })
            .map(function (l) { return l.slice(5).trim(); })
            .join("\n");
          if (!payload) return;
          var d = JSON.parse(payload);
          if (type === "status") status.textContent = d.text;
          if (type === "delta") {
            answer += d.text;
            markdown(reply, answer);
            scrollChat();
          }
          if (type === "error") throw new Error(d.error);
          if (type === "done") {
            completed = true;
            answer = d.answer;
            markdown(reply, answer);
          }
        }
        while (true) {
          var piece = await reader.read();
          if (piece.done) break;
          buffer += decoder.decode(piece.value, { stream: true });
          buffer = buffer.replace(/\r\n/g, "\n");
          var pos;
          while ((pos = buffer.indexOf("\n\n")) >= 0) {
            event(buffer.slice(0, pos));
            buffer = buffer.slice(pos + 2);
          }
        }
        if (buffer.trim()) event(buffer);
        if (!completed) throw new Error("连接中断，请重试。");
      }
      history = preceding
        .concat([
          { role: "user", content: q },
          { role: "assistant", content: answer },
        ])
        .slice(-8);
      status.textContent = "";
    } catch (e) {
      if (!answer) reply.remove();
      status.textContent = e.name === "AbortError" ? "已停止" : e.message;
      document.getElementById("chatRetry").hidden = false;
    } finally {
      busy = false;
      controller = null;
      document.getElementById("chatSend").hidden = false;
      document.getElementById("chatStop").hidden = true;
      scrollChat();
    }
  }

  function openChat(opts) {
    ensureChatUI();
    opts = opts || {};
    var next = opts.focus || null;
    if (seed && next && seed.id !== next.id) resetChat();
    seed = next;
    document.getElementById("chatFocus").textContent = seed ? seed.title : "";
    lastFocus = document.activeElement;
    var panel = document.getElementById("chatPanel");
    panel.hidden = false;
    document.body.classList.add("chat-open");
    document.getElementById("chatMask").classList.add("open");
    requestAnimationFrame(function () {
      panel.classList.add("open");
      if (opts.prompt) {
        document.getElementById("chatInput").value = opts.prompt;
        sendChat();
      } else {
        document.getElementById("chatInput").focus();
      }
    });
  }

  function closeChat() {
    var panel = document.getElementById("chatPanel");
    if (!panel || panel.hidden) return;
    panel.classList.remove("open");
    panel.hidden = true;
    document.getElementById("chatMask").classList.remove("open");
    document.body.classList.remove("chat-open");
    lastFocus && lastFocus.focus();
  }

  function isChatOpen() {
    var panel = document.getElementById("chatPanel");
    return Boolean(panel && !panel.hidden);
  }

  // Global keyboard shortcuts for Quick Reader & Command Palette
  if (typeof document !== "undefined") {
    document.addEventListener("keydown", function (e) {
      var tag = (e.target && e.target.tagName) || "";
      var typing = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (e.target && e.target.isContentEditable);
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        if (isCmdOpen()) closeCommandPalette();
        else openCommandPalette();
        return;
      }
      if (typing) return;
      if (e.key === "/" && !isChatOpen() && !isCmdOpen()) {
        e.preventDefault();
        openCommandPalette();
        return;
      }
      if (isReaderOpen() && !isChatOpen() && !isCmdOpen()) {
        if (e.key === "Escape") {
          e.preventDefault();
          closeReader();
        } else if (e.key === "j" || e.key === "J" || e.key === "ArrowDown" || e.key === "ArrowRight") {
          e.preventDefault();
          stepReader(1);
        } else if (e.key === "k" || e.key === "K" || e.key === "ArrowUp" || e.key === "ArrowLeft") {
          e.preventDefault();
          stepReader(-1);
        } else if (e.key === "a" || e.key === "A") {
          e.preventDefault();
          if (readerState.current) openChat({ focus: readerState.current });
        } else if (e.key === "s" || e.key === "S") {
          e.preventDefault();
          if (readerState.current) {
            var active = toggleBookmark(readerState.current);
            var sb = document.querySelector('#readerBody [data-action="save"]');
            if (sb) {
              sb.classList.toggle("selected", active);
              if (sb.querySelector("span")) sb.querySelector("span").textContent = active ? "已收藏" : "收藏";
            }
            if (readerState.onStateChange) readerState.onStateChange("bookmark", readerState.current.id, active);
          }
        } else if (e.key === "o" || e.key === "O") {
          if (readerState.current) location.href = "detail.html?id=" + encodeURIComponent(readerState.current.id);
        }
      }
    });
  }

  global.AID = {
    esc: esc,
    highlightNumbers: highlightNumbers,
    hydrateInlineQuotes: hydrateInlineQuotes,
    safeUrl: safeUrl,
    icon: icon,
    relTime: relTime,
    dateLabel: dateLabel,
    clockLabel: clockLabel,
    readMinutes: readMinutes,
    signalBadgeHTML: signalBadgeHTML,
    updateHealth: updateHealth,
    catOrder: cats,
    initTheme: initTheme,
    toggleTheme: toggleTheme,
    getFontScale: getFontScale,
    setFontScale: setFontScale,
    request: request,
    getArticle: getArticle,
    getTimeline: getTimeline,
    fetchQuotes: fetchQuotes,
    coverHTML: coverHTML,
    strongStocks: strongStocks,
    stockTag: stockTag,
    bookmarks: bookmarks,
    toggleBookmark: toggleBookmark,
    isBookmarked: isBookmarked,
    readSet: readSet,
    markRead: markRead,
    markAllRead: markAllRead,
    isRead: isRead,
    renderIntelligenceBody: renderIntelligenceBody,
    openReader: openReader,
    closeReader: closeReader,
    isReaderOpen: isReaderOpen,
    openCommandPalette: openCommandPalette,
    closeCommandPalette: closeCommandPalette,
    openChat: openChat,
    closeChat: closeChat,
    bindChatControls: ensureChatUI,
    getParam: function (key) {
      return new URLSearchParams(location.search).get(key);
    },
    loadNews: function (_, cb) {
      request({ limit: 60 })
        .then(function (d) {
          cb(d.items, d.digest);
        })
        .catch(function () {
          cb([], null);
        });
    },
    loadBody: function (id) {
      return getArticle(id).then(function (n) {
        return n.body || "";
      });
    },
    findNewsById: function (_, id, cb) {
      getArticle(id)
        .then(cb)
        .catch(function () {
          cb(null);
        });
    },
  };
  initTheme();
})(window);
