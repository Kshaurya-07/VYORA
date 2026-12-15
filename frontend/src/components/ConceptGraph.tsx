import React, { useMemo, useRef, useState } from 'react';
import { ConceptGraph, ConceptNode, ConceptRelation, ConceptRelationType } from '../lib/types';
import { formatTimestamp } from './VideoPlayer';

interface ConceptGraphProps {
  graph: ConceptGraph;
  onSeek: (seconds: number) => void;
}

// Interactive concept graph (step 4, EDT-013): concepts as clickable
// nodes, typed relations as directed, colour-coded edges. Layered layout
// (parents / prerequisites on the left, children / outcomes on the
// right) computed in plain TypeScript — SVG + React only, no diagram
// library. Clicking a concept opens its detail panel: explanation,
// related concepts (click to move through the graph), and a timestamp
// jump into the lecture when one is known.
const NODE_W = 198;
const NODE_H = 56;
const X_GAP = 96;
const Y_GAP = 22;
const PAD = 28;
const MAX_LABEL_CHARS = 27;

const RELATION_STYLE: Record<ConceptRelationType, { color: string; label: string }> = {
  parent_of: { color: '#0a0a0a', label: 'parent of' },
  prerequisite_of: { color: '#b45309', label: 'prerequisite for' },
  part_of: { color: '#2563eb', label: 'part of' },
  leads_to: { color: '#059669', label: 'leads to' },
  example_of: { color: '#7c3aed', label: 'example of' },
  related_to: { color: '#a3a3a3', label: 'related to' },
};

/** Phrasing for the detail panel, from the selected concept's viewpoint. */
function relationPhrase(rel: ConceptRelation, outgoing: boolean): string {
  if (outgoing) {
    switch (rel.type) {
      case 'parent_of': return 'Parent of';
      case 'prerequisite_of': return 'Prerequisite for';
      case 'part_of': return 'Part of';
      case 'leads_to': return 'Leads to';
      case 'example_of': return 'Example of';
      default: return 'Related to';
    }
  }
  switch (rel.type) {
    case 'parent_of': return 'Child of';
    case 'prerequisite_of': return 'Needs first';
    case 'part_of': return 'Has part';
    case 'leads_to': return 'Comes from';
    case 'example_of': return 'Example';
    default: return 'Related to';
  }
}

/**
 * Layout direction of a relation as [earlier, later] concept ids, or null
 * when it carries no ordering (related_to). Parents, prerequisites,
 * wholes and general concepts sit left of their children, dependents,
 * parts and examples; leads_to flows left to right.
 */
function layoutDirection(rel: ConceptRelation): [string, string] | null {
  switch (rel.type) {
    case 'parent_of':
    case 'prerequisite_of':
    case 'leads_to':
      return [rel.source, rel.target];
    case 'part_of':
    case 'example_of':
      return [rel.target, rel.source];
    default:
      return null;
  }
}

interface PlacedConcept {
  concept: ConceptNode;
  layer: number;
  x: number;
  y: number;
}

function truncateLabel(label: string): string {
  return label.length > MAX_LABEL_CHARS
    ? `${label.slice(0, MAX_LABEL_CHARS - 1).trimEnd()}…`
    : label;
}

