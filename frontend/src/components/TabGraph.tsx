import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import cytoscape, { type Core, type ElementDefinition, type EventObject, type NodeSingular } from 'cytoscape';
import fcose from 'cytoscape-fcose';
import {
  ChevronDown,
  ChevronUp,
  Download,
  FileCode2,
  FileJson2,
  Layers,
  LibraryBig,
  Maximize,
  Minus,
  Network,
  Plus,
  RotateCcw,
  Search,
  SlidersHorizontal,
  Star,
  X,
} from 'lucide-react';
import ScopeCheck from './ScopeCheck';
import { api, type GraphData, type GraphNode } from '../api/client';
import { BRAND, STANCE_COLORS, STANCE_LABELS, THEMES, clusterColor, type ThemeMode } from '../theme/tokens';
import { errorMessage, openDownload, truncate } from '../lib/format';
import { useApp } from '../lib/store';
import {
  EmptyState,
  ErrorState,
  InlineError,
  LoadingState,
  MenuItem,
  Popover,
  ProgressBar,
  Spinner,
  useDebounced,
  useMediaQuery,
} from '../lib/ui';

let fcoseRegistered = false;
function ensureFcose(): void {
  if (fcoseRegistered) return;
  cytoscape.use(fcose);
  fcoseRegistered = true;
}

type SizeBy = 'pagerank' | 'citations' | 'velocity';
type Positions = Record<string, [number, number]>;

const SIZE_OPTIONS: { id: SizeBy; label: string; hint: string }[] = [
  { id: 'pagerank', label: 'Influence', hint: 'PageRank within this citation graph' },
  { id: 'citations', label: 'Citations', hint: 'Total citation count' },
  { id: 'velocity', label: 'Momentum', hint: 'Citations per year over the last two years' },
];

const FONT_STACK = '-apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, Helvetica, Arial, sans-serif';

// ───────────────────────────── Layout persistence ─────────────────────────────

function loadPositions(workspaceId: string): Positions {
  try {
    const raw = window.localStorage.getItem(`ros.layout.${workspaceId}`);
    return raw ? (JSON.parse(raw) as Positions) : {};
  } catch {
    return {};
  }
}

function savePositions(workspaceId: string, cy: Core): void {
  const out: Positions = {};
  cy.nodes().forEach((n) => {
    const p = n.position();
    out[n.id()] = [Math.round(p.x), Math.round(p.y)];
  });
  try {
    window.localStorage.setItem(`ros.layout.${workspaceId}`, JSON.stringify(out));
  } catch {
    /* storage full / private mode: the layout is simply recomputed next time */
  }
}

// ───────────────────────────── Element + style builders ─────────────────────────────

function sizeValues(nodes: GraphNode[], by: SizeBy): Map<string, number> {
  const out = new Map<string, number>();
  if (by === 'pagerank') {
    for (const n of nodes) out.set(n.id, Math.sqrt(Math.min(1, Math.max(0, n.pagerank))));
    return out;
  }
  const raw = (n: GraphNode) => Math.log1p(Math.max(0, by === 'citations' ? n.citation_count : n.velocity));
  const max = Math.max(1e-9, ...nodes.map(raw));
  for (const n of nodes) out.set(n.id, raw(n) / max);
  return out;
}

function nodeData(n: GraphNode, size: number, colorIndex: number | null, mode: ThemeMode, prominent: boolean) {
  return {
    id: n.id,
    label: truncate(n.title, 46),
    color: clusterColor(colorIndex, mode),
    size,
    // The most influential papers are always labelled; the rest appear as you zoom in
    // (Cytoscape hides labels whose on-screen size is below 'min-zoomed-font-size').
    fontSize: prominent ? Math.round(13 + 9 * size) : 8,
    prominent,
    role: n.role,
    cluster: n.cluster ?? -1,
    isNew: n.is_new,
    starred: n.starred,
    retracted: n.is_retracted,
  };
}

