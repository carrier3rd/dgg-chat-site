// Transcripts tab (Dec 8 2026). The data is a SQLite file split into pieces under data/transcripts/v<version>/;
// sql.js-httpvfs reads only the pages a query needs, with HTTP range requests, so nothing large is downloaded.
(() => {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const BASE = "data/transcripts/";
  const VFS = "vendor/sql.js-httpvfs-0.8.12/";
  const PAGE = 50;
  const nf = new Intl.NumberFormat("en");
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const hms = (t) => {
    t = Math.max(0, Math.floor(t));
    const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
    return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(s).padStart(2, "0");
  };
  const dur = (t) => (t >= 3600 ? Math.floor(t / 3600) + " h " + Math.round((t % 3600) / 60) + " min" : Math.round(t / 60) + " min");
  const fdate = (d) => (d ? new Date(d + "T12:00:00Z").toLocaleDateString("en", { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" }) : "");

  let cur = null, EPS = null, byStem = new Map(), byId = new Map(), worker = null;

  // ---------- data
  const ready = fetch(BASE + "current.json", { cache: "no-cache" })
    .then((r) => (r.ok ? r.json() : Promise.reject(new Error("none"))))
    .then((c) => { cur = c; return fetch(BASE + "v" + c.version + "/episodes.json").then((r) => r.json()); })
    .then((j) => {
      EPS = j.episodes;
      EPS.forEach((e) => { byStem.set(e.ep, e); byId.set(e.id, e); });
      const sel = $("#sp");
      j.speakers.slice(0, 40).forEach(([name, sec]) => {
        const o = document.createElement("option");
        o.value = name; o.textContent = name + " (" + Math.round(sec / 3600) + " h)";
        sel.appendChild(o);
      });
      $("#totals").textContent = nf.format(cur.episodes) + " episodes, " + fdate(cur.first) + " to " + fdate(cur.last) +
        ", " + nf.format(Math.round(cur.hours)) + " hours of talk. Updated " + cur.built.slice(0, 10) + ".";
    });

  const db = () => {
    if (!worker) {
      const cfg = new URL(BASE + "v" + cur.version + "/config.json", location.href).href;
      worker = window.createDbWorker([{ from: "jsonconfig", configUrl: cfg }],
        new URL(VFS + "sqlite.worker.js", location.href).href, new URL(VFS + "sql-wasm.wasm", location.href).href);
    }
    return worker;
  };
  const query = (sql, args) => db().then((w) => w.db.query(sql, args));

  // Turn what someone types into an FTS5 query: quoted phrases stay phrases, other words are each quoted (so
  // punctuation and words like NOT/NEAR can't break the syntax), a trailing * keeps a prefix search, and a capital
  // OR between words means either. Words are otherwise all required.
  const ftsQuery = (s) => {
    const parts = [];
    const re = /"([^"]+)"|(\S+)/g;
    let m;
    while ((m = re.exec(s))) {
      if (m[1]) { const p = m[1].replace(/"/g, " ").trim(); if (p) parts.push('"' + p + '"'); continue; }
      if (m[2] === "OR") { if (parts.length && parts[parts.length - 1] !== "OR") parts.push("OR"); continue; }
      let w = m[2], star = w.endsWith("*");
      w = w.replace(/["*]/g, "").replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, "");
      if (w) parts.push('"' + w + '"' + (star ? "*" : ""));
    }
    while (parts.length && parts[parts.length - 1] === "OR") parts.pop();
    return parts.join(" ");
  };

  // ---------- views
  const views = ["v-results", "v-ep", "v-list"];
  const view = (id) => views.forEach((v) => { $("#" + v).hidden = v !== id; });

  const route = () => {
    const p = new URLSearchParams(location.search);
    const q = p.get("q") || "", sp = p.get("sp") || "", ep = p.get("ep");
    $("#q").value = q;
    if (sp && ![...$("#sp").options].some((o) => o.value === sp)) {
      const o = document.createElement("option"); o.value = sp; o.textContent = sp; $("#sp").appendChild(o);
    }
    $("#sp").value = sp;
    if (ep) return showEp(ep, +p.get("t") || 0);
    if (q.trim()) return search(q, sp, 0);
    return showList();
  };

  // search results
  let lastSearch = null;
  const search = (q, sp, offset) => {
    view("v-results");
    const fq = ftsQuery(q);
    const head = $("#r-head"), list = $("#r-list"), more = $("#r-more");
    if (!offset) { list.innerHTML = ""; head.textContent = "Searching…"; }
    more.hidden = true;
    if (!fq) { head.textContent = "Type a word or phrase to search."; return; }
    lastSearch = { q, sp, offset };
    const sql = "SELECT t.ep AS e, t.start AS s, t.speaker AS who, " +
      "snippet(turns_fts, 0, char(2), char(3), ' … ', 28) AS snip " +
      "FROM turns_fts JOIN turns t ON t.id = turns_fts.rowid " +
      "WHERE turns_fts MATCH ?" + (sp ? " AND t.speaker = ?" : "") +
      " ORDER BY turns_fts.rowid DESC LIMIT ? OFFSET ?";
    const args = sp ? [fq, sp, PAGE + 1, offset] : [fq, PAGE + 1, offset];
    const t0 = performance.now();
    return query(sql, args).then((rows) => {
      if (lastSearch.q !== q || lastSearch.sp !== sp || lastSearch.offset !== offset) return;
      const has = rows.length > PAGE;
      rows.slice(0, PAGE).forEach((r) => {
        const e = byId.get(r.e) || {};
        const li = document.createElement("li");
        const snip = esc(r.snip).replace(/\u0002/g, "<mark>").replace(/\u0003/g, "</mark>");
        const href = "?ep=" + encodeURIComponent(e.ep) + "&t=" + r.s;
        li.innerHTML = '<a class="tr-hit" href="' + href + '"><span class="tr-when">' + esc(fdate(e.date)) + " · " +
          hms(r.s) + "</span> <span class=\"tr-ept\">" + esc(e.title) + "</span></a>" +
          '<p><span class="tr-who">' + esc(r.who || "Unnamed") + ":</span> " + snip + "</p>";
        list.appendChild(li);
      });
      const shown = offset + Math.min(rows.length, PAGE);
      head.textContent = shown ? "Newest first: " + nf.format(shown) + (has ? "+" : "") + " matching turns" +
        (sp ? " by " + sp : "") + " (" + ((performance.now() - t0) / 1000).toFixed(1) + " s)" : "No matches" + (sp ? " by " + sp : "") + ".";
      more.hidden = !has;
      more.onclick = () => search(q, sp, offset + PAGE);
    }).catch((err) => { head.textContent = "Search failed: " + (err && err.message ? err.message : err); });
  };

  // one episode
  let turns = [], audio = $("#e-audio"), curIdx = -1;
  const showEp = (stem, t) => {
    view("v-ep");
    const e = byStem.get(stem);
    if (!e) { $("#e-title").textContent = "Episode not found"; $("#e-meta").textContent = ""; $("#e-turns").innerHTML = ""; return; }
    document.title = e.title + " · Destiny Transcripts";
    $("#e-title").textContent = e.title;
    $("#e-meta").textContent = fdate(e.date) + (e.rerun && e.orig_date ? " (rerun of " + fdate(e.orig_date) + ")" : "") +
      " · " + dur(e.dur) + (e.speakers.length ? " · " + e.speakers.map((x) => x[0]).join(", ") : "");
    if (e.url) { if (audio.dataset.src !== e.url) { audio.src = e.url; audio.dataset.src = e.url; } audio.hidden = false; }
    else audio.hidden = true;
    const ol = $("#e-turns");
    ol.innerHTML = '<li class="note">Loading the transcript…</li>';
    $("#e-find").value = ""; $("#e-found").textContent = "";
    return query("SELECT start AS s, speaker AS who, text FROM turns WHERE ep = ? ORDER BY start", [e.id]).then((rows) => {
      turns = rows; curIdx = -1;
      const frag = document.createDocumentFragment();
      rows.forEach((r, i) => {
        const li = document.createElement("li");
        li.dataset.i = i;
        li.innerHTML = '<button type="button" class="tr-t" data-s="' + r.s + '" aria-label="Play from ' + hms(r.s) + '">' + hms(r.s) +
          '</button><span class="tr-who' + (r.who ? "" : " anon") + '">' + esc(r.who || "Unnamed") + '</span><p>' + esc(r.text) + "</p>";
        frag.appendChild(li);
      });
      ol.innerHTML = "";
      ol.appendChild(frag);
      if (t) {
        const i = indexAt(t);
        const li = ol.children[i];
        if (li) { li.classList.add("tr-target"); li.scrollIntoView({ block: "center" }); }
      }
    }).catch((err) => { ol.innerHTML = '<li class="note">Could not load: ' + esc(err && err.message ? err.message : err) + "</li>"; });
  };
  const indexAt = (t) => { // last turn starting at or before t
    let lo = 0, hi = turns.length - 1, ans = 0;
    while (lo <= hi) { const mid = (lo + hi) >> 1; if (turns[mid].s <= t) { ans = mid; lo = mid + 1; } else hi = mid - 1; }
    return ans;
  };
  $("#e-turns").addEventListener("click", (ev) => {
    const b = ev.target.closest(".tr-t");
    if (!b || audio.hidden) return;
    audio.currentTime = +b.dataset.s;
    audio.play().catch(() => {});
  });
  audio.addEventListener("timeupdate", () => {
    if (!turns.length) return;
    const i = indexAt(audio.currentTime);
    if (i === curIdx) return;
    const ol = $("#e-turns");
    if (ol.children[curIdx]) ol.children[curIdx].classList.remove("tr-now");
    curIdx = i;
    if (ol.children[i]) ol.children[i].classList.add("tr-now");
  });
  let findTimer = 0;
  $("#e-find").addEventListener("input", () => {
    clearTimeout(findTimer);
    findTimer = setTimeout(() => {
      const needle = $("#e-find").value.trim().toLowerCase();
      const ol = $("#e-turns");
      let n = 0, first = null;
      [...ol.children].forEach((li, i) => {
        const hit = needle && turns[i] && turns[i].text.toLowerCase().includes(needle);
        li.classList.toggle("tr-match", !!hit);
        if (hit) { n++; if (!first) first = li; }
      });
      $("#e-found").textContent = needle ? nf.format(n) + " turns" : "";
      if (first) first.scrollIntoView({ block: "center" });
    }, 200);
  });

  // episode list
  const showList = () => {
    view("v-list");
    document.title = "Destiny Transcripts";
    const tb = $("#l-tbl tbody");
    if (tb.children.length) return;
    const frag = document.createDocumentFragment();
    EPS.slice().reverse().forEach((e) => {
      const tr = document.createElement("tr");
      tr.dataset.t = e.title.toLowerCase();
      tr.innerHTML = "<td>" + esc(e.date) + '</td><td><a href="?ep=' + encodeURIComponent(e.ep) + '">' + esc(e.title) + "</a>" +
        (e.rerun ? ' <span class="note">rerun</span>' : "") + '</td><td class="num">' + esc(dur(e.dur)) + "</td><td>" +
        esc(e.speakers.slice(0, 4).map((x) => x[0]).join(", ")) + "</td>";
      frag.appendChild(tr);
    });
    tb.appendChild(frag);
    $("#l-count").textContent = nf.format(EPS.length) + " episodes";
  };
  $("#l-find").addEventListener("input", () => {
    const f = $("#l-find").value.trim().toLowerCase();
    let n = 0;
    [...$("#l-tbl tbody").children].forEach((tr) => { const ok = !f || tr.dataset.t.includes(f); tr.hidden = !ok; if (ok) n++; });
    $("#l-count").textContent = nf.format(n) + " episodes";
  });

  // ---------- navigation
  $("#f").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const q = $("#q").value.trim(), sp = $("#sp").value;
    const p = new URLSearchParams();
    if (q) p.set("q", q);
    if (sp) p.set("sp", sp);
    history.pushState(null, "", "transcripts.html" + (p.toString() ? "?" + p : ""));
    route();
  });
  document.addEventListener("click", (ev) => {
    const a = ev.target.closest("a[href^='?'], a#back");
    if (!a || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.button) return;
    ev.preventDefault();
    history.pushState(null, "", a.getAttribute("href"));
    route();
    if (!new URLSearchParams(location.search).get("t")) window.scrollTo(0, 0);
  });
  window.addEventListener("popstate", route);

  ready.then(route).catch(() => {
    $("#totals").textContent = "The transcripts are not published yet. Check back soon.";
    $("#f button").disabled = true;
  });
})();
