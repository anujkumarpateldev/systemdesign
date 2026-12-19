// Run: node --test ai-worker/test/*.test.js
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { buildMessages, looseText, normalisePath, parseOrigins, toClientStream, validateBody, BadRequest } from '../worker.js';

const BASE = '/my-app/';
const ENV = { SITE_NAME: 'Recipes', SITE_ABOUT: 'a cooking site.', SITE_TOPICS: '', EXPLAIN_PROMPT: '' };

test('paths stay inside the site', () => {
  assert.equal(normalisePath('/my-app/soup/', BASE), '/my-app/soup/');
  assert.equal(normalisePath('/my-app/soup.html', BASE), '/my-app/soup.html');
  assert.equal(normalisePath('/my-app', BASE), '/my-app');
  for (const bad of ['/other/', '/my-appx/', '/my-app/../x/', '//evil.com/my-app/', 'https://evil.com/', '/my-app/?q=1', 5]) {
    assert.equal(normalisePath(bad, BASE), null, String(bad));
  }
});

test('origins match exactly', () => {
  const o = parseOrigins('https://me.github.io, http://localhost:5173/');
  assert.ok(o.has('https://me.github.io') && o.has('http://localhost:5173'));
  assert.ok(!o.has('https://evil.github.io'));
});

test('request validation', () => {
  assert.equal(validateBody({ path: '/my-app/', messages: [{ role: 'user', content: 'hi' }] }, BASE).mode, 'chat');
  assert.throws(() => validateBody({ path: '/my-app/', messages: [{ role: 'system', content: 'x' }] }, BASE), BadRequest);
  assert.throws(() => validateBody({ path: '/my-app/', messages: [{ role: 'user', content: 'x'.repeat(1001) }] }, BASE), BadRequest);
  assert.throws(() => validateBody({ path: '/my-app/', mode: 'explain', selection: 'x'.repeat(2001) }, BASE), BadRequest);
  assert.throws(() => validateBody({ path: '/elsewhere/', mode: 'explain' }, BASE), BadRequest);
});

test('fixed system prompt comes first and uses the app description', () => {
  const m = buildMessages({ env: ENV, pageTitle: 'Soup', pageText: 'Boil water.', mode: 'chat', selection: '', messages: [{ role: 'user', content: 'how long?' }] });
  assert.equal(m[0].role, 'system');
  assert.match(m[0].content, /inside Recipes, a cooking site/);
  assert.match(m[0].content, /Only help with the subject of Recipes/);
  assert.match(m[0].content, /Boil water/);
  assert.equal(m.filter((x) => x.role === 'system').length, 1);
});

test('selection check ignores spacing and punctuation', () => {
  assert.ok(looseText('Boil  the\nwater, then salt.').includes(looseText('the water then')));
});

test('stream forwards only text', async () => {
  const enc = new TextEncoder();
  const body = new ReadableStream({
    start(c) {
      c.enqueue(enc.encode('data: {"choices":[{"delta":{"content":"Hi"}}]}\n\ndata: {"choices":[],"usage":{}}\n\ndata: [DONE]\n\n'));
      c.close();
    },
  });
  assert.equal(await new Response(toClientStream(body)).text(), 'data: {"t":"Hi"}\n\ndata: [DONE]\n\n');
});
