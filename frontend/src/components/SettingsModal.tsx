import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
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
  Trash2,
  Wand2,
} from 'lucide-react';
import { ApiError, api, type PairingInfo, type Provider, type Settings, type SettingsResponse, type Tier, type ZoteroAccount } from '../api/client';
import { errorMessage, relTime } from '../lib/format';
import { useApp } from '../lib/store';
import { InlineError, LoadingState, Modal, Spinner, Switch } from '../lib/ui';

const PROVIDERS: Provider[] = ['gemini', 'openai', 'anthropic', 'openrouter'];

const TIERS: { id: Tier; label: string; hint: string }[] = [
  { id: 'lite', label: 'Lite', hint: 'Triage, labels and stance checks. Many small calls.' },
  { id: 'reader', label: 'Reader', hint: 'Reads every full PDF into the matrix. The highest-volume tier: keep it cheap.' },
  { id: 'workhorse', label: 'Workhorse', hint: 'Curates reading plans, drafts notes, writes the plain summaries and the field brief.' },
  { id: 'chat', label: 'Chat', hint: 'Answers in the chat and the study tutor. One call per message, so this is the one to keep modest if you chat a lot.' },
  {
    id: 'gaps',
    label: 'Gap analysis',
    hint: 'Judges what is solved and what is open, and checks every gap, every idea and every new paper against the literature. About a hundred calls per frontier scan: a heavy model here raises the cost of a scan the most.',
  },
  {
    id: 'reasoning',
    label: 'Ideas',
    hint: 'Splits the field into sub-problems, proposes ideas and writes the stress-test review. A few calls per run: the place for your strongest model.',
  },
];

interface TestResult {
  ok: boolean;
  text: string;
}

type KeyEdit = { kind: 'keep' } | { kind: 'set'; value: string } | { kind: 'clear' };

const KEEP: KeyEdit = { kind: 'keep' };

