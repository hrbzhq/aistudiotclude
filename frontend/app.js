/* 商务智能体 · 前端交互（无构建，原生 JS） */

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => [...document.querySelectorAll(sel)];

const state = {
  tenderId: null,
  projectId: null,
  sectionId: null,
  sections: [],
  user: null,
};

/* ---------------- 认证 ---------------- */
const TOKEN_KEY = "bid_token";

const getToken = () => localStorage.getItem(TOKEN_KEY) || "";
const setToken = (token) => localStorage.setItem(TOKEN_KEY, token);
const clearToken = () => localStorage.removeItem(TOKEN_KEY);

function showLogin(message = "") {
  $("#login-overlay").hidden = false;
  $("#userbox").hidden = true;
  $("#login-error").textContent = message;
  setTimeout(() => $("#login-username")?.focus(), 50);
}

function hideLogin() {
  $("#login-overlay").hidden = true;
}

function applyUser(user) {
  state.user = user;
  $("#userbox").hidden = false;
  const roleLabel = { admin: "管理员", editor: "投标专员", viewer: "只读" }[user.role] || user.role;
  $("#user-label").textContent = `${user.display_name || user.username}（${roleLabel}）`;
  $$(".admin-only").forEach((el) => { el.hidden = user.role !== "admin"; });

  if (user.must_change_password) {
    setTimeout(() => toast("这是初始密码，请尽快修改", true), 400);
  }
}

async function login(username, password) {
  const resp = await fetch("/api/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || "登录失败");
  setToken(data.access_token);
  hideLogin();
  applyUser(data.user);
  return data.user;
}

function logout() {
  clearToken();
  state.user = null;
  showLogin("已退出登录");
}

/* ---------------- 工具 ---------------- */
async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;

  const resp = await fetch(path, { ...options, headers });

  if (resp.status === 401) {
    clearToken();
    showLogin("登录已失效，请重新登录");
    throw new Error("登录已失效");
  }
  if (!resp.ok) {
    let message = `${resp.status} ${resp.statusText}`;
    try {
      const data = await resp.json();
      message = data.detail || message;
    } catch { /* 非 JSON 响应 */ }
    throw new Error(message);
  }
  const type = resp.headers.get("content-type") || "";
  return type.includes("application/json") ? resp.json() : resp;
}

function toast(message, isError = false) {
  const el = $("#toast");
  el.textContent = message;
  el.classList.toggle("error", isError);
  el.classList.add("show");
  clearTimeout(el._timer);
  el._timer = setTimeout(() => el.classList.remove("show"), 3200);
}

function esc(text) {
  return String(text ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

async function withBusy(button, fn) {
  const original = button.textContent;
  button.disabled = true;
  button.textContent = "处理中…";
  try {
    return await fn();
  } finally {
    button.disabled = false;
    button.textContent = original;
  }
}

/* ---------------- 导航 ---------------- */
$$(".nav-item[data-view]").forEach((btn) => {
  btn.addEventListener("click", () => {
    $$(".nav-item").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    $$(".view").forEach((v) => v.classList.remove("active"));
    $(`#view-${btn.dataset.view}`).classList.add("active");
    if (btn.dataset.view === "knowledge") loadKnowledge();
    if (btn.dataset.view === "tender") loadTenders();
    if (btn.dataset.view === "project") loadProjects();
    if (btn.dataset.view === "users") loadUsers();
  });
});

/* ---------------- 健康状态 ---------------- */
async function checkHealth() {
  try {
    const data = await api("/api/system/health?probe_model=true");
    const model = data.model || {};
    const ok = model.chat_ok && model.embed_ok;
    $("#health-dot").className = `dot ${ok ? "ok" : "bad"}`;
    $("#health-text").textContent = ok
      ? `模型在线 · ${data.llm_model}`
      : `模型异常 · ${model.chat_error || model.embed_error || "未连接"}`;
  } catch (err) {
    $("#health-dot").className = "dot bad";
    $("#health-text").textContent = `服务异常：${err.message}`;
  }
}

/* ---------------- 知识库 ---------------- */
async function loadKnowledge() {
  try {
    const [docs, stats] = await Promise.all([
      api("/api/knowledge/documents"),
      api("/api/knowledge/stats"),
    ]);
    $("#kb-stats").textContent = `文档 ${stats.documents} 篇 · 切片 ${stats.chunks} 条`;

    $("#kb-list").innerHTML = docs.length
      ? docs.map((d) => {
        const cls = d.status === "ready" ? "ok" : d.status === "failed" ? "bad" : "warn";
        const label = { ready: "已就绪", failed: "失败", pending: "入库中" }[d.status] || d.status;
        return `<div class="row">
          <div class="main">
            <div class="title">${esc(d.title)}</div>
            <div class="meta">${esc(d.filename)} · ${d.char_count} 字符 · ${d.chunk_count} 切片
              ${d.error ? ` · <span style="color:var(--bad)">${esc(d.error)}</span>` : ""}</div>
          </div>
          <span class="tag">${esc(stats.categories[d.category] || d.category)}</span>
          <span class="tag ${cls}">${label}</span>
          <button data-del-doc="${d.id}">删除</button>
        </div>`;
      }).join("")
      : `<div class="hint">还没有文档。上传历史标书、资质证书、业绩合同，AI 生成时会自动引用。</div>`;

    $$("[data-del-doc]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!confirm("确认删除该文档及其全部切片？")) return;
        await api(`/api/knowledge/documents/${btn.dataset.delDoc}`, { method: "DELETE" });
        toast("已删除");
        loadKnowledge();
      });
    });

    // 有文档还在处理中则轮询刷新
    if (docs.some((d) => d.status === "pending")) setTimeout(loadKnowledge, 3000);
  } catch (err) {
    toast(`加载知识库失败：${err.message}`, true);
  }
}

