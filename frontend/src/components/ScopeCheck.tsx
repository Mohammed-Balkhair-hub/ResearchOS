import { useRef, useState } from 'react';
import { AlertTriangle, ScanSearch } from 'lucide-react';
import type { Workspace } from '../api/client';
import { Popover } from '../lib/ui';

const count = (n: number | null | undefined) => (n ?? 0).toLocaleString();

/**
 * How the direction was read, and what the search then covered.
 *
 * A search can only be as right as its reading of the topic, and only the person who wrote the topic
 * knows what they meant. So the reading is shown: the parts a paper must be about, what was left out
 * as a neighbouring topic, and how much of the matching literature was read.
 */
export default function ScopeCheck({ workspace }: { workspace: Workspace }) {
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const scope = workspace.config.scope;
  const check = workspace.config.search_check;
  const parts = scope?.parts ?? [];
  if (!parts.length) return null;
  const warnings = check?.warnings ?? [];
  const rounds = check?.rounds ?? [];
  const learned = rounds.flatMap((r) => r.new_terms);
  const readAll = check?.matching != null && (check.judged ?? 0) >= check.matching;

  return (
    <>
      <button
        ref={button}
        type="button"
        className="btn btn-ghost !px-2.5"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-haspopup="dialog"
        title="How your topic was read, and what the search covered"
      >
        <ScanSearch size={16} aria-hidden="true" />
        <span className="hidden sm:inline">Scope</span>
        {warnings.length > 0 && (
          <span className="badge bg-accent text-accent-ink" aria-label={`${warnings.length} things to check`}>
            {warnings.length}
          </span>
        )}
      </button>
      <Popover open={open} onClose={() => setOpen(false)} anchor={button} width={420} align="end" label="How the topic was read">
        <div className="scroll-y max-h-[70vh] space-y-4 p-4 text-[13px] leading-relaxed">
          <section>
            <h3 className="field-label !mb-1">How your topic was read</h3>
            <p className="text-ink">{scope?.reading}</p>
          </section>

          {warnings.length > 0 && (
            <ul className="space-y-1.5 rounded-lg border border-accent/40 bg-accent/10 p-2.5">
              {warnings.map((w) => (
                <li key={w} className="flex gap-2 text-ink">
                  <AlertTriangle size={14} className="mt-0.5 shrink-0 text-accent" aria-hidden="true" />
                  <span>{w}</span>
                </li>
              ))}
            </ul>
          )}

          <section>
            <h3 className="field-label !mb-1">A paper belongs when it is about</h3>
            <ol className="space-y-2">
              {parts.map((p, i) => (
                <li key={p.name}>
                  <p className="font-medium text-ink">
                    {i + 1}. {p.name}
                    {!p.required && <span className="ml-1.5 font-normal text-ink-3">optional</span>}
                    {p.restored && <span className="ml-1.5 font-normal text-accent-hover">put back</span>}
                  </p>
                  <p className="text-ink-2">Searched as: {p.terms.join(', ')}</p>
                  {(p.learned?.length ?? 0) > 0 && <p className="text-ink-3">Also searched, from the papers found: {p.learned!.join(', ')}</p>}
                </li>
              ))}
            </ol>
          </section>

          {(scope?.out_of_scope?.length ?? 0) > 0 && (
            <section>
              <h3 className="field-label !mb-1">Left out as neighbouring topics</h3>
              <p className="text-ink-2">{scope!.out_of_scope!.join('; ')}</p>
            </section>
          )}

          {check && (
            <section>
              <h3 className="field-label !mb-1">What the search covered</h3>
              <ul className="space-y-1 text-ink-2">
                {check.matching != null && (
                  <li>
                    <span className="font-medium text-ink">{count(check.matching)}</span> papers name every part in their title or abstract.
                    {readAll ? ' All of them were read.' : ''}
                  </li>
                )}
                <li>
                  <span className="font-medium text-ink">{count(check.judged)}</span> abstracts were judged part by part:{' '}
                  <span className="font-medium text-ink">{count(check.on_topic)}</span> on topic, {count(check.adjacent)} adjacent.
                </li>
                {check.in_map != null && (
                  <li>
                    <span className="font-medium text-ink">{count(check.in_map)}</span> of the on-topic papers are in the map
                    {check.left_out ? `; ${count(check.left_out)} did not fit.` : '.'}
                  </li>
                )}
                {rounds.length > 1 && (
                  <li>
                    Searched {rounds.length} times. The later rounds used words taken from the papers found
                    {learned.length > 0 ? ` (${learned.slice(0, 8).join(', ')})` : ''} and added {count(rounds.slice(1).reduce((n, r) => n + r.on_topic, 0))}{' '}
                    on-topic papers.
                  </li>
                )}
              </ul>
            </section>
          )}

          <p className="text-ink-3">
            If this is not what you meant, make a new workspace and say what to include or leave out in the note under the topic. A search
            that found nothing more is not proof that nothing more exists.
          </p>
        </div>
      </Popover>
    </>
  );
}
