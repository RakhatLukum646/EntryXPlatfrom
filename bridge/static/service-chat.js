/* A chat instance belongs to one rendered card. All text from the model is rendered as text. */
window.serviceChat = {
  async mount(kind, id, api, onDraft) {
    const host = document.getElementById('service-chat');
    if (!host) return;
    host.innerHTML = '<h2>Бот сервиса</h2><p class="service-sub">Вопросы по этой карточке и подготовка задач</p><div class="service-chat-messages" aria-live="polite"></div><p class="service-chat-error" role="alert"></p><form class="service-form"><label>Сообщение боту<textarea name="question" required maxlength="4000" rows="2" placeholder="Что осталось сделать по этой заявке?"></textarea></label><button class="service-button primary" type="submit">Отправить</button></form>';
    if (typeof onDraft !== 'function') host.querySelector('.service-sub').textContent = 'Вопросы по выбранной заявке';
    const messages = host.querySelector('.service-chat-messages');
    const error = host.querySelector('.service-chat-error');
    const form = host.querySelector('form');
    const field = form.elements.question;
    const send = form.querySelector('button');
    let sending = false, pending = null;
    function add(text, who, task) {
      const bubble = document.createElement('div');
      bubble.className = 'service-chat-message ' + who;
      const label = document.createElement('small');
      label.textContent = who === 'user' ? 'Вы' : 'Бот сервиса';
      const body = document.createElement('p');
      body.textContent = text;
      bubble.append(label, body);
      if (task) {
        const preview = document.createElement('p');
        preview.textContent = 'Задача: ' + task.title + (task.assignee ? '\nИсполнитель: ' + task.assignee : '') + (task.due_date ? '\nСрок: ' + task.due_date : '');
        if (typeof onDraft !== 'function') { bubble.append(preview); messages.append(bubble); return bubble; }
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'service-button';
        button.textContent = 'Проверить и создать задачу';
        button.addEventListener('click', () => onDraft(task));
        bubble.append(preview, button);
      }
      messages.append(bubble);
      return bubble;
    }
    send.disabled = true;
    try {
      const data = await api(kind + '/' + id + '/chat');
      if (!host.isConnected) return;
      for (const turn of data.turns) {
        add(turn.query, 'user');
        add(turn.answer, 'bot', turn.task);
      }
      if (!data.configured) {
        error.textContent = 'Бот сервиса ещё не подключён к Dify.';
        field.disabled = true;
        return;
      }
      send.disabled = false;
    } catch (e) {
      if (!host.isConnected) return;
      error.textContent = e.message;
      // A history error must not silently erase an existing dialogue.
      field.disabled = true;
      return;
    }
    form.addEventListener('submit', async e => {
      e.preventDefault();
      const query = field.value.trim();
      if (sending || !query) return;
      if (!pending || pending.query !== query) pending = {id: crypto.randomUUID(), query};
      sending = true;
      send.disabled = true;
      field.disabled = true;
      send.textContent = 'Бот отвечает…';
      error.textContent = '';
      const userBubble = add(query, 'user');
      try {
        const result = await api(kind + '/' + id + '/chat', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(pending)});
        if (!host.isConnected) return;
        add(result.answer, 'bot', result.task);
        field.value = '';
        pending = null;
      } catch (err) {
        if (!host.isConnected) return;
        userBubble.remove();
        error.textContent = err.message;
      } finally {
        sending = false;
        field.disabled = false;
        send.disabled = false;
        send.textContent = 'Отправить';
      }
    });
  }
};
