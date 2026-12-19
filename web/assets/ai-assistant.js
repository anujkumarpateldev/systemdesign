/*!
 * AI page assistant: "Explain with AI", "Explain selection" and an on-page
 * chat that answers with the current page as context.
 *
 * Drop-in for any static site (GitHub Pages, plain HTML, Astro, Jekyll,
 * Hugo, Vite/React builds...). It talks only to your Cloudflare Worker
 * (worker.js in the same kit), which holds the AI API key.
 * Kit and setup guide: ai-assistant-kit/ in
 * https://github.com/anujkumarpateldev/dsa-handbook
 *
 * Usage (put it at the end of <body>):
 *
 *   <script src="ai-assistant.js" defer
 *     data-worker="https://my-ai.<you>.workers.dev"
 *     data-content="main"
 *     data-title="h1"
 *     data-name="AI assistant"
 *     data-turnstile=""></script>
 *
 *   data-worker     Required. Your Worker URL (public, not a secret).
 *   data-content    CSS selector of the page's main text. Default "main".
 *                   Must match CONTENT_SELECTOR in the Worker.
 *   data-title      Where to add the "Explain with AI" button (after this
 *                   element inside the content, else in the page). Default
 *                   "h1". Use "none" to skip it, for example if you place your
 *                   own button with the attribute data-ai-explain.
 *   data-name       Title of the chat panel. Default "AI assistant".
 *   data-turnstile  Optional Cloudflare Turnstile site key.
 *
 * Colours can be themed with CSS variables on `ai-page-assistant`
 * (--aia-accent, --aia-bg, --aia-text ...); see the STYLES block below.
 */
