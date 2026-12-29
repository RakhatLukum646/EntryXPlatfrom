(() => {
  const view = document.querySelector('#view');
  const sheet = document.querySelector('#sheet');
  const query = document.querySelector('#q');
  const escape = value => String(value ?? '').replace(/[&<>"']/g, c => (
    {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const money = minor => (minor / 100).toLocaleString('ru-RU', {maximumFractionDigits: 2}) + ' ₸';
  const day = value => value ? new Date(value.length === 10 ? value + 'T12:00:00' : value).toLocaleDateString('ru-RU') : '—';
  const payers = {entryx: 'EntryX', mcpc: 'MCP Construction', mcpg: 'MCP Group'};
  const labels = {approve: 'Утвердить', pay: 'Отметить оплату', return: 'Вернуть на доработку',
    defer: 'Отложить', reject: 'Отклонить', resume: 'Вернуть к решению'};
  const history = {create: 'Заявка создана', resend: 'Отправлена повторно', approve: 'Согласовано',
    pay: 'Оплата отмечена', return: 'Возвращена', defer: 'Отложена', reject: 'Отклонена', resume: 'Возобновлена', withdraw: 'Отозвана'};
  const tabs = [['dec', 'Ждут моего решения'], ['un', 'Не оплачены'], ['pd', 'Оплачены'],
    ['day', 'По дням'], ['sv', 'Свод по статьям'], ['obj', 'По объектам']];
  const closed = item => ['rejected', 'withdrawn', 'paid'].includes(item.status);
  const moneyInput = text => text.trim().replace(/[\s\u00a0]/g, '').replace(',', '.');
  let items = [];
  let active = 'un';
  let section = 'requests';
  let current;
  let busy = false;
  let savedFocus;
  const selected = new Map();

  async function request(path, body) {
    const response = await fetch(path, body ? {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body)} : {});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Не удалось выполнить действие');
    return data;
  }

  function approval(item) { return item.status === 'finance' && item.actions.includes('approve'); }
  function grouped(rows, key) {
    const groups = new Map();
    for (const row of rows) {
      const name = key(row);
      if (!groups.has(name)) groups.set(name, []);
      groups.get(name).push(row);
    }
    return groups;
  }

  function today() {
    const date = new Date();
    return [date.getFullYear(), String(date.getMonth() + 1).padStart(2, '0'),
      String(date.getDate()).padStart(2, '0')].join('-');
  }

  function table(rows, editable) {
    return `<table class="tbl"><thead><tr>${editable ? '<th scope="col">Выбор</th>' : ''}<th scope="col">Заявка</th><th scope="col">Объект</th><th scope="col">Статус</th><th scope="col" class="ta-r">Сумма</th>${editable ? '<th scope="col">Утвердить, ₸</th>' : ''}</tr></thead><tbody>
      ${rows.map(row => {
        const id = escape(row.id);
        const editableAmount = editable && approval(row);
        return `<tr class="cl">${editable ? `<td class="full">${editableAmount ? `<input type="checkbox" data-select="${id}" aria-label="Выбрать заявку № ${row.number}" ${selected.has(row.id) ? 'checked' : ''}>` : ''}</td>` : ''}<td class="k1"><button class="open-payment" data-open="${id}">${escape(row.supplier)}</button><div class="xs mut">№ ${row.number} · ${escape(row.author_name)}</div><div class="sm">${escape(row.purpose)}</div></td><td data-l="Объект">${escape(row.object || '—')}</td><td data-l="Статус"><span class="tag ${row.urgent ? 'open' : ''}">${escape(row.statusLabel)}</span></td><td class="num ta-r k2">${money(row.total)}${row.paid ? `<div class="xs mut">Оплачено ${money(row.paid)}</div>` : ''}</td>${editable ? `<td data-l="Утвердить, ₸">${editableAmount ? `<input type="text" inputmode="decimal" data-amount="${id}" value="${escape(selected.get(row.id) ?? (row.total - row.paid) / 100)}" aria-label="Сумма заявки № ${row.number}">` : ''}</td>` : ''}</tr>`;
      }).join('')}</tbody></table>`;
  }

  function matches(row) {
    const word = query.value.trim().toLowerCase();
    return !word || [row.number, row.invoice, row.supplier, row.object, row.author_name, row.purpose]
      .some(value => String(value || '').toLowerCase().includes(word));
  }

  function summary() {
    const total = [...selected.values()].reduce((n, value) => n + Math.round((Number(moneyInput(value)) || 0) * 100), 0);
    return `<h3>На утверждение</h3><div class="big">${money(total)}</div><p class="mut">Выбрано заявок · ${selected.size}</p><button class="btn go" data-batch ${selected.size ? '' : 'disabled'}>Утвердить выбранные</button>`;
  }

  function activities(rows) {
    const operations = rows.flatMap(row => row.history.filter(event => event.action === 'pay').map(event => ({row, ...event})));
    operations.sort((a, b) => b.at.localeCompare(a.at));
    return operations.length ? `<table class="tbl"><thead><tr><th>Дата оплаты</th><th>Заявка</th><th>Отметил</th><th>Сумма</th></tr></thead>
      <tbody>${operations.map(op => `<tr><td>${day(op.at)}</td><td><button class="btn sm" data-open="${escape(op.row.id)}">№ ${op.row.number} · ${escape(op.row.supplier)}</button></td><td>${escape(op.actor)}</td><td>${money(op.amount)}</td></tr>`).join('')}</tbody></table>`
      : '<div class="card mut">Отмеченных оплат пока нет.</div>';
  }

  function render() {
    const decisionCount = items.filter(approval).length;
    document.querySelector('#count').textContent = decisionCount || '';
    document.querySelectorAll('[data-section]').forEach(button => button.classList.toggle('on', button.dataset.section === section));
    const rows = items.filter(matches);
    if (section === 'operations') {
      view.innerHTML = '<div class="vh"><h1>Реестр операций</h1></div>' + activities(rows);
      return;
    }
    const displayed = rows.filter(row => section === 'today' ? !closed(row) && row.due <= today() :
      active === 'dec' ? approval(row) : active === 'un' || active === 'day' ? !closed(row) :
      active === 'pd' ? row.paid > 0 : !['rejected', 'withdrawn'].includes(row.status));
    const editable = section === 'requests' && active === 'dec';
    const sort = [...displayed].sort((a, b) => a.due.localeCompare(b.due) || a.number - b.number);
    const groups = grouped(sort, row => section !== 'today' && active === 'sv' ? row.category || 'Без статьи' :
      section !== 'today' && active === 'obj' ? row.object || 'Без объекта' : row.due < today() ? 'Просрочено' :
      row.due === today() ? 'Сегодня' : day(row.due));
    const content = [...groups].map(([title, entries]) => `<section class="pay-group card"><div class="row"><h3 class="grow">${escape(title)}</h3>
      <span class="num">${money(entries.reduce((n, row) => n + (active === 'pd' ? row.paid : row.total - row.paid), 0))}</span></div>${table(entries, editable)}</section>`).join('');
    view.innerHTML = `<div class="vh"><div class="grow"><h1>${section === 'today' ? 'Сегодня' : 'Заявки'}</h1><div class="sub">Согласование и оплата счетов</div></div></div>
      ${section === 'requests' ? `<div class="row wrap" style="margin-bottom:12px"><div class="two tabs5" role="tablist">${tabs.map(([id, title]) =>
        `<button role="tab" aria-selected="${active === id}" class="${active === id ? 'on' : ''}" data-tab="${id}">${title}${id === 'dec' && decisionCount ? ` <span class="tc">${decisionCount}</span>` : ''}</button>`).join('')}</div></div>` : ''}
      <div class="pay-feedback note bad" id="queue-error" role="alert"></div>
      ${editable ? '<div class="pay-groups"><div>' : ''}${content || '<div class="card mut">Заявок в этом разделе нет.</div>'}
      ${editable ? `</div><aside class="card pay-summary">${summary()}</aside></div>` : ''}`;
  }

  function closeSheet() {
    current = undefined;
    sheet.classList.remove('open');
    sheet.innerHTML = '';
    historyUrl();
    savedFocus?.focus();
  }
  function historyUrl(id) {
    const url = new URL(location.href);
    if (id) url.searchParams.set('id', id);
    else url.searchParams.delete('id');
    window.history.replaceState(null, '', url);
  }

  function openSheet(row) {
    current = row.id;
    historyUrl(row.id);
    const due = row.due < today() && !closed(row);
    const stages = [['Решение', ['finance', 'deferred']], ['Оплата', ['approved']], ['Оплачено', ['paid']]];
    const stage = stages.findIndex(([, statuses]) => statuses.includes(row.status));
    const amount = row.status === 'approved' ? row.approval - row.paid : row.total - row.paid;
    const canApprove = row.actions.includes('approve');
    const details = [['№ счёта', row.invoice], ['ЖК / объект', row.object], ['Плательщик', payers[row.payer]],
      ['БИН / ИИН', row.bin], ['Статья', row.category], ['Подал', row.author_name]];
    sheet.innerHTML = `<div class="bg" data-close></div><section class="pn" role="dialog" aria-modal="true" aria-label="Заявка № ${row.number}">
      <div class="sh-top"><div class="grow"><h2>Заявка № ${row.number}</h2><div class="xs mut">${escape(row.supplier)}</div></div>
      <button class="iconb" data-close aria-label="Закрыть">×</button></div>
      <div class="sh-body"><div class="card"><div class="row"><div class="big grow">${money(row.total)}</div>
        <span class="tag ${due ? 'late' : ''}">До ${day(row.due)}${row.urgent ? ' · Срочно' : ''}</span></div>
        <div class="track"><div class="s d">Подана</div>${stages.map(([name], index) => `<div class="s ${index < stage || stage === 2 ? 'd' : index === stage ? 'c' : ''}">${name}</div>`).join('')}</div>
        <div class="who ${canApprove ? 'me' : ''}"><strong>${escape(row.statusLabel)}</strong>${row.defer_until ? `<span>До ${day(row.defer_until)}</span>` : ''}</div>
        ${row.paid ? `<p class="note info">Оплачено ${money(row.paid)} · Остаток ${money(row.total - row.paid)}</p>` : ''}
        <dl class="kv"><dt>За что</dt><dd>${escape(row.purpose)}</dd><dt>Зачем и почему</dt><dd>${escape(row.reason)}</dd></dl>
        <div class="acts">${row.files.map(file => `<a class="btn sm" href="/api/payments/${escape(row.id)}/files/${escape(file.id)}" target="_blank" rel="noopener">Открыть счёт · ${escape(file.name)}</a>`).join('')}</div>
        ${row.actions.some(action => labels[action]) ? `<form class="pay-actions">
          ${canApprove ? `<label>К утверждению, ₸<input name="amount" inputmode="decimal" value="${amount / 100}"></label><label>Статья расходов<input name="category" maxlength="120" value="${escape(row.category)}"></label>` : ''}
          ${row.actions.includes('defer') ? '<label>Отложить до<input type="date" name="defer_until"></label>' : ''}
          <label>Комментарий<textarea name="comment" maxlength="2000"></textarea></label>
          <p class="pay-feedback note bad" role="alert"></p><div class="acts">
          ${row.actions.filter(action => labels[action]).map(action => `<button type="button" data-action="${action}" class="btn ${['approve', 'pay'].includes(action) ? 'go' : action === 'reject' ? 'bad' : ''}">${labels[action]}${action === 'pay' ? ' · ' + money(amount) : ''}</button>`).join('')}</div></form>` : ''}
        </div>
        <details class="card pay-more"><summary>Детали заявки</summary><dl class="kv">${details.filter(([, value]) => value).map(([key, value]) => `<dt>${key}</dt><dd>${escape(value)}</dd>`).join('')}</dl></details>
        <details class="card pay-more"><summary>История согласований</summary><div class="hist">${[...row.history].reverse().map(event =>
          `<div class="h"><b>${history[event.action]}</b><div class="xs mut">${escape(event.actor)} · ${day(event.at)}</div>${event.amount ? money(event.amount) : ''}<div>${escape(event.comment)}</div></div>`).join('')}</div></details>
      </div></section>`;
    sheet.classList.add('open');
    sheet.querySelector('button[data-close]').focus();
  }

  async function save(row, fields) {
    const result = await request('/api/payments/' + row.id + '/action', {...fields, version: row.version});
    items = items.map(item => item.id === row.id ? result : item);
    selected.delete(row.id);
    return result;
  }

  async function batch() {
    const payments = [...selected].map(([id, amount]) => [items.find(row => row.id === id), moneyInput(amount)]);
    let failure;
    for (const [row, amount] of payments) {
      try { await save(row, {action: 'approve', amount}); }
      catch (error) { failure = 'Заявка № ' + row.number + ' · ' + error.message; break; }
    }
    render();
    if (failure) document.querySelector('#queue-error').textContent = failure;
  }

  query.addEventListener('input', render);
  document.addEventListener('input', event => {
    const {select, amount} = event.target.dataset;
    if (select) {
      const field = view.querySelector('[data-amount="' + CSS.escape(select) + '"]');
      if (event.target.checked) selected.set(select, field.value);
      else selected.delete(select);
    } else if (amount && selected.has(amount)) selected.set(amount, event.target.value);
    else return;
    view.querySelector('.pay-summary').innerHTML = summary();
  });

  document.addEventListener('click', async event => {
    const button = event.target.closest('button,[data-close]');
    if (!button || busy) return;
    const {tab, section: next, open, action} = button.dataset;
    if ('close' in button.dataset) return closeSheet();
    if (next || tab) {
      section = next || 'requests';
      active = tab || active;
      selected.clear();
      render();
    }
    if (open) {
      savedFocus = button;
      return openSheet(items.find(row => row.id === open));
    }
    if (action || 'batch' in button.dataset) {
      busy = true;
      button.disabled = true;
      try {
        if (!action) await batch();
        else {
          const form = button.form;
          if (['return', 'reject', 'defer'].includes(action) && !form.elements.comment.value.trim()) {
            form.querySelector('.pay-feedback').textContent = 'Укажите причину';
            form.elements.comment.focus();
            return;
          }
          const data = Object.fromEntries(new FormData(form));
          if (data.amount) data.amount = moneyInput(data.amount);
          if (!data.defer_until) delete data.defer_until;
          const result = await save(items.find(row => row.id === current), {...data, action});
          render();
          openSheet(result);
        }
      } catch (error) {
        (sheet.querySelector('.pay-feedback') || document.querySelector('#queue-error')).textContent = error.message;
      } finally {
        busy = false;
        button.disabled = false;
      }
    }
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && current && !busy) closeSheet();
  });
  sheet.addEventListener('submit', event => event.preventDefault());

  Promise.all([request('/api/payments?accounting=true'), request('/api/whoami')]).then(([data, me]) => {
    items = data.items;
    document.querySelector('#profile').textContent = me.name;
    active = items.some(approval) ? 'dec' : 'un';
    render();
    const id = new URLSearchParams(location.search).get('id');
    const row = items.find(item => item.id === id);
    if (row) openSheet(row);
    let refreshing = false;
    const refresh = async () => {
      if (document.hidden || busy || current || refreshing) return;
      refreshing = true;
      try {
        const next = await request('/api/payments?accounting=true');
        if (busy || current || JSON.stringify(items) === JSON.stringify(next.items)) return;
        items = next.items;
        render();
      } catch {
        // Leave the current queue visible and retry on the next refresh.
      } finally { refreshing = false; }
    };
    setInterval(refresh, 10000);
    document.addEventListener('visibilitychange', refresh);
  }).catch(error => { view.textContent = error.message; });
})();
