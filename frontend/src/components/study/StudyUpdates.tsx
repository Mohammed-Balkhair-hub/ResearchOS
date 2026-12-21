import { useRef, useState, type ReactNode } from 'react';
import { Check, ChevronDown, ListPlus, Radar, RefreshCw, RotateCcw, TriangleAlert, X } from 'lucide-react';
import type { GapStatus, PriorWork, Study, StudyWatch, WatchItem, WatchRelation } from '../../api/client';
import { BRAND } from '../../theme/tokens';
import { fmtDateTime, relTime, truncate } from '../../lib/format';
import { useApp } from '../../lib/store';
import { EmptyState, MenuItem, Popover, Spinner, Switch } from '../../lib/ui';
import { JobCard } from '../ideas/shared';

export type ItemAction = 'add' | 'dismiss' | 'restore' | 'accept';

const STATUS: Record<GapStatus, { label: string; color: string }> = {
  open: { label: 'Still open', color: BRAND.teal },
  narrowed: { label: 'Narrowed', color: BRAND.gold },
  addressed: { label: 'Addressed', color: BRAND.coral },
};

const TROUBLE: Record<string, string> = {
  openalex_budget: "OpenAlex's free daily allowance was used up",
  openalex_down: 'OpenAlex did not answer',
  arxiv_down: 'arXiv did not answer',
  model: 'the model could not read the new papers',
};

function troubleText(codes: string[]): string {
  return codes.map((c) => TROUBLE[c] ?? c).join(' and ');
}

/** The gap's standing as one label: what the reader decided, or what an unreviewed finding proposes. */
function standing(watch: StudyWatch): { label: string; color: string; proposal: boolean } {
  if (watch.suggested === 'addressed') return { label: 'Possibly addressed', color: BRAND.accent, proposal: true };
  if (watch.suggested === 'narrowed') return { label: 'Possibly narrowed', color: BRAND.accent, proposal: true };
  return { ...STATUS[watch.status], proposal: false };
}

function supportText(watch: StudyWatch): string {
  const ev = watch.evidence;
  if (!ev) return '';
  if (ev.support === 'corroborated') return `stated by ${1 + ev.also_in.length} papers`;
  if (ev.support === 'single') return 'stated by one paper';
  if (ev.support === 'inferred') return 'inferred, no paper states it';
  return '';
}

/**
 * One line under the gap: where it stands, what it rests on, when it was last checked for new work.
 * It stays one line so the plan, notes and chat keep the screen.
 */
export function GapStatusLine({ study, onOpen, onCheck }: { study: Study; onOpen: () => void; onCheck: () => void }) {
  const { job } = useApp();
  const watch = study.watch;
  const s = standing(watch);
  const checking = job?.kind === 'study_watch';
  const support = supportText(watch);
  const failed = watch.last_result && !watch.last_result.ok;
  return (
    <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 pb-1.5 pt-0.5 text-xs text-ink-2">
      <button
        type="button"
        className="badge bg-surface-alt text-ink hover:bg-line"
        onClick={onOpen}
        title={s.proposal ? 'A new paper may change this gap. Open Updates to review it.' : 'Open Updates'}
      >
        <span className="h-2 w-2 rounded-full" style={{ background: s.color }} aria-hidden="true" />
        {s.label}
        {s.proposal && <span className="font-medium text-ink-2">· review</span>}
      </button>
      {support && <span className="hidden sm:inline">{support}</span>}
      <span className="whitespace-nowrap">
        {support && <span className="hidden sm:inline">· </span>}
        {watch.last_checked ? `checked for new work ${relTime(watch.last_checked)}` : 'not checked for new work yet'}
        {failed && ' · last try failed'}
      </span>
      {watch.new_count > 0 && (
        <button type="button" className="badge bg-accent/20 text-ink hover:bg-accent/30" onClick={onOpen}>
          {watch.new_count} new
        </button>
      )}
      <button
        type="button"
        className="ml-auto inline-flex items-center gap-1.5 whitespace-nowrap font-semibold text-link hover:underline disabled:cursor-not-allowed disabled:opacity-50 disabled:no-underline"
        disabled={job !== null}
        onClick={onCheck}
        title={job && !checking ? 'Another job is running. Check when it has finished.' : 'Search for papers published on this gap since the last check'}
      >
        {checking ? <Spinner size={12} /> : <RefreshCw size={12} aria-hidden="true" />}
        {checking ? 'Checking…' : 'Check now'}
      </button>
    </div>
  );
}

