(() => {
'use strict';
const $ = id => document.getElementById(id);
let project = null, busy = false;
function node(tag, value, cls) {
  const el = document.createElement(tag);
  el.textContent = value || '';
  if (cls) el.className = cls;
  return el;
}
function message(value = '', error = false) {
  $('message').textContent = value;
  $('message').classList.toggle('error', error);
}
function button() {
  $('jump-stage').disabled = busy || !project || !$('stage-select').value;
  $('jump-stage').textContent = project && project.stage === $('stage-select').value ? 'Сверить задачи этапа' : 'Просмотреть переход';
}
function loading(value) {
  busy = value;
  $('console').setAttribute('aria-busy', String(value));
  [$('project-select'), $('stage-select'), $('refresh')].forEach(el => { el.disabled = value; });
  button();
}
async function api(path, body) {
  const response = await fetch('/api/flow-console/live' + path, {
    method: body ? 'POST' : 'GET', headers: body ? {'Content-Type': 'application/json'} : {},
    ...(body ? {body: JSON.stringify(body)} : {})
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(typeof error.detail === 'string' ? error.detail : 'Ошибка ' + response.status);
  }
  return response.json();
}
function render(state) {
  project = state.project;
  $('current-stage').textContent = project.stage_label || 'Этап не указан';
  $('stage-phase').textContent = project.phase || 'Процесс Entryx';
  $('stage-select').value = project.stage;
  $('task-count').textContent = state.tasks.length;
  $('tasks').replaceChildren();
  if (!state.tasks.length) $('tasks').append(node('p', 'На этом этапе открытых задач нет.', 'empty'));
  for (const task of state.tasks) {
    const card = node('article', '', 'task');
    card.append(node('span', task.stage_label, 'tag'), node('p', task.person + ' · ' + task.role_name, 'person'), node('h3', task.title));
    if (task.planned) card.append(node('p', 'Запланировано: ' + task.planned));
    if (task.due) card.append(node('p', 'Срок: ' + task.due));
    $('tasks').append(card);
  }
  $('events').replaceChildren();
  if (!state.events.length) $('events').append(node('p', 'Событий пока нет.', 'empty'));
  for (const event of state.events) {
    const el = node('article', '', 'event');
    el.append(node('time', new Date(event.at).toLocaleString('ru-RU')), node('p', event.text));
    $('events').append(el);
  }
  button();
}
async function read() {
  const id = $('project-select').value;
  project = null;
  if (!id) {
    $('current-stage').textContent = 'Нет сделок';
    $('stage-phase').textContent = '';
    $('tasks').replaceChildren(node('p', 'В CRM пока нет сделок.', 'empty'));
    $('events').replaceChildren();
    return;
  }
  render(await api('/' + encodeURIComponent(id)));
}
async function refresh(catalog = false) {
  loading(true); message();
  try {
    if (catalog) {
      const previous = $('project-select').value;
      const data = await api('');
      $('project-select').replaceChildren(...data.projects.map(p => new Option(p.name, p.id)));
      $('stage-select').replaceChildren(...data.stages.map(s => new Option(s.label, s.key)));
      if (data.projects.some(p => p.id === previous)) $('project-select').value = previous;
    }
    await read();
  } catch (error) { project = null; message(error.message, true); }
  finally { loading(false); }
}
$('project-select').addEventListener('change', () => refresh());
$('stage-select').addEventListener('change', button);
$('refresh').addEventListener('click', () => refresh(true));
$('jump-stage').addEventListener('click', async () => {
  if (!project || busy) return;
  const id = project.id, stage = $('stage-select').value, expected_stage = project.stage;
  loading(true); message();
  try {
    const base = '/' + encodeURIComponent(id);
    const p = await api(base + '/preview', {stage, expected_stage});
    const list = items => items.length ? '\n• '+items.join('\n• ') : ' нет';
    const reason = prompt(project.name+' → '+p.stage+'\nЗакроются:'+list(p.close)+'\nСоздадутся:'+list(p.create)+'\n\nПричина изменения (обязательно, до 500 символов)');
    if (reason === null) return;
    if (!reason.trim() || reason.length > 500) return message('Укажите причину длиной до 500 символов.', true);
    if (!confirm('Применить изменения в рабочей CRM для «'+project.name+'»?\n'+reason)) return;
    const result = await api(base + '/stage', {stage, expected_stage, reason, confirmed:true, revision:p.revision});
    try { await read(); }
    catch (_) { project = null; message('Команда выполнена, но состояние не удалось загрузить. Нажмите «Перечитать данные CRM».', true); return; }
    if (!result.tasks_synced) message(result.warning, true);
    else message((result.changed ? 'Этап изменён в Twenty. ' : '') + 'Задачи обновлены. Текущий этап: ' + project.stage_label + '.');
  } catch (error) {
    try { await read(); } catch (_) { project = null; }
    message(error.message, true);
  } finally { loading(false); }
});
refresh(true);
})();