export default function SettingsModal() {
  const { settingsOpen, setSettingsOpen, settings, setSettings, reloadSettings, recheck, toast } = useApp();
  const [draft, setDraft] = useState<Settings | null>(null);
  const [keyEdits, setKeyEdits] = useState<Record<Provider, KeyEdit>>({ gemini: KEEP, openai: KEEP, anthropic: KEEP, openrouter: KEEP });
  const [s2Edit, setS2Edit] = useState<KeyEdit>(KEEP);
  const [oaEdit, setOaEdit] = useState<KeyEdit>(KEEP);
  const [zoEdit, setZoEdit] = useState<KeyEdit>(KEEP);
  const [zoCheck, setZoCheck] = useState<{ busy: boolean; account?: ZoteroAccount; error?: string }>({ busy: false });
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
    // The Zotero account is filled in by the server when a key is checked: it is not something edited here.
    const editable = (v: Settings) => JSON.stringify({ ...v, api_keys: null, zotero_username: null, zotero_user_id: null });
    if (editable(draft) !== editable(saved)) return true;
    if (s2Edit.kind !== 'keep' || oaEdit.kind !== 'keep' || zoEdit.kind !== 'keep') return true;
    return PROVIDERS.some((p) => keyEdits[p].kind !== 'keep');
  }, [draft, saved, keyEdits, s2Edit, oaEdit, zoEdit]);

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
        run_budget_usd: draft.run_budget_usd,
        max_pdf_papers: draft.max_pdf_papers,
      };
      if (s2Edit.kind === 'set') body.semantic_scholar_api_key = s2Edit.value.trim();
      if (s2Edit.kind === 'clear') body.semantic_scholar_api_key = '';
      if (oaEdit.kind === 'set') body.openalex_api_key = oaEdit.value.trim();
      if (oaEdit.kind === 'clear') body.openalex_api_key = '';
      if (zoEdit.kind === 'set') body.zotero_api_key = zoEdit.value.trim();
      if (zoEdit.kind === 'clear') body.zotero_api_key = '';

      const next = await api.saveSettings(body);
      setSettings(next);
      setDraft(structuredCloneSafe(next.settings));
      setKeyEdits({ gemini: KEEP, openai: KEEP, anthropic: KEEP, openrouter: KEEP });
      setS2Edit(KEEP);
      setOaEdit(KEEP);
      if (zoEdit.kind !== 'keep') setZoCheck({ busy: false });
      setZoEdit(KEEP);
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
    return Array.from(new Set([...Object.values(preset.models), ...preset.suggestions]));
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
          <Section title="AI provider" description="One provider powers every model below. Keys stay on this computer in your app data folder.">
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
            description="Each kind of work has its own model, so a strong model for gaps and ideas does not make chat expensive. Use the recommended set or type any model ID your key can access."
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
                      {t.label}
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

          {/* ── Zotero ── */}
          <Section
            title="Zotero"
            description="Send a study to your Zotero library as a collection, with your notes and the PDFs you marked, and bring back what you annotate in Zotero."
          >
            <SecretField
              id="key-zotero"
              label="Zotero API key"
              saved={saved.zotero_api_key}
              edit={zoEdit}
              onEdit={setZoEdit}
              help={
                <>
                  <a href="https://www.zotero.org/settings/keys/new" target="_blank" rel="noopener noreferrer" className="text-link underline decoration-link/40 underline-offset-2">
                    Create a key at zotero.org
                  </a>{' '}
                  and allow three things under Personal Library: library access, notes access and write access. Then paste it here.
                </>
              }
            />
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <button
                type="button"
                className="btn btn-outline"
                disabled={zoCheck.busy || saving || !(saved.zotero_api_key || zoEdit.kind === 'set') || zoEdit.kind === 'clear'}
                onClick={async () => {
                  setZoCheck({ busy: true });
                  // The key in the box is saved first: Zotero is asked about the key that will be used.
                  if (dirty && !(await save())) return setZoCheck({ busy: false });
                  try {
                    const account = await api.checkZotero();
                    setZoCheck({ busy: false, account });
                    await reloadSettings();
                  } catch (err) {
                    setZoCheck({ busy: false, error: errorMessage(err, 'Zotero could not be reached.') });
                  }
                }}
              >
                {zoCheck.busy ? <Spinner size={15} /> : <PlugZap size={15} aria-hidden="true" />}
                {dirty && zoEdit.kind === 'set' ? 'Save and check the connection' : 'Check the connection'}
              </button>
              {!zoCheck.account && !zoCheck.error && saved.zotero_username && saved.zotero_api_key && zoEdit.kind === 'keep' && (
                <span className="text-[13px] text-ink-2">Connected as {saved.zotero_username}.</span>
              )}
            </div>
            {zoCheck.account && (
              <p className="mt-2 text-[13px] leading-relaxed text-ink" role="status">
                Connected as <span className="font-semibold">{zoCheck.account.username}</span>.{' '}
                {zoCheck.account.library && zoCheck.account.write
                  ? zoCheck.account.files
                    ? 'This key can write to your library and upload PDFs.'
                    : 'This key can write to your library but cannot upload PDFs. Allow file access to send PDFs.'
                  : 'This key cannot write to your library. Edit it at zotero.org and allow library and write access.'}
              </p>
            )}
            {zoCheck.error && (
              <div className="mt-2">
                <InlineError message={zoCheck.error} />
              </div>
            )}
            <p className="mt-2 text-xs leading-relaxed text-ink-3">
              The key stays on this computer and is sent only to zotero.org. To sync, open a study and choose Sync with Zotero in its menu.
            </p>
          </Section>

          {/* ── iPad access ── */}
          <Section
            title="iPad access"
            description="Open ResearchOS from an iPad on the same Wi-Fi or Tailscale network. Each device is paired once with a one-time code and can be removed at any time. The backend keeps running on this computer."
            action={<Switch checked={draft.lan_enabled} onChange={(v) => patch({ lan_enabled: v })} label="Allow devices on my network to connect" />}
          >
            {draft.lan_enabled ? (
              <div className="space-y-4">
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
                  <PairingPanel urls={meta.lan_urls} />
                ) : null}

                <ol className="space-y-1.5 rounded-lg bg-surface-alt/70 p-3 text-[13px] leading-relaxed text-ink-2">
                  <li className="flex gap-2">
                    <TabletSmartphone size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
                    <span>On the iPad, scan the QR code with the camera, or open the address in Safari and type the code. The iPad must be on the same network as this computer.</span>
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

/**
 * Pairing a device: a QR code and a one-time code shown only on this computer, the addresses a
 * device on the same network can open, and the devices that are already paired.
 */
