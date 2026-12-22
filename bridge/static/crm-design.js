// Render reference components with live content. The layout file contains no demo text.
const layout = (() => {
  const get = (root, path = "") =>
    path === ""
      ? root
      : String(path)
          .split(".")
          .reduce((el, i) => el.children[+i], root);
  const spec = (path) => {
    const [screen, ...indices] = path.split(".");
    return indices.reduce((a, i) => a[2][i], CRM_LAYOUT.screens[screen]);
  };
  const paint = (el, path) => {
    const [tag, id] = typeof path === "string" ? spec(path) : path;
    el.classList.add("art");
    el.style.cssText = CRM_LAYOUT.styles[id];
    return el;
  };
  function build(node, deep = true) {
    if (typeof node === "string") {
      const tmp = document.createElement("template");
      tmp.innerHTML = node;
      return tmp.content.firstElementChild;
    }
    const [tag, , kids] = node,
      el = paint(document.createElement(tag), node);
    if (deep) el.append(...kids.map((n) => build(n)));
    return el;
  }
  const block = (path, deep = true) => build(spec(path), deep);
  const put = (el, path, value) => {
    get(el, path).textContent = value ?? "—";
  };
  const bind = (target, source, label) => {
    if (!source) {
      target.remove();
      return;
    }
    for (const attr of [
      "id",
      "title",
      "aria-label",
      "target",
      "rel",
      "draggable",
    ])
      if (source.hasAttribute(attr))
        target.setAttribute(attr, source.getAttribute(attr));
    Object.assign(target.dataset, source.dataset);
    if (source.hasAttribute("href") && !source.dataset.action) {
      if (target.tagName === "A") target.href = source.getAttribute("href");
      else target.dataset.go = source.getAttribute("href");
    }
    if (source.disabled) target.disabled = true;
    if (label !== null)
      target.append(
        document.createTextNode(label ?? source.textContent.trim()),
      );
    if (!["A", "BUTTON"].includes(target.tagName)) {
      target.setAttribute("role", "button");
      target.tabIndex = 0;
    }
    target.style.cursor = "pointer";
    return target;
  };
  function header(type, old) {
    const head = block(type + ".0"),
      links = old.querySelectorAll("a"),
      nav = get(head, 1);
    put(head, "0.0", "E");
    put(head, "0.1", "ENTRYX");
    bind(get(head, 0), links[0], null);
    for (let i = 0; i < 2; i++) bind(get(nav, i), links[i + 1]);
    bind(get(nav, 2), links[3], null);
    get(nav, 2).prepend("Задачи ");
    put(nav, "2.0", links[3].textContent.replace(/\D/g, "") || "0");
    const input = old.querySelector("input");
    input.className = "search-live";
    input.placeholder = "Сделка, ЖК, заказчик";
    get(head, "2.0.1").replaceWith(input);
    bind(get(head, "2.1"), links[4], null);
    if (links[4].textContent.trim()) {
      get(head, "2.1").classList.add("new-event");
      get(head, "2.1").style.position = "relative";
    }
    bind(get(head, "2.2"), links[5]);
    return head;
  }
  function overview(type, old) {
    const out = block(type + ".1"),
      row = get(out, 0),
      isSales = type === "funnel";
    put(row, 0, old.querySelector("h1").textContent);
    const tabs = get(row, 1);
    tabs.classList.add("tabs");
    const first = type === "objects" ? 1 : 0;
    const links = [...old.querySelectorAll(".tabs a")];
    tabs.replaceChildren(
      ...links.map((a, i) => {
        const active = a.classList.contains("active"),
          idx = isSales ? +active : active ? first : 1 - first;
        const item = bind(block(type + ".1.0.1." + idx), a);
        if (active) item.classList.add("active");
        return item;
      }),
    );
    if (isSales) {
      const other = get(row, "2.0"),
        links = old.querySelectorAll("a.muted");
      other.append(links[0], " · ", links[1]);
      const create = old.querySelector("[data-action=newDeal]");
      if (create) other.before(create);
      other.before(old.querySelector("[data-action=view]"));
      get(row, 2).lastElementChild.remove();
    } else
      bind(
        get(row, "2.0"),
        old.querySelector("[data-action=newRequest]"),
        "Новая заявка",
      );
    old.querySelectorAll(".tile").forEach((tile, i) => {
      const next = get(out, 1).children[i];
      next.classList.add("tile");
      [...tile.children].forEach((c, j) => put(next, j, c.textContent));
    });
    return out;
  }
  function filters(type, old) {
    const out = block(type + ".2.0"),
      chips = old.querySelectorAll("button"),
      selects = old.querySelectorAll("select");
    out.classList.add("tools");
    out.style.flexWrap = "wrap";
    chips.forEach((b, i) => {
      const chip = paint(
        get(out, i),
        type + ".2.0." + (b.classList.contains("active") ? 0 : 1),
      );
      const count = chip.firstElementChild;
      paint(
        count,
        type +
          ".2.0." +
          (b.classList.contains("active") ? 0 : Math.max(1, i)) +
          ".0",
      );
      bind(chip, b, null);
      chip.prepend(b.textContent.replace(/ \d+$/, ""));
      count.textContent = b.textContent.split(" ").pop();
    });
    selects.forEach((sel, i) => {
      const slot = out.children[chips.length + 1 + i];
      slot.prepend(sel);
      sel.className = "real-select";
    });
    if (type === "objects") {
      const input = document.createElement("input");
      input.type = "search";
      input.placeholder = "Найти ЖК";
      input.className = "search-live";
      input.value = q;
      input.oninput = () => {
        q = input.value;
        draw();
        const target = $(".tools input");
        target.focus();
        target.setSelectionRange(q.length, q.length);
      };
      out.lastElementChild.append(input);
    }
    return out;
  }
  function drawCard(old, svc) {
    const late = old.classList.contains("late"),
      ready = old.children.length === 5;
    const base = svc
      ? "service.2.1.0." + (late ? 3 : 1)
      : "funnel.2.1.1." + (late ? "2.1" : "0.1");
    const card = bind(block(base), old, null);
    card.classList.add("card");
    if (late) card.classList.add("late");
    put(card, "0.0", old.querySelector("h3").textContent);
    if (late) put(card, "0.1", old.querySelector(".delay").textContent);
    if (svc) put(card, 1, get(old, 1).textContent);
    else {
      for (let i = 0; i < 2; i++)
        put(card, "1." + i, get(old, "1." + i).textContent);
      put(card, "3.0", "Ответственный");
      put(card, "3.1", old.lastElementChild.lastChild.textContent);
    }
    const step = old.querySelector(".step");
    put(card, "2.0", step.firstElementChild.textContent);
    put(card, "2.1", step.lastChild.textContent);
    if (ready) {
      const info = block("funnel.2.1.1.4.1.2");
      put(info, 0, "Готовность");
      get(info, 1).replaceChildren(...get(old, "2.1").childNodes);
      get(card, 2).before(info);
    }
    return card;
  }
  function kanban(old, svc) {
    const board = block(svc ? "service.2.1" : "funnel.2.1", false);
    board.classList.add("board");
    board.style.width = "max-content";
    if (svc) board.classList.add("service");
    const headers = block("funnel.2.1.0", false),
      row = svc ? board : block("funnel.2.1.1", false);
    if (!svc) board.append(headers, row);
    old.querySelectorAll(".phase").forEach((part, i) => {
      const label = block("funnel.2.1.0." + Math.min(i, 4)); // шаблон знает 5 фаз; шестая («Продажа» на «Исполнении») берёт вид последней
      label.textContent = part.querySelector("label").textContent;
      let width = 0;
      part.querySelectorAll(".column").forEach((c, index) => {
        const small = c.classList.contains("narrow"),
          base = svc
            ? "service.2.1." + (small ? 4 : 0)
            : "funnel.2.1.1." +
              (small ? 6 : c.classList.contains("conditional") ? 3 : 0);
        const col = block(base, false);
        col.classList.add("column");
        Object.assign(col.dataset, c.dataset);
        width += parseFloat(col.style.width) + (index ? 8 : 0);
        if (small) {
          col.classList.add("narrow");
          bind(col, c, null);
          col.append(block(base + ".0"), block(base + ".1"));
          put(col, 0, c.firstElementChild.textContent);
          put(col, 1, c.lastChild.textContent);
        } else {
          const title = block(base + ".0");
          put(title, "0.0", c.querySelector("h3").textContent);
          put(title, "0.1", c.querySelector(".badge").textContent);
          if (!svc) put(title, 1, c.firstElementChild.lastChild.textContent);
          col.append(
            title,
            ...[...c.querySelectorAll(".card")].map((card) =>
              drawCard(card, svc),
            ),
          );
          const source = svc && $("[data-action=newRequest]");
          if (source) {
            const add = block(base + ".4");
            bind(add, source, "Заявка");
            col.append(add);
          }
        }
        row.append(col);
      });
      // Give collapsed groups enough width for their full heading.
      const minimum = { "Продажа": 0, "Производство": 112, "Отгрузка": 84, "Дорога и приёмка": 136, "Закрытие": 84, "Запуск": 64 }[label.textContent];
      if (!svc && width < minimum) {
        const cols = [...row.children].slice(-part.querySelectorAll(".column").length);
        const extra = Math.ceil((minimum - width) / cols.length);
        cols.forEach(col => col.style.width = (parseFloat(col.style.width) + extra) + "px");
        width += cols.length * extra;
      }
      label.style.width = width + "px";
      label.title = label.textContent;
      if (label.textContent) headers.append(label);
    });
    if (!headers.childElementCount) headers.remove();
    return board;
  }

  function properties(old) {
    const base = "deal.2.1.0.0",
      panel = block(base);
    panel.id = "fields";
    put(panel, "0.0", "Данные сделки");
    const edit = old.querySelector("[data-action=edit]");
    if (edit) {
      bind(get(panel, "0.1"), edit, null);
      put(panel, "0.1.0", edit.textContent);
    } else get(panel, "0.1").remove();
    const tabs = get(panel, "1.0"),
      form = old.querySelector("form");
    tabs.replaceChildren(
      ...[...old.querySelectorAll(".tabs button")].map((b) =>
        bind(
          block(base + ".1.0." + (b.classList.contains("active") ? 0 : 1)),
          b,
        ),
      ),
    );
    const data = get(panel, "1.1");
    data.replaceChildren();
    for (const heading of form.querySelectorAll("h3")) {
      const group = block(base + ".1.1.0"),
        grid = get(group, 1);
      put(group, 0, heading.textContent);
      grid.replaceChildren();
      for (const field of [...heading.nextElementSibling.children]) {
        if (field.tagName === "DETAILS") {
          grid.append(field);
          continue;
        }
        const cell = block(base + ".1.1.0.1.0");
        const title = field.firstElementChild;
        put(cell, 0, title.textContent);
        title.remove();
        get(cell, 1).append(...field.childNodes);
        grid.append(cell);
      }
      data.append(group);
    }
    if (!data.children.length) data.append("Нет заполненных полей");
    const submit = form.querySelector("button"),
      note = old.querySelector(":scope >small");
    if (note) data.append(paint(note, base + ".1.1.3"));
    form.replaceChildren(data);
    if (submit) form.append(submit);
    get(panel, 1).append(form);
    return panel;
  }
  function documentsPanel(old) {
    const base = "deal.2.1.0.1",
      panel = block(base),
      list = get(panel, "1.0");
    panel.append(old.querySelector("#discussion-docs"),old.querySelector("[data-xdeal]"));
    put(panel, "0.0", "Документы");
    put(panel, "0.1.0", old.querySelector(".badge").textContent);
    bind(get(panel, "0.1.1"), old.querySelector("button"), "Добавить");
    list.replaceChildren();
    for (const section of old.querySelectorAll("details")) {
      const group = block(base + ".1.0.0", false),
        label = block(base + ".1.0.0.0");
      label.textContent = section.querySelector("summary").textContent;
      group.append(label);
      for (const line of section.querySelectorAll(".line.spread")) {
        const files = line.querySelectorAll("a");
        if (!files.length) {
          const wait = block(base + ".1.0.1.4");
          put(wait, 1, line.firstElementChild.textContent);
          put(wait, 2, line.lastElementChild.textContent);
          group.append(wait);
        }
        for (const file of files) {
          const row = block(base + ".1.0.0.1");
          put(row, 1, line.firstElementChild.textContent);
          put(row, 2, file.parentElement.querySelector("small").textContent);
          row.title = file.textContent;
          file.textContent = "";
          file.append(row);
          group.append(file);
        }
      }
      list.append(group);
    }
    list.append(...old.querySelectorAll("p.line"));
    return panel;
  }
  function sidebar(old, index) {
    const base = "deal.2.1.1." + index;
    const summary = old.querySelector("summary"),
      content = block(base);
    put(content, 0, index ? "Лента сделки" : "Участники");
    if (index) {
      put(content, 1, summary.querySelector("small").textContent);
      put(content, "2.0", summary.querySelector(".badge").textContent);
      get(content, "2.0").classList.add("badge");
    } else {
      const faces = [...summary.querySelectorAll(".avatar")];
      get(content, 1).replaceChildren(
        ...faces.map((f, i) => {
          const w = block(base + ".1." + i);
          put(w, 0, f.textContent);
          return w;
        }),
      );
      get(content, 2).prepend(summary.lastChild.textContent);
    }
    summary.style.cssText = content.style.cssText;
    summary.style.cursor = "pointer";
    summary.replaceChildren(...content.children);
    old.classList.add("side-panel");
    return old;
  }
  function checklistPanel(old) {
    const base = "deal.2.1.0.2",
      title = block(base + ".0"),
      head = old.querySelector(".spread"),
      counts = head.lastElementChild.textContent;
    put(title, "0.0", old.firstElementChild.textContent);
    put(title, "0.1", head.firstElementChild.textContent);
    put(title, "1.0", counts);
    const [n, m] = counts.match(/\d+/g).map(Number);
    get(title, "1.1.0").style.width = (m ? (n / m) * 100 : 0) + "%";
    old.firstElementChild.remove();
    head.replaceWith(title);
    paint(old, base);
    old.querySelectorAll("[data-task]").forEach((el) => {
      const task = deal.steps[el.dataset.task],
        idx = task.done
          ? 1
          : task.compare
            ? 4
            : task.sign
              ? 7
              : task.files.length
                ? 6
                : task.fields.length
                  ? 3
                  : 8;
      const row = block(base + "." + idx),
        top = get(row, "1.0"),
        oldTop = el.firstElementChild;
      get(top, 0).append(
        {
          1: task.files.length ? "Файл" : "Готово",
          3: "Поле",
          4: "Сверка",
          6: "Файл",
          7: "Подпись",
          8: "Условие",
        }[idx],
      );
      put(top, 1, task.title);
      put(top, 2, oldTop.lastElementChild.textContent);
      const overdue = oldTop.querySelector(".delay");
      if (overdue) get(top, 2).append(overdue);
      const body = get(row, 1);
      body.replaceChildren(top);
      for (const b of el.querySelectorAll("[data-action=saveField]"))
        paint(b, base + ".3.1.1.1");
      for (const b of el.querySelectorAll("[data-action=answer]"))
        if (task.sign) paint(b, base + ".7.1.1.0");
      for (const drop of el.querySelectorAll(".drop")) {
        const input = drop.querySelector("input");
        input.style.cssText =
          "position:absolute;inset:0;width:100%;height:100%;opacity:0;cursor:pointer";
        paint(drop, base + ".6.1.1");
        drop.style.position = "relative";
        drop.style.cursor = "pointer";
        const label = drop.firstChild;
        input.onchange = () => {
          if (input.files.length) label.textContent = input.files[0].name;
        };
      }
      oldTop.remove();
      if (task.done)
        for (const doc of deal.docs.filter((f) => f.task_id === task.id)) {
          const link = block(base + ".1.1.1");
          link.firstElementChild.append(doc.name);
          link.dataset.go = "/files/" + encodeURIComponent(doc.id);
          link.style.cursor = "pointer";
          body.append(link);
        }
      body.append(...el.childNodes);
      paint(el, base + "." + idx);
      el.append(...row.children);
    });
    const footer = old.lastElementChild;
    if (footer.classList.contains("row")) paint(footer, base + ".9");
    return old;
  }
  function detailPage(type, hero, body) {
    const top = block(type + ".1"),
      crumb = hero.children[1],
      money = hero.lastElementChild.lastElementChild;
    bind(get(top, "0.0"), crumb.firstElementChild);
    put(top, "0.2", deal.stage.startsWith("SALES_") ? "Продажа" : "Исполнение");
    put(top, "0.4", deal.name);
    top.style.minHeight = "163px";
    top.style.boxSizing = "border-box";
    put(top, "1.0.0", deal.name);
    put(top, "1.0.1", hero.querySelector(".spread .muted").textContent);
    put(top, "1.1.0.0", deal.totalSource === "По акту" ? "Сумма по акту" : "Сумма договора");
    put(top, "1.1.0.1", deal.total != null ? fmt(num(deal.total)) + " ₸" : "—");
    bind(get(top, "1.1.1.0"), money.querySelector("a"), "Открыть в Entryx AI");
    bind(get(top, "1.1.1.1"), money.querySelector("button"));
    const area = block(type + ".2", false),
      strip = block(type + ".2.0"),
      prev = body.querySelector(".strip");
    strip.classList.add("strip");
    for (const i of [0, 1, 2, 3]) {
      const part = get(prev, i),
        slot = i === 1 ? "0.1.1" : "0." + i;
      put(strip, slot + ".0", part.firstElementChild.textContent);
      part.firstElementChild.remove();
      if (i === 1) {
        put(strip, "0.1.0", part.firstElementChild.textContent);
        part.firstElementChild.remove();
      }
      put(strip, slot + ".1", part.textContent.trim());
      if (type === "late" && i === 3)
        get(strip, slot + ".1").style.lineHeight = "17px";
    }
    bind(get(strip, "0.4"), prev.querySelector("button"), null).prepend(
      "Все этапы",
    );
    area.append(strip, body.querySelector("#stages"));
    if (type === "late") {
      const warning = block("late.2.1"),
        source = body.querySelector(".alert");
      warning.classList.add("alert");
      put(warning, "1.0", source.querySelector("h2").textContent);
      put(warning, "1.1", source.querySelector("p").textContent);
      const buttons = source.querySelectorAll("button");
      bind(get(warning, "2.0"), buttons[0], null).prepend("Напомнить");
      put(warning, "2.0.0", "@" + deal.person);
      bind(get(warning, "2.1"), buttons[1]);
      area.append(warning);
    }
    const grid = body.querySelector(".grid"),
      left = grid.firstElementChild,
      side = grid.lastElementChild;
    paint(grid, "deal.2.1");
    paint(left, "deal.2.1.0");
    paint(side, "deal.2.1.1");
    left.children[0].replaceWith(properties(left.children[0]));
    left.children[1].replaceWith(documentsPanel(left.children[1]));
    checklistPanel(left.children[3]);
    [...side.children].forEach(sidebar);
    area.append(grid);
    return [top, area];
  }
  function objectTable(table) {
    paint(table, "objects.2.1");
    table.style.display = "block";
    table.style.minWidth = "1140px";
    table.firstElementChild.style.display = "block";
    [...table.rows].forEach((row, i) => {
      const variant = i
        ? row.cells[4].classList.contains("danger")
          ? 1
          : row.cells[4].classList.contains("orange")
            ? 2
            : 3
        : 0;
      const base = "objects.2.1." + variant;
      paint(row, base);
      [...row.cells].forEach((cell, j) => {
        paint(cell, base + "." + j);
        if (!i)
          cell.textContent = [
            "ЖК",
            "Двери: модель · тип · количество",
            "Замки: модель · количество",
            "Сдан",
            "Гарантия",
            "Открыто",
            "Всего за период",
            "Дольше срока",
          ][j];
        if (i && [5, 7].includes(j)) {
          const n = cell.textContent;
          const count = block(base + "." + j + ".0");
          count.textContent = n;
          cell.replaceChildren(count);
        }
        if (i && j === 4 && cell.children.length) {
          const [months, left] = cell.firstChild.textContent.split(" · "),
            part = block(base + ".4"),
            width = cell.querySelector("div div")?.style.width;
          put(part, "0.0", months);
          put(part, "0.1", left || "");
          if (width) get(part, "1.0").style.width = width;
          cell.replaceChildren(...part.children);
        }
      });
    });
  }
  function render() {
    const type = serviceMode
      ? route
      : deal
        ? deal.late
          ? "late"
          : "deal"
        : "funnel";
    const [hero, body] = main.children;
    const root = block(type, false),
      head = header(type, hero.querySelector("nav"));
    root.style.width = "100%";
    root.style.lineHeight = "normal";
    root.style.fontSize = "16px";
    root.classList.add("crm-layout");
    if (!serviceMode) root.classList.add("deals");
    root.append(head);
    if (deal) root.append(...detailPage(type, hero, body));
    else {
      root.append(overview(type, hero));
      const area = block(type + ".2", false);
      area.append(filters(type, body.querySelector(".tools")));
      const board = body.querySelector(".board"),
        scroll = body.querySelector(".scroll");
      if (board) board.replaceWith(kanban(board, serviceMode));
      if (type === "objects") objectTable(scroll.querySelector("table"));
      area.append(scroll);
      root.append(area);
    }
    main.replaceChildren(root);
  }
  return { render, properties, sidebar };
})();

