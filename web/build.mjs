// Builds the "Field Manual" web app from the repo's markdown.
// Source of truth: topics/*/README.md, app/README.md and the root README.md.
// Output: web/dist (plain static files, deployable to GitHub Pages).
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { Marked } from 'marked';
import GithubSlugger from 'github-slugger';

const WEB = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(WEB, '..');
const DIST = path.join(WEB, 'dist');
const config = JSON.parse(fs.readFileSync(path.join(WEB, 'site.config.json'), 'utf8'));
const REPO = (process.env.GITHUB_REPOSITORY ? `https://github.com/${process.env.GITHUB_REPOSITORY}` : config.repo).replace(/\/$/, '');
const BRANCH = config.branch || 'main';
// AI assistant (ai-assistant.js + the Cloudflare Worker in ai-worker/). Both values are public:
// they come from the repo's GitHub Actions variables at build time. No URL, no assistant.
const AI_WORKER_URL = (process.env.AI_WORKER_URL || '').trim().replace(/\/$/, '');
const TURNSTILE_SITE_KEY = (process.env.TURNSTILE_SITE_KEY || '').trim();
const aiTag = (prefix) => AI_WORKER_URL
  ? `<script src="${prefix}assets/ai-assistant.js" defer data-worker="${esc(AI_WORKER_URL)}" data-content="main" data-title="h1" data-name="Field Manual assistant" data-turnstile="${esc(TURNSTILE_SITE_KEY)}"></script>`
  : '';

// ---------- helpers ----------
const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const stripTags = (html) => html.replace(/<[^>]+>/g, '');
const unescapeHtml = (s) => s.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, '&');
const read = (p) => fs.readFileSync(p, 'utf8');
const writeFile = (rel, content) => {
  const out = path.join(DIST, rel);
  fs.mkdirSync(path.dirname(out), { recursive: true });
  fs.writeFileSync(out, content);
};
const titleCase = (s) => s.replace(/(^|[\s-])([a-z])/g, (m, a, b) => a + b.toUpperCase());

function gitRevision(file) {
  try {
    const d = execFileSync('git', ['log', '-1', '--format=%cs', '--', file], { cwd: ROOT, encoding: 'utf8' }).trim();
    if (d) return d.slice(0, 7);
  } catch { /* not a git checkout */ }
  return new Date().toISOString().slice(0, 7);
}

// ---------- discover content ----------
const topicsDir = path.join(ROOT, 'topics');
const labStages = new Set(
  [...read(path.join(ROOT, 'app', 'README.md')).matchAll(/^\|\s*(\d{2})\s*\|/gm)].map((m) => m[1])
);

