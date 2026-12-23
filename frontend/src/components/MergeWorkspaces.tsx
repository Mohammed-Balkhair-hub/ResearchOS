import { useEffect, useState } from 'react';
import { Combine, TriangleAlert } from 'lucide-react';
import { api, type MergePreview } from '../api/client';
import { BRAND } from '../theme/tokens';
import { errorMessage } from '../lib/format';
import { useApp } from '../lib/store';
import { InlineError, Modal, Spinner } from '../lib/ui';

/** The map is drawn and expanded with up to this many papers in mind. */
const COMFORTABLE = 400;

/**
 * Merge workspaces into a new one. Each paper is held once, the citation links of all sources are
 * kept and new ones between them are found, and the map is ranked and clustered afresh. The
 * sources stay as they are; frontier scans, studies and ideas stay with them.
 */
export default function MergeWorkspaces({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { workspaces, currentId, reloadWorkspaces, selectWorkspace, setTab, toast } = useApp();
  const [picked, setPicked] = useState<string[]>([]);
  const [preview, setPreview] = useState<MergePreview | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [query, setQuery] = useState('');
  // Once the reader has typed in a field, the suggestion no longer overwrites it.
  const [touched, setTouched] = useState({ name: false, query: false });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setPicked(currentId ? [currentId] : []);
    setPreview(null);
    setPreviewError(null);
    setName('');
    setQuery('');
    setTouched({ name: false, query: false });
    setError(null);
    // Only when the dialog opens: the selection is the reader's from then on.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const key = picked.join(',');
  useEffect(() => {
    if (!open || picked.length < 2) {
      setPreview(null);
      setPreviewError(null);
      return;
    }
    let cancelled = false;
    setPreviewError(null);
    api
      .mergePreview(picked)
      .then((p) => {
        if (cancelled) return;
        setPreview(p);
        setName((v) => (touched.name ? v : p.suggested_name));
        setQuery((v) => (touched.query ? v : p.suggested_query));
      })
      .catch((err) => {
        if (!cancelled) setPreviewError(errorMessage(err, 'The merge could not be previewed.'));
      });
    return () => {
      cancelled = true;
    };
    // `touched` is read, not watched: typing must not refetch the preview.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, key]);

  const toggle = (id: string) => setPicked((list) => (list.includes(id) ? list.filter((x) => x !== id) : [...list, id]));
  const running = workspaces.filter((w) => picked.includes(w.id) && w.active_job?.status === 'running');
  const ready = picked.length >= 2 && preview !== null && name.trim().length > 0 && query.trim().length >= 3 && running.length === 0;
  const left = preview ? [preview.not_carried.scans && `${preview.not_carried.scans} frontier scan${preview.not_carried.scans === 1 ? '' : 's'}`,
    preview.not_carried.studies && `${preview.not_carried.studies} stud${preview.not_carried.studies === 1 ? 'y' : 'ies'}`,
    preview.not_carried.ideas && `${preview.not_carried.ideas} idea${preview.not_carried.ideas === 1 ? '' : 's'}`].filter(Boolean) : [];

  const submit = async () => {
    if (!ready || busy) return;
    setBusy(true);
    setError(null);
    try {
      const ws = await api.mergeWorkspaces({ source_ids: picked, name: name.trim(), query: query.trim() });
      await reloadWorkspaces();
      selectWorkspace(ws.id);
      setTab('graph');
      toast('success', 'Merged. Linking the papers across the maps and clustering the whole…');
      onClose();
    } catch (err) {
      setError(errorMessage(err, 'The workspaces could not be merged.'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Merge workspaces"
      width={600}
      footer={
        <>
          <button type="button" className="btn btn-ghost" onClick={onClose}>
            Cancel
          </button>
          <button type="button" className="btn btn-accent" disabled={!ready || busy} onClick={() => void submit()}>
            {busy ? <Spinner size={15} /> : <Combine size={15} aria-hidden="true" />}
            {busy ? 'Merging…' : 'Merge into a new workspace'}
          </button>
        </>
      }
    >
      <div className="space-y-4 p-5">
        <p className="text-[13px] leading-relaxed text-ink-2">
          The workspaces you choose become one new workspace. A paper that several of them hold is kept once, their citation links are joined and new links
          between them are found, and the map is clustered again as a whole. The workspaces you merge stay as they are.
        </p>

        <fieldset>
          <legend className="field-label">Workspaces to merge</legend>
          <ul className="space-y-1">
            {workspaces.map((w) => {
              const on = picked.includes(w.id);
              return (
                <li key={w.id}>
                  <label className={`tap-row flex cursor-pointer items-center gap-3 rounded-lg border p-2.5 ${on ? 'border-brand-hover bg-surface-alt' : 'border-line hover:bg-surface-alt'}`}>
                    <input type="checkbox" className="h-4 w-4 shrink-0 accent-[#F09021]" checked={on} onChange={() => toggle(w.id)} />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[13px] font-semibold text-ink">{w.name}</span>
                      <span className="block truncate text-xs text-ink-3">{w.query}</span>
                    </span>
                    <span className="shrink-0 text-xs text-ink-2">{w.paper_count} papers</span>
                  </label>
                </li>
              );
            })}
          </ul>
        </fieldset>

        {picked.length < 2 ? (
          <p className="text-xs text-ink-3">Choose at least two.</p>
        ) : previewError ? (
          <InlineError message={previewError} />
        ) : !preview ? (
          <div className="flex items-center gap-2 text-[13px] text-ink-2" role="status">
            <Spinner size={14} /> Counting…
          </div>
        ) : (
          <div className="space-y-1.5 rounded-lg bg-surface-alt p-3 text-[13px] leading-relaxed text-ink-2" aria-live="polite">
            <p>
              <span className="font-semibold text-ink">{preview.papers.toLocaleString()} papers</span> in the merged workspace
              {preview.duplicates > 0
                ? `: ${preview.duplicates.toLocaleString()} appear${preview.duplicates === 1 ? 's' : ''} in more than one of these and ${preview.duplicates === 1 ? 'is' : 'are'} kept once.`
                : '. None of them appears in more than one of these.'}
            </p>
            <p>
              Stars, notes, citation audits and matrix rows come along. {left.length > 0 ? `Not carried over: ${left.join(', ')}. They stay` : 'Frontier scans, studies and ideas stay'} in
              their own workspace, and the merged one is scanned again.
            </p>
            {preview.papers > COMFORTABLE && (
              <p className="flex items-start gap-1.5 font-medium text-ink">
                <TriangleAlert size={15} className="mt-0.5 shrink-0" style={{ color: BRAND.accentHover }} aria-hidden="true" />
                More than {COMFORTABLE} papers: the map can be slow to draw, and a later “Check for New Papers” adds new matches but no longer grows it through citations.
              </p>
            )}
          </div>
        )}

        {running.length > 0 && <InlineError message={`A job is still running in “${running[0].name}”. Merge when it has finished.`} />}

        <div>
          <label htmlFor="merge-name" className="field-label">
            Name
          </label>
          <input
            id="merge-name"
            className="field"
            value={name}
            maxLength={120}
            onChange={(e) => {
              setName(e.target.value);
              setTouched((t) => ({ ...t, name: true }));
            }}
          />
        </div>
        <div>
          <label htmlFor="merge-query" className="field-label">
            Research direction
          </label>
          <textarea
            id="merge-query"
            className="field min-h-[84px] resize-y"
            value={query}
            maxLength={2000}
            onChange={(e) => {
              setQuery(e.target.value);
              setTouched((t) => ({ ...t, query: true }));
            }}
          />
          <p className="mt-1 text-xs leading-relaxed text-ink-3">
            The frontier scan reads this as the field it has to split into sub-problems. Rewrite it as one sentence that describes the combined field.
          </p>
        </div>

        {error && <InlineError message={error} />}
      </div>
    </Modal>
  );
}
