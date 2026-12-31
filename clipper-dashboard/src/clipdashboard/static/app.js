"use strict";
// Database text (captions, errors) is untrusted: it is only ever inserted as text nodes.
const view = document.getElementById("view");
const PERIODS = [["today", "Today"], ["wtd", "Week to date"], ["mtd", "Month to date"], ["ytd", "Year to date"]];
const TZ = "America/Toronto";
const state = {
  runs: { range: "7", account: "", creator: "", platform: "", group: "", sort: "time", dir: -1, page: 0 },
  costs: { period: "mtd" },
  sorts: {},
  table: { name: "", sort: "", direction: "", page: 0, q: "" },
  admin: null,
};

function el(tag, attributes, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attributes || {})) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== false && value != null) node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat().filter((child) => child != null && child !== false));
  return node;
}

async function get(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error("Could not load data (" + response.status + ").");
  return response.json();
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

const money = (value) => value > 0 && value < 0.01 ? "<$0.01" : "$" + (value || 0).toFixed(2);
const when = (value) => value ? new Date(value).toLocaleString("en-CA", {
  timeZone: TZ, month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
}) : "";
const badge = (value) => el("span", { class: "badge " + value }, String(value).replace("_", " "));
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

/* Table with client-side sorting. columns: [key, label, {num, render}]; limit applies after sorting. */
function grid(id, columns, rows, empty = "Nothing to show.", limit = Infinity) {
  if (!rows.length) return el("div", { class: "table-wrap" }, el("div", { class: "empty" }, empty));
  const sort = state.sorts[id];
  const sorted = sort ? [...rows].sort((a, b) => {
    const x = a[sort.key] ?? "", y = b[sort.key] ?? "";
    return (typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y))) * sort.dir;
  }) : rows;
  const wrap = el("div", { class: "table-wrap" });
  const draw = () => wrap.replaceWith(grid(id, columns, rows, empty, limit));
  const head = columns.map(([key, label, options = {}]) => el("th", {
    class: options.num ? "num" : "",
    onclick: () => {
      state.sorts[id] = { key, dir: sort && sort.key === key ? -sort.dir : (options.num ? -1 : 1) };
      draw();
    },
  }, label + (sort && sort.key === key ? (sort.dir > 0 ? " ▲" : " ▼") : "")));
  const body = sorted.slice(0, limit).map((row) => el("tr", {}, columns.map(([key, , options = {}]) => {
    const value = row[key];
    const content = options.render ? options.render(value, row) : String(value ?? "");
    return el("td", { class: options.num ? "num" : "" }, content);
  })));
  wrap.append(el("table", {}, el("thead", {}, el("tr", {}, head)), el("tbody", {}, body)));
  return wrap;
}

const text = (value) => {
  const value_ = String(value ?? "");
  if (value_.length <= 60) return link(value_) || value_;
  return link(value_) || el("span", { title: "Click to read", onclick: () => show("Detail", value_), class: "muted" }, value_.slice(0, 60) + "…");
};

function card(label, value, sub) {
  return el("div", { class: "card" }, el("div", { class: "label" }, label), el("div", { class: "value" }, value),
    el("div", { class: "sub" }, sub));
}

function chart(days, series, format) {
  const max = Math.max(1e-9, ...days.map((day) => sum(series, (s) => day[s[0]])));
  const bars = days.map((day) => {
    const title = day.day + "\n" + series.map((s) => s[1] + ": " + format(day[s[0]] || 0)).join("\n");
    return el("div", { class: "bar", title }, series.map(([key, , colour]) => {
      const part = el("span", { class: colour });
      part.style.height = ((day[key] || 0) / max) * 100 + "%";
      return part;
    }));
  });
  return el("div", {}, el("div", { class: "chart" }, bars),
    el("div", { class: "legend" }, series.map(([, label, colour]) => el("span", {}, el("i", { class: colour }), label)),
      el("span", {}, "Last 30 days, hover for values")));
}

