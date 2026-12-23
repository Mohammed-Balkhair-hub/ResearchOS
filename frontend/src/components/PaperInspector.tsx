import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  BookOpenText,
  Check,
  ChevronDown,
  ChevronUp,
  EyeOff,
  ExternalLink,
  FileText,
  FileUp,
  Quote,
  Sparkles,
  Star,
  TableProperties,
  TriangleAlert,
  X,
} from 'lucide-react';
import { api, type CitationAudit, type PaperDetail } from '../api/client';
import { clusterColor } from '../theme/tokens';
import { errorMessage, fmtCompact } from '../lib/format';
import { useApp } from '../lib/store';
import { ErrorState, InlineError, LoadingState, Spinner, StanceBadge, StanceSummary, useDebounced } from '../lib/ui';

type SaveState = 'idle' | 'saving' | 'saved' | 'error';

const PDF_STATUS_COPY: Record<PaperDetail['pdf_status'], string> = {
  none: 'No full text yet. It is fetched automatically for top-ranked papers, or attach a PDF you have access to.',
  parsed: 'Full text parsed and indexed for chat, matrix extraction and citation audits.',
  failed: 'The PDF could not be downloaded or parsed. Attach a copy to index it.',
  unavailable: 'No open-access PDF was found. Attach a copy you have access to.',
};

