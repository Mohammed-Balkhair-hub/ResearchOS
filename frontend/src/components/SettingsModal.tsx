import { useEffect, useMemo, useState, type ReactNode } from 'react';
import {
  Check,
  CircleAlert,
  Copy,
  ExternalLink,
  FolderOpen,
  KeyRound,
  PlugZap,
  RefreshCw,
  RotateCcw,
  Share,
  TabletSmartphone,
  Wand2,
} from 'lucide-react';
import { api, type Provider, type Settings, type SettingsResponse, type Tier } from '../api/client';
import { errorMessage } from '../lib/format';
import { useApp } from '../lib/store';
import { InlineError, LoadingState, Modal, Spinner, Switch } from '../lib/ui';

const PROVIDERS: Provider[] = ['gemini', 'openai', 'anthropic', 'openrouter'];

const TIERS: { id: Tier; label: string; hint: string }[] = [
  { id: 'lite', label: 'Lite', hint: 'Abstract triage and citation-stance checks. High volume, so pick something cheap and fast.' },
  { id: 'workhorse', label: 'Workhorse', hint: 'Reads each PDF into the comparison matrix, assesses each sub-problem and judges whether a proposed gap is already solved.' },
  { id: 'reasoning', label: 'Reasoning', hint: 'Frontier scan (sub-problems and gap claims), grounded chat and the adversarial critic. Quality matters most here.' },
];

interface TestResult {
  ok: boolean;
  text: string;
}

type KeyEdit = { kind: 'keep' } | { kind: 'set'; value: string } | { kind: 'clear' };

const KEEP: KeyEdit = { kind: 'keep' };

function randomPin(): string {
  const buf = new Uint32Array(1);
  window.crypto.getRandomValues(buf);
  return String(buf[0] % 1_000_000).padStart(6, '0');
}