const GROUPS: { relation: WatchRelation; title: string; hint: string; color: string }[] = [
  { relation: 'solves', title: 'May close the gap', hint: 'Read these first. If one really does it, the gap is no longer open.', color: BRAND.coral },
  { relation: 'narrows', title: 'Narrow the gap', hint: 'Part of the gap is done. What is left is smaller than when you started.', color: BRAND.gold },
  { relation: 'relevant', title: 'Worth reading', hint: 'They do not close any part of the gap, but they bear on your work.', color: BRAND.teal },
];

const RELATION_LABEL: Record<WatchRelation, string> = { solves: 'May close the gap', narrows: 'Narrows the gap', relevant: 'Worth reading' };
const SOURCE_LABEL: Record<WatchItem['source'], string> = {
  watch: 'found by the gap check',
  update: 'found by Check for New Papers',
  scan: 'found by a re-check of the frontier scan',
};
const STATE_LABEL: Record<WatchItem['state'], string> = { new: 'New', added: 'On the reading plan', accepted: 'Changed the gap', dismissed: 'Dismissed' };

/**
 * What has happened to this study's gap: the findings to rule on, what the gap rests on, and the
 * check that looks for new work. Findings are proposals; only the reader changes the gap's status.
 */
export default function StudyUpdates({
  study,
  onCheck,
  onDaily,
  onReopen,
  onAct,
}: {
  study: Study;
  onCheck: () => void;
  onDaily: (enabled: boolean) => void;
  onReopen: () => void;
  onAct: (item: WatchItem, action: ItemAction, status?: 'narrowed' | 'addressed') => Promise<void>;
}) {
  const { job, cancelJob, settings, setSettingsOpen } = useApp();
  const watch = study.watch;
  const checking = job?.kind === 'study_watch';
  const fresh = watch.items.filter((it) => it.state === 'new');
  const reviewed = watch.items.filter((it) => it.state !== 'new');
  const last = watch.last_result;
  const budget = last?.trouble.includes('openalex_budget') ?? false;

  return (
    <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(19rem,26rem)] xl:items-start">
      <div className="min-w-0 space-y-4">
        {checking && <JobCard title="Checking for new work…" stage={job?.stage ?? ''} progress={job?.progress ?? 0} onCancel={() => void cancelJob()} />}

        {last && last.trouble.length > 0 && !checking && (
          <div className="flex flex-wrap items-start gap-x-3 gap-y-2 rounded-xl border p-3" style={{ borderColor: `${BRAND.accent}99`, background: `${BRAND.accent}14` }} role="status">
            <TriangleAlert size={18} className="mt-0.5 shrink-0" style={{ color: BRAND.accentHover }} aria-hidden="true" />
            <p className="min-w-[14rem] flex-1 text-[13px] leading-relaxed text-ink">
              <span className="font-semibold">{last.ok ? 'The last check was narrower than usual.' : 'The last check could not reach the paper indexes.'}</span>{' '}
              <span className="text-ink-2">
                {troubleText(last.trouble)} ({fmtDateTime(last.at)}).{' '}
                {last.ok ? 'It still read what the other index returned.' : 'Nothing was changed. It will be tried again.'}
                {budget && ' A free OpenAlex API key in Settings has its own daily allowance.'}
              </span>
            </p>
            {budget && (
              <button type="button" className="btn btn-outline shrink-0" onClick={() => setSettingsOpen(true)}>
                Open Settings
              </button>
            )}
          </div>
        )}

        {fresh.length === 0 && !checking && (
          <div className="card">
            <EmptyState
              icon={<Radar size={24} aria-hidden="true" />}
              title={watch.last_checked ? 'Nothing new for this gap' : 'Not checked for new work yet'}
              action={
                <button type="button" className="btn btn-accent" disabled={job !== null} onClick={onCheck}>
                  <RefreshCw size={16} aria-hidden="true" />
                  Check now
                </button>
              }
            >
              {watch.last_checked && last ? (
                <>
                  The last check ({relTime(watch.last_checked)}) read {last.screened} paper{last.screened === 1 ? '' : 's'} published since{' '}
                  {last.since} and {last.screened === 0 ? 'found none on this gap' : 'none of them changes it'}.
                </>
              ) : (
                <>
                  A check searches this gap's own queries for papers published since you started the study, and reads each one against
                  the gap: does it close it, narrow it, or is it something you need to read. About a minute.
                </>
              )}
              {job && !checking ? ' Another job is running; check when it has finished.' : ''}
              {settings && !settings.meta.llm_ready ? ' Without an API key, papers are only matched by vocabulary.' : ''}
            </EmptyState>
          </div>
        )}

        {GROUPS.map((group) => {
          const items = fresh.filter((it) => it.relation === group.relation);
          if (items.length === 0) return null;
          return (
            <section key={group.relation} aria-label={group.title}>
              <div className="mb-2 flex flex-wrap items-baseline gap-x-2">
                <h3 className="flex items-center gap-2 text-sm font-semibold text-ink">
                  <span className="h-2 w-2 rounded-full" style={{ background: group.color }} aria-hidden="true" />
                  {group.title}
                  <span className="font-normal text-ink-3">{items.length}</span>
                </h3>
                <p className="text-xs text-ink-2">{group.hint}</p>
              </div>
              <ul className="space-y-2.5">
                {items.map((item) => (
                  <li key={item.id}>
                    <FindingCard item={item} onAct={onAct} />
                  </li>
                ))}
              </ul>
            </section>
          );
        })}

        {reviewed.length > 0 && <Reviewed items={reviewed} onAct={onAct} />}
      </div>

      <aside className="space-y-4" aria-label="About this gap">
        <GapCard study={study} onReopen={onReopen} />
        <div className="card p-4">
          <div className="flex items-center justify-between gap-3">
            <div className="min-w-0">
              <div className="text-sm font-semibold text-ink">Check daily</div>
              <p className="text-xs leading-relaxed text-ink-2">
                Once a day while the app is open. A few searches and one model call, about a minute.
              </p>
            </div>
            <Switch checked={watch.enabled} onChange={onDaily} label="Check this gap daily" />
          </div>
          <div className="mt-2 flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3 text-xs text-ink-2">
            <span>
              {watch.last_checked ? `Last checked ${relTime(watch.last_checked)}` : 'Never checked'}
              {last && last.ok && ` · ${last.screened} new paper${last.screened === 1 ? '' : 's'} read`}
              {last?.left ? `, ${last.left} more at the next check` : ''}
            </span>
            <button type="button" className="btn btn-outline" disabled={job !== null} onClick={onCheck}>
              {checking ? <Spinner size={14} /> : <RefreshCw size={14} aria-hidden="true" />}
              {checking ? 'Checking…' : 'Check now'}
            </button>
          </div>
        </div>
      </aside>
    </div>
  );
}

