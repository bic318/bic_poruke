// Live SMS counter, STOP line and short-link check for the compose screen.
// Mirrors poruke/services/text.py and links.py; the server re-checks everything.
(function () {
  const cfg = JSON.parse(document.getElementById("compose-config").textContent);
  const templates = JSON.parse(document.getElementById("templates-data").textContent);
  const msg = document.getElementById("msg");
  if (!msg) return;

  const BASIC = "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà";
  const EXT = "^{}\\[~]|€";
  const TR = { "č": "c", "ć": "c", "Č": "C", "Ć": "C", "š": "s", "Š": "S", "ž": "z", "Ž": "Z", "đ": "dj", "Đ": "Dj",
    "‘": "'", "’": "'", "‚": "'", "“": '"', "”": '"', "„": '"', "–": "-", "—": "-", "…": "...", " ": " " };
  const STOP_RES = [
    /\s*(reply\s+)?stop\s+(to\s+)?(opt[\s-]*out|unsubscribe|end)[.!]?\s*$/i,
    /\s*odgovorite\s+stop\s+za\s+odjavu[.!]?\s*$/i,
  ];
  const $ = (id) => document.getElementById(id);
  const fmt = (n) => n.toLocaleString("en-US");
  const T = cfg.t;  // translated strings from the server
  const tr = (s, vals) => s.replace(/%\((\w+)\)s/g, (_, k) => vals[k]);

  function stripStop(t) {
    const orig = t.replace(/\s+$/, "");
    let out = orig;
    STOP_RES.forEach((re) => { out = out.replace(re, ""); });
    out = out.replace(/\s+$/, "");
    return [out, out !== orig];
  }
  function translit(t) { return cfg.transliterate ? Array.from(t).map((c) => TR[c] ?? c).join("") : t; }
  function count(t) {
    let gsm = true, units = 0;
    for (const ch of t) {
      if (BASIC.includes(ch)) units += 1;
      else if (EXT.includes(ch)) units += 2;
      else { gsm = false; break; }
    }
    if (!gsm) units = t.length;
    const single = gsm ? 160 : 70, part = gsm ? 153 : 67;
    const segs = units <= single ? 1 : Math.ceil(units / part);
    return { gsm, units, segs, cap: segs === 1 ? single : segs * part };
  }
  function hosts(t) {
    const out = [];
    let m; const re = /https?:\/\/([^\/\s]+)/gi;
    while ((m = re.exec(t)) !== null) out.push(m[1].toLowerCase().replace(/^www\./, ""));
    const re2 = /(?:^|[^\w\/.])([a-z0-9-]+\.[a-z]{2,})\/\S+/gi;
    while ((m = re2.exec(t)) !== null) { const h = m[1].toLowerCase(); if (!out.includes(h)) out.push(h); }
    return out;
  }
  function oneMode() {
    const r = document.querySelector('input[name="audience"]:checked');
    return r && r.value === "one";
  }
  function selectedPeople() {
    if (oneMode()) return $("id_to_contact").value ? 1 : 0;
    let n = 0;
    document.querySelectorAll('input[name="include_lists"]:checked').forEach((el) => { n += Number(el.closest("label").dataset.size || 0); });
    return n;
  }

  function update() {
    const [core, dup] = stripStop(msg.value);
    const full = (core ? core + "\n" : "") + cfg.footer;
    const counted = translit(full.replace(/\{ime\}/g, "XXXXXXXXXX").replace(/\{org\}/g, cfg.org).replace(/\{lista\}/g, "Announcements"));
    const c = count(counted);
    const hasPic = picCount() > 0;
    const box = $("counter");
    box.classList.toggle("long", !hasPic && c.segs >= 3);
    $("count-badge").textContent = hasPic ? "1 MMS" : c.segs + " SMS";
    $("count-title").textContent = hasPic ? T.one_mms
      : (c.segs === 1 ? T.fits_one : tr(T.splits, { n: c.segs })) + (c.segs >= 3 ? T.shorten : "");
    $("count-detail").textContent = hasPic
      ? tr(T.detail_mms, { units: fmt(c.units) })
      : tr(T.detail_sms, { units: fmt(c.units), cap: fmt(c.cap), left: c.cap - c.units, next: c.segs + 1 });
    $("count-enc").textContent = c.gsm ? T.enc_gsm : T.enc_ucs;
    $("dup-note").hidden = !dup;
    const people = selectedPeople();
    const each = hasPic ? "1 MMS" : c.segs + " SMS";
    const total = fmt(hasPic ? people : people * c.segs) + (hasPic ? " MMS" : " SMS");
    $("count-total").textContent = oneMode()
      ? (people ? tr(T.one_person, { each: each }) : T.pick_person)
      : (people ? tr(T.total, { people: fmt(people), each: each, total: total }) : T.pick);

    const bad = hosts(msg.value).filter((h) => cfg.blocked.includes(h));
    const warn = $("link-warn");
    warn.classList.toggle("show", bad.length > 0);
    if (bad.length) $("link-host").textContent = bad[0];
    $("preview-btn").disabled = bad.length > 0;
  }

  // ---- Pictures: up to cfg.max_pictures; each one can be removed with ✕ before sending.
  const picInput = $("id_pictures");
  const picsBox = $("pics");
  const addTile = $("pic-add");
  let chosen = [];  // pictures picked on this visit (not uploaded yet)
  const existingLeft = () => picsBox.querySelectorAll(".pic[data-existing]:not([hidden])").length;
  function picCount() { return existingLeft() + chosen.length; }
  function syncInput() {
    const dt = new DataTransfer();
    chosen.forEach((f) => dt.items.add(f));
    picInput.files = dt.files;
  }
  function renderPics() {
    picsBox.querySelectorAll(".pic[data-new]").forEach((el) => { URL.revokeObjectURL(el.dataset.url); el.remove(); });
    chosen.forEach((f, i) => {
      const url = URL.createObjectURL(f);
      const div = document.createElement("div");
      div.className = "pic"; div.dataset.new = String(i); div.dataset.url = url;
      const img = document.createElement("img"); img.src = url; img.alt = f.name;
      const x = document.createElement("button");
      x.type = "button"; x.className = "pic-x"; x.textContent = "✕"; x.title = T.remove_pic;
      x.setAttribute("aria-label", T.remove_pic + ": " + f.name);
      x.addEventListener("click", () => { chosen.splice(i, 1); syncInput(); renderPics(); update(); picInput.focus(); });
      const size = document.createElement("span");
      size.className = "pic-size";
      size.textContent = f.size >= 1048576 ? (f.size / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(f.size / 1024)) + " KB";
      div.append(img, x, size);
      picsBox.insertBefore(div, addTile);
    });
    const n = picCount();
    addTile.hidden = n >= cfg.max_pictures;
    $("pic-count").textContent = n ? tr(T.pics_count, { n: n, max: cfg.max_pictures }) : "";
  }
  if (picInput) {
    picInput.addEventListener("change", () => {
      const picked = Array.from(picInput.files || []);
      const room = cfg.max_pictures - picCount();
      if (picked.length > room) alert(T.pics_full);
      chosen = chosen.concat(picked.slice(0, Math.max(room, 0)));
      syncInput(); renderPics(); update();
    });
    picsBox.addEventListener("click", (e) => {
      const x = e.target.closest(".pic[data-existing] .pic-x");
      if (!x) return;
      const pic = x.closest(".pic");
      pic.querySelector('input[name="remove_picture"]').checked = true;
      pic.hidden = true;
      renderPics(); update(); picInput.focus();
    });
    renderPics();
  }

  document.querySelectorAll("[data-insert]").forEach((b) => b.addEventListener("click", () => {
    const t = b.dataset.insert, s = msg.selectionStart ?? msg.value.length;
    msg.value = msg.value.slice(0, s) + t + msg.value.slice(msg.selectionEnd ?? s);
    msg.focus(); msg.selectionStart = msg.selectionEnd = s + t.length; update();
  }));
  const tpl = $("template");
  if (tpl) tpl.addEventListener("change", () => {
    if (!tpl.value) return;
    if (msg.value.trim() && !confirm(T.replace_confirm)) { tpl.value = ""; return; }
    msg.value = templates[tpl.value] || ""; tpl.value = ""; update();
  });
  const when = () => { const later = document.querySelector('input[name="when"]:checked'); $("send-at-wrap").hidden = !(later && later.value === "later"); };
  document.querySelectorAll('input[name="when"]').forEach((r) => r.addEventListener("change", when));
  ["input", "change"].forEach((ev) => document.addEventListener(ev, update));
  when(); update();
})();

