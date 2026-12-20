import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from 'react';
import {
  flexRender,
  getCoreRowModel,
  getFilteredRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type SortingState,
  type VisibilityState,
} from '@tanstack/react-table';
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Columns3,
  Download,
  FileSpreadsheet,
  FileText,
  Maximize2,
  Minimize2,
  Pencil,
  PencilLine,
  Plus,
  Search,
  Sparkles,
  TableProperties,
  Trash2,
} from 'lucide-react';
import { api, type Cluster, type CustomColumn, type MatrixData, type MatrixRow } from '../api/client';
import { clusterColor } from '../theme/tokens';
import { csvCell, errorMessage, mdCell, saveTextFile, slugify } from '../lib/format';
import { useApp } from '../lib/store';
import { EmptyState, ErrorState, InlineError, LoadingState, MenuItem, Modal, Popover, Spinner } from '../lib/ui';

type FieldKey =
  | 'problem'
  | 'method'
  | 'key_contribution'
  | 'datasets'
  | 'metrics'
  | 'baselines'
  | 'results'
  | 'limitations'
  | 'future_work'
  | 'code_url';

const FIELDS: { key: FieldKey; label: string; width: number }[] = [
  { key: 'problem', label: 'Problem', width: 260 },
  { key: 'method', label: 'Method', width: 280 },
  { key: 'key_contribution', label: 'Key contribution', width: 260 },
  { key: 'datasets', label: 'Datasets', width: 180 },
  { key: 'metrics', label: 'Metrics', width: 170 },
  { key: 'baselines', label: 'Baselines', width: 190 },
  { key: 'results', label: 'Results', width: 280 },
  { key: 'limitations', label: 'Limitations', width: 260 },
  { key: 'future_work', label: 'Future work', width: 240 },
  { key: 'code_url', label: 'Code', width: 150 },
];

const LIST_FIELDS: FieldKey[] = ['datasets', 'metrics', 'baselines'];

const LS_VISIBILITY = 'ros.matrix.columns';

type RowPatch = Parameters<typeof api.updateMatrixRow>[2];

/** Restricts the matrix to one set of papers (a study), and lets rows be started for those without one. */
export interface MatrixScope {
  /** Used in headings and export file names, e.g. the study's title. */
  label: string;
  papers: { paper_id: string; title: string }[];
}

const SOURCE_BADGE: Record<MatrixRow['source'], { label: string; cls: string; hint: string }> = {
  fulltext: { label: 'Full text', cls: 'bg-teal/15 text-ink', hint: 'Extracted from the parsed PDF' },
  abstract: { label: 'Abstract only', cls: 'bg-gold/20 text-ink', hint: 'Only the abstract was available: treat details as incomplete' },
  manual: { label: 'Manual', cls: 'bg-surface-alt text-ink-2', hint: 'This row was written by hand; nothing was extracted' },
};

function fieldText(row: MatrixRow, key: FieldKey): string {
  const v = row[key];
  return Array.isArray(v) ? v.join(', ') : v ?? '';
}

function loadVisibility(): VisibilityState {
  try {
    const raw = window.localStorage.getItem(LS_VISIBILITY);
    return raw ? (JSON.parse(raw) as VisibilityState) : { future_work: false, code_url: false };
  } catch {
    return { future_work: false, code_url: false };
  }
}

