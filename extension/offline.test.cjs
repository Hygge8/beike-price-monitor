// 所有房源均为模拟数据。拦截本机请求，不启动浏览器、不访问网络。
const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const source = name => fs.readFileSync(path.join(__dirname, name), "utf8");
require("./listing.js");

const { scope, collect, cityName } = globalThis.BeikeListing;
const mobile = "https://m.ke.com/hf/ershoufang/";
const desktop = "https://hf.ke.com/ershoufang/";
const title = "合肥二手房_合肥二手房出售信息_合肥二手房交易平台-合肥贝壳";
const shown = { getClientRects: () => [{}] };
const element = innerText => ({ ...shown, innerText });
const makeDoc = (...cards) => ({ title, querySelectorAll: () => cards });

function card(id, price, href = "") {
  const link = { getAttribute: () => href };
  return {
    ...shown, dataset: { id }, closest: () => link, price,
    querySelector(selector) {
      if (selector.includes(".price-total")) return element(this.price);
      if (selector === ".house-desc" && id) return element("4室2厅/123.6m²/南/祥源金港湾公馆");
      if (selector.includes(".positionInfo")) return element("测试花园");
      if (selector.includes("a[href") && !id) return link;
      return null;
    },
  };
}

test("只接受城市二手房列表，拒绝详情、跨站链接和验证页面", () => {
  assert.equal(scope(mobile.slice(0, -1)), mobile);
  assert.equal(scope(mobile + "pg2/?page=2"), mobile);
  assert.equal(scope(desktop + "shushanqu/pg2/"), desktop);
  for (const address of [mobile + "123.html", "http://hf.ke.com/ershoufang/",
    "https://hf.ke.com.example.org/ershoufang/", "https://m.ke.com/hf/zufang/",
    "https://other@hf.ke.com/ershoufang/", "https://m.ke.com/ershoufang/"]) {
    assert.equal(scope(address), null);
  }
  assert.equal(cityName(title), "合肥");
  assert.equal(cityName("【合肥市二手房】"), "合肥");
  assert.equal(cityName("合肥二手房_安全验证"), "");
  assert.equal(cityName("贝壳找房"), "");
});

test("处理空链接、桌面链接、中文总价和重复卡片，剔除隐藏或冲突报价", () => {
  const row = card("001", "220.0001 万");
  const hidden = { ...card("002", "300万"), checkVisibility: () => false };
  const list = collect(makeDoc(row, row, hidden, card("003", "220元/平"),
    card("004", "200万"), card("004", "199万"), card("005", "0万")), mobile, "合肥");
  assert.equal(list.length, 1);
  assert.equal(list[0].price_yuan, 2200001);
  assert.equal(list[0].title, "祥源金港湾公馆 · 4室2厅 · 123.6m²");
  assert.equal(list[0].url, mobile + "001.html");
  assert.match(list[0].observed_at, /Z$/);
  const [pc] = collect(makeDoc(card(null, "198万元", "/ershoufang/100.html?from=1")), desktop, "合肥");
  assert.equal(pc.url, desktop + "100.html");
  assert.equal(pc.title, "测试花园");
});

test("仅确认成功后去重，监听新增和价格变化，关闭后停止", async () => {
  const row = card("101", "220万");
  const rows = [row], calls = [];
  let observer, execute;
  const context = vm.createContext({
    BeikeListing: globalThis.BeikeListing,
    document: { ...makeDoc(...rows), querySelectorAll: () => rows, addEventListener() {}, removeEventListener() {} },
    location: { href: mobile }, window: { addEventListener() {}, removeEventListener() {} },
    MutationObserver: class {
      constructor(callback) { observer = callback; }
      observe() {}
      disconnect() { observer = null; }
    },
    setTimeout: callback => { execute = callback; return 1; }, clearTimeout() {},
    chrome: { runtime: { sendMessage: async ({ items }) => {
      calls.push(items);
      if (calls.length === 1) return { error: "测试失败" };
      return { received: items.length, updated: items.length, skipped: 0, drops: 0 };
    } } },
  });
  vm.runInContext(source("collector.js"), context);
  const run = type => context.beikeControl(type, mobile);
  assert.ok((await run("manual")).error);
  assert.equal((await run("watch")).result.received, 1);
  await run("manual");
  assert.equal(calls.length, 2);
  rows.push(card("102", "120万"));
  observer();
  execute();
  await new Promise(setImmediate);
  assert.equal(calls[2].length, 1);
  assert.equal(calls[2][0].listing_id, "102");
  row.price = "210万";
  observer();
  execute();
  await new Promise(setImmediate);
  assert.equal(calls[3][0].price_yuan, 2100000);
  await run("stop");
  assert.equal(observer, null);
});

test("后台只向本机提交，拒绝第三方来源并识别城市不符", async () => {
  const calls = [], event = { addListener() {} };
  const context = vm.createContext({
    BeikeListing: globalThis.BeikeListing, importScripts() {}, AbortSignal,
    chrome: {
      storage: { local: { get: async () => ({ token: "测试令牌" }) } },
      runtime: { id: "测试扩展", onMessage: event }, tabs: { onUpdated: event, onRemoved: event },
    },
    fetch: async (url, options) => {
      calls.push({ url, options });
      return calls.length === 1 ? { status: 409 } :
        { ok: true, json: async () => ({ received: 1, updated: 1, drops: 0, skipped: 0 }) };
    },
  });
  vm.runInContext(source("worker.js"), context);
  const sender = { tab: {}, frameId: 0, id: "测试扩展", url: mobile };
  const items = collect(makeDoc(card("010", "199.5万")), mobile, "合肥");
  assert.ok((await context.ingest(items, { ...sender, url: "https://example.org/" })).error);
  assert.equal(calls.length, 0);
  assert.match((await context.ingest(items, sender)).error, /城市/);
  assert.equal((await context.ingest(items, sender)).updated, 1);
  assert.equal(calls[0].url, "http://127.0.0.1:8787/api/ingest");
  assert.equal(calls[0].options.headers.Authorization, "Bearer 测试令牌");
  assert.equal(calls[0].options.redirect, "error");
  assert.deepEqual(JSON.parse(calls[0].options.body), { items });
});