function PaperRef({ paper, max = 80 }: { paper: PriorWork; max?: number }) {
  const { openPaper } = useApp();
  const label = `${truncate(paper.title, max)}${paper.year ? ` (${paper.year})` : ''}`;
  if (paper.paper_id) {
    return (
      <button type="button" className="text-left text-link hover:underline" onClick={() => openPaper(paper.paper_id)}>
        {label}
      </button>
    );
  }
  if (paper.url) {
    return (
      <a href={paper.url} target="_blank" rel="noopener noreferrer" className="text-link hover:underline">
        {label}
      </a>
    );
  }
  return <span>{label}</span>;
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="section-title">{label}</dt>
      <dd className="min-w-0 text-[13px] leading-relaxed text-ink">{children}</dd>
    </div>
  );
}

/** Where the gap stands and what it rests on. */
function GapCard({ study, onReopen }: { study: Study; onReopen: () => void }) {
  const watch = study.watch;
  const ev = watch.evidence;
  const reason = watch.status_reason;
  const s = STATUS[watch.status];
  return (
    <div className="card p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="flex items-center gap-2 text-sm font-semibold text-ink">
          <span className="h-2.5 w-2.5 rounded-full" style={{ background: s.color }} aria-hidden="true" />
          {s.label}
        </h3>
        {watch.status !== 'open' && (
          <button type="button" className="btn btn-ghost" onClick={onReopen} title="You decided this; you can take it back">
            <RotateCcw size={14} aria-hidden="true" />
            Put back to open
          </button>
        )}
      </div>
      {watch.suggested && (
        <p className="mt-2 rounded-lg px-2.5 py-2 text-[13px] leading-relaxed text-ink" style={{ background: `${BRAND.accent}1f` }}>
          A new paper may mean this gap is {watch.suggested === 'addressed' ? 'already addressed' : 'narrower than it was'}. Nothing changes
          until you decide.
        </p>
      )}
      <dl className="mt-3 space-y-3">
        {watch.status !== 'open' && reason && (
          <Row label={`You marked it ${watch.status} · ${relTime(reason.at)}`}>
            {reason.paper && <PaperRef paper={reason.paper} />}
            {reason.note && <span className="block text-ink-2">{reason.note}</span>}
          </Row>
        )}
        {!ev && (
          <p className="text-[13px] leading-relaxed text-ink-2">
            {study.subproblem
              ? 'This study covers a whole sub-problem, so there is no single statement to track. New work is read against all of its open points.'
              : 'This study was started from a topic you typed, so no scan has checked it. New work is read against your wording of the gap.'}
          </p>
        )}
        {ev && (
          <>
            <Row label={ev.support === 'inferred' ? 'Where it comes from' : ev.support === 'corroborated' ? `Stated by ${1 + ev.also_in.length} papers` : 'Stated by one paper'}>
              {ev.support === 'inferred' || !ev.paper ? (
                <span className="text-ink-2">No paper states this. It is what the scan did not find in the papers it read.</span>
              ) : (
                <>
                  <PaperRef paper={ev.paper} />
                  {ev.quote && <q className="mt-1 block border-l-[3px] border-line pl-2.5 text-ink-2">{ev.quote}</q>}
                  {ev.also_in.map((ref) => (
                    <span key={ref.title} className="mt-1.5 block">
                      <PaperRef paper={ref} />
                      {ref.quote && <q className="mt-1 block border-l-[3px] border-line pl-2.5 text-ink-2">{ref.quote}</q>}
                    </span>
                  ))}
                </>
              )}
            </Row>
            {ev.near_solved && (
              <Row label="Nearest thing already solved">
                {ev.near_solved.point}
                {ev.near_solved.paper && (
                  <span className="block">
                    <PaperRef paper={ev.near_solved.paper} />
                  </span>
                )}
                <span className="block text-ink-2">
                  {ev.near_solved.differs ? `Still missing: ${ev.near_solved.differs}` : 'The scan did not say what separates the two.'}
                </span>
              </Row>
            )}
            {ev.narrowed_to && <Row label="A re-check of the scan narrowed it to">{ev.narrowed_to}</Row>}
            <Row label="When the scan checked it">
              {!ev.check || ev.check.status === 'unchecked' || ev.check.status === null ? (
                <span className="text-ink-2">Not checked against the literature.</span>
              ) : (
                <>
                  {ev.check.status === 'narrowed' ? 'Narrowed' : 'Still open'} after a search that read {ev.check.screened} papers.
                  {ev.check.thin && <span className="block text-ink-2">A weak check: few papers could be read. Re-check gaps in the Frontier section.</span>}
                </>
              )}
            </Row>
          </>
        )}
      </dl>
    </div>
  );
}