$("#kb-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = new FormData(e.target);
  const btn = e.target.querySelector("button");
  await withBusy(btn, async () => {
    try {
      await api("/api/knowledge/documents", { method: "POST", body: form });
      toast("已提交入库，解析与向量化在后台进行");
      e.target.reset();
      loadKnowledge();
    } catch (err) {
      toast(`上传失败：${err.message}`, true);
    }
  });
});

$("#kb-search-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const query = new FormData(e.target).get("query");
  const btn = e.target.querySelector("button");
  await withBusy(btn, async () => {
    try {
      const hits = await api("/api/knowledge/search", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query, top_k: 5 }),
      });
      $("#kb-search-result").innerHTML = hits.length
        ? hits.map((h) => `<div class="row">
            <div class="main">
              <div class="title">${esc(h.doc_title)}${h.page ? ` · 第${h.page}页` : ""}</div>
              <div class="meta">${esc(h.text.slice(0, 180))}…</div>
            </div>
            <span class="tag">${h.score.toFixed(3)}</span>
          </div>`).join("")
        : `<div class="hint">没有命中。检查知识库是否已入库，或调整检索词。</div>`;
    } catch (err) {
      toast(`检索失败：${err.message}`, true);
    }
  });
});

/* ---------------- 招标解析 ---------------- */
async function loadTenders() {
  try {
    const tenders = await api("/api/tenders");
    $("#project-tender").innerHTML = tenders
      .filter((t) => t.parse_status === "ready")
      .map((t) => `<option value="${t.id}">${esc(t.name)}</option>`)
      .join("") || `<option value="">暂无已解析的招标文件</option>`;

    $("#tender-list").innerHTML = tenders.length
      ? tenders.map((t) => {
        const cls = t.parse_status === "ready" ? "ok" : t.parse_status === "failed" ? "bad" : "warn";
        const label = { ready: "已解析", failed: "失败", pending: "排队中", parsing: "解析中" }[t.parse_status] || t.parse_status;
        return `<div class="row">
          <div class="main">
            <div class="title">${esc(t.name)}</div>
            <div class="meta">${esc(t.filename)} · ${t.page_count} 页
              ${t.parse_error ? ` · <span style="color:var(--bad)">${esc(t.parse_error)}</span>` : ""}
              ${t.parse_warning ? `<br><span style="color:var(--warn)">${esc(t.parse_warning)}</span>` : ""}</div>
          </div>
          <span class="tag ${cls}">${label}</span>
          <button data-view-tender="${t.id}">查看抽取结果</button>
        </div>`;
      }).join("")
      : `<div class="hint">上传招标文件（PDF / DOCX），系统会自动抽取星号项、资质门槛与评分细则。</div>`;

    $$("[data-view-tender]").forEach((btn) => {
      btn.addEventListener("click", () => showTender(Number(btn.dataset.viewTender)));
    });

    if (tenders.some((t) => ["pending", "parsing"].includes(t.parse_status))) {
      setTimeout(loadTenders, 4000);
    }
  } catch (err) {
    toast(`加载招标文件失败：${err.message}`, true);
  }
}

const FIELD_LABELS = {
  project_name: "项目名称",
  project_code: "项目编号",
  tenderer: "招标人",
  agency: "代理机构",
  budget: "项目预算",
  bid_deadline: "投标截止",
  bid_bond: "投标保证金",
  project_scope: "招标范围",
};

