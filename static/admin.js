/* Santa Photo Gifts – admin screen (vanilla JS, works offline) */
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const money = (v, cur = "€") => (Number(v) || 0).toFixed(2).replace(".", ",") + " " + cur;
const STATUS = {new: "Νέα", in_production: "Σε παραγωγή", ready: "Έτοιμη", delivered: "Παραδόθηκε", cancelled: "Ακυρώθηκε"};

let S = {state: null, session: null, selected: null, lines: [], sel: {}, custom: {}, edit: false, editNext: null, repick: false, orderFilter: "", settings: null};
/* A window can stay with one family (?family=ID): «Νέα οικογένεια» opens a new window for the next family
   and leaves this one to the family that is still choosing products. Without ?family the window follows
   the family the iPhone photographs now. */
let PIN = +new URLSearchParams(location.search).get("family") || null;
function setPin(id) {
  PIN = id || null;
  history.replaceState(null, "", PIN ? "/?family=" + PIN : "/");
}
const num4 = n => String(n).padStart(4, "0");

async function api(method, url, body) {
  const opt = {method, headers: {}};
  if (body instanceof FormData) opt.body = body;
  else if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  const r = await fetch(url, opt);
  let data = null;
  try { data = await r.json(); } catch (e) {}
  if (!r.ok) throw new Error((data && data.detail) || ("Σφάλμα " + r.status));
  return data;
}

function toast(msg, err = false, ms = 3500) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (err ? " err" : "");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.add("hidden"), ms);
}
async function guarded(fn) { try { return await fn(); } catch (e) { toast(e.message, true, 6000); } }