export default function PaperInspector({ paperId, onClose }: { paperId: string; onClose: () => void }) {
  const { currentId, graph, theme, openPaper, openReader, reloadGraph, reportError, versions, job, startJob, toast } = useApp();
  const [detail, setDetail] = useState<PaperDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState('');
  const [saveState, setSaveState] = useState<SaveState>('idle');
  const [abstractOpen, setAbstractOpen] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const loadedFor = useRef<string | null>(null);

  const load = useCallback(async () => {
    if (!currentId) return;
    try {
      const data = await api.getPaper(currentId, paperId);
      setDetail(data);
      setError(null);
      // Only adopt the server's note when switching papers, never while the user is typing.
      if (loadedFor.current !== paperId) {
        loadedFor.current = paperId;
        setNote(data.note ?? '');
        setSaveState('idle');
      }
    } catch (err) {
      setError(errorMessage(err));
    }
  }, [currentId, paperId]);

  useEffect(() => {
    setDetail(null);
    setError(null);
    setAbstractOpen(false);
    setUploadError(null);
    scrollRef.current?.scrollTo({ top: 0 });
  }, [paperId]);

  // Refetch when the graph or matrix changes underneath (new audits, new matrix row…).
  const graphStamp = graph?.updated_at ?? null;
  useEffect(() => {
    void load();
  }, [load, graphStamp, versions.matrix]);

  const { run: queueNote, flush: flushNote } = useDebounced(async (id: string, text: string) => {
    if (!currentId) return;
    setSaveState('saving');
    try {
      await api.updatePaper(currentId, id, { note: text });
      setSaveState('saved');
    } catch (err) {
      setSaveState('error');
      reportError(err, 'Note not saved');
    }
  }, 700);

  // Flush a pending note when leaving this paper.
  useEffect(() => () => flushNote(), [paperId, flushNote]);

  const toggleStar = async () => {
    if (!currentId || !detail) return;
    const next = !detail.starred;
    setDetail({ ...detail, starred: next });
    try {
      await api.updatePaper(currentId, paperId, { starred: next });
      void reloadGraph();
    } catch (err) {
      setDetail((d) => (d ? { ...d, starred: !next } : d));
      reportError(err);
    }
  };

  const hidePaper = async () => {
    if (!currentId || !detail) return;
    if (!window.confirm('Hide this paper from the workspace? It will be left out of the graph, matrix, chat and frontier scan.')) return;
    try {
      await api.updatePaper(currentId, paperId, { hidden: true });
      toast('info', 'Paper hidden from this workspace.');
      onClose();
      void reloadGraph();
    } catch (err) {
      reportError(err);
    }
  };

  const onFile = async (file: File | undefined) => {
    if (!file || !currentId) return;
    if (file.type && file.type !== 'application/pdf') {
      setUploadError('Choose a PDF file.');
      return;
    }
    setUploading(true);
    setUploadError(null);
    try {
      const updated = await api.uploadPdf(currentId, paperId, file);
      setDetail(updated);
      toast('success', 'PDF parsed and indexed.');
      void reloadGraph();
    } catch (err) {
      setUploadError(errorMessage(err, 'The PDF could not be processed.'));
    } finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = '';
    }
  };

  const cluster = useMemo(
    () => (detail && detail.cluster !== null ? graph?.clusters.find((c) => c.id === detail.cluster) ?? null : null),
    [detail, graph],
  );

  const body = () => {
    if (error && !detail) return <ErrorState title="Could not load this paper" message={error} onRetry={() => void load()} />;
    if (!detail) return <LoadingState label="Loading paper…" />;
    const d = detail;
    const links = [
      d.doi ? { label: 'DOI', href: `https://doi.org/${d.doi}` } : null,
      d.arxiv_id ? { label: 'arXiv', href: `https://arxiv.org/abs/${d.arxiv_id}` } : null,
      d.pdf_url ? { label: 'PDF', href: d.pdf_url } : null,
      d.url && !d.doi && !d.arxiv_id ? { label: 'Source', href: d.url } : null,
    ].filter((l): l is { label: string; href: string } => l !== null);
    const longAbstract = d.abstract.length > 520;

    return (
      <div className="space-y-5 px-4 pb-8 pt-4">
        <section>
          <h2 className="text-[17px] font-semibold leading-snug text-ink">{d.title}</h2>
          <p className="mt-1.5 text-[13px] leading-relaxed text-ink-2">
            {d.authors.length > 8 ? `${d.authors.slice(0, 8).join(', ')}, +${d.authors.length - 8} more` : d.authors.join(', ') || d.authors_short}
          </p>
          <p className="mt-0.5 text-[13px] text-ink-2">{[d.venue, d.year].filter(Boolean).join(' · ') || 'Venue unknown'}</p>

          <div className="mt-3 flex flex-wrap items-center gap-1.5">
            {d.is_retracted && (
              <span className="badge bg-coral text-white">
                <TriangleAlert size={12} aria-hidden="true" />
                Retracted
              </span>
            )}
            {d.is_new && <span className="badge bg-teal text-white">New</span>}
            <span className="badge bg-surface-alt text-ink-2">
              {d.role === 'seed' ? 'Seed paper' : d.role === 'manual' ? 'Added manually' : 'Graph neighbour'}
            </span>
            {cluster && (
              <span className="badge bg-surface-alt text-ink">
                <span className="h-2 w-2 rounded-full" style={{ background: clusterColor(cluster.color_index, theme) }} aria-hidden="true" />
                {cluster.label}
              </span>
            )}
            {d.has_fulltext && (
              <span className="badge bg-surface-alt text-ink-2">
                <FileText size={12} aria-hidden="true" />
                Full text
              </span>
            )}
          </div>

          <dl className="mt-3 grid grid-cols-3 gap-2 text-center">
            <Stat label="Citations" value={fmtCompact(d.citation_count)} />
            <Stat label="Per year" value={d.velocity >= 10 ? fmtCompact(d.velocity) : d.velocity.toFixed(1)} hint="Citations per year over the last two years" />
            <Stat label="Relevance" value={d.relevance === null ? '—' : `${Math.round(d.relevance * 100)}%`} hint="Judged against this workspace's research direction" />
          </dl>

          {(d.stance.supporting > 0 || d.stance.contrasting > 0 || d.stance.extending > 0) && (
            <div className="mt-3">
              <StanceSummary counts={d.stance} showMentions />
            </div>
          )}

          {links.length > 0 && (
            <div className="mt-3 flex flex-wrap gap-2">
              {links.map((l) => (
                <a key={l.label} className="btn btn-outline" href={l.href} target="_blank" rel="noopener noreferrer">
                  {l.label}
                  <ExternalLink size={14} aria-hidden="true" />
                </a>
              ))}
            </div>
          )}
        </section>

        {d.tldr && (
          <section className="rounded-lg border border-teal/40 bg-teal/10 p-3">
            <div className="section-title mb-1 flex items-center gap-1.5 !text-ink-2">
              <Sparkles size={12} aria-hidden="true" />
              TL;DR
            </div>
            <p className="text-[13px] leading-relaxed text-ink">{d.tldr}</p>
          </section>
        )}

        <section>
          <h3 className="section-title mb-1.5">Abstract</h3>
          {d.abstract ? (
            <>
              <p className={`text-[13px] leading-relaxed text-ink ${!abstractOpen && longAbstract ? 'line-clamp-4' : ''}`}>{d.abstract}</p>
              {longAbstract && (
                <button type="button" className="btn btn-ghost -ml-3 mt-1" onClick={() => setAbstractOpen((v) => !v)} aria-expanded={abstractOpen}>
                  {abstractOpen ? <ChevronUp size={15} aria-hidden="true" /> : <ChevronDown size={15} aria-hidden="true" />}
                  {abstractOpen ? 'Show less' : 'Show full abstract'}
                </button>
              )}
            </>
          ) : (
            <p className="text-[13px] text-ink-3">No abstract is available from the indexing services for this paper.</p>
          )}
        </section>

        <section>
          <h3 className="section-title mb-1.5 flex items-center gap-1.5">
            <TableProperties size={12} aria-hidden="true" />
            Matrix summary
          </h3>
          {d.matrix ? (
            <dl className="space-y-2.5 rounded-lg border border-line bg-surface-alt/50 p-3">
              <MatrixField label="Problem" value={d.matrix.problem} />
              <MatrixField label="Method" value={d.matrix.method} />
              <MatrixField label="Key contribution" value={d.matrix.key_contribution} />
              <MatrixField label="Results" value={d.matrix.results} />
              <MatrixField label="Limitations" value={d.matrix.limitations} />
              {d.matrix.datasets.length > 0 && <MatrixField label="Datasets" value={d.matrix.datasets.join(', ')} />}
              <p className="text-[11px] text-ink-3">
                Extracted from the {d.matrix.source === 'fulltext' ? 'full text' : 'abstract only'} · {d.matrix.model}
              </p>
            </dl>
          ) : (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-dashed border-line p-3">
              <p className="text-[13px] text-ink-2">Not extracted yet.</p>
              <button
                type="button"
                className="btn btn-outline"
                disabled={job !== null}
                onClick={() => void startJob('extract', { paper_ids: [d.id] })}
              >
                Extract this paper
              </button>
            </div>
          )}
        </section>

        <section>
          <h3 className="section-title mb-1.5 flex items-center gap-1.5">
            <BookOpenText size={12} aria-hidden="true" />
            Full text
          </h3>
          <p className="text-[13px] leading-relaxed text-ink-2">{PDF_STATUS_COPY[d.pdf_status]}</p>
          <input
            ref={fileRef}
            type="file"
            accept="application/pdf,.pdf"
            className="sr-only"
            id={`pdf-upload-${d.id}`}
            onChange={(e) => void onFile(e.target.files?.[0])}
          />
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="btn btn-primary"
              title="Open the PDF with the three-pass guide, a tutor beside the page, and tools to highlight and write"
              onClick={() => {
                openReader(d.id);
                openPaper(null);
              }}
            >
              <BookOpenText size={15} aria-hidden="true" />
              Read and annotate
            </button>
            <button type="button" className="btn btn-outline" disabled={uploading} onClick={() => fileRef.current?.click()}>
              {uploading ? <Spinner size={15} /> : <FileUp size={15} aria-hidden="true" />}
              {uploading ? 'Parsing PDF…' : d.pdf_status === 'parsed' ? 'Replace PDF' : 'Attach PDF'}
            </button>
          </div>
          {uploadError && (
            <div className="mt-2">
              <InlineError message={uploadError} />
            </div>
          )}
        </section>

        <section>
          <div className="mb-1.5 flex items-center justify-between">
            <label htmlFor={`note-${d.id}`} className="section-title">
              Notes
            </label>
            <span className="text-[11px] text-ink-3" aria-live="polite">
              {saveState === 'saving' && 'Saving…'}
              {saveState === 'saved' && (
                <span className="inline-flex items-center gap-1">
                  <Check size={12} aria-hidden="true" />
                  Saved
                </span>
              )}
              {saveState === 'error' && <span className="text-coral">Not saved</span>}
            </span>
          </div>
          <textarea
            id={`note-${d.id}`}
            className="field min-h-[96px] resize-y"
            placeholder="Your notes on this paper. Saved automatically and kept with the workspace."
            value={note}
            onChange={(e) => {
              setNote(e.target.value);
              setSaveState('idle');
              queueNote(d.id, e.target.value);
            }}
            onBlur={() => flushNote()}
          />
        </section>

        <CitationList
          title="Cited by"
          empty="No paper in this workspace cites it yet."
          audits={d.cited_by}
          idOf={(a) => a.citing_id}
          titleOf={(a) => a.citing_title}
          extra={d.neighbors.filter((n) => n.direction === 'cited_by')}
          onOpen={openPaper}
        />
        <CitationList
          title="Cites"
          empty="It cites no other paper in this workspace."
          audits={d.cites}
          idOf={(a) => a.cited_id}
          titleOf={(a) => a.cited_title}
          extra={d.neighbors.filter((n) => n.direction === 'cites')}
          onOpen={openPaper}
        />

        <section className="border-t border-line pt-4">
          <button type="button" className="btn btn-ghost -ml-3" onClick={() => void hidePaper()}>
            <EyeOff size={15} aria-hidden="true" />
            Hide from this workspace
          </button>
        </section>
      </div>
    );
  };

  return (
    <aside className="flex h-full min-h-0 w-full flex-col border-l border-line bg-surface" aria-label="Paper inspector">
      <header
        className="flex shrink-0 items-center justify-between gap-2 border-b border-line px-3 py-2"
        style={{ paddingTop: 'max(0.5rem, var(--sat))' }}
      >
        <span className="section-title pl-1">Paper inspector</span>
        <div className="flex items-center gap-1">
          <button
            type="button"
            className="icon-btn"
            onClick={() => void toggleStar()}
            disabled={!detail}
            aria-pressed={detail?.starred ?? false}
            aria-label={detail?.starred ? 'Remove star' : 'Star this paper'}
          >
            <Star size={18} className={detail?.starred ? 'fill-accent text-accent' : ''} aria-hidden="true" />
          </button>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Close inspector" data-autofocus>
            <X size={18} aria-hidden="true" />
          </button>
        </div>
      </header>
      <div ref={scrollRef} className="scroll-y min-h-0 flex-1" style={{ paddingBottom: 'var(--sab)' }}>
        {body()}
      </div>
    </aside>
  );
}

