(function () {
  const state = { review: null };

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
    });
  }

  function $(id) { return document.getElementById(id); }

  function setStatus(id, text, bad) {
    const node = $(id);
    node.textContent = text;
    node.style.color = bad ? "#8a4b12" : "#0f6b62";
  }

  function renderPlan(plan) {
    $("plan-meta").textContent =
      "工具版本 " + plan.tool_version + " · " + plan.step_count + "/" + plan.max_steps +
      " 步 · 工具调用 " + plan.tool_call_count + " 次（失败 " + plan.failed_tool_count + " 次）";
    const list = $("plan-list");
    list.innerHTML = "";
    plan.trace.forEach(function (step) {
      const li = document.createElement("li");
      li.className = step.observation && step.observation.ok ? "ok" : "bad";
      let body = "第 " + step.step + " 步 · " + step.action + " ";
      if (step.action === "tool") {
        body += step.tool + " " + JSON.stringify(step.args || {}) + (step.reason ? " — " + step.reason : "");
      }
      body += step.observation && step.observation.ok ? " · 成功" : " · 失败";
      li.textContent = body;
      list.appendChild(li);
    });
  }

  function renderDiffs(items) {
    const list = $("diff-list");
    list.innerHTML = "";
    items.forEach(function (item) {
      const card = document.createElement("article");
      card.className = "card diff";
      let evidence = "";
      (item.evidence || []).forEach(function (row) {
        evidence += "<small><code>" + esc(row.ref) + "</code> " + esc(row.fund_name) + " " +
          esc(row.label) + " = " + esc(row.display) + "（" + esc(row.source_name) + " / " +
          esc(row.source_version) + "）</small>";
      });
      card.innerHTML =
        "<header><h2>" + esc(item.title) + "</h2><span class=\"pill\">优先级 " + esc(item.priority) + "/5</span></header>" +
        "<p class=\"muted\"><code>" + esc(item.difference_id) + "</code> · " + esc(item.focus_label) +
        " · 差异 " + esc(item.gap.display) + "</p>" +
        "<div class=\"kv\">" +
        "<div><span>较低端</span><strong>" + esc(item.lower.fund_code) + " " + esc(item.lower.fund_name) +
        "</strong><small>" + esc(item.lower.display) + " · 同类第 " + esc(item.lower.rank) + "</small></div>" +
        "<div><span>较高端</span><strong>" + esc(item.higher.fund_code) + " " + esc(item.higher.fund_name) +
        "</strong><small>" + esc(item.higher.display) + " · 同类第 " + esc(item.higher.rank) + "</small></div>" +
        "<div class=\"wide\"><span>模型解释</span><p>" + esc(item.why_it_matters) + "</p></div>" +
        "<div class=\"wide\"><span>取舍</span><p>" + esc(item.tradeoff) + "</p></div>" +
        "<div class=\"wide\"><span>来源</span><p>" + esc(item.source_note) + "</p>" + evidence + "</div>" +
        "</div>";
      list.appendChild(card);
    });
  }

  async function postJson(url, body) {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    });
    const text = await response.text();
    let data;
    try { data = JSON.parse(text); } catch (err) { data = { detail: text }; }
    if (!response.ok) {
      throw new Error(data.detail || ("HTTP " + response.status));
    }
    return data;
  }

  async function run() {
    let payload;
    try {
      payload = JSON.parse($("case-json").value);
    } catch (err) {
      setStatus("run-status", "JSON 解析失败：" + err.message, true);
      return;
    }
    const button = $("run-btn");
    button.disabled = true;
    setStatus("run-status", "模型正在查工具并出卡…", false);
    try {
      const doc = await postJson("/api/agent", payload);
      state.review = doc;
      $("result").classList.remove("hidden");
      renderPlan(doc.plan);
      $("summary").textContent = doc.comparison.summary;
      $("selection-meta").textContent =
        "选择 " + doc.comparison.selected_count + " / " + doc.comparison.candidate_count +
        " 条候选；未选：" + (doc.comparison.deferred_differences.join("、") || "无");
      renderDiffs(doc.comparison.items);
      $("narrative").textContent = doc.narrative;
      $("confirm-btn").disabled = false;
      $("downloads").innerHTML = "";
      setStatus("run-status", "已生成待确认对照卡（输出 SHA " + doc.model_run.output_sha256.slice(0, 12) + "…）", false);
    } catch (err) {
      setStatus("run-status", "失败：" + err.message, true);
      state.review = null;
      $("confirm-btn").disabled = true;
    } finally {
      button.disabled = false;
    }
  }

  async function confirm() {
    if (!state.review) { return; }
    const button = $("confirm-btn");
    button.disabled = true;
    setStatus("confirm-status", "正在校验并保存…", false);
    try {
      const data = await postJson("/api/confirm", { review: state.review });
      setStatus("confirm-status", data.created ? "已保存新对照卡" : "该案例已有同输入对照卡，返回已有记录", false);
      $("downloads").innerHTML =
        "<a class=\"btn\" href=\"" + esc(data.markdown_url) + "\">下载 Markdown</a> " +
        "<a class=\"btn\" href=\"" + esc(data.json_url) + "\">下载 JSON</a> " +
        "<a class=\"btn ghost\" href=\"/cases/" + esc(data.id) + "\">打开对照卡</a>";
    } catch (err) {
      setStatus("confirm-status", "确认失败：" + err.message, true);
      button.disabled = false;
    }
  }

  const runButton = $("run-btn");
  const confirmButton = $("confirm-btn");
  if (runButton) { runButton.addEventListener("click", run); }
  if (confirmButton) { confirmButton.addEventListener("click", confirm); }
})();
