import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

const html = readFileSync(new URL('../frontend/comparison.html', import.meta.url), 'utf8');
const script = readFileSync(new URL('../frontend/assets/comparison.js', import.meta.url), 'utf8');

test('controls requiring page data stay disabled while the library is loading', () => {
  for (const id of ['removed', 'forward', 'back']) {
    assert.match(html.match(new RegExp('<button[^>]*id="' + id + '"[^>]*>'))[0], /\bdisabled\b/);
  }
});

test('matching uses overlapping offsets on this page, including continuation spans', () => {
  const env = {
    document: {getElementById: () => ({}), querySelectorAll: () => [],
      querySelector: () => ({classList: {toggle() {}}})},
    window: {matchMedia: () => ({matches:false}), addEventListener() {}},
    fetch: () => new Promise(() => {})
  };
  runInNewContext(script, env);
  const span = (page, start_char, end_char) => ({page, start_char, end_char});
  env.fixture = {v1: [{spans:[span(2,10,40)]},{spans:[span(2,0,5)]}],
    v2: [{spans:[span(1,0,50),span(2,5,11)]},{spans:[span(2,11,45)]}]};
  runInNewContext('active={page:2}; data=fixture;', env);
  assert.equal(runInNewContext("align('v1',0); selected.v2",env),1);
  assert.equal(runInNewContext("align('v1',1); selected.v2",env),-1);
  assert.equal(runInNewContext("align('v2',0); selected.v1",env),0);
});
