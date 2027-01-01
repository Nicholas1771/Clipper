"use strict";
const view = document.getElementById("view");
const TZ = "America/New_York";
const RANGES = [
  ["hour", "Last Hour"], ["today", "Today"], ["7d", "Past 7 Days"],
  ["30d", "Past 30 Days"], ["90d", "Past 90 Days"], ["all", "All Time"],
];
const state = {
  analytics: {
    overview: { period: "today", account: "", creator: "", flow: "" },
    runs: { period: "today", account: "", creator: "", flow: "", group: "" },
    clips: { period: "30d", account: "", creator: "", flow: "" },
    errors: { period: "7d", account: "", creator: "", flow: "", section: "all" },
    costs: { period: "30d", account: "", creator: "", flow: "" },
  },
  sorts: {},
  tablePages: {},
  pageSizes: {},
  table: { name: "", sort: "", direction: "", page: 0, q: "", page_size: 10 },
  admin: null,
};

function el(tag, attributes, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attributes || {})) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== false && value != null) node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat(Infinity).filter((child) => child != null && child !== false));
  return node;
}

async function get(url) {
  const response = await fetch(url);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "Could not load data (" + response.status + ").");
  return result;
}

async function request(url, body, method = "POST") {
  const headers = { "Content-Type": "application/json" };
  if (state.admin && state.admin.authenticated) headers["X-CSRF-Token"] = state.admin.csrf;
  const response = await fetch(url, { method, headers, body: JSON.stringify(body) });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "Request failed (" + response.status + ").");
  return result;
}

async function loadAdminSession() {
  state.admin = await get("/api/admin/session");
}

const money = (value) => value > 0 && value < 0.01 ? "<$0.01" : "$" + Number(value || 0).toFixed(2);
const integer = (value) => Number(value || 0).toLocaleString();
const percent = (value) => value == null ? "—" : Number(value).toFixed(1) + "%";
const pad = (value, length = 2) => String(value).padStart(length, "0");
const when = (value) => {
  if (!value) return "";
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
  }).formatToParts(new Date(value));
  const get = (name) => parts.find((part) => part.type === name)?.value || "";
  return get("year") + get("month") + get("day") + " "
    + get("hour") + get("minute") + get("second") + "."
    + pad(new Date(value).getUTCMilliseconds(), 3);
};
const badge = (value) => el("span", { class: "badge " + value }, String(value || "").replaceAll("_", " "));
const sum = (list, pick) => list.reduce((total, item) => total + (Number(pick(item)) || 0), 0);

function show(title, value) {
  document.getElementById("detail-title").textContent = title;
  document.getElementById("detail-body").textContent =
    typeof value === "object" ? JSON.stringify(value, null, 2) : String(value);
  document.getElementById("detail").showModal();
}

function link(value) {
  return /^https:\/\/(www\.)?(youtube\.com|tiktok\.com|instagram\.com)\//.test(value)
    ? el("a", { href: value, target: "_blank", rel: "noopener noreferrer" }, value) : null;
}

function defaultSort(columns) {
  const keys = columns.map((column) => column[0]);
  return (["time", "published_at", "occurred_at", "account", "creator", "platform"].find((key) => keys.includes(key))
    || keys[0]) + "";
}

function grid(id, columns, rows, empty = "Nothing to show.", limit = Infinity) {
  if (!rows.length) return el("div", { class: "table-wrap" }, el("div", { class: "empty" }, empty));
  const initial = defaultSort(columns);
  const sort = state.sorts[id] === undefined
    ? { key: initial, dir: initial === "account" || initial === "creator" || initial === "platform" ? 1 : -1 }
    : state.sorts[id];
  const sorted = sort ? [...rows].sort((a, b) => {
    const x = a[sort.key] ?? "", y = b[sort.key] ?? "";
    return (typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y))) * sort.dir;
  }) : rows;
  const wrap = el("div", { class: "table-wrap" });
  const container = el("div", { class: "grid-view" }, wrap);
  const pageSize = state.pageSizes[id] || Math.min(10, limit);
  const page = Math.min(state.tablePages[id] || 0, Math.max(0, Math.ceil(sorted.length / pageSize) - 1));
  const draw = () => container.replaceWith(grid(id, columns, rows, empty, limit));
  const head = columns.map(([key, label, options = {}]) => el("th", {
    class: options.num ? "num" : "",
    onclick: () => {
      if (!sort || sort.key !== key) state.sorts[id] = { key, dir: key === "time" || options.num ? -1 : 1 };
      else if (sort.dir < 0) state.sorts[id] = { key, dir: 1 };
      else state.sorts[id] = null;
      state.tablePages[id] = 0;
      draw();
    },
  }, label + (sort && sort.key === key ? (sort.dir > 0 ? " ▲" : " ▼") : "")));
  const visible = sorted.slice(page * pageSize, Math.min(page * pageSize + pageSize, limit));
  const body = visible.map((row) => el("tr", {}, columns.map(([key, , options = {}]) => {
    const value = row[key];
    const content = options.render ? options.render(value, row) : String(value ?? "");
    return el("td", { class: options.num ? "num" : "" }, content);
  })));
  const pages = Math.max(1, Math.ceil(Math.min(sorted.length, limit) / pageSize));
  const footer = el("div", { class: "pager" },
    select("Rows per page", String(pageSize), [10, 20, 50, 100]
      .filter((size) => size <= limit)
      .map((size) => [String(size), String(size)]),
    (value) => { state.pageSizes[id] = Number(value); state.tablePages[id] = 0; draw(); }),
    el("button", { type: "button", disabled: page === 0,
      onclick: () => { state.tablePages[id] = page - 1; draw(); } }, "Previous"),
    "Page " + (page + 1) + " of " + pages,
    el("button", { type: "button", disabled: page + 1 >= pages,
      onclick: () => { state.tablePages[id] = page + 1; draw(); } }, "Next"));
  container.append(footer);
  wrap.append(el("table", {}, el("thead", {}, el("tr", {}, head)), el("tbody", {}, body)));
  return container;
}

