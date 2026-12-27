// 运行在页面的隔离环境中，只接触已显示的列表，不读取登录信息。
(() => {
  if (globalThis.beikeControl) return;
  const { scope, cityName, collect } = globalThis.BeikeListing;
  const seen = new Map();
  let observer, timer, watchBase, watchCity, busy = false, pending = false;
  let result, message = "", error = false, paused = false;

  function stop() {
    observer?.disconnect();
    observer = null;
    clearTimeout(timer);
    timer = null;
    pending = false;
    document.removeEventListener("visibilitychange", schedule);
    window.removeEventListener("scroll", schedule);
    window.removeEventListener("pagehide", stop);
  }

  function schedule() {
    if (timer || document.hidden || !observer || paused) return;
    timer = setTimeout(() => {
      timer = null;
      if (observer && !document.hidden) sync();
    }, 600);
  }

  async function sync() {
    if (busy) {
      pending = true;
      return;
    }
    const base = scope(location.href);
    const city = base && cityName(document.title);
    if (observer && (watchBase !== base || watchCity !== city)) {
      stop();
      return;
    }
    if (!city || document.hidden) return;
    const rows = collect(document, base, city);
    const items = rows.filter(row => seen.get(row.url) !== row.price_yuan);
    if (!items.length) {
      error = !rows.length;
      message = error ? "未读到房源，请确认列表已加载并显示总价。" : "本页没有新增房源或价格变化。";
      return;
    }
    busy = true;
    try {
      const counts = { received: 0, updated: 0, drops: 0, skipped: 0 };
      for (let index = 0; index < items.length; index += 500) {
        const batch = items.slice(index, index + 500);
        const reply = await chrome.runtime.sendMessage({ type: "ingest", items: batch });
        if (reply.error) {
          error = paused = true;
          message = reply.error + " 请手动同步重试。";
          return;
        }
        for (const key of Object.keys(counts)) counts[key] += reply[key];
        // 只在本机确认接收后记住价格，失败后可手动重试。
        for (const row of batch) seen.set(row.url, row.price_yuan);
        result = { ...counts, time: new Date().toLocaleTimeString("zh-CN", { hour12: false }) };
      }
      error = false;
      message = counts.skipped ? "部分记录被跳过，请核对监控城市和区域。" : "同步完成。";
    } catch {
      error = paused = true;
      message = "扩展连接已断开，请重新打开列表后重试。";
    } finally {
      busy = false;
      if (pending) schedule();
      pending = false;
    }
  }

  globalThis.beikeControl = async (mode, expected) => {
    const base = scope(location.href);
    const city = base && cityName(document.title);
    if (mode === "stop" || !city || expected !== base) stop();
    if (!base || expected !== base) return { error: true, message: "请打开贝壳二手房列表。" };
    if (!city) return { error: true, message: "无法从标题识别城市，请打开城市二手房列表。" };
    if (mode === "watch" && !observer) {
      watchBase = base;
      watchCity = city;
      observer = new MutationObserver(schedule);
      observer.observe(document.documentElement, {
        subtree: true, childList: true, characterData: true,
        attributes: true, attributeFilter: ["data-id", "data-housecode", "class", "style", "hidden"],
      });
      document.addEventListener("visibilitychange", schedule);
      window.addEventListener("scroll", schedule, { passive: true });
      window.addEventListener("pagehide", stop);
    }
    if (mode === "manual" || mode === "watch") {
      paused = false;
      await sync();
    }
    return { city, watching: !!observer, result, error, message: busy ? "同步中…" : message };
  };
})();