/* ------------------------------------------------------------ tabs */
$$(".tabs button").forEach(b => b.onclick = () => showTab(b.dataset.tab));
function showTab(name) {
  $$(".tabs button").forEach(b => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tab").forEach(t => t.classList.toggle("active", t.id === "tab-" + name));
  if (name === "orders") loadOrders();
  if (name === "settings") loadSettings();
  if (name === "products") loadProducts();
}

/* ------------------------------------------------------------ websocket */
let ws, wsTimer;
function connectWS() {
  ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws/admin");
  ws.onopen = () => { setPill("#wsStatus", "συνδεδεμένο", true); refreshState(); };
  ws.onclose = () => { setPill("#wsStatus", "εκτός σύνδεσης", false); setTimeout(connectWS, 1500); };
  ws.onmessage = ev => {
    const m = JSON.parse(ev.data);
    if (m.type === "session" || m.type === "photo") refreshState();
    if (m.type === "order") { refreshState(); if ($("#tab-orders").classList.contains("active")) loadOrders(); }
    if (m.type === "tv") refreshState();
    if (m.type === "autoprint" && S.session && S.session.id === m.session_id) toast(m.message, !m.ok, m.ok ? 6000 : 12000);   // also the «🖥️ στην TV» mark of every family window
  };
  clearInterval(wsTimer);
  wsTimer = setInterval(() => { if (ws.readyState === 1) ws.send("ping"); }, 20000);
}
function setPill(sel, text, ok) { const p = $(sel); p.textContent = text; p.className = "pill " + (ok ? "ok" : "bad"); }

/* ------------------------------------------------------------ state */
let refreshing = null;
let refreshAgain = false;   // asked again while a refresh was running: one more run after it (never stale)
async function refreshState() {
  if (refreshing) { refreshAgain = true; return refreshing; }
  refreshing = (async () => {
    do {
    refreshAgain = false;
    try {
      let st;
      try { st = await api("GET", "/api/state" + (PIN ? "?family=" + PIN : "")); }
      catch (e) { if (!PIN) throw e; setPin(null); st = await api("GET", "/api/state"); }   // family no longer exists
      S.state = st;
      $("#version").textContent = "v" + st.version;
      const prevId = S.session && S.session.id;
      S.session = st.session;
      if (!S.session || S.session.id !== prevId) { S.lines = []; S.sel = {}; S.custom = {}; S.selected = null; S.repick = false; S.edit = !!S.editNext && S.session && S.session.id === S.editNext; S.editNext = null; if (S.edit) startEdit(true); }
      document.title = (S.session ? "#" + num4(S.session.number) + " · " : "") + "Santa Photo Gifts – Διαχείριση";
      renderSession();
      renderTv(st.tv);
      const seen = st.phone_last_seen ? (Date.now() / 1000 - st.phone_last_seen) : null;
      setPill("#phoneStatus", seen !== null && seen < 30 ? "iPhone: συνδεδεμένο" : "iPhone: –", seen !== null && seen < 30);
      $("#stats").textContent = `Σήμερα: ${st.stats.families_today} οικογένειες · ${st.stats.orders_today} παραγγελίες · ${money(st.stats.revenue_today)}`;
      $("#consent").closest("label").classList.toggle("hidden", !st.require_consent);
    } catch (e) { toast(e.message, true); }
    } while (refreshAgain);
    refreshing = null;
  })();
  return refreshing;
}
setInterval(refreshState, 10000);

function renderTv(tv) {
  const lbl = {idle: "αναμονή", products: "προϊόντα", thanks: "ευχαριστώ"}[tv.mode] || tv.mode;
  setPill("#tvStatus", "TV: " + lbl, tv.mode !== "idle");
}
async function refreshTvPill() { const st = await api("GET", "/api/state"); renderTv(st.tv); }

/* ------------------------------------------------------------ session */
function renderSession() {
  const s = S.session;
  const info = $("#sessionInfo");
  if (!s) {
    info.innerHTML = "Δεν υπάρχει ενεργή οικογένεια";
    $("#photos").innerHTML = '<div class="empty">Πατήστε «Νέα οικογένεια» και φωτογραφίστε με το iPhone.</div>';
    $("#products").innerHTML = '<div class="empty">Οι προεπισκοπήσεις εμφανίζονται μετά την επιβεβαίωση φωτογραφίας.</div>';
    updateButtons(); return;
  }
  const n = num4(s.number);
  const badges = s.locked ? '<span class="badge lock">🔒 κλειδωμένη (παραγγελία)</span>'
    : s.confirmed_at ? '<span class="badge ok">✓ επιβεβαιωμένη</span>' : '<span class="badge">λήψη φωτογραφιών</span>';
  const tv = S.state.tv || {};
  const onTv = tv.mode !== "idle" && tv.session_id === s.id;
  const phoneHere = S.state.active_session_id === s.id;
  info.innerHTML = `<span class="num">#${n}</span> Οικογένεια ${badges}
    ${phoneHere ? '<span class="badge cam">📷 iPhone εδώ</span>' : (S.state.active_number ? `<span class="badge">📷 Το iPhone φωτογραφίζει την #${num4(S.state.active_number)}</span>` : "")}
    ${s.confirmed_at && !onTv ? '<button class="btn small" id="btnShowTv">🖥️ Στην TV</button>' : ""}
    ${onTv ? '<span class="badge ok">🖥️ στην TV</span>' : ""}
    ${PIN ? '<button class="btn small" id="btnCloseWin" title="Η οικογένεια αποφάσισε: κλείσιμο αυτού του παραθύρου">✕ Κλείσιμο παραθύρου</button>' : ""}`;
  if ($("#btnShowTv")) $("#btnShowTv").onclick = () => guarded(async () => { await api("POST", `/api/tv/show/${s.id}`); await refreshState(); });
  if ($("#btnCloseWin")) $("#btnCloseWin").onclick = closeWindow;

  const confirmedId = s.confirmed_at ? s.selected_photo_id : null;
  if (S.selected && !s.photos.some(p => p.id === S.selected)) S.selected = null;
  if (!S.selected && confirmedId) S.selected = confirmedId;
  if (!S.selected && s.photos.length === 1) S.selected = s.photos[0].id;
  const per = S.state.photos_per_session;
  $("#photos").innerHTML = s.photos.length ? s.photos.map((p, i) => `
    <div class="photo ${p.id === S.selected ? "sel" : ""} ${p.id === confirmedId ? "confirmed" : ""}" data-id="${p.id}">
      <img src="${p.thumb}" loading="lazy" alt="">
      <span class="n">${i + 1}</span>
      ${p.id === confirmedId ? `<span class="ok">✓ ${s.locked ? "Στην παραγγελία" : "Επιλεγμένη"}</span>` : (s.locked ? "" : `<button class="del" title="Διαγραφή" data-del="${p.id}">✕</button>`)}
    </div>`).join("") + (s.photos.length < per && !s.confirmed_at ? `<div class="empty">Αναμονή για φωτογραφίες από το iPhone… (${s.photos.length}/${per})</div>` : "")
    : `<div class="empty">📱 Περιμένω φωτογραφίες από το iPhone για την οικογένεια #${n}… (0/${per})</div>`;
  $$("#photos .photo").forEach(el => el.onclick = ev => {
    if (ev.target.dataset.del) return delPhoto(+ev.target.dataset.del);
    if (s.locked && !S.repick) return toast("Για άλλη φωτογραφία στην παραγγελία: «↺ Αλλαγή φωτογραφίας».");
    S.selected = +el.dataset.id; renderSession();
  });
  renderProducts();
  renderOrderDone();
  updateButtons();
}

function updateButtons() {
  const s = S.session;
  const confirmed = s && s.confirmed_at;
  const locked = s && s.locked, delivered = s && s.order && s.order.status === "delivered";
  $("#btnConfirm").disabled = !s || !S.selected || (locked && !S.repick) || (confirmed && S.selected === s.selected_photo_id);
  $("#btnConfirm").textContent = locked ? "✓ Αυτή στην παραγγελία"
    : confirmed && S.selected !== s.selected_photo_id ? "✓ Επιβεβαίωση νέας επιλογής" : "✓ Επιβεβαίωση φωτογραφίας";
  $("#btnConfirm").classList.toggle("hidden", !!locked && !S.repick);
  $("#btnUnconfirm").classList.toggle("hidden", !confirmed || delivered || (locked && s.photos.length < 2));
  $("#btnUnconfirm").textContent = locked && S.repick ? "Άκυρο" : "↺ Αλλαγή φωτογραφίας";
  $("#confirmMsg").textContent = locked ? (S.repick ? "Διαλέξτε την άλλη φωτογραφία και πατήστε «✓ Αυτή στην παραγγελία»."
      : "Η φωτογραφία είναι στην παραγγελία. Για άλλη: «↺ Αλλαγή φωτογραφίας».")
    : confirmed ? "Η τηλεόραση δείχνει τα προϊόντα." : "";
  const total = calcTotal();
  $("#total").textContent = money(total, s ? s.currency : "€");
  $("#btnOrder").disabled = !confirmed || s.locked || !S.lines.length;
  $("#editTotal").textContent = money(total, s ? s.currency : "€");
  $("#btnEditSave").disabled = !S.lines.length;
}

function sizeOptions(p) {
  return [{w: p.width, h: p.height, price: p.price}, ...(p.sizes || []).map(z => ({w: z.w, h: z.h, price: z.price}))];
}
function sizeTxt(w, h) { return `${+w}×${+h}`; }
function chosenSize(p) {
  const sel = S.sel[p.key] || "0";
  if (sel === "custom") {
    const c = S.custom[p.key] || {};
    return {w: +String(c.w || "").replace(",", "."), h: +String(c.h || "").replace(",", "."),
            price: c.price === undefined || c.price === "" ? p.price : +String(c.price).replace(",", "."), custom: true};
  }
  return sizeOptions(p)[+sel] || sizeOptions(p)[0];
}
function lineName(p, l) { return l.w === p.width && l.h === p.height ? p.name : `${p.name} ${sizeTxt(l.w, l.h)}`; }
function editable() { const s = S.session; return s && s.confirmed_at && (!s.locked || S.edit); }

function changeLine(key, w, h, price, delta) {
  let l = S.lines.find(x => x.key === key && x.w === w && x.h === h && x.price === price);
  if (!l && delta > 0) { l = {key, w, h, price, qty: 0}; S.lines.push(l); }
  if (!l) return;
  l.qty = Math.max(0, Math.min(99, l.qty + delta));
  S.lines = S.lines.filter(x => x.qty > 0);
}

function renderProducts() {
  const s = S.session;
  if (!s.confirmed_at) {
    $("#products").innerHTML = '<div class="empty">Επιλέξτε τη καλύτερη φωτογραφία και πατήστε «Επιβεβαίωση». Η τηλεόραση δεν δείχνει τίποτα μέχρι τότε.</div>';
    $("#lines").innerHTML = "";
    return;
  }
  if (s.order && !S.edit) S.lines = s.order.items.map(i => ({key: i.key, w: i.width, h: i.height, price: i.unit_price, qty: i.qty}));
  const ed = editable(), dis = ed ? "" : "disabled", delivered = s.order && s.order.status === "delivered";
  // products printed by themselves (10x15) go into the order once, with 1 piece; the operator may remove them
  if (!s.order && S.autoFor !== s.id) {
    s.products.filter(p => p.enabled && p.auto_print && !S.lines.some(l => l.key === p.key))
      .forEach(p => changeLine(p.key, p.width, p.height, p.price, 1));
    S.autoFor = s.id;
  }
  $("#products").innerHTML = s.products.filter(p => p.enabled || S.lines.some(l => l.key === p.key)).map(p => {
    const n = S.lines.filter(l => l.key === p.key).reduce((t, l) => t + l.qty, 0);
    const sel = S.sel[p.key] || "0", c = S.custom[p.key] || {};
    const opts = sizeOptions(p).map((z, i) => `<option value="${i}" ${sel === String(i) ? "selected" : ""}>${sizeTxt(z.w, z.h)} mm · ${money(z.price, s.currency)}</option>`).join("")
      + `<option value="custom" ${sel === "custom" ? "selected" : ""}>📏 Άλλο μέγεθος…</option>`;
    const z = chosenSize(p);
    const here = S.lines.find(l => l.key === p.key && l.w === z.w && l.h === z.h && l.price === z.price);
    return `<div class="prod ${n ? "on" : ""}" data-key="${p.key}">
      <img src="${p.preview}" alt="">
      <div class="name">${esc(p.name)} ${n ? `<span class="cnt">${n}</span>` : ""}</div>
      <select class="size" ${dis} title="Μέγεθος">${opts}</select>
      <div class="custom ${sel === "custom" ? "" : "hidden"}">
        <input data-c="w" type="number" step="0.5" min="5" max="400" placeholder="πλάτος" value="${c.w || ""}" ${dis}>×
        <input data-c="h" type="number" step="0.5" min="5" max="400" placeholder="ύψος" value="${c.h || ""}" ${dis}> mm
        <input data-c="price" type="number" step="0.5" min="0" placeholder="${p.price}" value="${c.price ?? ""}" ${dis} title="Τιμή"> ${esc(s.currency)}
      </div>
      <div class="qty">
        <button data-q="-1" ${dis}>−</button><span>${here ? here.qty : 0}</span><button data-q="1" ${dis}>+</button>
      </div>
      <div class="pbtns">
        <label class="tplchk" title="Χριστουγεννιάτικο template με το λογότυπο, μόνο για αυτή την οικογένεια">
          <input type="checkbox" data-tpl="${p.key}" ${p.template ? "checked" : ""} ${delivered ? "disabled" : ""}> 🎄 Template</label>
        <select class="tplsel" data-tstyle="${p.key}" title="Ποιο template (μόνο για αυτή την οικογένεια)" ${delivered ? "disabled" : ""}>
          ${Object.entries(TEMPLATES).filter(([k]) => k).map(([k, v]) => `<option value="${k}" ${p.style === k ? "selected" : ""}>${TEMPLATE_SHORT[k] || v}</option>`).join("")}
        </select>
        <button class="btn small" data-crop="${p.key}" ${s.locked ? "disabled" : ""}>✂ Κάδρο${p.crop && p.crop.manual ? " ✱" : ""}</button>
        ${p.auto_print ? `<button class="btn small" data-reprint="${p.key}" title="Αυτόματη εκτύπωση μόλις επιβεβαιωθεί η φωτογραφία. Κλικ: τύπωσε ξανά">🖨️ Ξανά</button>` : ""}
      </div>
      ${p.auto_print ? '<div class="autop muted small">🖨️ τυπώνεται αυτόματα με την επιβεβαίωση</div>' : ""}
    </div>`;
  }).join("");
  $$("#products .prod").forEach(el => {
    const key = el.dataset.key, p = s.products.find(x => x.key === key);
    $(".size", el).onchange = e => { S.sel[key] = e.target.value; renderProducts(); };
    $$("[data-c]", el).forEach(inp => inp.oninput = () => {
      S.custom[key] = Object.assign(S.custom[key] || {}, {[inp.dataset.c]: inp.value});
      const z = chosenSize(p), here = S.lines.find(l => l.key === key && l.w === z.w && l.h === z.h && l.price === z.price);
      $(".qty span", el).textContent = here ? here.qty : 0;
    });
    $$("[data-q]", el).forEach(b => b.onclick = () => {
      const z = chosenSize(p);
      if (!(z.w >= 5 && z.h >= 5 && z.w <= 400 && z.h <= 400)) return toast("Γράψτε πλάτος και ύψος σε mm (5 έως 400).", true);
      if (!(z.price >= 0)) return toast("Γράψτε τιμή.", true);
      changeLine(key, z.w, z.h, z.price, +b.dataset.q);
      renderProducts(); updateButtons();
    });
    $("[data-crop]", el).onclick = () => openCrop(key);
    $("[data-tpl]", el).onchange = e => guarded(async () => {
      const on = e.target.checked;
      if (s.locked && !confirm(`${on ? "Με" : "Χωρίς"} template για «${p.name}» στην παραγγελία #${num4(s.order.number)};\n\nΤα αρχεία εκτύπωσης θα γίνουν ξανά.`)) { e.target.checked = !on; return; }
      e.target.disabled = true;
      try { await api("PUT", `/api/sessions/${s.id}/products/${key}/template`, {on}); await refreshState(); }
      catch (err) { e.target.checked = !on; throw err; }
      finally { e.target.disabled = false; }
    });
    $("[data-tstyle]", el).onchange = e => guarded(async () => {
      const style = e.target.value, prev = p.style;
      if (s.locked && !confirm(`Template «${TEMPLATE_SHORT[style] || style}» για «${p.name}» στην παραγγελία #${num4(s.order.number)};\n\nΤα αρχεία εκτύπωσης θα γίνουν ξανά.`)) { e.target.value = prev; return; }
      e.target.disabled = true;
      try { await api("PUT", `/api/sessions/${s.id}/products/${key}/template`, {on: true, style}); await refreshState(); }
      catch (err) { e.target.value = prev; throw err; }
      finally { e.target.disabled = false; }
    });
    if ($("[data-reprint]", el)) $("[data-reprint]", el).onclick = () => guarded(async () => {
      if (!confirm(`Να τυπωθεί ξανά «${p.name}» της οικογένειας #${num4(s.number)};`)) return;
      const r = await api("POST", `/api/sessions/${s.id}/autoprint`, {key});
      toast(r.message, !r.ok, 8000);
    });
  });
  renderLines();
}

function renderLines() {
  const s = S.session, ed = editable();
  $("#lines").innerHTML = S.lines.length ? `<div class="lineshead">Στην παραγγελία:</div>` + S.lines.map((l, i) => {
    const p = s.products.find(x => x.key === l.key) || {name: l.key, width: l.w, height: l.h};
    return `<div class="line"><span class="lname">${esc(lineName(p, l))}</span>
      <span class="muted">${money(l.price, s.currency)}</span>
      <span class="qty">${ed ? `<button data-l="${i}" data-d="-1">−</button>` : ""}<b>${l.qty}</b>${ed ? `<button data-l="${i}" data-d="1">+</button>` : ""}</span>
      <b>${money(l.qty * l.price, s.currency)}</b>
      ${ed ? `<button class="btn small" data-l="${i}" data-d="-99" title="Αφαίρεση">✕</button>` : ""}</div>`;
  }).join("") : "";
  $$("#lines [data-l]").forEach(b => b.onclick = () => {
    const l = S.lines[+b.dataset.l]; changeLine(l.key, l.w, l.h, l.price, +b.dataset.d);
    renderProducts(); updateButtons();
  });
}

function calcTotal() {
  return S.lines.reduce((t, l) => t + l.qty * l.price, 0);
}

function startEdit(silent) {
  const s = S.session;
  if (!s || !s.order) return;
  S.edit = true;
  S.lines = s.order.items.map(i => ({key: i.key, w: i.width, h: i.height, price: i.unit_price, qty: i.qty}));
  if (!silent) { renderSession(); }
}

function renderOrderDone() {
  const s = S.session, box = $("#orderDone");
  if (!s || !s.order) { box.classList.add("hidden"); $(".orderbar").classList.remove("hidden"); $("#editBar").classList.add("hidden"); return; }
  const o = s.order;
  $(".orderbar").classList.add("hidden");
  if (S.edit) {
    box.classList.add("hidden");
    $("#editBar").classList.remove("hidden");
    $("#editTitle").textContent = `✏️ Αλλαγή παραγγελίας #${String(o.number).padStart(4, "0")}`;
    return;
  }
  $("#editBar").classList.add("hidden");
  box.classList.remove("hidden");
  box.innerHTML = `<b>🧾 Παραγγελία #${String(o.number).padStart(4, "0")}</b> · ${money(o.total)} ·
    <span class="st st-${o.status}">${STATUS[o.status]}</span>
    <span class="spacer"></span>${printButtons(o)}
    <button class="btn small" id="btnEditOrder">✏️ Αλλαγή παραγγελίας</button>
    <button class="btn small" data-folder="${o.id}">📂 Φάκελος</button>
    <button class="btn" id="btnNext">＋ Επόμενη οικογένεια</button>`;
  bindOrderButtons(box);
  $("#btnNext").onclick = newFamily;
  $("#btnEditOrder").onclick = () => startEdit();
}

function printButtons(o) {
  const one = o.printers.length === 1;
  const name = p => ((S.state && S.state.printers && S.state.printers[p]) || p).split(" (")[0];
  return o.printers.map(p => `<button class="btn small primary" data-print="${o.id}" data-printer="${p}">🖨️ Εκτύπωση${one ? "" : " " + esc(name(p))}</button>`).join(" ");
}

function bindOrderButtons(root) {
  $$("[data-print]", root).forEach(b => b.onclick = () => guarded(async () => {
    b.disabled = true; const old = b.textContent; b.textContent = "⏳ Προετοιμασία…";
    try {
      const r = await api("POST", `/api/orders/${b.dataset.print}/print`, {printer: b.dataset.printer});
      toast(r.message, !r.ok, 7000);
    } finally { b.disabled = false; b.textContent = old; }
  }));
  $$("[data-folder]", root).forEach(b => b.onclick = () => guarded(async () => {
    const r = await api("POST", `/api/orders/${b.dataset.folder}/open-folder`); toast(r.message, !r.ok);
  }));
}

/* ------------------------------------------------------------ actions */
function newFamily() {
  const s = S.session;
  // a family with photos and no order yet is still deciding: it keeps this window, the next family gets a new one
  if (s && s.photos.length && !s.order) {
    const w = window.open("about:blank", "_blank");   // opened right on the click, so the browser allows it
    if (w) return guarded(async () => {
      const was = PIN;
      setPin(s.id);   // first: this window must never jump to the new family, even for a moment
      try { await api("POST", "/api/sessions", {keep_tv: true}); }
      catch (e) { w.close(); setPin(was); throw e; }
      w.location.href = "/";
      await refreshState();
      toast(`Η οικογένεια #${num4(s.number)} μένει σε αυτό το παράθυρο. Η νέα οικογένεια άνοιξε σε νέο παράθυρο.`, false, 6000);
    });
    if (!confirm(`Το πρόγραμμα περιήγησης δεν άφησε να ανοίξει νέο παράθυρο.\n\nΝέα οικογένεια σε αυτό το παράθυρο; ` +
                 `Την #${num4(s.number)} τη βρίσκετε μετά στις «🕘 Πρόσφατες».`)) return;
  }
  return guarded(async () => {
    await api("POST", "/api/sessions");
    setPin(null);
    $("#custName").value = ""; $("#custNotes").value = ""; $("#consent").checked = false;
    await refreshState();
    toast("Νέα οικογένεια #" + num4(S.session.number) + " – φωτογραφίστε!");
  });
}
function closeWindow() {
  window.close();
  // a window the program did not open itself cannot close by itself: show the family being photographed instead
  setTimeout(() => { setPin(null); refreshState(); toast("Κλείστε το παράθυρο με ⌘W, ή συνεχίστε εδώ με την τρέχουσα οικογένεια."); }, 300);
}
$("#btnNew").onclick = newFamily;

$("#btnConfirm").onclick = () => guarded(async () => {
  const s = S.session, o = s.order;
  if (s.locked) {
    const k = s.photos.findIndex(p => p.id === S.selected) + 1;
    if (!confirm(`Η παραγγελία #${num4(o.number)} θα πάρει τη φωτογραφία ${k}.\n\nΌλα τα προϊόντα της αλλάζουν φωτογραφία και τα αρχεία εκτύπωσης γίνονται ξανά.` +
                 (o.jobs && o.jobs.length ? "\n\n⚠️ Η παραγγελία έχει ήδη σταλεί για εκτύπωση. Τα προϊόντα με την παλιά φωτογραφία δεν ισχύουν πια." : ""))) return;
  }
  const b = $("#btnConfirm"); b.disabled = true; b.textContent = "⏳ Προετοιμασία προϊόντων…";
  try {
    await api("POST", `/api/sessions/${s.id}/confirm`, {photo_id: S.selected});
    if (s.locked) { S.repick = false; toast("Η φωτογραφία της παραγγελίας άλλαξε. Τα αρχεία εκτύπωσης ετοιμάζονται ξανά.", false, 6000); }
    await refreshState();
  }
  finally { updateButtons(); }
});
$("#btnUnconfirm").onclick = () => guarded(async () => {
  const s = S.session;
  if (s.locked) {   // order placed: pick again among the family's photos, the order follows
    S.repick = !S.repick;
    if (!S.repick) S.selected = s.selected_photo_id;
    renderSession();
    if (S.repick) toast("Διαλέξτε την άλλη φωτογραφία (κλικ ή πλήκτρα 1–9).");
    return;
  }
  await api("POST", `/api/sessions/${s.id}/unconfirm`); await refreshState();
});
$("#btnTvClear").onclick = () => guarded(() => api("POST", "/api/tv/clear"));

async function delPhoto(id) {
  if (!confirm("Διαγραφή αυτής της φωτογραφίας;")) return;
  await guarded(async () => { await api("DELETE", "/api/photos/" + id); await refreshState(); });
}

$("#fileAdd").onchange = ev => guarded(async () => {
  if (!S.session) throw new Error("Πρώτα «Νέα οικογένεια»");
  for (const f of ev.target.files) {
    const fd = new FormData(); fd.append("file", f);
    await api("POST", `/api/sessions/${S.session.id}/upload`, fd);
  }
  ev.target.value = ""; await refreshState();
});

function lineItems() { return S.lines.map(l => ({key: l.key, qty: l.qty, width: l.w, height: l.h, price: l.price})); }
function lineSummary() {
  const s = S.session;
  return S.lines.map(l => `${l.qty} × ${lineName(s.products.find(p => p.key === l.key) || {name: l.key}, l)}`).join("\n");
}
$("#btnOrder").onclick = () => guarded(async () => {
  const s = S.session;
  if (S.state.require_consent && !$("#consent").checked) throw new Error("Τσεκάρετε ότι ο γονέας ενημερώθηκε.");
  if (!confirm(`Καταχώρηση παραγγελίας #${String(s.number).padStart(4, "0")}\n\n${lineSummary()}\n\nΣύνολο: ${money(calcTotal())}`)) return;
  await api("POST", "/api/orders", {session_id: s.id, items: lineItems(), customer_name: $("#custName").value,
                                     notes: $("#custNotes").value, consent: $("#consent").checked});
  await refreshState();
  toast("Η παραγγελία καταχωρήθηκε. Τα αρχεία εκτύπωσης ετοιμάζονται.");
});
$("#btnEditSave").onclick = () => guarded(async () => {
  const s = S.session, o = s.order;
  if (!confirm(`Αποθήκευση αλλαγών στην παραγγελία #${String(o.number).padStart(4, "0")}\n\n${lineSummary()}\n\nΝέο σύνολο: ${money(calcTotal())}` +
               (o.jobs && o.jobs.length ? "\n\n⚠️ Η παραγγελία έχει ήδη τυπωθεί. Τα αρχεία εκτύπωσης θα ξαναγίνουν." : ""))) return;
  await api("PUT", `/api/orders/${o.id}/items`, {items: lineItems()});
  S.edit = false;
  await refreshState();
  toast("Η παραγγελία άλλαξε. Τα αρχεία εκτύπωσης ετοιμάζονται ξανά.");
});
$("#btnEditCancel").onclick = () => { S.edit = false; renderSession(); };

$("#btnRecent").onclick = () => guarded(async () => {
  const box = $("#recent");
  if (!box.classList.contains("hidden")) return box.classList.add("hidden");
  const rows = await api("GET", "/api/sessions?limit=24");
  const lbl = {capturing: "λήψη", confirmed: "επιβεβαιωμένη", ordered: "παραγγελία", closed: "κλειστή", purged: "διαγραμμένη"};
  box.innerHTML = `<h2>Πρόσφατες οικογένειες</h2><div class="recentlist">` + rows.map(r =>
    `<span class="rgroup"><button class="btn small" data-open="${r.id}" ${r.status === "purged" ? "disabled" : ""}>#${num4(r.number)} · ${lbl[r.status] || r.status} · ${r.n_photos}📷</button>` +
    `<button class="btn small" data-win="${r.id}" ${r.status === "purged" ? "disabled" : ""} title="Άνοιγμα σε νέο παράθυρο (το iPhone συνεχίζει με την τρέχουσα οικογένεια)">🪟</button></span>`).join("") +
    `</div><p class="muted small">Κλικ στον αριθμό: η οικογένεια γίνεται ξανά ενεργή, και το iPhone φωτογραφίζει γι' αυτήν. 🪟: ανοίγει σε νέο παράθυρο, χωρίς να αλλάξει τίποτα στο iPhone.</p>`;
  box.classList.remove("hidden");
  $$("[data-open]", box).forEach(b => b.onclick = () => guarded(async () => {
    await api("POST", `/api/sessions/${b.dataset.open}/activate`); box.classList.add("hidden"); setPin(null); await refreshState();
  }));
  $$("[data-win]", box).forEach(b => b.onclick = () => { window.open("/?family=" + b.dataset.win, "_blank"); box.classList.add("hidden"); });
});

/* keyboard shortcuts */
document.addEventListener("keydown", ev => {
  if (!$("#tab-capture").classList.contains("active") || !$("#cropModal").classList.contains("hidden")) return;
  if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) return;
  const s = S.session;
  if (ev.key === "Enter" || ev.key === " ") ev.preventDefault();   // never "press" a focused button by accident
  if (ev.key === "n" || ev.key === "N" || ev.key === "ν" || ev.key === "Ν") { ev.preventDefault(); newFamily(); }
  else if (/^[1-9]$/.test(ev.key) && s && (!s.locked || S.repick) && s.photos[+ev.key - 1]) { S.selected = s.photos[+ev.key - 1].id; renderSession(); }
  else if (ev.key === "Enter" && !$("#btnConfirm").disabled) $("#btnConfirm").click();
});

