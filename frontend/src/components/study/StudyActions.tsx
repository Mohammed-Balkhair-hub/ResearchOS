import { useEffect, useRef, useState } from 'react';
import { BookText, Check, ClipboardCopy, Download, FileDown, MoreHorizontal, PackageOpen, Trash2 } from 'lucide-react';
import { api, type ContextPack, type Study } from '../../api/client';
import { errorMessage, fmtCompact, saveTextFile, slugify } from '../../lib/format';
import { useApp } from '../../lib/store';
import { InlineError, MenuItem, Popover, Spinner } from '../../lib/ui';

type Detail = 'compact' | 'full';

/** Clipboard write that also works where `navigator.clipboard` is unavailable (plain-http LAN pages, some WKWebViews). */
async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fall through to the selection-based copy */
  }
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.top = '0';
  area.style.left = '0';
  area.style.opacity = '0';
  document.body.appendChild(area);
  area.focus();
  area.select();
  area.setSelectionRange(0, text.length);
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch {
    ok = false;
  }
  area.remove();
  return ok;
}

/**
 * "Copy context for another assistant": everything known about the gap as one Markdown brief,
 * to paste into any assistant and continue the thinking there.
 */
export function ContextButton({ study }: { study: Study }) {
  const { currentId, toast } = useApp();
  const [open, setOpen] = useState(false);
  const [detail, setDetail] = useState<Detail>('full');
  const [pack, setPack] = useState<ContextPack | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const btn = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open || !currentId) return;
    let cancelled = false;
    setPack(null);
    setError(null);
    setCopied(false);
    api
      .getStudyContext(currentId, study.id, detail)
      .then((p) => {
        if (!cancelled) setPack(p);
      })
      .catch((err) => {
        if (!cancelled) setError(errorMessage(err, 'The context could not be assembled.'));
      });
    return () => {
      cancelled = true;
    };
  }, [open, detail, currentId, study.id, study.updated_at]);

  const copy = async () => {
    if (!pack) return;
    if (await copyText(pack.markdown)) {
      setCopied(true);
      toast('success', 'Context copied. Paste it into your assistant.');
      window.setTimeout(() => setCopied(false), 2000);
    } else {
      toast('warn', 'Copying is blocked here. Use “Download .md” instead.');
    }
  };

  const download = async () => {
    if (!pack) return;
    await saveTextFile(`${slugify(study.title) || 'study'}-context.md`, 'text/markdown', pack.markdown);
  };

  return (
    <>
      <button ref={btn} type="button" className="btn btn-accent" onClick={() => setOpen((v) => !v)} aria-expanded={open} aria-haspopup="dialog">
        <PackageOpen size={16} aria-hidden="true" />
        <span className="hidden sm:inline">Copy context for another assistant</span>
        <span className="sm:hidden">Copy context</span>
      </button>
      <Popover open={open} onClose={() => setOpen(false)} anchor={btn} align="end" width={360} label="Context for another assistant">
        <div className="space-y-3 p-3.5">
          <div>
            <h3 className="text-sm font-semibold text-ink">Take this gap to another assistant</h3>
            <p className="mt-1 text-[13px] leading-relaxed text-ink-2">
              One Markdown brief with the gap, the state of the sub-problem, the reading list, the facts from each paper and your notes.
              Paste it into any assistant and ask for ideas, a critique or a plan.
            </p>
          </div>
          <div className="grid grid-cols-2 gap-1 rounded-lg bg-surface-alt p-1" role="group" aria-label="How much to include">
            {(
              [
                ['compact', 'Compact', 'Titles, roles and key facts'],
                ['full', 'Full', 'Adds abstracts and all notes'],
              ] as [Detail, string, string][]
            ).map(([id, label, hint]) => (
              <button
                key={id}
                type="button"
                aria-pressed={detail === id}
                title={hint}
                className={`btn flex-col !items-start !gap-0 !py-1.5 text-left ${detail === id ? 'bg-surface text-ink shadow-card' : 'text-ink-2'}`}
                onClick={() => setDetail(id)}
              >
                <span className="text-[13px] font-semibold">{label}</span>
                <span className="text-[11px] font-normal text-ink-3">{hint}</span>
              </button>
            ))}
          </div>
          {error ? (
            <InlineError message={error} />
          ) : !pack ? (
            <div className="flex items-center gap-2 text-[13px] text-ink-2" role="status">
              <Spinner size={14} /> Assembling…
            </div>
          ) : (
            <p className="text-xs text-ink-2" aria-live="polite">
              {pack.papers} paper{pack.papers === 1 ? '' : 's'} · about {fmtCompact(pack.approx_tokens)} tokens
              {pack.approx_tokens > 100_000 && ' · large: use Compact if your assistant has a small context window'}
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn btn-primary flex-1" disabled={!pack} onClick={() => void copy()}>
              {copied ? <Check size={15} aria-hidden="true" /> : <ClipboardCopy size={15} aria-hidden="true" />}
              {copied ? 'Copied' : 'Copy to clipboard'}
            </button>
            <button type="button" className="btn btn-outline" disabled={!pack} onClick={() => void download()}>
              <Download size={15} aria-hidden="true" />
              Download .md
            </button>
          </div>
        </div>
      </Popover>
    </>
  );
}

/** Export notebook / BibTeX, and delete. */
export function StudyMenu({ study, onDelete }: { study: Study; onDelete: () => void }) {
  const { currentId } = useApp();
  const [open, setOpen] = useState(false);
  const btn = useRef<HTMLButtonElement>(null);
  if (!currentId) return null;
  return (
    <>
      <button
        ref={btn}
        type="button"
        className="icon-btn border border-line"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-haspopup="menu"
        aria-label="Export and more"
        title="Export and more"
      >
        <MoreHorizontal size={18} aria-hidden="true" />
      </button>
      <Popover open={open} onClose={() => setOpen(false)} anchor={btn} align="end" width={280} label="Export and more">
        <div className="py-1.5" role="menu">
          <MenuItem icon={<BookText size={16} aria-hidden="true" />} href={api.studyExportUrl(currentId, study.id, 'notebook')} onClick={() => setOpen(false)}>
            Export notebook <span className="font-normal text-ink-3">· Markdown</span>
          </MenuItem>
          <MenuItem icon={<FileDown size={16} aria-hidden="true" />} href={api.studyExportUrl(currentId, study.id, 'bibtex')} onClick={() => setOpen(false)}>
            Export references <span className="font-normal text-ink-3">· BibTeX</span>
          </MenuItem>
          <p className="px-3 pb-1.5 pt-1 text-[11px] leading-snug text-ink-3">
            The notebook holds the gap, the reading plan with your progress, the matrix and every note, in reading order.
          </p>
          <div className="my-1 border-t border-line" />
          <MenuItem
            icon={<Trash2 size={16} aria-hidden="true" />}
            onClick={() => {
              setOpen(false);
              onDelete();
            }}
          >
            Delete this study
          </MenuItem>
        </div>
      </Popover>
    </>
  );
}
