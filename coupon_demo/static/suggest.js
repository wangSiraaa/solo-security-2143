const $ = (sel, root = document) => root.querySelector(sel);

function esc(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function badge(text, cls = "muted") {
  return `<span class="badge ${cls}">${esc(text)}</span>`;
}

async function getJson(path) {
  const resp = await fetch(path);
  return resp.json();
}

async function postJson(path, body = {}) {
  const resp = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return resp.json();
}

async function refreshSuggest() {
  const state = await getJson("/api/suggestions/state");
  if (!state.ok) {
    $("#calendar").textContent = state.message || "读取失败";
    return;
  }
  const s = state.state;
  const svc = s.museum_service;
  $("#service").innerHTML = `
    <h2>本馆选定服务：${esc(svc.service_mode)}</h2>
    <p>${esc(svc.summary)}</p>
    <p class="small">已发资格 ${s.rights_issued} · 已消耗建议 ${s.rights_consumed} · ${esc(s.note)}</p>`;

  const slots = s.calendar.slots;
  $("#calendar").innerHTML = slots.length ? `<table><thead><tr>
    <th>日期</th><th>时间</th><th>活动</th><th>保护人数</th><th>选项合计</th><th>状态</th>
  </tr></thead><tbody>${slots.map((x) => `<tr>
    <td>${esc(x.slot_date)}</td><td>${esc(x.slot_time)}</td>
    <td>${esc(x.event_title)}</td><td>${x.protected_count}</td>
    <td>${esc(JSON.stringify(x.option_summary))}</td>
    <td>${badge(x.status, x.status === "registered" ? "ok" : "muted")}</td>
  </tr>`).join("")}</tbody></table>
  <p class="small">${esc(s.calendar.note)}</p>`
    : `<p class="small">暂无已登记的议事时段。</p>`;

  $("#materials").innerHTML = s.materials.length ? s.materials.map((m) => `
    <div class="correction">
      <b>${esc(m.material_id)}</b> ${badge(m.status, m.status === "signed" ? "ok" : (m.purpose_revoked ? "bad" : "hold"))}
      <div class="small">活动 ${esc(m.event_id)} · 保护人数 ${m.protected_count} ·
           选项合计 ${esc(JSON.stringify(m.option_summary))}</div>
      <div class="small">${esc(m.topic_notice)}</div>
      <div class="small">${esc(m.note)}</div>
    </div>`).join("") : `<p class="small">尚无议事材料。</p>`;

  $("#events").innerHTML = s.events.length ? `<table><thead><tr>
    <th>活动</th><th>标题</th><th>议题说明(当期)</th><th>状态</th><th>门槛</th>
  </tr></thead><tbody>${s.events.map((e) => `<tr>
    <td>${esc(e.event_id)}</td><td>${esc(e.title)}</td>
    <td class="small">${esc(e.topic_notice)}</td>
    <td>${badge(e.status, e.status === "open" ? "ok" : "muted")}</td>
    <td>${e.min_protected}</td>
  </tr>`).join("")}</tbody></table>` : `<p class="small">尚无活动。</p>`;
}

$("#refreshSuggest").addEventListener("click", (ev) => {
  ev.preventDefault();
  refreshSuggest();
});

$("#seedSuggest").addEventListener("click", async () => {
  const result = await postJson("/api/suggestions/demo", { reset: true });
  $("#holderResult").textContent = result.ok
    ? "演练完成；下方可粘贴同组演练中任一持件人凭件串查询回单。"
    : `错误：${result.message}`;
  await refreshSuggest();
});

$("#holderForm").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const voucher = ev.target.elements.voucher.value.trim();
  if (!voucher) {
    $("#holderResult").textContent = "请输入本人凭件随机串。";
    return;
  }
  const data = await getJson(`/api/suggestions/holder/${encodeURIComponent(voucher)}`);
  $("#holderResult").textContent = data.ok
    ? JSON.stringify(data.receipt, null, 2)
    : `错误：${data.message}`;
});

refreshSuggest();
