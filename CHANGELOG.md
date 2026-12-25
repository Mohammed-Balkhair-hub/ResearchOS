# Changelog

All notable changes to ResearchOS are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- **A map is searched for the whole topic, and each paper is judged against every part of it.**
  A direction used to be rewritten into keyword queries by a small model, which could replace a
  specific word with a broader one; the map then covered the neighbouring field and nothing said so.
  Now the direction is read into its parts first, with the terms the literature uses for each, and
  the code puts back any distinctive word the reading dropped. Every query names every required
  part. A combined search fetches the papers that use a term from every part and says how many
  exist. The search repeats with the words the on-topic papers use until a round adds little. Each
  abstract is judged part by part: a paper that misses a required part is adjacent and does not seed
  the map, and a paper that cites the map enters only if it passes the same judgement. Everything
  judged on topic goes into the map, not only the seeds.
- **Scope, on the map.** Shows how the topic was read, the terms searched, how many papers name
  every part, how many were read and how many are on topic, with a warning when a word was put
  back, when a word could be read two ways, or when few papers are about every part.
- **A note under the topic** when making a workspace says what to include or leave out. The
  breadth choice now also sets the size of the map (90, 160 or 300 papers).
- **Sub-problem sizes are counted inside the field.** A sub-problem was tied to the most common
  word of the first query, often a method word that every field shares, so its size was counted
  across all of science. It is now counted inside any of the words the reading names for the field.

- **The gap analysis stays inside the topic.** The frontier scan split the whole map into
  sub-problems, and most of a map is what the topic's papers cite. A map of twenty on-topic papers
  and a hundred background ones gave sub-problems from the neighbouring fields. The scan is now
  told how the direction was read and which papers were judged on topic. A sub-problem must be
  about every part and built from on-topic papers; one made only of background papers is left out,
  and the log names it. Each sub-problem is sized inside the topic (its own words, in papers that
  name every part) where it was sized inside the whole field, and its papers are kept to those
  that name every part. For a map that already has a reading, *Scan again* is enough.
- **A stricter judge.** A paper counts for a part only in the sense the reading gives it, and a
  paper that matches something listed as left out fails the part. On topic now starts at 6 of 10.
  Words learned from the papers found widen the search and no longer decide what belongs.

- **A thin sub-problem says so, and is not padded.** A sub-problem with few papers of its own was
  filled up with papers one part short of the topic, and gaps were then read off those. It is now
  read from its own papers. A neighbour's paper is used only to reach the three an assessment needs,
  a gap that only such a paper states is kept as a lead and marked, and a sub-problem with fewer
  than five papers of its own is labelled *thin evidence* and ranks lower.
- **A gap listed under several sub-problems is kept once.** One paper often belongs to two lines of
  work, and its limitation was read off in both. The copies are merged where the gap is best
  supported, with every paper and quote, and the gap says which other sub-problems it applies to.

These apply to maps built from now on, with an AI key. A build makes one more workhorse call and
judges up to 300 abstracts on the lite tier, where it judged 84.

## [0.2.5] - 2026-12-24

Keep a study in Zotero, in both directions.

### Added

