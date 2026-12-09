// Shared helpers used by every page
const api = async (url, opts = {}) => {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && location.pathname !== "/login") {
    location.href = "/login?next=" + encodeURIComponent(location.pathname);  // session expired
  }
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
};

const rs = (n) => "₹" + Math.round(n || 0).toLocaleString("en-IN");
const num = (n) => Math.round(n || 0).toLocaleString("en-IN");
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const hourLabel = (h) => (h % 12 || 12) + (h < 12 ? " AM" : " PM");
const shortDate = (d) => new Date(d + "T00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" });

// Categorical palette (fixed order) + status colours
const C = {
  s1: "#257de0", s2: "#f47230", s3: "#00b894", s4: "#f2a600",
  s5: "#ee7fac", s6: "#008a17", s7: "#6a4ce2", s8: "#ec4647",
  text: "#1d2433", muted: "#6b7280", grid: "#eceef2",
  good: "#0f8a3c", warn: "#c27c00", bad: "#d33a2c",
};
const SERIES = [C.s1, C.s2, C.s3, C.s4, C.s5, C.s6, C.s7, C.s8];
const CATEGORY_COLOR = { Breakfast: C.s1, Meals: C.s2, Snacks: C.s3, Beverages: C.s7 };

if (window.Chart) {
  Chart.defaults.font.family = "Inter, 'Segoe UI', system-ui, sans-serif";
  Chart.defaults.font.size = 12;
  Chart.defaults.color = C.muted;
  Chart.defaults.borderColor = C.grid;
  Chart.defaults.plugins.legend.labels.boxWidth = 10;
  Chart.defaults.plugins.legend.labels.boxHeight = 10;
  Chart.defaults.plugins.legend.labels.useBorderRadius = true;
  Chart.defaults.plugins.legend.labels.borderRadius = 2;
  Chart.defaults.plugins.tooltip.backgroundColor = "#1d2433";
  Chart.defaults.plugins.tooltip.padding = 10;
  Chart.defaults.plugins.tooltip.cornerRadius = 6;
  Chart.defaults.interaction.mode = "index";
  Chart.defaults.interaction.intersect = false;
  Chart.defaults.maintainAspectRatio = false;
  Chart.defaults.elements.bar.borderRadius = 4;
  Chart.defaults.elements.line.borderWidth = 2;
  Chart.defaults.elements.point.radius = 0;
  Chart.defaults.elements.point.hoverRadius = 5;
}

const charts = {};
function draw(id, config) {
  if (charts[id]) charts[id].destroy();
  charts[id] = new Chart(document.getElementById(id), config);
  return charts[id];
}

// Range selector: <div class="seg" id="range"> with buttons data-days
function rangeSelector(onChange, initial = "30") {
  const el = document.getElementById("range");
  let cur = initial;
  el.querySelectorAll("button").forEach((b) => {
    b.classList.toggle("on", b.dataset.days === cur);
    b.onclick = () => {
      cur = b.dataset.days;
      el.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
      onChange(cur);
    };
  });
  onChange(cur);
}

function toast(msg, kind = "ok") {
  const t = document.createElement("div");
  t.className = "toast " + kind;
  t.textContent = msg;
  document.body.appendChild(t);
  setTimeout(() => t.classList.add("show"), 10);
  setTimeout(() => { t.classList.remove("show"); setTimeout(() => t.remove(), 300); }, 3200);
}

document.addEventListener("DOMContentLoaded", () => {
  const c = document.getElementById("clock");
  const tick = () => (c.textContent = new Date().toLocaleString("en-IN", { weekday: "short", hour: "2-digit", minute: "2-digit" }));
  if (c) { tick(); setInterval(tick, 30000); }
});

// HTML legend for category colours (used wherever bars are coloured by category)
document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll(".catlegend").forEach(el => {
    el.innerHTML = Object.entries(CATEGORY_COLOR).map(([k, v]) =>
      `<span><i style="background:${v}"></i>${k}</span>`).join("");
  });
});

// Any failed request that a page didn't handle itself is shown to the user instead of failing silently
window.addEventListener("unhandledrejection", (e) => toast((e.reason && e.reason.message) || "Something went wrong", "err"));
