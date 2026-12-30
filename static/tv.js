/* TV screen: display only, no controls. Updates through WebSocket. */
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const money = (v, c) => (Number(v) || 0).toFixed(2).replace(".", ",").replace(",00", "") + " " + c;
let lastKey = "", thanksTimer = null;

function show(id) { ["idle", "products", "thanks"].forEach(s => $("#" + s).classList.toggle("hidden", s !== id)); }

function preload(urls) {
  return Promise.all(urls.map(u => new Promise(res => { const i = new Image(); i.onload = i.onerror = res; i.src = u; })));
}

async function refresh() {
  let st;
  try { st = await (await fetch("/api/tv/state", {cache: "no-store"})).json(); } catch (e) { return; }
  $("#title").textContent = st.tv.title;
  $("#subtitle").textContent = st.tv.subtitle;
  $("#idleText").textContent = st.tv.idle_text;
  $("#idleProducts").innerHTML = st.products.map(p => `<span>🎁 ${esc(p.name)}</span>`).join("");
  const key = JSON.stringify([st.mode, st.number, st.ts, st.products.map(p => [p.preview, p.price, p.name]), st.tv.show_prices]);
  if (key === lastKey) return;
  lastKey = key;
  clearTimeout(thanksTimer);
  if (st.mode === "products") {
    await preload(st.products.map(p => p.preview));       // swap only when every image is ready
    $("#family").textContent = "Οικογένεια #" + String(st.number).padStart(4, "0");
    // n ≤ 4: one row; otherwise two rows, the shorter bottom row centred (5 → 3 + 2)
    const n = st.products.length, top = n <= 4 ? n : Math.ceil(n / 2), grid = $("#grid");
    grid.style.gridTemplateColumns = `repeat(${top * 2}, 1fr)`;
    grid.style.gridTemplateRows = n <= 4 ? "1fr" : "1fr 1fr";
    grid.style.padding = n <= 4 ? "4vh 3vw" : "0 6vw 2.5vh";
    const startBottom = 1 + (top - (n - top));
    $("#grid").innerHTML = st.products.map((p, i) => `
      <div class="card" style="animation-delay:${i * 0.08}s;${i === top ? `grid-column:${startBottom}/span 2` : ""}">
        <img src="${p.preview}" alt="">
        <div class="label"><span class="name">${esc(p.name)}</span>${st.tv.show_prices ? `<span class="price">${money(p.price, st.currency)}</span>` : ""}</div>
      </div>`).join("");
    show("products");
  } else if (st.mode === "thanks") {
    const ordered = st.products.filter(p => (st.ordered || []).includes(p.key));
    await preload(ordered.map(p => p.preview));
    $("#thanksText").textContent = `Η παραγγελία #${String(st.number).padStart(4, "0")} ετοιμάζεται με αγάπη από τα ξωτικά!`;
    $("#thanksGrid").innerHTML = ordered.slice(0, 5).map(p => `<img src="${p.preview}" alt="">`).join("");
    show("thanks");
    const left = Math.max(3, (st.tv.thanks_seconds || 25) - (Date.now() / 1000 - (st.ts || 0)));
    thanksTimer = setTimeout(() => show("idle"), left * 1000);
  } else {
    show("idle");
  }
}

function connect() {
  const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws/tv");
  ws.onmessage = ev => { const m = JSON.parse(ev.data); if (m.type === "tv" || m.type === "settings") refresh(); };
  ws.onopen = refresh;
  ws.onclose = () => setTimeout(connect, 2000);
  setInterval(() => { if (ws.readyState === 1) ws.send("ping"); }, 20000);
}
setInterval(refresh, 15000);   // safety net
connect();
refresh();

document.addEventListener("dblclick", () => {
  const el = document.documentElement;
  if (!(document.fullscreenElement || document.webkitFullscreenElement)) (el.requestFullscreen || el.webkitRequestFullscreen)?.call(el);
  else (document.exitFullscreen || document.webkitExitFullscreen)?.call(document);
});
document.addEventListener("fullscreenchange", () => $("#fsHint").classList.toggle("hidden", !!document.fullscreenElement));
setTimeout(() => $("#fsHint").classList.add("hidden"), 15000);

/* lights + snow */
const colors = ["#ff4d4d", "#ffd84d", "#4dff88", "#4db8ff", "#ff9e4d"];
$("#lights").innerHTML = Array.from({length: 28}, (_, i) =>
  `<span style="color:${colors[i % 5]};background:${colors[i % 5]};animation-delay:${(i % 4) * 0.6}s"></span>`).join("");
const cv = $("#snow"), g = cv.getContext("2d");
let flakes = [];
function resize() {
  cv.width = innerWidth; cv.height = innerHeight;
  flakes = Array.from({length: Math.round(innerWidth / 14)}, () => ({x: Math.random() * cv.width, y: Math.random() * cv.height,
    r: 1 + Math.random() * 3.2, s: 0.4 + Math.random() * 1.2, d: Math.random() * 6.28}));
}
addEventListener("resize", resize); resize();
(function tick() {
  g.clearRect(0, 0, cv.width, cv.height);
  g.fillStyle = "rgba(255,255,255,.85)";
  for (const f of flakes) {
    f.y += f.s; f.d += 0.01; f.x += Math.sin(f.d) * 0.5;
    if (f.y > cv.height + 5) { f.y = -5; f.x = Math.random() * cv.width; }
    g.beginPath(); g.arc(f.x, f.y, f.r, 0, 6.28); g.fill();
  }
  requestAnimationFrame(tick);
})();