- **Sync a study with Zotero, both ways.** *Sync with Zotero* in a study's menu sends the study to
  your Zotero library as a collection: each paper as an item (matched to one you already have, by
  DOI or title, instead of copied), tags for its place on the plan and whether you have read it,
  your notes, the study's synthesis and, if you choose, the PDFs with the guide's marks and yours
  inside them. What you then highlight, underline, write or note in Zotero on those PDFs comes
  back and shows in the reading room. A mark is changed where it was made, so the two never
  overwrite each other. An item's details, your own tags and your collections in Zotero are never
  rewritten, and a second sync only sends what changed. Needs a Zotero API key, added in Settings.
  This first version was tested against a simulated Zotero server. If something does not arrive
  as described in your own library, please [report it](https://github.com/Mohammed-Balkhair-hub/ResearchOS/issues).

### Changed

- **The project page shows the app.** It now has a tour: nine features, each with its own
  screen that can be opened at full size, and a section on what ResearchOS works with (Zotero,
  OpenAlex, arXiv, Semantic Scholar and the AI providers).

## [0.2.4] - 2026-12-23

Read a paper in three passes with a tutor and a pen, study a whole field, and get ideas that start from why the gap exists.

### Added

- **The reading room.** *Study* on a reading plan (or *Read and annotate* in the paper inspector)
  opens the paper's PDF with everything needed to study it in one place.
  - **Three passes, three fixed colours.** *Mark this paper for me* prepares the paper for the
    three-pass method: a skim (yellow), a read for understanding (green) and a critical read
    (red). Each pass has its own marks, a time to give it and questions to answer before moving
    on. Every mark is a quotation found word for word in the PDF; one that cannot be found is
    dropped, and the guide says how many were. Opened from a study, the marks lean towards its gap.
  - **A tutor beside the page.** It has the whole paper, knows the page in front of you and the
    passage you select, and cites pages you can jump to. Its answers can be saved to your notes.
  - **Highlighter, pen, marker, eraser and page notes**, with undo and redo. They work with a
    mouse, a finger and an Apple Pencil: with a pencil, the pencil writes and the finger scrolls
    and pinches to zoom.
  - **The marks belong to the paper** and show wherever it is opened. *Download the PDF with my
    marks* writes them into the file as standard annotations that Zotero, Preview and GoodNotes
    show.
  - A paper without a PDF can fetch an open copy, or take a file, from inside the reading room.
- **Study the whole field.** A third level of study next to a gap and a sub-problem. Its reading
  plan tells the field's story: the papers that changed it, in the order the ideas arrived and
  each with what changed because of it; the main lines of work today; and where the field is
  open and moving. It is made from what the map's own papers build on and from the frontier
  scan's sub-problems and gaps. A sub-problem's plan now favours turning points, gap-defining
  papers and fast-moving lines too. Study cards show their level.
- **Read once, read everywhere.** Whether you have read a paper, and your notes on it, now belong
  to the paper and follow it into every study in every workspace. A paper that comes onto a new
  plan already read elsewhere arrives marked as read, with its notes, and says which other
  studies hold it. Existing libraries are converted once when the app opens: the furthest status
  counts, and notes from different studies are joined under the study they came from.

### Changed

- **Ideas start from why the gap exists.** Before proposing, the Ideas model reads the gap: its
  cause, the wider problem it is an instance of, the beliefs the whole line of work shares, and
  the same problem in other disciplines with how they solve it. Each analogue is looked up. The
  reading is shown with the ideas. The first real runs had rested almost only on the gap's own
  two or three papers.
- **A fifth route, and no patches.** *Make the gap disappear* poses the problem differently
  instead of repairing the systems the gap names. Every idea states its insight in one sentence,
  and "an existing system plus a module" is ruled out in the prompt and flagged by the reviewer.
- **"Others are close" means something.** The papers a gap was read off are an idea's starting
  point, and no longer count as close work; only work that contains the idea's own mechanism does.
- **Revisions simplify.** A revision may change or remove a part, not add one, and only an
  unsound or untestable mechanism is revised. An objection about novelty stays on the idea
  instead of being patched over. The reviewer ranks bold and simple before safe and elaborate.
- A request for ideas now makes about ten calls to the Ideas model and takes several minutes.

## [0.2.3] - 2026-12-23

Ideas are made from more and attacked before you see them, and workspaces can be merged.

### Changed

- **Ideas are made from more, and attacked before you see them.** Asking for ideas now gathers
  sparks first: where the niche's papers criticise each other, their results on the same data,
  one method from each other community of the map, and mechanisms from other disciplines, found
  by restating the gap without the field's vocabulary. Four focused routes then propose (drop a
  shared assumption, carry a mechanism over, collapse a trade-off, replace a heuristic by
  something derived) instead of one broad call.
