const NS = 'http://www.w3.org/2000/svg';
const cardWidth = 190;
const cardHeight = 68;
const column = 240;
const row = 92;
const margin = 16;
const symbols = {active: '▶', verified: '✓', pending: '○', blocked: '!', held: 'Ⅱ', canceled: '×', done: '✓'};

// Why-is-this-running: the active node plus its transitive upstream, in plan order.
export function upstreamChain(nodes, id) {
  const byId = new Map(nodes.map(node => [node.id, node]));
  const target = byId.get(id);
  if (!target) return [];
  const seen = new Set();
  const order = [];
  const walk = node => {
    for (const parent of node.depends_on ?? []) {
      const upstream = byId.get(parent);
      if (!upstream || seen.has(parent)) continue;
      seen.add(parent);
      walk(upstream);
      order.push(upstream);
    }
  };
  walk(target);
  return order;
}

// The node a viewer should read as "current": active first, then blocked.
export function focusNode(nodes, running) {
  return nodes.find(node => node.state === 'active')
    ?? nodes.find(node => node.state === 'blocked')
    ?? nodes.find(node => node.state === 'held')
    ?? (running ? null : nodes.filter(node => node.state === 'verified' || node.state === 'done').at(-1))
    ?? null;
}

// The server supplies the graph; only its layout is computed in the browser.
export function layoutFlow(nodes) {
  const byId = new Map(nodes.map(node => [node.id, node]));
  const depths = new Map();
  const visiting = new Set();
  function depth(id) {
    if (depths.has(id)) return depths.get(id);
    if (visiting.has(id)) return 0;
    visiting.add(id);
    const parents = (byId.get(id).depends_on ?? []).filter(parent => byId.has(parent));
    const result = parents.length ? 1 + Math.max(...parents.map(depth)) : 0;
    visiting.delete(id);
    depths.set(id, result);
    return result;
  }
  const rows = new Map();
  const points = new Map();
  for (const node of nodes) {
    const col = depth(node.id);
    const index = rows.get(col) ?? 0;
    rows.set(col, index + 1);
    points.set(node.id, {node, x: margin + column * col, y: margin + row * index});
  }
  const edges = [];
  for (const to of points.values()) {
    for (const id of to.node.depends_on ?? []) {
      const from = points.get(id);
      if (from) edges.push({from, to});
    }
  }
  return {points, edges,
    width: margin * 2 + cardWidth + column * Math.max(0, ...depths.values()),
    height: margin * 2 + cardHeight + row * Math.max(0, ...[...rows.values()].map(count => count - 1))};
}

function svg(tag, attrs = {}, label) {
  const element = document.createElementNS(NS, tag);
  for (const [key, value] of Object.entries(attrs)) element.setAttribute(key, String(value));
  if (label != null) element.textContent = label;
  return element;
}

export function drawFlow(nodes, labels, running) {
  const {points, edges, width, height} = layoutFlow(nodes);
  const diagram = svg('svg', {width, height, viewBox: `0 0 ${width} ${height}`, 'aria-hidden': 'true', focusable: 'false'});
  const focus = focusNode(nodes, running);
  const upstream = new Set(focus ? upstreamChain(nodes, focus.id).map(node => node.id) : []);
  for (const {from, to} of edges) {
    const x1 = from.x + cardWidth, y1 = from.y + cardHeight / 2;
    const x2 = to.x, y2 = to.y + cardHeight / 2;
    const mid = x1 + (x2 - x1) / 2;
    const state = running && to.node.state === 'active' ? 'active' : to.node.state === 'verified' ? 'verified' : 'pending';
    const onPath = focus && (to.node.id === focus.id || upstream.has(to.node.id) || upstream.has(from.node.id));
    const path = skipPath(x1, y1, x2, y2);
    diagram.append(svg('path', {d: path, class: 'flow-edge', 'data-state': state,
      'data-trace': onPath ? 'why' : 'other'}),
      svg('path', {d: `M${x2 - 11} ${y2 - 4} L${x2 - 4} ${y2} L${x2 - 11} ${y2 + 4}`, class: 'flow-arrow', 'data-state': state}));
  }
  for (const {node, x, y} of points.values()) {
    const status = labels[node.state] ?? node.state;
    const characters = Array.from(node.title);
    const title = characters.length > 11 ? `${characters.slice(0, 11).join('')}…` : node.title;
    const group = svg('g', {transform: `translate(${x},${y})`, class: 'flow-node', 'data-state': node.state,
      'data-running': running, 'data-trace': focus?.id === node.id ? 'focus' : upstream.has(node.id) ? 'why' : 'other'});
    group.append(svg('title', {}, `${node.title} · ${status}`), svg('rect', {width: cardWidth, height: cardHeight, rx: 10}),
      svg('text', {x: 13, y: 27, class: 'flow-symbol'}, symbols[node.state] ?? '○'),
      svg('text', {x: 34, y: 27, class: 'flow-title'}, title),
      svg('text', {x: 34, y: 50, class: 'flow-status'}, status));
    diagram.append(group);
  }
  return diagram;
}

function skipPath(x1, y1, x2, y2) {
  const mid = x1 + (x2 - x1) / 2;
  // Keep long edges out of intermediate cards, where they would be hidden.
  return x2 - x1 > column
    ? `M${x1} ${y1} H${x1 + 14} V${margin / 2} H${x2 - 16} V${y2} H${x2 - 4}`
    : `M${x1} ${y1} C${mid} ${y1} ${mid} ${y2} ${x2 - 4} ${y2}`;
}
