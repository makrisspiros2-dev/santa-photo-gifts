/* iPhone camera page: takes photos with the native camera and sends them to the MacBook. */
const $ = s => document.querySelector(s);
const params = new URLSearchParams(location.search);
if (params.get("k")) { localStorage.setItem("santaKey", params.get("k")); history.replaceState(null, "", "/phone"); }
const KEY = localStorage.getItem("santaKey") || "";
let session = null, queue = [], uploading = false, per = 3;

function setNet(text, cls) { const n = $("#net"); n.textContent = text; n.className = "net " + (cls || ""); }

async function call(method, url, body) {
  const r = await fetch(url, {method, body, headers: {"X-Phone-Key": KEY}, cache: "no-store"});
  let d = null; try { d = await r.json(); } catch (e) {}
  if (!r.ok) { const err = new Error((d && d.detail) || ("Σφάλμα " + r.status)); err.status = r.status; throw err; }
  return d;
}

async function poll() {
  if (!KEY) { $("#msg").textContent = "Σκανάρετε το QR «Κάμερα» από τις Ρυθμίσεις του MacBook."; setNet("χωρίς σύζευξη", "bad"); return; }
  try {
    const st = await call("GET", "/api/phone/state");
    setNet("✓ MacBook", "ok");
    per = st.photos_per_session;
    $("#newFam").classList.toggle("hidden", !st.allow_new_session);
    const prev = session && session.id;
    session = st.session;
    render(prev);
  } catch (e) {
    setNet(e.status === 401 ? "χωρίς σύζευξη" : "χωρίς σύνδεση", "bad");
    $("#msg").textContent = e.status === 401 ? e.message : "Δεν βρίσκω το MacBook – ελέγξτε το Wi-Fi.";
  }
}

function render(prevId) {
  const fam = $("#family");
  const canShoot = session && session.status === "capturing";
  $("#shoot").classList.toggle("disabled", !canShoot);
  $("#lib").classList.toggle("disabled", !canShoot);
  if (!session) {
    fam.classList.add("none"); $("#num").textContent = "–"; $("#count").textContent = "";
    $("#msg").textContent = "Πατήστε «Νέα οικογένεια» στο MacBook";
  } else {
    fam.classList.remove("none");
    $("#num").textContent = "#" + String(session.number).padStart(4, "0");
    $("#count").textContent = `Φωτογραφίες: ${session.photos}/${per}`;
    $("#msg").textContent = canShoot ? (session.photos >= per ? "Αρκετές λήψεις! Επιλέξτε στο MacBook." : "Έτοιμο για λήψη") :
      "Η φωτογραφία επιλέχθηκε – για νέα λήψη πατήστε «Νέα οικογένεια»";
  }
  if (prevId && session && session.id !== prevId) { queue = queue.filter(q => q.state !== "done"); drawQueue(); }
}

function drawQueue() {
  const lbl = {wait: "⏳ αναμονή", up: "⬆️ αποστολή", done: "✓ στο MacBook", fail: "✗ "};
  $("#queue").innerHTML = queue.slice(-9).map(q =>
    `<div class="q ${q.state}"><img src="${q.url}"><div class="s">${lbl[q.state]}${q.state === "fail" ? q.err : ""}${q.pct && q.state === "up" ? " " + q.pct + "%" : ""}</div></div>`).join("");
}

function enqueue(files) {
  if (!session) return;
  for (const f of files) queue.push({file: f, url: URL.createObjectURL(f), sid: session.id, state: "wait", tries: 0});
  drawQueue(); pump();
}

function sendOne(q) {
  return new Promise((resolve, reject) => {
    const fd = new FormData();
    fd.append("session_id", q.sid); fd.append("file", q.file, q.file.name || "photo.jpg");
    const x = new XMLHttpRequest();
    x.open("POST", "/api/phone/upload");
    x.setRequestHeader("X-Phone-Key", KEY);
    x.timeout = 120000;
    x.upload.onprogress = e => { if (e.lengthComputable) { q.pct = Math.round(e.loaded / e.total * 100); drawQueue(); } };
    x.onload = () => {
      let d = null; try { d = JSON.parse(x.responseText); } catch (e) {}
      if (x.status >= 200 && x.status < 300) resolve(d);
      else { const err = new Error((d && d.detail) || ("Σφάλμα " + x.status)); err.status = x.status; reject(err); }
    };
    x.onerror = x.ontimeout = () => reject(new Error("δίκτυο"));
    x.send(fd);
  });
}

async function pump() {
  if (uploading) return;
  uploading = true;
  try {
    let q;
    while ((q = queue.find(x => x.state === "wait"))) {
      q.state = "up"; q.pct = 0; drawQueue();
      try {
        await sendOne(q); q.state = "done";
        if (navigator.vibrate) navigator.vibrate(60);
      } catch (e) {
        if (e.status === 409 || e.status === 401 || e.status === 413) { q.state = "fail"; q.err = e.message; }   // never retried: wrong family
        else if (++q.tries < 5) { q.state = "wait"; drawQueue(); await new Promise(r => setTimeout(r, 1500 * q.tries)); }
        else { q.state = "fail"; q.err = "αποτυχία δικτύου – ξαναδοκιμάστε"; }
      }
      drawQueue(); poll();
    }
  } finally { uploading = false; }
}

$("#cam").onchange = e => { enqueue([...e.target.files]); e.target.value = ""; };
$("#libIn").onchange = e => { enqueue([...e.target.files]); e.target.value = ""; };
$("#newFam").onclick = async () => {
  if (!confirm("Νέα οικογένεια;")) return;
  try { await call("POST", "/api/phone/new-session"); queue = []; drawQueue(); poll(); } catch (e) { alert(e.message); }
};
document.addEventListener("visibilitychange", () => { if (!document.hidden) { poll(); pump(); } });
setInterval(poll, 2000);
poll();