/* ------------------------------------------------------------ crop editor */
/* The frame (product) stays still; the photo moves under it and zooms.
   Zoom below 100%: the whole photo fits in the frame, with white around it (e.g. a picture from a file). */
const ZMIN = 0.2, ZMAX = 3;
let C = null;
function cropBox(iw, ih, aspect, c) {   // same rules as imaging.crop_box on the server
  const z = Math.max(ZMIN, Math.min(4, c.zoom));
  let bw, bh;
  if (iw / ih > aspect) { bh = ih / z; bw = bh * aspect; } else { bw = iw / z; bh = bw / aspect; }
  const cx = c.cx * iw, cy = c.cy * ih;
  const l = bw <= iw ? Math.min(Math.max(cx - bw / 2, 0), iw - bw) : Math.min(Math.max(cx - bw / 2, iw - bw), 0);
  const t = bh <= ih ? Math.min(Math.max(cy - bh / 2, 0), ih - bh) : Math.min(Math.max(cy - bh / 2, ih - bh), 0);
  return [l, t, bw, bh];
}
function fitZoom(iw, ih, aspect) {   // zoom at which the whole photo is inside the frame
  return Math.max(ZMIN, Math.min(1, iw / ih > aspect ? (ih * aspect) / iw : (iw / aspect) / ih));
}
function setZoom(z) {
  C.crop.zoom = Math.min(ZMAX, Math.max(ZMIN, z));
  $("#cropZoom").value = C.crop.zoom;
  $("#cropZoomTxt").textContent = Math.round(C.crop.zoom * 100) + "%";
  drawCrop();
}
function openCrop(key) {
  const s = S.session, p = s.products.find(x => x.key === key);
  const img = new Image();
  img.onload = () => {
    C = {key, p, img, crop: {cx: p.crop.cx, cy: p.crop.cy, zoom: p.crop.zoom}};
    const cv = $("#cropCanvas"), maxW = Math.min(860, innerWidth * 0.62), maxH = innerHeight * 0.62;
    // the frame in the middle, a margin around it shows the rest of the photo (dimmed)
    let fw = maxW / 1.4, fh = fw / p.aspect;
    if (fh > maxH / 1.4) { fh = maxH / 1.4; fw = fh * p.aspect; }
    C.f = {w: fw, h: fh, x: (fw * 1.4 - fw) / 2, y: (fh * 1.4 - fh) / 2};
    cv.width = Math.round(fw * 1.4); cv.height = Math.round(fh * 1.4);
    $("#cropZoom").min = ZMIN; $("#cropZoom").max = ZMAX;
    $("#cropTitle").textContent = "Κάδρο: " + p.name;
    $("#cropPreview").src = p.preview;
    $("#cropModal").classList.remove("hidden");
    setZoom(C.crop.zoom);
  };
  img.src = s.photos.find(ph => ph.id === s.selected_photo_id).display;
}
function drawCrop() {
  const cv = $("#cropCanvas"), g = cv.getContext("2d"), {img, p, crop, f} = C;
  const [l, t, bw] = cropBox(img.width, img.height, p.aspect, crop);
  const k = f.w / bw;   // photo px -> screen px
  C.k = k;
  g.fillStyle = "#3a3a3a"; g.fillRect(0, 0, cv.width, cv.height);
  g.fillStyle = "#fff"; g.fillRect(f.x, f.y, f.w, f.h);          // the product is white where there is no photo
  g.drawImage(img, f.x - l * k, f.y - t * k, img.width * k, img.height * k);
  g.fillStyle = "rgba(40,40,40,.62)";                              // dim what is outside the frame
  g.beginPath(); g.rect(0, 0, cv.width, cv.height);
  if (p.shape === "circle") g.ellipse(f.x + f.w / 2, f.y + f.h / 2, f.w / 2, f.h / 2, 0, 0, Math.PI * 2, true);
  else g.rect(f.x + f.w, f.y, -f.w, f.h);
  g.fill("evenodd");
  g.strokeStyle = "#ffd54a"; g.lineWidth = 3; g.strokeRect(f.x, f.y, f.w, f.h);
  g.strokeStyle = "rgba(255,255,255,.4)"; g.lineWidth = 1;
  for (let i = 1; i < 3; i++) { g.beginPath(); g.moveTo(f.x + f.w * i / 3, f.y); g.lineTo(f.x + f.w * i / 3, f.y + f.h); g.moveTo(f.x, f.y + f.h * i / 3); g.lineTo(f.x + f.w, f.y + f.h * i / 3); g.stroke(); }
}
(() => {
  const cv = $("#cropCanvas"); let drag = null;
  cv.onpointerdown = e => { cv.setPointerCapture(e.pointerId); drag = {x: e.clientX, y: e.clientY, cx: C.crop.cx, cy: C.crop.cy}; };
  cv.onpointermove = e => {
    if (!drag) return;
    const r = cv.getBoundingClientRect(), s = cv.width / r.width;
    // the photo follows the mouse: the frame centre moves the other way over the photo
    C.crop.cx = drag.cx - (e.clientX - drag.x) * s / C.k / C.img.width;
    C.crop.cy = drag.cy - (e.clientY - drag.y) * s / C.k / C.img.height;
    const [l, t, w, h] = cropBox(C.img.width, C.img.height, C.p.aspect, C.crop);   // keep within the allowed area
    C.crop.cx = (l + w / 2) / C.img.width; C.crop.cy = (t + h / 2) / C.img.height;
    drawCrop();
  };
  cv.onpointerup = () => drag = null;
  cv.onwheel = e => { e.preventDefault(); setZoom(C.crop.zoom - e.deltaY * 0.002); };
  $("#cropZoom").oninput = e => setZoom(+e.target.value);
  $("#cropFit").onclick = () => { C.crop.cx = 0.5; C.crop.cy = 0.5; setZoom(fitZoom(C.img.width, C.img.height, C.p.aspect)); };
  $("#cropFill").onclick = () => setZoom(1);
  $("#cropClose").onclick = () => $("#cropModal").classList.add("hidden");
  const save = reset => guarded(async () => {
    await api("PUT", `/api/photos/${S.session.selected_photo_id}/crop/${C.key}`, reset ? {reset: true} : C.crop);
    $("#cropModal").classList.add("hidden"); await refreshState();
  });
  $("#cropSave").onclick = () => save(false);
  $("#cropReset").onclick = () => save(true);
})();