/* Views */
const dayOf = (value) => new Date(value).toLocaleDateString("en-CA", { timeZone: "America/New_York" });

function costTotals(costs, period) {
  const ai = sum(costs.items.filter((item) => item.kind === "ai"), (item) => item[period]);
  const search = sum(costs.items.filter((item) => item.kind === "search"), (item) => item[period]);
  const hosting = costs.hosting[period];
  return { ai, search, hosting, total: ai + search + hosting };
}

async function overview() {
  const [info, runs] = await Promise.all([get("/api/overview"), get("/api/runs")]);
  const posted = PERIODS.map(([key, label]) => {
    const inPeriod = runs.filter((run) => dayOf(run.time) >= info.starts[key]);
    const count = (group) => inPeriod.filter((run) => run.group === group).length;
    return card("Posts · " + label, String(count("published")),
      count("failed") + " failed · " + count("skipped") + " skipped");
  });
  const spent = PERIODS.map(([key, label]) => {
    const t = costTotals(info.costs, key);
    return card("Cost · " + label, money(t.total),
      "AI " + money(t.ai) + " · search " + money(t.search) + " · AWS " + money(t.hosting));
  });
  const days = info.costs.daily.map((day) => {
    const published = runs.filter((run) => run.group === "published" && dayOf(run.time) === day.day);
    return {
      ...day,
      instagram: published.filter((run) => run.platform === "instagram").length,
      youtube: published.filter((run) => run.platform === "youtube").length,
    };
  });
  return [
    el("h2", {}, "Published"), el("div", { class: "cards" }, posted),
    el("h2", {}, "Cost (CAD)"), el("div", { class: "cards" }, spent),
    el("div", { class: "grid" },
      el("div", {}, el("h2", {}, "Posts per day"),
        chart(days, [["instagram", "Instagram", "c1"], ["youtube", "YouTube", "c2"]], String)),
      el("div", {}, el("h2", {}, "Cost per day"),
        chart(days, [["ai", "AI", "c1"], ["search", "Search", "c2"], ["hosting", "AWS (estimate)", "c3"]], money))),
    el("div", { class: "grid" },
      el("div", {}, el("h2", {}, "Upcoming"), grid("upcoming", [
        ["time", "Time", { render: when }], ["account", "Account"], ["creator", "Creator"],
        ["platform", "Platform"], ["stage", "Stage", { render: badge }],
      ], info.upcoming, "No posts are scheduled right now.")),
      el("div", {}, el("h2", {}, "Problems, last 7 days"), grid("problems", [
        ["time", "Time", { render: when }], ["account", "Account"], ["platform", "Platform"],
        ["stage", "Stage", { render: badge }], ["error", "Error", { render: text }],
      ], info.problems, "No failed runs in the last 7 days."))),
    el("div", { class: "grid" },
      el("div", {}, el("h2", {}, "Accounts"), grid("accounts", [
        ["account", "Account"], ["instagram", "Instagram"], ["youtube", "YouTube"],
        ["status", "Status", { render: badge }],
      ], info.accounts)),
      el("div", {}, el("h2", {}, "Clips waiting in cache"), grid("caches", [
        ["account", "Account"], ["creator", "Creator"], ["clips", "Clips", { num: true }],
        ["updated_at", "Updated", { render: when }],
      ], info.caches))),
  ];
}

function select(label, value, options, change) {
  return el("select", { "aria-label": label, onchange: (event) => change(event.target.value) },
    options.map(([key, name]) => el("option", { value: key, selected: key === value }, name)));
}

