const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = require('node:fs').readFileSync(require.resolve('../static/p7.js'), 'utf8');

function review({ disabled = false, failed = false, blocked = [] }) {
  const primary = { disabled };
  const box = {
    querySelector: selector => selector.includes('data-ans') ? primary : null,
    querySelectorAll: () => [
      {dataset:{kind:'sales_contract_draft'}, files:[{name:'contract.pdf'}]},
      {dataset:{kind:'sales_spec_draft'}, files:[{name:'spec.pdf'}]},
    ],
  };
  const element = () => ({
    children: [], style: {},
    replaceChildren(...nodes) { this.children = nodes; },
    append(...nodes) { this.children.push(...nodes); },
  });
  const step = 'П7/1';
  const panel = { ...element(), dataset: { id: '1', step }, isConnected: true, closest: () => box };
  const result = { step, facts: {}, blocked, rows: [], history: [], versions: [], refer: true };
  vm.runInNewContext(source, {
    window: {}, MutationObserver: class { observe() {} },
    document: { head: element(), createElement: element, querySelectorAll: () => [panel], addEventListener() {} },
    fileData: async file => ({name:file.name, data:''}),
    fetch: async () => ({ ok: !failed, status: failed ? 400 : 200, json: async () => result }),
  });
  return { primary, panel };
}

test('P7 findings preserve submission and the option to contact a lawyer', async () => {
  const { primary, panel } = review({ blocked: ['Комплект документов'] });
  assert.equal(primary.disabled, false);
  await new Promise(setImmediate);
  assert.equal(primary.disabled, false);
  const [details] = panel.children;
  assert.equal(details.children[0].textContent, 'На что обратить внимание: 0');
  assert.ok(details.children.some(node => node.className === 'advisory'));
  assert.ok(details.children.some(node => node.textContent === 'Запросить решение юриста'));
});

test('review failure allows retry and success preserves an existing form lock', async () => {
  const failure = review({ failed: true });
  const pending = review({ disabled: true });
  await new Promise(setImmediate);
  assert.equal(failure.primary.disabled, false);
  assert.ok(failure.panel.children.some(node => node.textContent === 'Повторить проверку'));
  assert.equal(pending.primary.disabled, true);
});