/* ------------------------------------------------------------ orders tab */
$$("#statusFilters .chip").forEach(c => c.onclick = () => {
  $$("#statusFilters .chip").forEach(x => x.classList.toggle("active", x === c));
  S.orderFilter = c.dataset.status; loadOrders();
});
let searchT; $("#orderSearch").oninput = () => { clearTimeout(searchT); searchT = setTimeout(loadOrders, 250); };

async function loadOrders() {
  await guarded(async () => {
    const q = encodeURIComponent($("#orderSearch").value.trim());
    const list = await api("GET", `/api/orders?status=${S.orderFilter}&q=${q}`);
    $("#orders").innerHTML = list.length ? list.map(o => {
      const t = new Date(o.created_at * 1000);
      const when = t.toLocaleDateString("el-GR") + " " + t.toLocaleTimeString("el-GR", {hour: "2-digit", minute: "2-digit"});
      const job = o.jobs[0] ? `<div class="muted small">Τελευταία εκτύπωση: ${new Date(o.jobs[0].created_at * 1000).toLocaleTimeString("el-GR")} ${o.jobs[0].ok ? "✓" : "✗ " + esc(o.jobs[0].message)}</div>` : "";
      return `<div class="order">
        ${o.thumb ? `<img src="${o.thumb}" alt="">` : '<div class="muted small">🗑️ φωτογραφία διαγράφηκε</div>'}
        <div>
          <div class="title">#${String(o.number).padStart(4, "0")} ${esc(o.customer_name || "")} <span class="st st-${o.status}">${STATUS[o.status]}</span></div>
          <div class="items">${o.items.map(i => `${i.qty}× ${esc(i.name)}`).join(" · ")}</div>
          <div class="muted small">${when} · <b>${money(o.total)}</b>${o.notes ? " · " + esc(o.notes) : ""}</div>${job}
        </div>
        <div class="btns">
          <div class="row">${["new", "in_production", "ready", "delivered"].map(s =>
            `<button class="btn small stbtn ${o.status === s ? "active" : ""}" data-st="${s}" data-oid="${o.id}" ${o.status === "cancelled" ? "disabled" : ""}>${STATUS[s]}</button>`).join("")}</div>
          <div class="row">${o.purged || o.status === "cancelled" ? "" : printButtons(o) + `<button class="btn small" data-folder="${o.id}">📂</button>`}
            ${o.status !== "cancelled" && !o.purged ? `<button class="btn small" data-edit="${o.session_id}">✏️ Αλλαγή</button>` : ""}
            ${o.status !== "cancelled" && o.status !== "delivered" ? `<button class="btn small" data-cancel="${o.id}">Ακύρωση</button>` : ""}</div>
        </div></div>`;
    }).join("") : '<div class="empty">Δεν υπάρχουν παραγγελίες.</div>';
    bindOrderButtons($("#orders"));
    $$("[data-st]").forEach(b => b.onclick = () => guarded(async () => {
      await api("POST", `/api/orders/${b.dataset.oid}/status`, {status: b.dataset.st}); loadOrders();
    }));
    $$("[data-edit]").forEach(b => b.onclick = () => guarded(async () => {
      const sid = +b.dataset.edit;
      if (S.session && S.session.id === sid) { showTab("capture"); startEdit(); return; }
      S.editNext = sid;
      await api("POST", `/api/sessions/${sid}/activate`);
      showTab("capture"); await refreshState();
    }));
    $$("[data-cancel]").forEach(b => b.onclick = () => guarded(async () => {
      if (!confirm("Ακύρωση παραγγελίας; Η φωτογραφία της οικογένειας ξεκλειδώνει.")) return;
      await api("POST", `/api/orders/${b.dataset.cancel}/status`, {status: "cancelled"}); loadOrders(); refreshState();
    }));
  });
}