- **Review and one revision.** After the search for existing work, one tough reviewer reads the
  candidates side by side, names the strongest objection to each and ranks them. The best with a
  serious objection change their mechanism once and are searched for again. Each idea shows the
  objection, what was changed, and where it came from; an unanswered objection is marked.
- **Ideas are constructive.** An idea has to change how something is computed, learned or
  proven. Benchmarks and audits are no longer proposed, and the "make the gap measurable" route
  is gone. Dropped candidates say why: already done, rejected in review, or evaluation only.
- **Asking again goes somewhere else.** Earlier ideas for the same gap are listed as taken, and
  a different set of research moves is offered each time.
- A request for ideas now makes about eight calls to the Ideas model instead of one and takes a
  few minutes. At most three ideas are shown instead of four.

### Added

- **Merge workspaces.** Make one new workspace from several; the ones you merge are kept. A
  paper that several of them hold is there once, with its star, notes and matrix row. The
  citation graphs are joined with their audited stances, the links between the merged maps are
  found, and the whole is ranked and clustered again. The dialog shows the result before you
  commit: how many papers, and how many were in more than one source. Frontier scans, studies
  and ideas stay with their own workspace; the merged one is scanned again, inside every field
  it was made from.
- **No GPU right now.** When you ask for ideas you say what you can run. Without a GPU, only
  ideas whose first evidence is a derivation, a closed form or a check that runs on a laptop are
  proposed, and the reviewer holds them to that.

## [0.2.2] - 2026-12-23

Gaps that are easier to read and act on: each one has a plain explanation and a level of openness, ideas can be asked for on any gap and are searched for before they are shown, and a study keeps watching its gap.

### Added

- **Separate models for chat, gap analysis and ideas.** Settings → Models now has a field for
  *Chat* (the chat and the study tutor), one for *Gap analysis* (what is solved and open, and
  the check on every gap, idea and new paper) and one for *Ideas* (splitting the field,
  proposing ideas, the stress-test review). A strong model for gaps and ideas no longer makes
  every chat message expensive. Existing settings keep the models these tasks were using.
- **Ideas on demand.** *Ideas* on a gap, *Propose ideas* on a sub-problem or inside a study.
  Nothing is proposed by default. Ideas are built from the gap's evidence: who states it, the
  nearest solved work, the closest papers and where they stop, what the check ruled out, how the
  key papers work, mechanisms from the rest of the map, and inside a study your notes. Each idea
  gives its mechanism, the evidence behind it, the smallest experiment and what would kill it.
- **Every idea is searched for before it is shown.** Already done: dropped and listed with the
  paper. Partly done: kept with the closest work and what the idea still adds. A search that
  read little is marked as weak. Ideas live in the new **Ideas** section, next to the stress test.
- **The stress test knows the scan.** The reviewer is told which gaps an idea is closest to,
  what is solved there and what the check ruled out, and reads the papers behind those verdicts
  as prior work. A proposed idea is stress-tested in one click and keeps its verdict.
- **The field in one minute.** At the top of the Frontier screen: what the field is after, its
  main approaches, what is settled and where the activity is, with plain definitions of the
  terms the gaps use. Written at the end of a scan, or by *Write the field brief* for a scan you
  already have. The export carries it.
- **Gaps you can scan.** Each gap on the Frontier screen now shows three things: a short title,
  one or two plain sentences for a reader new to the field, and how open it still is. The
  evidence (who states it and in which words, the nearest solved work, what the check read, the
  closest papers) is one click away under **Details**, unchanged. Weaker leads, the solved list,
  ruled-out gaps and key papers fold to one line each.
- **How open a gap still is**, in four levels read off the check the scan already stores:
  *wide open* (nothing found does even part of it), *open, others are close* (papers do part of
  it), *partly solved* (the check narrowed it to what is left) and *not verified* (too few
  papers were read to say).