function buildStyle(mode: ThemeMode): cytoscape.StylesheetJson {
  const t = THEMES[mode];
  const stanceEdge = (stance: keyof typeof STANCE_COLORS) => ({
    selector: `edge[stance = "${stance}"]`,
    style: {
      'line-color': STANCE_COLORS[stance],
      'target-arrow-color': STANCE_COLORS[stance],
      width: 2,
      opacity: 0.9,
    },
  });
  const sheet = [
    {
      selector: 'node',
      style: {
        width: 'mapData(size, 0, 1, 16, 62)',
        height: 'mapData(size, 0, 1, 16, 62)',
        'background-color': 'data(color)',
        'border-width': 1.5,
        'border-color': t.graphNodeBorder,
        label: 'data(label)',
        'font-size': 'data(fontSize)',
        'font-family': FONT_STACK,
        'font-weight': 500,
        color: t.graphLabel,
        'text-outline-color': t.graphLabelOutline,
        'text-outline-width': 2,
        'text-outline-opacity': 0.92,
        'text-valign': 'bottom',
        'text-halign': 'center',
        'text-margin-y': 5,
        'text-wrap': 'ellipsis',
        'text-max-width': '170px',
        // Cytoscape compares this against font-size × 2^ceil(log2(zoom × devicePixelRatio)), so the
        // threshold scales with the display's pixel ratio: 8px labels appear once zoom passes 100%.
        'min-zoomed-font-size': 12 * (typeof window !== 'undefined' ? window.devicePixelRatio || 1 : 1),
        'overlay-opacity': 0,
        'underlay-opacity': 0,
        'transition-property': 'opacity',
        'transition-duration': '0.12s',
      },
    },
    { selector: 'node[?prominent]', style: { 'min-zoomed-font-size': 0 } },
    { selector: 'node[role = "seed"]', style: { 'border-width': 3, 'border-color': t.graphLabel } },
    { selector: 'node[role = "manual"]', style: { 'border-width': 3, 'border-color': t.graphLabel, 'border-style': 'double' } },
    {
      selector: 'node[?isNew]',
      style: { 'underlay-color': BRAND.teal, 'underlay-opacity': 0.38, 'underlay-padding': 9, 'underlay-shape': 'ellipse' },
    },
    { selector: 'node[?starred]', style: { 'border-width': 3.5, 'border-color': BRAND.accent } },
    { selector: 'node[?retracted]', style: { 'border-width': 3.5, 'border-color': BRAND.coral, 'border-style': 'dashed' } },
    {
      selector: 'edge',
      style: {
        width: 1,
        'line-color': t.graphEdge,
        'target-arrow-color': t.graphEdge,
        'target-arrow-shape': 'triangle',
        'arrow-scale': 0.6,
        'curve-style': 'straight',
        opacity: 0.5,
        'overlay-opacity': 0,
      },
    },
    // Secondary citations stay in the layout but recede, so dense maps do not turn into a hairball.
    { selector: 'edge[?minor]', style: { width: 0.6, opacity: 0.1, 'target-arrow-shape': 'none' } },
    stanceEdge('supporting'),
    stanceEdge('extending'),
    stanceEdge('contrasting'),
    { selector: 'edge[?isNew]', style: { 'line-style': 'dashed' } },
    { selector: 'node.dim', style: { opacity: 0.12, 'text-opacity': 0 } },
    { selector: 'edge.dim', style: { opacity: 0.05 } },
    { selector: 'node.near', style: { 'min-zoomed-font-size': 0 } },
    { selector: 'edge.near', style: { opacity: 1, width: 2.4, 'z-index': 9, 'target-arrow-shape': 'triangle' } },
    {
      selector: 'node.picked',
      style: {
        'border-width': 4,
        'border-color': BRAND.accent,
        'underlay-color': BRAND.accent,
        'underlay-opacity': 0.32,
        'underlay-padding': 11,
        'underlay-shape': 'ellipse',
        'min-zoomed-font-size': 0,
        'z-index': 10,
      },
    },
  ];
  return sheet as unknown as cytoscape.StylesheetJson;
}

function layoutOptions(opts: { randomize: boolean; fit: boolean; fixed?: { nodeId: string; position: { x: number; y: number } }[] }) {
  const sameCluster = (edge: cytoscape.EdgeSingular) => {
    const a = edge.source().data('cluster') as number;
    const b = edge.target().data('cluster') as number;
    return a >= 0 && a === b;
  };
  return {
    name: 'fcose',
    quality: 'default',
    randomize: opts.randomize,
    animate: false,
    fit: opts.fit,
    padding: 48,
    nodeDimensionsIncludeLabels: false,
    packComponents: true,
    nodeRepulsion: () => 42000,
    // Short, stiff edges inside a cluster and long, slack ones between clusters pull
    // each community together without needing compound nodes.
    idealEdgeLength: (edge: cytoscape.EdgeSingular) => (sameCluster(edge) ? 110 : 340),
    edgeElasticity: (edge: cytoscape.EdgeSingular) => (sameCluster(edge) ? 0.35 : 0.02),
    gravity: 0.18,
    gravityRange: 3.8,
    nodeSeparation: 140,
    numIter: 2500,
    fixedNodeConstraint: opts.fixed && opts.fixed.length > 0 ? opts.fixed : undefined,
  } as unknown as cytoscape.LayoutOptions;
}

// ───────────────────────────── Component ─────────────────────────────

interface Hover {
  x: number;
  y: number;
  node: GraphNode;
}

