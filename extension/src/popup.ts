const get = <T extends HTMLElement = HTMLElement>(id: string) => document.getElementById(id) as T;
const authorized = get<HTMLInputElement>("authorized");
const enable = get<HTMLButtonElement>("enable");
const code = get<HTMLInputElement>("code");
get<HTMLAnchorElement>("dashboard").href = AMO_API + "/";
async function refresh() {
  const state = await chrome.runtime.sendMessage({ type: "status" });
  get("state").textContent = state.enabled
    ? "正在监控"
    : state.paired
      ? "已配对 · 监控已关闭"
      : "尚未配对";
  get("last").textContent = state.last
    ? "最近一条 · " +
      (state.last.reported ?? "报告缺失") +
      " · " +
      (state.last.status ?? "证据不足") +
      " · " +
      new Date(state.last.time).toLocaleString()
    : state.enabled
      ? "等待页面中的可见回复。首次安装后请刷新目标标签页。"
      : "";
  get("pair").hidden = !!state.paired;
  get("fields").textContent = state.last?.fields?.length
    ? "最近观测字段  " + state.last.fields.join("、")
    : "";
  get("unpair").hidden = !state.paired;
  get("consent").hidden = !state.paired || !!state.enabled;
  get("disable").hidden = !state.enabled;
  authorized.checked = false;
  enable.disabled = true;
}
async function act(message: unknown) {
  get("error").textContent = "";
  try {
    const result = await chrome.runtime.sendMessage(message);
    if (!result?.ok) throw Error(result?.error);
    await refresh();
  } catch (error) {
    get("error").textContent =
      "操作失败，请检查本机服务或配对码。" + (error instanceof Error ? error.message : "");
  }
}
get("pair").onsubmit = (event) => {
  event.preventDefault();
  void act({ type: "pair", code: code.value });
  code.value = "";
};
authorized.onchange = () => {
  enable.disabled = !authorized.checked;
};
enable.onclick = () => void act({ type: "enable", authorized: authorized.checked });
get("disable").onclick = () => void act({ type: "disable" });
get("unpair").onclick = () => void act({ type: "unpair" });
chrome.storage.onChanged.addListener((changes) => {
  if (changes.last && changes.last.newValue) void refresh();
});
void refresh();