async function showTender(id) {
  try {
    const t = await api(`/api/tenders/${id}`);
    const ex = t.extracted;
    state.tenderId = id;

    const kv = Object.entries(FIELD_LABELS)
      .map(([key, label]) => `<dt>${label}</dt><dd>${esc(ex[key] || "—")}</dd>`)
      .join("");

    const warnBanner = t.parse_warning
      ? `<div class="warn-banner">识别提示：${esc(t.parse_warning)}</div>`
      : "";

    const stars = ex.star_requirements.length
      ? ex.star_requirements.map((s) =>
        `<div class="star-item"><span class="tag bad">${esc(s.id)}</span>
         <span class="tag">${esc(s.category)}</span> ${esc(s.content)}</div>`).join("")
      : `<div class="hint">未识别到星号项</div>`;

    const scores = ex.scoring_items.length
      ? `<table class="score-table">
          <thead><tr><th>编号</th><th>类别</th><th>评分项</th><th>分值</th><th>评分标准</th></tr></thead>
          <tbody>${ex.scoring_items.map((p) => `<tr>
            <td>${esc(p.id)}</td><td>${esc(p.category)}</td><td>${esc(p.item)}</td>
            <td>${p.max_score}</td><td>${esc(p.criteria)}</td></tr>`).join("")}</tbody>
        </table>`
      : `<div class="hint">未识别到评分细则</div>`;

    const quals = ex.qualifications.length
      ? ex.qualifications.map((q) =>
        `<div class="row"><div class="main">
           <div class="title">${esc(q.id)} · ${esc(q.name)}
             <span class="tag ${q.mandatory ? "bad" : ""}">${q.mandatory ? "强制" : "非强制"}</span></div>
           <div class="meta">${esc(q.requirement || "—")}</div>
         </div></div>`).join("")
      : `<div class="hint">未识别到资质要求</div>`;

    const formatList = (items) => items.length
      ? items.map((i) => `<div class="row"><div class="main"><div class="title">${esc(i)}</div></div></div>`).join("")
      : `<div class="hint">—</div>`;

    $("#tender-detail").innerHTML = `
      ${warnBanner}
      <h4>基本信息</h4>
      <dl class="kv">${kv}</dl>
      <h4>星号项 / 否决项（${ex.star_requirements.length}）</h4>
      <div class="star-list">${stars}</div>
      <h4>资格门槛（${ex.qualifications.length}）</h4>
      <div class="list">${quals}</div>
      <h4>评分细则（${ex.scoring_items.length}）</h4>
      ${scores}
      <h4>投标文件组成</h4>
      <div class="list">${formatList(ex.required_documents)}</div>
      <h4>格式要求</h4>
      <div class="list">${formatList(ex.format_requirements)}</div>
      <h4>需响应的实质性要求</h4>
      <div class="list">${formatList(ex.response_points)}</div>`;
  } catch (err) {
    toast(`加载详情失败：${err.message}`, true);
  }
}

$("#tender-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = new FormData(e.target);
  const btn = e.target.querySelector("button");
  await withBusy(btn, async () => {
    try {
      await api("/api/tenders", { method: "POST", body: form });
      toast("已上传，正在后台解析招标文件");
      e.target.reset();
      loadTenders();
    } catch (err) {
      toast(`上传失败：${err.message}`, true);
    }
  });
});

/* ---------------- 标书项目 ---------------- */
async function loadProjects() {
  try {
    const [projects, tenders] = await Promise.all([api("/api/projects"), api("/api/tenders")]);
    const ready = tenders.filter((t) => t.parse_status === "ready");
    $("#project-tender").innerHTML = ready.length
      ? ready.map((t) => `<option value="${t.id}">${esc(t.name)}</option>`).join("")
      : `<option value="">请先上传并解析招标文件</option>`;

    $("#project-list").innerHTML = projects.length
      ? projects.map((p) => `<div class="row">
          <div class="main">
            <div class="title">${esc(p.name)}</div>
            <div class="meta">章节 ${p.filled_count}/${p.section_count} 已生成</div>
          </div>
          <span class="tag">${esc(p.status)}</span>
          <button data-open-project="${p.id}">打开</button>
        </div>`).join("")
      : `<div class="hint">还没有标书项目。选择一份已解析的招标文件，点击「新建标书」。</div>`;

    $$("[data-open-project]").forEach((btn) => {
      btn.addEventListener("click", () => openProject(Number(btn.dataset.openProject)));
    });
  } catch (err) {
    toast(`加载项目失败：${err.message}`, true);
  }
}