async function runs() {
  const all = await get("/api/runs");
  const filter = state.runs;
  const choose = (key) => (value) => { filter[key] = value; filter.page = 0; render(); };
  const options = (key, label) => [["", label], ...[...new Set(all.map((run) => run[key]).filter(Boolean))].sort().map((v) => [v, v])];
  const since = filter.range === "all" ? "" : dayOf(Date.now() - (Number(filter.range) - 1) * 86400000);
  const matching = all.filter((run) => (!since || dayOf(run.time) >= since)
    && ["account", "creator", "platform", "group"].every((key) => !filter[key] || run[key] === filter[key]));

  const pivot = new Map();
  for (const run of matching) {
    const key = [run.account, run.creator || "—", run.platform].join("|");
    if (!pivot.has(key)) {
      pivot.set(key, { account: run.account, creator: run.creator || "—", platform: run.platform,
        total: 0, published: 0, failed: 0, skipped: 0, upcoming: 0, other: 0 });
    }
    const row = pivot.get(key);
    row.total += 1;
    row[run.group] += 1;
  }
  const summary = [...pivot.values()].map((row) => ({
    ...row, success: row.published + row.failed ? Math.round(100 * row.published / (row.published + row.failed)) : null,
  }));
  const counts = ["total", "published", "failed", "skipped", "upcoming", "other"]
    .map((key) => [key, key[0].toUpperCase() + key.slice(1), { num: true }]);

  return [
    el("div", { class: "filters" },
      select("Range", filter.range, [["1", "Today"], ["7", "Last 7 days"], ["30", "Last 30 days"], ["90", "Last 90 days"], ["all", "All time"]], choose("range")),
      select("Account", filter.account, options("account", "All accounts"), choose("account")),
      select("Creator", filter.creator, options("creator", "All creators"), choose("creator")),
      select("Platform", filter.platform, options("platform", "All platforms"), choose("platform")),
      select("Outcome", filter.group, [["", "All outcomes"], ...["published", "failed", "skipped", "upcoming", "other"].map((v) => [v, v])], choose("group"))),
    el("h2", {}, "By account, creator and platform"),
    grid("pivot", [["account", "Account"], ["creator", "Creator"], ["platform", "Platform"], ...counts,
      ["success", "Success", { num: true, render: (v) => v == null ? "—" : v + "%" }]], summary),
    el("h2", {}, "Runs (" + matching.length + (matching.length > 500 ? ", first 500 in this order shown" : "") + ")"),
    grid("runs", [["time", "Time", { render: when }], ["account", "Account"], ["creator", "Creator"],
      ["platform", "Platform"], ["stage", "Stage", { render: badge }], ["detail", "Detail", { render: text }]],
    matching, "No runs match these filters.", 500),
  ];
}

async function costs() {
  const info = await get("/api/overview");
  const period = state.costs.period;
  const data = info.costs;
  const totals = costTotals(data, period);
  const groups = new Map();
  for (const item of data.items) {
    const key = item.account + "|" + (item.creator || "—");
    if (!groups.has(key)) groups.set(key, { account: item.account, creator: item.creator || "—", ai: 0, search: 0, total: 0 });
    const row = groups.get(key);
    row[item.kind] += item[period];
    row.total += item[period];
  }
  const estimated = sum(data.items, (item) => item.estimated);
  const cell = { num: true, render: money };
  return [
    el("div", { class: "filters" }, PERIODS.map(([key, label]) => el("button", {
      type: "button", class: key === period ? "active" : "", onclick: () => { state.costs.period = key; render(); },
    }, label))),
    el("div", { class: "cards" },
      card("Total", money(totals.total), "CAD, since " + info.starts[period]),
      card("AI (Gemini)", money(totals.ai), "Recorded per call at list price"),
      card("TikTok search", money(totals.search), "Recorded per request at list price"),
      card("AWS", money(totals.hosting), "Estimate, before credits")),
    el("h2", {}, "By account and creator (shared AWS cost not included)"),
    grid("cost-groups", [["account", "Account"], ["creator", "Creator"], ["ai", "AI", cell], ["search", "Search", cell],
      ["total", "Total", cell]], [...groups.values()].filter((row) => row.total > 0).sort((a, b) => b.total - a.total),
    "No recorded cost in this period."),
    el("h2", {}, "AI by model and task"),
    grid("cost-models", [["model", "Model"], ["stage", "Task"], ["cost", "Cost", cell]],
      data.models.map((row) => ({ model: row.model, stage: row.stage, cost: row[period] })).filter((row) => row.cost > 0)
        .sort((a, b) => b.cost - a.cost), "No AI calls in this period."),
    el("p", { class: "muted" }, estimated
      ? estimated.toLocaleString() + " AI calls this year got no usable response, so their cost is estimated from similar calls."
      : ""),
  ];
}