- **Plain summaries are written last and feed nothing.** After a scan or a re-check, one call
  per sub-problem restates the finished gaps; the scan never reads them back. *Write plain
  summaries* adds them to a scan you already have without running any part of it again. A study
  started from a gap takes the gap's title.
- **Export the frontier.** One Markdown brief for another assistant: every sub-problem with its
  stage and size, what is solved in it, each gap with its level, evidence and closest work, and
  what the check ruled out, in a compact and a full version. The JSON export carries the levels.

- **A study watches its gap.** Each study has a status line (still open, narrowed or addressed;
  who states the gap; when it was last checked) and an **Updates** tab. *Check now* searches the
  gap's own queries for papers published since the last check and reads each new abstract
  against the gap: does it solve it, narrow it, or is it something to read. It takes about a
  minute and never reads a paper twice. *Check daily* does the same once a day for the studies
  you turn it on for, while the app is open.
- **You decide what a new paper means.** Findings are proposals. Add a paper to the reading plan,
  dismiss it, or confirm that it narrows or closes the gap; only that changes the gap's status,
  the paper is kept as the reason, and the gap can be put back to open. The context brief and
  the notebook export carry the status.
- **One list per study.** Papers that *Check for New Papers* matches to a study, and the result
  of a re-check of the frontier scan on the gap a study was started from, appear in that study's
  Updates. Study cards and the Studies tab show how many findings are waiting.

- **Re-check gaps.** Runs only the checks of a stored frontier scan again, in a couple of
  minutes, and keeps the scan. By default it covers the gaps whose check was weak or never ran;
  with none of those, every gap. It also works on scans made before gaps were checked.
- **Repeated gaps are merged.** When the same bottleneck is listed twice in a sub-problem, from
  two angles, the two become one gap before the check, with both labels and every paper and
  quote kept. Two different limitations of the same paper are left apart.
