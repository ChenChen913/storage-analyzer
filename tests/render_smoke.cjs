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
    documentElement: {dataset: {}, outerHTML: html.replace('__REPORT_DATA__', '{"original":"source-private-435"}')},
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
  const original = run("JSON.stringify(data)");
  const exported = run(`(() => {
    const marker='private-canary-435';
    const raw={...data, system:{user:marker,home:marker,volumes:[{name:marker}]},
      observation_ref:marker,diagnostics:{versions:[{evidence:marker}],ai:[{name:marker}],migration:{plans:[{rollback:marker}]}},
      comparison:{rows:[{path:marker}]},notices:[marker],inspection:{files:[marker]},
      coverage:{roots:[{path:marker}]},scan_id:marker,summary:{overview:marker},
      ledger:{...data.ledger,coverage:{...data.ledger.coverage,errors:[marker]}},
      green:data.green.map(i=>({...i,path:marker,name:marker,kind:'file',trash_paths:[marker],
        exec_status:'likely_available',kill_processes:[marker],note:marker,extra:{id:marker}}))};
    return portableHTML(sharedReport(raw));
  })()`);
  for(const marker of ['source-private-435','private-canary-435','Chrome'])assert.ok(!exported.includes(marker));
  const shared=JSON.parse(exported.match(/<script id="analysis"[^>]*>([\s\S]*?)<\/script>/)[1]);
  assert.equal(shared.redacted,true);
  assert.equal(shared.ledger.candidate_total.value,JSON.parse(original).ledger.candidate_total.value);
  assert.equal(run("JSON.stringify(data)"),original);
  sandbox.shared=shared;
  run("render(shared)");
  assert.ok(el('share').hidden && el('device').hidden && el('diskDetails').hidden);
  assert.ok(el('rows').innerHTML.includes('文件 001'));
  assert.equal(run('whole.some(canTry)'),false);
  assert.ok(run("!portableHTML({name:'</script><b>'}).includes('</script><b>')"));
  run(`render({...data,redacted:false,coverage:{scope:'mac_roots',top:1,min_bytes:0,
    roots:[{path:'/<sample>',drive:'/',status:'partial',truncated:true,files:2}]}})`);
  assert.ok(el('diskCaution').textContent.includes('已读 2 个文件'));
  assert.ok(el('diskCaution').textContent.includes('部分范围未能读取'));
  assert.ok(el('diskCaution').textContent.includes('已截断'));
  assert.ok(run('scanDetails()').includes('&lt;sample&gt;'));
  assert.ok(run("activeVolume=1;scopeNotes({key:'/Volumes/unread'},false)").includes('未扫描此卷内容'));
  assert.equal(el('device').hidden,false);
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
