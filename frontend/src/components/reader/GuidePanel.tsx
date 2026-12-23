import { CheckCircle2, CircleHelp, RefreshCw, Sparkles, Trash2 } from 'lucide-react';
import type { Annotation, ReaderView, ReadingRecord } from '../../api/client';
import { truncate } from '../../lib/format';
import { InlineError, Spinner } from '../../lib/ui';

/** The three passes: what each is for, the passages marked for it, and what to be able to answer. */
export default function GuidePanel({
  view,
  marks,
  reading,
  llmReady,
  pass,
  onPass,
  onStart,
  onRemove,
  onJump,
  onFinish,
  onQuiz,
}: {
  view: ReaderView;
  marks: Annotation[];
  reading: ReadingRecord;
  llmReady: boolean;
  pass: number;
  onPass: (step: number) => void;
  onStart: () => void;
  onRemove: () => void;
  onJump: (mark: Annotation) => void;
  onFinish: (step: number) => void;
  onQuiz: (step: number, questions: string[]) => void;
}) {
  const { guide, guide_state: state, passes } = view;
  const current = passes.find((p) => p.step === pass) ?? passes[0];

  if (!guide) {
    const blocked = !view.has_pdf
      ? 'This paper has no PDF yet.'
      : !view.has_text
        ? 'This PDF is a scan with no text in it, so passages cannot be found and marked. You can still draw on it and ask the tutor.'
        : !llmReady
          ? 'Marking a paper needs a model. Add an API key in Settings.'
          : null;
    return (
      <div className="scroll-y h-full space-y-4 p-4">
        <div>
          <h3 className="text-[15px] font-semibold text-ink">Read it in three passes</h3>
          <p className="mt-1 text-[13px] leading-relaxed text-ink-2">
            Reading a paper once from start to end is slow and little of it stays. Three passes, each with its own aim, work better. The guide marks
            the passages for each pass in that pass's colour, so you always know what to look at.
          </p>
        </div>
        <ol className="space-y-2">
          {passes.map((p) => (
            <li key={p.step} className="card flex gap-3 p-3">
              <span className="mt-0.5 h-5 w-5 shrink-0 rounded" style={{ background: p.color }} aria-hidden="true" />
              <div className="min-w-0">
                <div className="text-[13px] font-semibold text-ink">
                  Pass {p.step}: {p.name} <span className="font-normal text-ink-2">· {p.minutes}</span>
                </div>
                <p className="mt-0.5 text-[13px] leading-relaxed text-ink-2">{p.goal}</p>
              </div>
            </li>
          ))}
        </ol>
        {state.error && <InlineError message={state.error} />}
        {state.running ? (
          <div className="card flex items-center gap-2.5 p-3 text-[13px] text-ink">
            <Spinner size={16} className="text-accent" />
            <span>Reading the paper and choosing the passages. About a minute. You can start reading meanwhile.</span>
          </div>
        ) : (
          <>
            <button type="button" className="btn btn-accent w-full" onClick={onStart} disabled={blocked !== null}>
              <Sparkles size={16} aria-hidden="true" />
              Mark this paper for me
            </button>
            <p className="text-xs leading-relaxed text-ink-3">
              {blocked ??
                `One request to your Workhorse model. Every mark is a passage found word for word in the PDF.${view.study ? ' The marks lean towards what you are studying.' : ''}`}
            </p>
          </>
        )}
      </div>
    );
  }

  const list = marks.filter((m) => m.source === 'guide' && m.step === pass);
  const checks = guide.checks[String(pass)] ?? [];
  return (
    <div className="scroll-y h-full space-y-4 p-4">
      <div className="grid grid-cols-3 gap-1.5" role="tablist" aria-label="Reading pass">
        {passes.map((p) => {
          const on = p.step === pass;
          return (
            <button
              key={p.step}
              type="button"
              role="tab"
              aria-selected={on}
              className={`rounded-lg border px-2 py-2 text-left transition-colors ${on ? 'border-ink bg-surface' : 'border-line bg-surface-alt hover:bg-surface'}`}
              onClick={() => onPass(p.step)}
            >
              <span className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-ink-2">
                <span className="h-2.5 w-2.5 rounded-sm" style={{ background: p.color }} aria-hidden="true" />
                Pass {p.step}
                {reading.step >= p.step && <CheckCircle2 size={13} className="ml-auto text-green" aria-label="Finished" />}
              </span>
              <span className="mt-0.5 block text-[13px] font-semibold text-ink">{p.name}</span>
              <span className="block text-xs text-ink-2">{guide.counts[String(p.step)] ?? 0} marks</span>
            </button>
          );
        })}
      </div>

      <section>
        <p className="text-[13px] leading-relaxed text-ink">{current.goal}</p>
        <p className="mt-1 text-xs text-ink-3">Give it {current.minutes}.</p>
      </section>

      {pass === 1 && (
        <section className="card space-y-2 p-3 text-[13px] leading-relaxed">
          <h4 className="text-[11px] font-semibold uppercase tracking-wide text-ink-2">At a glance</h4>
          <Fact label="What it is" text={guide.five.category} />
          <Fact label="Where it sits" text={guide.five.context} />
          {guide.five.contributions.length > 0 && (
            <div>
              <span className="font-semibold text-ink">What it contributes</span>
              <ul className="mt-0.5 list-disc space-y-0.5 pl-5 text-ink">
                {guide.five.contributions.map((c, i) => (
                  <li key={i}>{c}</li>
                ))}
              </ul>
            </div>
          )}
          <Fact label="Does it look sound" text={guide.five.correctness} />
          <Fact label="How it reads" text={guide.five.clarity} />
        </section>
      )}

      <section>
        <h4 className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-ink-2">Marked for this pass</h4>
        {list.length === 0 ? (
          <p className="text-[13px] text-ink-2">Nothing is marked for this pass.</p>
        ) : (
          <ol className="space-y-1.5">
            {list.map((m) => (
              <li key={m.id}>
                <button type="button" className="tap-row flex w-full gap-2.5 rounded-lg border border-line bg-surface p-2.5 text-left hover:bg-surface-alt" onClick={() => onJump(m)}>
                  <span className="w-1 shrink-0 self-stretch rounded" style={{ background: m.color }} aria-hidden="true" />
                  <span className="min-w-0 flex-1">
                    <span className="flex items-baseline gap-2 text-xs">
                      <span className="font-semibold text-ink">{view.kind_labels[m.label] ?? m.label}</span>
                      <span className="ml-auto shrink-0 text-ink-3">p. {m.page}</span>
                    </span>
                    {m.note && <span className="mt-0.5 block text-[13px] leading-snug text-ink">{m.note}</span>}
                    <span className="mt-0.5 block text-xs italic leading-snug text-ink-2">“{truncate(m.quote, 130)}”</span>
                  </span>
                </button>
              </li>
            ))}
          </ol>
        )}
      </section>

      {checks.length > 0 && (
        <section className="card p-3">
          <h4 className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-ink-2">
            <CircleHelp size={13} aria-hidden="true" />
            Before you move on, can you answer
          </h4>
          <ul className="mt-1.5 list-disc space-y-1 pl-5 text-[13px] leading-relaxed text-ink">
            {checks.map((q, i) => (
              <li key={i}>{q}</li>
            ))}
          </ul>
          <button type="button" className="btn btn-outline mt-2.5 w-full" onClick={() => onQuiz(pass, checks)} disabled={!llmReady}>
            Check me with the tutor
          </button>
        </section>
      )}

      <button type="button" className={`btn w-full ${reading.step >= pass ? 'btn-outline' : 'btn-primary'}`} onClick={() => onFinish(pass)}>
        <CheckCircle2 size={16} aria-hidden="true" />
        {reading.step >= pass ? `Pass ${pass} finished` : pass === 3 ? 'Finish pass 3 and mark as read' : `Finish pass ${pass}`}
      </button>

      {state.error && <InlineError message={state.error} />}
      <footer className="space-y-2 border-t border-line pt-3 text-xs leading-relaxed text-ink-3">
        <p>
          Marked by {guide.model}. {guide.placed} of the {guide.asked} passages it chose were found word for word in the PDF and marked; the rest were
          dropped.{guide.truncated ? ' The paper is long, so only its first part was read.' : ''}
          {guide.focus ? ` Chosen with “${truncate(guide.focus.title, 60)}” in mind.` : ''}
        </p>
        <div className="flex flex-wrap gap-1.5">
          <button type="button" className="btn btn-ghost" onClick={onStart} disabled={state.running || !llmReady}>
            {state.running ? <Spinner size={14} /> : <RefreshCw size={14} aria-hidden="true" />}
            {state.running ? 'Marking…' : 'Mark again'}
          </button>
          <button
            type="button"
            className="btn btn-ghost"
            disabled={state.running}
            onClick={() => {
              if (window.confirm('Remove the guide and its marks from this paper? Your own highlights, notes and pen strokes stay.')) onRemove();
            }}
          >
            <Trash2 size={14} aria-hidden="true" />
            Remove the guide
          </button>
        </div>
      </footer>
    </div>
  );
}

function Fact({ label, text }: { label: string; text: string }) {
  if (!text) return null;
  return (
    <p className="text-ink">
      <span className="font-semibold">{label}: </span>
      {text}
    </p>
  );
}
