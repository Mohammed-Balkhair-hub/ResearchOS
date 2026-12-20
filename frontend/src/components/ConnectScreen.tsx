import { useEffect, useRef, useState, type FormEvent } from 'react';
import { KeyRound, RefreshCw, Server, TabletSmartphone, WifiOff } from 'lucide-react';
import { ApiError, api, getServerUrl, isDetachedClient, setServerUrl } from '../api/client';
import { errorMessage } from '../lib/format';
import { useApp } from '../lib/store';
import { InlineError, Spinner } from '../lib/ui';

function normaliseUrl(raw: string): string {
  const value = raw.trim().replace(/\/+$/, '');
  if (!value) return '';
  return /^https?:\/\//i.test(value) ? value : `http://${value}`;
}

const CODE_CHARS = /[^A-Z0-9]/g;

/** "k7m4pq2x", "K7M4 PQ2X" or "k7m4-pq2x" → "K7M4-PQ2X". */
function formatCode(raw: string): string {
  const clean = raw.toUpperCase().replace(CODE_CHARS, '').slice(0, 8);
  return clean.length > 4 ? `${clean.slice(0, 4)}-${clean.slice(4)}` : clean;
}

function defaultDeviceName(): string {
  const ua = navigator.userAgent || '';
  if (/iPad/i.test(ua) || (/Macintosh/i.test(ua) && navigator.maxTouchPoints > 1)) return 'iPad';
  if (/iPhone/i.test(ua)) return 'iPhone';
  if (/Android/i.test(ua)) return /Mobile/i.test(ua) ? 'Android phone' : 'Android tablet';
  if (/Windows/i.test(ua)) return 'Windows PC';
  if (/Macintosh|Mac OS X/i.test(ua)) return 'Mac';
  return 'This device';
}

/** The pairing code a QR scan put in the address (`?pair=CODE`), removed from the URL once read. */
function takeCodeFromUrl(): string {
  try {
    const url = new URL(window.location.href);
    const code = url.searchParams.get('pair');
    if (!code) return '';
    url.searchParams.delete('pair');
    window.history.replaceState(window.history.state, '', `${url.pathname}${url.search}${url.hash}`);
    return formatCode(code);
  } catch {
    return '';
  }
}

/**
 * Shown when no backend answers, or when this device still has to be paired with the computer
 * (a one-time code from Settings → iPad access). In the iPad wrapper this is also where the
 * computer's address is entered the first time.
 */
export default function ConnectScreen({ reason }: { reason: 'auth' | 'unreachable' }) {
  const { recheck } = useApp();
  const needsUrl = isDetachedClient() || getServerUrl() !== '';
  const [url, setUrl] = useState(getServerUrl());
  const [code, setCode] = useState(takeCodeFromUrl);
  const [deviceName, setDeviceName] = useState(defaultDeviceName);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [askCode, setAskCode] = useState(reason === 'auth');

  useEffect(() => setAskCode(reason === 'auth'), [reason]);

  // Same-origin page whose server went away (restart, sleep): keep trying quietly.
  useEffect(() => {
    if (needsUrl || reason !== 'unreachable') return;
    const timer = window.setInterval(() => void recheck(), 3000);
    return () => window.clearInterval(timer);
  }, [needsUrl, reason, recheck]);

  const connect = async () => {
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
        if (code.replace(CODE_CHARS, '').length < 8) {
          setAskCode(true);
          setError('This device has to be paired. On your computer open Settings, then iPad access, and enter the code shown there.');
          return;
        }
        await api.pair(code, deviceName.trim() || defaultDeviceName());
        setCode('');
      }
      await recheck();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) setError('That code is wrong or has expired. Each code works once: use the one currently shown on your computer.');
      else if (err instanceof ApiError && err.status === 403) setError('Access from other devices is switched off on the computer. Turn on iPad access in its Settings.');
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

  const submit = (e: FormEvent) => {
    e.preventDefault();
    void connect();
  };

  // Arrived by scanning the QR code: the code is already here, so pair without asking.
  const autoPaired = useRef(false);
  useEffect(() => {
    if (autoPaired.current || reason !== 'auth' || needsUrl) return;
    if (code.replace(CODE_CHARS, '').length === 8) {
      autoPaired.current = true;
      void connect();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reason]);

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
                  On your computer open ResearchOS, then Settings, then iPad access. The address and the pairing code are shown there.
                </p>
              </div>
            )}
            {(askCode || needsUrl) && (
              <>
                <div>
                  <label htmlFor="pair-code" className="field-label">
                    Pairing code
                  </label>
                  <div className="relative">
                    <KeyRound size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-3" aria-hidden="true" />
                    <input
                      id="pair-code"
                      className="field !pl-9 font-mono text-base tracking-[0.25em]"
                      inputMode="text"
                      autoCapitalize="characters"
                      autoCorrect="off"
                      autoComplete="one-time-code"
                      spellCheck={false}
                      maxLength={9}
                      placeholder="XXXX-XXXX"
                      value={code}
                      onChange={(e) => setCode(formatCode(e.target.value))}
                    />
                  </div>
                  <p className="mt-1 text-xs leading-relaxed text-ink-3">
                    Shown on your computer under Settings, iPad access. Each code works once, and both devices must be on the same network.
                  </p>
                </div>
                <div>
                  <label htmlFor="device-name" className="field-label">
                    Name for this device
                  </label>
                  <div className="relative">
                    <TabletSmartphone size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-3" aria-hidden="true" />
                    <input id="device-name" className="field !pl-9" maxLength={40} value={deviceName} onChange={(e) => setDeviceName(e.target.value)} />
                  </div>
                  <p className="mt-1 text-xs leading-relaxed text-ink-3">So you can recognise it in the list of paired devices, and remove it later.</p>
                </div>
              </>
            )}
            {error && <InlineError message={error} />}
            <button type="submit" className="btn btn-accent w-full" disabled={busy}>
              {busy && <Spinner size={15} />}
              {busy ? 'Connecting…' : askCode || needsUrl ? 'Pair this device' : 'Connect'}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}