const text = (value) => {
  const shown = typeof value === "object" ? JSON.stringify(value, null, 2) : String(value ?? "");
  if (shown.length <= 72) return link(shown) || shown;
  return el("span", { title: "Click to read", onclick: () => show("Detail", shown), class: "muted" }, shown.slice(0, 72) + "…");
};

function card(label, value, sub = "") {
  return el("div", { class: "card" }, el("div", { class: "label" }, label),
    el("div", { class: "value" }, value), el("div", { class: "sub" }, sub));
}

function select(label, value, options, change) {
  return el("select", { "aria-label": label, onchange: (event) => change(event.target.value) },
    options.map(([key, name]) => el("option", { value: key, selected: key === value }, name)));
}

function apiQuery(path, filters) {
  const query = new URLSearchParams();
  for (const key of ["period", "account", "creator", "flow"]) {
    if (filters[key]) query.set(key, filters[key]);
  }
  return path + "?" + query;
}

function analyticsFilters(name, options, extra = []) {
  const current = state.analytics[name];
  const update = (key) => (value) => { current[key] = value; render(); };
  let accountFlows = options.flows.filter((flow) =>
    !current.account || flow.account === current.account);
  if (current.creator && !accountFlows.some((flow) => flow.creator === current.creator)) current.creator = "";
  const relationshipFlows = accountFlows.filter((flow) =>
    (!current.creator || flow.creator === current.creator));
  const validCreatorIds = new Set(relationshipFlows.map((flow) => flow.creator));
  const validAccountIds = new Set(
    options.flows.filter((flow) => !current.creator || flow.creator === current.creator)
      .map((flow) => flow.account),
  );
  const creators = options.creators.filter((creator) =>
    (!current.account || validCreatorIds.has(creator.creator)));
  const accounts = options.accounts.filter((account) =>
    (!current.creator || validAccountIds.has(account.account)));
  if (current.flow && !options.flows.some((flow) =>
    flow.flow === current.flow
    && (!current.account || flow.account === current.account)
    && (!current.creator || flow.creator === current.creator))) current.flow = "";
  return el("div", { class: "filter-panel" },
    el("div", { class: "filter-group timeframe-group" }, el("strong", {}, "Timeframe"),
      el("div", { class: "timeframe-buttons" }, ...RANGES.map(([key, label]) => el("button", {
        type: "button", class: key === current.period ? "active" : "", onclick: () => update("period")(key),
      }, label))),
      el("div", { class: "timeframe-mobile" },
        select("Timeframe", current.period, RANGES, update("period")))),
    el("div", { class: "filter-group stats-group" }, el("strong", {}, "Stats"),
      select("Account", current.account, [["", "All Accounts"],
        ...accounts.map((item) => [item.account, item.account])], update("account")),
      select("Creator", current.creator, [["", "All Creators"],
        ...creators.map((item) => [item.creator, item.creator + " · " + item.name])], update("creator")),
      select("Flow", current.flow, [["", "All Flows"],
        ...relationshipFlows.map((item) => [item.flow, item.flow])], update("flow")),
      ...extra));
}

function chart(rows, series, format, title = "Trend") {
  const max = Math.max(1, ...rows.flatMap((row) => series.map((item) => Number(row[item[0]]) || 0)));
  const label = (row) => row.label || row.day || row.bucket;
  const bars = rows.map((row) => {
    const details = label(row) + "\n" + series.map((s) => s[1] + ": " + format(row[s[0]] || 0)).join("\n");
    const bar = el("button", { type: "button", class: "bar", "aria-label": details }, series.map(([key, , colour]) => {
      const part = el("span", { class: colour });
      part.style.height = ((row[key] || 0) / max) * 100 + "%";
      return part;
    }));
    const tip = el("span", { class: "chart-tooltip", role: "tooltip" }, details);
    bar.append(tip);
    bar.addEventListener("click", () => {
      document.querySelectorAll(".bar.selected").forEach((item) => item.classList.remove("selected"));
      bar.classList.add("selected");
    });
    bar.addEventListener("keydown", (event) => {
      if (event.key === "Escape") bar.classList.remove("selected");
    });
    return bar;
  });
  const scale = [max, Math.round(max / 2), 0];
  return el("div", { class: "chart-shell" }, el("h3", {}, title),
    el("div", { class: "chart-y" }, scale.map((value) => el("span", {}, format(value)))),
    el("div", { class: "chart-y-title" }, format === money ? "CAD" : "Count"),
    el("div", { class: "chart" }, bars),
    el("div", { class: "chart-x-label" }, label(rows[0] || {}) + " → " + label(rows.at(-1) || {})),
    el("div", { class: "legend" }, series.map(([, label, colour]) =>
      el("span", {}, el("i", { class: colour }), label))));
}