$("#btn-create-project").addEventListener("click", async (e) => {
  const tenderId = Number($("#project-tender").value);
  if (!tenderId) return toast("请先选择招标文件", true);
  await withBusy(e.target, async () => {
    try {
      const project = await api("/api/projects", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tender_id: tenderId }),
      });
      toast("标书已创建，下一步生成目录");
      await loadProjects();
      openProject(project.id);
    } catch (err) {
      toast(`创建失败：${err.message}`, true);
    }
  });
});

async function openProject(id) {
  try {
    const project = await api(`/api/projects/${id}`);
    state.projectId = id;
    state.sections = project.sections;
    $("#project-workspace").classList.remove("hidden");
    $("#ws-title").textContent = project.name;
    renderOutline();
    if (state.sections.length) {
      selectSection(state.sections[0].id);
    } else {
      $("#section-content").value = "";
      $("#section-title").value = "";
      toast("还没有目录，请点击「生成目录」");
    }
    loadCompliance(id, false);
    loadExportPlan();
  } catch (err) {
    toast(`打开项目失败：${err.message}`, true);
  }
}

function renderOutline() {
  $("#outline-list").innerHTML = state.sections.length
    ? state.sections.map((s) => {
      const facts = factItems(s);
      const badge = facts.length
        ? `<span class="badge-warn" title="有 ${facts.length} 处事实在素材中找不到出处，已遮罩为待补充">⚠${facts.length}</span>`
        : "";
      return `<div class="ol-item ${s.level > 1 ? "lv2" : ""}
        ${s.id === state.sectionId ? "active" : ""}" data-section="${s.id}">
        <span class="dot-mark ${s.status}"></span>${esc(s.title)}${badge}
      </div>`;
    }).join("")
    : `<div class="hint" style="padding:10px">暂无章节</div>`;

  $$("[data-section]").forEach((el) => {
    el.addEventListener("click", () => selectSection(Number(el.dataset.section)));
  });
}

function factItems(section) {
  try {
    const items = JSON.parse(section.fact_warnings || "[]");
    return Array.isArray(items) ? items : [];
  } catch {
    return [];
  }
}

function renderSectionFacts(section) {
  const bar = $("#section-facts");
  const facts = factItems(section);
  if (!facts.length) {
    bar.hidden = true;
    bar.textContent = "";
    return;
  }
  bar.hidden = false;
  bar.innerHTML = `⚠ 本章有 <b>${facts.length}</b> 处待核对问题，已在正文中标注：
    ${facts.map((f) => {
    if (f.reason === "arithmetic") return esc(f.value);
    if (f.reason === "mismatch") {
      return `${esc(f.type)}「${esc(f.value)}」（素材里没有「${esc(f.subject)}」与该${esc(f.type)}的对应记录）`;
    }
    return `${esc(f.type)}「${esc(f.value)}」（素材中无出处，已替换为待补充）`;
  }).join("；")}
    <button id="btn-recheck-facts" title="把占位还原成原值，按当前知识库重判一次">重新核对</button>
    <span class="fact-hint">请核对原件后手工改写，或先把证明材料补进知识库再点「重新核对」。存在未处理问题时导出会被拦截。</span>`;

  $("#btn-recheck-facts").addEventListener("click", async (e) => {
    await withBusy(e.target, async () => {
      try {
        const r = await api(`/api/projects/${state.projectId}/fact-check/reevaluate`, {
          method: "POST",
        });
        await openProject(state.projectId);
        selectSection(section.id);
        toast(
          r.unlocked || r.remasked
            ? `重新核对完成：放行 ${r.unlocked} 条、仍需补充 ${r.placeholders_after} 处`
            : "重新核对完成，没有变化",
        );
      } catch (err) {
        toast(`重新核对失败：${err.message}`, true);
      }
    });
  });
}

function selectSection(id) {
  state.sectionId = id;
  const section = state.sections.find((s) => s.id === id);
  if (!section) return;

  $("#section-title").value = section.title;
  $("#section-content").value = section.content;
  $("#section-refs").textContent = section.requirement_refs
    ? `关联要求：${section.requirement_refs}`
    : "无强制绑定要求";
  $("#section-intent").textContent = section.intent || "";
  renderSectionFacts(section);
  renderOutline();
}

$("#btn-outline").addEventListener("click", async (e) => {
  if (!state.projectId) return;
  if (state.sections.length && !confirm(
    "重新生成目录会调整章节结构。\n标题未变的章节会保留已写内容，被移除的章节会存入标书快照。\n确认继续？",
  )) return;
  await withBusy(e.target, async () => {
    try {
      const project = await api(`/api/projects/${state.projectId}/outline`, { method: "POST" });
      state.sections = project.sections;
      renderOutline();
      if (state.sections.length) selectSection(state.sections[0].id);
      toast(`目录已生成，共 ${state.sections.length} 个章节`);
      loadExportPlan();
    } catch (err) {
      toast(`目录生成失败：${err.message}`, true);
    }
  });
});

