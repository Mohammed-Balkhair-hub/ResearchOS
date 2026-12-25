import { useState, type FormEvent } from 'react';
import { ArrowRight, Compass, X } from 'lucide-react';
import { api } from '../api/client';
import { errorMessage } from '../lib/format';
import { useApp } from '../lib/store';
import { InlineError, Spinner } from '../lib/ui';

const EXAMPLES = [
  'Sparse autoencoders for mechanistic interpretability of large language models',
  'Test-time adaptation of vision models under distribution shift',
  'Evaluating faithfulness of retrieval-augmented generation',
];

const SEED_OPTIONS = [
  { value: 15, nodes: 90, label: 'Focused', hint: 'up to 90 papers' },
  { value: 25, nodes: 160, label: 'Balanced', hint: 'up to 160 papers' },
  { value: 40, nodes: 300, label: 'Broad', hint: 'up to 300 papers' },
];

/** First-run and "New workspace" composer: one research direction in, a literature map out. */
export default function NewWorkspace({ onCancel, onCreated }: { onCancel?: () => void; onCreated: () => void }) {
  const { reloadWorkspaces, selectWorkspace, setTab, reportError } = useApp();
  const [query, setQuery] = useState('');
  const [notes, setNotes] = useState('');
  const [yearFrom, setYearFrom] = useState('');
  const [seeds, setSeeds] = useState(25);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const thisYear = new Date().getFullYear();
  const yearValid = yearFrom === '' || (/^\d{4}$/.test(yearFrom) && Number(yearFrom) >= 1950 && Number(yearFrom) <= thisYear);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const direction = query.trim();
    if (direction.length < 8) {
      setError('Describe the direction in a few words, as you would to a colleague.');
      return;
    }
    if (!yearValid) {
      setError(`Enter a year between 1950 and ${thisYear}, or leave it empty.`);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const ws = await api.createWorkspace({
        query: direction,
        description: notes.trim(),
        config: { max_seeds: seeds, max_nodes: SEED_OPTIONS.find((o) => o.value === seeds)?.nodes ?? 160, year_from: yearFrom ? Number(yearFrom) : null },
      });
      try {
        await api.startJob(ws.id, 'build');
      } catch (err) {
        // The workspace exists; the build can be started from its toolbar.
        reportError(err, 'The map could not be started');
      }
      await reloadWorkspaces();
      selectWorkspace(ws.id);
      setTab('graph');
      onCreated();
    } catch (err) {
      if ((err as { status?: number }).status === 401) reportError(err);
      else setError(errorMessage(err, 'The workspace could not be created.'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="scroll-y h-full">
      <div className="mx-auto flex min-h-full w-full max-w-2xl flex-col justify-center px-5 py-10">
        <div className="flex items-start justify-between gap-3">
          <div className="flex h-12 w-12 items-center justify-center rounded-xl bg-brand text-white dark:bg-brand-hover">
            <Compass size={24} aria-hidden="true" />
          </div>
          {onCancel && (
            <button type="button" className="icon-btn" onClick={onCancel} aria-label="Cancel new workspace">
              <X size={18} aria-hidden="true" />
            </button>
          )}
        </div>
        <h1 className="mt-5 text-2xl font-semibold leading-tight text-ink">What research direction are you exploring?</h1>
        <p className="mt-2 text-[15px] leading-relaxed text-ink-2">
          ResearchOS finds the key papers, maps how they cite each other, reads them into a comparison matrix and keeps the map current
          as new work appears.
        </p>

        <form onSubmit={submit} className="mt-6 space-y-5">
          <div>
            <label htmlFor="nw-query" className="sr-only">
              Research direction
            </label>
            <textarea
              id="nw-query"
              className="field min-h-[104px] resize-y !text-[15px]"
              placeholder="For example: sparse autoencoders for mechanistic interpretability of large language models"
              value={query}
              maxLength={600}
              onChange={(e) => setQuery(e.target.value)}
              data-autofocus
            />
            <div className="mt-2 flex flex-wrap gap-1.5">
              {EXAMPLES.map((ex) => (
                <button key={ex} type="button" className="chip !whitespace-normal py-1 text-left" onClick={() => setQuery(ex)}>
                  {ex}
                </button>
              ))}
            </div>
          </div>

          <div>
            <label htmlFor="nw-notes" className="field-label">
              What to include or leave out <span className="font-normal text-ink-3">(optional)</span>
            </label>
            <textarea
              id="nw-notes"
              className="field min-h-[64px] resize-y"
              placeholder="For example: transformers as in neural networks, not power electronics. Leave out surveys."
              value={notes}
              maxLength={600}
              onChange={(e) => setNotes(e.target.value)}
            />
            <p className="mt-1.5 text-[12px] leading-relaxed text-ink-3">
              The topic is read into its parts before anything is searched, and a paper must be about every part. Say here what a word
              means in your field if it could be read two ways. The reading is shown under Scope once the map is built.
            </p>
          </div>

          <div className="grid gap-4 sm:grid-cols-[1fr_11rem]">
            <fieldset>
              <legend className="field-label">Breadth of the search</legend>
              <div className="grid grid-cols-3 gap-1 rounded-lg bg-surface-alt p-1">
                {SEED_OPTIONS.map((o) => (
                  <button
                    key={o.value}
                    type="button"
                    aria-pressed={seeds === o.value}
                    title={o.hint}
                    onClick={() => setSeeds(o.value)}
                    className={`btn flex-col !gap-0 py-1.5 ${seeds === o.value ? 'bg-surface text-ink shadow-card' : 'text-ink-2'}`}
                  >
                    <span>{o.label}</span>
                    <span className="text-[11px] font-medium text-ink-3">{o.hint}</span>
                  </button>
                ))}
              </div>
            </fieldset>
            <div>
              <label htmlFor="nw-year" className="field-label">
                Published since <span className="font-normal text-ink-3">(optional)</span>
              </label>
              <input
                id="nw-year"
                className="field"
                inputMode="numeric"
                pattern="[0-9]*"
                maxLength={4}
                placeholder="Any year"
                value={yearFrom}
                aria-invalid={!yearValid}
                onChange={(e) => setYearFrom(e.target.value.replace(/\D/g, ''))}
              />
            </div>
          </div>

          {error && <InlineError message={error} />}

          <button type="submit" className="btn btn-accent w-full !min-h-[48px] !text-[15px] sm:w-auto sm:px-6" disabled={busy}>
            {busy ? <Spinner size={16} /> : null}
            {busy ? 'Creating workspace…' : 'Map the literature'}
            {!busy && <ArrowRight size={17} aria-hidden="true" />}
          </button>
        </form>
      </div>
    </div>
  );
}