async function overview() {
  const info = await get(apiQuery("/api/overview", state.analytics.overview));
  const summary = info.summary;
  return [
    el("h2", {}, "Overview"), analyticsFilters("overview", info.filters),
    el("div", { class: "cards" },
      card("Scheduled Posts", integer(summary.scheduled), "Posts planned or completed in this range"),
      card("Successful Posts", integer(summary.successful), "Published"),
      card("Missed Posts", integer(summary.missed), "Failed, uncertain, or skipped"),
      card("Source Requests", integer(summary.source_requests), "TikTok provider requests"),
      card("Source Cost", money(summary.source_cost), "CAD"),
      card("AI Requests", integer(summary.ai_requests), "Gemini calls"),
      card("AI Cost", money(summary.ai_cost), "CAD")),
    el("h2", {}, "Graphs"),
    el("div", { class: "grid" },
      chart(info.graphs.posts, [
        ["scheduled", "Scheduled", "c3"], ["successful", "Successful", "c2"], ["missed", "Missed", "c-bad"],
      ], integer, "Posts · " + info.graphs.resolution + " resolution"),
      chart(info.graphs.requests, [
        ["source_success", "Successful", "c1"], ["source_failed", "Failed", "c-bad"],
      ], integer, "Source Requests · " + info.graphs.resolution + " resolution"),
      chart(info.graphs.requests, [
        ["ai_success", "Successful", "c2"], ["ai_failed", "Failed", "c-warn"],
      ], integer, "AI Requests · " + info.graphs.resolution + " resolution")),
    el("div", { class: "grid" },
      el("div", {}, el("h2", {}, "Upcoming Runs"), grid("overview-upcoming", [
        ["time", "Time", { render: when }], ["account", "Account"], ["creator", "Creator"],
        ["platform", "Platform"], ["stage", "Stage", { render: badge }],
      ], info.upcoming, "No upcoming runs.")),
      el("div", {}, el("h2", {}, "Accounts"), grid("overview-accounts", [
        ["account", "Account"], ["instagram", "Instagram"], ["youtube", "YouTube"],
        ["status", "Status", { render: badge }],
      ], info.accounts))),
    el("h2", {}, "Cached Clips"), grid("overview-cache", [
      ["account", "Account"], ["flow_name", "Flow"], ["creator", "Creator"], ["clips", "Clips", { num: true }],
      ["updated_at", "Updated", { render: when }],
    ], info.caches),
  ];
}

async function runs() {
  const [all, info] = await Promise.all([
    get(apiQuery("/api/runs", state.analytics.runs)),
    get(apiQuery("/api/overview", state.analytics.runs)),
  ]);
  const filter = state.analytics.runs;
  const matching = all.filter((run) => run.group !== "upcoming");
  const pivot = new Map();
  for (const run of matching) {
    const key = [run.account, run.creator || run.creator_id, run.platform].join("|");
    if (!pivot.has(key)) pivot.set(key, {
      account: run.account, creator: run.creator || run.creator_id, platform: run.platform,
      total: 0, published: 0, failed: 0, skipped: 0, upcoming: 0, source_requests: 0, api_requests: 0,
    });
    const row = pivot.get(key);
    row.total += 1;
    row[run.group] += 1;
    row.source_requests += Number(run.source_requests || 0);
    row.api_requests += Number(run.api_requests || 0);
  }
  const groups = [...pivot.values()].map((row) => ({
    ...row, success: row.published + row.failed ? 100 * row.published / (row.published + row.failed) : null,
  }));
  return [
    el("h2", {}, "Runs"), analyticsFilters("runs", info.filters),
    el("h2", {}, "Upcoming Runs"), grid("runs-upcoming", [
      ["time", "Time", { render: when }], ["account", "Account"], ["creator", "Creator"], ["platform", "Platform"],
      ["stage", "Stage", { render: badge }],
    ], info.upcoming, "No upcoming runs."),
    el("h2", {}, "Summary"), grid("runs-pivot", [
      ["account", "Account"], ["creator", "Creator"], ["platform", "Platform"],
      ["total", "Total", { num: true }], ["published", "Published", { num: true }],
      ["failed", "Failed", { num: true }], ["skipped", "Skipped", { num: true }],
      ["upcoming", "Upcoming", { num: true }], ["source_requests", "Source Requests", { num: true }],
      ["api_requests", "API Requests", { num: true }],
      ["success", "Success", { num: true, render: percent }],
    ], groups),
    el("h2", {}, "Runs"), grid("runs", [
      ["time", "Time", { render: when }], ["account", "Account"], ["creator", "Creator"], ["platform", "Platform"],
      ["stage", "Stage", { render: badge }], ["source_requests", "Source Requests", { num: true }],
      ["api_requests", "API Requests", { num: true }],
      ["sourced_from_cache", "From Cache", { render: (value) => value ? "Yes" : "No" }],
      ["post_url", "Post URL", { render: (value) => link(value) || "" }],
      ["detail", "Detail", { render: text }],
    ], matching.filter((run) => run.stage !== "published" && !["pending"].includes(run.stage)).concat(
      matching.filter((run) => run.stage === "published")
    ), "No runs match these filters.", 1000),
    el("h2", {}, "Missed Runs"), grid("missed-runs", [
      ["time", "Time", { render: when }], ["account", "Account"], ["creator", "Creator"], ["platform", "Platform"],
      ["stage", "Stage", { render: badge }], ["detail", "Reason", { render: text }],
    ], matching.filter((run) => ["failed", "publish_uncertain", "skipped"].includes(run.stage)),
    "No missed runs in this range.", 1000),
  ];
}

async function clips() {
  const [rows, info] = await Promise.all([
    get(apiQuery("/api/clips", state.analytics.clips)),
    get(apiQuery("/api/overview", state.analytics.clips)),
  ]);
  return [
    el("h2", {}, "Top Clips"), analyticsFilters("clips", info.filters),
    el("p", { class: "muted" }, "Ranked by the most recent view count recorded for each published clip."),
    grid("clips", [
      ["views", "Views", { num: true, render: integer }],
      ["flow", "Flow"], ["account", "Account"], ["creator", "Creator"], ["platform", "Platform"],
      ["clip_id", "Clip"], ["post_url", "Post", { render: (value) => link(value) || "" }],
      ["published_at", "Published", { render: when }], ["checked_at", "Views Checked", { render: when }],
    ], rows, "No posts with a recorded view count match these filters."),
  ];
}