async function signDocuments(task) {
  const info = await api(
    "/api/crm/" + deal.id + "/signature/" + encodeURIComponent(task.id),
  );
  const result = {};
  for (const file of info.files) {
    if (!confirm("Подписать ЭЦП через NCALayer файл «" + file.name + "»?"))
      throw Error("Подписание отменено");
    const response = await fetch("/files/" + encodeURIComponent(file.id), {
      cache: "no-store",
    });
    if (!response.ok || response.redirected)
      throw Error("Не удалось прочитать файл");
    const data = (await fileData(await response.blob(), "document")).data;
    result[file.id] = await new Promise((resolve, reject) => {
      const socket = new WebSocket("wss://127.0.0.1:13579/");
      const finish = (error, value) => {
        clearTimeout(timer);
        socket.onclose = null;
        socket.close();
        error ? reject(Error(error)) : resolve(value);
      };
      const timer = setTimeout(
        () => finish("Время ожидания ЭЦП истекло"),
        120000,
      );
      socket.onclose = socket.onerror = () =>
        finish("Запустите NCALayer и повторите подписание");
      socket.onmessage = (e) => {
        try {
          const msg = JSON.parse(e.data);
          if (msg.result?.version) {
            socket.send(
              JSON.stringify({
                module: "kz.gov.pki.knca.basics",
                method: "sign",
                args: {
                  format: "cms",
                  data,
                  signingParams: { decode: true, encapsulate: false },
                  signerParams: { extKeyUsageOids: ["1.3.6.1.5.5.7.3.4"] },
                  locale: "ru",
                },
              }),
            );
            return;
          }
          const signature = msg.body?.result?.[0];
          if (msg.status && typeof signature === "string")
            finish(null, signature);
          else finish("Документ не подписан");
        } catch {
          finish("NCALayer вернул некорректный ответ");
        }
      };
    });
  }
  return result;
}
