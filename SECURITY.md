# Security

## Reporting a vulnerability

Please report security issues privately through
[GitHub security advisories](https://github.com/Mohammed-Balkhair-hub/ResearchOS/security/advisories/new)
rather than in a public issue. You can expect an acknowledgement within a few days.

## How ResearchOS handles your data

- **Local by default.** The server binds to `127.0.0.1` only. Requests from the loopback
  interface must also carry a loopback `Host` header, which blocks DNS-rebinding from web pages.
- **iPad / LAN access is opt-in.** When enabled, the server binds to all interfaces and every
  non-loopback client must be paired: it presents a one-time code shown on the computer (also as a
  QR code) and receives its own random token. Codes expire after ten minutes and work once; wrong
  codes are rate-limited per address with a lockout. Tokens are stored only as SHA-256 hashes, and
  each device can be removed individually. Only the computer itself can see the code or manage
  devices. LAN traffic is plain HTTP: use it on networks you trust, or put it behind HTTPS (for
  example `tailscale serve`).
- **API keys** are stored in `settings.json` in your user data folder (file mode 0600 on macOS
  and Linux) and are never returned to the browser unmasked. They are sent only to the provider
  they belong to.
- **Network destinations.** The app contacts OpenAlex, arXiv, Semantic Scholar, the publishers'
  servers that host open-access PDFs, and the AI provider you configure. There is no telemetry.

## Supported versions

Security fixes are made on the latest release.