function FindingCard({ item, onAct }: { item: WatchItem; onAct: (item: WatchItem, action: ItemAction, status?: 'narrowed' | 'addressed') => Promise<void> }) {
  const { openPaper } = useApp();
  const [busy, setBusy] = useState(false);
  const [menu, setMenu] = useState(false);
  const anchor = useRef<HTMLButtonElement>(null);
  const run = (action: ItemAction, status?: 'narrowed' | 'addressed') => {
    setMenu(false);
    setBusy(true);
    void onAct(item, action, status).finally(() => setBusy(false));
  };
  const meta = [item.authors_short, item.pub_date || item.year, item.venue, SOURCE_LABEL[item.source]].filter(Boolean).join(' · ');
  const claimed = item.relation === 'solves' ? 'addressed' : item.relation === 'narrows' ? 'narrowed' : null;
  return (
    <article className="card relative p-3.5">
      <button
        type="button"
        className="icon-btn icon-btn-sm absolute right-1.5 top-1.5"
        disabled={busy}
        onClick={() => run('dismiss')}
        aria-label={`Dismiss “${truncate(item.title, 60)}”`}
        title="Dismiss: not relevant to this gap"
      >
        <X size={15} aria-hidden="true" />
      </button>
      <h4 className="pr-8 text-[14px] font-semibold leading-snug text-ink">
        {item.in_map && item.paper_id ? (
          <button type="button" className="text-left hover:text-link hover:underline" onClick={() => openPaper(item.paper_id)}>
            {item.title}
          </button>
        ) : item.url ? (
          <a href={item.url} target="_blank" rel="noopener noreferrer" className="hover:text-link hover:underline">
            {item.title}
          </a>
        ) : (
          item.title
        )}
      </h4>
      <p className="mt-0.5 text-xs text-ink-3">{meta}</p>
      {item.note && <p className="mt-2 text-[13px] leading-relaxed text-ink">{item.note}</p>}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        {claimed && (
          <button type="button" className="btn btn-accent" disabled={busy || !item.paper_id} onClick={() => run('accept', claimed)}>
            <Check size={15} aria-hidden="true" />
            {claimed === 'addressed' ? 'Yes, it closes the gap' : 'Yes, it narrows the gap'}
          </button>
        )}
        <button
          type="button"
          className={claimed ? 'btn btn-outline' : 'btn btn-accent'}
          disabled={busy || !item.paper_id}
          onClick={() => run('add')}
          title={item.paper_id ? 'Put it on the reading plan under Recent advances' : 'The library does not hold this paper. Add it by DOI or arXiv ID in the reading plan.'}
        >
          <ListPlus size={15} aria-hidden="true" />
          {claimed ? 'Only add to reading plan' : 'Add to reading plan'}
        </button>
        <button ref={anchor} type="button" className="btn btn-ghost" disabled={busy || !item.paper_id} onClick={() => setMenu((v) => !v)} aria-haspopup="menu" aria-expanded={menu}>
          {claimed ? 'Other' : 'It changes the gap'}
          <ChevronDown size={14} aria-hidden="true" />
        </button>
        <Popover open={menu} onClose={() => setMenu(false)} anchor={anchor} label="What this paper means for the gap" width={250}>
          {claimed !== 'narrowed' && <MenuItem onClick={() => run('accept', 'narrowed')}>It narrows the gap</MenuItem>}
          {claimed !== 'addressed' && <MenuItem onClick={() => run('accept', 'addressed')}>It closes the gap</MenuItem>}
        </Popover>
      </div>
    </article>
  );
}