async function clips() {
  const rows = await get("/api/clips");
  return [
    el("h2", {}, "Most-viewed Instagram posts"),
    el("p", { class: "muted" }, rows.length
      ? "Month of " + rows[0].report_month + ". Views are from the last end-of-day report that checked each post."
      : "Views are recorded by the 11 p.m. end-of-day report."),
    grid("clips", [["views", "Views", { num: true, render: (v) => Number(v).toLocaleString() }],
      ["account", "Account"], ["creator", "Creator"], ["platform", "Platform"], ["clip_id", "Clip"],
      ["post_url", "Post", { render: (v) => link(v) || "" }],
      ["published_at", "Published", { render: when }], ["checked_at", "Views checked", { render: when }]],
    rows, "No post has passed the view threshold yet this month."),
  ];
}

async function tables() {
  const full = Boolean(state.admin && state.admin.authenticated);
  const list = await get(full ? "/api/admin/tables" : "/api/tables");
  const current = state.table;
  if (!list.some((t) => t.name === current.name)) current.name = list.some((t) => t.name === "clip") ? "clip" : list[0].name;
  const query = new URLSearchParams({ name: current.name, sort: current.sort, direction: current.direction, page: current.page, q: current.q });
  const result = await get((full ? "/api/admin/table?" : "/api/table?") + query);
  const open = (name) => () => { Object.assign(current, { name, sort: "", direction: "", page: 0, q: "" }); render(); };
  const head = result.columns.map((column) => el("th", {
    onclick: () => {
      current.direction = result.sort === column && result.direction === "asc" ? "desc" : "asc";
      current.sort = column;
      current.page = 0;
      render();
    },
  }, column + (result.sort === column ? (result.direction === "asc" ? " ▲" : " ▼") : "")));
  const body = result.rows.map((row) => el("tr", {}, result.columns.map((column) => {
    const value = row[column];
    if (value === null) return el("td", { class: "muted" }, "—");
    const shown = typeof value === "object" ? JSON.stringify(value) : String(value);
    return el("td", { class: "long", title: "Click for the full value", onclick: () => show(column, value) }, shown.slice(0, 120));
  })));
  const pages = Math.max(1, Math.ceil(result.total / result.page_size));
  const turn = (step) => () => { current.page += step; render(); };
  return [
    ...(full ? [el("div", { class: "notice" }, "Admin full-state view. Values are shown without public redaction.")] : []),
    el("div", { class: "state" },
    el("div", { class: "side" }, list.map((t) => el("button", {
      type: "button", class: t.name === current.name ? "active" : "", onclick: open(t.name),
    }, el("span", {}, t.name), el("span", {}, t.rows.toLocaleString())))),
    el("div", {},
      el("form", { class: "filters", onsubmit: (event) => {
        event.preventDefault();
        current.q = event.target.elements.q.value;
        current.page = 0;
        render();
      } },
      el("input", { name: "q", type: "search", placeholder: "Search " + current.name, value: current.q, maxlength: "100" }),
      el("button", { type: "submit" }, "Search"),
      el("span", { class: "muted" }, result.total.toLocaleString() + " rows")),
      el("div", { class: "table-wrap" }, el("table", {}, el("thead", {}, el("tr", {}, head)), el("tbody", {}, body)),
        result.rows.length ? null : el("div", { class: "empty" }, "No rows.")),
      el("div", { class: "pager" },
        el("button", { type: "button", disabled: current.page === 0, onclick: turn(-1) }, "Previous"),
        "Page " + (current.page + 1) + " of " + pages,
        el("button", { type: "button", disabled: current.page + 1 >= pages, onclick: turn(1) }, "Next"))))];
}