$("#btn-generate-all").addEventListener("click", async (e) => {
  if (!state.projectId) return;
  await withBusy(e.target, async () => {
    try {
      const data = await api(`/api/projects/${state.projectId}/generate`, { method: "POST" });
      toast(`已开始批量生成，待处理 ${data.pending_sections} 章`);
      pollProject();
    } catch (err) {
      toast(`批量生成失败：${err.message}`, true);
    }
  });
});

let pollTimer = null;
function pollProject() {
  clearInterval(pollTimer);
  pollTimer = setInterval(async () => {
    try {
      const project = await api(`/api/projects/${state.projectId}`);
      state.sections = project.sections;
      renderOutline();
      const pending = state.sections.some((s) => ["generating", "empty"].includes(s.status));
      const current = state.sections.find((s) => s.id === state.sectionId);
      // 不覆盖用户正在编辑的文本框，只在为空时回填
      if (current && !$("#section-content").value.trim() && current.content) {
        $("#section-content").value = current.content;
      }
      if (!pending) {
        clearInterval(pollTimer);
        toast("批量生成完成");
        loadProjects();
      }
    } catch {
      clearInterval(pollTimer);
    }
  }, 3000);
}

$("#btn-gen-section").addEventListener("click", async (e) => {
  if (!state.sectionId) return toast("请先选择章节", true);
  await withBusy(e.target, async () => {
    try {
      const words = Number($("#gen-words").value) || 900;
      const section = await api(`/api/sections/${state.sectionId}/generate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ words }),
      });
      $("#section-content").value = section.content;
      updateLocalSection(section);
      toast(`已生成 ${section.word_count} 字`);
    } catch (err) {
      toast(`生成失败：${err.message}`, true);
    }
  });
});

$("#btn-rewrite").addEventListener("click", async (e) => {
  if (!state.sectionId) return toast("请先选择章节", true);
  const instruction = $("#rewrite-instruction").value.trim();
  if (!instruction) return toast("请填写改写要求", true);
  await withBusy(e.target, async () => {
    try {
      const section = await api(`/api/sections/${state.sectionId}/rewrite`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ instruction }),
      });
      $("#section-content").value = section.content;
      updateLocalSection(section);
      toast("改写完成");
    } catch (err) {
      toast(`改写失败：${err.message}`, true);
    }
  });
});

$("#btn-save-section").addEventListener("click", async (e) => {
  if (!state.sectionId) return;
  await withBusy(e.target, async () => {
    try {
      const section = await api(`/api/sections/${state.sectionId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: $("#section-title").value,
          content: $("#section-content").value,
        }),
      });
      updateLocalSection(section);
      toast("已保存");
    } catch (err) {
      toast(`保存失败：${err.message}`, true);
    }
  });
});

function updateLocalSection(section) {
  const idx = state.sections.findIndex((s) => s.id === section.id);
  if (idx >= 0) state.sections[idx] = section;
  selectSection(section.id);
}

/* ---------------- 合规校验 ---------------- */
$("#btn-compliance").addEventListener("click", async (e) => {
  if (!state.projectId) return;
  await withBusy(e.target, async () => {
    try {
      const report = await api(`/api/projects/${state.projectId}/compliance`, { method: "POST" });
      renderCompliance(report);
      toast(report.status === "insufficient_input"
        ? "校验完成：招标文件无可校验的要求，结论不可用"
        : `校验完成：缺失 ${report.missing} 条`);
    } catch (err) {
      toast(`校验失败：${err.message}`, true);
    }
  });
});

async function loadCompliance(projectId, showAlways = true) {
  try {
    const report = await api(`/api/projects/${projectId}/compliance`);
    if (report.total || report.status === "insufficient_input" || showAlways) renderCompliance(report);
  } catch { /* 尚未校验过，忽略 */ }
}

