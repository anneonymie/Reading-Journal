// Page behavior: dates, confirmations, repeating rows and the image controls.
(function () {
  "use strict";

  // Show stored UTC times in the reader's own time zone.
  const fmt = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
  document.querySelectorAll("time[data-local]").forEach((el) => {
    const d = new Date(el.getAttribute("datetime"));
    if (!isNaN(d)) el.textContent = fmt.format(d);
  });

  // Date fields are stored as UTC text; give them a local date-time picker.
  const pad = (n) => String(n).padStart(2, "0");
  const toLocalValue = (d) =>
    `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  const toUtc = (d) => d.toISOString().replace(/\.\d{3}Z$/, "Z");
  document.querySelectorAll("input.js-utc").forEach((hidden) => {
    const picker = document.createElement("input");
    picker.type = "datetime-local";
    picker.step = "1";                    // show seconds, so entries in the same minute can be put in order
    picker.max = "9999-12-31T23:59:59";   // keeps the year to 4 digits
    if (hidden.id) { picker.id = hidden.id; hidden.removeAttribute("id"); }
    if (hidden.value) {
      const d = new Date(hidden.value);
      if (!isNaN(d)) picker.value = toLocalValue(d);
    }
    picker.addEventListener("input", () => {
      if (!picker.value) { hidden.value = ""; return; }
      const d = new Date(picker.value);           // no offset = local time
      hidden.value = isNaN(d) ? "" : toUtc(d);
    });
    hidden.type = "hidden";
    hidden.after(picker);
  });

  // Ask before destructive actions: a whole form, or one button in a form.
  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (e) => {
      if (!window.confirm(form.dataset.confirm)) e.preventDefault();
    });
  });
  document.querySelectorAll("button[data-confirm]").forEach((button) => {
    button.addEventListener("click", (e) => {
      if (!window.confirm(button.dataset.confirm)) e.preventDefault();
    });
  });

  // Ctrl/Cmd + Enter posts, from one text box or from anywhere in a form.
  document.querySelectorAll("textarea[data-ctrl-enter], form[data-ctrl-enter]").forEach((el) => {
    el.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        (el.form || el).requestSubmit();
      }
    });
  });

  // New works: picking a format pre-selects its usual unit, until the unit is chosen by hand.
  const formatSelect = document.querySelector("[data-format-select]");
  const unitSelect = document.querySelector("[data-unit-select]");
  if (formatSelect && unitSelect) {
    unitSelect.addEventListener("change", () => unitSelect.setAttribute("data-touched", ""));
    const apply = () => {
      if (unitSelect.hasAttribute("data-touched")) return;
      const opt = formatSelect.selectedOptions[0];
      if (opt && opt.dataset.defaultUnit) unitSelect.value = opt.dataset.defaultUnit;
    };
    formatSelect.addEventListener("change", apply);
    apply();
  }

  // Work pages: the jump buttons appear once the journal runs past the bottom of the screen.
  const jump = document.querySelector("[data-jump]");
  if (jump) {
    const journal = jump.closest(".journal");
    const check = () => { jump.hidden = journal.getBoundingClientRect().height < window.innerHeight; };
    check();
    window.addEventListener("resize", check);
    new ResizeObserver(check).observe(journal);   // images loading and entries growing
    // The jumps are instant, not the smooth scroll used elsewhere.
    jump.addEventListener("click", (e) => {
      const link = e.target.closest("a");
      if (!link) return;
      e.preventDefault();
      const id = link.getAttribute("href").slice(1);
      if (id === "top") window.scrollTo({ top: 0, behavior: "instant" });
      else document.getElementById(id)?.scrollIntoView({ behavior: "instant" });
    });
  }

  // Month lists show "04 April". Typing picks a month by its number (4 or 04) or by its name (apr).
  document.querySelectorAll("select[data-month]").forEach((select) => {
    let typed = "";
    let timer;
    select.addEventListener("keydown", (e) => {
      if (e.key.length !== 1 || e.ctrlKey || e.metaKey || e.altKey || !/[\p{L}\d]/u.test(e.key)) return;
      e.preventDefault();
      clearTimeout(timer);
      timer = setTimeout(() => { typed = ""; }, 1000);
      typed += e.key.toLowerCase();
      const options = Array.from(select.options).filter((o) => o.value);
      const match = /^\d+$/.test(typed)
        ? options.find((o) => Number(o.value) === Number(typed))
        : options.find((o) => o.text.replace(/^\d+\s*/, "").toLowerCase().startsWith(typed));
      if (match && select.value !== match.value) {
        select.value = match.value;
        select.dispatchEvent(new Event("change", { bubbles: true }));
      }
    });
  });

  // Repeating rows (creators, alternate titles): a button that adds a blank copy of the last row.
  // Enter moves on to the next box, adding one if needed, and pasting several lines fills a box per line.
  // Each creator row's tick boxes carry its row number, so rows are renumbered after one is added.
  const MAX_PASTED_LINES = 10;
  document.querySelectorAll("[data-repeat]").forEach((set) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "secondary";
    button.textContent = set.dataset.repeat;
    const allRows = () => Array.from(set.querySelectorAll("[data-repeat-row]"));
    const textOf = (row) => row.querySelector("input:not([type=checkbox])");
    const addAfter = (after) => {
      const row = after.cloneNode(true);
      row.querySelectorAll("input").forEach((input) => {
        if (input.type === "checkbox") input.checked = false;
        else input.value = "";
      });
      after.after(row);
      allRows().forEach((r, i) => r.querySelectorAll("input").forEach((input) => {
        if (input.type === "checkbox") { input.value = String(i); return; }
        const label = input.getAttribute("aria-label");
        if (label) input.setAttribute("aria-label", label.replace(/\d+/, String(i + 1)));
      }));
      return row;
    };
    // The next row if it's blank, otherwise a new one.
    const nextBlank = (row) => {
      const rows = allRows();
      const next = rows[rows.indexOf(row) + 1];
      return next && !textOf(next).value.trim() ? next : addAfter(row);
    };
    button.addEventListener("click", () => {
      const rows = allRows();
      textOf(addAfter(rows[rows.length - 1])).focus();
    });
    set.addEventListener("keydown", (e) => {
      const row = e.target.closest("[data-repeat-row]");
      if (e.key !== "Enter" || !row || e.target !== textOf(row)) return;
      if (e.ctrlKey || e.metaKey || e.isComposing) return;   // composing: Enter picks a word in a Japanese keyboard
      e.preventDefault();
      if (e.target.value.trim()) textOf(nextBlank(row)).focus();
    });
    set.addEventListener("paste", (e) => {
      let row = e.target.closest("[data-repeat-row]");
      if (!row || e.target !== textOf(row) || !e.clipboardData) return;
      const lines = e.clipboardData.getData("text/plain").split(/\r\n|\r|\n/).map((s) => s.trim()).filter(Boolean);
      if (lines.length < 2) return;   // one line: an ordinary paste
      e.preventDefault();
      const fit = (input) => { if (input.maxLength > 0) input.value = input.value.slice(0, input.maxLength); };
      e.target.setRangeText(lines[0], e.target.selectionStart, e.target.selectionEnd, "end");
      fit(e.target);
      lines.slice(1, MAX_PASTED_LINES).forEach((line) => {
        row = nextBlank(row);
        textOf(row).value = line;
        fit(textOf(row));
      });
      textOf(row).focus();
      let note = set.querySelector(".paste-note");
      if (!note) {
        note = document.createElement("p");
        note.className = "hint paste-note";
        note.setAttribute("role", "status");
        button.before(note);
      }
      const left = lines.length - MAX_PASTED_LINES;
      note.hidden = left <= 0;
      note.textContent = left > 0
        ? `Only the first ${MAX_PASTED_LINES} lines were added. ${left} ${left === 1 ? "line was" : "lines were"} left out.` : "";
    });
    set.appendChild(button);
  });

  // Text shown as-is until Edit swaps in its form. Cancel restores the saved text and shows it again.
  document.querySelectorAll("[data-inline-edit]").forEach((box) => {
    const view = box.querySelector("[data-view]");
    const form = box.querySelector("[data-form]");
    const textarea = form.querySelector("textarea");
    box.querySelector("[data-edit]").addEventListener("click", () => {
      view.hidden = true;
      form.hidden = false;
      textarea.focus();
      textarea.setSelectionRange(textarea.value.length, textarea.value.length);
    });
    box.querySelector("[data-cancel]").addEventListener("click", () => {
      form.reset();
      form.hidden = true;
      view.hidden = false;
    });
    // A link to the page with #edit (Edit Tag in a work's tag pop-up) opens the form straight away.
    if (box.id && location.hash === `#${box.id}`) box.querySelector("[data-edit]").click();
  });

  // Images: pick, paste or drop them in; drag to reorder; × takes one off.
  // Every tile carries a hidden image_order field: a saved image's id, or "new:<n>" for the n-th
  // uploaded file. The file box is rebuilt from the new tiles in page order after every change.
  document.querySelectorAll("input[data-image-input]").forEach((input) => {
    const form = input.form;
    const grid = form.querySelector("[data-image-grid]");
    const textarea = form.querySelector("textarea[data-paste-images]");
    const fileOf = new Map();   // tile -> File, for images not saved yet

    const sync = () => {
      const tiles = Array.from(grid.children);
      const dt = new DataTransfer();
      tiles.forEach((tile) => {
        const file = fileOf.get(tile);
        if (file) {
          tile.querySelector("input").value = `new:${dt.items.length}`;
          dt.items.add(file);
        }
      });
      input.files = dt.files;
      grid.hidden = tiles.length === 0;
    };

    const add = (list) => {
      const images = Array.from(list).filter((f) => f.type.startsWith("image/"));
      images.forEach((file) => {
        const tile = document.createElement("div");
        tile.className = "image-tile";
        const order = document.createElement("input");
        order.type = "hidden";
        order.name = "image_order";
        const img = document.createElement("img");
        img.src = URL.createObjectURL(file);
        img.alt = file.name || "Image";
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "tile-remove";
        remove.textContent = "×";
        remove.setAttribute("aria-label", `Remove ${file.name || "image"}`);
        tile.append(order, img, remove);
        grid.appendChild(tile);
        fileOf.set(tile, file);
      });
      sync();
      return images.length > 0;
    };

    // × takes the tile off the page. A saved image is only dropped from the entry when the form is saved.
    grid.addEventListener("click", (e) => {
      const button = e.target.closest(".tile-remove");
      if (!button) return;
      const tile = button.closest(".image-tile");
      if (fileOf.has(tile)) {
        URL.revokeObjectURL(tile.querySelector("img").src);
        fileOf.delete(tile);
      } else {
        const gone = document.createElement("input");
        gone.type = "hidden";
        gone.name = "remove_image";
        gone.value = button.dataset.remove;
        form.appendChild(gone);
      }
      tile.remove();
      sync();
    });

    // The picker replaces the file box's contents (or empties it on Cancel); add its files, then rebuild.
    input.addEventListener("change", () => add(input.files));

    if (textarea) {
      textarea.addEventListener("paste", (e) => {
        const cd = e.clipboardData;
        if (!cd || !cd.files || !cd.files.length) return;
        const hasText = cd.types.includes("text/plain");
        if (add(cd.files) && !hasText) e.preventDefault();
      });
    }
    form.addEventListener("dragover", (e) => { e.preventDefault(); });
    form.addEventListener("drop", (e) => {
      if (e.dataTransfer && e.dataTransfer.files.length && add(e.dataTransfer.files)) e.preventDefault();
    });

    if (window.Sortable) {
      Sortable.create(grid, {
        animation: 150,
        delay: 150, delayOnTouchOnly: true,   // on a phone, press and hold to drag; a quick swipe still scrolls
        filter: "button",
        preventOnFilter: false,
        onEnd: () => sync(),
      });
    }
    sync();
  });

  // ---------- tags

  // Boxes that suggest as you type: tags (data-tag-input) and, on a tag's page, works (data-work-input).
  const TYPE_BOX = "[data-tag-input], [data-work-input]";

  // Forms marked data-swap post in the background; the server sends back the box named by
  // data-swap (e.g. #tags), which replaces the old one. Nothing else on the page reloads.
  document.addEventListener("submit", async (e) => {
    const form = e.target.closest("form[data-swap]");
    if (!form || e.defaultPrevented) return;
    e.preventDefault();
    const body = new FormData(form);
    // Adding a tag (or a work to a tag): empty the box straight away, so typing the next one can start while this one saves.
    const typing = form.matches(".tag-add, .work-add") ? form.querySelector(TYPE_BOX) : null;
    if (typing) typing.value = "";
    let response;
    try {
      response = await fetch(form.action, { method: "POST", body, headers: { "X-Partial": "1" } });
    } catch (_) {
      response = null;
    }
    if (!response || !response.ok) {   // put things back and let the page show what went wrong
      if (typing) typing.value = body.get(typing.name);
      HTMLFormElement.prototype.submit.call(form);
      return;
    }
    document.querySelector(form.dataset.swap).outerHTML = await response.text();
    if (typing) {   // carry over anything typed meanwhile, and stay ready for the next one
      const fresh = document.querySelector(form.dataset.swap).querySelector(TYPE_BOX);
      fresh.value = typing.value;
      fresh.focus();
      if (fresh.value) fresh.dispatchEvent(new Event("input", { bubbles: true }));
    }
  });

  // Tag pop-ups: one open at a time; a click elsewhere or Escape closes it.
  document.addEventListener("toggle", (e) => {
    if (e.target.matches?.("[data-tag-popup]") && e.target.open) {
      document.querySelectorAll("[data-tag-popup][open]").forEach((d) => { if (d !== e.target) d.open = false; });
      // Near the right edge of the screen, slide the pop-up left so it stays visible.
      const pop = e.target.querySelector(".tag-pop");
      pop.style.left = "0px";
      const overflow = pop.getBoundingClientRect().right - (document.documentElement.clientWidth - 8);
      if (overflow > 0) pop.style.left = `${-overflow}px`;
    }
  }, true);
  document.addEventListener("click", (e) => {
    document.querySelectorAll("[data-tag-popup][open]").forEach((d) => { if (!d.contains(e.target)) d.open = false; });
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    document.querySelectorAll("[data-tag-popup][open]").forEach((d) => { d.open = false; d.querySelector("summary").focus(); });
  });

  // Typing a tag: suggestions from the clever search appear under the box. Up/Down move through them,
  // Enter picks the highlighted one (or, with none highlighted, adds what was typed), Escape closes them.
  const suggestBox = (input) => {
    let list = input.parentElement.querySelector(".tag-suggest");
    if (!list) {
      list = document.createElement("ul");
      list.className = "tag-suggest";
      list.id = `${input.id}-suggestions`;
      list.setAttribute("role", "listbox");
      list.hidden = true;
      input.after(list);
      input.setAttribute("role", "combobox");
      input.setAttribute("aria-controls", list.id);
      input.setAttribute("aria-expanded", "false");
    }
    return list;
  };
  const closeSuggestions = (input) => {
    const list = suggestBox(input);
    list.hidden = true;
    list.innerHTML = "";
    input.setAttribute("aria-expanded", "false");
  };
  let pending = 0;
  const pick = (input, li) => {
    pending++;   // drop any suggestions still on their way
    closeSuggestions(input);
    if (input.matches("[data-work-input]")) {   // a tag's page: tag the chosen work
      input.value = li.dataset.name;
      input.form.querySelector('[name="work_id"]').value = li.dataset.workId;
      input.form.requestSubmit();
      return;
    }
    if (li.dataset.onWork) {   // nothing to add: point out the tag that's already there
      input.value = "";
      const chip = document.querySelector(`#tags [data-tag-id="${li.dataset.onWork}"]`);
      if (!chip) return;
      chip.scrollIntoView({ block: "nearest" });
      chip.classList.add("spotlight");
      chip.addEventListener("animationend", () => chip.classList.remove("spotlight"), { once: true });
      return;
    }
    input.value = li.dataset.name;
    if (!input.hasAttribute("data-fill-only")) input.form.requestSubmit();
  };
  document.addEventListener("input", async (e) => {
    const input = e.target;
    if (!input.matches?.(TYPE_BOX)) return;
    const q = input.value.trim().replace(/\s+/g, " ");
    const fillOnly = input.hasAttribute("data-fill-only");   // picking only fills the box in
    const mayCreate = !fillOnly || input.hasAttribute("data-allow-new");   // offers to create a tag that isn't there yet
    const ticket = ++pending;
    if (!q) { closeSuggestions(input); return; }
    await new Promise((r) => setTimeout(r, 120));   // wait for a pause in typing
    if (ticket !== pending) return;
    if (input.matches("[data-work-input]")) {
      let works = [];
      try {
        works = await (await fetch(`/works/suggest?${new URLSearchParams({ q, not_tag: input.dataset.notTag })}`)).json();
      } catch (_) { /* no suggestions this time */ }
      if (ticket !== pending || document.activeElement !== input) return;
      const list = suggestBox(input);
      list.innerHTML = "";
      works.forEach((w, i) => {
        const li = document.createElement("li");
        li.setAttribute("role", "option");
        li.id = `${list.id}-${i}`;
        li.dataset.name = w.title;
        li.dataset.workId = w.id;
        const name = document.createElement("span");
        name.textContent = w.title;
        const why = document.createElement("span");
        why.className = "why";
        why.textContent = w.alt ? `aka ${w.alt}` : w.format;
        li.append(name, why);
        list.appendChild(li);
      });
      list.hidden = list.children.length === 0;
      input.setAttribute("aria-expanded", String(!list.hidden));
      return;
    }
    const params = new URLSearchParams({ q });
    if (input.dataset.work) params.set("work", input.dataset.work);
    if (input.dataset.parentFor) params.set("parent_for", input.dataset.parentFor);
    let found = [];
    try {
      found = await (await fetch(`/tags/suggest?${params}`)).json();
    } catch (_) { /* no suggestions this time */ }
    if (ticket !== pending || document.activeElement !== input) return;
    const list = suggestBox(input);
    list.innerHTML = "";
    const exact = found.some((s) => s.name.toLowerCase() === q.toLowerCase()
      || (s.alias || "").toLowerCase() === q.toLowerCase());   // the typed text is already a tag: nothing to create
    found.forEach((s, i) => {
      const li = document.createElement("li");
      li.setAttribute("role", "option");
      li.id = `${list.id}-${i}`;
      // An alias match adds the tag by that alias, so the work shows e.g. "M/M (Boys' Love)".
      // Choosing a parent fills in the tag's own name.
      li.dataset.name = fillOnly ? s.name : s.alias || s.name;
      const dot = document.createElement("span");
      dot.className = "swatch";
      dot.style.setProperty("--cat", s.color);
      const name = document.createElement("span");
      name.textContent = s.alias || s.name;
      const why = document.createElement("span");
      why.className = "why";
      why.textContent = s.on_work ? (s.alias ? `Already tagged as ${s.name}` : "Already tagged") : s.alias ? `aka ${s.name}`
        : s.parent_of ? `parent of ${s.parent_of}` : s.similar_to ? `often with ${s.similar_to}` : s.category;
      if (s.on_work) {
        li.dataset.onWork = s.id;
        li.classList.add("on-work");
      }
      if ([s.name, s.alias || ""].some((n) => n.toLowerCase() === q.toLowerCase())) li.dataset.exact = "1";
      li.append(dot, name, why);
      list.appendChild(li);
    });
    if (!exact && mayCreate) {
      const li = document.createElement("li");
      li.setAttribute("role", "option");
      li.id = `${list.id}-new`;
      li.className = "create";
      li.dataset.name = q;
      li.textContent = `Create “${q}” (Uncategorized)`;
      list.appendChild(li);
    }
    list.hidden = list.children.length === 0;
    input.setAttribute("aria-expanded", String(!list.hidden));
  });
  document.addEventListener("keydown", (e) => {
    const input = e.target;
    if (!input.matches?.(TYPE_BOX)) return;
    const list = suggestBox(input);
    const items = Array.from(list.children);
    const current = items.findIndex((li) => li.getAttribute("aria-selected") === "true");
    if ((e.key === "ArrowDown" || e.key === "ArrowUp") && items.length && !list.hidden) {
      e.preventDefault();
      const next = e.key === "ArrowDown" ? Math.min(current + 1, items.length - 1) : Math.max(current - 1, 0);
      items.forEach((li, i) => li.setAttribute("aria-selected", String(i === next)));
      input.setAttribute("aria-activedescendant", items[next].id);
    } else if (e.key === "Enter" && !list.hidden && !e.ctrlKey && !e.metaKey) {
      // With none highlighted, a tag typed in full that's already on the work is pointed out instead of added.
      // A work box takes the first suggestion.
      const li = items[current] || items.find((i) => i.dataset.exact && i.dataset.onWork)
        || (input.matches("[data-work-input]") ? items[0] : null);
      if (!li) return;
      e.preventDefault();
      pick(input, li);
    } else if (e.key === "Escape" && !list.hidden) {
      e.stopPropagation();
      closeSuggestions(input);
    }
  });
  document.addEventListener("mousedown", (e) => {
    const li = e.target.closest(".tag-suggest li");
    if (li) {
      e.preventDefault();   // keep focus in the box
      pick(li.closest(".tag-input-wrap").querySelector(TYPE_BOX), li);
    }
  });
  document.addEventListener("focusout", (e) => {
    if (e.target.matches?.(TYPE_BOX)) closeSuggestions(e.target);
  });

  // Edit Tag: the 🔗 link is only for a content warning, so it's grayed out and unticked while the CW box
  // is unticked. Ticking CW again brings back the link as it was.
  document.querySelectorAll("[data-cw-link-box]").forEach((link) => {
    const cw = link.form.querySelector("[data-cw-box]");
    let wanted = link.checked;
    link.addEventListener("change", () => { wanted = link.checked; });
    link.form.addEventListener("reset", () => { wanted = link.defaultChecked; });
    const sync = () => {
      link.disabled = !cw.checked;
      link.checked = cw.checked && wanted;
      link.closest("label").title = cw.checked ? "" : "Only a content warning can pass its warning to its sub-tags.";
    };
    cw.addEventListener("change", sync);
    link.form.addEventListener("reset", () => setTimeout(sync));
    sync();
  });

  // Edit Tag and a new tag's pop-up: putting a tag inside a CW tag asks whether to make it a CW too.
  // (Runs first, before a pop-up's form is sent in the background.)
  document.addEventListener("submit", (e) => {
    const form = e.target.closest?.("form[data-tag-form]");
    if (!form || (e.submitter && e.submitter.hasAttribute("formaction"))) return;   // Delete tag
    const parent = form.querySelector("[data-parent-input]");
    const cw = form.querySelector('input[name="cw"]');
    if (!parent || !cw) return;
    const name = parent.value.trim();
    if (!name || name.toLowerCase() === parent.defaultValue.trim().toLowerCase() || cw.checked) return;
    const cwNames = JSON.parse(form.dataset.cwNames).map((n) => n.toLowerCase());
    if (cwNames.includes(name.toLowerCase())
        && window.confirm(`${name} is a content warning. Mark ${form.dataset.tagName} as a content warning too?`)) {
      cw.checked = true;
    }
  }, true);

  // Edit Tag: saved aliases. Rename and × only mark what should happen; saving the tag does it.
  const aliasDialog = document.querySelector("[data-alias-dialog]");
  document.querySelectorAll("[data-alias-row]").forEach((row) => {
    const part = (name) => row.querySelector(`[data-alias-${name}]`);
    const now = row.querySelector('[name="alias_now"]');
    const remove = row.querySelector('[name="alias_remove"]');
    const alias = row.dataset.alias;
    const works = Number(row.dataset.works);
    const tag = now.form.dataset.tagName;
    const count = works === 1 ? "1 work" : `${works} works`;

    const show = (status) => {
      const renamed = now.value !== alias;
      row.classList.toggle("removed", !!remove.value);
      now.hidden = true;
      part("label").hidden = false;
      part("label").textContent = now.value;
      part("rename").hidden = part("remove").hidden = part("show").parentElement.hidden = !!remove.value;
      part("undo").hidden = !remove.value && !renamed;
      part("status").textContent = status || (renamed ? `Renamed from ${alias} when saved${works ? `, on ${count}` : ""}.` : "");
    };
    const reset = () => { now.value = alias; remove.value = ""; show(); };
    now.form.addEventListener("reset", () => setTimeout(reset));   // Cancel, once the boxes are back to their saved text

    part("rename").addEventListener("click", () => {
      part("label").hidden = part("rename").hidden = true;
      now.hidden = false;
      now.focus();
      now.select();
    });
    const finish = () => {
      if (now.hidden) return;
      now.value = now.value.trim().replace(/\s+/g, " ") || alias;   // left blank: not renamed
      show();
    };
    now.addEventListener("blur", finish);
    now.addEventListener("keydown", (e) => {
      if (e.isComposing || e.ctrlKey || e.metaKey) return;
      if (e.key === "Escape") now.value = alias;
      if (e.key !== "Enter" && e.key !== "Escape") return;
      e.preventDefault();
      finish();
      part("rename").focus();
    });
    part("undo").addEventListener("click", () => { reset(); part("rename").focus(); });

    part("remove").addEventListener("click", () => {
      const done = (choice) => {
        now.value = alias;
        remove.value = choice;
        const what = { plain: `${count} will be tagged just ${tag}.`, child: `${alias} will be a sub-tag of ${tag}, on ${count}.`,
                       untag: `${count} will lose the tag.` }[choice];
        show(works ? `Removed when saved. ${what}` : "Removed when saved.");
        part("undo").focus();
      };
      if (!works) { done("plain"); return; }
      const them = works === 1 ? "it" : "them";
      aliasDialog.querySelector("[data-question]").textContent =
        `${count} ${works === 1 ? "is" : "are"} tagged ${alias} (${tag}). What should happen to ${them}?`;
      const labels = { plain: `Tag ${them} just ${tag}`, child: `Make ${alias} a sub-tag of ${tag}`,
                       untag: `Remove the tag from ${them}. Any reasons written for it are deleted.` };
      aliasDialog.querySelectorAll('[name="works"]').forEach((radio) => {
        radio.checked = radio.value === "plain";
        radio.nextElementSibling.textContent = labels[radio.value];
      });
      aliasDialog.returnValue = "";
      aliasDialog.onclose = () => {
        if (aliasDialog.returnValue === "remove") done(aliasDialog.querySelector('[name="works"]:checked').value);
        else part("remove").focus();
      };
      aliasDialog.showModal();
    });
  });

  // Tags page: drag categories into order; the new order saves straight away.
  const categoryList = document.querySelector("[data-category-list]");
  if (categoryList && window.Sortable) {
    Sortable.create(categoryList, {
      animation: 150,
      draggable: ".category[data-id]",
      handle: ".category-head h2",
      delay: 150, delayOnTouchOnly: true,
      onEnd: () => {
        const body = new FormData();
        categoryList.querySelectorAll(".category[data-id]").forEach((s) => body.append("order", s.dataset.id));
        fetch("/categories/order", { method: "POST", body, headers: { "X-Partial": "1" } });
      },
    });
  }
})();
