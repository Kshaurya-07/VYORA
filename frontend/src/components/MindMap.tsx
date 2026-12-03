import React, { useMemo, useRef, useState } from 'react';
import { MindMap, MindMapNode } from '../lib/types';
import { formatTimestamp } from './VideoPlayer';

interface MindMapProps {
  mindmap: MindMap;
  onSeek: (seconds: number) => void;
}

// Horizontal tidy-tree layout: root on the left, branches fanning out to
// the right. Plain SVG + React only — no diagram library.
const NODE_W = 196;
const NODE_H = 46;
const X_GAP = 72;
const Y_GAP = 16;
const PAD = 24;
const MAX_LABEL_CHARS = 26;

interface PlacedNode {
  node: MindMapNode | null; // null = the root
  label: string;
  timestampSeconds?: number | null;
  path: string;
  depth: number;
  x: number;
  y: number;
  hasChildren: boolean;
  childCount: number;
}

function truncateLabel(label: string): string {
  return label.length > MAX_LABEL_CHARS ? `${label.slice(0, MAX_LABEL_CHARS - 1).trimEnd()}…` : label;
}

export const MindMapDiagram: React.FC<MindMapProps> = ({ mindmap, onSeek }) => {
  // Collapsed branches, keyed by node path ("0-1-2" = root child 0, its
  // child 1, its child 2). The root itself is never collapsed.
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  // Pan/zoom transform applied to the inner <g> (viewBox units).
  const [view, setView] = useState({ x: 0, y: 0, k: 1 });
  const svgRef = useRef<SVGSVGElement>(null);
  const dragRef = useRef<{ px: number; py: number; moved: boolean } | null>(null);
  // Set on pointer-up when the gesture was a drag, so the click that
  // follows it does not seek. Cleared on the next pointer-down.
  const suppressClickRef = useRef(false);

  const toggleCollapsed = (path: string) => {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  };

  const layout = useMemo(() => {
    const placed: PlacedNode[] = [];
    const edges: { from: PlacedNode; to: PlacedNode }[] = [];
    let leafY = PAD;

    const place = (
      node: MindMapNode | null,
      label: string,
      timestampSeconds: number | null | undefined,
      path: string,
      depth: number,
      parent: PlacedNode | null
    ): PlacedNode => {
      const kids = node === null ? mindmap.children : node.children;
      const isCollapsed = path !== 'root' && collapsed.has(path);
      const visibleKids = isCollapsed ? [] : kids;
      const self: PlacedNode = {
        node,
        label,
        timestampSeconds,
        path,
        depth,
        x: PAD + depth * (NODE_W + X_GAP),
        y: 0,
        hasChildren: kids.length > 0,
        childCount: kids.length,
      };
      placed.push(self);
      if (parent) edges.push({ from: parent, to: self });
      if (visibleKids.length === 0) {
        self.y = leafY;
        leafY += NODE_H + Y_GAP;
        return self;
      }
      const placedKids = visibleKids.map((c, i) =>
        place(c, c.label, c.timestamp_seconds, `${path}-${i}`, depth + 1, self)
      );
      self.y = (placedKids[0].y + placedKids[placedKids.length - 1].y) / 2;
      return self;
    };

    place(null, mindmap.root, null, 'root', 0, null);
    const maxDepth = placed.reduce((m, p) => Math.max(m, p.depth), 0);
    const contentW = PAD * 2 + (maxDepth + 1) * NODE_W + maxDepth * X_GAP;
    const contentH = Math.max(leafY - Y_GAP + PAD, 320);
    return { placed, edges, contentW, contentH };
  }, [mindmap, collapsed]);

  const zoomBy = (factor: number) => {
    setView((v) => ({ ...v, k: Math.min(2.5, Math.max(0.3, v.k * factor)) }));
  };
  const resetView = () => setView({ x: 0, y: 0, k: 1 });

  const onPointerDown = (e: React.PointerEvent<SVGSVGElement>) => {
    suppressClickRef.current = false;
    dragRef.current = { px: e.clientX, py: e.clientY, moved: false };
    (e.target as Element).setPointerCapture?.(e.pointerId);
  };
  const onPointerMove = (e: React.PointerEvent<SVGSVGElement>) => {
    const drag = dragRef.current;
    if (!drag) return;
    const svg = svgRef.current;
    if (!svg) return;
    const rect = svg.getBoundingClientRect();
    const scale = layout.contentW / rect.width;
    const dx = (e.clientX - drag.px) * scale;
    const dy = (e.clientY - drag.py) * scale;
    if (Math.abs(e.clientX - drag.px) + Math.abs(e.clientY - drag.py) > 4) drag.moved = true;
    drag.px = e.clientX;
    drag.py = e.clientY;
    setView((v) => ({ ...v, x: v.x + dx, y: v.y + dy }));
  };
  const onPointerUp = () => {
    if (dragRef.current?.moved) suppressClickRef.current = true;
    dragRef.current = null;
  };
  const onWheel = (e: React.WheelEvent<SVGSVGElement>) => {
    // Wheel zooms (centred); drag pans. Prevents the page scrolling away
    // while the user zooms the map.
    e.preventDefault();
    zoomBy(e.deltaY < 0 ? 1.12 : 1 / 1.12);
  };

  const handleNodeClick = (p: PlacedNode) => {
    // A drag that ends on a node must not seek.
    if (suppressClickRef.current) return;
    if (p.timestampSeconds != null) onSeek(p.timestampSeconds);
  };

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs font-mono text-neutral-500">
          Click a node with a timestamp to jump to that moment · drag to pan · scroll to zoom
        </p>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => zoomBy(1 / 1.25)}
            aria-label="Zoom out"
            className="w-7 h-7 rounded-sm bg-white border border-neutral-300 text-neutral-950 hover:border-neutral-950 text-sm font-mono font-bold transition-colors cursor-pointer"
          >
            −
          </button>
          <span className="w-11 text-center text-[11px] font-mono text-neutral-500">
            {Math.round(view.k * 100)}%
          </span>
          <button
            type="button"
            onClick={() => zoomBy(1.25)}
            aria-label="Zoom in"
            className="w-7 h-7 rounded-sm bg-white border border-neutral-300 text-neutral-950 hover:border-neutral-950 text-sm font-mono font-bold transition-colors cursor-pointer"
          >
            +
          </button>
          <button
            type="button"
            onClick={resetView}
            className="px-2.5 h-7 rounded-sm bg-white border border-neutral-300 text-neutral-950 hover:border-neutral-950 text-[11px] font-mono font-medium transition-colors cursor-pointer"
          >
            Reset view
          </button>
        </div>
      </div>

      <div className="rounded-sm border border-neutral-300 overflow-hidden bg-white">
        <svg
          ref={svgRef}
          viewBox={`0 0 ${layout.contentW} ${layout.contentH}`}
          className="w-full h-[480px] touch-none select-none cursor-grab active:cursor-grabbing"
          role="img"
          aria-label={`Mind-map of ${mindmap.root}`}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerLeave={onPointerUp}
          onWheel={onWheel}
        >
          <g transform={`translate(${view.x},${view.y}) scale(${view.k})`}>
            {layout.edges.map((e, i) => {
              const x1 = e.from.x + NODE_W;
              const y1 = e.from.y + NODE_H / 2;
              const x2 = e.to.x;
              const y2 = e.to.y + NODE_H / 2;
              const mx = (x1 + x2) / 2;
              return (
                <path
                  key={i}
                  d={`M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`}
                  fill="none"
                  stroke="#d4d4d4"
                  strokeWidth={1.5}
                />
              );
            })}

            {layout.placed.map((p) => {
              const isRoot = p.depth === 0;
              const clickable = p.timestampSeconds != null;
              const isCollapsed = collapsed.has(p.path);
              return (
                <g key={p.path} transform={`translate(${p.x},${p.y})`}>
                  <title>
                    {p.label}
                    {clickable ? ` — click to jump to ${formatTimestamp(p.timestampSeconds!)}` : ''}
                  </title>
                  <rect
                    width={NODE_W}
                    height={NODE_H}
                    rx={6}
                    fill={isRoot ? '#0a0a0a' : '#ffffff'}
                    stroke={isRoot ? '#0a0a0a' : '#d4d4d4'}
                    strokeWidth={isRoot ? 1 : 1.5}
                    style={clickable ? { cursor: 'pointer' } : undefined}
                    onClick={() => handleNodeClick(p)}
                  />
                  <text
                    x={12}
                    y={clickable ? 20 : 28}
                    fontSize={12}
                    fontWeight={isRoot || p.depth === 1 ? 700 : 500}
                    fill={isRoot ? '#ffffff' : '#0a0a0a'}
                    style={clickable ? { cursor: 'pointer' } : undefined}
                    onClick={() => handleNodeClick(p)}
                  >
                    {truncateLabel(p.label)}
                  </text>
                  {clickable && (
                    <text
                      x={12}
                      y={37}
                      fontSize={10}
                      fontFamily="monospace"
                      fill={isRoot ? '#a3a3a3' : '#737373'}
                      style={{ cursor: 'pointer' }}
                      onClick={() => handleNodeClick(p)}
                    >
                      ▶ {formatTimestamp(p.timestampSeconds!)}
                    </text>
                  )}
                  {p.hasChildren && (
                    <g
                      transform={`translate(${NODE_W - 2},${NODE_H / 2})`}
                      style={{ cursor: 'pointer' }}
                      onClick={(e) => {
                        e.stopPropagation();
                        toggleCollapsed(p.path);
                      }}
                    >
                      <title>{isCollapsed ? `Expand (${p.childCount} sub-points)` : 'Collapse branch'}</title>
                      <circle r={10} fill="#0a0a0a" stroke="#ffffff" strokeWidth={2} />
                      <text
                        textAnchor="middle"
                        dy={4}
                        fontSize={12}
                        fontWeight={700}
                        fill="#ffffff"
                        style={{ pointerEvents: 'none' }}
                      >
                        {isCollapsed ? '+' : '−'}
                      </text>
                    </g>
                  )}
                </g>
              );
            })}
          </g>
        </svg>
      </div>
    </div>
  );
};
