# Field Manual: the web app

A static site that turns this repo into a learning platform. Theme: **Blueprint × Transit** (white paper by default, with a toggle to blue paper).

The markdown stays the source of truth. The build reads:

- `topics/*/README.md`: one lesson page per topic. A new folder `topics/NN-name/README.md` appears on the route map automatically.
- `app/README.md`: the Snip lab page.
- `README.md`: the home page, under the route board.

## What the build does with the markdown

| In the README | On the site |
|---|---|
| `# NN. Title: subtitle` | Sheet title block, with read time, lab, revision (last commit date) and status |
| The first `>` quote under the title | The lead paragraph |
| Numbered `## N. Section` headings | Stops on the lesson progress line (the markdown table of contents is dropped) |
| `> **Label:** text` | A `NOTE n · LABEL` callout (`Interview line` gets its own style) |
| Bold questions in section 5 (`**Q1. "..."**` or `**"..."**`) | `TICKET CHECK` cards with a reveal-answer toggle |
| ` ```mermaid ` blocks | Numbered figures (`FIG. 09-A`), themed to the paper colour |
| Links to other topics or `app/README.md` | Links inside the site; links to other repo files go to GitHub |

A topic counts as **issued** (filled station) once it has real content; the one-line "Planned." stubs show as **drafting** (hollow station).

Which line a topic sits on (Foundations, Data, Production) and its short name on the map are set in [`site.config.json`](site.config.json). Topics not listed there go on the Production line.

## AI assistant

When the build has `AI_WORKER_URL` set, every page gets the AI assistant (Explain with AI, Explain selection, Ask AI chat), themed to the paper. Without it the assistant is left out. Setup and the Worker are in [`../ai-worker/README.md`](../ai-worker/README.md).

## Run it locally

```bash
cd web
npm install
npm run build                       # writes web/dist (AI_WORKER_URL=... npm run build to include the assistant)
python3 -m http.server 4173 -d dist # open http://localhost:4173
```

## Deploy

`.github/workflows/pages.yml` builds and publishes to GitHub Pages on every push to `main` that touches the content or the site. One-time setup: in the repo's **Settings → Pages**, set **Source** to **GitHub Actions**.