function formValue(specification, value) {
  const type = typeof specification === "object" ? specification.type : specification;
  if (type === "boolean") return Boolean(value);
  if (type === "text[]") return String(value || "").split(",").map((item) => item.trim()).filter(Boolean);
  if (type === "integer") return Number(value);
  if (type === "number") return Number(value);
  if (type === "date?") return value || null;
  if (type.endsWith("?")) return value || null;
  return value;
}

function editor(kind, schema, record, existing) {
  const values = Object.assign({}, record);
  const inputs = {};
  const form = el("form", { class: "editor" });
  for (const [field, specification] of Object.entries(schema)) {
    const type = typeof specification === "object" ? specification.type : specification;
    let input;
    if (type === "boolean") {
      input = el("input", { type: "checkbox", checked: Boolean(values[field]) });
    } else if (typeof specification === "object" && specification.choices) {
      input = select(field, values[field] || "", specification.choices.map((value) => [value, value]), (value) => {
        inputs[field].value = value;
      });
    } else if (type === "text[]") {
      input = el("input", { type: "text", value: (values[field] || []).join(", ") });
    } else {
      input = el("input", {
        type: type === "integer" || type === "number" ? "number" : type === "date?" ? "date" : "text",
        step: type === "number" ? "any" : type === "integer" ? "1" : null,
        value: values[field] ?? "",
        disabled: existing && kind !== "settings" && field.endsWith("_id"),
      });
    }
    inputs[field] = input;
    form.append(el("label", {}, field.replaceAll("_", " "), input));
  }
  const error = el("p", { class: "error muted" }, "");
  form.append(error, el("button", { type: "submit", class: "active" }, existing ? "Save" : "Add"));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const payload = {};
    for (const [field, specification] of Object.entries(schema)) {
      const type = typeof specification === "object" ? specification.type : specification;
      payload[field] = formValue(specification, type === "boolean" ? inputs[field].checked : inputs[field].value);
    }
    try {
      await request("/api/admin/" + kind, payload);
      show(kind[0].toUpperCase() + kind.slice(1), "Saved.");
      await render();
    } catch (caught) {
      error.textContent = caught.message;
    }
  });
  return el("details", { open: !existing }, el("summary", {}, existing
    ? (kind === "settings" ? "Edit app settings"
      : "Edit " + (record.account_id || "") + (record.creator_id ? " / " + record.creator_id : ""))
    : "Add " + kind), form);
}

const ACCOUNT_DEFAULT = {
  account_id: "", instagram_account_name: "", youtube_account_name: "", status: "pending",
  source_youtube_from_instagram_ranked: false, instagram_user_id: "", instagram_caption_file: "",
  instagram_cover_image: "", caption_prefix: "", youtube_privacy_status: "public", youtube_category_id: "24",
  timezone: "America/New_York", instagram_start_hour: 10, instagram_end_hour: 22, youtube_start_hour: 8,
  youtube_end_hour: 22, min_gap_minutes: 60, queue_dir: "", s3_key_prefix: "", platform_start_date: null,
};
const CREATOR_DEFAULT = {
  creator_id: "", streamer_name: "", streamer_hashtag: "", source_hashtags: [], keyword_filter: "", lookback_hours: 48,
  minimum_view_count: 1000, download_video_files: false, authorized_download_profiles: [],
  require_source_kick_branding: true, kick_branding_path: "",
};
const FLOW_DEFAULT = {
  account_id: "", creator_id: "", instagram_posts_per_day: 0, youtube_posts_per_day: 0,
  instagram_enabled: false, youtube_enabled: false, instagram_start_date: null, youtube_start_date: null,
};

