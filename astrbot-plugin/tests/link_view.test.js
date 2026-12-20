const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../views/link/index.html'), 'utf8');
const source = fs.readFileSync(path.join(__dirname, '../views/link/app.js'), 'utf8');

function load({ state, formData = {}, failed = false }) {
  const nodes = new Map();
  const handlers = new Map();
  const posts = [];
  const fields = new Map();
  const manual = { disabled: false };
  const quick = { name: 'quick', disabled: false };
  const node = (selector) => {
    if (!nodes.has(selector)) nodes.set(selector, {
      dataset: {}, addEventListener(name, callback) { handlers.set(selector + name, callback); },
      setAttribute() {}, removeAttribute() {},
      elements: { namedItem(key) {
        if (!fields.has(key)) fields.set(key, { value: '' });
        return fields.get(key);
      } },
      querySelectorAll() { return [manual, quick]; },
    });
    return nodes.get(selector);
  };
  const bridge = {
    async apiGet() {
      if (failed) throw new Error('route unavailable');
      return state;
    },
    async apiPost(endpoint, body) {
      posts.push({ endpoint, ...body });
      return { ok: endpoint.endsWith('/generate'), code: 'fixture', summary: 'test', reachability: {} };
    },
  };
  const context = vm.createContext({
    window: { AstrBotPluginView: bridge },
    document: { querySelector: node },
    location: { search: '' }, URLSearchParams,
    FormData: class { entries() { return Object.entries(formData); } },
  });
  vm.runInContext(source, context);
  return {
    node, fields, posts, quick, manual,
    refresh: () => handlers.get('#check-linkclick')(),
    submit: (button) => handlers.get('#generate-formsubmit')({
      preventDefault() {}, target: node('#generate-form'), submitter: button,
    }),
  };
}

test('Docker uses active listener port but does not prefill an imported host', async () => {
  const ui = load({ state: {
    deployment: 'Docker', version: 'test', connected: 0, quick_available: false,
    defaults: { host: '', port: 9321, path: '/bridge', proto: 1 },
    endpoint: { host: 'old.example.test', port: 8765 },
  } });
  await ui.refresh();
  assert.equal(ui.fields.get('host').value, '');
  assert.equal(ui.fields.get('port').value, 9321);
  assert.match(ui.node('#state').textContent, /old\.example\.test/);
  assert.equal(ui.node('#quick-row').hidden, true);
});

test('unavailable bridge reports an error instead of pretending to be standalone', async () => {
  const ui = load({ failed: true });
  await ui.refresh();
  assert.equal(ui.node('#deployment').className, 'error');
  assert.match(ui.node('#deployment').textContent, /无法读取/);
  assert.equal(ui.node('#quick-row').hidden, true);
});

test('only the explicit quick button requests quick pairing without a passphrase', async () => {
  const ui = load({ state: {}, formData: { host: '', passphrase: 'manual' } });
  await ui.refresh();
  assert.ok(html.indexOf('>生成配对码</button>') < html.indexOf('name="quick"'));
  await ui.submit(ui.manual);
  await ui.submit(ui.quick);
  assert.deepEqual(ui.posts, [
    { endpoint: 'link/api/generate', host: '', passphrase: 'manual' },
    { endpoint: 'link/api/generate', host: '', quick: 'on' },
  ]);
});