async function errors() {
  const [result, info] = await Promise.all([
    get(apiQuery("/api/errors", state.analytics.errors)),
    get(apiQuery("/api/overview", state.analytics.errors)),
  ]);
  const current = state.analytics.errors;
  const labels = { runs: "Runs", airflow: "Airflow", schedule: "Schedule", ai: "AI", search: "Search" };
  const section = current.section === "all" ? null : current.section;
  const tabs = el("div", { class: "tabs" },
    select("Error Group", current.section, [["all", "All Error Groups"],
      ...Object.keys(labels).map((key) => [key, labels[key] + " (" + result.counts[key] + ")"])],
    (value) => { current.section = value; render(); }));
  const content = [];
  for (const [key, label] of Object.entries(labels)) {
    if (section && section !== key) continue;
    content.push(el("section", { class: "stack" }, el("div", { class: "section-head" },
      el("h2", {}, label + " Errors"), el("span", { class: "badge" }, String(result.counts[key]))),
    grid("errors-" + key, [
      ["time", "Time", { render: when }], ["account", "Account"], ["creator", "Creator"],
      ["platform", "Platform"], ["stage", "Stage"], ["run_id", "Run"],
      ["error", "Error", { render: text }],
    ], result.sections[key], "No " + label.toLowerCase() + " errors in this range.", 500)));
  }
  return [
    el("h2", {}, "Errors"), analyticsFilters("errors", info.filters),
    el("div", { class: "error-summary cards" },
      ...Object.entries(labels).map(([key, label]) => card(label, integer(result.counts[key]), "Detected errors"))),
    tabs, ...content,
  ];
}

async function costs() {
  const [data, info] = await Promise.all([
    get(apiQuery("/api/admin/costs", state.analytics.costs)),
    get(apiQuery("/api/overview", state.analytics.costs)),
  ]);
  const totals = data.totals;
  return [
    el("h2", {}, "Costs and Request Analytics"), analyticsFilters("costs", info.filters),
    el("div", { class: "cards" },
      card("Total", money(totals.total), "CAD · AI + source + estimated hosting"),
      card("AI", money(totals.ai), integer(totals.ai_requests) + " requests"),
      card("Source", money(totals.search), integer(totals.source_requests) + " request units"),
      card("API Calls", integer(totals.api_requests), "AI calls + source call records"),
      card("AWS", money(totals.hosting), "Estimated, before credits")),
    el("div", { class: "grid" },
      el("div", {}, el("h2", {}, "Cost by Account / Creator"),
        grid("cost-groups", [
          ["account", "Account"], ["creator", "Creator"], ["ai_requests", "AI Calls", { num: true }],
          ["source_requests", "Source Units", { num: true }], ["ai_cost", "AI", { num: true, render: money }],
          ["source_cost", "Source", { num: true, render: money }],
          ["total", "Total", { num: true, render: money }],
        ], data.groups, "No costs in this period.")),
      el("div", {}, el("h2", {}, "Daily Spend"),
        chart(data.daily, [["ai", "AI", "c1"], ["search", "Search", "c2"]], money))),
    el("h2", {}, "AI by Model, Task and Flow"),
    grid("cost-models", [
      ["account", "Account"], ["creator", "Creator"], ["model", "Model"], ["stage", "Task"],
      ["requests", "Requests", { num: true }], ["cost", "Cost", { num: true, render: money }],
      ["prompt_tokens", "Prompt Tokens", { num: true, render: integer }],
      ["output_tokens", "Output Tokens", { num: true, render: integer }],
      ["thought_tokens", "Thought Tokens", { num: true, render: integer }],
      ["cached_tokens", "Cached Tokens", { num: true, render: integer }],
      ["estimated", "Estimated", { num: true }], ["refused", "Refused", { num: true }],
      ["failed", "Failed", { num: true }],
    ], data.ai_models, "No AI requests in this period."),
    el("h2", {}, "AI Request Detail"),
    grid("ai-requests", [
      ["time", "Time", { render: when }], ["account", "Account"], ["creator", "Creator"],
      ["stage", "Task"], ["requested_model", "Requested Model"], ["actual_model", "Actual Model"],
      ["finish_reason", "Finish"], ["unknown_reason", "Status"],
      ["cost_cad", "Cost", { num: true, render: money }],
      ["estimated", "Estimated", { render: (value) => value ? "Yes" : "No" }],
      ["usage", "Token Usage", { render: (value) => text(value) }],
    ], data.ai_requests, "No AI request detail.", 1000),
    el("h2", {}, "Source Request Detail"),
    grid("source-requests", [
      ["time", "Time", { render: when }], ["account", "Account"], ["creator", "Creator"],
      ["run_id", "Run"], ["source_requests", "Request Units", { num: true }],
      ["cad_per_1000", "CAD / 1,000", { num: true, render: (value) => money(value) }],
      ["cost_cad", "Cost", { num: true, render: money }],
    ], data.source_requests, "No source requests.", 1000),
    el("p", { class: "muted" }, integer(totals.estimated) +
      " AI calls were estimated because the provider returned no directly usable price. "
      + (data.detail_truncated.ai || data.detail_truncated.source
        ? "Request detail is capped at the newest 1,000 rows per source." : "")),
  ];
}