export default function TabGraph() {
  const {
    currentId,
    workspace,
    graph,
    graphError,
    reloadGraph,
    theme,
    selectedPaperId,
    openPaper,
    job,
    startJob,
    logs,
    reportError,
  } = useApp();
  const wide = useMediaQuery('(min-width: 768px)');
  const finePointer = useMediaQuery('(hover: hover) and (pointer: fine)');

  const hostRef = useRef<HTMLDivElement>(null);
  const cyRef = useRef<Core | null>(null);
  const layoutFor = useRef<string | null>(null);
  const needsFit = useRef(false);
  const themeRef = useRef(theme);
  themeRef.current = theme;
  const openPaperRef = useRef(openPaper);
  openPaperRef.current = openPaper;
  const graphRef = useRef<GraphData | null>(graph);
  graphRef.current = graph;
  const currentIdRef = useRef(currentId);
  currentIdRef.current = currentId;

  const [sizeBy, setSizeBy] = useState<SizeBy>('pagerank');
  const [search, setSearch] = useState('');
  const [clusterFilter, setClusterFilter] = useState<number[]>([]);
  const [yearMin, setYearMin] = useState('');
  const [yearMax, setYearMax] = useState('');
  const [newOnly, setNewOnly] = useState(false);
  const [starredOnly, setStarredOnly] = useState(false);
  const [legendOpen, setLegendOpen] = useState(true);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const [hover, setHover] = useState<Hover | null>(null);
  const filtersBtn = useRef<HTMLButtonElement>(null);
  const exportBtn = useRef<HTMLButtonElement>(null);
  const addBtn = useRef<HTMLButtonElement>(null);

  useEffect(() => setLegendOpen(wide), [wide]);

  // Reset view filters when switching workspace.
  useEffect(() => {
    setSearch('');
    setClusterFilter([]);
    setYearMin('');
    setYearMax('');
    setNewOnly(false);
    setStarredOnly(false);
    setHover(null);
  }, [currentId]);

  const { run: persistSoon } = useDebounced(() => {
    if (cyRef.current && currentIdRef.current) savePositions(currentIdRef.current, cyRef.current);
  }, 500);

  const hasNodes = (graph?.nodes.length ?? 0) > 0;

  // ── Create the Cytoscape instance once the host element exists ──
  useEffect(() => {
    if (!hasNodes || !hostRef.current || cyRef.current) return;
    ensureFcose();
    const cy = cytoscape({
      container: hostRef.current,
      elements: [],
      style: buildStyle(themeRef.current),
      minZoom: 0.08,
      maxZoom: 4,
      boxSelectionEnabled: false,
      selectionType: 'single',
      autounselectify: true,
      pixelRatio: 'auto',
    });
    cyRef.current = cy;

    cy.on('tap', 'node', (evt: EventObject) => {
      openPaperRef.current((evt.target as NodeSingular).id());
    });
    cy.on('tap', (evt: EventObject) => {
      if (evt.target === cy) openPaperRef.current(null);
    });
    cy.on('dragfree', 'node', () => persistSoon());
    cy.on('mouseover', 'node', (evt: EventObject) => {
      const node = evt.target as NodeSingular;
      const data = graphRef.current?.nodes.find((n) => n.id === node.id());
      if (!data) return;
      const p = node.renderedPosition();
      setHover({ x: p.x, y: p.y - node.renderedHeight() / 2, node: data });
      if (hostRef.current) hostRef.current.style.cursor = 'pointer';
    });
    cy.on('mouseout', 'node', () => {
      setHover(null);
      if (hostRef.current) hostRef.current.style.cursor = '';
    });
    cy.on('viewport', () => setHover(null));

    // The tab stays mounted while hidden. A layout that ran at zero size cannot fit the
    // viewport, so the fit is replayed the first time the canvas has real dimensions.
    const observer = new ResizeObserver(() => {
      cy.resize();
      if (needsFit.current && cy.width() > 0 && cy.height() > 0) {
        needsFit.current = false;
        cy.fit(undefined, 48);
      }
    });
    observer.observe(hostRef.current);

    return () => {
      observer.disconnect();
      cy.destroy();
      cyRef.current = null;
      layoutFor.current = null;
    };
  }, [hasNodes, persistSoon]);

  // ── Sync graph data into Cytoscape, laying out only what is new ──
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy || !graph || !currentId) return;

    const sizes = sizeValues(graph.nodes, sizeBy);
    const colorOf = new Map(graph.clusters.map((c) => [c.id, c.color_index]));
    const prominent = new Set(
      [...sizes.entries()]
        .sort((x, y) => y[1] - x[1])
        .slice(0, 14)
        .map(([id]) => id),
    );
    const wanted = new Set(graph.nodes.map((n) => n.id));
    const switching = layoutFor.current !== currentId;
    const stored = switching ? loadPositions(currentId) : {};

    cy.startBatch();
    if (switching) cy.elements().remove();
    cy.nodes().forEach((n) => {
      if (!wanted.has(n.id())) n.remove();
    });

    const placed: string[] = [];
    const fresh: string[] = [];
    const additions: ElementDefinition[] = [];
    for (const n of graph.nodes) {
      const data = nodeData(n, sizes.get(n.id) ?? 0, n.cluster === null ? null : colorOf.get(n.cluster) ?? n.cluster, theme, prominent.has(n.id));
      const existing = cy.getElementById(n.id);
      if (existing.nonempty()) {
        existing.data(data);
        placed.push(n.id);
        continue;
      }
      const pos = stored[n.id];
      if (pos) {
        additions.push({ group: 'nodes', data, position: { x: pos[0], y: pos[1] } });
        placed.push(n.id);
      } else {
        additions.push({ group: 'nodes', data });
        fresh.push(n.id);
      }
    }
    cy.add(additions);

    const wantedEdges = new Set(graph.edges.map((e) => e.id));
    cy.edges().forEach((e) => {
      if (!wantedEdges.has(e.id())) e.remove();
    });
    const edgeAdds: ElementDefinition[] = [];
    // Backbone: per citing paper, its three most influential references; audited and new links always count.
    const rankOf = new Map(graph.nodes.map((n) => [n.id, n.pagerank]));
    const outgoing = new Map<string, { id: string; rank: number }[]>();
    for (const e of graph.edges) {
      if (!wanted.has(e.source) || !wanted.has(e.target)) continue;
      const list = outgoing.get(e.source) ?? [];
      list.push({ id: e.id, rank: rankOf.get(e.target) ?? 0 });
      outgoing.set(e.source, list);
    }
    const backbone = new Set<string>();
    outgoing.forEach((list) => {
      list.sort((a, b) => b.rank - a.rank);
      for (const item of list.slice(0, 3)) backbone.add(item.id);
    });
    const dense = graph.edges.length > 180;
    for (const e of graph.edges) {
      if (!wanted.has(e.source) || !wanted.has(e.target)) continue;
      const minor = dense && !backbone.has(e.id) && !e.stance && !e.is_new;
      const data = { id: e.id, source: e.source, target: e.target, stance: e.stance ?? 'none', isNew: e.is_new, minor };
      const existing = cy.getElementById(e.id);
      if (existing.nonempty()) existing.data(data);
      else edgeAdds.push({ group: 'edges', data });
    }
    cy.add(edgeAdds);
    cy.endBatch();

    if (fresh.length > 0) {
      const incremental = placed.length > 0 && fresh.length <= placed.length;
      if (incremental) {
        // Start each new node beside the papers it is connected to, then let fcose settle
        // only the newcomers while everything already on screen stays put.
        const fixed = placed.map((id) => ({ nodeId: id, position: { ...cy.getElementById(id).position() } }));
        const extent = cy.nodes().filter((n) => placed.includes(n.id())).boundingBox({});
        for (const id of fresh) {
          const node = cy.getElementById(id);
          const anchors = node.neighborhood('node').filter((n) => placed.includes(n.id()));
          let x = (extent.x1 + extent.x2) / 2;
          let y = (extent.y1 + extent.y2) / 2;
          if (anchors.nonempty()) {
            x = 0;
            y = 0;
            anchors.forEach((a) => {
              x += a.position('x');
              y += a.position('y');
            });
            x /= anchors.length;
            y /= anchors.length;
          }
          node.position({ x: x + (Math.random() - 0.5) * 120, y: y + (Math.random() - 0.5) * 120 });
        }
        cy.layout(layoutOptions({ randomize: false, fit: false, fixed })).run();
      } else {
        cy.layout(layoutOptions({ randomize: true, fit: true })).run();
      }
      savePositions(currentId, cy);
    } else if (switching) {
      cy.fit(undefined, 48);
    }
    if ((fresh.length > 0 || switching) && (cy.width() === 0 || cy.height() === 0)) needsFit.current = true;
    layoutFor.current = currentId;
  }, [graph, currentId, sizeBy, theme]);

  // ── Theme: restyle in place, never re-layout ──
  useEffect(() => {
    cyRef.current?.style(buildStyle(theme));
  }, [theme]);

  // ── Filters + selection → dim / highlight classes ──
  const filters = useMemo(() => {
    const q = search.trim().toLowerCase();
    const lo = /^\d{4}$/.test(yearMin) ? Number(yearMin) : null;
    const hi = /^\d{4}$/.test(yearMax) ? Number(yearMax) : null;
    const active = q !== '' || clusterFilter.length > 0 || lo !== null || hi !== null || newOnly || starredOnly;
    const pass = (n: GraphNode): boolean => {
      if (clusterFilter.length > 0 && (n.cluster === null || !clusterFilter.includes(n.cluster))) return false;
      if (newOnly && !n.is_new) return false;
      if (starredOnly && !n.starred) return false;
      if (lo !== null && (n.year === null || n.year < lo)) return false;
      if (hi !== null && (n.year === null || n.year > hi)) return false;
      if (q && !`${n.title} ${n.authors_short} ${n.venue}`.toLowerCase().includes(q)) return false;
      return true;
    };
    return { active, pass };
  }, [search, clusterFilter, yearMin, yearMax, newOnly, starredOnly]);

  const matchIds = useMemo(() => {
    if (!graph) return [] as string[];
    return graph.nodes.filter(filters.pass).map((n) => n.id);
  }, [graph, filters]);

  useEffect(() => {
    const cy = cyRef.current;
    if (!cy || !graph) return;
    const visible = new Set(matchIds);
    const picked = selectedPaperId ? cy.getElementById(selectedPaperId) : cy.collection();
    const hasPick = picked.nonempty();
    const near = hasPick ? picked.closedNeighborhood() : cy.collection();

    cy.batch(() => {
      cy.elements().removeClass('dim near picked');
      cy.nodes().forEach((n) => {
        const inFilter = visible.has(n.id());
        const inFocus = !hasPick || near.contains(n);
        if (!inFilter || !inFocus) n.addClass('dim');
      });
      cy.edges().forEach((e) => {
        const endsVisible = visible.has(e.source().id()) && visible.has(e.target().id());
        const inFocus = !hasPick || near.contains(e);
        if (!endsVisible || !inFocus) e.addClass('dim');
      });
      if (hasPick) {
        near.removeClass('dim').addClass('near');
        picked.removeClass('near').addClass('picked');
      }
    });

    // Bring a paper opened from another tab (matrix, chat, alerts) into view.
    if (hasPick) {
      const ext = cy.extent();
      const p = picked.position();
      if (p.x < ext.x1 || p.x > ext.x2 || p.y < ext.y1 || p.y > ext.y2) {
        cy.animate({ center: { eles: picked } }, { duration: 250 });
      }
    }
  }, [graph, matchIds, selectedPaperId]);

  // ── Toolbar actions ──
  const zoomBy = (factor: number) => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.zoom({ level: cy.zoom() * factor, renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 } });
  };
  const fit = () => {
    const cy = cyRef.current;
    if (!cy) return;
    const target = filters.active ? cy.nodes().filter((n) => matchIds.includes(n.id())) : cy.elements();
    cy.animate({ fit: { eles: target.nonempty() ? target : cy.elements(), padding: 48 } }, { duration: 250 });
  };
  const relayout = () => {
    const cy = cyRef.current;
    if (!cy || !currentId) return;
    cy.layout(layoutOptions({ randomize: true, fit: true })).run();
    savePositions(currentId, cy);
  };
  const onSearchSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (search.trim() && matchIds.length > 0) openPaper(matchIds[0]);
  };
  const toggleCluster = useCallback((id: number) => {
    setClusterFilter((prev) => (prev.includes(id) ? prev.filter((c) => c !== id) : [...prev, id]));
  }, []);
  const clearFilters = () => {
    setSearch('');
    setClusterFilter([]);
    setYearMin('');
    setYearMax('');
    setNewOnly(false);
    setStarredOnly(false);
  };

  const extraFilterCount = (yearMin ? 1 : 0) + (yearMax ? 1 : 0) + (newOnly ? 1 : 0) + (starredOnly ? 1 : 0);
  const yearBounds = useMemo(() => {
    const years = (graph?.nodes ?? []).map((n) => n.year).filter((y): y is number => y !== null);
    return years.length ? { min: Math.min(...years), max: Math.max(...years) } : null;
  }, [graph]);

  // ── Non-graph states ──
  if (!currentId) return null;
  if (graphError && !graph) {
    return <ErrorState title="Could not load the citation graph" message={graphError} onRetry={() => void reloadGraph()} />;
  }
  if (!graph) return <LoadingState label="Loading citation graph…" />;

  if (!hasNodes) {
    if (job && (job.kind === 'build' || job.kind === 'update')) {
      const recent = logs.slice(-6);
      return (
        <div className="flex h-full items-center justify-center p-6">
          <div className="card w-full max-w-xl p-6">
            <div className="flex items-center gap-3">
              <Spinner size={20} className="text-accent" />
              <div className="min-w-0">
                <h2 className="text-base font-semibold text-ink">Mapping the literature…</h2>
                <p className="truncate text-sm text-ink-2">{job.stage || 'Starting'}</p>
              </div>
              <span className="ml-auto text-sm font-semibold tabular-nums text-ink-2">{Math.round(job.progress * 100)}%</span>
            </div>
            <ProgressBar value={job.progress} className="mt-4" indeterminate={job.progress <= 0} />
            <ul className="mt-4 space-y-1 font-mono text-xs text-ink-2" aria-live="polite">
              {recent.length === 0 ? (
                <li>Waiting for the first results…</li>
              ) : (
                recent.map((l, i) => (
                  <li key={`${l.ts}-${i}`} className="truncate">
                    <span className="text-ink-3">{l.stage}</span> {l.message}
                  </li>
                ))
              )}
            </ul>
          </div>
        </div>
      );
    }
    return (
      <EmptyState
        icon={<Network size={24} aria-hidden="true" />}
        title="No literature map yet"
        action={
          <button type="button" className="btn btn-accent" disabled={job !== null} onClick={() => void startJob('build')}>
            <Network size={16} aria-hidden="true" />
            Build map
          </button>
        }
      >
        ResearchOS will search Semantic Scholar, OpenAlex and arXiv for{' '}
        <span className="font-medium text-ink">“{truncate(workspace?.query ?? 'your direction', 120)}”</span>, rank the papers, and
        assemble their two-hop citation graph.
      </EmptyState>
    );
  }

  const activeClusters = graph.clusters.filter((c) => clusterFilter.includes(c.id));

  return (
    <div className="relative h-full w-full overflow-hidden bg-canvas">
      <div
        ref={hostRef}
        className="cy-host absolute inset-0"
        role="application"
        aria-label={`Citation graph with ${graph.nodes.length} papers and ${graph.edges.length} citation links. Use the search field or the matrix tab for a keyboard-accessible list.`}
      />

      {/* Top toolbar */}
      <div className="pointer-events-none absolute inset-x-0 top-0 flex flex-wrap items-start gap-2 p-3">
        <form onSubmit={onSearchSubmit} role="search" className="pointer-events-auto relative w-full max-w-[18rem] flex-1 sm:flex-none sm:basis-72">
          <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-3" aria-hidden="true" />
          <input
            type="search"
            className="field !pl-9 !pr-16 shadow-card"
            placeholder="Find a paper…"
            aria-label="Find a paper in the graph"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            enterKeyHint="search"
          />
          {search && (
            <span className="pointer-events-none absolute right-3 top-1/2 -translate-y-1/2 text-xs tabular-nums text-ink-3">
              {matchIds.length} found
            </span>
          )}
        </form>

        <div className="pointer-events-auto flex items-center gap-1 rounded-lg border border-line bg-surface p-0.5 shadow-card">
          <button
            ref={filtersBtn}
            type="button"
            className="btn btn-ghost !px-2.5"
            onClick={() => setFiltersOpen((v) => !v)}
            aria-expanded={filtersOpen}
            aria-haspopup="dialog"
          >
            <SlidersHorizontal size={16} aria-hidden="true" />
            <span className="hidden sm:inline">View</span>
            {extraFilterCount > 0 && (
              <span className="badge bg-accent text-accent-ink" aria-label={`${extraFilterCount} filters active`}>
                {extraFilterCount}
              </span>
            )}
          </button>
          <button
            ref={addBtn}
            type="button"
            className="btn btn-ghost !px-2.5"
            onClick={() => setAddOpen((v) => !v)}
            aria-expanded={addOpen}
            aria-haspopup="dialog"
          >
            <Plus size={16} aria-hidden="true" />
            <span className="hidden sm:inline">Add paper</span>
          </button>
          <button
            ref={exportBtn}
            type="button"
            className="btn btn-ghost !px-2.5"
            onClick={() => setExportOpen((v) => !v)}
            aria-expanded={exportOpen}
            aria-haspopup="menu"
          >
            <Download size={16} aria-hidden="true" />
            <span className="hidden sm:inline">Export</span>
          </button>
          {workspace && <ScopeCheck workspace={workspace} />}
        </div>

        {filters.active && (
          <button type="button" className="btn btn-outline pointer-events-auto shadow-card" onClick={clearFilters}>
            <X size={15} aria-hidden="true" />
            Clear filters
            <span className="font-medium tabular-nums text-ink-3">
              {matchIds.length}/{graph.nodes.length}
            </span>
          </button>
        )}
      </div>

      {/* View + filter popover */}
      <Popover open={filtersOpen} onClose={() => setFiltersOpen(false)} anchor={filtersBtn} width={300} label="Graph view options">
        <div className="space-y-4 p-4">
          <fieldset>
            <legend className="field-label">Node size shows</legend>
            <div className="grid grid-cols-3 gap-1 rounded-lg bg-surface-alt p-1">
              {SIZE_OPTIONS.map((o) => (
                <button
                  key={o.id}
                  type="button"
                  title={o.hint}
                  aria-pressed={sizeBy === o.id}
                  onClick={() => setSizeBy(o.id)}
                  className={`btn !px-1 text-xs ${sizeBy === o.id ? 'bg-surface text-ink shadow-card' : 'text-ink-2'}`}
                >
                  {o.label}
                </button>
              ))}
            </div>
            <p className="mt-1.5 text-xs text-ink-3">{SIZE_OPTIONS.find((o) => o.id === sizeBy)?.hint}</p>
          </fieldset>
          <fieldset>
            <legend className="field-label">Publication year</legend>
            <div className="flex items-center gap-2">
              <input
                className="field"
                inputMode="numeric"
                pattern="[0-9]*"
                maxLength={4}
                placeholder={yearBounds ? String(yearBounds.min) : 'From'}
                aria-label="From year"
                value={yearMin}
                onChange={(e) => setYearMin(e.target.value.replace(/\D/g, ''))}
              />
              <span className="text-ink-3">to</span>
              <input
                className="field"
                inputMode="numeric"
                pattern="[0-9]*"
                maxLength={4}
                placeholder={yearBounds ? String(yearBounds.max) : 'To'}
                aria-label="To year"
                value={yearMax}
                onChange={(e) => setYearMax(e.target.value.replace(/\D/g, ''))}
              />
            </div>
          </fieldset>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={`chip ${newOnly ? 'chip-on' : ''}`} aria-pressed={newOnly} onClick={() => setNewOnly((v) => !v)}>
              <span className="h-2 w-2 rounded-full bg-teal" aria-hidden="true" />
              New only
            </button>
            <button
              type="button"
              className={`chip ${starredOnly ? 'chip-on' : ''}`}
              aria-pressed={starredOnly}
              onClick={() => setStarredOnly((v) => !v)}
            >
              <Star size={13} aria-hidden="true" />
              Starred
            </button>
          </div>
          <button type="button" className="btn btn-outline w-full" onClick={relayout}>
            <RotateCcw size={15} aria-hidden="true" />
            Re-run layout
          </button>
        </div>
      </Popover>

      <Popover open={exportOpen} onClose={() => setExportOpen(false)} anchor={exportBtn} width={250} align="end" label="Export">
        <div className="py-1.5" role="menu">
          <MenuItem
            icon={<FileCode2 size={16} aria-hidden="true" />}
            onClick={() => {
              setExportOpen(false);
              openDownload(api.exportUrl(currentId, 'graphml'));
            }}
          >
            GraphML <span className="font-normal text-ink-3">· Gephi, Cytoscape</span>
          </MenuItem>
          <MenuItem
            icon={<LibraryBig size={16} aria-hidden="true" />}
            onClick={() => {
              setExportOpen(false);
              openDownload(api.exportUrl(currentId, 'bibtex'));
            }}
          >
            BibTeX <span className="font-normal text-ink-3">· reference managers</span>
          </MenuItem>
          <MenuItem
            icon={<FileJson2 size={16} aria-hidden="true" />}
            onClick={() => {
              setExportOpen(false);
              openDownload(api.exportUrl(currentId, 'json'));
            }}
          >
            JSON <span className="font-normal text-ink-3">· full workspace</span>
          </MenuItem>
        </div>
      </Popover>

      <Popover open={addOpen} onClose={() => setAddOpen(false)} anchor={addBtn} width={340} label="Add a paper">
        <AddPaperForm
          onAdded={(id) => {
            setAddOpen(false);
            void reloadGraph();
            openPaper(id);
          }}
          onError={(err) => reportError(err)}
        />
      </Popover>

      {/* Hover card (mouse only) */}
      {hover && finePointer && (
        <div
          className="pointer-events-none absolute z-10 w-64 -translate-x-1/2 -translate-y-full rounded-lg border border-line bg-surface p-2.5 shadow-pop"
          style={{ left: Math.min(Math.max(hover.x, 136), (hostRef.current?.clientWidth ?? 600) - 136), top: Math.max(hover.y - 8, 96) }}
        >
          <div className="text-[13px] font-semibold leading-snug text-ink">{hover.node.title}</div>
          <div className="mt-0.5 text-xs text-ink-2">
            {[hover.node.authors_short, hover.node.year, `${hover.node.citation_count} citations`].filter(Boolean).join(' · ')}
          </div>
        </div>
      )}

      {/* Legend */}
      <div className="pointer-events-none absolute bottom-3 left-3 right-16 flex items-end">
        <section
          className="pointer-events-auto flex max-h-[min(52vh,28rem)] w-full max-w-[19rem] flex-col rounded-xl border border-line bg-surface/95 shadow-card backdrop-blur"
          aria-label="Graph legend"
        >
          <button
            type="button"
            className="tap-row flex w-full items-center justify-between gap-2 px-3 py-2 text-left"
            onClick={() => setLegendOpen((v) => !v)}
            aria-expanded={legendOpen}
          >
            <span className="flex items-center gap-2 text-xs font-semibold text-ink">
              <Layers size={14} aria-hidden="true" />
              {graph.clusters.length} clusters · {graph.nodes.length} papers
            </span>
            {legendOpen ? <ChevronDown size={15} aria-hidden="true" /> : <ChevronUp size={15} aria-hidden="true" />}
          </button>
          {legendOpen && (
            <div className="scroll-y min-h-0 border-t border-line px-1.5 pb-2 pt-1.5">
              {graph.clusters.length === 0 ? (
                <p className="px-1.5 py-1 text-xs text-ink-3">Clusters appear once the graph has enough citation links.</p>
              ) : (
                <ul>
                  {graph.clusters.map((c) => {
                    const on = clusterFilter.includes(c.id);
                    return (
                      <li key={c.id}>
                        <button
                          type="button"
                          aria-pressed={on}
                          title={c.summary}
                          onClick={() => toggleCluster(c.id)}
                          className={`tap-row flex w-full items-center gap-2 rounded-md px-1.5 py-1 text-left text-xs ${
                            on ? 'bg-surface-alt font-semibold text-ink' : 'text-ink-2 hover:bg-surface-alt'
                          }`}
                        >
                          <span
                            className="h-3 w-3 shrink-0 rounded-full"
                            style={{ background: clusterColor(c.color_index, theme), boxShadow: on ? `0 0 0 2px rgb(var(--c-surface)), 0 0 0 4px ${BRAND.accent}` : undefined }}
                            aria-hidden="true"
                          />
                          <span className="min-w-0 flex-1 truncate">{c.label}</span>
                          <span className="tabular-nums text-ink-3">{c.size}</span>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              )}
              {activeClusters.length === 1 && activeClusters[0].summary && (
                <p className="mx-1.5 mt-1.5 rounded-md bg-surface-alt p-2 text-xs leading-relaxed text-ink-2">{activeClusters[0].summary}</p>
              )}
              <div className="mx-1.5 mt-2 border-t border-line pt-2">
                <div className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-ink-2">
                  {(['supporting', 'extending', 'contrasting'] as const).map((s) => (
                    <span key={s} className="inline-flex items-center gap-1">
                      <span className="h-0.5 w-4 rounded" style={{ background: STANCE_COLORS[s] }} aria-hidden="true" />
                      {STANCE_LABELS[s]}
                    </span>
                  ))}
                </div>
                <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-ink-2">
                  <span className="inline-flex items-center gap-1">
                    <span className="h-3 w-3 rounded-full border-2 border-ink bg-transparent" aria-hidden="true" />
                    Seed
                  </span>
                  <span className="inline-flex items-center gap-1">
                    <span className="h-3 w-3 rounded-full bg-teal/40 ring-2 ring-teal/40" aria-hidden="true" />
                    New
                  </span>
                  <span className="inline-flex items-center gap-1">
                    <span className="h-3 w-3 rounded-full border-2 border-accent bg-transparent" aria-hidden="true" />
                    Starred
                  </span>
                </div>
              </div>
            </div>
          )}
        </section>
      </div>

      {/* Zoom controls */}
      <div className="absolute bottom-3 right-3 flex flex-col overflow-hidden rounded-lg border border-line bg-surface shadow-card">
        <button type="button" className="icon-btn !rounded-none" onClick={() => zoomBy(1.35)} aria-label="Zoom in">
          <Plus size={17} aria-hidden="true" />
        </button>
        <button type="button" className="icon-btn !rounded-none border-t border-line" onClick={() => zoomBy(1 / 1.35)} aria-label="Zoom out">
          <Minus size={17} aria-hidden="true" />
        </button>
        <button type="button" className="icon-btn !rounded-none border-t border-line" onClick={fit} aria-label="Fit graph to screen">
          <Maximize size={16} aria-hidden="true" />
        </button>
      </div>
    </div>
  );
}

function AddPaperForm({ onAdded, onError }: { onAdded: (paperId: string) => void; onError: (err: unknown) => void }) {
  const { currentId } = useApp();
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const identifier = value.trim();
    if (!identifier || !currentId) return;
    setBusy(true);
    setError(null);
    try {
      const paper = await api.addPaper(currentId, identifier);
      setValue('');
      onAdded(paper.id);
    } catch (err) {
      const message = errorMessage(err, 'That paper could not be found.');
      setError(message);
      if ((err as { status?: number }).status === 401) onError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="space-y-3 p-4">
      <div>
        <label htmlFor="add-paper-id" className="field-label">
          Add a paper to this map
        </label>
        <input
          id="add-paper-id"
          className="field"
          placeholder="DOI, arXiv ID or URL, or exact title"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
          data-autofocus
        />
        <p className="mt-1.5 text-xs text-ink-3">For example 10.48550/arXiv.1706.03762 or 2309.08600. Its citation links are added automatically.</p>
      </div>
      {error && <InlineError message={error} />}
      <button type="submit" className="btn btn-primary w-full" disabled={busy || !value.trim()}>
        {busy ? <Spinner size={15} /> : <Plus size={15} aria-hidden="true" />}
        {busy ? 'Looking it up…' : 'Add paper'}
      </button>
    </form>
  );
}
