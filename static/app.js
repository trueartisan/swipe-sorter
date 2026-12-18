(() => {
  const statusScreen = document.getElementById("status-screen");
  const mainScreen = document.getElementById("main-screen");
  const progressFill = document.getElementById("progress-fill");
  const progressText = document.getElementById("progress-text");
  const statsEl = document.getElementById("stats");
  const cardStack = document.getElementById("card-stack");
  const emptyMsg = document.getElementById("empty-msg");
  const stampKeep = document.getElementById("stamp-keep");
  const stampDelete = document.getElementById("stamp-delete");

  const QUEUE_SIZE = 4;
  let queue = [];
  let cards = [];
  let busy = false;
  let dragging = null;
  let wheelAccumX = 0;
  let wheelTimer = null;
  let wheelCooldown = false;

  function logClient(msg) {
    try {
      fetch("/api/clientlog", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ msg: String(msg).slice(0, 1500) }) }).catch(() => {});
    } catch (_) {}
  }
  window.addEventListener("error", (e) => logClient(`JS error: ${e.message} @ ${e.filename}:${e.lineno}`));
  window.addEventListener("unhandledrejection", (e) => logClient(`JS error (async): ${e.reason && (e.reason.stack || e.reason)}`));

  const setupScreen = document.getElementById("setup-screen");
  const byeScreen = document.getElementById("bye-screen");
  const folderListEl = document.getElementById("folder-list");
  const startBtn = document.getElementById("btn-start");
  const setupError = document.getElementById("setup-error");
  let chosenFolders = [];
  let recentFolders = [];

  function show(screen) {
    for (const el of [setupScreen, statusScreen, mainScreen, byeScreen]) {
      el.classList.toggle("hidden", el !== screen);
    }
  }

  async function postJSON(url, body) {
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    let data = {};
    try { data = await r.json(); } catch (_) {}
    return data;
  }

  async function pollStatus() {
    let s;
    try {
      s = await (await fetch("/api/status")).json();
    } catch (_) {
      setTimeout(pollStatus, 1000);
      return;
    }
    if (s.mode === "ready") {
      show(mainScreen);
      await refreshStats();
      await fillQueue();
      return;
    }
    if (s.mode === "setup") {
      recentFolders = s.recent || [];
      renderSetup(s.error);
      show(setupScreen);
      return;
    }
    show(statusScreen);
    const p = s.progress || { scanned: 0, total: 0 };
    const pct = p.total ? Math.round((p.scanned / p.total) * 100) : 0;
    progressFill.style.width = pct + "%";
    progressText.textContent = p.total ? `${p.scanned} / ${p.total} files scanned` : "Finding files…";
    setTimeout(pollStatus, 400);
  }

  function baseName(f) {
    const norm = String(f).replace(/\\/g, "/").replace(/\/+$/, "");
    const parts = norm.split("/");
    return parts[parts.length - 1] || f;
  }

  function renderSetup(error) {
    const recentBox = document.getElementById("recent-box");
    recentBox.classList.toggle("hidden", recentFolders.length === 0);
    const recentListEl = document.getElementById("recent-list");
    recentListEl.innerHTML = "";
    recentFolders.forEach((f, i) => {
      if (i > 0) recentListEl.appendChild(document.createTextNode("  ·  "));
      const span = document.createElement("span");
      span.textContent = baseName(f);
      span.title = f;
      recentListEl.appendChild(span);
    });
    folderListEl.innerHTML = "";
    chosenFolders.forEach((f, i) => {
      const li = document.createElement("li");
      const name = document.createElement("span");
      name.textContent = baseName(f);
      name.title = f;
      const rm = document.createElement("button");
      rm.textContent = "✕";
      rm.className = "link";
      rm.onclick = () => { chosenFolders.splice(i, 1); renderSetup(); };
      li.appendChild(name);
      li.appendChild(rm);
      folderListEl.appendChild(li);
    });
    startBtn.classList.toggle("hidden", chosenFolders.length === 0);
    setupError.textContent = error || "";
  }

  function addFolder(f) {
    f = (f || "").trim().replace(/^"|"$/g, "");
    if (f && !chosenFolders.includes(f)) chosenFolders.push(f);
    renderSetup();
  }

  async function startWith(folders) {
    setupError.textContent = "";
    const res = await postJSON("/api/start", { folders });
    if (!res.ok) {
      setupError.textContent = res.error || "Couldn't start.";
      return;
    }
    chosenFolders = [];
    show(statusScreen);
    pollStatus();
  }

  document.getElementById("btn-pick").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "Folder window is open… (check your taskbar)";
    const res = await postJSON("/api/pick_folder");
    btn.disabled = false;
    btn.textContent = "📁 Choose folder…";
    if (res.ok && res.path) addFolder(res.path);
    else if (!res.ok) { setupError.textContent = res.error; }
  });
  startBtn.addEventListener("click", () => startWith(chosenFolders));
  document.getElementById("btn-continue").addEventListener("click", () => startWith(recentFolders));

  document.getElementById("btn-change").addEventListener("click", async () => {
    const res = await postJSON("/api/change_folder");
    if (res.ok) { queue = []; cardStack.innerHTML = ""; closeCompare(true); pollStatus(); }
  });

  async function quit() {
    await postJSON("/api/shutdown");
    show(byeScreen);
    setTimeout(() => window.close(), 400);
  }
  document.getElementById("btn-quit").addEventListener("click", quit);
  document.getElementById("btn-quit-setup").addEventListener("click", quit);

  setInterval(() => { fetch("/api/ping").catch(() => {}); }, 10000);
  fetch("/api/ping").catch(() => {});

  var statsBase = "";
  function showLook(lk) {
    lk = lk || {};
    const t = lk.state === "running" ? `   ·   🔍 look-alikes ${lk.done}/${lk.total}`
      : (lk.state === "done" && lk.restart) ? "   ·   🔍 look-alikes ready: restart the app to link them"
      : (lk.state === "off" && lk.reason) ? "   ·   🔍 look-alikes off: " + lk.reason : "";
    statsEl.textContent = statsBase + t;
  }
  setInterval(async () => {
    try { showLook(await (await fetch("/api/look")).json()); } catch (_) {}
  }, 5000);

  async function refreshStats() {
    const r = await fetch("/api/stats");
    const s = await r.json();
    statsBase =
      `${s.kept + s.deleted + s.moved} / ${s.total}  ·  ✓ ${s.kept}  ·  ✕ ${s.deleted}` +
      (s.moved ? `  ·  ➜ ${s.moved} sorted to folders` : "") +
      `   ·   📁 ${s.in_folder} in folder  ·  🗑 ${s.in_trash} in trash`;
    showLook(s.look);
    renderFolders(s.slots || []);
    return s;
  }

  const gridBefore = document.getElementById("grid-before");
  const gridAfter = document.getElementById("grid-after");
  const railBefore = document.getElementById("rail-before");
  const viewer = document.getElementById("viewer");
  const viewerMedia = document.getElementById("viewer-media");
  const viewerInfo = document.getElementById("viewer-info");
  const THUMB_MIN = 120;
  let railReq = 0;
  let thumbCache = new Map();

  const PER_SIDE = 24;
  const RAIL_FETCH = 120;
  let railCols = 1;
  function lazyLoader(root) {
    const io = new IntersectionObserver((entries) => {
      for (const en of entries) {
        if (!en.isIntersecting) continue;
        const m = en.target;
        if (m.dataset.src) { m.src = m.dataset.src; delete m.dataset.src; }
        io.unobserve(m);
      }
    }, { root, rootMargin: "300px 0px" });
    return io;
  }
  const lazyBefore = lazyLoader(gridBefore);
  const lazyAfter = lazyLoader(gridAfter);
  function observeLazy(grid, mine, other) {
    grid.querySelectorAll("[data-src]").forEach((m) => { other.unobserve(m); mine.observe(m); });
  }
  function railCapacity() {
    const MIN_SIZE = 90;
    const w = gridBefore.clientWidth;
    const h = railBefore.clientHeight - 28;
    if (railBefore.clientWidth < 80 || h < 160) return 0;
    let best = { size: 0, cols: 1, count: 0 };
    const maxCols = Math.max(1, Math.floor((w + 8) / (MIN_SIZE + 8)));
    const fsize = Math.max(70, Math.floor((w - 16) / 3));
    for (let cols = 1; cols <= maxCols; cols++) {
      const size = Math.floor((w - (cols - 1) * 8) / cols);
      if (size < MIN_SIZE) break;
      const folderH = fsize + 26;
      const rows = Math.floor((h - folderH + 8) / (size + 8));
      if (rows < 1) continue;
      const count = Math.min(PER_SIDE, rows * cols);
      if (count > best.count || (count === best.count && size > best.size)) {
        best = { size, cols, count };
      }
    }
    if (best.count === 0 || best.size < MIN_SIZE) return 0;
    const tpl = `repeat(${best.cols}, ${best.size}px)`;
    gridBefore.style.gridTemplateColumns = gridAfter.style.gridTemplateColumns = tpl;
    gridBefore.style.setProperty("--thumb", best.size + "px");
    gridAfter.style.setProperty("--thumb", best.size + "px");
    railBefore.style.setProperty("--fsize", fsize + "px");
    railCols = best.cols;
    return best.count;
  }

  function fmtTime(date) {
    const m = /^(\d{4}):(\d{2}):(\d{2}) (\d{2}):(\d{2})/.exec(date || "");
    if (!m) return date || "";
    const mon = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"][+m[2] - 1];
    return `${+m[3]} ${mon} ${m[1]}, ${m[4]}:${m[5]}`;
  }

  function thumbEl(item) {
    const box = document.createElement("button");
    box.className = "thumb " + item.status + (item.match ? " match-" + item.match : "");
    box.dataset.id = item.id;
    box.title = fmtTime(item.date);
    let media;
    if (item.kind === "video") {
      media = document.createElement("video");
      media.dataset.src = `/api/media/${item.id}#t=0.5`;
      media.preload = "metadata";
      media.muted = true;
    } else {
      media = document.createElement("img");
      media.dataset.src = `/api/thumb/${item.id}`;
    }
    box.appendChild(media);
    const label = document.createElement("span");
    label.className = "t-time";
    label.textContent = item.size ? fmtSize(item.size) : "";
    box.appendChild(label);
    if (item.status === "keep" || item.status === "delete" || item.status === "move") {
      const b = document.createElement("span");
      b.className = "t-status";
      b.textContent = item.status === "keep" ? "✓" : item.status === "move" ? "→" + item.slot : "✕";
      box.appendChild(b);
    }
    if (item.match) {
      const b = document.createElement("span");
      b.className = "t-match";
      b.textContent = item.match === "exact" ? "SAME FILE" : item.match === "look" ? (item.best ? "★ BEST" : "LOOK-ALIKE") : "LOOKS SAME";
      box.appendChild(b);
    }
    if (item.kind === "video") {
      const b = document.createElement("span");
      b.className = "t-video";
      b.textContent = "▶";
      box.appendChild(b);
    }
    attachThumbPointer(box, item);
    return box;
  }

  function railAnchor(grid) {
    if (grid.scrollTop <= 0) return null;
    const gTop = grid.getBoundingClientRect().top;
    for (const el of grid.children) {
      const r = el.getBoundingClientRect();
      if (r.bottom > gTop) return { id: el.dataset.id, offset: r.top - gTop };
    }
    return null;
  }
  function restoreRailAnchor(grid, a) {
    if (!a) return;
    const el = Array.from(grid.children).find((c) => c.dataset.id === a.id);
    if (!el) return;
    grid.scrollTop += (el.getBoundingClientRect().top - grid.getBoundingClientRect().top) - a.offset;
  }

  async function loadRails() {
    const n = railCapacity();
    if (!n) { gridBefore.innerHTML = ""; gridAfter.innerHTML = ""; return; }
    const fetchN = Math.max(n, Math.floor(RAIL_FETCH / railCols) * railCols);
    const my = ++railReq;
    let data;
    try {
      const parked = [slots.a, slots.b].filter(Boolean).map((s) => s.id).join(",");
      data = await (await fetch(`/api/neighbors?before=${fetchN}&after=${fetchN}&parked=${parked}`)).json();
    } catch (_) { return; }
    if (my !== railReq) return;
    const next = new Map();
    const get = (it) => {
      const key = `${it.id}|${it.status}|${it.match}|${it.best}`;
      const el = thumbCache.get(key) || thumbEl(it);
      next.set(key, el);
      return el;
    };
    const anchorBefore = railAnchor(gridBefore);
    const anchorAfter = railAnchor(gridAfter);
    gridBefore.replaceChildren(...data.before.slice().reverse().map(get));
    gridAfter.replaceChildren(...data.after.map(get));
    restoreRailAnchor(gridBefore, anchorBefore);
    restoreRailAnchor(gridAfter, anchorAfter);
    observeLazy(gridBefore, lazyBefore, lazyAfter);
    observeLazy(gridAfter, lazyAfter, lazyBefore);
    for (const [key, el] of thumbCache) {
      if (!next.has(key)) {
        const m = el.querySelector("img, video");
        if (m) { lazyBefore.unobserve(m); lazyAfter.unobserve(m); }
      }
    }
    thumbCache = next;
  }

  function openViewer(item) {
    viewerMedia.innerHTML = "";
    let media;
    if (item.kind === "video") {
      media = document.createElement("video");
      media.src = `/api/media/${item.id}`;
      media.controls = true;
      media.autoplay = true;
    } else {
      media = document.createElement("img");
      media.src = `/api/preview/${item.id}`;
    }
    viewerMedia.appendChild(media);
    const status = { keep: "Kept ✓", delete: "In trash ✕", move: "Moved to folder " + item.slot, pending: "Not sorted yet" }[item.status] || "";
    viewerInfo.textContent = `${fmtTime(item.date)}  ·  ${status}` +
      (item.match === "exact" ? "  ·  same file as current" : item.match === "similar" ? "  ·  looks the same as current" : item.match === "look" ? "  ·  look-alike of current" : "");
    viewer.classList.remove("hidden");
  }
  function closeViewer() {
    viewer.classList.add("hidden");
    viewerMedia.innerHTML = "";
  }
  viewer.addEventListener("click", closeViewer);
  window.addEventListener("keydown", (e) => {
    if (!viewer.classList.contains("hidden")) {
      if (e.key === "Escape" || e.key === " ") closeViewer();
      e.stopImmediatePropagation();
      e.preventDefault();
    }
  }, true);
  let resizeTimer;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(loadRails, 200);
  });

  const slotEls = { a: document.getElementById("slot-a"), b: document.getElementById("slot-b") };
  const slots = { a: null, b: null };
  const folderEls = {
    f1: document.getElementById("fslot-1"),
    f2: document.getElementById("fslot-2"),
    f3: document.getElementById("fslot-3"),
  };
  const allDropEls = { ...slotEls, ...folderEls };
  const FOLDER_DRAG_OPACITY = "0.25";
  function setHover(k) {
    for (const s of Object.keys(allDropEls)) allDropEls[s].classList.toggle("hover", s === k);
  }
  function isTyping(e) {
    const t = e.target;
    return !!t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable);
  }

  function isParked(id) {
    return (slots.a && slots.a.id === id) || (slots.b && slots.b.id === id);
  }

  function frontItem() {
    return queue.find((it) => !isParked(it.id));
  }
  const compareEl = document.getElementById("compare");
  const cmpError = document.getElementById("cmp-error");

  function slotAt(x, y) {
    for (const k of Object.keys(allDropEls)) {
      const r = allDropEls[k].getBoundingClientRect();
      if (x >= r.left - 12 && x <= r.right + 12 && y >= r.top - 12 && y <= r.bottom + 12) return k;
    }
    return null;
  }

  function attachThumbPointer(box, item) {
    box.addEventListener("click", () => { if (!box._justDragged) openViewer(item); });
    box.addEventListener("pointerdown", (e) => {
      if (e.button) return;
      e.preventDefault();
      const st = { x: e.clientX, y: e.clientY, dragging: false, ghost: null };
      box.setPointerCapture(e.pointerId);
      const move = (ev) => {
        if (!st.dragging && Math.hypot(ev.clientX - st.x, ev.clientY - st.y) > 8) {
          st.dragging = true;
          st.ghost = document.createElement("div");
          st.ghost.className = "drag-ghost";
          const img = box.querySelector("img, video");
          if (img) st.ghost.appendChild(img.cloneNode());
          document.body.appendChild(st.ghost);
          document.body.classList.add("dragging-thumb");
        }
        if (st.dragging) {
          st.ghost.style.left = ev.clientX - 45 + "px";
          st.ghost.style.top = ev.clientY - 45 + "px";
          const k = slotAt(ev.clientX, ev.clientY);
          setHover(k);
          st.ghost.style.opacity = (k && k[0] === "f") ? FOLDER_DRAG_OPACITY : "";
        }
      };
      const up = (ev) => {
        box.removeEventListener("pointermove", move);
        box.removeEventListener("pointerup", up);
        box.removeEventListener("pointercancel", up);
        document.body.classList.remove("dragging-thumb");
        setHover(null);
        if (st.dragging) {
          st.ghost.remove();
          box._justDragged = true;
          setTimeout(() => { box._justDragged = false; }, 50);
          const k = slotAt(ev.clientX, ev.clientY);
          if (k && ev.type === "pointerup") putInSlot(item, k);
        }
      };
      box.addEventListener("pointermove", move);
      box.addEventListener("pointerup", up);
      box.addEventListener("pointercancel", up);
    });
  }

  function renderSlot(k) {
    const el = slotEls[k], item = slots[k];
    el.innerHTML = "";
    el.classList.toggle("filled", !!item);
    if (!item) {
      const hint = document.createElement("span");
      hint.className = "slot-hint";
      hint.innerHTML = k === "a" ? "Drag a photo here<br>to compare" : "Compare here";
      el.appendChild(hint);
      return;
    }
    const m = item.kind === "video" ? document.createElement("video") : document.createElement("img");
    m.src = item.kind === "video" ? `/api/media/${item.id}#t=0.5` : `/api/thumb/${item.id}`;
    if (item.kind === "video") { m.preload = "metadata"; m.muted = true; }
    el.appendChild(m);
    const x = document.createElement("button");
    x.className = "slot-clear";
    x.textContent = "✕";
    x.title = "Remove";
    x.addEventListener("click", (e) => { e.stopPropagation(); slots[k] = null; renderSlot(k); });
    el.appendChild(x);
  }

  function putInSlot(item, k) {
    if (k && k[0] === "f") { moveToFolder(item.id, Number(k.slice(1))); return; }
    logClient(`box ${k} <- ${item.id}`);
    const other = k === "a" ? "b" : "a";
    if (slots[other] && slots[other].id === item.id) return;
    if (!k || (slots[k] && !slots[other])) k = slots[k] ? other : k;
    slots[k] = item;
    renderSlot(k);
    const card = cards.find((c) => c.dataset.id === item.id);
    if (card) {
      card.style.transition = "transform .2s ease-out, opacity .2s ease-out";
      card.style.transform = "translate(160%, 0) rotate(10deg)";
      card.style.opacity = "0";
      card.style.pointerEvents = "none";
      setTimeout(renderStack, 200);
    }
    if (slots.a && slots.b) openCompare();
  }

  function compareCurrent() {
    const it = frontItem();
    if (!it) return;
    putInSlot({ id: it.id, kind: it.kind, date: it.date, status: "pending" }, slots.b ? "a" : "b");
  }
  document.getElementById("btn-compare").addEventListener("click", compareCurrent);

  function fmtSize(b) {
    return b >= 1048576 ? (b / 1048576).toFixed(1) + " MB" : Math.round(b / 1024) + " KB";
  }

  async function openCompare() {
    cmpError.textContent = "";
    cmpError.classList.remove("note");
    compareEl.classList.remove("pick-a", "pick-b");
    const pair = [slots.a, slots.b];
    [["cmp-a", pair[0]], ["cmp-b", pair[1]]].forEach(([elId, it]) => {
      const pane = document.getElementById(elId);
      const media = pane.querySelector(".cmp-photo");
      media.innerHTML = "";
      media.style.transform = "";
      const m = document.createElement(it.kind === "video" ? "video" : "img");
      if (it.kind === "video") { m.src = `/api/media/${it.id}`; m.controls = true; m.muted = true; }
      else m.src = `/api/preview/${it.id}`;
      media.appendChild(m);
      pane.querySelector(".cmp-info").textContent = fmtTime(it.date);
    });
    compareEl.classList.remove("hidden");
    logClient("compare opened");

    let ia, ib;
    try {
      [ia, ib] = await Promise.all(pair.map(async (it) => {
        const r = await fetch(`/api/info/${it.id}`);
        if (!r.ok) throw new Error(`info ${r.status}`);
        return r.json();
      }));
    } catch (e) {
      logClient("compare details failed: " + e);
      return;
    }
    if (compareEl.classList.contains("hidden") || slots.a !== pair[0] || slots.b !== pair[1]) return;
    const px = (i) => (i.width && i.height ? i.width * i.height : 0);
    [["cmp-a", ia, ib], ["cmp-b", ib, ia]].forEach(([elId, me, other]) => {
      const pane = document.getElementById(elId);
      const tags = [];
      if (px(me) && px(other) && px(me) > px(other)) tags.push('<span class="tag good">Higher resolution</span>');
      if (me.size > other.size * 1.05) tags.push('<span class="tag good">Bigger file</span>');
      const state = { keep: "Kept ✓", delete: "In trash ✕", pending: "Not sorted yet" }[me.status] || "";
      pane.querySelector(".cmp-info").innerHTML =
        `<div class="cmp-line">${fmtTime(me.date)} · ${me.width ? me.width + "×" + me.height + " · " : ""}${fmtSize(me.size)} · ${state}</div>` +
        `<div class="cmp-line small"></div><div>${tags.join(" ")}</div>`;
      pane.querySelector(".cmp-line.small").textContent = me.name;
    });
    let same = "";
    if (ia.phash && ia.phash === ib.phash) same = "These are the same file.";
    else if (ia.ahash && ia.ahash === ib.ahash) same = "These look the same.";
    cmpError.textContent = same;
    cmpError.classList.toggle("note", !!same);
  }

  function closeCompare(clear, decided) {
    compareEl.classList.add("hidden");
    compareEl.querySelectorAll(".cmp-photo").forEach((m) => (m.innerHTML = ""));
    compareEl.classList.remove("pick-a", "pick-b");
    if (clear) {
      slots.a = slots.b = null; renderSlot("a"); renderSlot("b");
      if (!decided) renderStack();
    }
  }

  let cmpBusy = false;
  async function applyCompare(act) {
    if (cmpBusy || !slots.a || !slots.b) return;
    cmpBusy = true;
    const [aAct, bAct] = act.split(",");
    const res = await postJSON("/api/decide", { decisions: [
      { id: slots.a.id, action: aAct }, { id: slots.b.id, action: bAct } ] });
    cmpBusy = false;
    if (!res.ok) { cmpError.classList.remove("note"); cmpError.textContent = res.error || "Couldn't save that."; return; }
    closeCompare(true, true);
    await refreshStats();
    await fillQueue();
  }
  compareEl.querySelectorAll("[data-act]").forEach((btn) => {
    btn.addEventListener("click", (e) => { e.stopPropagation(); applyCompare(btn.dataset.act); });
  });

  compareEl.querySelectorAll(".cmp-media").forEach((media) => {
    const side = media.dataset.side;
    const dir = side === "a" ? -1 : 1;
    const photo = media.querySelector(".cmp-photo");
    let st = null;
    media.addEventListener("pointerdown", (e) => {
      if (e.button || e.target.closest("button")) return;
      e.preventDefault();
      media.setPointerCapture(e.pointerId);
      st = { x: e.clientX, lastX: e.clientX };
      photo.style.transition = "none";
    });
    media.addEventListener("pointermove", (e) => {
      if (!st) return;
      st.lastX = e.clientX;
      const dx = e.clientX - st.x;
      const toward = dx * dir;
      photo.style.transform = `translateX(${toward > 0 ? dx : dx / 4}px)`;
      compareEl.classList.toggle("pick-" + side, toward > 60);
    });
    const end = (e) => {
      if (!st) return;
      const dx = e.type === "pointercancel" ? 0 : st.lastX - st.x;
      st = null;
      photo.style.transition = "transform .2s ease-out";
      photo.style.transform = "";
      compareEl.classList.remove("pick-" + side);
      if (dx * dir > 110) applyCompare(side === "a" ? "keep,delete" : "delete,keep");
    };
    media.addEventListener("pointerup", end);
    media.addEventListener("pointercancel", end);
  });
  document.getElementById("cmp-cancel").addEventListener("click", () => closeCompare(true));

  window.addEventListener("keydown", (e) => {
    if (!compareEl.classList.contains("hidden")) {
      if (e.key === "Escape") closeCompare(true);
      else if (e.key === "ArrowLeft") applyCompare("keep,delete");
      else if (e.key === "ArrowRight") applyCompare("delete,keep");
      else if (e.key === "ArrowUp") applyCompare("keep,keep");
      else if (e.key === "ArrowDown") applyCompare("delete,delete");
      e.stopImmediatePropagation();
      e.preventDefault();
    } else if ((e.key === "c" || e.key === "C") && viewer.classList.contains("hidden")
               && !mainScreen.classList.contains("hidden") && !isTyping(e)) {
      compareCurrent();
    }
  }, true);

  async function fillQueue() {
    const r = await fetch(`/api/queue?n=${QUEUE_SIZE}`);
    const data = await r.json();
    queue = data.items;
    renderStack();
  }

  function renderStack() {
    loadRails();
    cardStack.innerHTML = "";
    cards = [];
    const pending = queue.filter((it) => !isParked(it.id));
    if (pending.length === 0) {
      emptyMsg.classList.remove("hidden");
      return;
    }
    emptyMsg.classList.add("hidden");

    const visible = pending.slice(0, QUEUE_SIZE).reverse();
    visible.forEach((item, i) => {
      const depth = visible.length - 1 - i;
      const el = buildCard(item, depth);
      cardStack.appendChild(el);
      cards.unshift(el);
    });
    attachDrag(cards[0]);
  }

  function buildCard(item, depth) {
    const el = document.createElement("div");
    el.className = "card";
    el.dataset.id = item.id;
    const scale = 1 - depth * 0.04;
    const yOff = depth * 10;
    el.style.transform = `translateY(${yOff}px) scale(${scale})`;
    el.style.zIndex = String(100 - depth);

    let media;
    if (item.kind === "video") {
      media = document.createElement("video");
      media.src = `/api/media/${item.id}`;
      media.autoplay = true;
      media.loop = true;
      media.muted = true;
      media.playsInline = true;
      media.preload = "metadata";
    } else {
      media = document.createElement("img");
      media.src = `/api/preview/${item.id}`;
      media.loading = "eager";
    }
    el.appendChild(media);

    const meta = document.createElement("div");
    meta.className = "meta";
    const left = document.createElement("span");
    let badges = "";
    if (item.exact_dup_count) badges += `<span class="badge">EXACT DUP ×${item.exact_dup_count}</span>`;
    if (item.similar_count) badges += `<span class="badge similar">SIMILAR ×${item.similar_count}</span>`;
    if (item.look_count) badges += `<span class="badge look">LOOK-ALIKES ×${item.look_count}</span>`;
    if (item.look_best) badges += `<span class="badge best">BEST</span>`;
    left.innerHTML = `${badges}${item.source} · ${item.date.split(" ")[0]}`;
    const right = document.createElement("span");
    right.textContent = item.kind === "video" ? "🎬" : "";
    meta.appendChild(left);
    meta.appendChild(right);
    el.appendChild(meta);

    return el;
  }

  function attachDrag(el) {
    if (!el) return;
    el.addEventListener("pointerdown", onPointerDown);
  }

  function onPointerDown(e) {
    if (busy) return;
    e.preventDefault();
    const el = e.currentTarget;
    el.setPointerCapture(e.pointerId);
    el.style.transition = "none";
    dragging = { startX: e.clientX, startY: e.clientY, lastX: e.clientX, lastY: e.clientY, el, id: el.dataset.id };
    document.body.classList.add("dragging-thumb");
    el.addEventListener("pointermove", onPointerMove);
    el.addEventListener("pointerup", onPointerUp);
    el.addEventListener("pointercancel", onPointerUp);
  }

  function onPointerMove(e) {
    if (!dragging) return;
    e.preventDefault();
    dragging.lastX = e.clientX;
    dragging.lastY = e.clientY;
    const dx = e.clientX - dragging.startX;
    const dy = e.clientY - dragging.startY;
    const rot = dx / 18;
    const k = slotAt(e.clientX, e.clientY);
    setHover(k);
    if (k) {
      dragging.el.style.transform = `translate(${dx}px, ${dy}px) scale(.35)`;
      dragging.el.style.opacity = k[0] === "f" ? FOLDER_DRAG_OPACITY : "";
      hideStamps();
    } else {
      dragging.el.style.transform = `translate(${dx}px, ${dy}px) rotate(${rot}deg)`;
      dragging.el.style.opacity = "";
      updateStamps(dx);
    }
  }

  function onPointerUp(e) {
    if (!dragging) return;
    const dx = e.type === "pointercancel" ? 0 : dragging.lastX - dragging.startX;
    const el = dragging.el;
    el.style.transition = "transform .2s ease-out";
    el.removeEventListener("pointermove", onPointerMove);
    el.removeEventListener("pointerup", onPointerUp);
    el.removeEventListener("pointercancel", onPointerUp);
    const THRESHOLD = 110;
    const slot = e.type === "pointercancel" ? null : slotAt(dragging.lastX, dragging.lastY);
    document.body.classList.remove("dragging-thumb");
    setHover(null);
    if (slot && slot[0] === "f") {
      hideStamps();
      commitSwipe("move:" + slot.slice(1));
    } else if (slot) {
      hideStamps();
      const it = queue.find((q) => q.id === el.dataset.id);
      if (it) putInSlot({ id: it.id, kind: it.kind, date: it.date, status: "pending" }, slot);
    } else if (dx > THRESHOLD) {
      commitSwipe("keep");
    } else if (dx < -THRESHOLD) {
      commitSwipe("delete");
    } else {
      el.style.transform = "translate(0,0) rotate(0deg)";
      hideStamps();
    }
    dragging = null;
  }

  function updateStamps(dx) {
    const t = Math.min(Math.abs(dx) / 110, 1);
    if (dx > 0) {
      stampKeep.style.opacity = t;
      stampDelete.style.opacity = 0;
    } else if (dx < 0) {
      stampDelete.style.opacity = t;
      stampKeep.style.opacity = 0;
    }
  }
  function hideStamps() {
    stampKeep.style.opacity = 0;
    stampDelete.style.opacity = 0;
  }

  cardStackWheelInit();
  function cardStackWheelInit() {
    const stage = document.getElementById("stage");
    stage.addEventListener("wheel", (e) => {
      if (busy || wheelCooldown || queue.length === 0) return;
      if (Math.abs(e.deltaX) < Math.abs(e.deltaY)) return;
      e.preventDefault();
      wheelAccumX += e.deltaX;
      const front = cards[0];
      if (front) {
        front.style.transform = `translate(${-wheelAccumX}px, 0) rotate(${-wheelAccumX / 18}deg)`;
        updateStamps(-wheelAccumX);
      }
      clearTimeout(wheelTimer);
      wheelTimer = setTimeout(() => {
        if (Math.abs(wheelAccumX) > 70) {
          wheelCooldown = true;
          commitSwipe(wheelAccumX < 0 ? "keep" : "delete");
          setTimeout(() => { wheelCooldown = false; }, 250);
        } else if (front) {
          front.style.transform = "translate(0,0) rotate(0deg)";
          hideStamps();
        }
        wheelAccumX = 0;
      }, 120);
    }, { passive: false });
  }

  async function commitSwipe(action) {
    if (busy || queue.length === 0) return;
    const item = frontItem();
    if (!item) return;
    busy = true;
    const el = cards[0];
    hideStamps();
    const flyX = action === "keep" ? 900 : -900;
    if (el) {
      el.style.transition = "transform .25s ease-out, opacity .25s";
      const flyY = action.startsWith("move:") ? 160 : -40;
      el.style.transform = `translate(${flyX}px, ${flyY}px) rotate(${flyX / 18}deg)`;
      el.style.opacity = "0.2";
    }

    const res = await postJSON("/api/decide", { id: item.id, action });
    if (!res.ok) {
      alert(res.error || "Couldn't save that decision.");
      await refreshStats();
      await fillQueue();
      busy = false;
      return;
    }

    const qIdx = queue.findIndex((q) => q.id === item.id);
    if (qIdx !== -1) queue.splice(qIdx, 1);
    await refreshStats();

    if (queue.length < 2) {
      await fillQueue();
    } else {
      setTimeout(renderStack, 180);
    }
    busy = false;
  }

  async function undo() {
    if (busy) return;
    const data = await postJSON("/api/undo");
    if (data.ok) {
      await refreshStats();
      await fillQueue();
    } else {
      if (data.error !== "nothing to undo") alert(data.error || "Undo failed.");
      await refreshStats();
      await fillQueue();
    }
  }

  document.getElementById("btn-keep").addEventListener("click", () => commitSwipe("keep"));
  document.getElementById("btn-delete").addEventListener("click", () => commitSwipe("delete"));
  document.getElementById("btn-undo").addEventListener("click", undo);

  window.addEventListener("keydown", (e) => {
    if (mainScreen.classList.contains("hidden") || isTyping(e)) return;
    if (e.key === "ArrowRight") commitSwipe("keep");
    else if (e.key === "ArrowLeft") commitSwipe("delete");
    else if (e.key === "z" || e.key === "Z" || e.key === "Backspace") undo();
  });

  function renderFolders(list) {
    for (const s of list) {
      const tile = folderEls["f" + s.n];
      if (!tile) continue;
      const input = tile.querySelector(".f-name");
      tile.querySelector(".f-count").textContent = s.count;
      tile.title = `${s.name} - ${s.count} photo(s) in this folder. Press ${s.n} or drop a photo here.`;
      input.placeholder = s.name;
      input.dataset.saved = s.named ? s.name : "";
      if (document.activeElement !== input) input.value = s.named ? s.name : "";
    }
  }

  async function saveSlotName(n, input) {
    const name = input.value.trim();
    if (name === (input.dataset.saved || "")) return;
    const res = await postJSON("/api/slot_name", { n, name });
    if (!res.ok) alert(res.error || "Couldn't name that folder.");
    await refreshStats();
    await loadRails();
  }

  Object.entries(folderEls).forEach(([key, tile]) => {
    const n = Number(key.slice(1));
    const input = tile.querySelector(".f-name");
    input.addEventListener("blur", () => saveSlotName(n, input));
    input.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") input.blur();
      else if (ev.key === "Escape") { input.value = input.dataset.saved || ""; input.blur(); }
    });
  });

  async function moveToFolder(id, n) {
    const res = await postJSON("/api/decide", { id, action: "move:" + n });
    if (!res.ok) alert(res.error || "Couldn't move that photo.");
    await refreshStats();
    await fillQueue();
  }

  window.addEventListener("keydown", (e) => {
    if (mainScreen.classList.contains("hidden") || isTyping(e) || e.repeat) return;
    if (!viewer.classList.contains("hidden") || !compareEl.classList.contains("hidden")) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "1" || e.key === "2" || e.key === "3") {
      e.preventDefault();
      commitSwipe("move:" + e.key);
    }
  });

  pollStatus();
})();