async function tables(tableName = "") {
  const full = Boolean(state.admin && state.admin.authenticated);
  const list = await get(full ? "/api/admin/tables" : "/api/tables");
  const current = state.table;
  if (tableName) current.name = tableName;
  if (!list.some((item) => item.name === current.name)) {
    current.name = list.some((item) => item.name === "clip") ? "clip" : list[0].name;
  }
  const query = new URLSearchParams({
    name: current.name, sort: current.sort, direction: current.direction,
    page: current.page, q: current.q, page_size: current.page_size,
  });
  const result = await get((full ? "/api/admin/table?" : "/api/table?") + query);
  const options = list.map((item) => [item.name, item.name + " (" + integer(item.rows) + ")"]);
  const picker = select("Table", current.name, options, (name) => {
    Object.assign(current, { name, sort: "", direction: "", page: 0, q: "" });
    render();
  });
  const head = result.columns.map((column) => el("th", {
    onclick: () => {
      if (result.sort === column && result.direction === "asc") {
        current.sort = "none";
        current.direction = "";
      } else {
        current.direction = result.sort === column ? "asc" : "desc";
        current.sort = column;
      }
      current.page = 0;
      render();
    },
  }, column + (result.sort === column ? (result.direction === "asc" ? " ▲" : " ▼") : "")));
  const body = result.rows.map((row) => el("tr", {}, result.columns.map((column) => {
    const value = row[column];
    if (value === null) return el("td", { class: "muted" }, "—");
    const isTime = /(_at|_date|datetime)$/.test(column) && /^\d{4}-\d{2}-\d{2}/.test(String(value));
    const shown = isTime ? when(value) : typeof value === "object" ? JSON.stringify(value) : String(value);
    return el("td", { class: "long", title: "Click for the full value",
      onclick: () => show(column, value) }, shown.slice(0, 120));
  })));
  const pages = Math.max(1, Math.ceil(result.total / result.page_size));
  const turn = (step) => () => { current.page += step; render(); };
  return [
    full ? el("div", { class: "notice" }, "Authenticated full-state view. Values are shown without public redaction.") : null,
    el("div", { class: "state-mobile-picker" }, el("label", {}, "Table", picker)),
    el("form", { class: "filters", onsubmit: (event) => {
      event.preventDefault();
      current.q = event.target.elements.q.value;
      current.page = 0;
      render();
    } },
    el("input", { name: "q", type: "search", placeholder: "Search " + current.name, value: current.q, maxlength: "100" }),
    el("button", { type: "submit" }, "Search"),
    el("span", { class: "muted" }, integer(result.total) + " rows")),
    el("div", { class: "table-wrap" }, el("table", {}, el("thead", {}, el("tr", {}, head)),
      el("tbody", {}, body)), result.rows.length ? null : el("div", { class: "empty" }, "No rows.")),
    el("div", { class: "pager" },
      select("Rows per page", String(current.page_size),
        [10, 20, 50, 100].map((size) => [String(size), String(size)]),
        (value) => { current.page_size = Number(value); current.page = 0; render(); }),
      el("button", { type: "button", disabled: current.page === 0, onclick: turn(-1) }, "Previous"),
      "Page " + (current.page + 1) + " of " + pages,
      el("button", { type: "button", disabled: current.page + 1 >= pages, onclick: turn(1) }, "Next")),
  ];
}

function choiceOptions(specification) {
  return specification.choices.map((choice) => typeof choice === "string"
    ? [choice, choice] : [choice.value, choice.label]);
}

function inputType(specification) {
  if (["secret"].includes(specification.type)) return "password";
  if (["integer", "number"].includes(specification.type)) return "number";
  if (specification.type === "email?") return "email";
  return "text";
}

function formValue(specification, input) {
  const type = specification.type;
  if (type === "boolean") return input.checked;
  if (type === "text[]") return String(input.value || "").split(",").map((item) => item.trim()).filter(Boolean);
  if (type === "email[]") return String(input.value || "").split(",").map((item) => item.trim()).filter(Boolean);
  if (type === "integer" || type === "number") return Number(input.value);
  if (type === "choice" || type === "account" || type === "creator") return input.value;
  if (type.endsWith("?")) return input.value || null;
  return input.value;
}

async function uploadValue(input) {
  if (!input.files || !input.files.length) return null;
  const file = input.files[0];
  if (file.size > 8 * 1024 * 1024) throw new Error(file.name + " is larger than 8 MiB.");
  const content = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1]);
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
  return { name: file.name, type: file.type, content };
}