async function adminView(section = "accounts") {
  if (!state.admin || !state.admin.authenticated) {
    const username = el("input", { name: "username", autocomplete: "username", required: true });
    const password = el("input", { name: "password", type: "password", autocomplete: "current-password", required: true });
    const error = el("p", { class: "error muted" }, "");
    return [el("div", { class: "login" },
      el("h2", {}, "Admin sign in"),
      el("p", { class: "muted" }, "The public dashboard remains read-only. Admin credentials are held in SSM."),
      el("form", { onsubmit: async (event) => {
        event.preventDefault();
        try {
          state.admin = await request("/api/admin/login", { username: username.value, password: password.value });
          password.value = "";
          await render();
        } catch (caught) {
          error.textContent = caught.message;
        }
      } }, el("label", {}, "Username", username), el("label", {}, "Password", password), error,
      el("button", { type: "submit", class: "active" }, "Sign in")))];
  }
  const configuration = await get("/api/admin/config");
  let content;
  if (section === "accounts") {
    content = [
      editor("account", configuration.schema.account, ACCOUNT_DEFAULT, false),
      ...configuration.accounts.map((item) => editor("account", configuration.schema.account, item, true)),
    ];
  } else if (section === "creators") {
    content = [
      editor("creator", configuration.schema.creator, CREATOR_DEFAULT, false),
      ...configuration.creators.map((item) => editor("creator", configuration.schema.creator, item, true)),
    ];
  } else if (section === "flows") {
    content = [
      el("p", { class: "muted" }, "One pipeline belongs to each account + creator pair. Platform quotas, dates, enablement, and its candidate cache are stored together."),
      editor("flow", configuration.schema.flow, FLOW_DEFAULT, false),
      ...configuration.flows.map((item) => editor("flow", configuration.schema.flow, item, true)),
    ];
  } else if (section === "settings") {
    content = [editor("settings", configuration.schema.settings, configuration.settings, true)];
  } else if (section === "state") {
    content = await tables();
  } else if (section === "costs") {
    content = await costs();
  } else {
    throw new Error("Unknown admin page.");
  }
  return [
    el("div", { class: "admin-head" },
      el("div", {}, el("h2", {}, "Administration · " + section[0].toUpperCase() + section.slice(1)), el("p", { class: "muted" },
        "Signed in as " + state.admin.username + ". Config changes apply to future runs; active work is protected.")),
      el("button", { type: "button", onclick: async () => {
        await request("/api/admin/logout", {});
        state.admin = { authenticated: false, csrf: "", username: "" };
        render();
      } }, "Sign out")),
    ...content,
    el("p", { class: "muted" }, "Every successful change is written to clipper.admin_audit."),
  ];
}

const VIEWS = {
  overview, runs, clips,
  admin: () => adminView("accounts"),
  "admin/accounts": () => adminView("accounts"),
  "admin/creators": () => adminView("creators"),
  "admin/flows": () => adminView("flows"),
  "admin/state": () => adminView("state"),
  "admin/costs": () => adminView("costs"),
  "admin/settings": () => adminView("settings"),
};
let generation = 0;

async function render() {
  const name = VIEWS[location.hash.slice(1)] ? location.hash.slice(1) : "overview";
  for (const anchor of document.querySelectorAll("#nav a")) anchor.classList.toggle("active", anchor.hash === "#" + name);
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
    if (mine === generation) view.replaceChildren(el("p", { class: "muted" }, error.message));
  }
}

window.addEventListener("hashchange", () => { window.scrollTo(0, 0); render(); });
document.getElementById("refresh").addEventListener("click", render);
document.getElementById("detail-close").addEventListener("click", () => document.getElementById("detail").close());
setInterval(() => {
  const busy = document.getElementById("detail").open || ["INPUT", "SELECT"].includes(document.activeElement.tagName);
  if (!document.hidden && !busy) render();
}, 60000);
(async () => {
  try {
    await loadAdminSession();
  } catch {
    state.admin = { authenticated: false, csrf: "", username: "" };
  }
  render();
})();
