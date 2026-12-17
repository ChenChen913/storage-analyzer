// tests/render_smoke.js —— 在最小 DOM 桩上执行报告模板脚本，验证渲染不抛异常。
// 用法：node tests/render_smoke.js <template.html> <report_data.json>
const fs = require('fs');
const vm = require('vm');

const tplPath = process.argv[2];
const dataPath = process.argv[3];
const html = fs.readFileSync(tplPath, 'utf8');
const dataJson = fs.readFileSync(dataPath, 'utf8');

const m = html.match(/<script>([\s\S]*?)<\/script>/);
if (!m) { console.error('模板里找不到 <script>'); process.exit(2); }
const code = m[1].split('__REPORT_DATA__').join(dataJson)
                 .split('__DELETE_CONFIG__').join('null');

const els = {};
function el(id) {
  if (!els[id]) {
    els[id] = {
      id, innerHTML: '', textContent: '', title: '',
      classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
      querySelector() { return el('q'); },
      querySelectorAll() { return []; },
      closest() { return el('c'); },
      dataset: {}, value: '', addEventListener() {}, setAttribute() {}, showModal() {},
      getBoundingClientRect() { return {top: 0, bottom: 0}; },
    };
  }
  return els[id];
}

const sandbox = {
  addEventListener() {}, location: {hash: ''},
  document: {
    documentElement: {dataset: {}, outerHTML: html},
    getElementById: id => el(id),
    addEventListener() {},
    querySelectorAll() { return []; },
  },
  fetch: () => Promise.reject(new Error('测试环境无服务')),
  navigator: { clipboard: { writeText: () => Promise.resolve() } },
  prompt: () => null,
  alert: () => {},
  confirm: () => false,
  console, setTimeout, clearTimeout,
  Math, JSON, Number, String, Boolean, Array, Object, Date, RegExp, Error, Promise,
  isNaN, parseFloat, parseInt,
  encodeURIComponent, decodeURIComponent, unescape, escape,
  btoa: s => Buffer.from(s, 'binary').toString('base64'),
  atob: s => Buffer.from(s, 'base64').toString('binary'),
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;

el('analysis').textContent = dataJson;
vm.createContext(sandbox);
vm.runInContext(code, sandbox, { filename: 'report_template.js' });

if (html.includes('name="storage-report" content="v4"')) {
  const assert = require('node:assert/strict');
  const run = js => vm.runInContext(js, sandbox);
  for (const tier of ['绿灯区','黄灯区','红灯区']) assert.ok(el('zones').innerHTML.includes(tier));
  assert.ok(el('rows').innerHTML.includes('Chrome'));
  run("showPanel('ledger')");
  assert.ok(el('panel').innerHTML.includes('卷可用空间净变化'));
  run("showEntry(0)");
  assert.ok(el('panel').innerHTML.includes('执行可信度'));
  for (const [build, gen] of [['6.1.7601','7'],['6.2.9200','8'],['6.3.9600','8.1'],
                              ['10.0.19045','10'],['10.0.26100','11']]) {
    sandbox.build = build;
    assert.ok(run("identifyOS({os:'Windows',build},{}).os").startsWith('Windows '+gen));
  }
  assert.ok(run("deviceOf({system:{os:'macOS 15',model_identifier:'Mac14,2'}}).title").includes('MacBook Air'));
  assert.equal(run("deviceOf({system:{os:'Ubuntu 24.04'}}).platform"), 'ubuntu');
  run("render({...data,green:[],yellow:[],red:[],system:{}})");
  assert.equal(el('count').textContent, 0);
  assert.ok(!el('empty').hidden);
  console.log('RENDER_OK V4');
  process.exit(0);
}

const out = el('app').innerHTML || '';
const required = ['空间账本', '时间基准', '执行状态'];
const missing = required.filter(k => !out.includes(k));
if (missing.length) {
  console.error('渲染结果缺少区块：' + missing.join('、'));
  process.exit(3);
}
if (out.length < 500) {
  console.error('渲染结果过短，疑似未挂载：' + out.length);
  process.exit(4);
}
const assert = require('node:assert/strict');
for (const [free, display] of [[0,'0 B'], [-2048,'-2.0 KB'], [2048,'2.0 KB'], [null,'未知']]) {
  sandbox.free = free;
  const comparison = vm.runInContext(`
    DATA.before_after = {verification_status:'verified_by_rescan',
      actual_released_bytes:1073741824, actual_released_allocated_bytes:null,
      drive:'demo', disk_free_delta_bytes:free};
    renderBeforeAfter()`, sandbox);
  assert.ok(comparison.includes('原路径逻辑大小减少') && comparison.includes('1.0 GB'));
  assert.ok(comparison.includes('原路径磁盘占用估算减少') && comparison.includes('回收站'));
  assert.ok(comparison.split('所测卷可用空间净变化（demo）')[1].includes('>'+display+'<'));
}
console.log('RENDER_OK length=' + out.length);