export default function SettingsModal() {
  const { settingsOpen, setSettingsOpen, settings, setSettings, reloadSettings, recheck, toast } = useApp();
  const [draft, setDraft] = useState<Settings | null>(null);
  const [keyEdits, setKeyEdits] = useState<Record<Provider, KeyEdit>>({ gemini: KEEP, openai: KEEP, anthropic: KEEP, openrouter: KEEP });
  const [s2Edit, setS2Edit] = useState<KeyEdit>(KEEP);
  const [oaEdit, setOaEdit] = useState<KeyEdit>(KEEP);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [testing, setTesting] = useState<Tier | null>(null);
  const [tests, setTests] = useState<Partial<Record<Tier, TestResult>>>({});
  const [restarting, setRestarting] = useState(false);
  const [copied, setCopied] = useState<string | null>(null);

  // Start every session from the saved state.
  useEffect(() => {
    if (!settingsOpen) return;
    setError(null);
    setTests({});
    setKeyEdits({ gemini: KEEP, openai: KEEP, anthropic: KEEP, openrouter: KEEP });
    setS2Edit(KEEP);
    setOaEdit(KEEP);
    setDraft(settings ? structuredCloneSafe(settings.settings) : null);
    if (!settings) void reloadSettings();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settingsOpen]);

  useEffect(() => {
    if (settingsOpen && settings && !draft) setDraft(structuredCloneSafe(settings.settings));
  }, [settingsOpen, settings, draft]);

  const meta = settings?.meta ?? null;
  const saved = settings?.settings ?? null;

  const dirty = useMemo(() => {
    if (!draft || !saved) return false;
    if (JSON.stringify({ ...draft, api_keys: null }) !== JSON.stringify({ ...saved, api_keys: null })) return true;
    if (s2Edit.kind !== 'keep' || oaEdit.kind !== 'keep') return true;
    return PROVIDERS.some((p) => keyEdits[p].kind !== 'keep');
  }, [draft, saved, keyEdits, s2Edit, oaEdit]);

  const close = () => {
    if (dirty && !window.confirm('Discard unsaved settings?')) return;
    setSettingsOpen(false);
  };

  const patch = (partial: Partial<Settings>) => setDraft((d) => (d ? { ...d, ...partial } : d));

  const chooseProvider = (provider: Provider) => {
    if (!draft || !meta || !saved) return;
    // Model IDs are provider-specific: restore the saved ones when returning to the saved
    // provider, otherwise start from that provider's recommended preset.
    const models = provider === saved.provider ? saved.models : meta.presets[provider].models;
    setDraft({ ...draft, provider, models: { ...models } });
    setTests({});
  };

  const save = async (): Promise<SettingsResponse | null> => {
    if (!draft || !saved) return null;
    setSaving(true);
    setError(null);
    try {
      const api_keys = { ...saved.api_keys };
      for (const p of PROVIDERS) {
        const edit = keyEdits[p];
        if (edit.kind === 'set') api_keys[p] = edit.value.trim();
        if (edit.kind === 'clear') api_keys[p] = '';
      }
      const body: Partial<Settings> = {
        provider: draft.provider,
        models: draft.models,
        api_keys,
        pdf_parser: draft.pdf_parser,
        lan_enabled: draft.lan_enabled,
        lan_pin: draft.lan_pin,
        run_budget_usd: draft.run_budget_usd,
        max_pdf_papers: draft.max_pdf_papers,
      };
      if (s2Edit.kind === 'set') body.semantic_scholar_api_key = s2Edit.value.trim();
      if (s2Edit.kind === 'clear') body.semantic_scholar_api_key = '';
      if (oaEdit.kind === 'set') body.openalex_api_key = oaEdit.value.trim();
      if (oaEdit.kind === 'clear') body.openalex_api_key = '';

      const next = await api.saveSettings(body);
      setSettings(next);
      setDraft(structuredCloneSafe(next.settings));
      setKeyEdits({ gemini: KEEP, openai: KEEP, anthropic: KEEP, openrouter: KEEP });
      setS2Edit(KEEP);
      setOaEdit(KEEP);
      return next;
    } catch (err) {
      setError(errorMessage(err, 'Settings could not be saved.'));
      return null;
    } finally {
      setSaving(false);
    }
  };

  const saveAndClose = async () => {
    const next = await save();
    if (next) {
      toast('success', next.meta.restart_required ? 'Settings saved. Restart the server to apply the network change.' : 'Settings saved.');
      if (!next.meta.restart_required) setSettingsOpen(false);
    }
  };

  const test = async (tier: Tier) => {
    setTesting(tier);
    setTests((t) => ({ ...t, [tier]: undefined }));
    try {
      if (dirty) {
        const next = await save();
        if (!next) return;
      }
      const res = await api.testLLM(tier);
      setTests((t) => ({
        ...t,
        [tier]: { ok: res.ok, text: res.ok ? `${res.model} answered in ${Math.round(res.latency_ms)} ms` : res.message || 'The model did not respond.' },
      }));
    } catch (err) {
      setTests((t) => ({ ...t, [tier]: { ok: false, text: errorMessage(err) } }));
    } finally {
      setTesting(null);
    }
  };

  const restart = async () => {
    setRestarting(true);
    setError(null);
    try {
      await api.restart().catch(() => undefined); // the connection may drop before the reply arrives
      // Wait for the server to come back on its new binding.
      let back = false;
      for (let i = 0; i < 30 && !back; i += 1) {
        await new Promise((r) => window.setTimeout(r, 700));
        try {
          await api.health();
          back = true;
        } catch {
          /* still restarting */
        }
      }
      if (!back) {
        setError('The server did not come back. Quit and reopen ResearchOS to apply the change.');
        return;
      }
      await recheck();
      await reloadSettings();
      toast('success', 'Server restarted.');
    } finally {
      setRestarting(false);
    }
  };

  const copy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(text);
      window.setTimeout(() => setCopied((c) => (c === text ? null : c)), 1600);
    } catch {
      toast('warn', 'Copy is not available here. Select the text and copy it manually.');
    }
  };

  const preset = draft && meta ? meta.presets[draft.provider] : null;
  const suggestions = useMemo(() => {
    if (!preset) return [] as string[];
    return Array.from(new Set([preset.models.lite, preset.models.workhorse, preset.models.reasoning, ...preset.suggestions]));
  }, [preset]);
  const providerKeyState = (p: Provider): 'set' | 'missing' => {
    const edit = keyEdits[p];
    if (edit.kind === 'set') return edit.value.trim() ? 'set' : 'missing';
    if (edit.kind === 'clear') return 'missing';
    return saved?.api_keys[p] ? 'set' : 'missing';
  };

  return (
    <Modal
      open={settingsOpen}
      onClose={close}
      title="Settings"
      width={780}
      footer={
        <>
          {error && (
            <div className="mr-auto min-w-0 flex-1">
              <InlineError message={error} />
            </div>
          )}
          <button type="button" className="btn btn-ghost" onClick={close}>
            {dirty ? 'Cancel' : 'Close'}
          </button>
          <button type="button" className="btn btn-primary" disabled={!dirty || saving || !draft} onClick={() => void saveAndClose()}>
            {saving && <Spinner size={15} />}
            Save settings
          </button>
        </>
      }
    >
      {!draft || !meta || !saved || !preset ? (
        <LoadingState label="Loading settings…" />
      ) : (
        <div className="divide-y divide-line">
          {/* ── Provider ── */}
          <Section title="AI provider" description="One provider powers all three model tiers. Keys stay on this computer in your app data folder.">
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4" role="radiogroup" aria-label="AI provider">
              {PROVIDERS.map((p) => {
                const info = meta.presets[p];
                const on = draft.provider === p;
                const hasKey = providerKeyState(p) === 'set';
                return (
                  <button
                    key={p}
                    type="button"
                    role="radio"
                    aria-checked={on}
                    onClick={() => chooseProvider(p)}
                    className={`tap-row rounded-xl border p-3 text-left transition-colors ${
                      on ? 'border-accent bg-accent/10 shadow-[inset_0_0_0_1px_#F09021]' : 'border-line hover:bg-surface-alt'
                    }`}
                  >
                    <span className="block text-[13px] font-semibold text-ink">{info.label}</span>
                    <span className="mt-1 flex items-center gap-1 text-[11px] font-medium text-ink-2">
                      {!info.sdk_available ? (
                        <>
                          <CircleAlert size={12} className="text-coral" aria-hidden="true" />
                          SDK not installed
                        </>
                      ) : hasKey ? (
                        <>
                          <Check size={12} className="text-green" aria-hidden="true" />
                          Key saved
                        </>
                      ) : (
                        <>
                          <KeyRound size={12} aria-hidden="true" />
                          No key yet
                        </>
                      )}
                    </span>
                  </button>
                );
              })}
            </div>

            {!preset.sdk_available && (
              <p className="mt-3 rounded-lg border border-coral/50 bg-coral/10 p-3 text-[13px] leading-relaxed text-ink">
                The Python SDK for {preset.label} is not installed in the backend, so this provider cannot be used until it is. Run{' '}
                <code className="rounded bg-surface-alt px-1 font-mono text-xs">pip install -r backend/requirements.txt</code> and restart.
              </p>
            )}

            <div className="mt-4">
              <SecretField
                id={`key-${draft.provider}`}
                label={`${preset.label} API key`}
                saved={saved.api_keys[draft.provider]}
                edit={keyEdits[draft.provider]}
                onEdit={(e) => setKeyEdits((k) => ({ ...k, [draft.provider]: e }))}
                help={
                  <a href={preset.key_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-link underline decoration-link/40 underline-offset-2">
                    Create a key
                    <ExternalLink size={12} aria-hidden="true" />
                  </a>
                }
              />
            </div>
          </Section>

          {/* ── Models ── */}
          <Section
            title="Models"
            description="Work is routed to three tiers by difficulty. Use the recommended set or type any model ID your key can access."
            action={
              <button type="button" className="btn btn-outline" onClick={() => patch({ models: { ...preset.models } })}>
                <Wand2 size={15} aria-hidden="true" />
                Use recommended
              </button>
            }
          >
            <datalist id="model-suggestions">
              {suggestions.map((m) => (
                <option key={m} value={m} />
              ))}
            </datalist>
            <div className="space-y-3">
              {TIERS.map((t) => {
                const result = tests[t.id];
                return (
                  <div key={t.id}>
                    <label htmlFor={`model-${t.id}`} className="field-label">
                      {t.label} tier
                    </label>
                    <div className="flex items-center gap-2">
                      <input
                        id={`model-${t.id}`}
                        className="field font-mono"
                        list="model-suggestions"
                        value={draft.models[t.id]}
                        placeholder={preset.models[t.id]}
                        autoCapitalize="none"
                        autoCorrect="off"
                        spellCheck={false}
                        onChange={(e) => {
                          patch({ models: { ...draft.models, [t.id]: e.target.value } });
                          setTests((x) => ({ ...x, [t.id]: undefined }));
                        }}
                      />
                      <button
                        type="button"
                        className="btn btn-outline shrink-0"
                        disabled={testing !== null || saving || !draft.models[t.id].trim()}
                        onClick={() => void test(t.id)}
                        aria-label={`Test the ${t.label} model`}
                      >
                        {testing === t.id ? <Spinner size={15} /> : <PlugZap size={15} aria-hidden="true" />}
                        Test
                      </button>
                    </div>
                    <p className="mt-1 text-xs leading-relaxed text-ink-3">{t.hint}</p>
                    {result && (
                      <p className={`mt-1 flex items-start gap-1.5 text-xs font-medium ${result.ok ? 'text-ink' : 'text-coral'}`} role="status">
                        {result.ok ? <Check size={14} className="mt-px shrink-0 text-green" aria-hidden="true" /> : <CircleAlert size={14} className="mt-px shrink-0" aria-hidden="true" />}
                        <span className="break-words">{result.text}</span>
                      </p>
                    )}
                  </div>
                );
              })}
            </div>
            <div className="mt-4 grid gap-3 sm:grid-cols-2">
              <div>
                <label htmlFor="run-budget" className="field-label">
                  Budget per run (USD)
                </label>
                <input
                  id="run-budget"
                  type="number"
                  inputMode="decimal"
                  min={0}
                  step={0.5}
                  className="field"
                  value={Number.isFinite(draft.run_budget_usd) ? draft.run_budget_usd : 0}
                  onChange={(e) => patch({ run_budget_usd: Math.max(0, Number(e.target.value) || 0) })}
                />
                <p className="mt-1 text-xs leading-relaxed text-ink-3">A job stops once it has spent this much. 0 turns the guard off.</p>
              </div>
              <div>
                <label htmlFor="max-pdfs" className="field-label">
                  Full texts per run
                </label>
                <input
                  id="max-pdfs"
                  type="number"
                  inputMode="numeric"
                  min={0}
                  max={500}
                  step={1}
                  className="field"
                  value={draft.max_pdf_papers}
                  onChange={(e) => patch({ max_pdf_papers: Math.max(0, Math.round(Number(e.target.value) || 0)) })}
                />
                <p className="mt-1 text-xs leading-relaxed text-ink-3">How many top-ranked papers get their PDF downloaded and read each run.</p>
              </div>
            </div>
          </Section>

          {/* ── Literature sources ── */}
          <Section title="Literature sources" description="All three sources work without keys. Free keys lift their limits.">
            <div className="grid gap-4 sm:grid-cols-2">
              <SecretField
                id="key-openalex"
                label="OpenAlex API key"
                saved={saved.openalex_api_key}
                edit={oaEdit}
                onEdit={setOaEdit}
                help={
                  <>
                    Raises the shared free daily search budget to your own.{' '}
                    <a href="https://openalex.org/settings/api" target="_blank" rel="noopener noreferrer" className="text-link underline decoration-link/40 underline-offset-2">
                      Get a free key
                    </a>
                  </>
                }
              />
              <SecretField
                id="key-s2"
                label="Semantic Scholar API key"
                saved={saved.semantic_scholar_api_key}
                edit={s2Edit}
                onEdit={setS2Edit}
                help={
                  <>
                    Enables citation contexts, the sentences the stance audit is grounded in.{' '}
                    <a
                      href="https://www.semanticscholar.org/product/api#api-key-form"
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-link underline decoration-link/40 underline-offset-2"
                    >
                      Request a key
                    </a>
                  </>
                }
              />
            </div>

            <fieldset className="mt-4">
              <legend className="field-label">PDF parser</legend>
              <div className="grid gap-2 sm:grid-cols-2">
                <ParserOption
                  checked={draft.pdf_parser === 'pymupdf4llm'}
                  onSelect={() => patch({ pdf_parser: 'pymupdf4llm' })}
                  title="PyMuPDF4LLM"
                  text="Fast and built in. Good Markdown for most papers."
                />
                <ParserOption
                  checked={draft.pdf_parser === 'marker'}
                  onSelect={() => patch({ pdf_parser: 'marker' })}
                  disabled={!meta.marker_available}
                  title="Marker"
                  text={
                    meta.marker_available
                      ? 'Slower, better at equations and tables. Runs a local model.'
                      : 'Not installed. Run pip install marker-pdf in the backend environment to enable it.'
                  }
                />
              </div>
            </fieldset>
          </Section>

          {/* ── iPad access ── */}
          <Section
            title="iPad access"
            description="Open ResearchOS from an iPad on the same Wi-Fi or Tailscale network. The backend keeps running on this computer."
            action={<Switch checked={draft.lan_enabled} onChange={(v) => patch({ lan_enabled: v })} label="Allow devices on my network to connect" />}
          >
            {draft.lan_enabled ? (
              <div className="space-y-4">
                <div className="flex flex-wrap items-end gap-3">
                  <div>
                    <label htmlFor="lan-pin" className="field-label">
                      PIN for other devices
                    </label>
                    <input
                      id="lan-pin"
                      className="field w-40 font-mono text-base tracking-[0.3em]"
                      inputMode="numeric"
                      pattern="[0-9]*"
                      maxLength={8}
                      value={draft.lan_pin}
                      onChange={(e) => patch({ lan_pin: e.target.value.replace(/\D/g, '') })}
                    />
                  </div>
                  <button type="button" className="btn btn-outline" onClick={() => patch({ lan_pin: randomPin() })}>
                    <RotateCcw size={15} aria-hidden="true" />
                    New PIN
                  </button>
                </div>
                {draft.lan_pin.length < 4 && <InlineError message="Use a PIN of at least 4 digits." />}

                {meta.restart_required || draft.lan_enabled !== saved.lan_enabled ? (
                  <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-gold/60 bg-gold/15 p-3">
                    <p className="min-w-0 flex-1 text-[13px] leading-relaxed text-ink">
                      {draft.lan_enabled !== saved.lan_enabled
                        ? 'Save, then restart the server to open it to your network.'
                        : 'The server must restart to apply the network change. It takes a couple of seconds.'}
                    </p>
                    {meta.restart_required && draft.lan_enabled === saved.lan_enabled && (
                      <button type="button" className="btn btn-accent" disabled={restarting} onClick={() => void restart()}>
                        {restarting ? <Spinner size={15} /> : <RefreshCw size={15} aria-hidden="true" />}
                        {restarting ? 'Restarting…' : 'Restart to apply'}
                      </button>
                    )}
                  </div>
                ) : meta.lan_active ? (
                  <div>
                    <div className="field-label">Open one of these addresses in Safari on the iPad</div>
                    {meta.lan_urls.length === 0 ? (
                      <p className="text-[13px] text-ink-2">No network address was detected. Check that this computer is connected to Wi-Fi.</p>
                    ) : (
                      <ul className="space-y-1.5">
                        {meta.lan_urls.map((url) => (
                          <li key={url} className="flex items-center gap-2">
                            <code className="min-w-0 flex-1 truncate rounded-lg border border-line bg-surface-alt px-3 py-2 font-mono text-[13px] text-ink">{url}</code>
                            <button type="button" className="icon-btn border border-line" onClick={() => void copy(url)} aria-label={`Copy ${url}`}>
                              {copied === url ? <Check size={16} className="text-green" aria-hidden="true" /> : <Copy size={16} aria-hidden="true" />}
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                ) : null}

                <ol className="space-y-1.5 rounded-lg bg-surface-alt/70 p-3 text-[13px] leading-relaxed text-ink-2">
                  <li className="flex gap-2">
                    <TabletSmartphone size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
                    <span>Open the address in Safari on the iPad and enter the PIN.</span>
                  </li>
                  <li className="flex gap-2">
                    <Share size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
                    <span>
                      Tap <span className="font-semibold text-ink">Share</span>, then <span className="font-semibold text-ink">Add to Home Screen</span> to install it as a
                      full-screen app.
                    </span>
                  </li>
                </ol>
              </div>
            ) : (
              <p className="text-[13px] leading-relaxed text-ink-2">
                Off: ResearchOS only accepts connections from this computer.
                {meta.restart_required && ' Restart the server to close the network port.'}
                {meta.restart_required && draft.lan_enabled === saved.lan_enabled && (
                  <button type="button" className="btn btn-outline ml-2" disabled={restarting} onClick={() => void restart()}>
                    {restarting ? <Spinner size={15} /> : <RefreshCw size={15} aria-hidden="true" />}
                    Restart to apply
                  </button>
                )}
              </p>
            )}
          </Section>

          {/* ── About ── */}
          <Section title="About">
            <dl className="space-y-2 text-[13px]">
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <dt className="flex w-28 shrink-0 items-center gap-1.5 text-ink-2">
                  <FolderOpen size={14} aria-hidden="true" />
                  Data folder
                </dt>
                <dd className="flex min-w-0 flex-1 items-center gap-2">
                  <code className="min-w-0 flex-1 truncate font-mono text-xs text-ink" title={meta.data_dir}>
                    {meta.data_dir}
                  </code>
                  <button type="button" className="icon-btn" onClick={() => void copy(meta.data_dir)} aria-label="Copy the data folder path">
                    {copied === meta.data_dir ? <Check size={15} className="text-green" aria-hidden="true" /> : <Copy size={15} aria-hidden="true" />}
                  </button>
                </dd>
              </div>
              <div className="flex gap-3">
                <dt className="w-28 shrink-0 text-ink-2">Server</dt>
                <dd className="font-mono text-xs text-ink">
                  {meta.host}:{meta.port}
                </dd>
              </div>
              <div className="flex gap-3">
                <dt className="w-28 shrink-0 text-ink-2">Version</dt>
                <dd className="text-ink">ResearchOS {meta.version}</dd>
              </div>
            </dl>
            <p className="mt-3 text-xs leading-relaxed text-ink-3">
              Workspaces, PDFs, the citation graph and your notes are stored in the data folder. Back it up or move it to carry your research to another machine.
            </p>
          </Section>
        </div>
      )}
    </Modal>
  );
}

function structuredCloneSafe<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function Section({ title, description, action, children }: { title: string; description?: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section className="px-5 py-5">
      <div className="mb-3 flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="text-sm font-semibold text-ink">{title}</h3>
          {description && <p className="mt-0.5 text-[13px] leading-relaxed text-ink-2">{description}</p>}
        </div>
        {action && <div className="shrink-0">{action}</div>}
      </div>
      {children}
    </section>
  );
}

/**
 * API-key input. The saved key is never sent to the browser in full: it arrives masked, and
 * a new value is only submitted when the user types one.
 */
function SecretField({
  id,
  label,
  saved,
  edit,
  onEdit,
  help,
}: {
  id: string;
  label: string;
  saved: string;
  edit: KeyEdit;
  onEdit: (edit: KeyEdit) => void;
  help?: ReactNode;
}) {
  const hasSaved = Boolean(saved) && edit.kind !== 'clear';
  return (
    <div>
      <label htmlFor={id} className="field-label">
        {label}
      </label>
      <div className="flex items-center gap-2">
        <input
          id={id}
          type="password"
          className="field font-mono"
          value={edit.kind === 'set' ? edit.value : ''}
          placeholder={edit.kind === 'clear' ? 'Will be removed when you save' : saved ? `Saved (${saved})` : 'Paste your key'}
          autoComplete="off"
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
          onChange={(e) => onEdit(e.target.value ? { kind: 'set', value: e.target.value } : KEEP)}
        />
        {hasSaved && edit.kind === 'keep' && (
          <button type="button" className="btn btn-ghost shrink-0" onClick={() => onEdit({ kind: 'clear' })}>
            Remove
          </button>
        )}
        {edit.kind === 'clear' && (
          <button type="button" className="btn btn-ghost shrink-0" onClick={() => onEdit(KEEP)}>
            Undo
          </button>
        )}
      </div>
      {help && <p className="mt-1 text-xs leading-relaxed text-ink-3">{help}</p>}
    </div>
  );
}

function ParserOption({
  checked,
  onSelect,
  disabled = false,
  title,
  text,
}: {
  checked: boolean;
  onSelect: () => void;
  disabled?: boolean;
  title: string;
  text: string;
}) {
  return (
    <label
      className={`flex items-start gap-2.5 rounded-xl border p-3 ${
        disabled ? 'cursor-not-allowed opacity-60' : 'cursor-pointer hover:bg-surface-alt'
      } ${checked ? 'border-accent bg-accent/10' : 'border-line'}`}
    >
      <input type="radio" name="pdf-parser" className="mt-0.5 h-4 w-4 accent-[#F09021]" checked={checked} disabled={disabled} onChange={onSelect} />
      <span className="min-w-0">
        <span className="block text-[13px] font-semibold text-ink">{title}</span>
        <span className="block text-xs leading-relaxed text-ink-2">{text}</span>
      </span>
    </label>
  );
}
