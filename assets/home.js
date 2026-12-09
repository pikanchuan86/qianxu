(function () {
  var A = window.AID,
    items = [],
    category = "",
    query = "",
    view = "latest",
    unreadOnly = false,
    offset = 0,
    next = null,
    busy = false,
    version = "",
    saved = false,
    archive = false,
    source = "",
    from = "",
    to = "",
    viewData = null,
    feedMeta = null,
    pulseData = null,
    serial = 0;

  var feed = document.getElementById("feed"),
    more = document.getElementById("more");
  var $ = function (id) {
    return document.getElementById(id);
  };

  function readLocation() {
    var p = new URLSearchParams(location.search);
    category = p.get("category") || "";
    query = p.get("q") || "";
    source = p.get("source") || "";
    from = p.get("from") || "";
    to = p.get("to") || "";
    archive = p.get("archive") === "1";
    saved = p.get("saved") === "1";
    var urlView = p.get("view");
    if (urlView === "latest" || urlView === "signal" || urlView === "global" || urlView === "wire") {
      view = urlView === "wire" ? "latest" : urlView;
    } else {
      try {
        view = localStorage.getItem("aid-view-v2") || "latest";
      } catch (e) {
        view = "latest";
      }
    }
    unreadOnly = p.get("unread") === "1";
    $("searchInput").value = query;
    $("fromFilter").value = from;
    $("toFilter").value = to;
    $("sourceFilter").value = source;
    $("searchBar").hidden = !(p.get("search") === "1" || query || source || from || to);
  }

  function saveView() {
    var url = new URL(location.href);
    var values = {
      category: category,
      q: query,
      source: source,
      from: from,
      to: to,
      view: view !== "latest" ? view : "",
      unread: unreadOnly ? "1" : "",
      archive: archive ? "1" : "",
      saved: saved ? "1" : "",
      search: $("searchBar").hidden ? "" : "1",
    };
    Object.keys(values).forEach(function (key) {
      if (values[key]) url.searchParams.set(key, values[key]);
      else url.searchParams.delete(key);
    });
    var state = Object.assign({}, history.state, { aidFeed: null });
    if (viewData)
      state.aidFeed = {
        url: url.href,
        data: Object.assign({}, viewData, { items: items, nextOffset: next }),
        offset: offset,
        scrollY: window.scrollY,
      };
    try {
      history.replaceState(state, "", url);
    } catch (e) {
      history.replaceState({ aidFeed: null }, "", url);
    }
  }

  function restoreView() {
    readLocation();
    var snapshot = history.state && history.state.aidFeed;
    if (snapshot && snapshot.url === location.href && snapshot.data) {
      serial++;
      busy = false;
      offset = snapshot.offset || 0;
      applyData(snapshot.data, false);
      more.disabled = false;
      $("refreshBtn").disabled = false;
      requestAnimationFrame(function () {
        window.scrollTo(0, snapshot.scrollY || 0);
      });
    } else {
      load(false);
    }
  }

  function skeletonHTML() {
    var rows = [];
    for (var i = 0; i < 6; i++) {
      rows.push(
        '<div class="skel-card"><div class="skel-main"><div class="skel-line title"></div><div class="skel-line"></div><div class="skel-line short"></div></div><div class="skel-thumb"></div></div>',
      );
    }
    return rows.join("");
  }

  function visibleItems() {
    if (!unreadOnly) return items;
    var read = A.readSet();
    return items.filter(function (n) {
      return !read.has(n.id);
    });
  }

  function itemHTML(n, idx, isWire) {
    var read = A.isRead(n.id);
    var tierClass = n.signalTier === "S" ? " tier-s" : n.signalTier === "A" ? " tier-a" : "";
    var bookmarked = A.isBookmarked(n.id);
    var stocks = A.strongStocks(n).slice(0, 3);

    if (isWire) {
      return (
        '<article class="item wire-item' +
        tierClass +
        (read ? " read" : "") +
        '" data-id="' +
        A.esc(n.id) +
        '" data-idx="' +
        idx +
        '"><div class="wire-time" title="' +
        A.esc(A.dateLabel(n.ts)) +
        '">' +
        A.esc(A.clockLabel(n.ts)) +
        '</div><div class="item-body"><div class="item-title-row"><a class="item-title" href="detail.html?id=' +
        encodeURIComponent(n.id) +
        '" data-open-id="' +
        A.esc(n.id) +
        '">' +
        A.esc(n.title) +
        "</a></div>" +
        (n.whyItMatters
          ? '<p class="item-why">' + A.esc(n.whyItMatters) + "</p>"
          : '<p class="item-summary">' + A.esc(n.summary) + "</p>") +
        '<div class="item-meta"><span class="chip">' +
        A.esc(n.category) +
        "</span>" +
        A.signalBadgeHTML(n) +
        '<span class="meta-src">' +
        A.esc(n.source) +
        "</span>" +
        stocks.map(A.stockTag).join("") +
        '</div></div><button class="save-btn icon-btn' +
        (bookmarked ? " selected" : "") +
        '" data-id="' +
        A.esc(n.id) +
        '" title="收藏" aria-label="收藏" aria-pressed="' +
        bookmarked +
        '">' +
        A.icon("bookmark") +
        "</button></article>"
      );
    }

    var takeaways = Array.isArray(n.takeaways) ? n.takeaways.filter(Boolean).slice(0, 2) : [];
    var takeawaysHTML = takeaways.length
      ? '<ul class="item-facts">' +
        takeaways
          .map(function (pt) {
            return "<li>" + A.highlightNumbers(pt) + "</li>";
          })
          .join("") +
        "</ul>"
      : "";
    var timeClock = n.ts ? A.clockLabel(n.ts) : "";
    var timeRel = A.relTime(n.ts) || n.time || "";

    return (
      '<article class="item' +
      tierClass +
      (read ? " read" : "") +
      '" data-id="' +
      A.esc(n.id) +
      '" data-idx="' +
      idx +
      '"><div class="item-head"><div class="item-kicker-row">' +
      (timeClock
        ? '<time class="item-clock" datetime="' +
          A.esc(n.ts || "") +
          '" title="' +
          A.esc(A.dateLabel(n.ts)) +
          '">' +
          A.esc(timeClock) +
          "</time>"
        : "") +
      (timeRel ? '<span class="item-rel">' + A.esc(timeRel) + "</span>" : "") +
      '<span class="chip">' +
      A.esc(n.category) +
      "</span>" +
      A.signalBadgeHTML(n) +
      '<span class="meta-src">' +
      A.esc(n.source) +
      '</span></div><div class="item-head-btns"><button class="card-ask-btn" data-ask-id="' +
      A.esc(n.id) +
      '" title="问 AI 解读此条" aria-label="问 AI">' +
      A.icon("message-circle") +
      '</button><button class="save-btn icon-btn' +
      (bookmarked ? " selected" : "") +
      '" data-id="' +
      A.esc(n.id) +
      '" title="收藏" aria-label="收藏" aria-pressed="' +
      bookmarked +
      '">' +
      A.icon("bookmark") +
      '</button></div></div><div class="item-copy"><a class="item-title" href="detail.html?id=' +
      encodeURIComponent(n.id) +
      '" data-open-id="' +
      A.esc(n.id) +
      '">' +
      A.esc(n.title) +
      "</a>" +
      (!takeaways.length && !n.whyItMatters && n.summary
        ? '<p class="item-summary">' + A.highlightNumbers(n.summary) + "</p>"
        : "") +
      "</div>" +
      A.coverHTML(n) +
      takeawaysHTML +
      (n.whyItMatters
        ? '<p class="item-why"><strong>洞察</strong> ' + A.highlightNumbers(n.whyItMatters) + "</p>"
        : "") +
      (stocks.length
        ? '<div class="item-stocks">' + stocks.map(A.stockTag).join("") + "</div>"
        : "") +
      "</article>"
    );
  }

  function handleReaderSync(kind, id, active) {
    if (kind === "read") {
      var card = feed.querySelector('.item[data-id="' + id + '"]');
      if (card) card.classList.add("read");
      if (unreadOnly) render();
    } else if (kind === "bookmark") {
      var btn = feed.querySelector('.save-btn[data-id="' + id + '"]');
      if (btn) {
        btn.classList.toggle("selected", Boolean(active));
        btn.setAttribute("aria-pressed", String(Boolean(active)));
      }
      if (saved) {
        items = A.bookmarks();
        $("resultCount").textContent = items.length + " 条";
        render();
      }
    }
  }

  function render() {
    var list = visibleItems();
    var isWire = view === "wire" && !saved;
    feed.classList.toggle("wire-mode", isWire);
    feed.innerHTML = list.length
      ? list
          .map(function (n, idx) {
            return itemHTML(n, idx, isWire);
          })
          .join("")
      : '<div class="empty">' +
        (unreadOnly ? "当前列表已全部读完" : "没有匹配的资讯") +
        "</div>";
    more.hidden = next == null || saved;

    feed.querySelectorAll(".save-btn").forEach(function (b) {
      b.onclick = function (e) {
        e.stopPropagation();
        var n = items.find(function (x) {
          return x.id === b.dataset.id;
        });
        var selected = A.toggleBookmark(n);
        b.classList.toggle("selected", selected);
        b.setAttribute("aria-pressed", String(selected));
        if (saved) {
          items = A.bookmarks();
          $("resultCount").textContent = items.length + " 条";
          render();
        }
        saveView();
      };
    });

    feed.querySelectorAll(".card-ask-btn").forEach(function (b) {
      b.onclick = function (e) {
        e.stopPropagation();
        var n = list.find(function (x) {
          return x.id === b.dataset.askId;
        });
        if (n) {
          A.openChat({
            focus: n,
            prompt: "请用最精炼的要点解读这篇情报的核心突破、对相关上市公司的利好/利空逻辑，以及接下来最值得关注的催化。",
          });
        }
      };
    });

    feed.querySelectorAll("article.item").forEach(function (card) {
      card.onclick = function (e) {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
        if (e.target.closest(".save-btn, .card-ask-btn, .stock-pill")) return;
        var link = e.target.closest("a[href]");
        if (link && !link.dataset.openId) return;
        e.preventDefault();
        var id = card.dataset.id;
        var idx = list.findIndex(function (x) {
          return x.id === id;
        });
        var stub = list[idx];
        if (stub) {
          A.openReader(stub, {
            list: list,
            index: idx,
            onStateChange: handleReaderSync,
          });
        }
      };
    });
    A.hydrateInlineQuotes(feed);
  }

  function showStatus(s) {
    if (!s) return;
    var health = A.updateHealth(s);
    var btn = $("updateStatus");
    var txt = btn.querySelector(".status-text");
    var label =
      health.state === "error" || health.state === "stalled"
        ? health.label
        : (s.checkedAt ? A.clockLabel(s.checkedAt) + " 更新" : "已同步");
    if (txt) txt.textContent = label;
    else btn.textContent = label;
    btn.dataset.state = health.state;
    btn.classList.toggle("warning", health.state === "error" || health.state === "stalled");
    btn.title =
      health.label +
      " · " +
      (s.checkedAt ? A.dateLabel(s.checkedAt) : "") +
      " · 本轮新增 " +
      (s.added || 0) +
      " 条（点击查看详情）";

    var failed = (s.sources || []).filter(function (x) {
      return !x.ok;
    });
    var okCount = (s.sources || []).length - failed.length;
    var detailsHTML =
      "<p>最后检查 <strong>" +
      A.esc(A.dateLabel(s.checkedAt) || "暂无") +
      "</strong></p><p>最后入库 <strong>" +
      A.esc(A.dateLabel(s.lastIngestedAt) || "暂无") +
      "</strong></p><p>最新报道 <strong>" +
      A.esc(A.dateLabel(s.latestPublishedAt) || "暂无") +
      "</strong></p><p>本轮新增 <strong>" +
      (s.added || 0) +
      " 条</strong></p>" +
      ((s.sources || []).length
        ? "<p>信源在线 <strong>" + okCount + " / " + s.sources.length + "</strong></p>"
        : "") +
      "<p>待重试 <strong>" +
      (s.pendingRetries || 0) +
      "</strong></p><p>拦截归档 <strong>" +
      (s.exhaustedRetries || 0) +
      "</strong></p>" +
      (s.stale ? '<p class="warning">当前使用缓存数据</p>' : "") +
      (s.error ? '<p class="warning">更新错误：' + A.esc(s.error) + "</p>" : "") +
      (failed.length
        ? '<p class="warning">来源波动：' +
          failed
            .map(function (x) {
              return A.esc(x.source);
            })
            .join("、") +
          "</p>"
        : "");
    $("updateDetails").innerHTML = detailsHTML;
    $("updateInfo").innerHTML = detailsHTML;
  }

  function renderDigest(d, pulse, archiveTotal) {
    var showHero = !saved && !query && !source && !from && !to && !category && !archive;
    $("heroSection").hidden = !showHero;
    if (!showHero) return;

    var genTime = d && d.generatedAt ? A.dateLabel(d.generatedAt) : "";
    var globalBadge =
      pulse && typeof pulse.globalRatio === "number"
        ? '<span class="hero-stat">海外一手 ' + pulse.globalRatio + "%</span>"
        : "";
    var totalBadge = archiveTotal
      ? '<span class="hero-stat">归档 ' + Number(archiveTotal).toLocaleString("zh-CN") + " 篇</span>"
      : "";

    $("digest").innerHTML =
      d && d.text
        ? '<details class="digest-hero compact"><summary class="digest-hero-summary"><div class="digest-hero-head"><div class="digest-hero-title"><span class="digest-pill">今日简报</span>' +
          (genTime ? '<time class="digest-time">' + A.esc(genTime) + "</time>" : "") +
          '</div><div class="digest-hero-stats">' +
          totalBadge +
          '<span class="digest-expand-hint">展开 ' + A.icon("chevron-down") + '</span></div></div><p class="digest-hero-preview">' +
          A.highlightNumbers(d.text) +
          '</p></summary><div class="digest-hero-expanded"><p class="digest-hero-text">' +
          A.highlightNumbers(d.text) +
          '</p><div class="digest-hero-foot">' +
          globalBadge +
          '<button type="button" class="digest-ask-btn" id="digestAskBtn">' +
          A.icon("message-circle") +
          "<span>AI 深度解读今日主线</span></button></div></div></details>"
        : "";

    var askBtn = $("digestAskBtn");
    if (askBtn) {
      askBtn.onclick = function () {
        A.openChat({
          prompt: "结合今天的最新科技要闻，用结构化要点总结今日最值得关注的 3 条主线、背后推动力及涉及的核心上市公司。",
        });
      };
    }

    var ids = (d && d.highlights) || [];
    if (!ids.length) {
      $("spotlightWrap").hidden = true;
    } else {
      Promise.all(
        ids.slice(0, 5).map(function (id) {
          return A.getArticle(id).catch(function () {
            return null;
          });
        }),
      ).then(function (ns) {
        var valid = ns.filter(Boolean);
        $("spotlightWrap").hidden = !valid.length;
        if (!valid.length) return;
        $("highlights").innerHTML = valid
          .map(function (n, idx) {
            return (
              '<a class="spotlight-card" href="detail.html?id=' +
              encodeURIComponent(n.id) +
              '" data-spot-idx="' +
              idx +
              '"><div class="spot-top"><span class="chip">' +
              A.esc(n.category) +
              '</span><span class="spot-src">' +
              A.esc(n.source) +
              '</span></div><strong class="spot-title">' +
              A.esc(n.title) +
              "</strong>" +
              (n.whyItMatters
                ? '<span class="spot-why">' + A.esc(n.whyItMatters) + "</span>"
                : '<span class="spot-time">' + A.esc(A.relTime(n.ts) || A.dateLabel(n.ts)) + "</span>") +
              "</a>"
            );
          })
          .join("");
        $("highlights").querySelectorAll("[data-spot-idx]").forEach(function (a) {
          a.onclick = function (e) {
            if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
            e.preventDefault();
            var idx = Number(a.dataset.spotIdx);
            A.openReader(valid[idx], {
              list: valid,
              index: idx,
              onStateChange: handleReaderSync,
            });
          };
        });
      });
    }

    if (pulse && (pulse.hotStocks.length || pulse.hotTags.length)) {
      var parts = [];
      pulse.hotStocks.slice(0, 8).forEach(function (s) {
        var impCls = s.impact === "bullish" ? "bullish" : s.impact === "bearish" ? "bearish" : "neutral";
        var impTxt = s.impact === "bullish" ? "利好" : s.impact === "bearish" ? "利空" : "热议";
        parts.push(
          '<a class="pulse-chip stock ' +
            impCls +
            '" href="stock.html?symbol=' +
            encodeURIComponent(s.ticker) +
            '"><span class="imp-tag ' +
            impCls +
            '">' +
            impTxt +
            '</span><span>' +
            A.esc(s.name) +
            '</span><small>' +
            A.esc(s.ticker) +
            '</small><span class="st-chg" data-inline-q="' +
            A.esc(s.ticker) +
            '"></span></a>',
        );
      });
      pulse.hotTags.slice(0, 5).forEach(function (t) {
        parts.push(
          '<button type="button" class="pulse-chip tag" data-pulse-tag="' +
            A.esc(t.tag) +
            '">#' +
            A.esc(t.tag) +
            "</button>",
        );
      });
      $("pulseStrip").innerHTML =
        '<span class="pulse-label">多空风向</span><div class="pulse-chips">' +
        parts.join("") +
        "</div>";
      $("pulseStrip").hidden = false;
      $("pulseStrip").querySelectorAll("[data-pulse-tag]").forEach(function (btn) {
        btn.onclick = function () {
          applySearchQuery(btn.dataset.pulseTag);
        };
      });
      A.hydrateInlineQuotes($("pulseStrip"));
    } else {
      $("pulseStrip").hidden = true;
    }
  }

  function renderSidebarPulse(pulse) {
    if (!pulse) return;
    if (pulse.hotCategories && pulse.hotCategories.length) {
      $("sectorCard").hidden = false;
      $("sectorBars").innerHTML = pulse.hotCategories
        .map(function (c) {
          return (
            '<button type="button" class="sector-row" data-sector="' +
            A.esc(c.category) +
            '"><div class="sector-row-top"><span>' +
            A.esc(c.category) +
            "</span><strong>" +
            c.pct +
            '%</strong></div><div class="sector-track"><div class="sector-fill" style="width:' +
            Math.max(8, c.pct) +
            '%"></div></div></button>'
          );
        })
        .join("");
      $("sectorBars").querySelectorAll("[data-sector]").forEach(function (btn) {
        btn.onclick = function () {
          saved = false;
          category = btn.dataset.sector;
          load(false);
        };
      });
    }
    if (pulse.hotStocks && pulse.hotStocks.length) {
      $("stockCard").hidden = false;
      $("hotStocksList").innerHTML = pulse.hotStocks
        .slice(0, 8)
        .map(function (s) {
          return (
            '<a class="hot-stock-row" href="stock.html?symbol=' +
            encodeURIComponent(s.ticker) +
            '" data-side-ticker="' +
            A.esc(s.ticker) +
            '"><div><strong>' +
            A.esc(s.name) +
            '</strong><small>' +
            A.esc(s.ticker) +
            " · " +
            s.count +
            ' 篇提及</small></div><span class="hot-stock-q" data-side-q="' +
            A.esc(s.ticker) +
            '"></span></a>'
          );
        })
        .join("");
      A.fetchQuotes(
        pulse.hotStocks.slice(0, 8).map(function (s) {
          return s.ticker;
        }),
      ).then(function (quotes) {
        $("hotStocksList")
          .querySelectorAll("[data-side-q]")
          .forEach(function (el) {
            var q = quotes[String(el.dataset.sideQ || "").toUpperCase()];
            if (!q) return;
            var up = q.changePercent >= 0;
            el.className = "hot-stock-q " + (up ? "up" : "down");
            el.textContent = (up ? "+" : "") + Number(q.changePercent).toFixed(2) + "%";
          });
      });
    }
  }

  function applySearchQuery(q) {
    saved = false;
    query = String(q || "").trim();
    $("searchInput").value = query;
    $("searchBar").hidden = false;
    load(false);
  }

  function syncToolbarState() {
    $("viewSwitch")
      .querySelectorAll("button")
      .forEach(function (btn) {
        var active = btn.dataset.view === view;
        btn.setAttribute("aria-selected", String(active));
        btn.classList.toggle("active", active);
      });
    $("unreadBtn").setAttribute("aria-pressed", String(unreadOnly));
    $("unreadBtn").classList.toggle("active", unreadOnly);
    $("scopeFilter")
      .querySelectorAll("button")
      .forEach(function (button) {
        button.setAttribute("aria-pressed", String(button.dataset.archive === (archive ? "1" : "0")));
      });
    $("scopeFilter").hidden = Boolean(saved || query || source || from || to);
    $("viewSwitch").hidden = Boolean(saved);
    $("savedBtn").classList.toggle("active", saved);
  }

  function applyData(d, append) {
    feedMeta = d;
    version = d.version;
    if (d.pulse) pulseData = d.pulse;
    items = saved ? A.bookmarks() : append ? items.concat(d.items) : d.items;
    next = saved ? null : d.nextOffset;
    viewData = d;

    var viewTitle =
      view === "signal" ? "重磅精选" : view === "global" ? "海外一手" : "最新情报";
    $("feedTitle").textContent = saved
      ? "我的收藏"
      : query
        ? "搜索：" + query
        : category || (d.scope === "archive" ? "全库归档" : viewTitle);
    $("resultCount").textContent = saved
      ? items.length + " 条"
      : d.total +
        " 条" +
        (d.scope === "recent" && d.categoryTotal
          ? " · 归档 " + Number(d.categoryTotal).toLocaleString("zh-CN") + " 条"
          : "");

    syncToolbarState();
    showStatus(d.status);
    render();

    if (!append) {
      renderDigest(d.digest, pulseData, d.archiveTotal || (d.status && d.status.total));
      if (pulseData) renderSidebarPulse(pulseData);
      $("newNews").hidden = true;
    }

    if (!$("tabs").children.length) {
      $("tabs").innerHTML = ["", ...A.catOrder]
        .filter(function (c) {
          return !c || (d.categories && d.categories[c]);
        })
        .map(function (c) {
          return '<button class="tab" data-cat="' + A.esc(c) + '">' + A.esc(c || "全部") + "</button>";
        })
        .join("");
      $("tabs")
        .querySelectorAll("button")
        .forEach(function (button) {
          button.onclick = function () {
            saved = false;
            category = button.dataset.cat;
            load(false);
          };
        });
    }
    $("tabs")
      .querySelectorAll("button")
      .forEach(function (button) {
        button.classList.toggle("active", !saved && button.dataset.cat === category);
      });

    if ($("sourceFilter").options.length === 1) {
      Object.keys(d.sources || {})
        .sort()
        .forEach(function (name) {
          var option = document.createElement("option");
          option.value = option.textContent = name;
          $("sourceFilter").appendChild(option);
        });
    }
    $("sourceFilter").value = source;
  }

  async function load(append) {
    var ticket = ++serial;
    busy = true;
    more.disabled = true;
    $("refreshBtn").disabled = true;
    if (!append) {
      viewData = null;
      offset = 0;
      items = [];
      feed.innerHTML = skeletonHTML();
    }
    saveView();
    try {
      if (saved) {
        applyData(
          feedMeta || {
            items: [],
            nextOffset: null,
            version: "",
            sources: {},
            categories: Object.fromEntries(
              A.catOrder.map(function (name) {
                return [name, 1];
              }),
            ),
          },
          false,
        );
        saveView();
        return;
      }
      var params = { limit: 40, offset: offset, view: view };
      if (category) params.category = category;
      if (query) params.q = query;
      if (archive) params.archive = "1";
      if (source) params.source = source;
      if (from) params.from = from;
      if (to) params.to = to;
      var d = await A.request(params);
      if (ticket !== serial) return;
      applyData(d, append);
      saveView();
    } catch (e) {
      if (ticket === serial) {
        feed.innerHTML =
          '<div class="empty">' +
          A.esc(e.message) +
          '<br><button class="text-btn" id="retryNews">重试</button></div>';
        $("retryNews").onclick = function () {
          load(false);
        };
      }
    } finally {
      if (ticket === serial) {
        busy = false;
        more.disabled = false;
        $("refreshBtn").disabled = false;
      }
    }
  }

  function openSearchPalette() {
    A.openCommandPalette({
      hotStocks: (pulseData && pulseData.hotStocks) || [],
      hotTags: (pulseData && pulseData.hotTags) || [],
      initialQuery: query,
      onApplyQuery: applySearchQuery,
      onSelectArticle: function (target, list) {
        A.openReader(target, {
          list: list || [target],
          index: (list || []).findIndex(function (x) {
            return x.id === target.id;
          }),
          onStateChange: handleReaderSync,
        });
      },
    });
  }

  more.onclick = function () {
    if (!busy && next != null) {
      offset = next;
      load(true);
    }
  };
  $("refreshBtn").onclick = function () {
    saved = false;
    load(false);
  };
  $("newNews").onclick = function () {
    saved = false;
    load(false);
  };
  $("updateStatus").onclick = function () {
    $("updateInfo").hidden = !$("updateInfo").hidden;
    this.setAttribute("aria-expanded", String(!$("updateInfo").hidden));
  };
  $("themeBtn").onclick = A.toggleTheme;
  $("chatBtn").onclick = function () {
    A.openChat();
  };
  $("savedBtn").onclick = function () {
    saved = !saved;
    load(false);
  };
  $("cmdTrigger").onclick = openSearchPalette;
  $("searchBtn").onclick = function () {
    $("searchBar").hidden = !$("searchBar").hidden;
    if (!$("searchBar").hidden) $("searchInput").focus();
    saveView();
  };
  $("searchClear").onclick = function () {
    $("searchBar").hidden = true;
    $("searchInput").value = "";
    $("sourceFilter").value = "";
    $("fromFilter").value = "";
    $("toFilter").value = "";
    query = "";
    source = from = to = "";
    load(false);
  };
  $("unreadBtn").onclick = function () {
    unreadOnly = !unreadOnly;
    syncToolbarState();
    render();
    saveView();
  };
  $("markAllReadBtn").onclick = function () {
    A.markAllRead(
      items.map(function (n) {
        return n.id;
      }),
    );
    render();
  };
  $("viewSwitch")
    .querySelectorAll("button")
    .forEach(function (btn) {
      btn.onclick = function () {
        view = btn.dataset.view;
        try {
          localStorage.setItem("aid-view-v2", view);
        } catch (e) {}
        saved = false;
        load(false);
      };
    });

  var timer;
  $("searchInput").oninput = function () {
    clearTimeout(timer);
    timer = setTimeout(function () {
      saved = false;
      query = $("searchInput").value.trim();
      load(false);
    }, 280);
  };
  ["sourceFilter", "fromFilter", "toFilter"].forEach(function (id) {
    $(id).onchange = function () {
      saved = false;
      source = $("sourceFilter").value;
      from = $("fromFilter").value;
      to = $("toFilter").value;
      load(false);
    };
  });
  $("scopeFilter")
    .querySelectorAll("button")
    .forEach(function (button) {
      button.onclick = function () {
        archive = button.dataset.archive === "1";
        load(false);
      };
    });

  function showLiveToast(text) {
    var el = $("liveToast");
    if (!el) {
      el = document.createElement("div");
      el.id = "liveToast";
      el.className = "live-toast";
      el.setAttribute("role", "status");
      document.body.appendChild(el);
    }
    el.textContent = text;
    el.classList.add("show");
    clearTimeout(el._t);
    el._t = setTimeout(function () {
      el.classList.remove("show");
    }, 3200);
  }

  async function poll() {
    if (document.hidden || busy) return;
    try {
      var s = await A.request({ status: 1 });
      if (viewData) viewData.status = s;
      showStatus(s);
      if (version && s.version && s.version !== version) {
        var canAutoInsert =
          !saved &&
          !query &&
          !source &&
          !from &&
          !to &&
          !archive &&
          !A.isReaderOpen() &&
          window.scrollY < 240;
        if (canAutoInsert) {
          var prevIds = new Set(items.map(function (x) { return x.id; }));
          var params = { limit: 40, offset: 0, view: view };
          if (category) params.category = category;
          var fresh = await A.request(params);
          if (fresh && Array.isArray(fresh.items)) {
            var addedIds = fresh.items
              .filter(function (x) { return !prevIds.has(x.id); })
              .map(function (x) { return x.id; });
            offset = 0;
            applyData(fresh, false);
            saveView();
            if (addedIds.length) {
              addedIds.forEach(function (id) {
                var card = feed.querySelector('.item[data-id="' + id + '"]');
                if (card) card.classList.add("just-arrived");
              });
              showLiveToast("已实时更新 " + addedIds.length + " 条新情报");
            }
            return;
          }
        }
        $("newNews").textContent = "有新情报到达，点击立刻刷新";
        $("newNews").hidden = false;
      }
    } catch (e) {}
  }
  setInterval(poll, 10000);
  document.addEventListener("visibilitychange", poll);

  history.scrollRestoration = "manual";
  window.addEventListener("pagehide", saveView);
  window.addEventListener("popstate", restoreView);
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) restoreView();
  });
  document.addEventListener(
    "click",
    function (event) {
      if (event.target.closest("a[href]")) saveView();
    },
    true,
  );

  restoreView();
  if (A.getParam("chat") === "1") A.openChat();
})();
