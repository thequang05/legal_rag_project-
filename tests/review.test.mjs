import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

// Keep requests pending so we can exercise event ordering before responses arrive.
const script = readFileSync(new URL('../frontend/assets/review.js', import.meta.url), 'utf8');
function setup() {
  const fields = new Map();
  const get = name => {
    if (!fields.has(name)) fields.set(name, { value: '', setAttribute() {} });
    return fields.get(name);
  };
  let timer;
  const env = {
    document: {
      getElementById: get, querySelectorAll: () => [], addEventListener() {},
      querySelector: () => ({ classList: { toggle() {} }, addEventListener() {} })
    },
    window: { addEventListener() {}, matchMedia: () => ({ matches:false }) },
    URLSearchParams, fetch: () => new Promise(() => {}), confirm: () => false,
    clearTimeout: () => { timer = null; }, setTimeout: fn => { timer = fn; }
  };
  runInNewContext(script, env);
  function loaded() {
    runInNewContext("loadingList=false; ready=true; current={note:'',verdict:'pending'}; updateButtons()",env);
  }
  loaded();
  return {get, loaded, timer: () => timer};
}

test('starting a search disables edits immediately and changing scope cancels the timer', () => {
  const {get,timer} = setup();
  assert.equal(get('actions').disabled,false);
  get('q').value='DOC_136';
  get('q').oninput();
  assert.equal(get('actions').disabled,true);
  assert.equal(get('list').inert,true);
  assert.equal(typeof timer(),'function');
  get('all').onclick();
  assert.equal(timer(),null);
});

test('canceling a filter change keeps the draft and restores the current scope filters', () => {
  const {get,loaded} = setup();
  get('q').value='DOC_136';
  get('q').oninput();
  get('status').value='pending';
  get('status').onchange();
  get('all').onclick();
  loaded();
  get('note').value='Đang kiểm tra';
  get('q').value='DOC_001';
  get('q').oninput();
  get('status').value='pass';
  get('status').onchange();
  assert.equal(get('q').value,'');
  assert.equal(get('status').value,'any');
  assert.equal(get('note').value,'Đang kiểm tra');
});