/* ------------------------------------------------------------ settings tab */
async function loadSettings() {
  await guarded(async () => {
    const d = await api("GET", "/api/settings");
    S.settings = d;
    const st = d.settings;
    $("#qrSetup").src = "/api/qr?data=" + encodeURIComponent(d.urls.setup);
    $("#qrPhone").src = "/api/qr?data=" + encodeURIComponent(d.urls.phone);
    $("#urlInfo").innerHTML = `Διεύθυνση MacBook: <b>${esc(d.urls.ip)}</b> (${esc(d.urls.hostname)}) · όλες: ${esc(d.urls.all_ips.join(", ") || "–")}<br>
      Ρύθμιση: <code>${esc(d.urls.setup)}</code>`;
    $("#printerForms").innerHTML = Object.entries(st.printers).map(([k, p]) => `
      <div class="printer span2" data-printer="${k}">
        <h3>${esc(p.label)} <span class="muted small">(${k})</span></h3>
        <label>Εκτυπωτής macOS (ουρά CUPS)
          <select data-f="queue"><option value="">– επιλέξτε –</option>${[...new Set([...d.printers_available, p.queue].filter(Boolean))].map(q =>
            `<option ${q === p.queue ? "selected" : ""}>${esc(q)}</option>`).join("")}</select></label>
        <label>Τρόπος εκτύπωσης
          <select data-f="mode">
            <option value="preview" ${p.mode === "preview" ? "selected" : ""}>Άνοιγμα στην Προεπισκόπηση (⌘P) – για δοκιμές</option>
            <option value="direct" ${p.mode === "direct" ? "selected" : ""}>Απευθείας εκτύπωση με 1 κλικ</option>
            <option value="files" ${p.mode === "files" ? "selected" : ""}>Μόνο δημιουργία αρχείων</option>
          </select></label>
        <label>Φύλλο <select data-f="sheet">${d.sheets.map(s => `<option ${s === p.sheet ? "selected" : ""}>${s}</option>`).join("")}</select></label>
        <div class="grid2">
          <label>Περιθώριο (mm) <input data-f="margin_mm" type="number" step="0.5" value="${p.margin_mm}"></label>
          <label>Απόσταση (mm) <input data-f="gap_mm" type="number" step="0.5" value="${p.gap_mm}"></label>
          <label>DPI <input data-f="dpi" type="number" step="1" value="${p.dpi}"></label>
          <label class="row"><input data-f="cut_marks" type="checkbox" ${p.cut_marks ? "checked" : ""}> Σημάδια κοπής</label>
        </div>
        <label>Επιπλέον επιλογές lp (προχωρημένο) <input data-f="lp_options" value="${esc(p.lp_options)}" placeholder="π.χ. -o media=A4"></label>
        <button class="btn small" data-cal="${k}">📏 Σελίδα βαθμονόμησης</button>
      </div>`).join("");
    $$("[data-cal]").forEach(b => b.onclick = () => guarded(async () => {
      await saveSettings(true);
      const r = await api("POST", `/api/printers/${b.dataset.cal}/calibration`); toast(r.message, !r.ok, 7000);
    }));
    $("#tvTitle").value = st.tv.title; $("#tvSubtitle").value = st.tv.subtitle; $("#tvIdle").value = st.tv.idle_text;
    $("#tvPrices").checked = st.tv.show_prices;
    $("#retDays").value = st.retention_days; $("#retHours").value = st.unordered_retention_hours;
    $("#reqConsent").checked = st.require_consent; $("#phoneNew").checked = st.allow_phone_new_session;
    $("#perSession").value = st.photos_per_session;
    $("#enhLevel").innerHTML = Object.entries(ENHANCE).map(([k, v]) =>
      `<option value="${k}" ${k === (st.enhance || "normal") ? "selected" : ""}>${v}</option>`).join("");
    $("#dataDir").textContent = "Φάκελος δεδομένων: " + (S.state ? S.state.data_dir : "");
  });
}

