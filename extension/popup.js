const field = id => document.getElementById(id);
let tabId, saved = false;

function notice(text, error = false) {
  field("status").textContent = text;
  field("status").classList.toggle("error", error);
}

async function run(type) {
  field("watch").disabled = field("sync").disabled = true;
  notice(type === "manual" ? "正在同步…" : "正在确认当前页面…");
  try {
    const state = await chrome.runtime.sendMessage({ type, tabId });
    field("city").textContent = state.city || "未识别";
    field("watch").checked = !!state.watching;
    field("watch").disabled = !state.watching && !(state.city && saved);
    field("sync").disabled = !(state.city && saved);
    if (state.result) {
      for (const id of ["time", "received", "updated", "drops", "skipped"]) {
        field(id).textContent = state.result[id];
      }
    }
    if (!state.city) notice(state.message, true);
    else if (!saved) notice("请先保存本机接收令牌。");
    else if (type === "stop") notice("已停止监听。");
    else notice(state.message || "可以同步当前列表。", state.error);
  } catch {
    notice("无法读取当前标签页，请重新打开扩展。", true);
  }
}

function tokenStatus(present) {
  saved = present;
  field("token").value = "";
  field("token").placeholder = saved ? "已保存，输入新令牌可替换" : "粘贴本机服务的接收令牌";
  field("clear").hidden = !saved;
}

field("settings").addEventListener("submit", async event => {
  event.preventDefault();
  const token = field("token").value.trim();
  if (!/^[!-~]{24,}$/.test(token)) {
    notice("令牌至少需要 24 个字符，请勿包含空格或中文。", true);
    return;
  }
  try {
    await chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" });
    await chrome.storage.local.set({ token });
    tokenStatus(true);
    await run("status");
  } catch {
    notice("保存失败，请检查浏览器版本和扩展权限。", true);
  }
});

field("clear").addEventListener("click", async () => {
  await chrome.storage.local.remove("token");
  tokenStatus(false);
  await run("stop");
});
field("sync").addEventListener("click", () => run("manual"));
field("watch").addEventListener("change", event => run(event.target.checked ? "watch" : "stop"));

async function init() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  tabId = tab.id;
  tokenStatus(!!(await chrome.storage.local.get("token")).token);
  await run("status");
}
init().catch(() => notice("无法读取本机设置，请检查扩展权限。", true));
