// 在浏览器隔离环境、扩展后台和离线测试中共用同一套识别规则。
(() => {
  function scope(address) {
    let url;
    try {
      url = new URL(address);
    } catch {
      return null;
    }
    if (url.protocol !== "https:" || url.username || url.password || url.port) return null;
    const mobile = url.hostname === "m.ke.com";
    const code = mobile
      ? url.pathname.match(/^\/([a-z]{2,16})\//)?.[1]
      : url.hostname.match(/^([a-z]{2,16})\.ke\.com$/)?.[1];
    if (!code || /^(www|api|open|passport|agent)$/.test(code)) return null;
    const path = mobile ? url.pathname.slice(code.length + 1) : url.pathname;
    if (!/^\/ershoufang(?:\/[a-z0-9_-]+)*\/?$/i.test(path)) return null;
    return url.origin + (mobile ? "/" + code : "") + "/ershoufang/";
  }

  function cityName(title) {
    if (/验证|访问受限|登录|安全检查/.test(title)) return "";
    // 区域筛选页可能以商圈名开头，优先使用标题结尾出现的城市。
    const suffix = title.match(/[-_—|【]\s*([\p{Script=Han}·]{2,15})贝壳(?:找房)?】?\s*$/u);
    const prefix = title.match(/^\s*【?([\p{Script=Han}·]{2,15}?)二手房/u);
    const city = (suffix || prefix)?.[1]?.replace(/市$/, "") || "";
    return /全国|附近|全部|推荐|热门|精选|最新|出售|交易|房源|贝壳|二手/.test(city) ? "" : city;
  }

  function price(text) {
    const parts = text.replace(/\s/g, "").match(/^([0-9]{1,8})(?:\.([0-9]{1,4}))?万(?:元)?$/);
    if (!parts) return 0;
    return Number(parts[1]) * 10000 + Number((parts[2] || "").padEnd(4, "0"));
  }

  function visible(element) {
    return element?.getClientRects().length > 0 &&
      (!element.checkVisibility || element.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }));
  }

  function text(element) {
    return visible(element) ? element.innerText.replace(/\s+/g, " ").trim() : "";
  }

  function collect(doc, base, city) {
    const now = new Date().toISOString();
    const results = new Map();
    const cards = doc.querySelectorAll(
      ".kem__house-tile-ershou[data-id], .sellListContent > li, .sellListItem, li.clear.LOGCLICKDATA"
    );
    for (const card of cards) {
      if (!visible(card)) continue;
      const total = price(text(card.querySelector(".price-total, .totalPrice, .totalPrice2")));
      if (!total) continue;
      const link = card.querySelector('.title a[href*="/ershoufang/"], a[href*="/ershoufang/"]') ||
        card.closest("a[href]");
      const linkId = link?.getAttribute("href")?.split(/[?#]/)[0]
        .match(/\/ershoufang\/([\w-]{1,80})\.html$/)?.[1];
      const id = card.dataset.housecode || card.dataset.id || linkId;
      if (!id || !/^[\w-]{1,80}$/.test(id) || (linkId && linkId !== id)) continue;
      const parts = text(card.querySelector(".house-desc")).split("/").map(part => part.trim());
      const title = [parts.pop(), ...parts.slice(0, 2)].filter(Boolean).join(" · ") ||
        text(card.querySelector(".positionInfo a, .houseInfo a, .house-title, .title"));
      // 同一列表中同一编号有冲突报价时，等页面完成切换后再读。
      if (results.has(id) && results.get(id)?.price_yuan !== total) {
        results.set(id, null);
        continue;
      }
      results.set(id, {
        city, listing_id: id, title: Array.from(title).slice(0, 120).join(""),
        url: base + id + ".html", price_yuan: total, observed_at: now,
      });
    }
    return [...results.values()].filter(Boolean);
  }

  globalThis.BeikeListing = { scope, cityName, collect };
})();