async function saveSettings(quiet) {
  const printers = {};
  $$("#printerForms .printer").forEach(el => {
    const o = {};
    $$("[data-f]", el).forEach(i => o[i.dataset.f] = i.type === "checkbox" ? i.checked : i.type === "number" ? +i.value : i.value);
    printers[el.dataset.printer] = o;
  });
  await api("PUT", "/api/settings", {
    settings: {
      printers, retention_days: +$("#retDays").value, unordered_retention_hours: +$("#retHours").value,
      require_consent: $("#reqConsent").checked, allow_phone_new_session: $("#phoneNew").checked,
      photos_per_session: +$("#perSession").value,
      enhance: $("#enhLevel").value,
      tv: {title: $("#tvTitle").value, subtitle: $("#tvSubtitle").value, idle_text: $("#tvIdle").value, show_prices: $("#tvPrices").checked},
    },
  });
  if (!quiet) toast("Οι ρυθμίσεις αποθηκεύτηκαν");
  refreshState();
}
const ENHANCE = {off: "Χωρίς βελτίωση", soft: "Ήπια", normal: "Κανονική (προτείνεται)", strong: "Έντονη"};
async function enhancePreview() {
  const r = await fetch("/api/enhance/preview?level=" + $("#enhLevel").value + "&t=" + Date.now());
  if (!r.ok) { const j = await r.json().catch(() => ({})); throw new Error(j.detail || "Η δοκιμή απέτυχε"); }
  const url = URL.createObjectURL(await r.blob());
  $("#enhImg").src = url; $("#enhFig").classList.remove("hidden");
}
$("#btnEnhPreview").onclick = () => guarded(enhancePreview);
$("#enhLevel").onchange = () => { if (!$("#enhFig").classList.contains("hidden")) guarded(enhancePreview); };
$("#btnSaveSettings").onclick = () => guarded(() => saveSettings(false));
$("#btnShutdown").onclick = () => guarded(async () => {
  if (!confirm("Τερματισμός του Santa Photo Gifts;\n\nΤο iPhone και η TV θα αποσυνδεθούν. Για να ξεκινήσει ξανά: διπλό κλικ στην εφαρμογή.")) return;
  await api("POST", "/api/shutdown");
  document.body.innerHTML = '<div style="font:20px -apple-system,sans-serif;padding:60px;text-align:center">⏻ Το Santa Photo Gifts τερματίστηκε.<br><br>' +
    '<span style="color:#777">Για να ξεκινήσει ξανά: διπλό κλικ στην εφαρμογή «Santa Photo Gifts».</span></div>';
});
$("#btnRotate").onclick = () => guarded(async () => {
  if (!confirm("Νέο κλειδί; Το iPhone θα χρειαστεί να σκανάρει ξανά το QR «Κάμερα».")) return;
  await api("POST", "/api/phone-key/rotate"); loadSettings();
});
$("#btnRetention").onclick = () => guarded(async () => {
  const r = await api("POST", "/api/maintenance/retention");
  toast(r.purged.length ? "Διαγράφηκαν φωτογραφίες των οικογενειών: " + r.purged.map(n => "#" + n).join(", ") : "Δεν υπήρχε κάτι για διαγραφή");
});