(() => {
  if (customElements.get('ai-page-assistant')) return;

  const script = document.currentScript;
  const cfg = {
    worker: ((script && script.dataset.worker) || '').replace(/\/$/, ''),
    content: (script && script.dataset.content) || 'main',
    title: (script && script.dataset.title) || 'h1',
    name: (script && script.dataset.name) || 'AI assistant',
    turnstile: (script && script.dataset.turnstile) || '',
  };
  if (!cfg.worker) {
    console.warn('[ai-assistant] data-worker is missing, so the assistant is off.');
    return;
  }

  const MAX_SELECTION = 2000;
  const UI_KEY = 'ai-assistant-ui'; // panel position and minimized state
  const EDGE = 8; // keep the panel this many px inside the window
  const isSmallScreen = () => window.matchMedia('(max-width: 40rem)').matches;

  const STYLES = `
:where(ai-page-assistant) {
  --aia-accent: #4f46e5;
  --aia-accent-soft: #e0e7ff;
  --aia-on-accent: #fff;
  --aia-bg: #fff;
  --aia-bg-alt: #f6f6f8;
  --aia-text: #1f2330;
  --aia-muted: #6b7080;
  --aia-border: #d9dbe3;
  --aia-bubble: #eef0f4;
  --aia-code-bg: #f3f4f7;
  --aia-error: #c0262d;
  --aia-shadow: 0 10px 30px rgba(0, 0, 0, 0.18);
  --aia-font: inherit;
}
@media (prefers-color-scheme: dark) {
  :where(ai-page-assistant) {
    --aia-accent: #8b93ff; --aia-accent-soft: #2b2f5c; --aia-on-accent: #0d0f1a;
    --aia-bg: #17181d; --aia-bg-alt: #1f2027; --aia-text: #eceef4; --aia-muted: #9aa0b0;
    --aia-border: #353844; --aia-bubble: #262832; --aia-code-bg: #0f1014; --aia-error: #ff7b7b;
  }
}
:where([data-theme='light']) :where(ai-page-assistant) {
  --aia-accent: #4f46e5; --aia-accent-soft: #e0e7ff; --aia-on-accent: #fff;
  --aia-bg: #fff; --aia-bg-alt: #f6f6f8; --aia-text: #1f2330; --aia-muted: #6b7080;
  --aia-border: #d9dbe3; --aia-bubble: #eef0f4; --aia-code-bg: #f3f4f7; --aia-error: #c0262d;
}
:where([data-theme='dark']) :where(ai-page-assistant) {
  --aia-accent: #8b93ff; --aia-accent-soft: #2b2f5c; --aia-on-accent: #0d0f1a;
  --aia-bg: #17181d; --aia-bg-alt: #1f2027; --aia-text: #eceef4; --aia-muted: #9aa0b0;
  --aia-border: #353844; --aia-bubble: #262832; --aia-code-bg: #0f1014; --aia-error: #ff7b7b;
}
ai-page-assistant, .aia-explain-row { font-family: var(--aia-font); }
ai-page-assistant [hidden] { display: none !important; }
ai-page-assistant button { font: inherit; }
.aia-explain-row { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem .75rem; margin: .75rem 0 1rem; }
.aia-explain-page {
  display: inline-flex; align-items: center; gap: .4em; padding: .35rem .85rem;
  border: 1px solid var(--aia-accent, #4f46e5); border-radius: 999px;
  background: var(--aia-accent-soft, #e0e7ff); color: var(--aia-text, inherit);
  font: inherit; font-size: .875rem; cursor: pointer;
}
.aia-explain-page:hover { background: var(--aia-accent, #4f46e5); color: var(--aia-on-accent, #fff); }
.aia-hint { font-size: .75rem; opacity: .7; }
ai-page-assistant .aia-fab {
  position: fixed; right: 1.25rem; bottom: 1.25rem; z-index: 2147483000;
  display: inline-flex; align-items: center; gap: .4em; padding: .6rem 1rem; border: none; border-radius: 999px;
  background: var(--aia-accent); color: var(--aia-on-accent); font-weight: 600; box-shadow: var(--aia-shadow); cursor: pointer;
}
ai-page-assistant .aia-selection-btn {
  position: fixed; z-index: 2147483001; padding: .3rem .7rem; border: 1px solid var(--aia-accent); border-radius: 999px;
  background: var(--aia-bg); color: var(--aia-text); font-size: .75rem; box-shadow: var(--aia-shadow); cursor: pointer;
}
ai-page-assistant .aia-panel {
  position: fixed; right: 1.25rem; bottom: 1.25rem; z-index: 2147483000; display: flex; flex-direction: column;
  width: min(26rem, calc(100vw - 2.5rem)); height: min(36rem, calc(100vh - 6rem));
  border: 1px solid var(--aia-border); border-radius: .75rem; background: var(--aia-bg); color: var(--aia-text);
  box-shadow: var(--aia-shadow); font-size: .875rem; line-height: 1.5; overflow: hidden; text-align: left;
}
@media (max-width: 40rem) {
  ai-page-assistant .aia-panel { right: 0; bottom: 0; width: 100vw; height: 80vh; border-radius: .75rem .75rem 0 0; }
  ai-page-assistant .aia-grip { display: none; }
}
@media (min-width: 40.0625rem) {
  ai-page-assistant .aia-header { cursor: move; touch-action: none; }
}
ai-page-assistant .aia-panel.aia-min { height: auto; }
ai-page-assistant .aia-panel.aia-min > :not(.aia-header) { display: none; }
ai-page-assistant .aia-panel.aia-min .aia-header { border-bottom: none; cursor: pointer; }
ai-page-assistant .aia-panel.aia-dragging { user-select: none; opacity: .95; }
ai-page-assistant .aia-header {
  display: flex; align-items: center; gap: .5rem; padding: .6rem .75rem;
  border-bottom: 1px solid var(--aia-border); background: var(--aia-bg-alt);
}
ai-page-assistant .aia-grip { color: var(--aia-muted); font-size: .75rem; }
ai-page-assistant .aia-title { flex: 1; font-weight: 700; }
ai-page-assistant .aia-icon-btn {
  border: none; background: none; color: var(--aia-muted); cursor: pointer; padding: .15rem .35rem; border-radius: .25rem;
}
ai-page-assistant .aia-icon-btn:hover { background: var(--aia-bubble); color: var(--aia-text); }
ai-page-assistant .aia-log { flex: 1; overflow-y: auto; padding: .75rem; display: flex; flex-direction: column; gap: .6rem; }
ai-page-assistant .aia-empty { color: var(--aia-muted); margin: 0; }
ai-page-assistant .aia-msg { max-width: 92%; padding: .5rem .75rem; border-radius: .6rem; overflow-wrap: anywhere; }
ai-page-assistant .aia-user { align-self: flex-end; background: var(--aia-accent-soft); white-space: pre-wrap; }
ai-page-assistant .aia-assistant { align-self: flex-start; background: var(--aia-bubble); }
ai-page-assistant .aia-assistant p, ai-page-assistant .aia-assistant ul,
ai-page-assistant .aia-assistant ol, ai-page-assistant .aia-assistant pre { margin: 0 0 .5rem; }
ai-page-assistant .aia-assistant > :last-child { margin-bottom: 0; }
ai-page-assistant .aia-assistant ul, ai-page-assistant .aia-assistant ol { padding-inline-start: 1.2rem; }
ai-page-assistant .aia-assistant .aia-h { font-weight: 700; }
ai-page-assistant .aia-assistant pre { padding: .5rem; overflow-x: auto; border-radius: .35rem; background: var(--aia-code-bg); font-size: .75rem; }
ai-page-assistant .aia-assistant code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
ai-page-assistant .aia-typing:empty::after { content: '…'; animation: aia-blink 1s infinite; }
@keyframes aia-blink { 50% { opacity: .3; } }
ai-page-assistant .aia-error { background: transparent; border: 1px solid var(--aia-error); color: var(--aia-error); }
ai-page-assistant .aia-quote {
  display: flex; gap: .5rem; align-items: flex-start; margin: 0 .75rem; padding: .35rem .5rem;
  border-left: 3px solid var(--aia-accent); background: var(--aia-bg-alt); font-size: .75rem; color: var(--aia-muted);
}
ai-page-assistant .aia-quote-text { flex: 1; }
ai-page-assistant .aia-form { display: flex; gap: .5rem; padding: .6rem .75rem .25rem; margin: 0; }
ai-page-assistant .aia-form textarea {
  flex: 1; resize: none; padding: .4rem .5rem; border: 1px solid var(--aia-border); border-radius: .4rem;
  background: var(--aia-bg); color: var(--aia-text); font: inherit;
}
ai-page-assistant .aia-send {
  padding: 0 .9rem; border: none; border-radius: .4rem; background: var(--aia-accent); color: var(--aia-on-accent);
  font-weight: 600; cursor: pointer;
}
ai-page-assistant .aia-send:disabled { opacity: .6; cursor: progress; }
ai-page-assistant .aia-turnstile { padding: 0 .75rem; }
ai-page-assistant .aia-turnstile:empty { display: none; }
ai-page-assistant .aia-note { margin: 0; padding: .25rem .75rem .5rem; color: var(--aia-muted); font-size: .75rem; }
`;

  const TEMPLATE = `
<button type="button" class="aia-fab" data-aia-open aria-haspopup="dialog" aria-expanded="false">
  <span aria-hidden="true">✨</span> Ask AI
</button>
<button type="button" class="aia-selection-btn" hidden><span aria-hidden="true">✨</span> Explain selection</button>
<section class="aia-panel" role="dialog" hidden>
  <header class="aia-header" title="Drag to move. Double-click to put it back in the corner.">
    <span class="aia-grip" aria-hidden="true">⠿</span>
    <span class="aia-title"></span>
    <button type="button" class="aia-icon-btn" data-aia-clear title="Clear chat" aria-label="Clear chat">⟲</button>
    <button type="button" class="aia-icon-btn" data-aia-min title="Minimize" aria-label="Minimize" aria-expanded="true">–</button>
    <button type="button" class="aia-icon-btn" data-aia-close title="Close" aria-label="Close">✕</button>
  </header>
  <div class="aia-log" aria-live="polite"></div>
  <div class="aia-quote" hidden>
    <span class="aia-quote-text"></span>
    <button type="button" class="aia-icon-btn" data-aia-unquote aria-label="Remove highlighted text">✕</button>
  </div>
  <form class="aia-form">
    <textarea rows="2" maxlength="1000" placeholder="Ask about this page…" aria-label="Your question"></textarea>
    <button type="submit" class="aia-send">Send</button>
  </form>
  <div class="aia-turnstile"></div>
  <p class="aia-note">AI answers can be wrong. Check them against the page.</p>
</section>`;

  const clip = (s, n) => (s.length > n ? s.slice(0, n) + '…' : s);

  class AiPageAssistant extends HTMLElement {
    connectedCallback() {
      if (this.panel) return;
      this.innerHTML = TEMPLATE;
      this.messages = [];
      this.selection = '';
      this.busy = false;
      this.pos = null;
      this.minimized = false;
      this.turnstileWidget = null;
      this.turnstileReady = null;
      this.pendingToken = null;
      this.storageKey = `ai-assistant-chat:${location.pathname}`;

      const $ = (sel) => this.querySelector(sel);
      this.panel = $('.aia-panel');
      this.panel.setAttribute('aria-label', cfg.name);
      $('.aia-title').textContent = cfg.name;
      this.log = $('.aia-log');
      this.input = $('textarea');
      this.sendBtn = $('.aia-send');
      this.fab = $('[data-aia-open]');
      this.quote = $('.aia-quote');
      this.selBtn = $('.aia-selection-btn');
      this.header = $('.aia-header');
      this.minBtn = $('[data-aia-min]');
      this.log.append(this.emptyNote());

      this.fab.addEventListener('click', () => this.toggle());
      $('[data-aia-close]').addEventListener('click', () => this.toggle(false));
      $('[data-aia-clear]').addEventListener('click', () => this.clear());
      $('[data-aia-unquote]').addEventListener('click', () => this.setSelection(''));
      this.minBtn.addEventListener('click', () => this.setMinimized(!this.minimized));
      $('form').addEventListener('submit', (e) => {
        e.preventDefault();
        this.ask();
      });
      this.input.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
          e.preventDefault();
          this.ask();
        }
      });
      this.panel.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') this.toggle(false);
      });

      // Explain buttons: any element with data-ai-explain, wherever it is.
      document.addEventListener('click', (e) => {
        if (e.target instanceof Element && e.target.closest('[data-ai-explain]')) this.explain('');
      });

      document.addEventListener('selectionchange', () => this.onSelectionChange());
      this.selBtn.addEventListener('mousedown', (e) => e.preventDefault()); // keep the selection
      this.selBtn.addEventListener('click', () => {
        const text = this.currentSelection();
        this.selBtn.hidden = true;
        if (text) this.explain(text);
      });
      window.addEventListener('scroll', () => (this.selBtn.hidden = true), { passive: true });

      this.setupDrag();
      this.restore();
      this.loadUi();
    }

    // ---------- panel ----------

    toggle(open = this.panel.hidden) {
      this.panel.hidden = !open;
      this.fab.setAttribute('aria-expanded', String(open));
      this.fab.hidden = open;
      if (open) {
        this.applyPos();
        this.loadTurnstile();
        if (!this.minimized) this.input.focus();
      } else {
        this.fab.focus();
      }
    }

    clear() {
      if (this.busy) return;
      this.messages = [];
      this.save();
      this.log.replaceChildren(this.emptyNote());
      this.setSelection('');
    }

    emptyNote() {
      const p = document.createElement('p');
      p.className = 'aia-empty';
      p.textContent = 'Ask anything about this page, or highlight text on the page and click “Explain selection”.';
      return p;
    }

    setSelection(text) {
      this.selection = text;
      this.quote.hidden = !text;
      this.quote.querySelector('.aia-quote-text').textContent = text ? `“${clip(text, 160)}”` : '';
    }

    // ---------- move and minimize ----------

    loadUi() {
      try {
        const ui = JSON.parse(localStorage.getItem(UI_KEY) || '{}');
        if (ui.pos && Number.isFinite(ui.pos.x) && Number.isFinite(ui.pos.y)) this.pos = ui.pos;
        this.setMinimized(ui.minimized === true, false);
      } catch {}
      window.addEventListener('resize', () => this.applyPos());
    }

    saveUi() {
      try {
        localStorage.setItem(UI_KEY, JSON.stringify({ pos: this.pos, minimized: this.minimized }));
      } catch {}
    }

    setMinimized(min, save = true) {
      this.minimized = min;
      this.panel.classList.toggle('aia-min', min);
      this.minBtn.textContent = min ? '▢' : '–';
      this.minBtn.title = min ? 'Expand' : 'Minimize';
      this.minBtn.setAttribute('aria-label', this.minBtn.title);
      this.minBtn.setAttribute('aria-expanded', String(!min));
      this.applyPos();
      if (save) this.saveUi();
      if (!min && !this.panel.hidden) this.input.focus();
    }

    applyPos() {
      const style = this.panel.style;
      if (!this.pos || isSmallScreen() || this.panel.hidden) {
        if (!this.pos || isSmallScreen()) style.left = style.top = style.right = style.bottom = '';
        return;
      }
      const { width, height } = this.panel.getBoundingClientRect();
      const x = Math.min(Math.max(EDGE, this.pos.x), window.innerWidth - width - EDGE);
      const y = Math.min(Math.max(EDGE, this.pos.y), window.innerHeight - height - EDGE);
      style.left = `${Math.max(EDGE, x)}px`;
      style.top = `${Math.max(EDGE, y)}px`;
      style.right = style.bottom = 'auto';
    }

    setupDrag() {
      let start = null;
      let moved = false;
      this.header.addEventListener('pointerdown', (e) => {
        if (e.button !== 0 || isSmallScreen() || e.target.closest('button')) return;
        const r = this.panel.getBoundingClientRect();
        start = { px: e.clientX, py: e.clientY, x: r.left, y: r.top };
        moved = false;
        e.preventDefault(); // no text selection while dragging
        this.header.setPointerCapture(e.pointerId);
      });
      this.header.addEventListener('pointermove', (e) => {
        if (!start) return;
        const dx = e.clientX - start.px;
        const dy = e.clientY - start.py;
        if (!moved && Math.abs(dx) + Math.abs(dy) < 4) return;
        moved = true;
        this.panel.classList.add('aia-dragging');
        this.pos = { x: start.x + dx, y: start.y + dy };
        this.applyPos();
      });
      const end = () => {
        if (!start) return;
        start = null;
        this.panel.classList.remove('aia-dragging');
        if (moved) {
          const r = this.panel.getBoundingClientRect();
          this.pos = { x: r.left, y: r.top };
          this.saveUi();
        } else if (this.minimized) {
          this.setMinimized(false);
        }
      };
      this.header.addEventListener('pointerup', end);
      this.header.addEventListener('pointercancel', end);
      this.header.addEventListener('dblclick', (e) => {
        if (e.target.closest('button')) return;
        this.pos = null;
        this.applyPos();
        this.saveUi();
      });
    }

    // ---------- selection bubble ----------

    currentSelection() {
      const sel = document.getSelection();
      if (!sel || sel.isCollapsed || sel.rangeCount === 0) return '';
      const content = document.querySelector(cfg.content);
      const range = sel.getRangeAt(0);
      if (!content || !content.contains(range.commonAncestorContainer)) return '';
      return sel.toString().trim().slice(0, MAX_SELECTION);
    }

    onSelectionChange() {
      const text = this.currentSelection();
      if (!text || text.length < 3) {
        this.selBtn.hidden = true;
        return;
      }
      const rect = document.getSelection().getRangeAt(0).getBoundingClientRect();
      this.selBtn.hidden = false;
      const top = Math.max(8, rect.top - this.selBtn.offsetHeight - 8);
      const left = Math.min(
        window.innerWidth - this.selBtn.offsetWidth - 8,
        Math.max(8, rect.left + rect.width / 2 - this.selBtn.offsetWidth / 2),
      );
      this.selBtn.style.top = `${top}px`;
      this.selBtn.style.left = `${left}px`;
    }

    // ---------- Turnstile ----------

    loadTurnstile() {
      if (!cfg.turnstile || this.turnstileReady) return this.turnstileReady;
      this.turnstileReady = new Promise((resolve, reject) => {
        const render = () => {
          this.turnstileWidget = window.turnstile.render(this.querySelector('.aia-turnstile'), {
            sitekey: cfg.turnstile,
            execution: 'execute',
            appearance: 'interaction-only',
            callback: (token) => {
              if (this.pendingToken) this.pendingToken(token);
              this.pendingToken = null;
            },
            'error-callback': () => {
              if (this.pendingToken) this.pendingToken('');
              this.pendingToken = null;
            },
          });
          resolve();
        };
        if (window.turnstile) return render();
        const s = document.createElement('script');
        s.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
        s.async = true;
        s.onload = render;
        s.onerror = () => reject(new Error('Could not load the bot check.'));
        document.head.append(s);
      });
      return this.turnstileReady;
    }

    async turnstileToken() {
      if (!cfg.turnstile) return '';
      await this.loadTurnstile();
      return new Promise((resolve) => {
        this.pendingToken = resolve;
        window.turnstile.reset(this.turnstileWidget);
        window.turnstile.execute(this.turnstileWidget);
      });
    }

    // ---------- asking ----------

    explain(selection) {
      if (this.panel.hidden) this.toggle(true);
      if (this.minimized) this.setMinimized(false);
      this.setSelection('');
      const label = selection ? `Explain: “${clip(selection, 200)}”` : 'Explain this page';
      this.send({ mode: 'explain', selection }, label);
    }

    ask() {
      const q = this.input.value.trim();
      if (!q || this.busy) return;
      this.input.value = '';
      const selection = this.selection;
      this.setSelection('');
      this.messages.push({ role: 'user', content: q });
      this.send(
        { mode: 'chat', selection, messages: this.messages.slice(-10) },
        selection ? `${q}\n\n(about: “${clip(selection, 120)}”)` : q,
      );
    }

    async send(payload, label) {
      if (this.busy) return;
      this.busy = true;
      this.sendBtn.disabled = true;
      const empty = this.log.querySelector('.aia-empty');
      if (empty) empty.remove();

      this.bubble('user', label);
      const out = this.bubble('assistant', '');
      out.classList.add('aia-typing');
      let answer = '';
      let frame = 0;
      const paint = () => {
        frame = 0;
        renderMarkdown(out, answer);
        this.log.scrollTop = this.log.scrollHeight;
      };

      try {
        const turnstileToken = await this.turnstileToken();
        const res = await fetch(`${cfg.worker}/chat`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ path: location.pathname, turnstileToken, ...payload }),
        });
        if (!res.ok || !res.body) {
          const err = await res.json().catch(() => ({}));
          throw new Error(err.error || `Request failed (${res.status}).`);
        }
        const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
        let buf = '';
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += value;
          const events = buf.split('\n\n');
          buf = events.pop() || '';
          for (const ev of events) {
            const data = ev.replace(/^data: ?/, '');
            if (data === '[DONE]') continue;
            try {
              answer += JSON.parse(data).t || '';
            } catch {}
          }
          if (!frame) frame = requestAnimationFrame(paint);
        }
        if (!answer) throw new Error('No answer came back. Try again.');
        cancelAnimationFrame(frame);
        paint();
        if (payload.mode === 'explain') this.messages.push({ role: 'user', content: label });
        this.messages.push({ role: 'assistant', content: answer });
        this.save();
      } catch (err) {
        if (payload.mode === 'chat') this.messages.pop();
        out.classList.add('aia-error');
        out.textContent =
          err instanceof Error && err.message !== 'Failed to fetch'
            ? err.message
            : 'Could not reach the assistant. Check your connection and try again.';
      } finally {
        out.classList.remove('aia-typing');
        this.busy = false;
        this.sendBtn.disabled = false;
        this.log.scrollTop = this.log.scrollHeight;
      }
    }

    bubble(role, text) {
      const div = document.createElement('div');
      div.className = `aia-msg aia-${role}`;
      if (role === 'user') div.textContent = text;
      else renderMarkdown(div, text);
      this.log.append(div);
      this.log.scrollTop = this.log.scrollHeight;
      return div;
    }

    // ---------- per-page history (this tab only) ----------

    save() {
      try {
        sessionStorage.setItem(this.storageKey, JSON.stringify(this.messages.slice(-20)));
      } catch {}
    }

    restore() {
      try {
        const saved = JSON.parse(sessionStorage.getItem(this.storageKey) || '[]');
        if (!Array.isArray(saved) || !saved.length) return;
        this.messages = saved.filter(
          (m) => m && (m.role === 'user' || m.role === 'assistant') && typeof m.content === 'string',
        );
        this.log.replaceChildren();
        for (const m of this.messages) this.bubble(m.role, m.content);
      } catch {}
    }
  }

  /**
   * Small, safe Markdown renderer: builds DOM nodes with textContent only, so
   * nothing the model returns is ever parsed as HTML.
   */
  function renderMarkdown(target, md) {
    const frag = document.createDocumentFragment();
    md.split(/^```[^\n]*\n?/m).forEach((part, i) => {
      if (i % 2 === 1) {
        const pre = document.createElement('pre');
        const code = document.createElement('code');
        code.textContent = part.replace(/\n$/, '');
        pre.append(code);
        frag.append(pre);
        return;
      }
      let list = null;
      let para = [];
      const flushPara = () => {
        if (!para.length) return;
        const p = document.createElement('p');
        inline(p, para.join(' '));
        frag.append(p);
        para = [];
      };
      for (const raw of part.split('\n')) {
        const line = raw.trimEnd();
        const bullet = line.match(/^\s*[-*+]\s+(.*)$/);
        const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
        const heading = line.match(/^#{1,6}\s+(.*)$/);
        if (bullet || numbered) {
          flushPara();
          const tag = bullet ? 'UL' : 'OL';
          if (!list || list.tagName !== tag) {
            list = document.createElement(tag.toLowerCase());
            frag.append(list);
          }
          const li = document.createElement('li');
          inline(li, (bullet || numbered)[1]);
          list.append(li);
        } else if (heading) {
          flushPara();
          list = null;
          const h = document.createElement('p');
          h.className = 'aia-h';
          inline(h, heading[1]);
          frag.append(h);
        } else if (!line.trim()) {
          flushPara();
          list = null;
        } else {
          list = null;
          para.push(line.trim());
        }
      }
      flushPara();
    });
    target.replaceChildren(frag);
  }

  function inline(el, text) {
    const re = /(`[^`]+`|\*\*[^*]+\*\*|\*[^*\s][^*]*\*)/g;
    let last = 0;
    for (const m of text.matchAll(re)) {
      if (m.index > last) el.append(text.slice(last, m.index));
      const tok = m[0];
      const node = document.createElement(tok.startsWith('`') ? 'code' : tok.startsWith('**') ? 'strong' : 'em');
      node.textContent = tok.startsWith('**') ? tok.slice(2, -2) : tok.slice(1, -1);
      el.append(node);
      last = m.index + tok.length;
    }
    if (last < text.length) el.append(text.slice(last));
  }

  function addExplainButton() {
    if (cfg.title === 'none' || document.querySelector('[data-ai-explain]')) return;
    const content = document.querySelector(cfg.content);
    const anchor = (content && content.querySelector(cfg.title)) || document.querySelector(cfg.title);
    if (!anchor) return;
    const row = document.createElement('div');
    row.className = 'aia-explain-row';
    row.innerHTML =
      '<button type="button" class="aia-explain-page" data-ai-explain><span aria-hidden="true">✨</span> Explain with AI</button>' +
      '<span class="aia-hint">or highlight any text to ask about it</span>';
    anchor.after(row);
  }

  function start() {
    const style = document.createElement('style');
    style.textContent = STYLES;
    document.head.append(style);
    customElements.define('ai-page-assistant', AiPageAssistant);
    addExplainButton();
    document.body.append(document.createElement('ai-page-assistant'));
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