function editor(kind, schema, record, existing, configuration, title = "") {
  const values = Object.assign({}, record);
  const inputs = {};
  const form = el("form", { class: "editor" });
  const groups = new Map();

  if (kind === "creator") {
    const derived = !existing || [
      values.streamer_name, values.streamer_hashtag, values.keyword_filter,
      ...(values.source_hashtags || []),
    ].every((value) => !value || value === values.creator_id);
    const sync = el("input", { type: "checkbox", checked: derived });
    const syncLabel = el("label", { class: "wide sync-option" }, sync,
      el("span", {}, "Use creator ID for name, hashtag, and keyword filter"));
    const apply = () => {
      if (!sync.checked) return;
      for (const [target, transform] of [
        ["streamer_name", (value) => value], ["streamer_hashtag", (value) => value],
        ["source_hashtags", (value) => value], ["keyword_filter", (value) => value],
      ]) {
        if (inputs[target]) inputs[target].value = transform(inputs.creator_id.value);
      }
    };
    form.addEventListener("input", (event) => {
      if (event.target === inputs.creator_id) apply();
    });
    sync.addEventListener("change", apply);
    form.append(syncLabel);
    form._creatorSync = sync;
  }

  for (const [fieldName, specification] of Object.entries(schema)) {
    const group = groups.get(specification.group) || el("fieldset", { class: "form-group" },
      el("legend", {}, specification.group));
    groups.set(specification.group, group);
    let input;
    if (specification.type === "boolean") {
      input = el("input", { type: "checkbox", checked: Boolean(values[fieldName]) });
    } else if (specification.type === "file") {
      input = el("input", {
        type: "file",
        accept: fieldName === "instagram_cover_upload" ? "image/jpeg" : "image/png,image/jpeg",
      });
    } else if (specification.type === "textarea") {
      input = el("textarea", { rows: "6", maxlength: "2200" }, values[fieldName] || "");
    } else if (specification.choices) {
      input = select(specification.label, values[fieldName] ?? specification.choices[0].value,
        choiceOptions(specification),
        (value) => { inputs[fieldName].value = value; });
    } else if (specification.type === "account" || specification.type === "creator") {
      const list = specification.type === "account" ? configuration.accounts : configuration.creators;
      const id = specification.type + "_id";
      const options = [[ "", "Select " + specification.type ], ...list.map((item) => [item[id], item[id]])];
      input = select(specification.label, values[fieldName] || "", options, (value) => { inputs[fieldName].value = value; });
    } else {
      const isArray = specification.type === "text[]" || specification.type === "email[]";
      const value = isArray ? (values[fieldName] || []).join(", ") : values[fieldName] ?? "";
      input = el("input", {
        type: inputType(specification),
        value: existing && specification.type === "secret" ? "" : value,
        step: specification.type === "number" ? "any" : specification.type === "integer" ? "1" : null,
        disabled: existing && fieldName.endsWith("_id"),
        required: Boolean(specification.required),
      });
    }
    inputs[fieldName] = input;
    const label = el("label", { class: specification.type === "boolean" ? "check-label" : "" },
      el("span", {}, specification.label,
        specification.required ? el("span", { class: "required", "aria-label": "required" }, " *") : null),
      input,
      specification.help ? el("small", {}, specification.help) : null);
    group.append(label);
  }
  if (kind === "flow") {
    const buckets = { base: [], instagram: [], youtube: [] };
    for (const group of groups.values()) {
      const name = group.querySelector("legend").textContent;
      if (name.startsWith("Instagram")) buckets.instagram.push(group);
      else if (name.startsWith("YouTube")) buckets.youtube.push(group);
      else buckets.base.push(group);
    }
    buckets.base.forEach((group) => form.append(group));
    for (const [name, platformGroups] of [["Instagram", buckets.instagram], ["YouTube", buckets.youtube]]) {
      if (!platformGroups.length) continue;
      form.append(el("details", { class: "platform-section" },
        el("summary", {}, name + " Configuration"), ...platformGroups));
    }
  } else {
    groups.forEach((group) => form.append(group));
  }

  const updateConditionalGroups = () => {
    for (const fieldset of form.querySelectorAll("fieldset")) {
      const legend = fieldset.querySelector("legend").textContent;
      const disabled = (
        legend === "Flow" && inputs.enabled && !inputs.enabled.checked
        || legend === "Instagram" && inputs.enabled && (!inputs.enabled.checked || !inputs.instagram_enabled.checked)
        || legend === "Instagram Window" && inputs.enabled && (!inputs.enabled.checked || !inputs.instagram_enabled.checked)
        || legend === "Instagram Custom Caption" && (
          inputs.generate_caption_ai?.checked || !inputs.enabled?.checked || !inputs.instagram_enabled?.checked
        )
        || legend === "YouTube" && inputs.enabled && (!inputs.enabled.checked || !inputs.youtube_enabled.checked)
        || legend === "YouTube Window" && inputs.enabled && (!inputs.enabled.checked || !inputs.youtube_enabled.checked)
        || legend === "YouTube Source" && (
          !inputs.enabled?.checked || !inputs.youtube_enabled?.checked
          || inputs.youtube_source_mode?.value !== "instagram_top"
        )
      );
      fieldset.classList.toggle("disabled-group", disabled);
      for (const control of fieldset.querySelectorAll("input, select, textarea")) {
        const enablingControl = control === inputs.enabled
          || control === inputs.flow_name
          || control === inputs.account_id
          || control === inputs.creator_id
          || control === inputs.instagram_enabled
          || control === inputs.youtube_enabled
          || control === inputs.generate_caption_ai
          || control === inputs.youtube_source_mode;
        if (!enablingControl) control.disabled = disabled || (
          existing && control === inputs.account_id
        ) || (existing && control === inputs.creator_id) || (existing && control === inputs.flow_name)
          || (kind === "creator" && form._creatorSync?.checked
            && ["streamer_name", "streamer_hashtag", "source_hashtags", "keyword_filter"]
              .includes(Object.keys(inputs).find((key) => inputs[key] === control)));
      }
    }
  };
  form.addEventListener("change", updateConditionalGroups);
  form.addEventListener("change", updateConditionalGroups);
  queueMicrotask(updateConditionalGroups);

  const error = el("p", { class: "error" }, "");
  const actions = el("div", { class: "form-actions" },
    el("button", { type: "submit", class: "active" }, existing ? "Save" : "Add"));
  if (existing && ["account", "creator", "flow"].includes(kind)) {
    actions.append(el("button", { type: "button", class: "danger", onclick: async () => {
      if (!confirm("Delete " + kind + "? This will fail if dependencies still exist.")) return;
      try {
        await request("/api/admin/" + kind + "/delete", {
          account_id: record.account_id, creator_id: record.creator_id, flow_name: record.flow_name,
        });
        await render();
      } catch (caught) {
        error.textContent = caught.message;
      }
    } }, "Delete"));
  }
  form.append(error, actions);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    error.textContent = "";
    try {
      const payload = {};
      for (const [fieldName, specification] of Object.entries(schema)) {
        payload[fieldName] = specification.type === "file"
          ? await uploadValue(inputs[fieldName])
          : formValue(specification, inputs[fieldName]);
      }
      if (existing) {
        if (kind === "account") payload.account_id = record.account_id;
        if (kind === "creator") payload.creator_id = record.creator_id;
        if (kind === "flow") {
          payload.account_id = record.account_id;
          payload.creator_id = record.creator_id;
          payload.flow_name = record.flow_name;
        }
      }
      await request("/api/admin/" + kind, payload);
      show(kind === "settings" ? "App Settings" : title || kind, "Saved.");
      await render();
    } catch (caught) {
      error.textContent = caught.message;
    }
  });
  return form;
}

