// Reads one graph as JSON on stdin and writes the position of each part as JSON on stdout.
// The layout engine is vendor/dagre (pinned in vendor-pin-dagre.json). Called by diagram_picture.py.
const fs = require("fs");
const path = require("path");

const source = fs.readFileSync(path.join(__dirname, "../vendor/dagre/dagre.min.js"), "utf8");
const dagre = new Function(source + "\nreturn dagre;")();
const { nodes, groups, edges, direction, maxWidth } = JSON.parse(fs.readFileSync(0, "utf8"));

function place(rankdir, ranksep) {
  const g = new dagre.graphlib.Graph({ compound: true, multigraph: true });
  g.setGraph({ rankdir, nodesep: 34, edgesep: 22, ranksep, marginx: 14, marginy: 14 });
  for (const n of nodes) g.setNode(n.id, { width: n.w, height: n.h });
  for (const [i, group] of groups.entries()) {
    g.setNode("group " + i, {});
    for (const id of group) g.setParent(id, "group " + i);
  }
  for (const [i, e] of edges.entries()) g.setEdge(e.from, e.to, { width: e.w, height: e.h, labelpos: "c" }, String(i));
  dagre.layout(g);
  const box = ({ x, y, width, height }) => ({ x, y, w: width, h: height });
  return {
    direction: rankdir,
    width: g.graph().width,
    height: g.graph().height,
    nodes: Object.fromEntries(nodes.map((n) => [n.id, box(g.node(n.id))])),
    groups: groups.map((_, i) => box(g.node("group " + i))),
    edges: route(g, rankdir),
  };
}

// An arrow leaves and enters a box at a right angle, and changes lane only between two ranks.
// So it never passes behind another box or another label.
function route(g, rankdir) {
  const [along, across, long, wide] = rankdir === "LR" ? ["x", "y", "width", "height"] : ["y", "x", "height", "width"];
  const lines = edges.map((e, i) => g.edge(e.from, e.to, String(i)));
  const parts = nodes.map((n) => g.node(n.id)).concat(lines);
  const reach = (at) => Math.max(0, ...parts.filter((b) => Math.abs(b[along] - at) < 1).map((b) => b[long] / 2));
  const sides = {};
  const ends = edges.map((e, i) => {
    if (e.from === e.to) return null;
    const step = g.node(e.to)[along] > g.node(e.from)[along] ? 1 : -1;
    const lanes = lines[i].points.slice(1, -1);
    const pair = [
      { id: e.from, side: step, want: lanes[0][across] },
      { id: e.to, side: -step, want: lanes[lanes.length - 1][across] },
    ];
    for (const end of pair) (sides[end.id + " " + end.side] ||= []).push(end);
    return { step, lanes, pair };
  });
  for (const side of Object.values(sides)) {
    const node = g.node(side[0].id);
    const tip = rankdir === "LR" && nodes.find((n) => n.id === side[0].id).tip; // a decision has one point on this side
    const gap = tip ? 0 : Math.min(26, (node[wide] - 16) / side.length);
    side.sort((a, b) => a.want - b.want);
    side.forEach((end, k) => { end.at = node[across] + (k - (side.length - 1) / 2) * gap; });
  }
  return ends.map((end, i) => {
    const { x, y, points } = lines[i];
    if (!end) return { x, y, points, loop: true };
    const at = (a, b) => ({ [along]: a, [across]: b });
    const [from, to] = end.pair.map((e) => g.node(e.id));
    const path = [at(from[along] + (end.step * from[long]) / 2, end.pair[0].at), at(from[along] + end.step * (reach(from[along]) + 12), end.pair[0].at)];
    for (const p of end.lanes) for (const s of [-1, 1]) path.push(at(p[along] + s * end.step * reach(p[along]), p[across]));
    path.push(at(to[along] - end.step * (reach(to[along]) + 12), end.pair[1].at), at(to[along] - (end.step * to[long]) / 2, end.pair[1].at));
    return { x, y, points: path };
  });
}

// The direction of the document wins, with as much room between the ranks as the page gives.
// The other direction is used only when the picture is too wide and the other one is narrower.
let best;
for (const ranksep of direction === "LR" ? [100, 76, 52] : [64]) if (!best || best.width > maxWidth) best = place(direction, ranksep);
if (best.width > maxWidth) {
  const other = place(direction === "LR" ? "TB" : "LR", 64);
  if (other.width < best.width) best = other;
}
process.stdout.write(JSON.stringify(best));
