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
      dataset: {},
    };
  }
  return els[id];
}

const sandbox = {
  document: {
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

vm.createContext(sandbox);
vm.runInContext(code, sandbox, { filename: 'report_template.js' });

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
console.log('RENDER_OK length=' + out.length);
