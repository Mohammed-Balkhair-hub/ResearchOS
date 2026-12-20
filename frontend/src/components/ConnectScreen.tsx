import { useEffect, useState, type FormEvent } from 'react';
import { KeyRound, RefreshCw, Server, WifiOff } from 'lucide-react';
import { ApiError, api, getServerUrl, isDetachedClient, setServerUrl } from '../api/client';
import { errorMessage } from '../lib/format';
import { useApp } from '../lib/store';
import { InlineError, Spinner } from '../lib/ui';

function normaliseUrl(raw: string): string {
  const value = raw.trim().replace(/\/+$/, '');
  if (!value) return '';
  return /^https?:\/\//i.test(value) ? value : `http://${value}`;
}

/**
 * Shown when no backend answers, or when it asks for the PIN (a second device on the LAN).
 * In the iPad wrapper this is also where the desktop's address is entered the first time.
 */
export default function ConnectScreen({ reason }: { reason: 'auth' | 'unreachable' }) {
  const { recheck } = useApp();
  const needsUrl = isDetachedClient() || getServerUrl() !== '';
  const [url, setUrl] = useState(getServerUrl());
  const [pin, setPin] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [askPin, setAskPin] = useState(reason === 'auth');

  useEffect(() => setAskPin(reason === 'auth'), [reason]);

  // Same-origin page whose server went away (restart, sleep): keep trying quietly.
  useEffect(() => {
    if (needsUrl || reason !== 'unreachable') return;
    const timer = window.setInterval(() => void recheck(), 3000);
    return () => window.clearInterval(timer);
  }, [needsUrl, reason, recheck]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      if (needsUrl) {
        const clean = normaliseUrl(url);
        if (!clean) {
          setError('Enter the address shown in ResearchOS on your computer, for example 192.168.1.20:8787.');
          return;
        }
        setServerUrl(clean);
        setUrl(clean);
      }
      const health = await api.health();
      if (health.auth_required && !health.authed) {
        if (!pin.trim()) {
          setAskPin(true);
          setError('This server asks for a PIN. Find it in Settings, under iPad access, on your computer.');
          return;
        }
        await api.login(pin.trim());
      }
      await recheck();
    } catch (err) {
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) setError('That PIN is not correct.');
      else if (err instanceof ApiError && err.status === 429) setError('Too many attempts. Wait a few minutes and try again.');
      else if (err instanceof ApiError && err.status === 0)
        setError(
          needsUrl
            ? 'No ResearchOS server answered at that address. Check that the desktop app is running, that iPad access is switched on, and that both devices are on the same network.'
            : 'The ResearchOS server is not answering.',
        );
      else setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const sameOriginDown = !needsUrl && reason === 'unreachable';

  return (
    <div
      className="app-shell flex items-center justify-center bg-canvas p-5"
      style={{ paddingTop: 'max(1.25rem, var(--sat))', paddingBottom: 'max(1.25rem, var(--sab))' }}
    >
      <div className="card w-full max-w-md p-6">
        <div className="flex items-center gap-3">
          <img src={`${import.meta.env.BASE_URL}icon.svg`} alt="" className="h-11 w-11 rounded-xl" />
          <div>
            <h1 className="text-lg font-semibold text-ink">ResearchOS</h1>
            <p className="text-[13px] text-ink-2">{sameOriginDown ? 'Waiting for the server' : 'Connect to your research server'}</p>
          </div>
        </div>

        {sameOriginDown ? (
          <div className="mt-5">
            <div className="flex items-start gap-3 rounded-lg border border-line bg-surface-alt/60 p-3">
              <WifiOff size={18} className="mt-0.5 shrink-0 text-ink-2" aria-hidden="true" />
              <p className="text-[13px] leading-relaxed text-ink-2">
                The ResearchOS server is not answering. If it is restarting this page reconnects on its own. Otherwise make sure the
                desktop app is still running.
              </p>
            </div>
            <button type="button" className="btn btn-primary mt-4 w-full" onClick={() => void recheck()}>
              <RefreshCw size={15} aria-hidden="true" />
              Try again now
            </button>
          </div>
        ) : (
          <form onSubmit={submit} className="mt-5 space-y-4">
            {needsUrl && (
              <div>
                <label htmlFor="server-url" className="field-label">
                  Server address
                </label>
                <div className="relative">
                  <Server size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-3" aria-hidden="true" />
                  <input
                    id="server-url"
                    className="field !pl-9 font-mono"
                    inputMode="url"
                    autoCapitalize="none"
                    autoCorrect="off"
                    spellCheck={false}
                    placeholder="192.168.1.20:8787"
                    value={url}
                    onChange={(e) => setUrl(e.target.value)}
                  />
                </div>
                <p className="mt-1 text-xs leading-relaxed text-ink-3">
                  On your computer open ResearchOS, then Settings, then iPad access. The address and PIN are listed there.
                </p>
              </div>
            )}
            {(askPin || needsUrl) && (
              <div>
                <label htmlFor="server-pin" className="field-label">
                  PIN
                </label>
                <div className="relative">
                  <KeyRound size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-3" aria-hidden="true" />
                  <input
                    id="server-pin"
                    className="field !pl-9 font-mono tracking-[0.3em]"
                    inputMode="numeric"
                    pattern="[0-9]*"
                    autoComplete="one-time-code"
                    maxLength={8}
                    placeholder="000000"
                    value={pin}
                    onChange={(e) => setPin(e.target.value.replace(/\D/g, ''))}
                  />
                </div>
              </div>
            )}
            {error && <InlineError message={error} />}
            <button type="submit" className="btn btn-accent w-full" disabled={busy}>
              {busy && <Spinner size={15} />}
              {busy ? 'Connecting…' : 'Connect'}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}