function renderCompliance(report) {
  const panel = $("#compliance-panel");
  if (!report.total && report.status !== "insufficient_input") {
    panel.classList.add("hidden");
    return;
  }
  panel.classList.remove("hidden");

  // 没有可校验的要求时不能显示一排 0：那看着像「全部合规」
  if (report.status === "insufficient_input") {
    panel.innerHTML = `
      <h3 style="margin-bottom:12px">合规校验结果</h3>
      <div class="c-item missing">
        <div><strong>本次无法校验</strong> · ${esc(report.message || "")}</div>
      </div>`;
    return;
  }

  const statusLabel = { covered: "已响应", partial: "部分响应", missing: "未响应" };
  panel.innerHTML = `
    <h3 style="margin-bottom:12px">合规校验结果</h3>
    <div class="compliance-summary">
      <div class="stat-card"><div class="num">${report.total}</div><div class="lbl">星号项总数</div></div>
      <div class="stat-card"><div class="num" style="color:var(--ok)">${report.covered}</div><div class="lbl">已响应</div></div>
      <div class="stat-card"><div class="num" style="color:var(--warn)">${report.partial}</div><div class="lbl">部分响应</div></div>
      <div class="stat-card"><div class="num" style="color:var(--bad)">${report.missing}</div><div class="lbl">未响应</div></div>
    </div>
    ${report.items.map((item) => `<div class="c-item ${item.status}">
      <div><span class="tag">${esc(item.requirement_id)}</span>
        <span class="tag">${esc(item.category)}</span>
        <strong>${statusLabel[item.status] || item.status}</strong> · ${esc(item.content)}</div>
      ${item.evidence ? `<div class="evidence">依据：${esc(item.evidence)}</div>` : ""}
      ${item.section_id ? `<div class="evidence">相关章节 id=${item.section_id}</div>` : ""}
    </div>`).join("")}`;
}

/* ---------------- 导出模板 ---------------- */
async function loadTemplates() {
  try {
    const list = await api("/api/templates");
    $("#export-template").innerHTML = list
      .map((t) => `<option value="${t.id}">${esc(t.name)}${t.builtin ? "" : "（自定义）"}</option>`)
      .join("");
    if (!list.length) {
      $("#export-template").innerHTML = `<option value="0">内置默认模板</option>`;
    }
  } catch (err) {
    toast(`加载模板失败：${err.message}`, true);
  }
}

$("#btn-upload-template").addEventListener("click", () => $("#template-file").click());

$("#template-file").addEventListener("change", async (e) => {
  const file = e.target.files?.[0];
  if (!file) return;
  const form = new FormData();
  form.append("file", file);
  form.append("name", file.name.replace(/\.docx$/i, ""));

  try {
    const result = await api("/api/templates", { method: "POST", body: form });
    await loadTemplates();
    $("#export-template").value = String(result.id);

    const hint = $("#template-hint");
    const messages = [`模板「${result.name}」已上传`];
    if (result.unknown_vars?.length) {
      messages.push(`检测到未定义的变量：${result.unknown_vars.join(", ")}，导出时会留空`);
    }
    hint.textContent = messages.join("；");
    hint.classList.add("show");
    toast("模板已上传");
  } catch (err) {
    toast(`上传失败：${err.message}`, true);
  } finally {
    e.target.value = "";
  }
});

/* ---------------- 导出计划（按招标特征筛选章节） ---------------- */
async function loadExportPlan() {
  if (!state.projectId) return;
  const hint = $("#template-hint");
  const autoFilter = $("#auto-filter").checked;
  try {
    const plan = await api(
      `/api/projects/${state.projectId}/export-plan?auto_filter=${autoFilter}`,
    );
    const total = plan.sections.length;
    const kept = plan.included_ids.length;
    const lines = [`本次将输出 ${kept}/${total} 章。${plan.reason}`];
    if (plan.hidden?.length) {
      lines.push(`按招标特征省略：${plan.hidden.map((h) => h.title).join("、")}`);
    }
    hint.textContent = lines.join(" ");
    hint.classList.add("show");
    hint.classList.toggle("warn", Boolean(plan.hidden?.length));
  } catch (err) {
    hint.textContent = `读取导出计划失败：${err.message}`;
    hint.classList.add("show");
  }
}

$("#auto-filter").addEventListener("change", loadExportPlan);

/* ---------------- 导出 ---------------- */
$("#btn-export").addEventListener("click", async (e) => {
  if (!state.projectId) return;
  const templateId = $("#export-template").value || "0";
  const bidder = $("#bidder-name").value.trim();
  const autoFilter = $("#auto-filter").checked;

  await withBusy(e.target, async () => {
    try {
      const query = new URLSearchParams({
        bidder_name: bidder,
        template_id: templateId,
        auto_filter: String(autoFilter),
      });
      const resp = await fetch(
        `/api/projects/${state.projectId}/export?${query.toString()}`,
        { method: "POST" },
      );
      if (!resp.ok) {
        let detail = `${resp.status} ${resp.statusText}`;
        try {
          detail = (await resp.json()).detail || detail;
        } catch { /* 非 JSON 响应 */ }
        throw new Error(detail);
      }
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `标书_${state.projectId}.docx`;
      a.click();
      URL.revokeObjectURL(url);
      toast("已导出 Word。打开后按 Ctrl+A 再 F9 可生成目录页码");
    } catch (err) {
      toast(`导出失败：${err.message}`, true);
    }
  });
});

