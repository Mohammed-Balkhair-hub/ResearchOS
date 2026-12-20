import { ExternalLink, X } from 'lucide-react';
import type { MaturityStage, PriorWork } from '../../api/client';
import { BRAND } from '../../theme/tokens';
import { useApp } from '../../lib/store';
import { ProgressBar, Spinner } from '../../lib/ui';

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