function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-lg border border-line bg-surface-alt/50 px-2 py-1.5" title={hint}>
      <dd className="text-[15px] font-semibold tabular-nums text-ink">{value}</dd>
      <dt className="text-[10.5px] font-semibold uppercase tracking-wide text-ink-3">{label}</dt>
    </div>
  );
}

function MatrixField({ label, value }: { label: string; value: string }) {
  if (!value) return null;
  return (
    <div>
      <dt className="text-[11px] font-semibold uppercase tracking-wide text-ink-3">{label}</dt>
      <dd className="text-[13px] leading-relaxed text-ink">{value}</dd>
    </div>
  );
}

const SOURCE_LABEL: Record<CitationAudit['source'], string> = {
  semantic_scholar: 'citation context',
  fulltext: 'full text',
  abstract: 'inferred from abstracts',
};

function CitationList({
  title,
  empty,
  audits,
  idOf,
  titleOf,
  extra,
  onOpen,
}: {
  title: string;
  empty: string;
  audits: CitationAudit[];
  idOf: (a: CitationAudit) => string;
  titleOf: (a: CitationAudit) => string;
  extra: PaperDetail['neighbors'];
  onOpen: (id: string) => void;
}) {
  const [showAll, setShowAll] = useState(false);
  const auditedIds = new Set(audits.map(idOf));
  const unaudited = extra.filter((n) => !auditedIds.has(n.id));
  const total = audits.length + unaudited.length;
  // Critiques first: they are what a researcher most needs to see.
  const rank: Record<string, number> = { contrasting: 0, extending: 1, supporting: 2, mentioning: 3 };
  const sorted = [...audits].sort((a, b) => rank[a.stance] - rank[b.stance] || b.confidence - a.confidence);
  const LIMIT = 6;
  const visibleAudits = showAll ? sorted : sorted.slice(0, LIMIT);
  const visibleExtra = showAll ? unaudited : unaudited.slice(0, Math.max(0, LIMIT - visibleAudits.length));

  return (
    <section>
      <h3 className="section-title mb-1.5">
        {title} <span className="font-semibold text-ink-2">({total})</span>
      </h3>
      {total === 0 ? (
        <p className="text-[13px] text-ink-3">{empty}</p>
      ) : (
        <ul className="space-y-2">
          {visibleAudits.map((a) => (
            <li key={`${a.citing_id}-${a.cited_id}`} className="rounded-lg border border-line p-2.5">
              <button
                type="button"
                className="tap-row w-full text-left text-[13px] font-medium leading-snug text-link hover:underline"
                onClick={() => onOpen(idOf(a))}
              >
                {titleOf(a)}
              </button>
              <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                <StanceBadge stance={a.stance} confidence={a.confidence} />
                <span className="text-[11px] text-ink-3">from {SOURCE_LABEL[a.source]}</span>
              </div>
              {a.evidence && (
                <blockquote className="mt-2 flex gap-1.5 text-xs leading-relaxed text-ink-2">
                  <Quote size={12} className="mt-0.5 shrink-0 text-ink-3" aria-hidden="true" />
                  <span>{a.evidence}</span>
                </blockquote>
              )}
              {a.rationale && <p className="mt-1.5 text-xs leading-relaxed text-ink-2">{a.rationale}</p>}
            </li>
          ))}
          {visibleExtra.map((n) => (
            <li key={n.id}>
              <button
                type="button"
                className="tap-row flex w-full items-baseline gap-2 rounded-lg px-2.5 py-1.5 text-left text-[13px] leading-snug text-link hover:bg-surface-alt"
                onClick={() => onOpen(n.id)}
              >
                <span className="min-w-0 flex-1">{n.title}</span>
                {n.year && <span className="shrink-0 text-xs tabular-nums text-ink-3">{n.year}</span>}
              </button>
            </li>
          ))}
        </ul>
      )}
      {total > LIMIT && (
        <button type="button" className="btn btn-ghost -ml-3 mt-1" onClick={() => setShowAll((v) => !v)} aria-expanded={showAll}>
          {showAll ? <ChevronUp size={15} aria-hidden="true" /> : <ChevronDown size={15} aria-hidden="true" />}
          {showAll ? 'Show fewer' : `Show all ${total}`}
        </button>
      )}
    </section>
  );
}