export default function TabMatrix({ scope }: { scope?: MatrixScope } = {}) {
  const { currentId, workspace, versions, openPaper, selectedPaperId, job, startJob, theme, reportError } = useApp();
  const [data, setData] = useState<MatrixData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [globalFilter, setGlobalFilter] = useState('');
  const [clusterFilter, setClusterFilter] = useState<number[]>([]);
  const [sorting, setSorting] = useState<SortingState>([]);
  const [visibility, setVisibility] = useState<VisibilityState>(loadVisibility);
  const [expanded, setExpanded] = useState(false);
  const [columnsOpen, setColumnsOpen] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);
  const [managerOpen, setManagerOpen] = useState(false);
  const columnsBtn = useRef<HTMLButtonElement>(null);
  const exportBtn = useRef<HTMLButtonElement>(null);

  const load = useCallback(async () => {
    if (!currentId) return;
    try {
      const next = await api.getMatrix(currentId);
      setData(next);
      setError(null);
    } catch (err) {
      if ((err as { status?: number }).status === 401) reportError(err);
      else setError(errorMessage(err));
    }
  }, [currentId, reportError]);

  useEffect(() => {
    setData(null);
    setError(null);
    setClusterFilter([]);
    setGlobalFilter('');
  }, [currentId]);

  useEffect(() => {
    void load();
  }, [load, versions.matrix]);

  useEffect(() => {
    try {
      window.localStorage.setItem(LS_VISIBILITY, JSON.stringify(visibility));
    } catch {
      /* ignore */
    }
  }, [visibility]);

  const clusterById = useMemo(() => new Map((data?.clusters ?? []).map((c) => [c.id, c])), [data]);

  const scopeIds = useMemo(() => (scope ? new Set(scope.papers.map((p) => p.paper_id)) : null), [scope]);
  const scopedRows = useMemo(() => {
    const all = data?.rows ?? [];
    return scopeIds ? all.filter((r) => scopeIds.has(r.paper_id)) : all;
  }, [data, scopeIds]);
  const rows = useMemo(() => {
    if (clusterFilter.length === 0 || scope) return scopedRows;
    return scopedRows.filter((r) => r.cluster !== null && clusterFilter.includes(r.cluster));
  }, [scopedRows, clusterFilter, scope]);
  /** Papers of the scope that have no row yet. */
  const unrowed = useMemo(() => {
    if (!scope || !data) return [];
    const have = new Set(data.rows.map((r) => r.paper_id));
    return scope.papers.filter((p) => !have.has(p.paper_id));
  }, [scope, data]);

  const saveRow = useCallback(
    async (paperId: string, patch: RowPatch) => {
      if (!currentId) return;
      let before: MatrixData | null = null;
      setData((d) => {
        before = d;
        if (!d) return d;
        const { custom, ...fields } = patch;
        return {
          ...d,
          rows: d.rows.map((r) => (r.paper_id === paperId ? { ...r, ...fields, custom: { ...r.custom, ...(custom ?? {}) }, edited: true } : r)),
        };
      });
      try {
        const row = await api.updateMatrixRow(currentId, paperId, patch);
        setData((d) => (d ? { ...d, rows: d.rows.map((r) => (r.paper_id === paperId ? row : r)) } : d));
      } catch (err) {
        setData(before);
        reportError(err, 'The edit was not saved');
        throw err;
      }
    },
    [currentId, reportError],
  );

  const [adding, setAdding] = useState<string | null>(null);
  const addRow = async (paperId: string) => {
    if (!currentId) return;
    setAdding(paperId);
    try {
      const row = await api.updateMatrixRow(currentId, paperId, {});
      setData((d) => (d ? { ...d, rows: [...d.rows.filter((r) => r.paper_id !== paperId), row], missing: Math.max(0, d.missing - 1) } : d));
    } catch (err) {
      reportError(err);
    } finally {
      setAdding(null);
    }
  };

  const columns = useMemo<ColumnDef<MatrixRow>[]>(() => {
    const cellClass = expanded ? '' : 'line-clamp-3';
    const base: ColumnDef<MatrixRow>[] = [
      {
        id: 'paper',
        header: 'Paper',
        accessorFn: (r) => `${r.title} ${r.authors_short}`,
        enableHiding: false,
        size: 290,
        sortingFn: (a, b) => a.original.title.localeCompare(b.original.title),
        cell: ({ row }) => {
          const r = row.original;
          return (
            <div>
              <div className={`text-[13px] font-semibold leading-snug text-link ${expanded ? '' : 'line-clamp-3'}`}>{r.title}</div>
              <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-ink-2">
                <span>{[r.authors_short, r.year].filter(Boolean).join(' · ')}</span>
                <span className={`badge ${(SOURCE_BADGE[r.source] ?? SOURCE_BADGE.abstract).cls}`} title={(SOURCE_BADGE[r.source] ?? SOURCE_BADGE.abstract).hint}>
                  <FileText size={11} aria-hidden="true" />
                  {(SOURCE_BADGE[r.source] ?? SOURCE_BADGE.abstract).label}
                </span>
                {r.edited && (
                  <span className="badge bg-accent/15 text-ink" title="You edited this row. Re-extraction will not overwrite it.">
                    <PencilLine size={11} aria-hidden="true" />
                    Edited
                  </span>
                )}
              </div>
            </div>
          );
        },
      },
      {
        id: 'year',
        header: 'Year',
        accessorFn: (r) => r.year ?? 0,
        size: 76,
        cell: ({ row }) => <span className="tabular-nums">{row.original.year ?? '—'}</span>,
      },
      {
        id: 'cluster',
        header: 'Cluster',
        accessorFn: (r) => (r.cluster !== null ? clusterById.get(r.cluster)?.label ?? `Cluster ${r.cluster}` : ''),
        size: 170,
        cell: ({ row }) => {
          const c = row.original.cluster !== null ? clusterById.get(row.original.cluster) : undefined;
          if (!c) return <span className="text-ink-3">—</span>;
          return (
            <span className="inline-flex items-start gap-1.5">
              <span className="mt-1 h-2.5 w-2.5 shrink-0 rounded-full" style={{ background: clusterColor(c.color_index, theme) }} aria-hidden="true" />
              <span className={cellClass}>{c.label}</span>
            </span>
          );
        },
      },
    ];
    for (const f of FIELDS) {
      base.push({
        id: f.key,
        header: f.label,
        accessorFn: (r) => fieldText(r, f.key),
        size: f.width,
        cell: ({ row }) => {
          const r = row.original;
          const isList = LIST_FIELDS.includes(f.key);
          const value = r[f.key];
          let display: ReactNode;
          if (f.key === 'code_url') {
            display = r.code_url ? (
              <a
                href={r.code_url}
                target="_blank"
                rel="noopener noreferrer"
                className="break-all text-link underline decoration-link/40 underline-offset-2"
                onClick={(e) => e.stopPropagation()}
              >
                {r.code_url.replace(/^https?:\/\/(www\.)?/, '')}
              </a>
            ) : (
              <span className="text-ink-3">—</span>
            );
          } else if (Array.isArray(value)) {
            const shown = expanded ? value : value.slice(0, 5);
            display =
              value.length === 0 ? (
                <span className="text-ink-3">—</span>
              ) : (
                <span className="flex flex-wrap gap-1">
                  {shown.map((v) => (
                    <span key={v} className="badge bg-surface-alt font-medium text-ink-2">
                      {v}
                    </span>
                  ))}
                  {value.length > shown.length && <span className="badge text-ink-3">+{value.length - shown.length}</span>}
                </span>
              );
          } else {
            display = value ? <span className={cellClass}>{value}</span> : <span className="text-ink-3">—</span>;
          }
          return (
            <EditableCell
              label={`${f.label} of ${r.title}`}
              value={fieldText(r, f.key)}
              display={display}
              hint={isList ? 'Separate items with commas.' : undefined}
              singleLine={f.key === 'code_url'}
              onSave={(text) =>
                saveRow(r.paper_id, {
                  [f.key]: isList
                    ? text
                        .split(',')
                        .map((x) => x.trim())
                        .filter(Boolean)
                    : text.trim(),
                } as RowPatch)
              }
            />
          );
        },
      });
    }
    for (const c of data?.custom_columns ?? []) {
      base.push({
        id: `custom:${c.key}`,
        header: c.label,
        accessorFn: (r) => r.custom?.[c.key] ?? '',
        size: 240,
        meta: { question: c.question },
        cell: ({ row }) => {
          const v = row.original.custom?.[c.key];
          return (
            <EditableCell
              label={`${c.label} of ${row.original.title}`}
              value={v ?? ''}
              display={v ? <span className={cellClass}>{v}</span> : <span className="text-ink-3">Not answered</span>}
              onSave={(text) => saveRow(row.original.paper_id, { custom: { [c.key]: text.trim() } })}
            />
          );
        },
      });
    }
    return base;
  }, [data, clusterById, expanded, theme, saveRow]);

  const table = useReactTable({
    data: rows,
    columns,
    state: { sorting, globalFilter, columnVisibility: visibility },
    onSortingChange: setSorting,
    onGlobalFilterChange: setGlobalFilter,
    onColumnVisibilityChange: setVisibility,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
    globalFilterFn: 'includesString',
    getRowId: (r) => r.paper_id,
  });

  // ── Export what is on screen: current filters, sort order and visible columns ──
  const exportRows = (): { headers: string[]; lines: string[][] } => {
    const cols = table.getVisibleLeafColumns();
    const headers = cols.flatMap((c) => (c.id === 'paper' ? ['Title', 'Authors'] : [String(c.columnDef.header)]));
    const lines = table.getRowModel().rows.map((row) =>
      cols.flatMap((c) => {
        if (c.id === 'paper') return [row.original.title, row.original.authors_short];
        if (c.id === 'year') return [row.original.year ? String(row.original.year) : ''];
        return [String(row.getValue(c.id) ?? '')];
      }),
    );
    return { headers, lines };
  };
  const baseName = `${slugify(scope?.label ?? workspace?.name ?? 'researchos')}-matrix`;
  const exportCsv = async () => {
    setExportOpen(false);
    const { headers, lines } = exportRows();
    const csv = [headers, ...lines].map((line) => line.map(csvCell).join(',')).join('\r\n');
    // BOM so Excel opens UTF-8 correctly.
    await saveTextFile(`${baseName}.csv`, 'text/csv', `\uFEFF${csv}`);
  };
  const exportMd = async () => {
    setExportOpen(false);
    const { headers, lines } = exportRows();
    const md = [
      `# ${scope?.label ?? workspace?.name ?? 'ResearchOS'}: comparison matrix`,
      '',
      `| ${headers.join(' | ')} |`,
      `| ${headers.map(() => '---').join(' | ')} |`,
      ...lines.map((line) => `| ${line.map(mdCell).join(' | ')} |`),
      '',
    ].join('\n');
    await saveTextFile(`${baseName}.md`, 'text/markdown', md);
  };

  const toggleCluster = (id: number) =>
    setClusterFilter((prev) => (prev.includes(id) ? prev.filter((c) => c !== id) : [...prev, id]));

  if (!currentId) return null;
  if (error && !data) return <ErrorState title="Could not load the comparison matrix" message={error} onRetry={() => void load()} />;
  if (!data) return <LoadingState label="Loading comparison matrix…" />;

  const extracting = job?.kind === 'extract' || job?.kind === 'build' || job?.kind === 'update' || job?.kind === 'study_plan';
  const noPapers = (workspace?.paper_count ?? 0) === 0;
  const missingCount = scope ? unrowed.length : data.missing;
  const extractMissing = () => void (scope ? startJob('extract', { paper_ids: unrowed.map((p) => p.paper_id) }) : startJob('extract'));
  const unrowedStrip = scope && unrowed.length > 0 && (
    <details className="shrink-0 border-b border-line bg-surface-alt/60 px-3 py-2 text-[13px]">
      <summary className="tap-row cursor-pointer font-medium text-ink">
        {unrowed.length} paper{unrowed.length === 1 ? '' : 's'} in this study {unrowed.length === 1 ? 'has' : 'have'} no row yet
      </summary>
      <ul className="mt-1.5 space-y-1">
        {unrowed.map((p) => (
          <li key={p.paper_id} className="flex items-center gap-2">
            <button type="button" className="min-w-0 flex-1 truncate text-left text-link hover:underline" onClick={() => openPaper(p.paper_id)}>
              {p.title}
            </button>
            <button type="button" className="btn btn-ghost shrink-0" disabled={adding !== null} onClick={() => void addRow(p.paper_id)}>
              {adding === p.paper_id ? <Spinner size={14} /> : <Plus size={14} aria-hidden="true" />}
              Add row
            </button>
          </li>
        ))}
      </ul>
    </details>
  );

  if (scope && scope.papers.length === 0) {
    return (
      <EmptyState icon={<TableProperties size={24} aria-hidden="true" />} title="No papers in this study yet">
        Build the reading plan first. Its papers are then read into this matrix so you can compare them side by side.
      </EmptyState>
    );
  }

  if (scopedRows.length === 0) {
    return (
      <>
        <EmptyState
          icon={<TableProperties size={24} aria-hidden="true" />}
          title={noPapers ? 'No papers to compare yet' : extracting ? 'Extracting the comparison matrix…' : 'The comparison matrix is empty'}
          action={
            !noPapers && (
              <>
                <button type="button" className="btn btn-accent" disabled={job !== null || missingCount === 0} onClick={extractMissing}>
                  {extracting ? <Spinner size={15} /> : <Sparkles size={16} aria-hidden="true" />}
                  {extracting ? 'Working…' : `Extract ${missingCount} paper${missingCount === 1 ? '' : 's'}`}
                </button>
                <button type="button" className="btn btn-outline" onClick={() => setManagerOpen(true)}>
                  <Plus size={16} aria-hidden="true" />
                  Custom columns
                </button>
              </>
            )
          }
        >
          {noPapers
            ? 'Build the literature map first. The matrix is then filled from each paper’s full text.'
            : 'Each paper is read and summarised into the same structured fields (problem, method, datasets, results, limitations) so you can compare them side by side. Extraction needs an LLM API key; you can also start rows by hand and fill them in yourself.'}
        </EmptyState>
        {unrowedStrip}
        <CustomColumnsModal open={managerOpen} onClose={() => setManagerOpen(false)} columns={data.custom_columns} onSaved={setData} />
      </>
    );
  }

  const visibleRows = table.getRowModel().rows;
  const hideable = table.getAllLeafColumns().filter((c) => c.getCanHide());

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* Toolbar */}
      <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-line bg-surface px-3 py-2">
        <div className="relative w-full min-w-[12rem] flex-1 sm:max-w-xs" role="search">
          <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-3" aria-hidden="true" />
          <input
            type="search"
            className="field !pl-9"
            placeholder="Search every column…"
            aria-label="Search the matrix"
            value={globalFilter}
            onChange={(e) => setGlobalFilter(e.target.value)}
          />
        </div>
        <span className="text-xs tabular-nums text-ink-3" aria-live="polite">
          {visibleRows.length} of {scopedRows.length} papers
        </span>
        <div className="ml-auto flex flex-wrap items-center gap-1.5">
          {missingCount > 0 && (
            <button type="button" className="btn btn-accent" disabled={job !== null} onClick={extractMissing}>
              {extracting ? <Spinner size={15} /> : <Sparkles size={15} aria-hidden="true" />}
              {extracting ? 'Extracting…' : `Extract missing (${missingCount})`}
            </button>
          )}
          <button type="button" className="btn btn-outline" onClick={() => setManagerOpen(true)}>
            <Plus size={15} aria-hidden="true" />
            <span className="hidden md:inline">Custom columns</span>
          </button>
          <button
            type="button"
            className="icon-btn border border-line"
            onClick={() => setExpanded((v) => !v)}
            aria-pressed={expanded}
            aria-label={expanded ? 'Collapse long cells' : 'Expand long cells'}
            title={expanded ? 'Collapse long cells' : 'Expand long cells'}
          >
            {expanded ? <Minimize2 size={16} aria-hidden="true" /> : <Maximize2 size={16} aria-hidden="true" />}
          </button>
          <button
            ref={columnsBtn}
            type="button"
            className="icon-btn border border-line"
            onClick={() => setColumnsOpen((v) => !v)}
            aria-expanded={columnsOpen}
            aria-haspopup="dialog"
            aria-label="Choose visible columns"
            title="Columns"
          >
            <Columns3 size={16} aria-hidden="true" />
          </button>
          <button
            ref={exportBtn}
            type="button"
            className="icon-btn border border-line"
            onClick={() => setExportOpen((v) => !v)}
            aria-expanded={exportOpen}
            aria-haspopup="menu"
            aria-label="Export the matrix"
            title="Export"
          >
            <Download size={16} aria-hidden="true" />
          </button>
        </div>
      </div>

      {unrowedStrip}

      {/* Cluster filter chips */}
      {!scope && data.clusters.length > 0 && (
        <div className="scroll-x flex shrink-0 items-center gap-1.5 border-b border-line bg-surface px-3 py-2">
          <button type="button" className={`chip ${clusterFilter.length === 0 ? 'chip-on' : ''}`} aria-pressed={clusterFilter.length === 0} onClick={() => setClusterFilter([])}>
            All clusters
          </button>
          {data.clusters.map((c: Cluster) => {
            const on = clusterFilter.includes(c.id);
            return (
              <button key={c.id} type="button" className={`chip ${on ? 'chip-on' : ''}`} aria-pressed={on} title={c.summary} onClick={() => toggleCluster(c.id)}>
                <span className="h-2.5 w-2.5 rounded-full" style={{ background: clusterColor(c.color_index, theme) }} aria-hidden="true" />
                {c.label}
              </button>
            );
          })}
        </div>
      )}

      {/* Table */}
      <div className="scroll-both min-h-0 flex-1 bg-surface">
        {visibleRows.length === 0 ? (
          <EmptyState icon={<Search size={22} aria-hidden="true" />} title="No papers match">
            Nothing matches the current search and cluster filters.
          </EmptyState>
        ) : (
          <table className="border-separate border-spacing-0 text-[13px]" style={{ minWidth: '100%', width: table.getTotalSize() }}>
            <thead>
              {table.getHeaderGroups().map((hg) => (
                <tr key={hg.id}>
                  {hg.headers.map((h, i) => {
                    const sorted = h.column.getIsSorted();
                    const question = (h.column.columnDef.meta as { question?: string } | undefined)?.question;
                    return (
                      <th
                        key={h.id}
                        scope="col"
                        aria-sort={sorted === 'asc' ? 'ascending' : sorted === 'desc' ? 'descending' : 'none'}
                        style={{ width: h.getSize(), minWidth: h.getSize() }}
                        className={`sticky top-0 border-b border-r border-line bg-surface-alt p-0 text-left align-bottom ${
                          i === 0 ? 'left-0 z-30' : 'z-20'
                        }`}
                      >
                        <button
                          type="button"
                          onClick={h.column.getToggleSortingHandler()}
                          title={question ?? 'Sort'}
                          className="tap-row flex w-full items-center gap-1.5 px-3 py-2 text-left text-xs font-semibold uppercase tracking-wide text-ink-2 hover:text-ink"
                        >
                          <span className="min-w-0 flex-1 truncate">{flexRender(h.column.columnDef.header, h.getContext())}</span>
                          {sorted === 'asc' ? (
                            <ArrowUp size={13} aria-hidden="true" />
                          ) : sorted === 'desc' ? (
                            <ArrowDown size={13} aria-hidden="true" />
                          ) : (
                            <ArrowUpDown size={13} className="opacity-40" aria-hidden="true" />
                          )}
                        </button>
                      </th>
                    );
                  })}
                </tr>
              ))}
            </thead>
            <tbody>
              {visibleRows.map((row) => {
                const picked = row.original.paper_id === selectedPaperId;
                return (
                  <tr
                    key={row.id}
                    tabIndex={0}
                    aria-selected={picked}
                    className="group cursor-pointer outline-none"
                    onClick={() => openPaper(row.original.paper_id)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        openPaper(row.original.paper_id);
                      }
                    }}
                  >
                    {row.getVisibleCells().map((cell, i) => (
                      <td
                        key={cell.id}
                        style={{ width: cell.column.getSize(), minWidth: cell.column.getSize(), maxWidth: cell.column.getSize() }}
                        className={`border-b border-r border-line px-3 py-2.5 align-top leading-relaxed text-ink group-focus-visible:bg-surface-alt ${
                          i === 0
                            ? `sticky left-0 z-10 ${picked ? 'bg-surface-alt shadow-[inset_3px_0_0_#F09021]' : 'bg-surface group-hover:bg-surface-alt'}`
                            : picked
                              ? 'bg-surface-alt/70'
                              : 'group-hover:bg-surface-alt/60'
                        }`}
                      >
                        {flexRender(cell.column.columnDef.cell, cell.getContext())}
                      </td>
                    ))}
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      <Popover open={columnsOpen} onClose={() => setColumnsOpen(false)} anchor={columnsBtn} align="end" width={250} label="Visible columns">
        <div className="p-2">
          <div className="section-title px-2 py-1.5">Visible columns</div>
          {hideable.map((c) => (
            <label key={c.id} className="tap-row flex cursor-pointer items-center gap-2.5 rounded-md px-2 py-1.5 text-[13px] text-ink hover:bg-surface-alt">
              <input type="checkbox" className="h-4 w-4 accent-[#F09021]" checked={c.getIsVisible()} onChange={c.getToggleVisibilityHandler()} />
              <span className="min-w-0 flex-1 truncate">{String(c.columnDef.header)}</span>
            </label>
          ))}
        </div>
      </Popover>

      <Popover open={exportOpen} onClose={() => setExportOpen(false)} anchor={exportBtn} align="end" width={250} label="Export">
        <div className="py-1.5" role="menu">
          <MenuItem icon={<FileSpreadsheet size={16} aria-hidden="true" />} onClick={() => void exportCsv()}>
            CSV <span className="font-normal text-ink-3">· spreadsheet</span>
          </MenuItem>
          <MenuItem icon={<FileText size={16} aria-hidden="true" />} onClick={() => void exportMd()}>
            Markdown <span className="font-normal text-ink-3">· table</span>
          </MenuItem>
          <p className="px-3 pb-1 pt-1.5 text-[11px] leading-snug text-ink-3">
            Exports the {visibleRows.length} rows and the columns currently shown.
          </p>
        </div>
      </Popover>

      <CustomColumnsModal
        open={managerOpen}
        onClose={() => setManagerOpen(false)}
        columns={data.custom_columns}
        onSaved={setData}
      />
    </div>
  );
}

// ───────────────────────────── Editable cell ─────────────────────────────

/**
 * Shows a cell's value with a pencil that turns it into an editor. Clicks and keys inside the
 * editor stay inside it, so the row underneath does not open the paper inspector while typing.
 */
function EditableCell({
  label,
  value,
  display,
  hint,
  singleLine = false,
  onSave,
}: {
  label: string;
  value: string;
  display: ReactNode;
  hint?: string;
  singleLine?: boolean;
  onSave: (text: string) => Promise<void>;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value);
  const [busy, setBusy] = useState(false);

  const save = async () => {
    if (draft.trim() === value.trim()) {
      setEditing(false);
      return;
    }
    setBusy(true);
    try {
      await onSave(draft);
      setEditing(false);
    } catch {
      /* the parent rolled back and reported it; keep the editor open so nothing typed is lost */
    } finally {
      setBusy(false);
    }
  };

  if (!editing) {
    return (
      <div className="group/cell relative">
        <div className="pr-5">{display}</div>
        <button
          type="button"
          className="icon-btn icon-btn-sm absolute -right-2 -top-1.5 opacity-0 focus-visible:opacity-100 group-hover/cell:opacity-100 [@media(pointer:coarse)]:opacity-60"
          aria-label={`Edit ${label}`}
          title="Edit"
          onClick={(e) => {
            e.stopPropagation();
            setDraft(value);
            setEditing(true);
          }}
          onKeyDown={(e) => e.stopPropagation()}
        >
          <Pencil size={13} aria-hidden="true" />
        </button>
      </div>
    );
  }
  return (
    <div
      onClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => {
        e.stopPropagation();
        if (e.key === 'Escape') setEditing(false);
        if (e.key === 'Enter' && (e.metaKey || e.ctrlKey || singleLine)) {
          e.preventDefault();
          void save();
        }
      }}
    >
      <textarea
        autoFocus
        rows={singleLine ? 1 : 4}
        className={`field text-[13px] ${singleLine ? 'resize-none' : 'min-h-[96px] resize-y'}`}
        aria-label={`Edit ${label}`}
        value={draft}
        disabled={busy}
        onChange={(e) => setDraft(e.target.value)}
      />
      {hint && <p className="mt-1 text-[11px] text-ink-3">{hint}</p>}
      <div className="mt-1.5 flex items-center gap-1.5">
        <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void save()}>
          {busy && <Spinner size={14} />}
          Save
        </button>
        <button type="button" className="btn btn-ghost" disabled={busy} onClick={() => setEditing(false)}>
          Cancel
        </button>
      </div>
    </div>
  );
}

