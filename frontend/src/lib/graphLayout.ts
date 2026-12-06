import type { GraphEdgeDto, GraphNodeDto } from "../api/types";

export interface PositionedNode extends GraphNodeDto {
  x: number;
  y: number;
}

/**
 * Deterministic force-directed layout (Fruchterman-Reingold style).
 * Runs synchronously for a bounded number of iterations so the graph renders
 * instantly and identically on every reload — no animation jitter.
 */
export function layoutGraph(
  nodes: GraphNodeDto[],
  edges: GraphEdgeDto[],
  opts: { width?: number; height?: number; iterations?: number } = {},
): PositionedNode[] {
  const width = opts.width ?? 1200;
  const height = opts.height ?? 800;
  const iterations = opts.iterations ?? 320;

  if (nodes.length === 0) return [];

  const ids = nodes.map((n) => n.id);
  const index = new Map(ids.map((id, i) => [id, i]));

  // Seed on a circle so the result is deterministic (no Math.random).
  const px = new Array<number>(nodes.length);
  const py = new Array<number>(nodes.length);
  const cx = new Array<number>(nodes.length);
  const cy = new Array<number>(nodes.length);
  const deg = new Array<number>(nodes.length).fill(0);

  nodes.forEach((_node, i) => {
    const angle = (i / nodes.length) * Math.PI * 2;
    const radius = Math.min(width, height) * 0.32;
    px[i] = width / 2 + Math.cos(angle) * radius;
    py[i] = height / 2 + Math.sin(angle) * radius;
    cx[i] = px[i];
    cy[i] = py[i];
  });

  const links: [number, number][] = [];
  for (const e of edges) {
    const s = index.get(e.source);
    const t = index.get(e.target);
    if (s === undefined || t === undefined || s === t) continue;
    links.push([s, t]);
    deg[s] += 1;
    deg[t] += 1;
  }

  const area = width * height;
  const k = Math.sqrt(area / Math.max(1, nodes.length));
  let temp = Math.min(width, height) * 0.12;
  const cool = temp / (iterations + 1);

  for (let step = 0; step < iterations; step += 1) {
    const dispX = new Array<number>(nodes.length).fill(0);
    const dispY = new Array<number>(nodes.length).fill(0);

    // Repulsion between every pair (fine for the few hundred nodes we render).
    for (let i = 0; i < nodes.length; i += 1) {
      for (let j = i + 1; j < nodes.length; j += 1) {
        let dx = cx[i] - cx[j];
        let dy = cy[i] - cy[j];
        let dist = Math.hypot(dx, dy);
        if (dist < 0.01) {
          dx = (i - j) * 0.05 + 0.01;
          dy = (i + j) * 0.03 + 0.01;
          dist = Math.hypot(dx, dy);
        }
        const force = (k * k) / dist;
        const ux = dx / dist;
        const uy = dy / dist;
        dispX[i] += ux * force;
        dispY[i] += uy * force;
        dispX[j] -= ux * force;
        dispY[j] -= uy * force;
      }
    }

    // Attraction along edges.
    for (const [s, t] of links) {
      const dx = cx[s] - cx[t];
      const dy = cy[s] - cy[t];
      const dist = Math.max(0.01, Math.hypot(dx, dy));
      const force = (dist * dist) / k;
      const ux = dx / dist;
      const uy = dy / dist;
      dispX[s] -= ux * force;
      dispY[s] -= uy * force;
      dispX[t] += ux * force;
      dispY[t] += uy * force;
    }

    // Gentle pull to centre, stronger for hubs so they settle in the middle.
    for (let i = 0; i < nodes.length; i += 1) {
      const toCenterX = width / 2 - cx[i];
      const toCenterY = height / 2 - cy[i];
      const d = Math.hypot(toCenterX, toCenterY) || 1;
      const pull = 0.06 + Math.min(0.5, deg[i] * 0.03);
      dispX[i] += (toCenterX / d) * pull * d * 0.08;
      dispY[i] += (toCenterY / d) * pull * d * 0.08;
    }

    for (let i = 0; i < nodes.length; i += 1) {
      const d = Math.hypot(dispX[i], dispY[i]) || 1;
      const scale = Math.min(d, temp) / d;
      cx[i] += dispX[i] * scale;
      cy[i] += dispY[i] * scale;
    }
    temp = Math.max(1, temp - cool);
  }

  // Normalise into the viewport with padding.
  const minX = Math.min(...cx);
  const maxX = Math.max(...cx);
  const minY = Math.min(...cy);
  const maxY = Math.max(...cy);
  const spanX = Math.max(1, maxX - minX);
  const spanY = Math.max(1, maxY - minY);
  const pad = 90;
  const scaleX = (width - pad * 2) / spanX;
  const scaleY = (height - pad * 2) / spanY;
  const scale = Math.min(scaleX, scaleY);

  return nodes.map((n, i) => ({
    ...n,
    x: pad + (cx[i] - minX) * scale,
    y: pad + (cy[i] - minY) * scale,
  }));
}
