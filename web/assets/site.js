// System Design / Field Manual: paper toggle, route drawer, lesson stops and diagrams.
(function () {
  var root = document.documentElement;
  var css = function (name) { return getComputedStyle(root).getPropertyValue(name).trim(); };

  // ---------- paper toggle ----------
  var paperBtn = document.querySelector('.paper-btn');
  function paperLabel() {
    var blue = root.dataset.paper === 'blue';
    var label = paperBtn && paperBtn.querySelector('.paper-label');
    if (label) label.textContent = blue ? 'BLUE PAPER' : 'WHITE PAPER';
    if (paperBtn) paperBtn.setAttribute('aria-pressed', String(blue));
  }
  paperLabel();
  if (paperBtn) paperBtn.addEventListener('click', function () {
    root.dataset.paper = root.dataset.paper === 'blue' ? 'white' : 'blue';
    try { localStorage.setItem('paper', root.dataset.paper); } catch (e) {}
    paperLabel();
    renderDiagrams();
  });

  // ---------- route map drawer (small screens) ----------
  var menuBtn = document.querySelector('.menu-btn');
  var scrim = document.querySelector('.scrim');
  function setNav(open) {
    document.body.classList.toggle('nav-open', open);
    if (menuBtn) menuBtn.setAttribute('aria-expanded', String(open));
    if (scrim) scrim.hidden = !open;
  }
  if (menuBtn) menuBtn.addEventListener('click', function () { setNav(!document.body.classList.contains('nav-open')); });
  if (scrim) scrim.addEventListener('click', function () { setNav(false); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') setNav(false); });
  var here = document.querySelector('.route .here');
  if (here && here.scrollIntoView) {
    var route = document.querySelector('.route');
    if (route && here.offsetTop > route.clientHeight - 80) route.scrollTop = here.offsetTop - 120;
  }

  // ---------- lesson stops and progress ----------
  var stops = Array.prototype.slice.call(document.querySelectorAll('.stops li'));
  var doc = document.querySelector('.doc');
  var sectionNow = document.querySelector('.section-now');
  var bar = document.querySelector('.stops-progress span');
  var targets = stops.map(function (li) { return document.getElementById(li.dataset.target); });
  var subheads = doc ? Array.prototype.slice.call(doc.querySelectorAll('h2[id], h3[id]')) : [];
  var ticking = false;

  function update() {
    ticking = false;
    var line = 160;
    var current = -1;
    for (var i = 0; i < targets.length; i++) {
      if (targets[i] && targets[i].getBoundingClientRect().top < line) current = i;
    }
    stops.forEach(function (li, i) {
      li.classList.toggle('done', i < current);
      li.classList.toggle('current', i === current);
      var a = li.querySelector('a');
      if (i === current) a.setAttribute('aria-current', 'step'); else a.removeAttribute('aria-current');
    });
    if (bar && stops.length > 1) {
      // Fill the line up to the current stop, plus how far through the current section the reader is.
      var frac = 0;
      if (current >= 0) {
        var start = targets[current].getBoundingClientRect().top;
        var nextEl = targets[current + 1];
        var end = nextEl ? nextEl.getBoundingClientRect().top : doc.getBoundingClientRect().bottom - window.innerHeight + line;
        var span = Math.max(1, end - start);
        frac = current + Math.min(1, Math.max(0, (line - start) / span));
      }
      bar.style.width = (Math.min(stops.length - 1, frac) / (stops.length - 1) * 100) + '%';
    }
    if (sectionNow) {
      var label = 'OVERVIEW';
      for (var j = 0; j < subheads.length; j++) {
        if (subheads[j].getBoundingClientRect().top < line) {
          var text = subheads[j].textContent.replace(/^§/, '').trim();
          var m = text.match(/^(\d+(?:\.\d+)*)\.?\s/);
          label = m ? 'SECTION ' + m[1] : text.toUpperCase().slice(0, 40);
        }
      }
      sectionNow.textContent = label;
    }
  }
  if (stops.length || sectionNow) {
    window.addEventListener('scroll', function () { if (!ticking) { ticking = true; requestAnimationFrame(update); } }, { passive: true });
    window.addEventListener('resize', update);
    update();
  }

  // Open a ticket card when a link points into it.
  function openFromHash() {
    var el = location.hash && document.getElementById(decodeURIComponent(location.hash.slice(1)));
    var t = el && el.closest && el.closest('details');
    if (t) t.open = true;
  }
  window.addEventListener('hashchange', openFromHash);
  openFromHash();

  // ---------- Mermaid diagrams, themed to the paper ----------
  var diagrams = Array.prototype.slice.call(document.querySelectorAll('pre.mermaid'));
  diagrams.forEach(function (d) { d.dataset.src = d.textContent; });
  var seq = 0;
  function renderDiagrams() {
    if (!diagrams.length || !window.mermaid) return;
    var bg = css('--bg'), ink = css('--ink'), muted = css('--muted'), tint = css('--panel');
    window.mermaid.initialize({
      startOnLoad: false,
      securityLevel: 'strict',
      theme: 'base',
      fontFamily: "'IBM Plex Mono', monospace",
      themeVariables: {
        background: bg, primaryColor: tint, primaryTextColor: ink, primaryBorderColor: ink,
        secondaryColor: bg, secondaryTextColor: ink, secondaryBorderColor: ink,
        tertiaryColor: bg, tertiaryTextColor: ink, tertiaryBorderColor: muted,
        lineColor: ink, textColor: ink, mainBkg: tint, nodeBorder: ink, clusterBkg: bg, clusterBorder: muted,
        titleColor: ink, edgeLabelBackground: bg, nodeTextColor: ink,
        actorBkg: tint, actorBorder: ink, actorTextColor: ink, actorLineColor: muted,
        signalColor: ink, signalTextColor: ink, labelBoxBkgColor: tint, labelBoxBorderColor: ink, labelTextColor: ink,
        loopTextColor: ink, noteBkgColor: bg, noteTextColor: ink, noteBorderColor: muted,
        activationBkgColor: tint, activationBorderColor: ink, sequenceNumberColor: bg,
        fontSize: '14px'
      }
    });
    diagrams.forEach(function (d) {
      var id = 'fig-svg-' + (++seq);
      window.mermaid.render(id, d.dataset.src).then(function (r) {
        d.innerHTML = r.svg;
        d.setAttribute('data-processed', 'true');
      }).catch(function () {
        d.textContent = d.dataset.src;
        var tmp = document.getElementById('d' + id);
        if (tmp) tmp.remove();
      });
    });
  }
  if (diagrams.length) {
    if (window.mermaid) renderDiagrams();
    else window.addEventListener('load', renderDiagrams);
  }
})();
