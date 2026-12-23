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
      else if (field.name === "contactPhone" && value && !/^(?:[78])?\d{10}$/.test(value.replace(/\D/g, "")))
        issues.push([field, "Укажите телефон контакта, например 7011234567."]);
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
  window.EntryxValidation = {clear, show, inputs};
})();
