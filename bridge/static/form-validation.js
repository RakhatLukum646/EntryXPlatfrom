(() => {
  const style = document.createElement("style");
  style.textContent = `.entryx-invalid{outline:2px solid #be2a2a;outline-offset:2px;scroll-margin:80px}
.entryx-field-error{display:block;color:#a82020;font-size:.82rem;margin:4px 0 8px}`;
  document.head.append(style);

  function clear(root) {
    root.querySelectorAll(".entryx-invalid").forEach(el => {
      el.classList.remove("entryx-invalid");
      el.removeAttribute("aria-invalid");
    });
    root.querySelectorAll(".entryx-field-error").forEach(el => el.remove());
  }

  function show(issues) {
    const entries = issues.filter(([field]) => field);
    for (const [field, reason] of entries) {
      field.classList.add("entryx-invalid");
      field.setAttribute("aria-invalid", "true");
      const message = document.createElement("span");
      message.className = "entryx-field-error";
      message.textContent = reason;
      field.after(message);
    }
    const first = entries[0]?.[0];
    if (first) {
      first.focus({preventScroll:true});
      first.scrollIntoView({block:"center", behavior:"smooth"});
    }
    return entries.length > 0;
  }

  function inputs(form) {
    const issues = [];
    for (const field of form.elements) {
      if (!field.willValidate || field.closest("[hidden]")) continue;
      const value = field.value.trim();
      if (field.required && !value) issues.push([field, "Заполните это поле"]);
      else if (!field.validity.valid) issues.push([field, field.validationMessage]);
      else if (field.matches(phoneInput) && phoneError(value)) issues.push([field, phoneError(value)]);
    }
    return issues;
  }

  // Native required/min/max checks also get the same inline feedback.
  const scheduled = new WeakSet();
  document.addEventListener("invalid", event => {
    const form = event.target.form;
    if (!form) return;
    event.preventDefault();
    if (scheduled.has(form)) return;
    scheduled.add(form);
    requestAnimationFrame(() => {
      scheduled.delete(form);
      clear(form);
      show(inputs(form));
    });
  }, true);
  document.addEventListener("input", event => {
    const field = event.target;
    if (!field.classList?.contains("entryx-invalid")) return;
    field.classList.remove("entryx-invalid");
    field.removeAttribute("aria-invalid");
    if (field.nextElementSibling?.classList.contains("entryx-field-error")) field.nextElementSibling.remove();
  });
  const phoneInput = '[name="contactPhone"], [data-phone]';
  const phoneError = value => value && !/^(?:[78])?\d{10}$/.test(value.replace(/\D/g,'')) ? 'Проверьте номер: нужно 10 цифр после +7.' : '';
  function phone(value) {
    const digits = String(value ?? '').replace(/\D/g,'');
    if (!digits || digits.length > 11) return value;
    if (digits.length === 11 && !/^[78]/.test(digits)) return value;
    const national = digits.length === 11 || String(value).startsWith('+7')
      ? digits.slice(1) : digits;
    return ['+7', national.slice(0,3), national.slice(3,6), national.slice(6)].filter(Boolean).join(' ');
  }
  document.addEventListener('input', event => {
    const field = event.target;
    if (!field.matches(phoneInput) || event.isComposing) return;
    const old = field.value;
    if (event.inputType === 'insertText' && /^[78][\d\s]{0,9}$/.test(old)) return;
    const value = phone(old);
    if (old === value) return;
    const after = old.slice(field.selectionStart ?? old.length).replace(/\D/g,'').length;
    field.value = value;
    let cursor = value.length;
    for (let left=after; left>0 && cursor>0; ) if (/\d/.test(value[--cursor])) left--;
    if (event.inputType === 'deleteContentBackward' && cursor > 0 && value[cursor-1] === ' ') cursor--;
    field.setSelectionRange(cursor,cursor);
  }, true);
  document.addEventListener('change', event => {
    const field = event.target;
    if (field.matches(phoneInput) && !phoneError(field.value)) field.value = phone(field.value);
  }, true);
  window.EntryxValidation = {clear, show, inputs, phone, phoneError};
})();
// IndexedDB keeps form attachments as Files and does not consume localStorage quota.
window.EntryxFormDraft = (() => {
  let database;
  async function access(mode, operation) {
    try {
      database ??= new Promise((resolve, reject) => {
        const request = indexedDB.open('entryx-form-drafts', 1);
        request.onupgradeneeded = () => request.result.createObjectStore('drafts');
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
      const db = await database;
      return await new Promise((resolve, reject) => {
        const transaction = db.transaction('drafts', mode);
        const request = operation(transaction.objectStore('drafts'));
        transaction.oncomplete = () => resolve(request.result);
        transaction.onabort = () => reject(transaction.error);
      });
    } catch {
      return undefined;
    }
  }
  return {
    read: key => access('readonly', store => store.get(key)),
    save: (key, value) => access('readwrite', store => store.put(value, key)),
    clear: key => access('readwrite', store => store.delete(key)),
  };
})();