/* ------------------------------------------------------------ products tab (sizes, shape, test print) */
const SHAPES = {rect: "Ορθογώνιο (ίσιες γωνίες)", rounded: "Στρογγυλεμένες γωνίες", circle: "Κύκλος / Οβάλ", heart: "Καρδιά"};
let P = {data: null, timers: {}, dirty: {}};

async function loadProducts(force) {
  if (!force && Object.values(P.dirty).some(Boolean) && P.data) return;   // keep unsaved edits
  await guarded(async () => {
    P.data = await api("GET", "/api/products");
    P.dirty = {};
    $("#pvPhoto").disabled = !P.data.has_photo;
    $("#pvPhoto").closest("label").title = P.data.has_photo ? "" : "Δεν υπάρχει ακόμη επιβεβαιωμένη φωτογραφία";
    renderTemplateCard(P.data.template);
    const cur = P.data.products.currency;
    $("#productEditors").innerHTML = P.data.products.products.map(p => {
      const box = p.photo_box_mm;
      return `<div class="card peditor" data-key="${p.key}">
        <div class="pv"><img alt=""><span class="busy"></span></div>
        <div>
          <div class="head">
            <input data-f="name" value="${esc(p.name)}" maxlength="40" title="Όνομα (φαίνεται στην TV)">
            <label class="row">Τιμή <input data-f="price" type="number" step="0.5" min="0" value="${p.price}" style="width:90px"> ${esc(cur)}</label>
            <label class="row"><input data-f="enabled" type="checkbox" ${p.enabled ? "checked" : ""}> Ενεργό (φαίνεται στην TV)</label>
            <span class="dirty hidden">● Μη αποθηκευμένες αλλαγές</span>
          </div>
          <div class="fgrid">
            <label>Πλάτος (mm) <input data-f="width" type="number" step="0.5" min="5" max="400" value="${p.canvas_mm[0]}"></label>
            <label>Ύψος (mm) <input data-f="height" type="number" step="0.5" min="5" max="400" value="${p.canvas_mm[1]}"></label>
            <label>Σχήμα <select data-f="shape">${Object.entries(SHAPES).map(([k, v]) => `<option value="${k}" ${p.shape === k ? "selected" : ""}>${v}</option>`).join("")}</select></label>
            <label class="corner">Ακτίνα γωνιών (mm) <input data-f="corner" type="number" step="0.5" min="0" value="${p.corner_mm || 0}"></label>
            <label title="Επιπλέον εικόνα γύρω-γύρω, για να μη μείνει λευκή άκρη αν η τοποθέτηση δεν είναι τέλεια">Bleed – περιθώριο ασφαλείας (mm) <input data-f="bleed" type="number" step="0.5" min="0" max="10" value="${p.bleed_mm || 0}"></label>
            <label>Η φωτογραφία καλύπτει <select data-f="photo_mode">
              <option value="full" ${box ? "" : "selected"}>Όλο το προϊόν</option>
              <option value="part" ${box ? "selected" : ""}>Μέρος, στο κέντρο (λευκό γύρω)</option></select></label>
            <label class="part">Πλάτος φωτογραφίας (mm) <input data-f="photo_width" type="number" step="0.5" min="5" value="${box ? box[2] : p.canvas_mm[0]}"></label>
            <label class="part">Ύψος φωτογραφίας (mm) <input data-f="photo_height" type="number" step="0.5" min="5" value="${box ? box[3] : p.canvas_mm[1]}"></label>
            <label>Template <select data-f="template">${Object.entries(TEMPLATES).map(([k, v]) => `<option value="${k}" ${(p.template || "") === k ? "selected" : ""}>${v}</option>`).join("")}</select></label>
          </div>
          <div class="sizes">
            <div class="szhead"><b>Επιπλέον μεγέθη</b> <span class="muted small">(διαλέγονται στην παραγγελία· εκεί υπάρχει και «📏 Άλλο μέγεθος» για ό,τι θέλετε)</span></div>
            <div class="szrows">${(p.sizes || []).map(sizeRow).join("")}</div>
            <button class="btn small" data-act="addsize" type="button">＋ Προσθήκη μεγέθους</button>
          </div>
          <label class="row"><input data-f="auto_print" type="checkbox" ${p.auto_print ? "checked" : ""}> 🖨️ Αυτόματη εκτύπωση μόλις επιβεβαιωθεί η φωτογραφία (στον εκτυπωτή του προϊόντος)</label>
          <label class="row"><input data-f="mirror" type="checkbox" ${p.mirror ? "checked" : ""}> Κατοπτρισμός (καθρέφτης) – σωστό για sublimation, εφόσον ο οδηγός Epson ΔΕΝ κάνει ήδη mirror</label>
          <div class="pinfo"></div>
          <div class="pactions">
            <button class="btn primary" data-act="save">💾 Αποθήκευση</button>
            <span class="spacer"></span>
            <label class="row">Αντίτυπα <input data-f="copies" type="number" min="1" max="40" value="1"></label>
            <button class="btn" data-act="test">🖨️ Δοκιμαστική εκτύπωση</button>
            <a class="btn small hidden" data-act="pdf" target="_blank">📄 PDF</a>
            <button class="btn small" data-act="reset" title="Επαναφορά στις αρχικές (ενδεικτικές) διαστάσεις">↺ Αρχικές</button>
          </div>
        </div></div>`;
    }).join("");
    $$("#productEditors .peditor").forEach(el => {
      const key = el.dataset.key;
      const sizesChanged = () => { P.dirty[key] = true; refreshEditor(el); };
      const bindSizes = () => $$(".szrow", el).forEach(r => {
        $$("input", r).forEach(i => i.oninput = sizesChanged);
        $("[data-rm]", r).onclick = () => { r.remove(); sizesChanged(); };
      });
      $("[data-act=addsize]", el).onclick = () => {
        $(".szrows", el).insertAdjacentHTML("beforeend", sizeRow({w: "", h: "", price: $("[data-f=price]", el).value}));
        bindSizes(); sizesChanged(); $(".szrow:last-child input", el).focus();
      };
      bindSizes();
      $$("[data-f]", el).forEach(i => {
        if (i.dataset.f === "copies") return;
        const h = () => { P.dirty[key] = true; refreshEditor(el); schedulePreview(el); };
        i.addEventListener("input", h); i.addEventListener("change", h);
      });
      $("[data-act=save]", el).onclick = () => guarded(async () => {
        P.data = await api("PUT", "/api/products/" + key, editorBody(el));
        P.dirty[key] = false; refreshEditor(el); schedulePreview(el, 0);
        toast("Αποθηκεύτηκε: " + $("[data-f=name]", el).value + ". Η TV και οι νέες παραγγελίες χρησιμοποιούν τις νέες διαστάσεις.");
        refreshState();
      });
      $("[data-act=test]", el).onclick = () => guarded(async () => {
        const b = $("[data-act=test]", el); b.disabled = true; const old = b.textContent; b.textContent = "⏳ Ετοιμασία…";
        try {
          const body = Object.assign(editorBody(el), {copies: +$("[data-f=copies]", el).value || 1, use_photo: usePhoto()});
          const r = await api("POST", `/api/products/${key}/test-print`, body);
          const a = $("[data-act=pdf]", el); a.href = `/api/test-file/test_${key}.pdf?t=${Date.now()}`; a.classList.remove("hidden");
          toast(r.message + (P.dirty[key] ? "\n(Τυπώθηκαν οι τιμές της οθόνης – δεν έχουν αποθηκευτεί ακόμη)" : ""), !r.ok, 8000);
        } finally { b.disabled = false; b.textContent = old; }
      });
      $("[data-act=reset]", el).onclick = () => guarded(async () => {
        if (!confirm("Επαναφορά στις αρχικές ενδεικτικές διαστάσεις;")) return;
        await api("POST", `/api/products/${key}/reset`); P.dirty[key] = false; loadProducts(true);
      });
      refreshEditor(el); schedulePreview(el, 0);
    });
  });
}

