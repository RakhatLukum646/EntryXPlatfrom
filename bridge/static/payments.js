(() => {
  const query = new URLSearchParams(location.search);
  let config;
  let nextId;
  const payers = [['entryx', 'EntryX'], ['mcpc', 'MCP Construction'], ['mcpg', 'MCP Group']];
  const states = {finance: 'fin', returned: 'returned', deferred: 'postponed',
    approved: 'topay', paid: 'paid', rejected: 'rejected'};

  async function api(path = '', body) {
    const options = body instanceof FormData ? {method: 'POST', body} :
      body ? {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {};
    const response = await fetch(path.startsWith('/api/') ? path : '/api/payments' + path, options);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Не удалось выполнить действие');
    return data;
  }

  function adapt(row) {
    const factory = row.direction === 'factory';
    const state = row.status;
    const stage = state === 'head' ? 'head' : state === 'accountant' ? 'acc' :
      factory && state === 'returned' && !row.finance_seen ? 'back' :
      factory && state === 'rejected' && !row.finance_seen ? 'no' : 'fin';
    return {...row, ver: row.version, stage, amount: row.total / 100,
      urgency: row.urgent ? 'urgent' : 'normal', authorName: row.author_name,
      cmd: state === 'withdrawn' ? 'withdrawn' : '',
      steps: factory ? config.factorySteps : [],
      out: {st: states[state], ver: row.version, no: row.number, approved: (row.approval - row.paid) / 100,
        paid: row.paid / 100, note: row.history.at(-1)?.comment || '', until: row.defer_until},
      log: row.history.slice(row.history.findLastIndex(event => event.action === 'resend') + 1).map(event => ({
        a: {approve: 'ok', return: 'back', reject: 'no'}[event.action] || event.action,
        name: event.actor, note: event.comment, at: event.at, ver: row.version
      }))
    };
  }

  function pack(draft, files) {
    const form = new FormData();
    form.set('draft', JSON.stringify({...draft, amount: String(draft.amount),
      urgent: draft.urgency === 'urgent', direction: draft.payer === 'entryx' ? 'trade' : 'factory'}));
    form.set('keep', JSON.stringify(files.filter(file => file.id).map(file => file.id)));
    files.filter(file => !file.id).forEach(file => form.append('files', file));
    return form;
  }

  async function start() {
    const me = await api('/api/whoami');
    config = await api();
    let openId = query.get('id');
    if (openId && !config.items.some(row => row.id === openId)) config.items.push(await api('/' + encodeURIComponent(openId)));
    let listener;
    function update(row) {
      config.items = [row, ...config.items.filter(item => item.id !== row.id)];
      listener?.(config.items.map(adapt));
    }
    const get = id => config.items.find(item => item.id === id);
    const action = (id, action, version, comment) => api('/' + id + '/action', {action, version, comment}).then(update);
    PayRequest.mount({
      me, openId, startNew: query.get('view') === 'new', items: config.items.map(adapt),
      green: config.factoryAuthor,
      info: {payers: config.factory ? payers : payers.slice(0, 1), payerLabels: payers,
        defaultPayer: config.factoryAuthor ? 'mcpc' : 'entryx', steps: config.factorySteps},
      onClose: () => location.assign('/app#requests'),
      onNavigate(screen, id) {
        openId = screen === 'one' || screen === 'new' ? id : null;
        const url = new URL(location.href);
        url.searchParams.delete('view');
        url.searchParams.delete('id');
        if (openId) url.searchParams.set('id', openId);
        else if (screen === 'new') url.searchParams.set('view', 'new');
        history.replaceState(null, '', url);
      },
      file: (id, fileId) => '/api/payments/' + id + '/files/' + fileId,
      async read(file) {
        const form = new FormData();
        form.set('file', file);
        const {fields, warning} = await api('/preview', form);
        if (warning) throw new Error('Счёт не удалось прочитать');
        return {...fields, total: Number(fields.amount), what: fields.purpose, currency: fields.currency};
      },
      watch(callback, fail) {
        listener = callback;
        let closed = false;
        let revision = 0;
        const notify = listener;
        listener = rows => { revision++; notify(rows); };
        const reload = async () => {
          const started = revision;
          try {
            const data = await api();
            if (closed || started !== revision) return;
            const activeId = openId;
            if (activeId && !data.items.some(row => row.id === activeId)) {
              data.items.push(await api('/' + encodeURIComponent(activeId)));
            }
            if (closed || started !== revision) return;
            config = data;
            notify(config.items.map(adapt));
          } catch (error) { if (!closed) fail(error); }
        };
        document.addEventListener('visibilitychange', reloadWhenVisible);
        function reloadWhenVisible() { if (!document.hidden) reload(); }
        return () => { closed = true; listener = undefined; document.removeEventListener('visibilitychange', reloadWhenVisible); };
      },
      async create(draft, files) {
        const form = pack(draft, files);
        nextId ||= crypto.randomUUID();
        form.set('id', nextId);
        const row = await api('', form);
        nextId = undefined;
        update(row);
        return row.id;
      },
      async resend(id, draft, files) {
        const form = pack(draft, files);
        form.set('version', get(id).version);
        update(await api('/' + id + '/resend', form));
      },
      decide: (id, decision) => action(id, {ok: 'approve', back: 'return', no: 'reject'}[decision.a], decision.ver, decision.note),
      withdraw: id => action(id, 'withdraw', get(id).version)
    });
    document.getElementById('screen').hidden = true;
  }

  start().catch(error => {
    document.getElementById('screen').textContent = error.message;
  });
})();
