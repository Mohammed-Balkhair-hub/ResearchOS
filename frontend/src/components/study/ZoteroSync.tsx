import { useCallback, useEffect, useState } from 'react';
import { ArrowUpRight, CircleAlert, CircleCheck, RefreshCw } from 'lucide-react';
import { api, type Study, type ZoteroStatus } from '../../api/client';
import { errorMessage, relTime } from '../../lib/format';
import { useApp } from '../../lib/store';
import { InlineError, LoadingState, Modal, ProgressBar, Spinner, Switch } from '../../lib/ui';

const LS_PDFS = 'ros.zotero.pdfs';

function megabytes(bytes: number): string {
  return bytes >= 1024 * 1024 * 1024 ? `${(bytes / 1024 / 1024 / 1024).toFixed(1)} GB` : `${Math.max(1, Math.round(bytes / 1024 / 1024))} MB`;
}

/** Send a study to Zotero and bring back what was annotated there. */
export default function ZoteroSync({ study, open, onClose }: { study: Study; open: boolean; onClose: () => void }) {
  const { currentId, setSettingsOpen } = useApp();
  const [status, setStatus] = useState<ZoteroStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [withPdfs, setWithPdfs] = useState(() => {
    try {
      return window.localStorage.getItem(LS_PDFS) === '1';
    } catch {
      return false;
    }
  });

  const load = useCallback(async () => {
    if (!currentId) return;
    try {
      setStatus(await api.getStudyZotero(currentId, study.id));
      setError(null);
    } catch (err) {
      setError(errorMessage(err));
    }
  }, [currentId, study.id]);

  useEffect(() => {
    if (open) void load();
  }, [open, load]);

  const running = status?.running ?? false;
  useEffect(() => {
    if (!open || !running) return;
    const timer = window.setInterval(() => void load(), 1200);
    return () => window.clearInterval(timer);
  }, [open, running, load]);

  const sync = async () => {
    if (!currentId) return;
    try {
      window.localStorage.setItem(LS_PDFS, withPdfs ? '1' : '0');
    } catch {
      /* private mode */
    }
    try {
      setStatus(await api.syncStudyZotero(currentId, study.id, withPdfs));
      setError(null);
    } catch (err) {
      setError(errorMessage(err));
    }
  };

  const last = status?.last ?? null;
  const done = last
    ? [
        last.created && `${last.created} added`,
        last.matched && `${last.matched} matched to items you already had`,
        last.updated && `${last.updated} updated`,
        last.notes && `${last.notes} note${last.notes === 1 ? '' : 's'} sent`,
        last.pdfs && `${last.pdfs} PDF${last.pdfs === 1 ? '' : 's'} uploaded`,
        `${last.annotations} annotation${last.annotations === 1 ? '' : 's'} from Zotero`,
      ].filter(Boolean)
    : [];

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Sync with Zotero"
      width={560}
      footer={
        status?.has_key ? (
          <>
            {status.collection_url && (
              <a className="btn btn-ghost mr-auto" href={status.collection_url} target="_blank" rel="noopener noreferrer">
                Open in Zotero
                <ArrowUpRight size={15} aria-hidden="true" />
              </a>
            )}
            <button type="button" className="btn btn-outline" onClick={onClose}>
              Close
            </button>
            <button type="button" className="btn btn-accent" disabled={running} onClick={() => void sync()}>
              {running ? <Spinner size={15} /> : <RefreshCw size={15} aria-hidden="true" />}
              {running ? 'Syncing…' : last ? 'Sync now' : 'Send to Zotero'}
            </button>
          </>
        ) : undefined
      }
    >
      <div className="space-y-4 p-5 text-[13px] leading-relaxed text-ink">
        {error && <InlineError message={error} />}
        {!status ? (
          <LoadingState label="Checking…" />
        ) : !status.has_key ? (
          <div className="space-y-3">
            <p>
              Connect your Zotero account first. You make a key at zotero.org and paste it into Settings; it stays on this computer.
            </p>
            <button
              type="button"
              className="btn btn-accent"
              onClick={() => {
                onClose();
                setSettingsOpen(true);
              }}
            >
              Open Settings
            </button>
          </div>
        ) : (
          <>
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="card p-3">
                <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-2">Goes to Zotero</h3>
                <ul className="mt-1.5 list-disc space-y-1 pl-4">
                  <li>This study as a collection, each paper as an item in it</li>
                  <li>Tags for the plan's section and whether you have read it</li>
                  <li>Your notes on each paper, and the study's synthesis</li>
                  <li>With PDFs on: each PDF, with the guide's marks and yours inside it</li>
                </ul>
              </div>
              <div className="card p-3">
                <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-2">Comes back</h3>
                <ul className="mt-1.5 list-disc space-y-1 pl-4">
                  <li>What you highlight, underline, write and note in Zotero on the file named “PDF (ResearchOS)”</li>
                  <li>It shows in the reading room, and you change it in Zotero</li>
                </ul>
              </div>
            </div>

            <div className="flex items-start gap-3">
              <Switch checked={withPdfs} onChange={setWithPdfs} label="Send the PDFs" />
              <div className="min-w-0">
                <div className="font-semibold">Send the PDFs</div>
                <p className="text-ink-2">
                  Needed to annotate in Zotero.{' '}
                  {status.pdf_count > 0
                    ? `${status.pdf_count} PDF${status.pdf_count === 1 ? '' : 's'} not yet in Zotero, about ${megabytes(status.pdf_bytes)} of your Zotero storage (300 MB on a free account).`
                    : 'Every PDF of this plan is already there; only the ones with new marks are sent again.'}
                </p>
              </div>
            </div>

            {running && (
              <div className="card space-y-2 p-3" aria-live="polite">
                <div className="flex items-center gap-2 font-semibold">
                  <Spinner size={15} className="text-accent" />
                  {status.progress?.stage ?? 'Working'}
                  {status.progress && status.progress.total > 1 && (
                    <span className="font-normal text-ink-2">
                      {status.progress.done} of {status.progress.total}
                    </span>
                  )}
                </div>
                <ProgressBar value={status.progress && status.progress.total > 0 ? status.progress.done / status.progress.total : 0} indeterminate={!status.progress || status.progress.total <= 1} />
              </div>
            )}

            {!running && status.error && <InlineError message={status.error} />}

            {!running && last && (
              <div className="card space-y-1.5 p-3">
                <div className="flex items-center gap-2 font-semibold">
                  {last.problems.length ? <CircleAlert size={16} className="text-gold" aria-hidden="true" /> : <CircleCheck size={16} className="text-green" aria-hidden="true" />}
                  Synced {relTime(last.synced_at)}
                  <span className="font-normal text-ink-2">· {last.papers} papers{status.username ? ` · ${status.username}` : ''}</span>
                </div>
                <p className="text-ink-2">{done.join(' · ')}.</p>
                {last.problems.length > 0 && (
                  <ul className="list-disc space-y-1 pl-4 text-ink">
                    {last.problems.map((problem, i) => (
                      <li key={i}>{problem}</li>
                    ))}
                  </ul>
                )}
              </div>
            )}

            <p className="text-xs text-ink-3">
              An item's title, authors and other details are never rewritten once it is in Zotero, and your own tags and collections there are kept.
              Do not use Import Annotations in Zotero on these PDFs: the marks made here would be copied.
            </p>
          </>
        )}
      </div>
    </Modal>
  );
}
