# AI assistant: the Cloudflare Worker

The Field Manual site has an AI assistant: an **Explain with AI** button under each page title, an **Explain selection** bubble when you highlight text, and a floating **Ask AI** chat that answers with the current page as context.

It comes from the [ai-assistant-kit](https://github.com/anujkumarpateldev/dsa-handbook/tree/main/ai-assistant-kit) in the DSA Handbook repo:

| File | What it is |
|---|---|
| `web/assets/ai-assistant.js` | The chat widget, copied from the kit unchanged. Restyled for the blueprint theme in `web/assets/site.css`. |
| `ai-worker/worker.js` | The Worker, copied from the kit. Only the **CONFIG** block is changed, for this site. |
| `ai-worker/wrangler.toml.example` | Optional CLI deploy config for this site. |
| `ai-worker/test/` | The kit's unit tests (`node --test ai-worker/test/*.test.js`), run in the Pages workflow. |

## How it is switched on

The site build (`web/build.mjs`) adds the widget to every page only when the `AI_WORKER_URL` build variable is set. The Pages workflow passes it from the repository variable **`AI_WORKER_URL`** (and optional **`TURNSTILE_SITE_KEY`**). These are public values, so they are **variables, not secrets**. The DeepSeek key lives only in the Worker as the secret `DEEPSEEK_API_KEY`, never in this repo.

## Worker settings this site needs

These are already filled in `worker.js`. If your Worker was set up with dashboard **Text** variables, those win over the file, so they must match:

| Setting | Value |
|---|---|
| `ALLOWED_ORIGINS` | `https://anujkumarpateldev.github.io` |
| `SITE_ORIGIN` | `https://anujkumarpateldev.github.io` |
| `SITE_BASE_PATH` | `/systemdesign/` |
| `CONTENT_SELECTOR` | `main` |
| `SITE_NAME` | `System Design Field Manual` |

`SITE_BASE_PATH` is per site, so this site needs **its own Worker**: the DSA Handbook's Worker only accepts DSA Handbook pages and answers "Unknown page." here.

## Setup or update

1. Cloudflare: **Workers & Pages**, open this site's Worker (or **Create > Hello World**, for example `systemdesign-ai`), **Edit code**, paste `ai-worker/worker.js`, **Deploy**.
2. **Settings > Variables and Secrets**: a **Secret** `DEEPSEEK_API_KEY` with a DeepSeek key for this site only (keep a small prepaid balance).
3. Optional: rate-limit bindings `RATE_LIMIT_IP` (10 / 60 s) and `RATE_LIMIT_GLOBAL` (60 / 60 s), and Turnstile (`TURNSTILE_SECRET` on the Worker, `TURNSTILE_SITE_KEY` repo variable).
4. GitHub: **Settings > Secrets and variables > Actions > Variables**, `AI_WORKER_URL` = the Worker URL, no `/chat`. Then re-run the **Deploy study site** workflow.
5. Check: opening `<worker URL>/chat` in a browser shows `{"error":"Origin not allowed."}`. Then open a topic and click **Explain with AI**.

## Known limit

The Worker passes the first 24,000 characters of a page to the model (a kit limit). Long topics are about 50,000 to 90,000 characters, so **Explain with AI** and the chat see roughly the first sections of a page. **Explain selection** always works, anywhere on the page, because the highlighted text is sent with the question.
