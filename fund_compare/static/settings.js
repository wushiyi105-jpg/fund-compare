(function () {
  function $(id) { return document.getElementById(id); }

  function status(text, bad) {
    const node = $("settings-status");
    node.textContent = text;
    node.style.color = bad ? "#8a4b12" : "#0f6b62";
  }

  async function request(url, body, method) {
    const options = { method: method || "POST", headers: { "Content-Type": "application/json" } };
    if (body !== undefined) { options.body = JSON.stringify(body); }
    const response = await fetch(url, options);
    const text = await response.text();
    let data;
    try { data = JSON.parse(text); } catch (err) { data = { detail: text }; }
    if (!response.ok) { throw new Error(data.detail || ("HTTP " + response.status)); }
    return data;
  }

  function applyView(data) {
    if (data.saved) {
      $("view-base").textContent = data.saved.base_url;
      $("view-model").textContent = data.saved.model;
      $("view-key").textContent = data.saved.api_key_masked || "无";
    }
    if (data.status && data.status.configured) {
      $("view-status").textContent = "可用 · " + data.status.model;
    } else if (data.status) {
      $("view-status").textContent = "不可用：" + data.status.reason;
    }
  }

  const form = $("settings-form");
  if (form) {
    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      const base = $("base-url").value.trim();
      const model = $("model-name").value.trim();
      const key = $("api-key").value;
      status("正在保存…", false);
      try {
        const data = await request("/api/settings", { base_url: base, model: model, api_key: key });
        applyView({ saved: data.saved, status: data.status });
        $("api-key").value = "";
        status("已保存；Key 显示为 " + (data.saved.api_key_masked || "无"), false);
      } catch (err) {
        status("保存失败：" + err.message, true);
      }
    });
  }

  const probe = $("probe-btn");
  if (probe) {
    probe.addEventListener("click", async function () {
      status("正在探测…", false);
      try {
        const data = await request("/api/settings/probe", {});
        status(data.ok ? "连通正常 · " + (data.model || "") : "失败：" + (data.reason || ""), !data.ok);
      } catch (err) {
        status("探测失败：" + err.message, true);
      }
    });
  }

  const clear = $("clear-btn");
  if (clear) {
    clear.addEventListener("click", async function () {
      status("正在清除…", false);
      try {
        const data = await request("/api/settings/clear", {});
        applyView({ saved: data.saved, status: data.status });
        status("已清除 Key；地址与模型保留", false);
      } catch (err) {
        status("清除失败：" + err.message, true);
      }
    });
  }
})();
