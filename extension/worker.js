importScripts("listing.js");

const { scope } = globalThis.BeikeListing;
const endpoint = "http://127.0.0.1:8787/api/ingest";
const watchKey = tabId => "watch-" + tabId;

async function ingest(items, sender) {
  const base = scope(sender.url);
  if (!base || sender.frameId !== 0 || !sender.tab || sender.id !== chrome.runtime.id ||
      !Array.isArray(items) || !items.length || items.length > 500 ||
      !items.every(row => row.url === base + row.listing_id + ".html")) {
    return { error: "来源异常，请重新打开贝壳二手房列表。" };
  }
  const { token } = await chrome.storage.local.get("token");
  if (!token) return { error: "请先保存本机接收令牌。" };
  const response = await fetch(endpoint, {
    method: "POST", redirect: "error", credentials: "omit",
    headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
    body: JSON.stringify({ items }), signal: AbortSignal.timeout(8000),
  });
  if ([401, 403].includes(response.status)) return { error: "令牌错误，请核对本机接收令牌。" };
  if (response.status === 409) return { error: "当前城市与本机监控城市不符，请在面板中切换城市。" };
  if (response.status === 503) return { error: "本机暂未开放接收，请检查服务的接收令牌。" };
  if (!response.ok) return { error: "本机拒绝本次同步，请核对房源格式和电脑时间。" };
  const report = await response.json();
  if (report.received !== items.length ||
      !["updated", "drops", "skipped"].every(key => Number.isSafeInteger(report[key]))) {
    return { error: "本机响应格式不符，请检查监控服务。" };
  }
  return { received: report.received, updated: report.updated, drops: report.drops, skipped: report.skipped };
}

async function control(tabId, mode) {
  const key = watchKey(tabId);
  if (mode === "stop") await chrome.storage.session.remove(key);
  const tab = await chrome.tabs.get(tabId);
  const base = scope(tab.url);
  if (!base) return { error: true, message: "请打开贝壳二手房列表。" };
  const target = { tabId };
  await chrome.scripting.executeScript({ target, files: ["listing.js", "collector.js"] });
  const [reply] = await chrome.scripting.executeScript({
    target, func: (action, origin) => globalThis.beikeControl(action, origin), args: [mode, base],
  });
  const state = reply.result;
  if (mode === "watch" && state.watching) await chrome.storage.session.set({ [key]: base });
  if (!state.watching) await chrome.storage.session.remove(key);
  return state;
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (message.type === "ingest") {
    ingest(message.items, sender).then(respond, () => respond({ error: "连接本机失败，请确认监控服务正在运行。" }));
    return true;
  }
  if (sender.url === chrome.runtime.getURL("popup.html") &&
      ["status", "manual", "watch", "stop"].includes(message.type)) {
    control(message.tabId, message.type).then(respond, () =>
      respond({ error: true, message: "暂时无法读取列表，请等待页面加载后再试。" }));
    return true;
  }
});

// 同一标签页内由用户主动翻页时延续监听，离开原城市列表即撤销。
chrome.tabs.onUpdated.addListener(async (tabId, change, tab) => {
  if (!change.url && change.status !== "complete") return;
  const key = watchKey(tabId);
  const base = (await chrome.storage.session.get(key))[key];
  if (!base) return;
  if (scope(tab.url) !== base) {
    await chrome.storage.session.remove(key);
  } else if (change.status === "complete") {
    await control(tabId, "watch").catch(() => chrome.storage.session.remove(key));
  }
});
chrome.tabs.onRemoved.addListener(tabId => chrome.storage.session.remove(watchKey(tabId)));
