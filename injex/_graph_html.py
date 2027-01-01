# ruff: noqa: E501
"""Self-contained interactive HTML template for ``injex graph --format html``."""

from __future__ import annotations

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Injex Dependency Graph</title>
<style>
  :root {
    --bg: #0b101b; --panel: #111827; --card: #162033; --border: #24324a;
    --text: #e5edf8; --muted: #8fa3bf;
    --singleton: #38bdf8; --scoped: #a78bfa; --transient: #34d399;
    --context: #f59e0b; --instance: #60a5fa; --missing: #ef4444;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: ui-sans-serif, system-ui, -apple-system, sans-serif;
         background: var(--bg); color: var(--text); height: 100vh; display: flex; flex-direction: column; }
  header { display: flex; align-items: center; gap: 12px; padding: 12px 18px;
           background: var(--panel); border-bottom: 1px solid var(--border); flex-wrap: wrap; }
  header h1 { font-size: 15px; margin: 0; font-weight: 600; letter-spacing: 0.02em; }
  input[type=search] { background: var(--bg); color: var(--text); border: 1px solid var(--border);
                        border-radius: 6px; padding: 6px 10px; font-size: 13px; width: 240px; }
  .pills { display: flex; gap: 6px; flex-wrap: wrap; }
  .pill { border: 1px solid var(--border); background: var(--card); color: var(--muted);
          border-radius: 999px; padding: 4px 10px; font-size: 12px; cursor: pointer; }
  .pill.active { color: var(--text); border-color: var(--singleton); }
  .stats { margin-left: auto; font-size: 12px; color: var(--muted); }
  main { flex: 1; display: flex; min-height: 0; }
  #canvas-wrap { flex: 1; overflow: auto; position: relative; }
  svg { display: block; min-width: 100%; min-height: 100%; }
  aside { width: 300px; background: var(--panel); border-left: 1px solid var(--border);
          padding: 16px; overflow: auto; font-size: 13px; }
  aside h2 { font-size: 14px; margin: 0 0 8px; word-break: break-word; }
  .meta { color: var(--muted); font-size: 12px; margin-bottom: 12px; }
  .list { list-style: none; padding: 0; margin: 6px 0 14px; }
  .list li { padding: 4px 8px; margin-bottom: 4px; background: var(--card);
             border: 1px solid var(--border); border-radius: 6px; cursor: pointer; font-size: 12px; }
  .badge { display: inline-block; padding: 2px 7px; border-radius: 999px; font-size: 11px;
           font-weight: 600; margin-right: 4px; background: var(--card); border: 1px solid var(--border); }
  .node { cursor: pointer; transition: opacity 0.15s; }
  .node.dim, .edge.dim { opacity: 0.15; }
  .edge { fill: none; stroke: #475569; stroke-width: 1.5; transition: opacity 0.15s; }
  .edge.missing { stroke: var(--missing); stroke-dasharray: 5 4; }
  .edge.optional { stroke-dasharray: 3 3; }
  .edge.hi { stroke: var(--singleton); stroke-width: 2.2; opacity: 1; }
</style>
</head>
<body>
<header>
  <h1>Injex Graph</h1>
  <input id="q" type="search" placeholder="Search services or modules...">
  <div class="pills" id="pills"></div>
  <div class="stats" id="stats"></div>
</header>
<main>
  <div id="canvas-wrap"><svg id="svg"></svg></div>
  <aside id="inspector"><div class="meta">Click any node to inspect dependencies and callers.</div></aside>
</main>
<script id="injex-graph-data" type="application/json">__INJEX_GRAPH_JSON__</script>
<script>
const data = JSON.parse(document.getElementById("injex-graph-data").textContent);
const colors = {
  singleton: "#38bdf8", scoped: "#a78bfa", transient: "#34d399",
  context: "#f59e0b", instance: "#60a5fa", missing: "#ef4444"
};
const nodeMap = new Map();
for (const n of data.nodes) nodeMap.set(n.label, n);
for (const n of data.nodes) {
  for (const d of n.deps) {
    if (!d.registered && !nodeMap.has(d.label)) {
      nodeMap.set(d.label, { label: d.label, kind: "missing", module: "", async: false, resource: false, deps: [] });
    }
  }
}
const allNodes = Array.from(nodeMap.values());
const callers = new Map(allNodes.map(n => [n.label, []]));
for (const n of allNodes) {
  for (const d of n.deps) {
    if (callers.has(d.label)) callers.get(d.label).push(n.label);
  }
}

const depth = new Map();
function computeDepth(label, stack) {
  if (depth.has(label)) return depth.get(label);
  if (stack.has(label)) return 0;
  stack.add(label);
  const n = nodeMap.get(label);
  let maxD = 0;
  if (n) {
    for (const d of n.deps) {
      maxD = Math.max(maxD, computeDepth(d.label, stack) + 1);
    }
  }
  stack.delete(label);
  depth.set(label, maxD);
  return maxD;
}
for (const n of allNodes) computeDepth(n.label, new Set());
const layers = new Map();
for (const n of allNodes) {
  const d = depth.get(n.label) || 0;
  if (!layers.has(d)) layers.set(d, []);
  layers.get(d).push(n);
}
const maxLayer = Math.max(0, ...layers.keys());
const W = 210, H = 56, GX = 70, GY = 24, PAD = 36;
const pos = new Map();
let svgW = PAD * 2 + (maxLayer + 1) * (W + GX), svgH = 300;
for (let l = 0; l <= maxLayer; l++) {
  const col = layers.get(l) || [];
  const x = PAD + (maxLayer - l) * (W + GX);
  svgH = Math.max(svgH, PAD * 2 + col.length * (H + GY));
  col.forEach((n, idx) => pos.set(n.label, { x, y: PAD + idx * (H + GY) }));
}

const svg = document.getElementById("svg");
svg.setAttribute("width", String(svgW));
svg.setAttribute("height", String(svgH));
svg.innerHTML = `<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#64748b"/></marker></defs><g id="edges"></g><g id="nodes"></g>`;
const edgesG = svg.querySelector("#edges");
const nodesG = svg.querySelector("#nodes");
const ns = "http://www.w3.org/2000/svg";

const edgeEls = [];
for (const n of allNodes) {
  const p1 = pos.get(n.label);
  for (const d of n.deps) {
    const p2 = pos.get(d.label);
    if (!p1 || !p2) continue;
    const x1 = p1.x + W, y1 = p1.y + H / 2, x2 = p2.x, y2 = p2.y + H / 2;
    const dx = Math.max(40, Math.abs(x2 - x1) * 0.45);
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`);
    path.setAttribute("class", `edge${d.registered ? "" : " missing"}${d.optional ? " optional" : ""}`);
    path.setAttribute("marker-end", "url(#arr)");
    edgesG.appendChild(path);
    edgeEls.push({ el: path, from: n.label, to: d.label });
  }
}

const nodeEls = new Map();
for (const n of allNodes) {
  const p = pos.get(n.label);
  const g = document.createElementNS(ns, "g");
  g.setAttribute("class", "node");
  g.setAttribute("transform", `translate(${p.x},${p.y})`);
  const c = colors[n.kind] || (n.kind.startsWith("scoped:") ? colors.scoped : "#94a3b8");
  const label = n.label.length > 26 ? n.label.slice(0, 25) + "..." : n.label;
  g.innerHTML = `<rect width="${W}" height="${H}" rx="10" fill="#162033" stroke="${c}" stroke-width="1.5"/>`
    + `<text x="12" y="23" fill="#e5edf8" font-size="12.5" font-weight="600">${label.replace(/&/g,"&amp;").replace(/</g,"&lt;")}</text>`
    + `<text x="12" y="42" fill="${c}" font-size="11">${n.kind}${n.async ? " async" : ""}${n.resource ? " resource" : ""}</text>`;
  g.addEventListener("click", () => selectNode(n.label));
  nodesG.appendChild(g);
  nodeEls.set(n.label, g);
}

let activeKind = "all", query = "", selected = null;
const kinds = ["all", ...new Set(allNodes.map(n => n.kind))];
const pills = document.getElementById("pills");
for (const k of kinds) {
  const b = document.createElement("button");
  b.className = "pill" + (k === "all" ? " active" : "");
  b.textContent = k;
  b.onclick = () => { activeKind = k; selected = null; update(); };
  pills.appendChild(b);
}
document.getElementById("q").addEventListener("input", e => { query = e.target.value.toLowerCase(); selected = null; update(); });
document.getElementById("stats").textContent = `${allNodes.length} nodes, ${edgeEls.length} edges`;

function selectNode(label) {
  selected = selected === label ? null : label;
  update();
  const ins = document.getElementById("inspector");
  if (!selected) { ins.innerHTML = `<div class="meta">Click any node to inspect dependencies and callers.</div>`; return; }
  const n = nodeMap.get(selected);
  const up = callers.get(selected) || [];
  ins.innerHTML = `<h2>${n.label}</h2><div class="meta"><span class="badge">${n.kind}</span>${n.module ? `<div>${n.module}</div>` : ""}</div>`
    + `<strong>Dependencies (${n.deps.length})</strong><ul class="list">${n.deps.map(d => `<li onclick="selectNode(${JSON.stringify(d.label)})">${d.label}${d.registered ? "" : " (missing)"}</li>`).join("") || "<li>None</li>"}</ul>`
    + `<strong>Used by (${up.length})</strong><ul class="list">${up.map(u => `<li onclick="selectNode(${JSON.stringify(u)})">${u}</li>`).join("") || "<li>None</li>"}</ul>`;
}
window.selectNode = selectNode;

function update() {
  for (const b of pills.children) b.classList.toggle("active", b.textContent === activeKind);
  const keep = new Set();
  if (selected) {
    keep.add(selected);
    const n = nodeMap.get(selected);
    if (n) for (const d of n.deps) keep.add(d.label);
    for (const u of (callers.get(selected) || [])) keep.add(u);
  } else {
    for (const n of allNodes) {
      const okK = activeKind === "all" || n.kind === activeKind;
      const okQ = !query || n.label.toLowerCase().includes(query) || (n.module || "").toLowerCase().includes(query);
      if (okK && okQ) keep.add(n.label);
    }
  }
  for (const [label, el] of nodeEls) el.classList.toggle("dim", !keep.has(label));
  for (const e of edgeEls) {
    const hi = selected && (e.from === selected || e.to === selected);
    const vis = selected ? hi : (keep.has(e.from) && keep.has(e.to));
    e.el.classList.toggle("dim", !vis);
    e.el.classList.toggle("hi", Boolean(hi));
  }
}
</script>
</body>
</html>
"""


def render_html(raw_json: str) -> str:
    safe_json = raw_json.replace("</", "<\\/")
    return _HTML_TEMPLATE.replace("__INJEX_GRAPH_JSON__", safe_json)