function PairingPanel({ urls }: { urls: string[] }) {
  const { toast } = useApp();
  const [info, setInfo] = useState<PairingInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [remote, setRemote] = useState(false);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());

  const load = useCallback(async () => {
    try {
      setInfo(await api.getPairing());
      setError(null);
    } catch (err) {
      // Pairing is managed on the computer itself; a paired device is not allowed to read it.
      if (err instanceof ApiError && (err.status === 403 || err.status === 401)) setRemote(true);
      else setError(errorMessage(err, 'Pairing details could not be loaded.'));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // Count the code down, and pick up a fresh one (and newly paired devices) once it is used or expires.
  useEffect(() => {
    const tick = window.setInterval(() => setNow(Date.now()), 1000);
    const poll = window.setInterval(() => void load(), 5000);
    return () => {
      window.clearInterval(tick);
      window.clearInterval(poll);
    };
  }, [load]);

  const newCode = async () => {
    setBusy(true);
    try {
      setInfo(await api.refreshPairingCode());
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (id: string, name: string) => {
    if (!window.confirm(`Remove “${name}”? It is signed out at once and has to be paired again to reconnect.`)) return;
    try {
      setInfo(await api.revokeDevice(id));
      toast('info', `${name} was removed.`);
    } catch (err) {
      setError(errorMessage(err));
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

  if (remote) {
    return (
      <p className="rounded-lg bg-surface-alt/70 p-3 text-[13px] leading-relaxed text-ink-2">
        Devices are paired and removed on the computer that runs ResearchOS. Open Settings there to add another device.
      </p>
    );
  }
  if (error && !info) return <InlineError message={error} />;
  if (!info) return <LoadingState label="Preparing a pairing code…" className="!min-h-[120px]" />;

  const addresses = info.urls.length > 0 ? info.urls : urls;
  const secondsLeft = Math.max(0, Math.round((new Date(info.expires_at).getTime() - now) / 1000));
  const expires = secondsLeft <= 0 ? 'expired' : secondsLeft >= 90 ? `valid for ${Math.round(secondsLeft / 60)} min` : `valid for ${secondsLeft} s`;
  const hasQr = info.qr_svg.trim().startsWith('<svg');

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start gap-4">
        {hasQr && (
          <div
            className="h-40 w-40 shrink-0 rounded-xl bg-white p-2.5 [&>svg]:h-full [&>svg]:w-full"
            role="img"
            aria-label="QR code that opens ResearchOS on another device with the pairing code filled in"
            // The markup comes from our own server and is only injected when it is an <svg> document.
            dangerouslySetInnerHTML={{ __html: info.qr_svg }}
          />
        )}
        <div className="min-w-[13rem] flex-1 space-y-3">
          <div>
            <div className="field-label">One-time code</div>
            <div className="flex flex-wrap items-center gap-2">
              <code className="rounded-lg border border-line bg-surface-alt px-3 py-2 font-mono text-2xl font-semibold tracking-[0.18em] text-ink" aria-live="polite">
                {info.code}
              </code>
              <button type="button" className="btn btn-outline" disabled={busy} onClick={() => void newCode()}>
                {busy ? <Spinner size={15} /> : <RotateCcw size={15} aria-hidden="true" />}
                New code
              </button>
            </div>
            <p className={`mt-1 text-xs ${secondsLeft <= 0 ? 'text-coral' : 'text-ink-3'}`}>
              Works once, {expires}. A new code appears after each device is paired.
            </p>
          </div>
          <div>
            <div className="field-label">Address for devices on this network</div>
            {addresses.length === 0 ? (
              <p className="text-[13px] text-ink-2">No network address was detected. Check that this computer is connected to Wi-Fi.</p>
            ) : (
              <ul className="space-y-1.5">
                {addresses.map((url) => (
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
        </div>
      </div>
      {error && <InlineError message={error} />}

      <div>
        <div className="field-label">Paired devices</div>
        {info.devices.length === 0 ? (
          <p className="text-[13px] text-ink-2">No device is paired yet.</p>
        ) : (
          <ul className="divide-y divide-line rounded-lg border border-line">
            {info.devices.map((d) => (
              <li key={d.id} className="flex items-center gap-3 px-3 py-2">
                <TabletSmartphone size={16} className="shrink-0 text-ink-2" aria-hidden="true" />
                <div className="min-w-0 flex-1">
                  <div className="truncate text-[13px] font-medium text-ink">{d.name}</div>
                  <div className="text-xs text-ink-3">
                    Paired {relTime(d.created_at)} · {d.last_seen ? `last seen ${relTime(d.last_seen)}` : 'not seen yet'}
                  </div>
                </div>
                <button type="button" className="btn btn-ghost shrink-0" onClick={() => void revoke(d.id, d.name)}>
                  <Trash2 size={15} aria-hidden="true" />
                  Remove
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