function Reviewed({ items, onAct }: { items: WatchItem[]; onAct: (item: WatchItem, action: ItemAction) => Promise<void> }) {
  const [open, setOpen] = useState(false);
  return (
    <section>
      <button type="button" className="tap-row flex items-center gap-1.5 text-xs font-semibold text-ink-2 hover:text-ink" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        <ChevronDown size={14} className={open ? '' : '-rotate-90'} aria-hidden="true" />
        Reviewed ({items.length})
      </button>
      {open && (
        <ul className="mt-2 divide-y divide-line rounded-xl border border-line bg-surface">
          {items.map((item) => (
            <li key={item.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3.5 py-2.5">
              <div className="min-w-[12rem] flex-1">
                <div className="text-[13px] font-medium leading-snug text-ink">
                  {item.title}
                  {item.year ? ` (${item.year})` : ''}
                </div>
                <div className="text-xs text-ink-3">
                  {RELATION_LABEL[item.relation]} · {STATE_LABEL[item.state]}
                  {item.note ? ` · ${truncate(item.note, 140)}` : ''}
                </div>
              </div>
              {item.state === 'dismissed' && (
                <button type="button" className="btn btn-ghost" onClick={() => void onAct(item, 'restore')}>
                  <RotateCcw size={14} aria-hidden="true" />
                  Put back
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
