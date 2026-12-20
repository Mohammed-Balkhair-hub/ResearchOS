# Changelog

All notable changes to ResearchOS are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-12-20

First public release.

### Added

- **Literature discovery** across OpenAlex, arXiv and Semantic Scholar with deduplication,
  rank fusion and citation-velocity ranking. Directions can be typed in plain language: request
  wording is dropped, misspellings are corrected against the literature's own vocabulary, and
  searches widen automatically instead of returning nothing.
- **Citation map** with PageRank, clusters from citations and shared references, retraction flags
  and stable cluster identity across updates.
- **PDF ingestion** to Markdown with a full-text passage index, and a **comparison matrix** with
  custom question columns and CSV / Markdown export.
- **Citation stance audit** grounded in the citing sentences (supporting, critiquing, extending,
  mentioning).
- **Grounded chat** over selected papers with numbered citations and KaTeX rendering.
- **Frontier scan**: sub-problem decomposition, maturity measurement, falsifiable gap claims and a
  two-round refutation loop, with a record of ruled-out candidates.
- **Stress-test** of a research idea with a live prior-work search and an adversarial review.
- **Incremental updates** with a Delta Impact report; nothing already processed is paid for again.
- **Four AI providers** (Gemini, OpenAI, Anthropic, OpenRouter) with three model tiers, a response
  cache, per-call cost logging and a per-run budget.
- **Desktop apps** for macOS and Windows, a light and dark theme, and iPad access over the local
  network with PIN pairing.

[0.1.0]: https://github.com/Mohammed-Balkhair-hub/ResearchOS/releases/tag/v0.1.0