const TEMPLATES = {"": "Χωρίς (μόνο φωτογραφία)", "xmas": "🎄 Χριστουγεννιάτικο με λογότυπο", "xmas_nologo": "🎄 Χριστουγεννιάτικο χωρίς λογότυπο", "torn": "📄 Σχισμένη φωτογραφία με λογότυπο κάτω", "torn_nologo": "📄 Σχισμένη φωτογραφία χωρίς λογότυπο"};
const TEMPLATE_SHORT = {"xmas": "🎄 Χριστουγεννιάτικο", "xmas_nologo": "🎄 χωρίς λογότυπο", "torn": "📄 Σχισμένη", "torn_nologo": "📄 Σχισμένη χωρίς λογότυπο"};

function renderTemplateCard(t) {
  $("#tplStyle").innerHTML = Object.entries(t.styles).map(([k, v]) => `<option value="${k}" ${t.style === k ? "selected" : ""}>${esc(v)}</option>`).join("");
  if (document.activeElement !== $("#tplText")) $("#tplText").value = t.text || "";
  const img = $("#tplLogo");
  img.classList.toggle("hidden", !t.logo); $("#tplNoLogo").classList.toggle("hidden", !!t.logo);
  if (t.logo) img.src = "/api/template/logo?v=" + t.logo_version;
  $("#tplRemove").classList.toggle("hidden", t.logo !== "user");
}
function templateChanged(t) {
  P.data.template = t; renderTemplateCard(t);
  $$("#productEditors .peditor").forEach(el => schedulePreview(el, 0));
}
$("#tplUpload").onclick = () => $("#tplFile").click();
$("#tplFile").onchange = () => guarded(async () => {
  const f = $("#tplFile").files[0]; if (!f) return;
  const fd = new FormData(); fd.append("file", f);
  try { templateChanged(await api("POST", "/api/template/logo", fd)); toast("Το λογότυπο αποθηκεύτηκε."); }
  finally { $("#tplFile").value = ""; }
});
$("#tplRemove").onclick = () => guarded(async () => {
  if (!confirm("Αφαίρεση του λογότυπου;")) return;
  templateChanged(await api("DELETE", "/api/template/logo"));
});
$("#tplStyle").onchange = () => guarded(async () => templateChanged(await api("PUT", "/api/template", {style: $("#tplStyle").value})));
let tplTextTimer;
$("#tplText").oninput = () => { clearTimeout(tplTextTimer); tplTextTimer = setTimeout(() => guarded(async () => templateChanged(await api("PUT", "/api/template", {text: $("#tplText").value}))), 700); };

function usePhoto() { return $("#pvPhoto").checked; }
$$("input[name=pvSrc]").forEach(r => r.onchange = () => $$("#productEditors .peditor").forEach(el => schedulePreview(el, 0)));

function editorBody(el) {
  const o = {};
  $$("[data-f]", el).forEach(i => { if (i.dataset.f !== "copies") o[i.dataset.f] = i.type === "checkbox" ? i.checked : i.value; });
  o.sizes = $$(".szrow", el).map(r => ({width: $("[data-z=w]", r).value, height: $("[data-z=h]", r).value, price: $("[data-z=price]", r).value}));
  return o;
}
function sizeRow(z) {
  return `<div class="szrow">
    <input data-z="w" type="number" step="0.5" min="5" max="400" placeholder="πλάτος" value="${z.w}"> ×
    <input data-z="h" type="number" step="0.5" min="5" max="400" placeholder="ύψος" value="${z.h}"> mm ·
    τιμή <input data-z="price" type="number" step="0.5" min="0" value="${z.price}"> ${esc(P.data.products.currency)}
    <button class="btn small" data-rm type="button" title="Αφαίρεση">✕</button></div>`;
}

function refreshEditor(el) {
  const b = editorBody(el), key = el.dataset.key;
  $(".corner", el).classList.toggle("hidden", b.shape !== "rounded");
  $$(".part", el).forEach(x => x.classList.toggle("hidden", b.photo_mode !== "part"));
  $(".dirty", el).classList.toggle("hidden", !P.dirty[key]);
  const w = +b.width, h = +b.height, bl = +b.bleed || 0;
  const p = P.data.products.products.find(x => x.key === key);
  const sh = P.data.sheets[p.printer] || P.data.sheets.sublimation;
  const info = $(".pinfo", el);
  if (!(w >= 5 && h >= 5)) { info.className = "pinfo bad"; info.textContent = "Γράψτε πλάτος και ύψος (τουλάχιστον 5 mm)."; return; }
  const pw = w + 2 * bl, ph = h + 2 * bl, uw = sh.size[0] - 2 * sh.margin_mm, uh = sh.size[1] - 2 * sh.margin_mm;
  const fits = (pw <= uw && ph <= uh) || (ph <= uw && pw <= uh);
  const perSheet = fits ? Math.max(Math.floor((uw + 4) / (pw + 4)) * Math.floor((uh + 4) / (ph + 4)),
                                   Math.floor((uw + 4) / (ph + 4)) * Math.floor((uh + 4) / (pw + 4))) : 0;
  info.className = "pinfo " + (fits ? "ok" : "bad");
  info.innerHTML = fits
    ? `Τελικό προϊόν <b>${w} × ${h} mm</b> · αρχείο εκτύπωσης με bleed <b>${pw} × ${ph} mm</b> · περίπου <b>${perSheet}</b> τεμάχια ανά φύλλο ${esc(sh.sheet)}`
    : `⚠️ Με το bleed γίνεται ${pw} × ${ph} mm και δεν χωράει στο φύλλο ${esc(sh.sheet)} (μέγιστο ${uw} × ${uh} mm).`;
}

function schedulePreview(el, delay = 450) {
  const key = el.dataset.key;
  clearTimeout(P.timers[key]);
  P.timers[key] = setTimeout(async () => {
    const busy = $(".busy", el); busy.textContent = "⏳";
    try {
      const r = await fetch(`/api/products/${key}/preview`, {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(Object.assign(editorBody(el), {use_photo: usePhoto()}))});
      if (!r.ok) { const d = await r.json().catch(() => ({})); const info = $(".pinfo", el); info.className = "pinfo bad"; info.textContent = "⚠️ " + (d.detail || "Σφάλμα"); return; }
      const img = $(".pv img", el), url = URL.createObjectURL(await r.blob());
      if (img.dataset.url) URL.revokeObjectURL(img.dataset.url);
      img.src = url; img.dataset.url = url;
      refreshEditor(el);
    } finally { busy.textContent = ""; }
  }, delay);
}
window.addEventListener("beforeunload", e => { if (Object.values(P.dirty).some(Boolean)) { e.preventDefault(); e.returnValue = ""; } });

document.addEventListener("click", ev => { const b = ev.target.closest("button"); if (b) setTimeout(() => b.blur(), 0); });

connectWS();
refreshState();