/* ---------------- 版本历史 ---------------- */
const SOURCE_LABEL = {
  generate: "AI 生成",
  rewrite: "AI 改写",
  manual: "手工编辑",
  rollback: "回滚",
};

function fmtTime(value) {
  if (!value) return "—";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

$("#btn-history").addEventListener("click", async () => {
  if (!state.sectionId) return toast("请先选择章节", true);
  const panel = $("#history-panel");
  if (!panel.classList.contains("hidden")) {
    panel.classList.add("hidden");
    return;
  }
  await loadVersions(state.sectionId);
  panel.classList.remove("hidden");
});

$("#btn-close-history").addEventListener("click", () => {
  $("#history-panel").classList.add("hidden");
});

async function loadVersions(sectionId) {
  try {
    const versions = await api(`/api/sections/${sectionId}/versions`);
    $("#history-hint").textContent = versions.length
      ? `保留最近 ${versions.length} 个版本（可在列表里预览与回滚）`
      : "还没有历史版本。生成、改写或保存后会自动记录";

    $("#history-list").innerHTML = versions.length
      ? versions.map((v) => `<div class="history-row">
          <span class="vno">v${v.version_no}</span>
          <span class="meta">${esc(SOURCE_LABEL[v.source] || v.source)} · ${fmtTime(v.created_at)} · ${v.word_count} 字
            ${v.instruction ? ` · ${esc(v.instruction.slice(0, 40))}` : ""}</span>
          <button data-view-version="${v.id}">预览</button>
          <button data-restore-version="${v.id}">回滚</button>
        </div>`).join("")
      : `<div class="hint">暂无历史版本</div>`;

    $$("[data-view-version]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const detail = await api(`/api/sections/${sectionId}/versions/${btn.dataset.viewVersion}`);
          $("#section-content").value = detail.content;
          $("#history-hint").textContent = `正在预览 v${detail.version_no}（尚未保存，点「回滚」才会生效）`;
        } catch (err) {
          toast(`读取版本失败：${err.message}`, true);
        }
      });
    });

    $$("[data-restore-version]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!confirm("用这个版本覆盖当前正文？当前正文会先存为新版本。")) return;
        try {
          const result = await api(
            `/api/sections/${sectionId}/versions/${btn.dataset.restoreVersion}/restore`,
            { method: "POST" },
          );
          $("#section-content").value = result.content;
          const idx = state.sections.findIndex((s) => s.id === sectionId);
          if (idx >= 0) {
            state.sections[idx].content = result.content;
            state.sections[idx].word_count = result.word_count;
            state.sections[idx].status = "ready";
          }
          renderOutline();
          await loadVersions(sectionId);
          toast(`已回滚，当前 ${result.word_count} 字`);
        } catch (err) {
          toast(`回滚失败：${err.message}`, true);
        }
      });
    });
  } catch (err) {
    toast(`加载历史版本失败：${err.message}`, true);
  }
}

/* ---------------- 标书整体快照 ---------------- */
$("#btn-snapshots").addEventListener("click", async () => {
  if (!state.projectId) return toast("请先打开标书项目", true);
  const panel = $("#snapshot-panel");
  if (!panel.classList.contains("hidden")) {
    panel.classList.add("hidden");
    return;
  }
  await loadSnapshots();
  panel.classList.remove("hidden");
});

$("#btn-close-snapshots").addEventListener("click", () => {
  $("#snapshot-panel").classList.add("hidden");
});

async function loadSnapshots() {
  try {
    const snaps = await api(`/api/projects/${state.projectId}/snapshots`);
    $("#snapshot-count").textContent = String(snaps.length);
    $("#snapshot-list").innerHTML = snaps.length
      ? snaps.map((s) => `<div class="history-row">
          <span class="vno">#${s.id}</span>
          <span class="meta">${esc(s.reason || "存档")} · ${fmtTime(s.created_at)} ·
            ${s.filled_count}/${s.section_count} 章有内容 · ${s.word_count} 字</span>
          <button data-restore-snapshot="${s.id}">恢复</button>
        </div>`).join("")
      : `<div class="hint">还没有快照。重建目录前会自动存档，也可手动存档。</div>`;

    $$("[data-restore-snapshot]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!confirm("用该快照覆盖当前标书？当前内容会先自动存档。")) return;
        try {
          const result = await api(
            `/api/projects/${state.projectId}/snapshots/${btn.dataset.restoreSnapshot}/restore`,
            { method: "POST" },
          );
          toast(`已恢复 ${result.section_count} 个章节`);
          await openProject(state.projectId);
          await loadSnapshots();
        } catch (err) {
          toast(`恢复失败：${err.message}`, true);
        }
      });
    });
  } catch (err) {
    toast(`加载快照失败：${err.message}`, true);
  }
}

