<div align="center">

<img src="docs/assets/icon-512.png" width="96" alt="ResearchOS logo">

# ResearchOS

**Map a research field. Find what is actually open.**

A local-first research operating system: it maps the literature of a research direction, reads the papers into a comparison matrix, audits citations, measures which parts of the field are still open, and then helps you master the gap you choose.

[![CI](https://github.com/Mohammed-Balkhair-hub/ResearchOS/actions/workflows/ci.yml/badge.svg)](https://github.com/Mohammed-Balkhair-hub/ResearchOS/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Mohammed-Balkhair-hub/ResearchOS?color=F09021)](https://github.com/Mohammed-Balkhair-hub/ResearchOS/releases/latest)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-194F6B)](LICENSE)
![Platforms](https://img.shields.io/badge/platforms-macOS%20%7C%20Windows%20%7C%20iPad-00A6A6)

[**Download**](https://mohammed-balkhair-hub.github.io/ResearchOS/) · [Features](#features) · [Quick start](#quick-start) · [How it works](#how-it-works) · [Contributing](CONTRIBUTING.md)

<img src="docs/assets/tour/hero.webp" alt="A citation map of sixty-nine papers on sparse autoencoders, coloured by cluster, with critiquing and extending citations highlighted" width="900">

<p>
<img src="docs/assets/tour/gaps.webp" alt="The frontier view: a sub-problem with its open gaps, each with the quotation it was read from and the closest existing work" width="445">
<img src="docs/assets/tour/reader.webp" alt="The reading room: a PDF marked in three colours for three reading passes, with a highlighter, a pen and notes" width="445">
</p>

[**Take the tour: nine features, each with its screen**](https://mohammed-balkhair-hub.github.io/ResearchOS/#tour)

</div>

## Features

| | |
|---|---|
| **Citation map** | The key papers, the papers citing them, the references they share and the foundations the field keeps returning to, ranked by influence and grouped into clusters. |
| **Comparison matrix** | PDFs are parsed and read into a table: problem, method, datasets, metrics, results, limitations. Add your own question as a column and it is answered for every paper. |
| **Citation audit** | Finds the sentence in which one paper cites another and classifies the stance: supporting, critiquing, extending or mentioning. |
| **Grounded chat** | Questions answered from the papers you select, with numbered citations back to the exact passage and KaTeX-rendered mathematics. |
| **Frontier scan** | Splits the field into sub-problems, measures how settled each one is from its own literature, and lists what is solved and what is still open in each. Each gap reads as a title, a plain explanation and a level of openness, with its evidence one click away; the whole scan exports as one brief. |
| **Study a gap, a sub-problem or the field** | A study workspace at three levels: an adaptive reading plan, an editable matrix of those papers, a tutor that explains each paper from its full text, and notes. What you have read and noted follows a paper into every study that holds it. |
| **Reading room** | Open a paper's PDF and read it in three passes. The guide marks the passages for each pass in that pass's own colour, a tutor beside the page answers about the passage you point at, and you highlight, write with a pen and pin notes, with a mouse, a finger or an Apple Pencil. |
| **Zotero sync** | A study becomes a collection in your Zotero library, with your notes and the PDFs you marked. What you annotate in Zotero, on any device, comes back into the reading room. |
| **Hand-off** | One button collects the gap, the sub-field's state, the reading list, per-paper facts and your notes into a Markdown brief for any other assistant. |
| **Ideas on demand** | Ask for ideas on a gap, a sub-problem or a study. The gap is first read for its cause and for the same problem in other disciplines; five routes then propose, and each idea is searched for in the literature, read by a tough reviewer and revised once before it is shown. |
| **Stress-test an idea** | A hostile reviewer hunts for prior work, then lists fatal flaws, weaknesses with fixes, hard questions and the cheapest experiment that could kill the idea. It is told what the scan found next to the idea. |
| **Merge workspaces** | Make one new workspace from several: each paper once, the citation graphs joined and completed with the links between them, clustered again as a whole. The originals stay. |
| **One-click updates** | *Check for New Papers* merges what was published since the last run. Nothing already processed is searched, read or paid for again. |

Everything is stored on your machine. The only network calls go to the scholarly indexes (OpenAlex, arXiv, Semantic Scholar), to open-access PDF hosts, and to the AI provider you choose. There is no account and no telemetry.

## Download

Installers for **macOS** (Apple Silicon) and **Windows** are on the [download page](https://mohammed-balkhair-hub.github.io/ResearchOS/) and under [Releases](https://github.com/Mohammed-Balkhair-hub/ResearchOS/releases/latest).

The apps are not code-signed yet, so the operating system asks for confirmation on first launch:

- **macOS:** open the app once, then *System Settings → Privacy & Security → Open Anyway* (or run `xattr -dr com.apple.quarantine /Applications/ResearchOS.app`).
- **Windows:** on the SmartScreen prompt choose *More info → Run anyway*.

Intel Macs and Linux run it [from source](#quick-start).

### What you need

- **Nothing** to map a field: search, citation graph, ranking, clustering and PDF parsing work without any key.
- **An AI API key** for the matrix, stance verdicts, chat and ideas: Google Gemini, OpenAI, Anthropic or OpenRouter (Settings → AI provider).
- **Recommended, free:** an [OpenAlex API key](https://openalex.org/settings/api). Without one, requests share a small daily allowance per network address. A Semantic Scholar key adds search recall and ready-made citation sentences.

## Quick start

Run from source on macOS, Windows or Linux. Requires Python 3.11+ and Node.js 20+.

```bash
git clone https://github.com/Mohammed-Balkhair-hub/ResearchOS.git
cd ResearchOS
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
cd frontend && npm install && npm run build && cd ..
.venv/bin/python backend/main.py
```

Open <http://127.0.0.1:8787>. On Windows use `.venv\Scripts\python` and `.venv\Scripts\pip`.

For frontend development, keep the backend running and start `npm run dev` in `frontend/` (Vite on <http://localhost:5173>, proxying `/api` and `/ws`).

## How it works

```
direction ──► query plan ──► OpenAlex · arXiv · Semantic Scholar ──► dedup + rank fusion + velocity
                                                                          │
                                              lite tier: abstract triage ◄┘
                                                         │
seeds ──► citers of the seeds + references the seeds share + hubs the whole map cites ──► citation graph
                                                         │
                              PageRank · clusters (citations + bibliographic coupling)
                                                         │
          PDFs ──► Markdown ──► passage index ──► reader tier: matrix rows (+ your custom columns)
                                                         │
          citation sentences (full text / Semantic Scholar) ──► lite tier: stance verdicts
                                                         │
          frontier scan: sub-problems, maturity, open aspects ──► you pick a gap
                                                         │
          study: reading plan · matrix · tutor chat · notes ──► context brief for any assistant
```

### Typing a direction in plain language

OpenAlex and arXiv match every word of a query literally, so one misspelling or one filler word returns nothing. The direction you type is therefore never sent as-is. With an AI key, the lite tier rewrites it into clean keyword queries. Without one, [`query_builder.py`](backend/core/query_builder.py) does the same job offline:

- request wording is dropped ("for example", "all recent techniques", "trade-offs"), conservatively, so real subject terms such as "radiance fields" or "architecture search" survive;
- misspellings are corrected against the vocabulary of the literature itself: `sythesesi` → `synthesis`;
- the phrases that literature keeps repeating become extra queries;
- if strict matching still finds too little, the search widens to any-word matching, ranked by relevance;
- papers are ranked by how well they match the subject vocabulary first, so famous but off-topic work cannot lead.

### Searching for the whole topic, and only the topic

A direction has parts: a method, the object it is applied to, a setting. A search that drops one part returns the neighbouring field, and nothing in the result says so. With an AI key the direction is therefore read before it is searched ([`scope.py`](backend/core/scope.py)):

- **The reading.** The model splits the direction into two to four parts, lists the terms the literature uses for each, and names the neighbouring topics it will leave out. The code then checks the reading: a distinctive word of your direction that appears in no part was generalised away, and gets a part of its own.
- **Recall.** Every query names every required part, each time with different terms. A combined search then fetches the papers whose title or abstract uses a term from *every* part, the most cited and the newest, and reports how many such papers exist. The search repeats with the words the on-topic papers themselves use, and stops when a round adds under a tenth.
- **Precision.** Each abstract is judged part by part. A paper that misses a required part is adjacent, whatever its score or fame, and does not seed the map. Papers that cite the map enter only when they pass the same judgement.
- **The gap analysis stays inside the topic.** Most of a map is what the topic's papers cite, and that belongs to neighbouring fields. The frontier scan is told the reading and which papers were judged on topic. A sub-problem must be a line of work about every part, built from on-topic papers; one made only of background papers is left out. Each is sized and searched inside the topic: its own words, in papers that name every part.
- **The check.** *Scope* on the map shows the reading, the terms searched, how many papers name every part, how many were read and how many are on topic. If the reading is not what you meant, say what to include or leave out in the note under the topic when you make the workspace.

### Finding what is open: the frontier scan

A broad map only shows what its seed search surfaced, and an abstract mostly says what *earlier* work could not do, which is that paper's motivation and usually the thing it then solves. "Gaps" read off either are often already closed. The frontier scan ([`frontier.py`](backend/core/frontier.py)) goes deeper, one sub-problem at a time:

1. **Decompose** the map into 6–8 concrete sub-problems. Each one's search query is tied to the field by the word most of the map's papers share ("depth" for monocular depth estimation), so "metric scale" is searched and measured inside the field and not across all of science.
2. **Deep-dive** each one with its own targeted search and **measure its maturity** from the literature itself: how many papers match, how that number moves year by year, how old the line of work is, whether surveys exist. Stages: emerging, growing, maturing, saturated. Search results that share the sub-problem's keywords but are about another field are set aside.
3. **Read** the newest key papers of each sub-problem in full (up to ten per sub-problem) and pull out what their authors say is still open: limitations, failure cases, future work. This step uses no model; it skips introductions and related-work sections on purpose.
4. **Assess** what is solved and what is open, reading the papers oldest first together with the way they judge each other where one cites another. Every open point names its basis (a stated limitation, future work, an assumption all the papers share, a trade-off between branches, a setting nobody attempts) and, where a paper states it, quotes the paper. A quote is kept only if those words are really in the text, and that decides how a point is graded: **stated by several papers** (two or more, each in its own words), **stated by one paper** (a lead: other approaches may not share it), or **inferred** (no paper states it; the model did not find it in the papers it read, and the app says so). Each open point also names the nearest solved aspect and what it needs that the solved one does not deliver.
5. **Merge** open points that state the same bottleneck twice (once as a paper's future work and once as a trade-off, say) into one, keeping every paper, quote and label. Sharing a paper is not enough: two different limitations of one paper stay apart.
6. **Verify** every open point with a search for work that already does it, in the sub-field's vocabulary and in a neighbouring field's. Already done: ruled out and kept on record with the paper that did it. Partly done: narrowed to what is left. Only the rest are shown as gaps, each with what the check read. The check is shown the papers behind the scan's own "already solved" list first, so an open point has to survive them, and it also reads the sub-problem's own papers and the map, and a check that read fewer than eight papers or got no search results is marked as weak.
7. **Mark the frontier**: young, accelerating sub-problems whose open aspects survived. Saturated ones are never marked while anything else qualifies. The frontier's key papers are merged into the map.

The scan stops there on purpose. It does not write research ideas by itself: an idea produced from a broad overview sounds plausible and rarely survives contact with the literature. Its output is the list of open aspects. Each one can become a study, and you can ask for ideas on any of them (see *Ideas on demand* below).

### Reading the scan

A gap has to rest on its evidence, and the evidence is too much to take in at a glance. So the screen shows the conclusion and keeps the trail one click away ([`frontier_view.py`](backend/core/frontier_view.py)):

- **Three things per gap.** A short title, one or two plain sentences written for someone new to the field, and how open the gap still is. **Details** opens what was always there: the precise statement, who states it and in which words, the nearest solved work and what separates the two, what the check read and the closest papers.
- **Four levels**, read off the check the scan already stores, so they need no further judgement: *wide open* (the check read enough papers and none does even part of it), *open, others are close* (papers do part of it; read those first), *partly solved* (the check narrowed the gap to what is left) and *not verified* (the check read too few papers to say).
- **Plain words are written last.** One model call per sub-problem restates the finished gaps and is told to add nothing to them. The scan never reads the result back, a gap the model skips is shown in its precise wording, and a summary is dropped when a re-check rewords its gap. *Write plain summaries* adds them to a stored scan without running any part of it again.
- **The field in one minute.** At the top of the screen: what the field is after, its main lines of attack, what is largely settled and where the activity is, written from the scan in one model call. It comes with plain definitions of the terms the gaps use; a term the model defines that does not occur in the scan is left out, and defined terms are marked where the gaps use them.
- **Export.** *Export* on the Frontier screen assembles the field brief, every sub-problem, what is solved in it, each gap with its level and evidence, and what the check ruled out into one Markdown brief for another assistant, compact or full. It says how the gaps were found and that "open" means "not found in that search".

### Studying a gap, a sub-problem or the whole field

A study is made at one of three levels ([`study.py`](backend/core/study.py)):

- **A gap.** Choose an open aspect in the Frontier section, or type your own topic. The plan is a targeted search of that niche.
- **A sub-problem.** *Study this sub-problem* covers all of its open problems. The plan favours the papers that changed the sub-problem's direction, the ones that define its gaps and the fastest-moving recent lines, over covering every method.
- **The whole field.** *Study the whole field* tells the field's story: the papers that changed it (in the order the ideas arrived, each with what changed because of it), the main lines of work today, and where it is open and moving. It is not searched for like a gap. Its candidates are what the map's own papers build on, the most built-upon paper of each cluster, the scan's key papers and the papers behind its gaps, recent fast-rising work, and surveys, each offered to the planner with the reason it is a candidate. Scan the frontier first for the best plan.

Whatever the level, a study gives you:

- **Reading plan.** A targeted search of that niche (queries written for the gap, the last eighteen months, the references the closest papers share, the new papers citing them), screened against the gap and curated into stages: foundations, core methods and state of the art, recent advances, evaluation, context. There is no target length: a narrow niche may get eight papers and a rich one twenty-five, never more than 30, and the plan says why. Rebuilding a plan keeps your notes, your reading status and the papers you added by hand.
- **Matrix.** The plan's papers are read into the comparison matrix on the cheap reader tier. Every cell can be edited by hand; edited rows are never overwritten.
- **Tutor chat.** Grounded in the study's papers, with its own conversation. Asked about one paper, it reads that paper's full text in order rather than keyword-matched passages. Any answer can be saved into your notes.
- **Read once, read everywhere.** Whether you have read a paper, and your notes on it, belong to the paper and not to one plan. A paper that comes onto a new plan already read in another study, in any workspace, arrives marked as read with its notes, and a change in one study shows in the others. Each paper says which other studies hold it. Libraries from before this are converted once: the furthest status counts, and notes written in different studies are joined under the study they came from.
- **Notes.** One note per paper plus a synthesis, all in one place. *Draft notes with AI* writes a scaffold from the full text and appends it below what you wrote.
- **Hand-off.** *Copy context for another assistant* assembles the gap, the sub-problem's measured state, the reading list, the extracted facts for each paper, your notes and the disagreements between the papers into one Markdown brief. The notebook export gives the same material organised for reading.

### Reading a paper: three passes, a pen and a tutor

**Study** on a reading plan, or **Read and annotate** in the paper inspector, opens the paper's PDF in the reading room ([`reader.py`](backend/core/reader.py)).

- **Three passes, three fixed colours.** Reading a paper once from start to end is slow and little of it stays. The guide follows S. Keshav's three-pass method. *Pass 1, skim* (yellow): the problem, the claims, the headline result and the conclusion, with a short card on what kind of paper it is. *Pass 2, understand* (green): the key steps of the method, definitions, the experimental setup, the results that carry the claims, and the figures worth studying. *Pass 3, question* (red): assumptions, admitted limitations, places where the evidence is thinner than the claim, and what is left open. A colour always means the same pass. Each pass lists its marks, says how long to give it, and ends with questions you should be able to answer; the tutor can check you on them.
- **Every mark is a passage that is really there.** *Mark this paper for me* is one request to the workhorse model. It answers with quotations, and each one is looked up in the PDF's own text, whatever the line breaks and hyphens did to it. A quotation that cannot be found is dropped, never placed by guesswork, and the guide says how many were. Opened from a study, the marks lean towards the gap you are studying. The reference list is never marked.
- **A tutor beside the page.** Select a passage and choose *Ask*, or type a question. The tutor has the whole paper, knows which page is in front of you and which passage you pointed at, and cites pages; a page number in an answer turns the PDF to that page. Answers can be saved to your notes. This conversation belongs to the paper and is separate from the study's.
- **Your own marks.** Highlight text (blue, purple or orange, never a pass colour), write and draw with a pen in three widths, use a wide see-through marker over figures and equations, erase strokes, and pin notes to the page. Undo and redo work on all of it. Your highlights can be added to the paper's notes in one step.
- **Touch and Apple Pencil.** With a pencil, the pencil uses the tool and your finger scrolls and pinches to zoom. Without one, a finger uses the tool and the hand tool scrolls. Only the pages near the screen are drawn, so a long paper stays light on a tablet.
- **The marks go with the paper.** Like reading status and notes, the guide, your marks and the pass you have reached belong to the paper and show wherever it is opened, in any study or workspace. *Download the PDF with my marks* writes them into the file as standard annotations, so Zotero, Preview, GoodNotes or Acrobat show the same highlights, strokes and notes.
- **No PDF yet?** The reading room fetches an open copy on the spot, or takes a file you attach.

### Keeping a study in step with Zotero

*Sync with Zotero*, in a study's menu, works in both directions ([`zotero.py`](backend/core/zotero.py)). It needs a key you make at zotero.org (Settings → API Keys, with library, notes and write access under Personal Library) and paste into ResearchOS Settings. The key stays on your computer and is sent only to zotero.org.

- **Out.** The study becomes a collection and each paper on its plan an item in it, tagged with its section of the plan and whether you have read it. A paper your library already has, by DOI or by title, is matched and not copied. Your notes on a paper go under it as a note, and the study's synthesis goes into the collection. With *Send the PDFs* on, each PDF goes under its item with the guide's marks and yours written into it, so Zotero shows them.
- **Back.** What you highlight, underline, write with the pen or pin as a note in Zotero on that PDF comes back and shows in the reading room, where the tutor can be asked about it. It is fetched when you sync and when you open the paper.
- **A mark is changed where it was made.** Marks made in ResearchOS are changed in ResearchOS; marks made in Zotero are changed in Zotero. Nothing has two homes, so the two never overwrite each other.
- **Your library stays yours.** Once an item is in Zotero its title, authors and other details are never rewritten from here, and your own tags and collections are kept. Removing a paper from a plan or deleting a study removes nothing in Zotero. A second sync only sends what changed.
- **Storage.** PDFs use your Zotero storage (300 MB on a free account); the dialog says how much a sync will send. When storage is full the PDFs stay behind and everything else is still synced.

### Watching a gap while you work on it

A scan answers "what is open in this field?". Once you have picked a gap, the question becomes "has anything happened to mine?", and a study answers it without repeating the scan ([`watch.py`](backend/core/watch.py)):

- **Status line.** Under the gap, the study shows where it stands (still open, narrowed, addressed), what it rests on (how many papers state it, or that it was inferred) and when it was last checked for new work.
- **Check now.** Searches the gap's own queries on OpenAlex and arXiv for papers published since the last check, minus thirty days because indexes list a paper late. It drops what the study has already judged or already has on its reading plan, then reads up to 24 new abstracts against the gap in one model call: does the paper *solve* the gap, *narrow* it, is it *relevant* reading, or is it unrelated. About a minute. No paper is read twice.
- **Check daily.** A switch per study. While the app is open, a study that has it on is checked once a day; a check that could not reach any index is tried again an hour later. It starts quietly and reports in the study.
- **Updates.** The findings, grouped by what they mean for the gap, each with one sentence on what the paper does. You add a paper to the reading plan, dismiss it, or confirm that it narrows or closes the gap. New papers that *Check for New Papers* matches to a study, and verdicts from a re-check of the frontier scan on the gap the study was started from, land on the same list.
- **Nothing changes the gap but you.** A finding is a proposal ("possibly addressed, review"). The status changes only when you confirm it, the paper is kept as the reason, and you can put the gap back to open. The context brief and the notebook export carry the status.

A check is as good as the search behind it: it matches words, so a paper that solves the gap in another community's vocabulary can be missed, and it reads abstracts, not full texts. Treat "nothing new" as "nothing found".

### Ideas on demand

Nothing proposes ideas by default. You ask for them on a gap, on a sub-problem (its strongest gaps) or inside a study, and say what you can run: experiments on GPUs, or nothing beyond a laptop. Then ([`ideas.py`](backend/core/ideas.py)):

1. **Read the gap.** Before anything is proposed, one call to the Ideas model works out why the gap exists (what in the way current methods compute things makes them fail), the wider problem it is an instance of, the same problem with none of the field's words, the beliefs the whole line of work shares, and problems with the same structure in other disciplines together with the way those disciplines solve them. Each analogue is then looked up, and comes with a well-cited paper from its discipline when one is found that really matches. This reading is shown with the ideas.
2. **Sparks.** Gathered without a model and numbered so an idea can say what it rests on: how the niche's key papers work; where they criticise each other, in the citing paper's own sentence; the results they report on the same data; one method from each other community of the map; what other sub-problems have solved. Three research moves from a fixed deck are offered as angles, a different three each time you ask. Inside a study your own notes are added. Ideas already proposed for the gap are listed as taken, so asking again goes somewhere else.
3. **Propose, along five routes.** Five focused calls instead of one broad one, each with its own move: *make the gap disappear* by posing the problem differently; *carry a mechanism over* from an analogue, with what maps to what and where the analogy breaks; *drop a belief* every key paper shares; *collapse a trade-off* between two lines of work; *replace a heuristic by something derived*, with the exact claim. Every idea must say in one sentence what it holds to be wrong or unnecessary in the current line of work, must not be a patch (a system the gap names with a module added), and must change how something is computed, learned or proven: a benchmark or an audit is not proposed.
4. **Search.** Each candidate is looked for the way a gap is checked. The papers the gap itself was read off are where an idea starts, so the search is told they are its baseline: only work that already contains the idea's distinguishing mechanism counts as close. Already done: dropped, and listed with the paper. A search that read fewer than six papers is marked as weak.
5. **Review.** One tough reviewer reads the surviving candidates side by side, each with what its search found, names the strongest objection to each and what kind it is, says whether the idea is a patch on an existing system, and ranks them: a new way to pose the problem or one clear mechanism before a careful patch, simple before elaborate. An idea with a fatal objection, or one that only evaluates, is dropped with the reason.
6. **Revise.** A candidate whose mechanism would not work as described, or could not be tested, changes its core once and is searched for again. It may change or remove a part but not add one. An objection about novelty is not revised at all: answering "this is close to X" by adding parts to look different is how ideas turn into patches, so such an idea keeps its objection, is marked, and comes last.

At most three ideas are shown. Each carries its insight, where it came from (another discipline, a belief of the field it drops, a disagreement, another community), the reviewer's objection and what was changed, the search behind it, the first test and what would kill it. Without a GPU, the first test is a derivation, a closed form or a check that runs on a laptop.

Steps 1, 4, 5 and 6 are shaped by what the first real runs showed: ideas resting almost only on the gap's own two or three papers, every idea revised into something more complicated, and "others are close" attached to ideas whose only close work was the papers they set out to improve.

This costs more than a single call: one call to the Ideas model to read the gap, five to propose, one to review, up to three to revise, plus one Gap-analysis call per candidate, and it takes several minutes. It is also one reviewer's reading, from abstracts: an idea that survives is a starting point that has been looked for and attacked once, not a paper.

**Stress-test** on an idea runs the full adversarial review on it, with its own deeper search. That reviewer, for a proposed idea or one you type yourself, is told what the scan established next to it (the gaps it is closest to, what is solved there, what the check ruled out) and reads the papers behind those verdicts as prior work, so an idea that repeats a ruled-out gap is not left to the luck of one search.

### Merging workspaces

Two maps of neighbouring fields usually share papers and cite across each other. *Merge workspaces* in the sidebar makes one new workspace from any number of them and leaves the ones you merge as they are ([`merge.py`](backend/core/merge.py)). The dialog first shows what you would get: how many papers, and how many of them are in more than one source.

- **Each paper once.** The library keeps one record per paper however many workspaces hold it, and knows a paper by DOI, arXiv id, OpenAlex id or its full title, so a paper that several sources hold is simply counted once.
- **What you did comes along.** A paper is starred if it was starred anywhere, hidden only if it was hidden everywhere, and its notes are joined. Matrix rows come too: a row you edited by hand wins, then one read from the full text, then the newest, with every source's custom columns.
- **The graphs are joined, then completed.** Every citation link of the sources is kept with its audited stance and citing sentence; where two sources audited the same link, the more confident verdict stays. Links *between* the sources' papers, which no single map could hold, are then derived from the reference lists, and ranking and clusters are computed afresh for the whole.
- **It is searched like one field made of several.** The merged workspace remembers what each source had already searched and judged, so a later *Check for New Papers* pays for nothing twice, and it carries the field word of each source, so a frontier scan searches inside all of its fields.
- **Not carried over:** frontier scans, studies, ideas and chats. They were made for one map and stay with it. Scan the merged workspace again.

A merged map of more than 400 papers still works, but it can be slow to draw, and a later update adds new matches without growing it further through citations.

### The incremental update

*Check for New Papers* runs the same stages restricted to what is new:

- searches only for work published after the last run (minus an overlap for indexing lag) and asks which new papers cite your map;
- skips, **before any paid call**, every paper already triaged (kept or rejected), every PDF already parsed, every matrix row already extracted and every citation already audited;
- answers any repeated model request from a local response cache at zero cost;
- never re-partitions the map: existing papers keep their cluster, colour and label, and newcomers join the cluster they cite;
- ends with a **Delta Impact** report: new papers that critique work in your map, newly retracted papers, high-impact arrivals, emerging clusters, and new papers that belong in one of your studies.

## Models, tiers and cost

Each kind of work has its own model ID (Settings → Models). Any model ID can be typed into any field; once a key is saved the fields suggest the provider's live model list, and **Test** confirms a model works in one call.

| Setting | Used for | Volume |
|---|---|---|
| Lite | query expansion, abstract triage, cluster names, stance verdicts | many small calls |
| Reader | every full PDF → comparison matrix | the most tokens of any setting; cheap by default |
| Workhorse | reading-plan curation, note drafts, plain summaries of gaps, the field brief | one call per plan, paper or sub-problem |
| Chat | the grounded chat and the study tutor | one call per message |
| Gap analysis | what is solved and open in each sub-problem, the check on every gap, on every proposed idea and on new papers for a study | about a hundred calls per frontier scan |
| Ideas | sub-problem decomposition, reading a gap and proposing ideas along five routes, reviewing and revising them, the stress-test review | few, large: about ten per request for ideas |

Chat and Gap analysis are separate from Ideas on purpose: you can put your strongest model on the few calls that propose ideas, a strong one on gap analysis, and a modest one on chat, where cost follows how much you talk to it. A heavy model on Gap analysis raises the cost of a scan the most, because that is where a scan makes most of its calls. Settings saved before these two existed keep the models their tasks were using (Chat the Ideas model, Gap analysis the Workhorse model), so upgrading changes nothing until you choose.

Every call is logged with its tokens and estimated cost (sidebar → Spend), and a per-run **budget** stops a job before it exceeds the amount you set. Reading full papers is the largest share of a run, which is why the Reader tier defaults to a cheap model for every provider: a first map costs cents. Put a stronger model there only if you find the extracted facts unreliable.

Default model presets live in `PRESETS` in [`backend/core/config.py`](backend/core/config.py), next to the price table used for cost estimates.

## Where your data lives

| OS | Folder |
|---|---|
| macOS | `~/Library/Application Support/ResearchOS` |
| Windows | `%LOCALAPPDATA%\ResearchOS` |
| Linux | `~/.local/share/ResearchOS` |

It holds `researchos.sqlite3`, `settings.json`, `pdfs/`, `markdown/` and `graphs/*.graphml`. Set `RESEARCHOS_DATA_DIR` to use another location. API keys are stored in `settings.json` (file mode 0600 on macOS and Linux) and are never sent to the browser unmasked.

## iPad

The iPad is a client of the app running on your Mac or PC.

1. On the computer: Settings → **iPad access** → turn it on → **Restart to apply**. The server now listens on your network and shows a QR code and a one-time code.
2. On the iPad (same Wi-Fi, or the same Tailscale network): scan the QR code with the camera, or open the address shown and type the code.
3. Share → **Add to Home Screen** for a full-screen app icon.

Each code works once and expires after ten minutes. Every device gets its own token, and you can remove a device at any time from the same Settings section; only the computer itself can see codes or manage devices. Over plain `http://` on a LAN, Safari installs the Home Screen app but does not run the service worker; for the full offline-capable PWA serve it over HTTPS, for example `tailscale serve --bg 8787`.

A Capacitor configuration for a native iPadOS wrapper is included in [`frontend/capacitor.config.ts`](frontend/capacitor.config.ts). It is configured but has not been built or tested yet.

## Building the desktop apps

```bash
packaging/build_mac.sh                 # dist/ResearchOS.app and dist/ResearchOS.dmg (this Mac's architecture)
packaging/build_mac.sh --arch x86_64   # Intel: only if your Python can install PyMuPDF for x86_64 (no official installer is published)
```

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build_win.ps1 -Zip
```

Both bundle the Python backend and the built frontend with PyInstaller; [`packaging/launcher.py`](packaging/launcher.py) picks a free local port, starts the server and opens it in a native window (pywebview). `--headless` serves without a window and `--selfcheck` prints the bundled component versions. Release builds are produced by [GitHub Actions](.github/workflows/release.yml) when a `v*` tag is pushed.

## Tests

```bash
.venv/bin/pip install -r backend/requirements-dev.txt
.venv/bin/python -m pytest backend/tests -q
```

The suite is offline: no network, no API keys. It covers identifier cleaning and deduplication, query interpretation, PageRank, citation-sentence extraction, chunking and full-text search, settings masking, structured-output retry with caching and billing, the budget guard, a full build → update → update cycle that proves repeat runs make no paid calls, the frontier scan, the levels, plain summaries, field brief and export of its gaps, ideas on demand (the reading of the gap, sparks, the five routes, the search, the review and the revision), study plans at the three levels, the reading record shared across studies and its one-time conversion and the context the stress test is given, a study from reading plan to context brief, the gap watch and the decisions on its findings, merging workspaces, device pairing, and the HTTP access guard. `test_providers.py` points the real Gemini, OpenAI and Anthropic SDKs at a local mock of each vendor's API.

## Repository layout

```
backend/
  main.py                 FastAPI app: REST, WebSocket progress, SSE chat, static frontend, LAN guard
  core/
    config.py             data paths, settings, provider presets, price table
    schemas.py            Pydantic v2 models: paper records, API models, LLM output schemas
    db.py                 thread-safe SQLite, alias-based dedup, FTS5 passage index, cost meter, GraphML export
    llm_client.py         Gemini / OpenAI / Anthropic / OpenRouter: tiers, JSON validation, cache, cost, budget
    discovery.py          source clients, rank fusion, velocity ranking, triage
    query_builder.py      plain-language direction → search queries
    scope.py              the direction read into parts before it is searched
    graph_auditor.py      graph expansion, PageRank, clustering, citation sentences, stance audit
    pdf_extractor.py      PDF download, Markdown, chunking, matrix extraction
    pdf_worker.py         parses one PDF in a child process, so a slow PDF cannot block the app
    frontier.py           sub-problems, maturity, open aspects grounded in full text and checked by search
    frontier_view.py      what a reader sees of a scan: each gap's level, title and plain words, the field brief, the export
    ideas.py              ideas on demand: the gap read for its cause, sparks, five routes, the search, the review, one revision
    merge.py              several workspaces into one new one: papers once, links joined and completed
    reader.py             the reading room: where each word of a PDF sits, the three-pass guide, the tutor beside the page, annotated export
    study.py              reading plans, note drafts, context brief and notebook export
    zotero.py             a study as a Zotero collection, notes and marked PDFs out, Zotero's annotations back
    watch.py              per-study check for new work on its gap, the findings list, the gap's status
    synthesis_agents.py   grounded chat and tutor, adversarial critique, live prior-work search
    pairing.py            one-time codes and per-device tokens for iPad access
    pipeline.py           build / update / extract / audit / gaps / recheck / explain / ideas / merge / critique / study jobs, Delta Impact report
  tests/
frontend/
  src/api/client.ts       typed REST + WebSocket + SSE client (the frontend/backend contract)
  src/components/         graph, matrix, chat, frontier and studies, paper inspector, settings
packaging/                PyInstaller spec, launcher, macOS and Windows build scripts
docs/                     the download page (GitHub Pages)
```

## Limits worth knowing

- Paywalled papers have no PDF to fetch. They get an abstract-level matrix row, marked as such, until you attach the PDF yourself in the paper inspector.
- The stance audit only covers citations whose sentences could be found: the citing paper must be parsed, or Semantic Scholar must have contexts for it.
- Long papers are trimmed to about 80,000 characters (start and end) for matrix extraction; the log says how many were trimmed.
- Scanned PDFs without a text layer are skipped. OCR is off by design.
- arXiv allows one request every three seconds, so a reading plan takes a few minutes and a frontier scan, which also fetches papers and checks every open point, several.
- When a paper index refuses or stops answering during a scan (OpenAlex's free daily allowance runs out quickly without a key), the checks can only read papers the scan already had. The Frontier screen says so at the top and offers **Re-check gaps**, which runs only the checks again and keeps the scan.
- The check on a gap can only rule out what a keyword search finds. A gap marked "still open" means nothing among the papers screened does it, not that nothing exists. Points that rest on the whole set of papers (a shared assumption, an unexplored setting) are the model's reading of that set and deserve the most scrutiny.
- The reading room's guide reads up to the reference list, so appendices are not marked, and a very long paper is marked only in its first part. A scanned PDF can be read and drawn on but has no text to highlight or mark. The pen draws strokes of one width each; it does not vary with pressure.
- Marks made in ResearchOS are written into the PDF only when you download it. Annotations already inside a PDF are shown as part of the page and cannot be edited.
- Zotero sync runs when you ask for it and when you open a paper; Zotero cannot notify the app. Notes travel one way, to Zotero. Annotate the file named “PDF (ResearchOS)”: annotations on another copy of the paper in your library are not brought back. Do not use Zotero's *Import Annotations* on these PDFs, or the marks made here are copied into Zotero's own.
- No search finds everything. *Scope* says how many papers name every part of the topic and how many of them were read; a paper that describes the topic in words nobody else uses, or that no index lists, is still missed. Maps made before this, or without an AI key, are searched by keywords only.
- Model output is not ground truth. The app shows its evidence (quotes, queries, papers read) so that you can check it.

## Citing

If ResearchOS is useful in your research, see [`CITATION.cff`](CITATION.cff) or use GitHub's *Cite this repository* button.

## License

ResearchOS is developed by [Mohammed Balkhair](https://github.com/Mohammed-Balkhair-hub) and released under the [GNU Affero General Public License v3.0](LICENSE). The desktop apps bundle [PyMuPDF](https://pymupdf.io), which is distributed under the same licence.