export const ConceptGraphDiagram: React.FC<ConceptGraphProps> = ({ graph, onSeek }) => {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  // Pan/zoom transform applied to the inner <g> (viewBox units).
  const [view, setView] = useState({ x: 0, y: 0, k: 1 });
  const svgRef = useRef<SVGSVGElement>(null);
  const dragRef = useRef<{ px: number; py: number; moved: boolean } | null>(null);
  const suppressClickRef = useRef(false);

  const byId = useMemo(
    () => new Map(graph.concepts.map((c) => [c.id, c])),
    [graph]
  );
  const relations = useMemo(
    () => graph.relations.filter((r) => byId.has(r.source) && byId.has(r.target)),
    [graph, byId]
  );

  // Default selection: the first core concept (importance 3), else the
  // first concept — the detail panel is never empty. A stale selection
  // (after Regenerate) falls back the same way.
  const selected: ConceptNode | undefined =
    (selectedId ? byId.get(selectedId) : undefined) ??
    graph.concepts.find((c) => c.importance >= 3) ??
    graph.concepts[0];

  const layout = useMemo(() => {
    // Longest-path layering over the ordering relations, relaxed a
    // bounded number of times so cyclic relations cannot loop forever.
    const layerOf = new Map<string, number>(graph.concepts.map((c) => [c.id, 0]));
    const ordering = relations
      .map(layoutDirection)
      .filter((d): d is [string, string] => d !== null);
    for (let pass = 0; pass < graph.concepts.length; pass += 1) {
      let changed = false;
      for (const [earlier, later] of ordering) {
        const next = (layerOf.get(earlier) ?? 0) + 1;
        if (next > (layerOf.get(later) ?? 0) && next <= graph.concepts.length) {
          layerOf.set(later, next);
          changed = true;
        }
      }
      if (!changed) break;
    }

    const layers = new Map<number, ConceptNode[]>();
    for (const concept of graph.concepts) {
      const layer = layerOf.get(concept.id) ?? 0;
      if (!layers.has(layer)) layers.set(layer, []);
      layers.get(layer)!.push(concept);
    }
    const layerNumbers = [...layers.keys()].sort((a, b) => a - b);
    // Compact layer numbers (a cycle can leave gaps).
    const compact = new Map(layerNumbers.map((n, i) => [n, i]));

    // Order inside a layer: core concepts first, then lecture order.
    for (const nodes of layers.values()) {
      nodes.sort(
        (a, b) =>
          b.importance - a.importance ||
          (a.timestamp_seconds ?? Number.MAX_SAFE_INTEGER) -
            (b.timestamp_seconds ?? Number.MAX_SAFE_INTEGER)
      );
    }
    // Two barycenter passes: pull each node towards the average row of
    // its neighbours so edges cross less.
    const rowOf = new Map<string, number>();
    const refreshRows = () => {
      for (const nodes of layers.values()) {
        nodes.forEach((c, i) => rowOf.set(c.id, i));
      }
    };
    refreshRows();
    const neighbours = new Map<string, string[]>();
    for (const rel of relations) {
      if (!neighbours.has(rel.source)) neighbours.set(rel.source, []);
      if (!neighbours.has(rel.target)) neighbours.set(rel.target, []);
      neighbours.get(rel.source)!.push(rel.target);
      neighbours.get(rel.target)!.push(rel.source);
    }
    for (let pass = 0; pass < 2; pass += 1) {
      for (const nodes of layers.values()) {
        const keyed = nodes.map((c, i) => {
          const rows = (neighbours.get(c.id) ?? [])
            .map((id) => rowOf.get(id))
            .filter((r): r is number => r !== undefined);
          const key = rows.length
            ? rows.reduce((sum, r) => sum + r, 0) / rows.length
            : i;
          return { c, i, key };
        });
        keyed.sort((a, b) => a.key - b.key || a.i - b.i);
        nodes.splice(0, nodes.length, ...keyed.map((k) => k.c));
        refreshRows();
      }
    }

    const maxRows = Math.max(1, ...[...layers.values()].map((n) => n.length));
    const contentH = Math.max(PAD * 2 + maxRows * NODE_H + (maxRows - 1) * Y_GAP, 340);
    const contentW =
      PAD * 2 + layerNumbers.length * NODE_W + Math.max(0, layerNumbers.length - 1) * X_GAP;

    const placed = new Map<string, PlacedConcept>();
    for (const [layer, nodes] of layers.entries()) {
      const col = compact.get(layer) ?? 0;
      const columnH = nodes.length * NODE_H + (nodes.length - 1) * Y_GAP;
      const startY = (contentH - columnH) / 2;
      nodes.forEach((concept, row) => {
        placed.set(concept.id, {
          concept,
          layer: col,
          x: PAD + col * (NODE_W + X_GAP),
          y: startY + row * (NODE_H + Y_GAP),
        });
      });
    }
    return { placed, contentW, contentH };
  }, [graph, relations]);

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
    const svg = svgRef.current;
    if (!drag || !svg) return;
    const rect = svg.getBoundingClientRect();
    const scale = layout.contentW / rect.width;
    const dx = (e.clientX - drag.px) * scale;
    const dy = (e.clientY - drag.py) * scale;
    if (Math.abs(e.clientX - drag.px) + Math.abs(e.clientY - drag.py) > 4) {
      drag.moved = true;
    }
    drag.px = e.clientX;
    drag.py = e.clientY;
    setView((v) => ({ ...v, x: v.x + dx, y: v.y + dy }));
  };
  const onPointerUp = () => {
    if (dragRef.current?.moved) suppressClickRef.current = true;
    dragRef.current = null;
  };
  const onWheel = (e: React.WheelEvent<SVGSVGElement>) => {
    e.preventDefault();
    zoomBy(e.deltaY < 0 ? 1.12 : 1 / 1.12);
  };

  const selectConcept = (id: string) => {
    if (suppressClickRef.current) return;
    setSelectedId(id);
  };

  const isIncident = (rel: ConceptRelation) =>
    selected !== undefined && (rel.source === selected.id || rel.target === selected.id);
  const relatedIds = useMemo(() => {
    const ids = new Set<string>();
    if (selected) {
      for (const rel of relations) {
        if (rel.source === selected.id) ids.add(rel.target);
        if (rel.target === selected.id) ids.add(rel.source);
      }
    }
    return ids;
  }, [relations, selected]);

  const presentTypes = useMemo(() => {
    const counts = new Map<ConceptRelationType, number>();
    for (const rel of relations) counts.set(rel.type, (counts.get(rel.type) ?? 0) + 1);
    return (Object.keys(RELATION_STYLE) as ConceptRelationType[]).filter((t) =>
      counts.has(t)
    );
  }, [relations]);

  if (graph.concepts.length === 0) {
    return (
      <p className="text-xs text-neutral-500 font-mono py-8">
        No concepts could be extracted from this lecture yet.
      </p>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs font-mono text-neutral-500">
          Click a concept to see what it means and how it connects · drag to pan · scroll to zoom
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

      {/* Relation legend — only the types actually present in this graph. */}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
        {presentTypes.map((type) => (
          <span key={type} className="flex items-center gap-1.5 text-[11px] font-mono text-neutral-600">
            <span
              className="inline-block w-5 h-0 border-t-2"
              style={{ borderColor: RELATION_STYLE[type].color }}
            />
            {RELATION_STYLE[type].label}
          </span>
        ))}
        <span className="text-[11px] font-mono text-neutral-400">
          {graph.concepts.length} concepts · {relations.length} relations
        </span>
      </div>

      <div className="grid gap-3 lg:grid-cols-[minmax(0,1fr)_300px] items-start">
        <div className="rounded-sm border border-neutral-300 overflow-hidden bg-white">
          <svg
            ref={svgRef}
            viewBox={`0 0 ${layout.contentW} ${layout.contentH}`}
            className="w-full h-[480px] touch-none select-none cursor-grab active:cursor-grabbing"
            role="img"
            aria-label={`Concept graph of ${graph.title}`}
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={onPointerUp}
            onPointerLeave={onPointerUp}
            onWheel={onWheel}
          >
            <defs>
              {(Object.keys(RELATION_STYLE) as ConceptRelationType[]).map((type) => (
                <marker
                  key={type}
                  id={`concept-arrow-${type}`}
                  viewBox="0 0 10 10"
                  refX="9"
                  refY="5"
                  markerWidth="7"
                  markerHeight="7"
                  orient="auto-start-reverse"
                >
                  <path d="M 0 0 L 10 5 L 0 10 z" fill={RELATION_STYLE[type].color} />
                </marker>
              ))}
            </defs>
            <g transform={`translate(${view.x},${view.y}) scale(${view.k})`}>
              {relations.map((rel, i) => {
                const from = layout.placed.get(rel.source);
                const to = layout.placed.get(rel.target);
                if (!from || !to) return null;
                const incident = isIncident(rel);
                const dimmed = selected !== undefined && !incident;
                const style = RELATION_STYLE[rel.type];
                // Edges normally flow left -> right; a relation pointing
                // back to an earlier layer leaves from the left side.
                const forward = to.x >= from.x;
                const x1 = forward ? from.x + NODE_W : from.x;
                const y1 = from.y + NODE_H / 2;
                const x2 = forward ? to.x - 4 : to.x + NODE_W + 4;
                const y2 = to.y + NODE_H / 2;
                const bend = Math.max(36, Math.abs(x2 - x1) / 2);
                const c1x = forward ? x1 + bend : x1 - bend;
                const c2x = forward ? x2 - bend : x2 + bend;
                const midX = (x1 + x2) / 2;
                const midY = (y1 + y2) / 2;
                return (
                  <g key={`${rel.source}-${rel.target}-${rel.type}-${i}`} opacity={dimmed ? 0.18 : 1}>
                    <title>
                      {byId.get(rel.source)?.label} — {style.label} — {byId.get(rel.target)?.label}
                    </title>
                    <path
                      d={`M ${x1} ${y1} C ${c1x} ${y1}, ${c2x} ${y2}, ${x2} ${y2}`}
                      fill="none"
                      stroke={style.color}
                      strokeWidth={incident ? 2.4 : 1.5}
                      strokeDasharray={rel.type === 'related_to' ? '5 4' : undefined}
                      markerEnd={`url(#concept-arrow-${rel.type})`}
                    />
                    {(incident || rel.label) && (
                      <text
                        x={midX}
                        y={midY - 4}
                        textAnchor="middle"
                        fontSize={10}
                        fontFamily="monospace"
                        fill={style.color}
                        stroke="#ffffff"
                        strokeWidth={3}
                        paintOrder="stroke"
                      >
                        {rel.label || style.label}
                      </text>
                    )}
                  </g>
                );
              })}

              {[...layout.placed.values()].map(({ concept, x, y }) => {
                const isSelected = selected?.id === concept.id;
                const isRelated = relatedIds.has(concept.id);
                const dimmed = selected !== undefined && !isSelected && !isRelated;
                return (
                  <g
                    key={concept.id}
                    transform={`translate(${x},${y})`}
                    opacity={dimmed ? 0.35 : 1}
                    role="button"
                    tabIndex={0}
                    aria-label={`Concept: ${concept.label}`}
                    style={{ cursor: 'pointer', outline: 'none' }}
                    onClick={() => selectConcept(concept.id)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        setSelectedId(concept.id);
                      }
                    }}
                  >
                    <title>{concept.label}{concept.explanation ? ` — ${concept.explanation}` : ''}</title>
                    <rect
                      width={NODE_W}
                      height={NODE_H}
                      rx={6}
                      fill={isSelected ? '#0a0a0a' : '#ffffff'}
                      stroke={isSelected ? '#0a0a0a' : isRelated ? '#525252' : '#d4d4d4'}
                      strokeWidth={isSelected || concept.importance >= 3 ? 2 : 1.5}
                    />
                    <text
                      x={12}
                      y={concept.timestamp_seconds != null || concept.chapter ? 24 : 34}
                      fontSize={12.5}
                      fontWeight={concept.importance >= 3 ? 700 : 600}
                      fill={isSelected ? '#ffffff' : '#0a0a0a'}
                    >
                      {truncateLabel(concept.label)}
                    </text>
                    {(concept.timestamp_seconds != null || concept.chapter) && (
                      <text
                        x={12}
                        y={42}
                        fontSize={10}
                        fontFamily="monospace"
                        fill={isSelected ? '#a3a3a3' : '#737373'}
                      >
                        {concept.timestamp_seconds != null
                          ? `▶ ${formatTimestamp(concept.timestamp_seconds)}`
                          : ''}
                        {concept.timestamp_seconds != null && concept.chapter ? ' · ' : ''}
                        {concept.chapter ? truncateLabel(concept.chapter) : ''}
                      </text>
                    )}
                    {/* Importance dots: 3 = core concept. */}
                    {[0, 1, 2].map((dot) => (
                      <circle
                        key={dot}
                        cx={NODE_W - 14 - dot * 11}
                        cy={14}
                        r={3}
                        fill={
                          dot < concept.importance
                            ? isSelected
                              ? '#ffffff'
                              : '#0a0a0a'
                            : isSelected
                              ? '#525252'
                              : '#e5e5e5'
                        }
                      />
                    ))}
                  </g>
                );
              })}
            </g>
          </svg>
        </div>

        {/* Detail panel for the clicked concept. */}
        {selected && (
          <aside className="rounded-sm border border-neutral-300 bg-white p-4 space-y-3">
            <div>
              <span className="text-[10px] font-mono uppercase tracking-widest text-neutral-400">
                {selected.importance >= 3
                  ? 'Core concept'
                  : selected.importance === 2
                    ? 'Important concept'
                    : 'Supporting concept'}
              </span>
              <h4 className="text-base font-bold text-neutral-950 leading-snug">
                {selected.label}
              </h4>
              {selected.chapter && (
                <p className="text-[11px] font-mono text-neutral-500 mt-0.5">
                  From: {selected.chapter}
                </p>
              )}
            </div>
            {selected.explanation && (
              <p className="text-sm text-neutral-700 leading-relaxed">
                {selected.explanation}
              </p>
            )}
            {selected.timestamp_seconds != null && (
              <button
                type="button"
                onClick={() => onSeek(selected.timestamp_seconds!)}
                className="px-3 py-1.5 rounded-sm bg-neutral-950 text-white hover:bg-neutral-800 text-[11px] font-mono font-medium transition-colors cursor-pointer"
              >
                ▶ Jump to {formatTimestamp(selected.timestamp_seconds)} in the lecture
              </button>
            )}
            <div className="space-y-1.5">
              <h5 className="text-[11px] font-mono font-semibold uppercase tracking-wider text-neutral-500">
                How it connects
              </h5>
              {relations.filter((r) => r.source === selected.id || r.target === selected.id)
                .length === 0 ? (
                <p className="text-xs text-neutral-500">
                  No relations extracted for this concept.
                </p>
              ) : (
                relations
                  .filter((r) => r.source === selected.id || r.target === selected.id)
                  .map((rel, i) => {
                    const outgoing = rel.source === selected.id;
                    const other = byId.get(outgoing ? rel.target : rel.source);
                    if (!other) return null;
                    return (
                      <button
                        key={`${rel.source}-${rel.target}-${rel.type}-${i}`}
                        type="button"
                        onClick={() => setSelectedId(other.id)}
                        className="flex w-full items-center gap-2 rounded-sm border border-neutral-200 hover:border-neutral-950 px-2.5 py-1.5 text-left transition-colors cursor-pointer bg-white"
                      >
                        <span
                          className="inline-block w-4 shrink-0 border-t-2"
                          style={{ borderColor: RELATION_STYLE[rel.type].color }}
                        />
                        <span className="text-[11px] font-mono text-neutral-500 shrink-0">
                          {relationPhrase(rel, outgoing)}
                        </span>
                        <span className="text-xs font-semibold text-neutral-950 truncate">
                          {other.label}
                        </span>
                      </button>
                    );
                  })
              )}
            </div>
          </aside>
        )}
      </div>
    </div>
  );
};