// ───────────────────────────── Custom columns manager ─────────────────────────────

function keyFor(label: string, taken: Set<string>): string {
  const base =
    label
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '_')
      .replace(/^_+|_+$/g, '')
      .slice(0, 32) || 'column';
  let key = base;
  let i = 2;
  while (taken.has(key)) key = `${base}_${i++}`;
  return key;
}

function CustomColumnsModal({
  open,
  onClose,
  columns,
  onSaved,
}: {
  open: boolean;
  onClose: () => void;
  columns: CustomColumn[];
  onSaved: (data: MatrixData, changed: boolean) => void;
}) {
  const { currentId, job, startJob } = useApp();
  const [draft, setDraft] = useState<CustomColumn[]>(columns);
  const [label, setLabel] = useState('');
  const [question, setQuestion] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [savedWithNew, setSavedWithNew] = useState(false);

  useEffect(() => {
    if (open) {
      setDraft(columns);
      setLabel('');
      setQuestion('');
      setError(null);
      setSavedWithNew(false);
    }
  }, [open, columns]);

  const dirty = JSON.stringify(draft) !== JSON.stringify(columns);

  const add = (e: FormEvent) => {
    e.preventDefault();
    const l = label.trim();
    const q = question.trim();
    if (!l || !q) {
      setError('Give the column a short name and the question to ask of each paper.');
      return;
    }
    const key = keyFor(l, new Set(draft.map((c) => c.key)));
    setDraft([...draft, { key, label: l, question: q }]);
    setLabel('');
    setQuestion('');
    setError(null);
  };

  const save = async () => {
    if (!currentId) return;
    setBusy(true);
    setError(null);
    try {
      const added = draft.some((c) => !columns.some((o) => o.key === c.key));
      const next = await api.setCustomColumns(currentId, draft);
      onSaved(next, added);
      setSavedWithNew(added && next.rows.length + next.missing > 0);
      if (!added) onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Custom columns"
      width={600}
      footer={
        savedWithNew ? (
          <>
            <button type="button" className="btn btn-ghost" onClick={onClose}>
              Later
            </button>
            <button
              type="button"
              className="btn btn-accent"
              disabled={job !== null}
              onClick={async () => {
                if (await startJob('extract')) onClose();
              }}
            >
              <Sparkles size={15} aria-hidden="true" />
              Fill new columns now
            </button>
          </>
        ) : (
          <>
            <button type="button" className="btn btn-ghost" onClick={onClose}>
              Cancel
            </button>
            <button type="button" className="btn btn-primary" disabled={!dirty || busy} onClick={() => void save()}>
              {busy && <Spinner size={15} />}
              Save columns
            </button>
          </>
        )
      }
    >
      <div className="space-y-5 p-5">
        {savedWithNew ? (
          <div className="rounded-lg border border-teal/40 bg-teal/10 p-4 text-sm leading-relaxed text-ink">
            Columns saved. Answering the new questions means re-reading each paper, which costs LLM tokens. Only the missing answers
            are extracted; everything already in the matrix is reused.
          </div>
        ) : (
          <>
            <p className="text-sm leading-relaxed text-ink-2">
              Ask your own question of every paper, for example “Which optimizer and learning rate are used?” Each question becomes a
              column in the matrix.
            </p>
            {draft.length > 0 && (
              <ul className="space-y-2">
                {draft.map((c) => (
                  <li key={c.key} className="flex items-start gap-3 rounded-lg border border-line p-3">
                    <div className="min-w-0 flex-1">
                      <div className="text-[13px] font-semibold text-ink">{c.label}</div>
                      <div className="text-[13px] text-ink-2">{c.question}</div>
                    </div>
                    <button
                      type="button"
                      className="icon-btn"
                      aria-label={`Remove column ${c.label}`}
                      onClick={() => setDraft(draft.filter((x) => x.key !== c.key))}
                    >
                      <Trash2 size={16} aria-hidden="true" />
                    </button>
                  </li>
                ))}
              </ul>
            )}
            <form onSubmit={add} className="space-y-3 rounded-lg bg-surface-alt/60 p-3">
              <div>
                <label htmlFor="cc-label" className="field-label">
                  Column name
                </label>
                <input id="cc-label" className="field" maxLength={40} placeholder="Optimizer" value={label} onChange={(e) => setLabel(e.target.value)} />
              </div>
              <div>
                <label htmlFor="cc-question" className="field-label">
                  Question for each paper
                </label>
                <textarea
                  id="cc-question"
                  className="field min-h-[72px] resize-y"
                  maxLength={300}
                  placeholder="Which optimizer and learning-rate schedule do the authors use?"
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                />
              </div>
              <button type="submit" className="btn btn-outline">
                <Plus size={15} aria-hidden="true" />
                Add column
              </button>
            </form>
            {error && <InlineError message={error} />}
          </>
        )}
      </div>
    </Modal>
  );
}