// Send to: lists or one person
(function () {
  const lists = document.getElementById("to-lists"), one = document.getElementById("to-one");
  const input = document.getElementById("person"), hidden = document.getElementById("id_to_contact");
  if (!lists || !one || !input || !hidden) return;
  const options = Array.from(document.querySelectorAll("#people option"));
  function show() {
    const r = document.querySelector('input[name="audience"]:checked');
    const isOne = r && r.value === "one";
    lists.hidden = isOne;
    one.hidden = !isOne;
    document.getElementById("msg").dispatchEvent(new Event("input", { bubbles: true }));
  }
  function pick() {
    const v = input.value.trim().toLowerCase();
    const digits = v.replace(/\D/g, "");
    let hit = options.find((o) => o.value.toLowerCase() === v);
    if (!hit && digits.length >= 7) {
      const matches = options.filter((o) => o.value.replace(/\D/g, "").endsWith(digits.slice(-10)));
      if (matches.length === 1) hit = matches[0];
    }
    hidden.value = hit ? hit.dataset.id : "";
    input.setAttribute("aria-invalid", v && !hit ? "true" : "false");
    document.getElementById("msg").dispatchEvent(new Event("input", { bubbles: true }));
  }
  document.querySelectorAll('input[name="audience"]').forEach((r) => r.addEventListener("change", show));
  input.addEventListener("input", pick);
  input.addEventListener("change", pick);
  show();
})();