function selectedRecord(kind, records) {
  const key = kind === "flow" ? (item) => item.account_id + "/" + item.flow_name
    : kind === "creator" ? (item) => item.creator_id : (item) => item.account_id;
  const stateKey = "admin-" + kind;
  const current = state[stateKey] || key(records[0] || {});
  state[stateKey] = current;
  const chosen = records.find((item) => key(item) === current) || records[0];
  const picker = records.length
    ? el("div", { class: "edit-picker" }, el("label", {}, "Choose " + kind + " to edit",
      select(kind + " to edit", key(chosen || {}), records.map((item) => [key(item), key(item)]),
        (value) => { state[stateKey] = value; render(); })))
    : null;
  return { chosen, picker };
}

function bulkCreator(configuration) {
  const files = el("input", { type: "file", multiple: true, accept: "image/png,image/jpeg" });
  const error = el("p", { class: "error" }, "");
  return el("details", { class: "bulk-creator" }, el("summary", {}, "Bulk Create Creators"),
    el("p", { class: "muted" },
      "Select PNG or JPEG branding images up to 8 MiB. The filename stem becomes the internal creator ID and is normalized to lowercase letters, digits, hyphens, or underscores. "
      + "For consistent names use files like blueface.png or nevaeh_akira.jpg. The filename supplies creator name, streamer hashtag, and source hashtag."),
    files,
    error,
    el("button", { type: "button", onclick: async () => {
      error.textContent = "";
      try {
        if (!files.files.length) throw new Error("Choose at least one branding image.");
        const items = [];
        for (const file of files.files) {
          const id = file.name.replace(/\.[^.]+$/, "").toLowerCase().replace(/[^a-z0-9_-]+/g, "-");
          if (!id) throw new Error("A file name could not be converted to a creator ID.");
          const content = await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result).split(",", 2)[1]);
            reader.onerror = reject;
            reader.readAsDataURL(file);
          });
          items.push({
            creator_id: id, streamer_name: id, streamer_hashtag: id,
            source_hashtags: [id], keyword_filter: id,
            require_source_kick_branding: true, kick_branding_path: null,
            kick_branding_upload: { name: file.name, type: file.type, content },
          });
        }
        await request("/api/admin/creators/bulk", { creators: items });
        show("Bulk Creators", items.length + " creator(s) created.");
        await render();
      } catch (caught) {
        error.textContent = caught.message;
      }
    } }, "Create Creators"));
}

const ACCOUNT_DEFAULT = {
  account_id: "", owner_name: "", enabled: false, instagram_enabled: false, youtube_enabled: false,
  instagram_account_name: "", youtube_account_name: "", facebook_app_id: "", youtube_client_id: "",
  facebook_app_secret: "", youtube_client_secret: "",
  instagram_user_id: "", instagram_page_id: "", instagram_access_token: "",
  youtube_refresh_token: "", alert_email_to: "",
};
const CREATOR_DEFAULT = {
  creator_id: "", streamer_name: "", streamer_hashtag: "", source_hashtags: [],
  keyword_filter: "", require_source_kick_branding: true, kick_branding_path: null,
};
const FLOW_DEFAULT = {
  flow_name: "", account_id: "", creator_id: "", enabled: false, caption_prefix: null,
  instagram_enabled: false, instagram_min_posts_per_day: 0,
  instagram_posts_per_day: 0, instagram_start_hour: 10, instagram_end_hour: 22,
  youtube_enabled: false, youtube_min_posts_per_day: 0, youtube_posts_per_day: 0,
  youtube_start_hour: 8, youtube_end_hour: 20, min_gap_minutes: 60,
  lookback_hours: 48, minimum_view_count: 1000, youtube_source_mode: "shared",
  youtube_source_days: 7, youtube_category_id: "24", instagram_caption_text: "",
  generate_caption_ai: true,
  instagram_caption_file: null, instagram_cover_image: null, alert_cc_emails: [],
};