const topics = fs.readdirSync(topicsDir, { withFileTypes: true })
  .filter((d) => d.isDirectory() && /^\d{2}-/.test(d.name) && fs.existsSync(path.join(topicsDir, d.name, 'README.md')))
  .map((d) => {
    const num = d.name.slice(0, 2);
    const slug = d.name;
    const file = path.join('topics', slug, 'README.md');
    const md = read(path.join(ROOT, file));
    const h1 = (md.match(/^#\s+(.+)$/m) || [, titleCase(slug.slice(3).replace(/-/g, ' '))])[1].replace(/^\d+\.\s*/, '');
    const [main, ...rest] = h1.split(/:\s+/);
    const words = md.replace(/```[\s\S]*?```/g, '').split(/\s+/).filter(Boolean).length;
    const issued = words > 400 && !/^>\s*Planned\b/m.test(md);
    const line = config.lines.find((l) => l.topics.includes(num)) || config.lines.find((l) => l.id === config.defaultLine);
    const short = config.shortNames[num] || titleCase(slug.slice(3).split('-')[0]);
    return {
      num, slug, file, md, line, issued,
      title: main.trim(), subtitle: rest.join(': ').trim(), short,
      url: `topics/${slug}/`,
      readMin: Math.max(1, Math.round(words / 200)),
      lab: labStages.has(num) ? `SNIP / ${num}` : (issued ? 'STUDY' : '—'),
      revision: gitRevision(file),
    };
  })
  .sort((a, b) => a.num.localeCompare(b.num));

const pageFor = { 'README.md': '', 'app/README.md': 'lab/' };
for (const t of topics) pageFor[t.file] = t.url;

// ---------- markdown rendering ----------
// Turns "**Q1. "question"**" blocks inside the interview section into Ticket Check cards.
function ticketize(md, inline) {
  const lines = md.split('\n');
  const out = [];
  let fence = false, open = false, n = 0, inInterview = false;
  const close = () => { if (open) { out.push('', '</div></details>', ''); open = false; } };
  for (const line of lines) {
    if (/^\s*```/.test(line)) fence = !fence;
    if (!fence) {
      if (/^##\s/.test(line)) inInterview = /^##\s+(5\.|.*interview)/i.test(line);
      const q = inInterview && line.match(/^\*\*(?:Q(\d+)\.\s*)?(".+?"|(?<=Q\d+\.\s*).+?)\*\*\s*(.*)$/);
      if (q) {
        close();
        n++;
        const question = q[2].replace(/^"(.*)"$/, '$1');
        out.push(
          `<details class="ticket"><summary><span class="ticket-label">TICKET CHECK · Q${q[1] || n}</span><span class="ticket-q">${inline(question)}</span><span class="ticket-toggle" aria-hidden="true"></span></summary><div class="ticket-a">`,
          ''
        );
        if (q[3]) out.push(q[3]);
        open = true;
        continue;
      }
      if (open && (/^#{1,3}\s/.test(line) || /^---\s*$/.test(line))) close();
    }
    out.push(line);
  }
  close();
  return md === out.join('\n') ? md : out.join('\n');
}

function resolveHref(href, fromFile, prefix) {
  if (!href || /^(https?:|mailto:|#)/i.test(href)) return href;
  const [p, hash = ''] = href.split('#');
  const abs = path.posix.normalize(path.posix.join(path.posix.dirname(fromFile), p));
  const h = hash ? `#${hash}` : '';
  const candidates = [abs, abs.replace(/\/$/, '') + '/README.md', abs.replace(/\/$/, '')];
  for (const c of candidates) if (c in pageFor) return prefix + pageFor[c] + h;
  const isDir = fs.existsSync(path.join(ROOT, abs)) && fs.statSync(path.join(ROOT, abs)).isDirectory();
  return `${REPO}/${isDir ? 'tree' : 'blob'}/${BRANCH}/${abs.replace(/\/$/, '')}${h}`;
}

function render(md, { fromFile, prefix, figPrefix = '' }) {
  const slugger = new GithubSlugger();
  const headings = [];
  let figs = 0, notes = 0;
  const marked = new Marked({ gfm: true });
  const inline = (s) => marked.parseInline(s);
  marked.use({
    renderer: {
      heading({ tokens, depth }) {
        const html = this.parser.parseInline(tokens);
        const text = unescapeHtml(stripTags(html)).trim();
        const id = slugger.slug(text);
        if (depth <= 3) headings.push({ depth, id, text });
        if (depth === 1) return '';
        return `<h${depth} id="${id}"><a class="anchor" href="#${id}" aria-hidden="true" tabindex="-1">§</a>${html}</h${depth}>\n`;
      },
      code({ text, lang }) {
        if (lang === 'mermaid') {
          figs++;
          const letter = String.fromCharCode(64 + ((figs - 1) % 26) + 1);
          return `<figure class="fig"><figcaption>FIG. ${figPrefix}${figPrefix ? '-' : ''}${letter}</figcaption><pre class="mermaid">${esc(text)}</pre></figure>\n`;
        }
        return `<div class="code"><span class="code-lang">${esc(lang || 'text')}</span><pre><code>${esc(text)}</code></pre></div>\n`;
      },
      table(token) {
        const cell = (c, tag) => `<${tag}${c.align ? ` style="text-align:${c.align}"` : ''}>${this.parser.parseInline(c.tokens)}</${tag}>`;
        const head = `<tr>${token.header.map((c) => cell(c, 'th')).join('')}</tr>`;
        const body = token.rows.map((r) => `<tr>${r.map((c) => cell(c, 'td')).join('')}</tr>`).join('\n');
        return `<div class="table-wrap"><table><thead>${head}</thead><tbody>${body}</tbody></table></div>\n`;
      },
      blockquote({ tokens }) {
        const body = this.parser.parse(tokens);
        notes++;
        const m = body.match(/^<p><strong>([^<]{1,40}?)[.:]?<\/strong>[.:]?\s*/);
        let label = 'NOTE', rest = body, kind = 'note';
        if (m) {
          label = m[1].replace(/[.:]$/, '').toUpperCase();
          rest = '<p>' + body.slice(m[0].length);
          if (/INTERVIEW/.test(label)) kind = 'interview';
          else if (/RULE|WARNING|CAUTION|DON'T|NEVER/.test(label)) kind = 'rule';
        }
        return `<aside class="callout callout-${kind}"><div class="callout-label">NOTE ${notes} · ${esc(label)}</div>${rest}</aside>\n`;
      },
      link({ href, title, tokens }) {
        const text = this.parser.parseInline(tokens);
        const url = resolveHref(href, fromFile, prefix);
        const ext = /^https?:/.test(url);
        return `<a href="${esc(url)}"${title ? ` title="${esc(title)}"` : ''}${ext ? ' target="_blank" rel="noopener"' : ''}>${text}</a>`;
      },
    },
  });
  const html = marked.parse(ticketize(md, inline));
  return { html, headings, figs, inline };
}

// Splits a topic README into the parts the lesson layout uses.
function prepareTopic(t, prefix) {
  let md = t.md.replace(/^#\s+.+\n/, '');
  // The first blockquote right after the H1 is the definition: it becomes the lead.
  let lead = '';
  md = md.replace(/^\s*((?:>.*\n?)+)/, (m, q) => { lead = q.replace(/^>\s?/gm, '').trim(); return ''; });
  // The web app's stops line replaces the markdown table of contents.
  md = md.replace(/^## Table of contents\n+(?:\s*\d+\.\s.*\n)+/m, '');
  const r = render(md, { fromFile: t.file, prefix, figPrefix: t.num });
  const stops = r.headings.filter((h) => h.depth === 2 && /^\d+\.?\s/.test(h.text)).map((h) => {
    const [, n, rest] = h.text.match(/^(\d+)\.?\s+(.*)$/);
    const filler = new Set(['real', 'production', 'the', 'applying', 'it', 'to', 'in', 'and', 'a']);
    let label = rest.split(/[:,(]/)[0].trim();
    if (label.length > 12) label = label.split(/\s+/).find((w) => !filler.has(w.toLowerCase())) || label;
    return { id: h.id, n, label, full: h.text };
  });
  return { ...r, lead: lead ? r.inline(lead) : '', stops };
}

// ---------- page chrome ----------
const icon = {
  logo: '<svg width="26" height="26" viewBox="0 0 26 26" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><circle cx="13" cy="13" r="11"/><path d="M13 1v24M1 13h24"/><circle cx="13" cy="13" r="4"/></svg>',
  menu: '<svg width="20" height="20" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M2 5h16M2 10h16M2 15h16"/></svg>',
  paper: '<svg width="18" height="18" viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><rect x="2" y="2" width="14" height="14"/><path d="M2 7h14M2 12h14M7 2v14M12 2v14"/></svg>',
};

function routeMap(current, prefix) {
  const issued = topics.filter((t) => t.issued).length;
  const lines = config.lines.map((l) => {
    const stops = topics.filter((t) => t.line.id === l.id);
    if (!stops.length) return '';
    const items = stops.map((t) => {
      const here = current === t.num;
      return `<li class="stop${t.issued ? ' issued' : ''}${here ? ' here' : ''}"><a href="${prefix}${t.url}"${here ? ' aria-current="page"' : ''}><span class="dot" aria-hidden="true"></span><span class="stop-name">S-${t.num} ${esc(t.short.toUpperCase())}${here ? '<span class="you">YOU ARE HERE</span>' : ''}</span>${t.issued ? '' : '<span class="sr-only"> (drafting)</span>'}</a></li>`;
    }).join('');
    return `<div class="line line-${l.id}"><div class="line-name">${esc(l.name.toUpperCase())} LINE</div><ul>${items}</ul></div>`;
  }).join('');
  const lab = `<div class="line line-lab"><div class="line-name">DEPOT</div><ul><li class="stop issued${current === 'lab' ? ' here' : ''}"><a href="${prefix}lab/"${current === 'lab' ? ' aria-current="page"' : ''}><span class="dot" aria-hidden="true"></span><span class="stop-name">SNIP LAB${current === 'lab' ? '<span class="you">YOU ARE HERE</span>' : ''}</span></a></li></ul></div>`;
  return `<nav class="route" id="route" aria-label="Route map">
  <div class="route-title">ROUTE MAP · ${topics.length} STOPS</div>
  ${lines}${lab}
  <div class="legend"><span>● ISSUED<br>○ DRAFTING</span><span class="legend-count">STOPS ISSUED<br><b>${String(issued).padStart(2, '0')}/${String(topics.length).padStart(2, '0')}</b></span></div>
</nav>`;
}

function layout({ title, description, prefix, current, badge, next, body, hasMermaid }) {
  return `<!doctype html>
<html lang="en" data-paper="white">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${esc(title)}</title>
<meta name="description" content="${esc(description || '')}">
<script>try{var p=localStorage.getItem('paper');if(p==='blue'||p==='white')document.documentElement.dataset.paper=p}catch(e){}</script>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:ital,wght@0,400;0,500;0,600;1,400&family=IBM+Plex+Sans+Condensed:wght@400;600;700&display=swap">
<link rel="stylesheet" href="${prefix}assets/site.css">
</head>
<body>
<a class="skip" href="#content">Skip to content</a>
<div class="frame">
  <header class="bar">
    <button class="bar-btn menu-btn" type="button" aria-controls="route" aria-expanded="false" aria-label="Open route map">${icon.menu}</button>
    <a class="brand" href="${prefix || './'}">${icon.logo}<span><span class="brand-long">SYSTEM DESIGN / </span>FIELD MANUAL</span></a>
    ${badge || ''}
    ${next ? `<a class="bar-cell next" href="${next.href}">NEXT STOP: ${esc(next.label)} →</a>` : ''}
    <button class="bar-btn paper-btn" type="button" aria-label="Switch paper colour" title="Switch between white and blue paper">${icon.paper}<span class="paper-label">WHITE PAPER</span></button>
  </header>
  <div class="body">
    ${routeMap(current, prefix)}
    <main id="content" class="main" tabindex="-1">
${body}
    </main>
  </div>
</div>
<div class="scrim" hidden></div>
${hasMermaid ? `<script src="${prefix}assets/vendor/mermaid.min.js" defer></script>` : ''}
<script src="${prefix}assets/site.js" defer></script>
${aiTag(prefix)}
</body>
</html>
`;
}

const lineBadge = (line, label) =>
  `<div class="bar-cell badge"><span class="badge-dot line-${line.id}" aria-hidden="true">${esc(line.letter)}</span><span>${esc(line.name.toUpperCase())} LINE · ${esc(label)}</span></div>`;

// ---------- pages ----------
function topicPage(t, i) {
  const prefix = '../../';
  const p = prepareTopic(t, prefix);
  const nextT = topics[i + 1];
  const next = nextT ? { href: prefix + nextT.url, label: `S-${nextT.num}` } : { href: prefix + 'lab/', label: 'SNIP LAB' };
  const stopsBar = p.stops.length ? `<div class="stops line-${t.line.id}" aria-label="Stops in this lesson"><ol>${p.stops.map((s) =>
    `<li data-target="${s.id}"><a href="#${s.id}" title="${esc(s.full)}"><span class="stop-dot" aria-hidden="true"></span><span class="stop-label">${esc(s.n)} ${esc(s.label.toUpperCase())}</span></a></li>`).join('')}</ol><div class="stops-progress" aria-hidden="true"><span></span></div></div>` : '';
  const body = `
      ${stopsBar}
      <header class="sheet line-${t.line.id}">
        <div class="sheet-text">
          <div class="kicker">SHEET ${t.num} · <span class="section-now">OVERVIEW</span></div>
          <h1>${esc(t.title.toUpperCase())}</h1>
          ${t.subtitle ? `<p class="subtitle">${esc(t.subtitle)}</p>` : ''}
          ${p.lead ? `<p class="lead">${p.lead}</p>` : ''}
        </div>
        <dl class="specs">
          <div><dt>READ TIME</dt><dd>${t.issued ? `${t.readMin} MIN` : '—'}</dd></div>
          <div><dt>LAB</dt><dd>${esc(t.lab)}</dd></div>
          <div><dt>REVISION</dt><dd>${esc(t.revision)}</dd></div>
          <div><dt>STATUS</dt><dd>${t.issued ? 'ISSUED' : 'DRAFTING'}</dd></div>
        </dl>
      </header>
      ${t.issued ? '' : `<div class="construction"><b>STATION UNDER CONSTRUCTION</b><br>This stop is on the map but not written yet. It will appear here as soon as its README is filled in.</div>`}
      <article class="doc line-${t.line.id}">
${p.html}
      </article>
      <nav class="pager" aria-label="Previous and next stop">
        ${topics[i - 1] ? `<a href="${prefix}${topics[i - 1].url}"><span>← PREVIOUS STOP</span><b>S-${topics[i - 1].num} ${esc(topics[i - 1].title)}</b></a>` : '<span></span>'}
        <a class="pager-next" href="${next.href}"><span>NEXT STOP →</span><b>${nextT ? `S-${nextT.num} ${esc(nextT.title)}` : 'Snip lab'}</b></a>
      </nav>
      <p class="source">Source: <a href="${REPO}/blob/${BRANCH}/${t.file}" target="_blank" rel="noopener">${esc(t.file)}</a></p>`;
  writeFile(`${t.url}index.html`, layout({
    title: `S-${t.num} ${t.title} · System Design Field Manual`,
    description: stripTags(p.lead).slice(0, 200),
    prefix, current: t.num, next, body, hasMermaid: p.figs > 0,
    badge: lineBadge(t.line, `STOP ${t.num}`),
  }));
}

function labPage() {
  const prefix = '../';
  let md = read(path.join(ROOT, 'app', 'README.md')).replace(/^#\s+.+\n/, '');
  let leadMd = '';
  md = md.replace(/^\s*([^\n#|>`-][^\n]*(?:\n[^\n#|>`-][^\n]*)*)\n/, (m, para) => { leadMd = para; return ''; });
  const r = render(md, { fromFile: 'app/README.md', prefix, figPrefix: 'LAB' });
  const lead = leadMd ? render(leadMd, { fromFile: 'app/README.md', prefix }).html.replace(/^<p>|<\/p>\s*$/g, '') : '';
  const body = `
      <header class="sheet line-lab">
        <div class="sheet-text">
          <div class="kicker">DEPOT · THE RUNNING APP</div>
          <h1>SNIP LAB</h1>
          ${lead ? `<p class="lead">${lead}</p>` : ''}
        </div>
        <dl class="specs">
          <div><dt>STAGES</dt><dd>${labStages.size}</dd></div>
          <div><dt>STACK</dt><dd>PY · PG</dd></div>
          <div><dt>REVISION</dt><dd>${esc(gitRevision('app/README.md'))}</dd></div>
          <div><dt>CODE</dt><dd><a href="${REPO}/tree/${BRANCH}/app" target="_blank" rel="noopener">app/ ↗</a></dd></div>
        </dl>
      </header>
      <article class="doc line-lab">
${r.html}
      </article>
      <p class="source">Source: <a href="${REPO}/blob/${BRANCH}/app/README.md" target="_blank" rel="noopener">app/README.md</a></p>`;
  writeFile('lab/index.html', layout({
    title: 'Snip lab · System Design Field Manual', description: 'The running app that grows with every topic.',
    prefix, current: 'lab', body, hasMermaid: r.figs > 0,
    badge: '<div class="bar-cell badge"><span class="badge-dot line-lab" aria-hidden="true">L</span><span>DEPOT · SNIP LAB</span></div>',
    next: { href: prefix + topics[0].url, label: `S-${topics[0].num}` },
  }));
}

function homePage() {
  const prefix = '';
  const md = read(path.join(ROOT, 'README.md'));
  const h1 = (md.match(/^#\s+(.+)$/m) || [, config.title])[1];
  const r = render(md.replace(/^#\s+.+\n/, ''), { fromFile: 'README.md', prefix, figPrefix: '00' });
  const nextUp = topics.find((t) => t.issued) || topics[0];
  const board = config.lines.map((l) => {
    const stops = topics.filter((t) => t.line.id === l.id);
    if (!stops.length) return '';
    return `<section class="board-line line-${l.id}" aria-label="${esc(l.name)} line">
      <h2 class="board-name"><span class="badge-dot line-${l.id}" aria-hidden="true">${esc(l.letter)}</span>${esc(l.name.toUpperCase())} LINE</h2>
      <ol class="board-stops">${stops.map((t) => `<li class="${t.issued ? 'issued' : ''}"><a href="${t.url}"><span class="dot" aria-hidden="true"></span><span class="board-num">S-${t.num}</span><span class="board-title">${esc(t.title)}</span><span class="board-meta">${t.issued ? `${t.readMin} MIN · ${esc(t.lab)}` : 'DRAFTING'}</span></a></li>`).join('')}</ol>
    </section>`;
  }).join('');
  const body = `
      <header class="sheet hero">
        <div class="sheet-text">
          <div class="kicker">SHEET 00 · INDEX</div>
          <h1>${esc(h1.split(':')[0].toUpperCase())}</h1>
          ${h1.includes(':') ? `<p class="subtitle">${esc(h1.split(':').slice(1).join(':').trim())}</p>` : ''}
          <p class="lead">Ride the lines in order: Foundations first, then the Data tools, then what it takes to run it in Production. Filled stations are written; hollow ones are being drafted.</p>
          <p><a class="cta" href="${nextUp.url}">START AT S-${nextUp.num} ${esc(nextUp.short.toUpperCase())} →</a></p>
        </div>
        <dl class="specs">
          <div><dt>STOPS</dt><dd>${topics.length}</dd></div>
          <div><dt>ISSUED</dt><dd>${topics.filter((t) => t.issued).length}</dd></div>
          <div><dt>READING</dt><dd>${Math.round(topics.filter((t) => t.issued).reduce((a, t) => a + t.readMin, 0) / 60)} H</dd></div>
          <div><dt>LAB STAGES</dt><dd>${labStages.size}</dd></div>
        </dl>
      </header>
      <div class="board" aria-label="All stops">${board}</div>
      <article class="doc">
${r.html}
      </article>`;
  writeFile('index.html', layout({
    title: 'System Design · Field Manual', description: 'System design from fundamentals to production, one stop at a time.',
    prefix, current: null, body, hasMermaid: r.figs > 0,
    next: { href: nextUp.url, label: `S-${nextUp.num}` },
  }));
}

// ---------- build ----------
fs.rmSync(DIST, { recursive: true, force: true });
fs.mkdirSync(DIST, { recursive: true });
fs.cpSync(path.join(WEB, 'assets'), path.join(DIST, 'assets'), { recursive: true });
fs.mkdirSync(path.join(DIST, 'assets', 'vendor'), { recursive: true });
fs.copyFileSync(path.join(WEB, 'node_modules', 'mermaid', 'dist', 'mermaid.min.js'), path.join(DIST, 'assets', 'vendor', 'mermaid.min.js'));
fs.writeFileSync(path.join(DIST, '.nojekyll'), '');

homePage();
topics.forEach(topicPage);
labPage();
console.log(`Built ${topics.length} topics (${topics.filter((t) => t.issued).length} issued), lab and home into ${path.relative(ROOT, DIST)}/`);
console.log(AI_WORKER_URL ? `AI assistant: on (${AI_WORKER_URL})` : 'AI assistant: off (set AI_WORKER_URL to turn it on)');
