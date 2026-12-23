import { useRef, useState, type ReactNode } from 'react';
import { Cpu, ExternalLink, Sigma, X } from 'lucide-react';
import type { IdeaResources, MaturityStage, PriorWork } from '../../api/client';
import { BRAND } from '../../theme/tokens';
import { useApp } from '../../lib/store';
import { Popover, ProgressBar, Spinner } from '../../lib/ui';

/**
 * The button that asks for ideas. It opens one question first: what can you run? The answer decides
 * what kind of first evidence an idea may need, which changes the ideas more than anything else.
 */
export function AskIdeas({
  className = 'btn btn-outline',
  disabled = false,
  title,
  children,
  onAsk,
}: {
  className?: string;
  disabled?: boolean;
  title?: string;
  children: ReactNode;
  onAsk: (resources: IdeaResources) => void;
}) {
  const [open, setOpen] = useState(false);
  const btn = useRef<HTMLButtonElement>(null);
  const choose = (resources: IdeaResources) => {
    setOpen(false);
    onAsk(resources);
  };
  return (
    <>
      <button ref={btn} type="button" className={className} disabled={disabled} title={title} onClick={() => setOpen((v) => !v)} aria-expanded={open} aria-haspopup="dialog">
        {children}
      </button>
      <Popover open={open} onClose={() => setOpen(false)} anchor={btn} align="end" width={340} label="Propose ideas">
        <div className="space-y-3 p-3.5">
          <div>
            <h3 className="text-sm font-semibold text-ink">Propose ideas</h3>
            <p className="mt-1 text-[13px] leading-relaxed text-ink-2">
              The gap is first read for its cause and for the same problem in other fields. Five routes then propose, and every idea is searched for and
              read by a tough reviewer before you see it. This takes several minutes and about ten calls to your Ideas model.
            </p>
          </div>
          <div className="space-y-1.5">
            <p className="section-title">What can you run?</p>
            <button type="button" className="tap-row flex w-full items-start gap-2.5 rounded-lg border border-line p-2.5 text-left hover:bg-surface-alt" onClick={() => choose('full')}>
              <Cpu size={16} className="mt-0.5 shrink-0 text-ink-2" aria-hidden="true" />
              <span>
                <span className="block text-[13px] font-semibold text-ink">Experiments on GPUs</span>
                <span className="block text-xs leading-relaxed text-ink-2">Ideas whose first test needs ordinary compute.</span>
              </span>
            </button>
            <button type="button" className="tap-row flex w-full items-start gap-2.5 rounded-lg border border-line p-2.5 text-left hover:bg-surface-alt" onClick={() => choose('light')}>
              <Sigma size={16} className="mt-0.5 shrink-0 text-ink-2" aria-hidden="true" />
              <span>
                <span className="block text-[13px] font-semibold text-ink">No GPU right now</span>
                <span className="block text-xs leading-relaxed text-ink-2">
                  Only ideas whose first evidence is a derivation, a closed form, or a check that runs on a laptop in minutes.
                </span>
              </span>
            </button>
          </div>
        </div>
      </Popover>
    </>
  );
}

export const STAGE: Record<MaturityStage, { label: string; color: string; hint: string }> = {
  emerging: { label: 'Emerging', color: BRAND.teal, hint: 'Little literature yet; the questions are still being framed' },
  growing: { label: 'Growing', color: BRAND.green, hint: 'Output is accelerating and the main problems are not settled' },
  maturing: { label: 'Maturing', color: BRAND.gold, hint: 'Substantial literature; remaining gaps are narrower' },
  saturated: { label: 'Saturated', color: '#8FA3B0', hint: 'Large, slowing literature with surveys; new work is mostly incremental' },
};

export function StageBadge({ stage }: { stage: MaturityStage }) {
  const s = STAGE[stage] ?? STAGE.maturing;
  return (
    <span
      className="badge shrink-0"
      style={{ background: `${s.color}26`, color: 'rgb(var(--c-ink))', boxShadow: `inset 0 0 0 1px ${s.color}80` }}
      title={s.hint}
    >
      <span className="h-2 w-2 rounded-full" style={{ background: s.color }} aria-hidden="true" />
      {s.label}
    </span>
  );
}

export function JobCard({ title, stage, progress, onCancel }: { title: string; stage: string; progress: number; onCancel: () => void }) {
  return (
    <div className="card p-4" role="status">
      <div className="flex items-center gap-3">
        <Spinner size={18} className="text-accent" />
        <div className="min-w-0 flex-1">
          <div className="text-sm font-semibold text-ink">{title}</div>
          <div className="truncate text-[13px] text-ink-2">{stage || 'Starting'}</div>
        </div>
        <button type="button" className="btn btn-ghost" onClick={onCancel}>
          <X size={15} aria-hidden="true" />
          Cancel
        </button>
      </div>
      <ProgressBar value={progress} indeterminate={progress <= 0} className="mt-3" />
    </div>
  );
}

const SOURCE: Record<PriorWork['source'], string> = {
  arxiv: 'arXiv',
  openalex: 'OpenAlex',
  semantic_scholar: 'Semantic Scholar',
  workspace: 'In this workspace',
};

export function PriorWorkList({ items }: { items: PriorWork[] }) {
  const { openPaper } = useApp();
  return (
    <ul className="space-y-2">
      {items.map((p, i) => (
        <li key={`${p.url}-${i}`} className="rounded-lg border border-line p-2.5">
          {p.paper_id ? (
            <button type="button" className="text-left text-[13px] font-medium leading-snug text-link hover:underline" onClick={() => openPaper(p.paper_id)}>
              {p.title}
            </button>
          ) : p.url ? (
            <a href={p.url} target="_blank" rel="noopener noreferrer" className="text-[13px] font-medium leading-snug text-link hover:underline">
              {p.title}
              <ExternalLink size={12} className="ml-1 inline -translate-y-px" aria-hidden="true" />
            </a>
          ) : (
            <span className="text-[13px] font-medium leading-snug text-ink">{p.title}</span>
          )}
          <div className="mt-0.5 text-[11px] text-ink-3">{[SOURCE[p.source], p.year].filter(Boolean).join(' · ')}</div>
          {p.overlap && <p className="mt-1.5 text-xs leading-relaxed text-ink-2">{p.overlap}</p>}
        </li>
      ))}
    </ul>
  );
}