async function adminView(section = "accounts") {
  if (!state.admin || !state.admin.authenticated) {
    const username = el("input", { name: "username", autocomplete: "username", required: true });
    const password = el("input", { name: "password", type: "password", autocomplete: "current-password", required: true });
    const error = el("p", { class: "error" }, "");
    return [el("div", { class: "login" },
      el("h2", {}, "Admin Sign In"),
      el("p", { class: "muted" }, "The public dashboard remains read-only. Admin credentials are held in SSM."),
      el("form", { onsubmit: async (event) => {
        event.preventDefault();
        try {
          state.admin = await request("/api/admin/login", { username: username.value, password: password.value });
          password.value = "";
          await render();
        } catch (caught) { error.textContent = caught.message; }
      } }, el("label", {}, "Username", username), el("label", {}, "Password", password), error,
      el("button", { type: "submit", class: "active" }, "Sign In")))];
  }
  const configuration = await get("/api/admin/config");
  let content;
  if (["accounts", "creators", "flows"].includes(section)) {
    const kind = section.slice(0, -1);
    const records = configuration[section];
    const selected = selectedRecord(kind, records);
    const defaults = kind === "account" ? ACCOUNT_DEFAULT : kind === "creator" ? CREATOR_DEFAULT : FLOW_DEFAULT;
    content = [
      adminSummary(section, records),
      adminList(kind, records),
      el("details", { class: "add-panel" }, el("summary", {}, "Add " + kind[0].toUpperCase() + kind.slice(1)),
        editor(kind, configuration.schema[kind], defaults, false, configuration)),
      kind === "creator" ? bulkCreator(configuration) : null,
      el("details", { class: "edit-panel" }, el("summary", {}, "Edit " + kind[0].toUpperCase() + kind.slice(1)),
        selected.picker,
        selected.chosen ? editor(
          kind, configuration.schema[kind], selected.chosen, true, configuration,
          "Edit " + (kind === "flow" ? selected.chosen.flow_name
            : selected.chosen.account_id || selected.chosen.creator_id),
        ) : el("p", { class: "muted" }, "No " + kind + " records exist yet.")),
    ];
  } else if (section === "settings") {
    content = [
      adminSummary("settings", configuration.schema.settings),
      el("details", { class: "edit-panel" }, el("summary", {}, "Edit App Settings"),
        editor("settings", configuration.schema.settings, configuration.settings, true, configuration)),
    ];
  } else if (section === "state") {
    content = await tables();
  } else if (section === "audit") {
    content = await tables("admin_audit");
  } else if (section === "costs") {
    content = await costs();
  } else {
    throw new Error("Unknown admin page.");
  }
  return [
    el("div", { class: "admin-head" },
      el("h2", {}, section === "settings" ? "App Settings" : section[0].toUpperCase() + section.slice(1)),
      el("button", { type: "button", onclick: async () => {
        await request("/api/admin/logout", {});
        state.admin = { authenticated: false, csrf: "", username: "" };
        render();
      } }, "Sign Out")),
    ...content,
  ];
}

const VIEWS = {
  overview, runs, clips, errors,
  admin: () => adminView("accounts"),
  "admin/accounts": () => adminView("accounts"),
  "admin/creators": () => adminView("creators"),
  "admin/flows": () => adminView("flows"),
  "admin/state": () => adminView("state"),
  "admin/costs": () => adminView("costs"),
  "admin/audit": () => adminView("audit"),
  "admin/settings": () => adminView("settings"),
};
let generation = 0;

async function render() {
  const name = VIEWS[location.hash.slice(1)] ? location.hash.slice(1) : "overview";
  for (const anchor of document.querySelectorAll("#nav a")) {
    anchor.classList.toggle("active", anchor.hash === "#" + name);
  }
  document.querySelector(".admin-menu").classList.toggle("active", name.startsWith("admin"));
  if (location.hash.startsWith("#admin/")) document.querySelector(".admin-menu").open = false;
  const mine = ++generation;
  try {
    const content = await VIEWS[name]();
    if (mine !== generation) return;
    const scroll = window.scrollY;
    view.replaceChildren(...content.filter(Boolean));
    window.scrollTo(0, scroll);
    document.getElementById("updated").textContent = "Updated " + when(Date.now()) + " ET";
  } catch (error) {
    if (mine === generation) view.replaceChildren(el("p", { class: "error" }, error.message));
  }
}

function adminSummary(section, records) {
  const items = Array.isArray(records) ? records : Object.values(records || {});
  const enabled = items.filter((item) => item.enabled !== false && item.status !== "disabled").length;
  const cards = [
    card(section === "settings" ? "Config Sections" : section[0].toUpperCase() + section.slice(1), integer(items.length),
      "Current records"),
  ];
  if (Array.isArray(records)) cards.push(card("Enabled", integer(enabled), "Available for use"));
  return el("div", { class: "cards admin-summary" }, cards);
}

function adminList(kind, records) {
  const columns = kind === "account"
    ? [["account_id", "Account"], ["owner_name", "Owner"], ["enabled", "Enabled",
      { render: (value) => value ? "Yes" : "No" }], ["instagram_account_name", "Instagram"],
      ["youtube_account_name", "YouTube"], ["alert_email_to", "Alert Email"]]
    : kind === "creator"
      ? [["creator_id", "Creator"], ["streamer_name", "Name"], ["streamer_hashtag", "Post Hashtag"],
        ["source_hashtags", "Search Hashtags", { render: (value) => (value || []).join(", ") }],
        ["require_source_kick_branding", "Branding Required", { render: (value) => value ? "Yes" : "No" }]]
      : [["flow_name", "Flow"], ["account_id", "Account"], ["creator_id", "Creator"],
        ["enabled", "Enabled", { render: (value) => value ? "Yes" : "No" }],
        ["instagram_posts_per_day", "Instagram Target", { num: true }],
        ["youtube_posts_per_day", "YouTube Target", { num: true }]];
  return el("div", { class: "admin-record-list" }, el("h2", {}, "Current " +
    (kind === "flow" ? "Flows" : kind === "account" ? "Accounts" : "Creators")),
  grid("admin-" + kind + "-list", columns, records, "No records."));
}

window.addEventListener("hashchange", () => { window.scrollTo(0, 0); render(); });
document.getElementById("refresh").addEventListener("click", render);
document.getElementById("detail-close").addEventListener("click", () => document.getElementById("detail").close());
setInterval(() => {
  const busy = document.getElementById("detail").open || ["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName);
  if (!document.hidden && !busy) render();
}, 60000);
(async () => {
  try { await loadAdminSession(); } catch { state.admin = { authenticated: false, csrf: "", username: "" }; }
  render();
})();