/* ---------------- 用户管理（仅管理员） ---------------- */
const ROLE_LABEL = { admin: "管理员", editor: "投标专员", viewer: "只读" };

$("#user-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = {
    username: $("#new-username").value.trim(),
    display_name: $("#new-display-name").value.trim(),
    password: $("#new-password").value,
    role: $("#new-role").value,
  };
  try {
    await api("/api/auth/users", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    $("#user-form").reset();
    toast(`已创建用户 ${body.username}`);
    await loadUsers();
  } catch (err) {
    toast(`创建失败：${err.message}`, true);
  }
});

async function loadUsers() {
  try {
    const users = await api("/api/auth/users");
    $("#users-stats").textContent = `共 ${users.length} 人`;
    $("#users-list").innerHTML = users.map((u) => `<tr>
      <td>${esc(u.username)}</td>
      <td>${esc(u.display_name || "-")}</td>
      <td>
        <select data-role-user="${u.id}">
          ${["admin", "editor", "viewer"].map((r) =>
            `<option value="${r}"${r === u.role ? " selected" : ""}>${ROLE_LABEL[r]}</option>`).join("")}
        </select>
      </td>
      <td>${u.is_active ? "启用" : "<span class='muted'>已停用</span>"}</td>
      <td>${fmtTime(u.last_login_at)}</td>
      <td>
        <button data-toggle-user="${u.id}" data-active="${u.is_active}">${u.is_active ? "停用" : "启用"}</button>
        <button data-reset-user="${u.id}">重置密码</button>
      </td>
    </tr>`).join("");

    $$("[data-role-user]").forEach((sel) => {
      sel.addEventListener("change", async () => {
        try {
          await api(`/api/auth/users/${sel.dataset.roleUser}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ role: sel.value }),
          });
          toast("角色已更新");
          await loadUsers();
        } catch (err) {
          toast(`更新失败：${err.message}`, true);
          await loadUsers();
        }
      });
    });

    $$("[data-toggle-user]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const active = btn.dataset.active === "true";
        try {
          await api(`/api/auth/users/${btn.dataset.toggleUser}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ is_active: !active }),
          });
          toast(active ? "已停用该账号" : "已启用该账号");
          await loadUsers();
        } catch (err) {
          toast(`操作失败：${err.message}`, true);
        }
      });
    });

    $$("[data-reset-user]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const pwd = prompt("输入新密码（至少 8 位），用户下次登录须修改：");
        if (!pwd) return;
        try {
          await api(`/api/auth/users/${btn.dataset.resetUser}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ password: pwd }),
          });
          toast("密码已重置");
        } catch (err) {
          toast(`重置失败：${err.message}`, true);
        }
      });
    });
  } catch (err) {
    toast(`加载用户列表失败：${err.message}`, true);
  }
}

/* ---------------- 登录 / 退出 ---------------- */
$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("#btn-login");
  btn.disabled = true;
  try {
    await login($("#login-username").value.trim(), $("#login-password").value);
    $("#login-password").value = "";
    $("#login-error").textContent = "";
    startApp();
  } catch (err) {
    $("#login-error").textContent = err.message;
  } finally {
    btn.disabled = false;
  }
});

$("#btn-logout").addEventListener("click", () => logout());

$("#btn-change-password").addEventListener("click", async () => {
  const oldPassword = prompt("请输入当前密码：");
  if (!oldPassword) return;
  const newPassword = prompt("请输入新密码（至少 8 位）：");
  if (!newPassword) return;
  try {
    await api("/api/auth/password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }),
    });
    toast("密码已修改，请重新登录");
    logout();
  } catch (err) {
    toast(`修改失败：${err.message}`, true);
  }
});

/* ---------------- 启动 ---------------- */
let appStarted = false;

function startApp() {
  if (appStarted) return;
  appStarted = true;
  checkHealth();
  loadKnowledge();
  loadTemplates();
  setInterval(checkHealth, 60000);
}

async function bootstrap() {
  if (!getToken()) {
    showLogin();
    return;
  }
  try {
    const user = await api("/api/auth/me");
    applyUser(user);
    startApp();
  } catch {
    // api() 已经在 401 时弹出登录框
  }
}

bootstrap();