- **A warning when gaps were not really checked.** If a paper index refused or stopped answering
  during the checks, the Frontier screen says how many gaps are affected and why (for example,
  OpenAlex's free daily allowance was used up), with a shortcut to Settings and to the re-check.

### Changed

- **Sub-problems stay inside the field.** Each sub-problem's search query now carries the word
  most of the map's papers share ("depth" for monocular depth estimation). Before, a sub-problem
  named "metric scale" or "domain adaptation" was searched and measured across all of science,
  which pulled in unrelated papers and made it look saturated. Results that only share its
  keywords are set aside.
- **Gaps are graded by who states them, and only checked quotes count.** A gap is listed under
  "Open gaps" when two or more papers state it, each in words found in its own text. One paper's
  statement is listed apart as a lead. A point no paper states is listed as inferred: it is what
  the analysis did not find in the papers it read, and it is no longer worded or labelled as a
  reported limitation. A paper named without words from its text does not count as support.
- **Open gaps are tested against the solved list.** Each open point names the nearest solved
  aspect and what it needs that the solved one does not deliver, and the check reads the papers
  behind the solved list first. A point that a solved aspect already covers is ruled out.
- **Stronger checks.** The search for existing work matches any word, ranked by relevance, and
  widens whenever it finds fewer than ten candidates. It also reads the sub-problem's own papers
  and the map. A check that read fewer than eight papers, or got no search results, is marked as
  weak in the app and in the log.
- The scan reads up to ten recent papers per sub-problem in full (was six) and replaces a paper
  whose PDF cannot be had with the next newest one.

### Fixed

- **A heavy PDF can no longer freeze the app.** PDFs were parsed inside the app's own process,
  and the PDF library blocks everything else while it works: one paper with hundreds of large
  embedded images stopped the window and the server for good. Each PDF is now parsed in a
  process of its own, several at a time, with a three-minute limit. A PDF that runs out of time
  keeps its plain text, so it can still be read and searched, and the log names it. Pictures in
  image-heavy PDFs are blanked before parsing, which only the text is taken from anyway (one
  such paper went from over seven minutes to about one).
- When arXiv stops answering, searches no longer wait out one timeout after another: after three
  failures in a row arXiv is skipped for two minutes and the log says so.

## [0.2.1] - 2026-12-21

### Changed

- **Gaps are grounded and checked before they are shown.** The frontier scan used to judge what
  is open from the first lines of abstracts, which mostly say what earlier work lacked: the
  paper's motivation, and usually the thing it then solves. Now it:
  - fetches the newest key papers of each sub-problem and reads what their authors say is still
    open (limitations, failure cases, future work), skipping introductions and related work;
  - assesses the papers oldest first, with the way they judge each other in citations, so a
    limitation that a later paper fixed counts as solved;
  - labels every open point with its basis and quotes the paper where it states it, keeping a
    quote only when the words are really in the text;
  - searches for existing work on every open point, in the sub-field's vocabulary and a
    neighbouring one. Points already done are ruled out and listed with the paper that did them;
    points partly done are narrowed to what is left.

  A scan now takes several minutes instead of a few. Scans made before this version are marked
  as unchecked until you scan again.
- Light is now the default theme. Dark remains one click away and is remembered once chosen.
- A study's header is one compact row (title, stage, progress, actions) with the gap statement on
  a single line that opens on click, so the reading plan, notes and chat get the screen.
- Study, frontier and chat content use the window's width instead of a narrow centred column,
  with side margins that grow with the window.

## [0.2.0] - 2026-12-20

ResearchOS no longer writes research ideas for you. It finds where a field is open, then helps you
master the gap you choose.

### Added

- **Studies.** Pick an open aspect from the frontier scan (or type your own topic) and get a study
  workspace for it:
  - an **adaptive reading plan** built from a targeted search of that niche, screened against the
    gap and staged as foundations, core methods, recent advances, evaluation and context. The plan
    is as long as the niche needs, never more than 30 papers, and says why;
  - a **matrix** of the plan's papers that you can edit by hand, cell by cell;
  - **notes** per paper plus a synthesis, with optional AI drafts from the full text that never
    overwrite what you wrote;
  - a **tutor chat** grounded in the study's papers that explains a paper from its full text, with
    one-click "save to notes";
  - **Copy context for another assistant**: the gap, the sub-problem's measured state, the reading
    list, per-paper facts and your notes as one Markdown brief;
  - a **notebook export** (Markdown) and BibTeX.
- **Reader tier.** Reading full PDFs into the matrix now has its own model setting, with a cheap
  default for every provider, so a first run costs cents rather than dollars.
- **Device pairing.** An iPad joins by scanning a QR code or typing a one-time code shown on the
  computer. Each device gets its own token and can be removed individually.
- Hand-edited matrix rows, which later extraction runs leave untouched.
- After an update, new papers that belong in one of your studies are flagged for it.

### Changed

- The frontier scan stops after measuring sub-problems and their open aspects. It no longer
  generates gap claims or ideas, which also makes it cheaper.
- The four-digit-style PIN for iPad access is replaced by one-time pairing codes.

### Removed

- Automatically generated research gaps and their verification loop.
- The Intel macOS installer: the PDF libraries no longer ship Intel wheels. Intel Macs run from
  source.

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

[0.2.5]: https://github.com/Mohammed-Balkhair-hub/ResearchOS/releases/tag/v0.2.5
[0.2.4]: https://github.com/Mohammed-Balkhair-hub/ResearchOS/releases/tag/v0.2.4
[0.2.3]: https://github.com/Mohammed-Balkhair-hub/ResearchOS/releases/tag/v0.2.3
[0.2.2]: https://github.com/Mohammed-Balkhair-hub/ResearchOS/releases/tag/v0.2.2
[0.2.1]: https://github.com/Mohammed-Balkhair-hub/ResearchOS/releases/tag/v0.2.1
[0.2.0]: https://github.com/Mohammed-Balkhair-hub/ResearchOS/releases/tag/v0.2.0
[0.1.0]: https://github.com/Mohammed-Balkhair-hub/ResearchOS/releases/tag/v0.1.0
