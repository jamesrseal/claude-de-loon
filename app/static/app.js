/* Deepcut player UI — vanilla JS, no build step. All URLs are relative so it works under a sub-path. */
(() => {
  "use strict";
  const $ = (s) => document.querySelector(s);
  // Two audio elements: `audio` is the one playing; `standby` quietly loads the next song.
  let audio = $("#audio"), standby = $("#audio2");
  const onAudio = (type, fn) => [$("#audio"), $("#audio2")].forEach((el) => el.addEventListener(type, (e) => { if (e.target === audio) fn(e); }));

  // Hints say what each control is, then what turning it up does.
  const FEATURES = {
    staleness: ["Unheard lately", "Songs you haven't heard in ages rise · higher = they rise faster", 0, 3],
    rarity: ["Few plays", "Never or rarely played songs rise · higher = they rise faster", 0, 3],
    depth: ["Deep cut", "Songs far down an artist's popularity list rise · higher = deeper cuts, below 0 = more hits", -2, 3],
    liked: ["Liked", "Songs you've liked or thumbed up rise · higher = more favourites, 0 = likes don't count", 0, 3],
    artist_fatigue: ["Artist fatigue", "Artists you've played a lot lately sink · higher = they sink further, for more variety", 0, 3],
    skips: ["Skip penalty", "Songs you tend to skip sink · higher = they sink faster", 0, 3],
    closeness: ["Near the seed", "In a session, the songs closest to the seed rise · higher = stays tighter around the seed", 0, 3],
    fresh: ["New release", "Songs from albums and singles that just came out rise · higher = new music comes up more, 0 = no special treatment", 0, 3],
  };
  const POOLS = {
    library: ["Your library", "Songs you saved, liked or uploaded · higher = a bigger share of the queue, 0 = none", "var(--lib)"],
    known_artists: ["Your artists, unsaved", "Catalogue songs by artists you already have · higher = a bigger share, 0 = none", "var(--known)"],
    new_artists: ["New artists", "Related artists and radio finds you've never saved · higher = a bigger share, 0 = none", "var(--new)"],
  };
  const FEEL = {
    temperature: ["Adventure", "How loosely picks follow the scores · higher = more surprising, 0 = always the top-scored song", 0, 1, 0.05],
    artist_spacing: ["Artist spacing", "Songs before the same artist can repeat · higher = more artists in between", 0, 10, 1],
    cooldown_hours: ["Repeat cooldown (hours)", "How long before a played song can come back · higher = fewer repeats", 0, 336, 6],
    staleness_days: ["'Stale' after (days)", "How long until a song counts as fully forgotten · higher = 'Unheard lately' builds up more slowly", 5, 365, 5],
    fatigue_days: ["Fatigue window (days)", "How far back artist fatigue looks · higher = older plays still count against an artist", 1, 60, 1],
  };
  const SYNC_SETTINGS = {
    expand_artists: ["Library artists to explore", "Higher = more of your artists' full catalogues, but a slower sync"],
    catalog_depth: ["Songs per artist catalogue", "Higher = digs deeper into each catalogue, finding more deep cuts"],
    related_per_artist: ["Related artists per artist", "Higher = more new artists discovered"],
    radio_seeds: ["Radio seeds per sync", "Higher = more radio finds each sync"],
    release_days: ["New release window (days)", "How long an album or single counts as new · higher = older releases still count"],
  };

  // ---------------------------------------------------------------- state
  const S = {
    profiles: [], profile: null, active: null,
    queue: [], history: [], current: null, seed: null, blend: null, // blend: {id, name} of the friend you're blending with
    started: 0, dirty: false, loadingQueue: false,
    settings: { normalize_volume: true, crossfade: 0 }, streamKey: "", sleep: null, errStreak: 0, resumeAt: 0,
  };
  // Saved on this device, per account (several people may share a browser). The first account
  // keeps the plain "dc:" prefix it had before there were accounts.
  let ns = "dc:";
  const store = {
    get(k, d) { try { const v = localStorage.getItem(ns + k); return v ? JSON.parse(v) : d; } catch { return d; } },
    set(k, v) { try { localStorage.setItem(ns + k, JSON.stringify(v)); } catch {} },
  };
  const device = store.get("device", null) || (() => { const d = Math.random().toString(36).slice(2); store.set("device", d); return d; })();
  let pushT;
  function persist() {
    const sess = {
      queue: S.queue, history: S.history.slice(-50), current: S.current, seed: S.seed, blend: S.blend,
      position: loadedNow() ? pos() : S.resumeAt || 0,
      updated: Date.now() / 1000, device,
    };
    store.set("session", sess);
    clearTimeout(pushT); // also keep a copy on the server, so another device can carry on from here
    pushT = setTimeout(() => api("session", sess, "PUT").catch(() => {}), 1500);
  }

  // ---------------------------------------------------------------- helpers
  async function api(path, body, method) {
    const r = await fetch("api/" + path, {
      method: method || (body ? "POST" : "GET"),
      headers: body ? { "content-type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    if (r.status === 401) { location.reload(); throw new Error("locked"); }
    if (!r.ok) { let m = r.statusText; try { m = (await r.json()).detail || m; } catch {} throw new Error(m); }
    return r.json();
  }
  let toastT;
  function toast(msg) {
    const t = $("#toast"); t.textContent = msg; t.classList.add("show");
    clearTimeout(toastT); toastT = setTimeout(() => t.classList.remove("show"), 2600);
  }
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmt = (s) => { s = Math.max(0, Math.floor(s || 0)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
  const len = (t) => (t.duration > 0 ? fmt(t.duration) : ""); // a song's length, e.g. "3:45" ("" when unknown)
  const sub = (t) => `<div class="t2"><span class="a">${esc(t.artist || "")}</span>${len(t) ? `<span class="len">${len(t)}</span>` : ""}</div>`;
  function total(secs) { // an album's running time: "34 min" or "1 hr 12 min"
    const m = Math.round(secs / 60);
    return m < 60 ? `${Math.max(1, m)} min` : `${Math.floor(m / 60)} hr${m % 60 ? ` ${m % 60} min` : ""}`;
  }
  const big = (u) => (u ? u.replace(/=w\d+-h\d+/, "=w600-h600").replace(/\/(default|mqdefault|hqdefault|sddefault)\.jpg/, "/hqdefault.jpg") : "");
  function hue(s) { let h = 0; for (const c of String(s)) h = (h * 31 + c.charCodeAt(0)) % 360; return h; }
  function artStyle(t, el) {
    if (t && t.thumb) { el.style.backgroundImage = `url("${big(t.thumb)}")`; el.textContent = ""; }
    else {
      const h = hue(t ? t.artist || t.title : "x");
      el.style.backgroundImage = `radial-gradient(circle at 30% 25%, hsl(${h} 55% 62%), hsl(${(h + 40) % 360} 45% 28%))`;
      el.textContent = t ? (t.artist || t.title || "?").replace(/^the /i, "")[0].toUpperCase() : "";
    }
  }
  const thumbHtml = (t) => {
    const h = hue(t.artist || t.title);
    const st = t.thumb ? `background-image:url('${esc(t.thumb)}')` : `background-image:radial-gradient(circle at 30% 25%, hsl(${h} 55% 62%), hsl(${(h + 40) % 360} 45% 28%))`;
    return `<div class="th" style="${st}">${t.thumb ? "" : esc((t.artist || "?").replace(/^the /i, "")[0])}</div>`;
  };

  // ---------------------------------------------------------------- navigation
  // Stats and artist pages sit outside the tabs; "‹ Back" returns to wherever you came from.
  const backTo = [];
  const here = () => { const v = document.querySelector(".view.active"); const n = v ? v.id.slice(5) : "now"; return n === "artist" ? "artist:" + S.artistId : n; };
  function go(name, { push = false } = {}) {
    if (push) { const h = here(); if (h !== name) backTo.push(h); }
    document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + name));
    document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("on", b.dataset.go === name));
    if (name === "settings") refreshSettings();
    if (name === "tune") renderTune();
    if (name === "new") loadReleases(true);
    if (name === "now") refreshBelow();
    window.scrollTo(0, 0);
  }
  document.querySelectorAll("[data-go]").forEach((b) => b.addEventListener("click", () => { backTo.length = 0; go(b.dataset.go); }));
  document.querySelectorAll("[data-back]").forEach((b) => b.addEventListener("click", () => {
    const v = backTo.pop() || "now";
    if (v.startsWith("artist:")) openArtist(v.slice(7), { push: false }); else go(v);
  }));
  // Anything with data-aopen="<artist id>" opens that artist's page.
  document.addEventListener("click", (e) => {
    const a = e.target.closest("[data-aopen]"); if (!a) return;
    e.preventDefault(); if (sheet.open) sheet.close();
    openArtist(a.dataset.aopen);
  });

  // ---------------------------------------------------------------- queue
  function recentArtists() {
    const n = (S.profile && S.profile.artist_spacing) || 4;
    return [...S.history.map((t) => t.artist_id), S.current && S.current.artist_id, ...S.queue.map((t) => t.artist_id)].filter(Boolean).slice(-n);
  }
  async function fill(min = 6, replace = false) {
    if (S.loadingQueue || (!replace && S.queue.length >= min)) return;
    S.loadingQueue = true;
    try {
      if (replace) S.queue = S.queue.filter((t) => t.manual); // songs you added stay put
      const exclude = [...S.queue, ...S.history.slice(-100), S.current].filter(Boolean).map((t) => t.video_id);
      const r = await api("queue", { profile: S.profile, n: 15, exclude, recent_artists: recentArtists(),
        seed: S.blend ? null : S.seed, blend: S.blend ? S.blend.id : null });
      // remember which tuning picked each song, for the Stats page
      const tuning = S.blend ? `Blend with ${S.blend.name}` : S.seed ? "Session around a song or artist" : S.profile.name + (S.dirty ? " (tweaked)" : "");
      r.queue.forEach((t) => { t.tuning = tuning; });
      S.queue.push(...r.queue);
      if (!r.queue.length && !S.queue.length) toast(S.seed ? "Nothing left near this seed — try ending the session" : "Nothing to play yet — run a sync in Settings");
      renderQueue(); persist();
    } catch (e) {
      if (S.blend && /blend/i.test(e.message)) { // they switched Blend off: carry on without it
        toast(e.message + " The blend has ended."); S.blend = null; renderQueue();
        setTimeout(() => fill(min, true), 0); return;
      }
      toast("Queue: " + e.message);
    }
    finally { S.loadingQueue = false; }
  }

  function renderQueue() {
    $("#queue").innerHTML = S.queue.map((t, i) => `
      <li data-i="${i}">${thumbHtml(t)}
        <div class="tt"><div class="t1">${esc(t.title)}</div>${sub(t)}
        <div class="t3"><span class="dot ${t.pool}"></span>${esc(t.why)}</div></div>
        <button class="x" data-rm="${i}" aria-label="Remove">✕</button></li>`).join("") || `<p class="desc">Queue is empty.</p>`;
    $("#history").innerHTML = S.history.slice(-15).reverse().map((t) => `
      <li>${thumbHtml(t)}<div class="tt"><div class="t1">${esc(t.title)}</div>${sub(t)}</div><span></span></li>`).join("");
    const sb = $("#seedBanner");
    sb.classList.toggle("hidden", !S.seed || !!S.blend);
    if (S.seed) sb.querySelector("span").textContent = "Session around " + (S.seed.label || "seed");
    const bb = $("#blendBanner");
    bb.classList.toggle("hidden", !S.blend);
    if (S.blend) bb.querySelector("span").textContent = `Blend with ${S.blend.name}: your picks and songs from their library, in turn`;
    renderUpNext();
    tapeSync(); // the song lined up next on the tape may have changed
  }
  $("#queue").addEventListener("click", (e) => {
    const rm = e.target.closest("[data-rm]");
    if (rm) { S.queue.splice(+rm.dataset.rm, 1); renderQueue(); persist(); fill(); return; }
    const li = e.target.closest("li[data-i]");
    if (li) { const [t] = S.queue.splice(+li.dataset.i, 1); finish(true); play(t); }
  });
  $("#btnReroll").onclick = () => fill(15, true);

  // ---------------------------------------------------------------- below the player
  // Tabs under the player: Up next, Lyrics and Artist (on a phone, scroll down to them). The tab
  // you used last stays open. Lyrics and Artist only load while they're open and in view, so a
  // phone that never scrolls down doesn't fetch them.
  let belowInView = false;
  if ("IntersectionObserver" in window) {
    new IntersectionObserver((es) => { belowInView = es[es.length - 1].isIntersecting; if (belowInView) refreshBelow(); }).observe($("#below"));
  } else belowInView = true;
  const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
  const PANES = ["up", "lyrics", "artist"];
  const curPane = () => S.pane || (S.pane = PANES.includes(store.get("pane")) ? store.get("pane") : "up");
  function showPane(name, focus = false) {
    S.pane = name; store.set("pane", name);
    refreshBelow();
    if (focus) $("#ptab-" + name).focus();
  }
  function refreshBelow() {
    const p = curPane();
    for (const n of PANES) {
      const b = $("#ptab-" + n);
      b.setAttribute("aria-selected", String(n === p)); b.tabIndex = n === p ? 0 : -1;
      $("#pane-" + n).hidden = n !== p;
    }
    if (!belowInView || !$("#view-now").classList.contains("active")) return;
    if (p === "lyrics") loadLyrics(); else if (p === "artist") loadArtistMini();
  }
  $(".ptabs").addEventListener("click", (e) => { const b = e.target.closest("[data-pane]"); if (b) showPane(b.dataset.pane); });
  $(".ptabs").addEventListener("keydown", (e) => { // arrow keys move between the tabs
    const i = PANES.indexOf(curPane());
    const j = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: PANES.length - 1 }[e.key];
    if (j === undefined) return;
    e.preventDefault(); showPane(PANES[(j + PANES.length) % PANES.length], true);
  });

  // Up next: the next few songs. Click one to play it, drag to reorder (or arrow keys on ⠿), ✕ to remove.
  function renderUpNext() {
    $("#upNext").innerHTML = S.queue.slice(0, 8).map((t, i) => `
      <li data-i="${i}">
        <button class="grip" data-grip="${i}" aria-label="Move ${esc(t.title)}: up and down arrow keys" title="Drag to reorder">⠿</button>
        <span class="dot ${esc(t.pool || "")}" title="${esc((POOLS[t.pool] || [t.manual ? "Added by you" : ""])[0])}"></span>
        <button class="u-play" data-uplay="${i}" title="Play now"><div class="t1">${esc(t.title)}</div><div class="t2">${esc(t.artist || "")}</div></button>
        <div class="u-why">${esc(t.why || "")}</div>
        <div class="u-len">${len(t)}</div>
        <button class="x" data-urm="${i}" aria-label="Remove ${esc(t.title)} from the queue" title="Remove">✕</button>
      </li>`).join("") || `<li class="empty"><p class="desc">Nothing queued yet. Press play to start.</p></li>`;
  }
  function moveQueued(from, to) {
    if (to < 0 || to >= S.queue.length || to === from) return;
    const [t] = S.queue.splice(from, 1);
    S.queue.splice(to, 0, t);
    renderQueue(); persist();
    if (from === 0 || to === 0) prefetchNext();
  }
  const upList = $("#upNext");
  upList.addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    if (b.dataset.urm !== undefined) { S.queue.splice(+b.dataset.urm, 1); renderQueue(); persist(); fill(); }
    else if (b.dataset.uplay !== undefined) { const [t] = S.queue.splice(+b.dataset.uplay, 1); finish(true); play(t); }
  });
  upList.addEventListener("keydown", (e) => {
    const g = e.target.closest("[data-grip]"); if (!g || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
    e.preventDefault();
    const i = +g.dataset.grip, to = i + (e.key === "ArrowUp" ? -1 : 1);
    moveQueued(i, to);
    const again = upList.querySelector(`[data-grip="${to}"]`); if (again) again.focus();
  });
  // Dragging ⠿ with a mouse, finger or pen (pointer events, so it works on phones too).
  let drag = null; // { from, to, id }
  const clearDrop = () => upList.querySelectorAll(".drop-before,.drop-after,.dragging").forEach((x) => x.classList.remove("drop-before", "drop-after", "dragging"));
  upList.addEventListener("pointerdown", (e) => {
    const g = e.target.closest("[data-grip]"); if (!g || e.button > 0) return;
    e.preventDefault();
    drag = { from: +g.dataset.grip, to: null, id: e.pointerId };
    try { g.setPointerCapture(e.pointerId); } catch {} // keeps the moves coming while the finger leaves ⠿
    g.closest("li").classList.add("dragging");
  });
  upList.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const rows = [...upList.querySelectorAll("li[data-i]")];
    let to = rows.length; // below the last row
    for (const li of rows) { const r = li.getBoundingClientRect(); if (e.clientY < r.top + r.height / 2) { to = +li.dataset.i; break; } }
    drag.to = to;
    rows.forEach((li) => li.classList.remove("drop-before", "drop-after"));
    if (to < rows.length) rows[to].classList.add("drop-before"); else if (rows.length) rows[rows.length - 1].classList.add("drop-after");
  });
  upList.addEventListener("pointerup", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const { from, to } = drag; drag = null; clearDrop();
    if (to !== null) moveQueued(from, to > from ? to - 1 : to);
  });
  upList.addEventListener("pointercancel", (e) => { if (drag && e.pointerId === drag.id) { drag = null; clearDrop(); } });

  // Lyrics: YouTube Music's, timed to the song when it has them that way.
  const lyricsCache = new Map();
  let lyr = null; // the song the Lyrics tab is showing: { vid, data, idx, hold }
  async function loadLyrics() {
    const t = S.current, body = $("#lyricsBody");
    if (!t) { lyr = null; body.innerHTML = `<p class="desc">Nothing playing.</p>`; return; }
    if (lyr && lyr.vid === t.video_id) return syncLyrics(true);
    const mine = lyr = { vid: t.video_id, data: null, idx: -2, hold: 0 };
    let d = lyricsCache.get(t.video_id);
    if (!d) {
      body.innerHTML = `<p class="desc">Getting the lyrics…</p>`;
      try { d = await api("lyrics/" + encodeURIComponent(t.video_id)); lyricsCache.set(t.video_id, d); }
      catch (e) { if (lyr === mine) { body.innerHTML = `<p class="desc">${esc(e.message)}</p>`; lyr = null; } return; }
      if (lyr !== mine) return; // the song changed meanwhile
    }
    mine.data = d;
    const src = d.source ? `<p class="source">${esc(d.source)}</p>` : ""; // the lyrics provider's credit
    if (d.kind === "timed") {
      body.innerHTML = `<div class="lines" id="lyrLines">${d.lines.map((l) => `<p><button data-lt="${+l.t || 0}">${esc(l.text) || "♪"}</button></p>`).join("")}</div>${src}`;
      syncLyrics(true);
    } else if (d.kind === "plain") {
      body.innerHTML = `<p class="plain">${esc(d.text)}</p>${src}`;
    } else {
      body.innerHTML = `<p class="desc">${esc(d.reason || "YouTube Music doesn't have lyrics for this song.")}</p>`;
    }
  }
  function syncLyrics(jump = false) {
    if (!lyr || !lyr.data || lyr.data.kind !== "timed" || !S.current || lyr.vid !== S.current.video_id) return;
    const box = $("#lyrLines"); if (!box || $("#pane-lyrics").hidden) return;
    const ms = pos() * 1000 + 250, lines = lyr.data.lines;
    let i = -1;
    while (i + 1 < lines.length && lines[i + 1].t <= ms) i++;
    if (i === lyr.idx && !jump) return;
    lyr.idx = i;
    [...box.children].forEach((p, k) => { p.className = k < i ? "past" : k === i ? "now" : ""; });
    if (!jump && lyr.hold > Date.now()) return; // they scrolled the lyrics themselves: leave them for a moment
    const cur = box.children[Math.max(0, i)];
    if (cur) box.scrollTo({ top: Math.max(0, cur.offsetTop - box.clientHeight / 3), behavior: jump || reduced() ? "auto" : "smooth" });
  }
  $("#lyricsBody").addEventListener("click", (e) => {
    const b = e.target.closest("[data-lt]"); if (!b || !S.current) return;
    setPos(+b.dataset.lt / 1000);
    syncLyrics(true);
  });
  for (const ev of ["wheel", "touchmove"]) $("#lyricsBody").addEventListener(ev, () => { if (lyr) lyr.hold = Date.now() + 5000; }, { passive: true });

  // Artist: a short version of the artist page, for whoever is playing.
  const artistCache = new Map(); // artist id -> { at, a }
  let miniFor = null;
  async function loadArtistMini() {
    const t = S.current, box = $("#artistMini"), id = t && t.artist_id;
    if (!id) { miniFor = null; box.innerHTML = `<p class="desc">${t ? "YouTube Music doesn't say who this artist is." : "Nothing playing."}</p>`; return; }
    if (miniFor === id) return;
    miniFor = id;
    let c = artistCache.get(id);
    if (!c || Date.now() - c.at > 10 * 60e3) {
      box.innerHTML = `<p class="desc">Getting ${esc(t.artist || "the artist")}…</p>`;
      try { c = { at: Date.now(), a: await api("artist/" + encodeURIComponent(id)) }; artistCache.set(id, c); }
      catch (e) { if (miniFor === id) { box.innerHTML = `<p class="desc">${esc(e.message)}</p>`; miniFor = null; } return; }
      if (miniFor !== id) return;
    }
    renderArtistMini(c.a);
  }
  function renderArtistMini(a) {
    const skip = new Set([S.current && S.current.video_id, ...S.queue.map((q) => q.video_id)]);
    const unheard = a.tracks.filter((t) => !t.plays && !skip.has(t.video_id));
    const deep = unheard.filter((t) => t.artist_rank != null && t.artist_rank >= 5);
    const cuts = (deep.length >= 3 ? deep : unheard).slice(0, 5);
    S.miniCuts = cuts;
    const rel = a.releases[0];
    $("#artistMini").innerHTML = `<div class="mini">
      <div>
        <div class="artist-head">${thumbHtml({ thumb: a.thumb, artist: a.name, title: a.name })}
          <div><h2>${esc(a.name)}</h2><p class="desc">${a.in_library ? "In your library" : "Not in your library"} · ${a.tracks.length} ${a.tracks.length === 1 ? "song" : "songs"} here · ${a.played} played</p></div></div>
        <p class="label">${deep.length >= 3 ? "Deep cuts you haven't heard" : "Songs you haven't heard"}</p>
        ${cuts.length ? `<ol class="cuts">${cuts.map((t, i) => `<li><span class="rank">${t.artist_rank != null ? "#" + (t.artist_rank + 1) : "·"}</span><span class="t1">${esc(t.title)}</span><button class="ghost sm" data-mnext="${i}">Play next</button></li>`).join("")}</ol>`
          : `<p class="desc">You've heard every song of theirs that Deepcut knows about.</p>`}
      </div>
      <div class="side">
        ${rel ? `<a class="release" href="${ytmAlbum(rel)}" target="_blank" rel="noopener">${thumbHtml({ thumb: rel.thumb, artist: rel.title, title: rel.title })}<div><b>New release</b>${esc(rel.title)}<br><small>${esc(rel.kind || "Album")} · ${ago(rel.released)}</small></div></a>` : ""}
        ${a.related.length ? `<div><p class="label">Related artists</p><div class="chips wrap">${a.related.slice(0, 8).map((r) => `<button data-aopen="${esc(r.id)}">${esc(r.name)}${r.in_library ? " · yours" : ""}</button>`).join("")}</div></div>` : ""}
        <div class="btns"><button class="ghost" data-mseed>◎ Session around ${esc(a.name)}</button><button class="link go" data-aopen="${esc(a.id)}">Open artist page →</button></div>
      </div></div>`;
  }
  $("#artistMini").addEventListener("click", (e) => {
    const b = e.target.closest("[data-mnext],[data-mseed]"); if (!b) return;
    if (b.dataset.mseed !== undefined) return startSeed({ artist_id: miniFor });
    const t = S.miniCuts[+b.dataset.mnext];
    if (t) { enqueue(t, true); b.disabled = true; b.textContent = "Playing next"; }
  });

  // ---------------------------------------------------------------- playback
  // Gapless and crossfade: in a song's last ~25 s, `standby` loads the next one, so the change is
  // instant, and with a crossfade both play while their volumes swap. iPhones and iPads keep to one
  // element: they ignore page volume (so no fades) and are strict about starting players in the background.
  const volWorks = (() => { const a = document.createElement("audio"); a.volume = 0.5; return a.volume === 0.5; })();
  const streamUrl = (vid) => "api/stream/" + encodeURIComponent(vid) + (S.streamKey ? "?k=" + S.streamKey : "");
  const canReuse = (t) => volWorks && !S.casting && !tape.on && standby._vid === t.video_id && !!standby.getAttribute("src");
  // Tunnels and dead spots: while a song plays, the next two are downloaded in full, so they play
  // from this device even if the signal drops. Not while casting (a speaker can't reach this
  // device's copy) or when Chromecast devices are around (Chrome can't cast a downloaded copy).
  const blobs = new Map(); // video_id -> { url } once downloaded, {} while downloading, { failed } if it didn't work
  let bufT, bufBusy = false;
  const useBlobs = () => S.settings.buffer_ahead !== false && !S.casting && !tape.on && !(audio.remote && castSeen.size);
  function srcFor(t) { const b = blobs.get(t.video_id); return useBlobs() && b && b.url ? b.url : streamUrl(t.video_id); }
  function dropBuffers(keep = new Set()) {
    for (const [vid, b] of blobs) if (!keep.has(vid)) { if (b.url) URL.revokeObjectURL(b.url); blobs.delete(vid); }
  }
  async function bufferAhead() {
    if (!useBlobs() || bufBusy) return;
    const want = S.queue.slice(0, 2).map((t) => t.video_id);
    // keep what's playing, what's next, and the song before (it may still be fading out)
    dropBuffers(new Set([...want, S.current && S.current.video_id, S.history.length && S.history[S.history.length - 1].video_id]));
    const vid = want.find((v) => !blobs.has(v));
    if (!vid) return;
    bufBusy = true; blobs.set(vid, {});
    try {
      const r = await fetch(streamUrl(vid));
      if (!r.ok) throw new Error(r.statusText);
      const blob = await r.blob();
      if (blobs.has(vid)) blobs.set(vid, { url: URL.createObjectURL(blob) });
    } catch { blobs.set(vid, { failed: true }); } // it'll stream instead
    finally { bufBusy = false; }
    bufferAhead(); // then the one after
  }
  function retire(el) { el.pause(); el._fade = 1; el._vid = null; el.removeAttribute("src"); el.load(); }

  // ---------------------------------------------------------------- the tape (iPhone lock screen)
  // A locked iPhone won't let a web app start a song: when one ends, iOS closes the app's audio and
  // won't reopen it until the app is on screen. So there, songs go onto one long "tape" (Apple's
  // ManagedMediaSource): while a song plays, the next one is added on the end, and the player never
  // stops between them. YouTube's audio is already in the pieces this needs (fragmented MP4).
  // Tape time runs on across songs; each entry is one song on it: where it starts and, once all its
  // audio is in, where it ends. A skip puts the new song further along and jumps there. iOS only
  // opens a ManagedMediaSource with AirPlay off, so AirPlay (and Settings) switch back to the usual way.
  const TapeMS = window.ManagedMediaSource || window.MediaSource;
  const tapeForced = (() => { try { return localStorage.getItem("deepcut-tape") === "force"; } catch { return false; } })(); // for testing on a computer
  const tapeCan = !!TapeMS && (tapeForced || (!volWorks && !!window.ManagedMediaSource));
  const AHEAD = 30, BEHIND = 20; // seconds of audio kept on the tape ahead of and behind where it's playing
  const tape = { on: false, dead: false, ms: null, sb: null, url: null, cur: null, lastInit: null, lastOff: null, seekTo: null,
    busy: false, again: false, ending: false, retryT: 0, airplay: false, backPending: false, loaders: new Map() };
  // On by default. (Kept under a new name: an earlier version switched it off for AirPlay and left it off.)
  const tapeWanted = () => tapeCan && !tape.dead && !tape.airplay && !S.casting && store.get("lockstream", true);
  const fmtErr = (m) => Object.assign(new Error(m), { format: true });
  // MP4 boxes: [size][type][body]. kids() lists the complete ones in b[s, e).
  const u32 = (b, o) => ((b[o] << 24) | (b[o + 1] << 16) | (b[o + 2] << 8) | b[o + 3]) >>> 0;
  const box4 = (b, o) => String.fromCharCode(b[o], b[o + 1], b[o + 2], b[o + 3]);
  function* kids(b, s, e) {
    while (s + 8 <= e) {
      let size = u32(b, s), hdr = 8;
      if (size === 1) { if (s + 16 > e) return; size = u32(b, s + 8) * 2 ** 32 + u32(b, s + 12); hdr = 16; }
      if (size < hdr || s + size > e) return; // not all here yet
      yield { type: box4(b, s + 4), s, b: s + hdr, e: s + size };
      s += size;
    }
  }
  function findBox(b, box, path) {
    for (const k of kids(b, box.b, box.e)) if (k.type === path[0]) return path.length === 1 ? k : findBox(b, k, path.slice(1));
    return null;
  }
  // A fragment's start (tfdt) and length (its samples' durations), in seconds.
  function fragTimes(b, moof, L) {
    let t = 0, n = 0;
    const traf = findBox(b, moof, ["traf"]);
    if (!traf) throw fmtErr("fragment without a track");
    let def = L.trex;
    for (const x of kids(b, traf.b, traf.e)) {
      const fl = (b[x.b + 1] << 16) | (b[x.b + 2] << 8) | b[x.b + 3];
      if (x.type === "tfhd") {
        const o = x.b + 8 + (fl & 1 ? 8 : 0) + (fl & 2 ? 4 : 0);
        if (fl & 8) def = u32(b, o);
      } else if (x.type === "tfdt") t = b[x.b] === 1 ? u32(b, x.b + 4) * 2 ** 32 + u32(b, x.b + 8) : u32(b, x.b + 4);
      else if (x.type === "trun") {
        const count = u32(b, x.b + 4);
        if (fl & 0x100) {
          const step = 4 * [0x100, 0x200, 0x400, 0x800].filter((f) => fl & f).length;
          for (let i = 0, o = x.b + 8 + (fl & 1 ? 4 : 0) + (fl & 4 ? 4 : 0); i < count; i++, o += step) n += u32(b, o);
        } else n += count * def;
      }
    }
    return { t: t / L.scale, d: n / L.scale };
  }
  function mp4Parse(L) { // cut what has arrived into the init segment and fragments
    const b = L.buf;
    for (const k of kids(b, L.p, L.len)) {
      L.p = k.e;
      if (k.type === "moov") {
        const trak = findBox(b, k, ["trak"]), mdhd = trak && findBox(b, trak, ["mdia", "mdhd"]);
        const stsd = trak && findBox(b, trak, ["mdia", "minf", "stbl", "stsd"]);
        if (!mdhd || !stsd || !findBox(b, k, ["mvex"])) throw fmtErr("not fragmented MP4");
        if (box4(b, stsd.b + 12) !== "mp4a") throw fmtErr("not AAC audio");
        L.scale = u32(b, mdhd.b + (b[mdhd.b] === 1 ? 20 : 12));
        const trex = findBox(b, k, ["mvex", "trex"]);
        L.trex = trex ? u32(b, trex.b + 12) : 0;
        L.init = b.slice(0, k.e); // ftyp + moov
      } else if (k.type === "moof") L.moof = k;
      else if (k.type === "mdat" && L.moof) {
        if (!L.init) throw fmtErr("audio before its header");
        const m = L.moof; L.moof = null;
        const f = fragTimes(b, m, L);
        L.frags.push({ t: f.t, d: f.d, s: m.s, e: k.e });
      }
    }
  }
  // One song's audio, downloaded in full (so it plays on through tunnels) and cut up as it arrives.
  function tapeLoader(vid, retry = true) {
    let L = tape.loaders.get(vid);
    if (L && (!L.failed || !retry)) return L;
    L = { vid, buf: new Uint8Array(1 << 20), len: 0, p: 0, init: null, scale: 0, trex: 0, moof: null, frags: [], done: false, failed: null };
    tape.loaders.set(vid, L);
    (async () => {
      try {
        const r = await fetch(streamUrl(vid));
        if (!r.ok) throw new Error(r.status === 502 ? "YouTube didn't send the audio" : r.statusText || "HTTP " + r.status);
        if (!/mp4/.test(r.headers.get("content-type") || "")) throw fmtErr("not MP4 audio");
        const rd = r.body.getReader();
        for (;;) {
          const { done, value } = await rd.read();
          if (tape.loaders.get(vid) !== L) { rd.cancel().catch(() => {}); return; } // not needed any more
          if (done) break;
          if (L.len + value.length > L.buf.length) {
            const nb = new Uint8Array(Math.max(L.buf.length * 2, L.len + value.length));
            nb.set(L.buf.subarray(0, L.len)); L.buf = nb;
          }
          L.buf.set(value, L.len); L.len += value.length;
          const had = L.frags.length;
          mp4Parse(L);
          if (L.frags.length > had) tapePump();
        }
        if (!L.frags.length) throw fmtErr("no audio fragments");
        L.done = true;
      } catch (e) { L.failed = e.format ? "format" : "net"; L.err = e; console.warn("tape: " + vid + ": " + e.message); }
      tapePump();
    })();
    return L;
  }
  const tapeEntry = (t, start, repeat = false) => ({ t, L: tapeLoader(t.video_id), start, end: Infinity, repeat, next: null });
  const tapeOff = (e) => e.start - e.L.frags[0].t; // the timestampOffset that puts its first fragment at e.start
  function tapeBuffered(x) {
    const B = tape.sb ? tape.sb.buffered : null;
    for (let i = 0; B && i < B.length; i++) if (x >= B.start(i) && x < B.end(i)) return true;
    return false;
  }
  function tapeFurthest() { // past everything on the tape, or about to be
    const B = tape.sb ? tape.sb.buffered : null;
    let x = B && B.length ? B.end(B.length - 1) : 0;
    for (let e = tape.cur; e; e = e.next) x = Math.max(x, e.end !== Infinity ? e.end : e.start + (e.t.duration || 900) + 30);
    return Math.max(x, audio.currentTime || 0);
  }
  function sbOp(fn) { // one SourceBuffer change at a time, resolved when it's done
    return new Promise((res, rej) => {
      const sb = tape.sb;
      if (!sb) return rej(new Error("tape closed"));
      const go = () => {
        if (tape.sb !== sb) return rej(new Error("tape closed"));
        const off = () => { sb.removeEventListener("updateend", ok); sb.removeEventListener("error", bad); };
        const ok = () => { off(); res(); };
        const bad = () => { off(); rej(new Error("the browser couldn't read this song's audio")); };
        sb.addEventListener("updateend", ok); sb.addEventListener("error", bad);
        try { fn(sb); } catch (e) { off(); return rej(e); }
        if (!sb.updating) ok(); // nothing to wait for (e.g. only the offset changed)
      };
      sb.updating ? sb.addEventListener("updateend", go, { once: true }) : go();
    });
  }
  function tapeAttach() {
    if (tape.on) return;
    endFade(); retire(standby);
    const ms = new TapeMS();
    Object.assign(tape, { on: true, ms, sb: null, cur: null, lastInit: null, lastOff: null, seekTo: null, ending: false });
    audio.disableRemotePlayback = true; // iOS opens a ManagedMediaSource only with AirPlay off
    tape.url = URL.createObjectURL(ms);
    audio.src = tape.url; audio._vid = null;
    ms.addEventListener("sourceopen", () => {
      if (tape.ms !== ms) return;
      try {
        tape.sb = ms.addSourceBuffer('audio/mp4; codecs="mp4a.40.2"');
        tape.sb.mode = "segments";
        ms.duration = 1e5; // room to jump ahead into; the tape never reaches its end, so it never "ends"
      } catch (e) { return tapeFail(e); }
      tape.sb.addEventListener("bufferedchange", () => tapePump()); // iOS dropped some to save memory
      tapePump();
    }, { once: true });
    ms.addEventListener("startstreaming", () => tapePump());
  }
  function tapeDetach() {
    if (!tape.on) return;
    if (tape.url) URL.revokeObjectURL(tape.url);
    Object.assign(tape, { on: false, ms: null, sb: null, url: null, cur: null, lastInit: null, lastOff: null, seekTo: null });
    tape.loaders.clear();
    audio.pause(); audio.removeAttribute("src"); audio.load();
    audio.disableRemotePlayback = false;
  }
  // Back to the usual way, carrying on from the same spot: for a song the tape can't take, or AirPlay.
  function tapeLeave(why) {
    const t = S.current, at = pos(), was = !audio.paused || document.body.classList.contains("loading");
    if (why) { console.warn("tape off: " + why); tape.dead = true; }
    tapeDetach();
    if (t) play(t, { at, autoplay: was });
  }
  function tapeFail(e) { tapeLeave(e && e.message || String(e)); }
  function tapeSeekTo(T) {
    tape.seekTo = T;
    if (audio.readyState >= 1) { audio.currentTime = T; tape.seekTo = null; }
    tapePump();
  }
  // Put a song on the tape and jump to it: right where it already is if it's the one lined up next.
  function tapePlay(t, at) {
    tapeAttach();
    const c = tape.cur;
    const e = c && c.next && !c.next.repeat && c.next.t.video_id === t.video_id ? c.next : tapeEntry(t, Math.ceil(tapeFurthest()) + 1);
    e.t = t; e.next = null;
    tape.cur = e; tape.ending = false;
    tapeSeekTo(e.start + Math.max(0, at || 0));
  }
  function tapeUpNext() { // what should follow the current song
    if (S.sleep && S.sleep.endOfSong) return null;
    if (repeating()) return { t: S.current, repeat: true };
    return S.queue[0] ? { t: S.queue[0], repeat: false } : null;
  }
  // The queue (or repeat, or the sleep timer) changed: if the wrong song is lined up next, take it off.
  function tapeSync() {
    const c = tape.cur;
    if (!tape.on || !c) return;
    const n = tapeUpNext();
    if (c.next && (!n || c.next.t.video_id !== n.t.video_id || c.next.repeat !== n.repeat)) {
      const from = c.next.start;
      c.next = null;
      if (audio.currentTime < from) sbOp((sb) => sb.remove(from, tape.ms.duration)).catch(() => {});
    }
    tapePrefetch();
    tapePump();
  }
  function tapePrefetch() {
    const keep = new Set([S.current, S.queue[0], S.queue[1], S.history[S.history.length - 1]].filter(Boolean).map((t) => t.video_id));
    for (let e = tape.cur; e; e = e.next) keep.add(e.t.video_id);
    for (const vid of [...tape.loaders.keys()]) if (!keep.has(vid)) tape.loaders.delete(vid);
    // once this song is all here, fetch the next (and, for tunnels, the one after)
    if (tape.cur && tape.cur.L.done) S.queue.slice(0, S.settings.buffer_ahead === false ? 1 : 2).forEach((t) => tapeLoader(t.video_id, false));
  }
  async function tapePump() {
    if (!tape.on || !tape.sb) return;
    if (tape.busy) { tape.again = true; return; }
    tape.busy = true;
    try {
      do { tape.again = false; await tapeStep(); } while (tape.again && tape.on);
    } catch (e) {
      if (!tape.on) return;
      if (e.name === "QuotaExceededError") { // full: let go of more of what's played, and try again soon
        const now = audio.currentTime;
        if (now > 3) sbOp((sb) => sb.remove(0, now - 3)).catch(() => {});
        clearTimeout(tape.retryT); tape.retryT = setTimeout(tapePump, 2000);
      } else tapeFail(e);
    } finally { tape.busy = false; }
  }
  async function tapeStep() {
    const c = tape.cur;
    if (!c) return;
    if (c.L.failed) return tapeLoadFailed(c);
    if (c.next && c.next.L.failed) return tapeLoadFailed(c.next);
    const now = tape.seekTo ?? audio.currentTime;
    const B = tape.sb.buffered;
    if (B.length && B.start(0) < now - BEHIND - 10) await sbOp((sb) => sb.remove(0, now - BEHIND)); // let go of what's played
    // iOS says when it has enough for now (and when it wants more); still keep a few seconds ahead
    if (tape.ms.streaming === false && tapeBuffered(now) && tapeBuffered(now + 10)) return;
    const horizon = now + AHEAD;
    for (let e = c; e; e = e.next) {
      if (e.start > horizon) return;
      const L = e.L;
      if (!L.frags.length) return; // its first audio hasn't arrived yet
      const o = tapeOff(e);
      for (const f of L.frags) {
        const a = o + f.t, z = a + f.d;
        if (z <= now || tapeBuffered(a + f.d / 2)) continue;
        if (a > horizon) return;
        if (z > tape.ms.duration - 600) await sbOp(() => { tape.ms.duration = z + 1e5; });
        if (tape.lastInit !== L || tape.lastOff !== o) {
          await sbOp((sb) => { sb.timestampOffset = o; if (tape.lastInit !== L) sb.appendBuffer(L.init); });
          tape.lastInit = L; tape.lastOff = o;
        }
        await sbOp((sb) => sb.appendBuffer(L.buf.subarray(f.s, f.e)));
        if (tape.seekTo != null && audio.readyState >= 1) { audio.currentTime = tape.seekTo; tape.seekTo = null; }
        if (tape.again || !tape.on) return; // something changed: start over
      }
      if (!L.done) return;
      if (e.end === Infinity) { const last = L.frags[L.frags.length - 1]; e.end = o + last.t + last.d; }
      if (e === tape.cur && !e.next) {
        const n = tapeUpNext();
        if (n) e.next = tapeEntry(n.t, e.end - 0.02, n.repeat); // a hair of overlap, so there's never a gap
        tapePrefetch();
      }
    }
  }
  function tapeLoadFailed(e) {
    const L = e.L;
    if (L.failed === "format") return tapeFail(fmtErr("“" + e.t.title + "”: " + L.err.message));
    if (e === tape.cur) { // like the usual player: say so and move on
      tape.loaders.delete(L.vid); tape.cur = null; setLoading(false);
      const t = S.current; S.current = null; if (t) S.history.push(t);
      S.errStreak = (S.errStreak || 0) + 1;
      if (S.errStreak >= 2) $("#playBanner").hidden = false;
      if (S.errStreak >= 3) {
        audio.pause(); S.current = S.queue.shift() || null; renderNow(); renderQueue();
        toast("Stopped: several songs in a row wouldn't play");
        return;
      }
      toast(`Couldn't play “${e.t.title}” — skipping`);
      setTimeout(() => { if (!S.current) play(S.queue.shift()); }, 1200);
      return;
    }
    // the song lined up next didn't download: drop it from the queue and line up the one after
    toast(`Couldn't load “${e.t.title}” — skipping it`);
    tape.loaders.delete(L.vid);
    S.queue = S.queue.filter((q) => q.video_id !== e.t.video_id);
    tape.cur.next = null;
    renderQueue(); persist(); fill();
  }
  // On every timeupdate: crossing into the song lined up next makes it the current one, with no
  // play() call (which a locked iPhone would refuse).
  function tapeTick() {
    const c = tape.cur;
    if (!c) return;
    const t = audio.currentTime;
    if (c.next && t >= c.next.start) return tapeAdvance(c.next);
    if (!c.next && c.end !== Infinity && t >= c.end - 0.3 && !tape.ending) { tape.ending = true; songEnded(); return; }
    tapeSync();
  }
  function tapeAdvance(e) {
    const old = tape.cur, prevT = S.current;
    tape.cur = e; tape.ending = false; S.errStreak = 0;
    if (prevT) {
      const d = old.end !== Infinity ? old.end - old.start : songLengthOf(prevT);
      api("event", { video_id: prevT.video_id, listened: d, duration: d, skipped: false, ...origin(prevT) }).catch(() => {});
    }
    if (e.repeat) setRepeat(false); // that was the one more play
    else {
      if (prevT) S.history.push(prevT);
      const i = S.queue.findIndex((q) => q.video_id === e.t.video_id);
      if (i >= 0) { e.t = S.queue[i]; S.queue.splice(i, 1); }
    }
    S.current = e.t; S.started = Date.now(); S.resumeAt = 0;
    renderNow(); renderQueue(); persist();
    fill().then(prefetchNext, prefetchNext);
  }
  // Where the song is, and moving within it, on either player.
  function pos() {
    if (tape.on && tape.cur) return Math.max(0, (tape.seekTo ?? audio.currentTime) - tape.cur.start);
    return audio.currentTime || 0;
  }
  function setPos(x) {
    if (tape.on && tape.cur) return tapeSeekTo(tape.cur.start + Math.max(0, x));
    audio.currentTime = x;
  }
  const loadedNow = () => !!S.current && (tape.on ? !!tape.cur && tape.cur.t.video_id === S.current.video_id
    : !!audio.getAttribute("src") && audio._vid === S.current.video_id);
  const songLengthOf = (t) => (t && t.duration) || 0;

  // How long the playing song is. YouTube's audio files are fragmented MP4, and Safari on iPhone
  // guesses their length, often far too long, then plays silence up to its guess before "ended".
  // YouTube Music's length is right, so use it whenever the browser's figure runs well past it.
  const overguessed = (t) => !tape.on && !!t && t.duration > 0 && !(audio.duration <= t.duration + 3);
  function songLength() {
    if (tape.on && tape.cur) return tape.cur.end !== Infinity ? tape.cur.end - tape.cur.start : songLengthOf(S.current);
    const t = S.current, d = audio.duration && isFinite(audio.duration) ? audio.duration : 0;
    return overguessed(t) ? t.duration : d || (t && t.duration) || 0;
  }
  // The song is really over (past YouTube Music's length), though the browser hasn't said so.
  const pastEnd = (slack) => overguessed(S.current) && audio.currentTime >= S.current.duration + slack;
  let fadeT = null, fadeEls = null;
  function startFade(out, inn, secs) {
    const t0 = performance.now(); fadeEls = [out, inn];
    fadeT = setInterval(() => {
      const k = Math.min(1, (performance.now() - t0) / (secs * 1000));
      inn._fade = k; out._fade = 1 - k; applyVolume();
      if (k >= 1) endFade();
    }, 50);
  }
  function endFade() {
    if (!fadeT) return;
    clearInterval(fadeT); fadeT = null;
    const [out, inn] = fadeEls; fadeEls = null;
    inn._fade = 1; retire(out); applyVolume();
  }
  // Loading: the first song can take ~8 seconds (YouTube's audio links only work a few seconds
  // after they're issued), so show that something is happening. The ring around the play button
  // appears after a moment; a short note under the seek bar follows if it takes longer.
  let loadT, loadTok = 0, playedOnce = false;
  function setLoading(on) {
    clearTimeout(loadT);
    document.body.classList.toggle("loading", on);
    $("#btnPlay").setAttribute("aria-busy", String(on));
    const note = $("#loadingNote");
    note.textContent = "";
    if (!on) return;
    const first = !playedOnce;
    loadT = setTimeout(() => {
      note.textContent = first ? "Getting the first song ready…" : "Loading…";
      loadT = setTimeout(() => {
        note.textContent = first ? "The first song takes a few seconds…" : "Still loading…";
        loadT = setTimeout(() => { note.textContent = "Still working… YouTube is slow right now"; }, 9000);
      }, 3500);
    }, 1000);
  }
  function startPlayback() { // audio.play(), showing the loading state until sound actually starts
    const tok = ++loadTok;
    setLoading(true);
    audio.play().catch((e) => { if (tok === loadTok && e.name !== "AbortError") setLoading(false); }); // e.g. autoplay blocked
  }
  function play(t, { fade = 0, autoplay = true, at = 0 } = {}) {
    if (!t) return;
    endFade();
    if (tapeWanted()) {
      tapePlay(t, at);
      S.current = t; S.started = Date.now(); S.resumeAt = 0;
      if (autoplay) startPlayback(); else { audio.pause(); setLoading(false); }
      renderNow(); renderQueue(); persist();
      fill().then(prefetchNext, prefetchNext);
      return;
    }
    tapeDetach();
    const old = audio, reuse = canReuse(t);
    if (reuse) { audio = standby; standby = old; }
    else { audio.src = srcFor(t); audio._vid = t.video_id; }
    S.current = t; S.started = Date.now(); S.resumeAt = at;
    if (reuse && fade > 0 && !old.paused) { audio._fade = 0; startFade(old, audio, fade); }
    else { audio._fade = 1; if (reuse) retire(old); }
    applyVolume();
    if (autoplay) startPlayback(); else setLoading(false);
    loadLoudness(audio, t.video_id);
    renderNow(); renderQueue(); persist();
    fill().then(prefetchNext, prefetchNext);
  }
  function preloadNext(remaining) {
    const n = S.queue[0];
    if (!volWorks || S.casting || tape.on || repeating() || !n || standby._vid === n.video_id) return;
    if (remaining > Math.max(25, (+S.settings.crossfade || 0) + 10)) return;
    standby.src = srcFor(n); standby._vid = n.video_id; standby._fade = 1;
    standby.preload = "auto"; standby.load();
    loadLoudness(standby, n.video_id);
  }
  // Even out loudness: YouTube publishes how far each song sits above its loudness target; turn loud
  // ones down by that much (quiet ones are left alone, as YouTube does).
  async function loadLoudness(el, vid) {
    if (el._normFor === vid) return;
    el._normFor = vid; el._norm = 1; applyVolume();
    if (!volWorks) return;
    try {
      const r = await api("loudness/" + encodeURIComponent(vid));
      if (el._normFor === vid && r.db > 0) { el._norm = Math.pow(10, -r.db / 20); applyVolume(); }
    } catch {}
  }
  function prefetchNext() {
    const n = S.queue[0];
    if (n) api("prefetch/" + encodeURIComponent(n.video_id), {}).catch(() => {});
  }
  function finish(skippedByUser) {
    const t = S.current;
    if (!t) return;
    const listened = pos();
    const dur = songLength();
    const skipped = skippedByUser && dur > 0 && listened < dur * 0.5;
    api("event", { video_id: t.video_id, listened, duration: dur, skipped, ...origin(t) }).catch(() => {});
    S.history.push(t);
    S.current = null;
  }
  // where a song came from, for the Stats page: its pool (or 'manual', 'blend') and the tuning that picked it
  const origin = (t) => (t.manual ? { pool: "manual", profile: null } : { pool: t.pool || null, profile: t.tuning || null });
  async function next(byUser = true) {
    finish(byUser);
    if (!S.queue.length) await fill(1);
    play(S.queue.shift());
  }
  async function skipQuietly() { // move on without counting a play or a skip (used by snooze)
    if (S.current) S.history.push(S.current);
    S.current = null;
    if (!S.queue.length) await fill(1);
    play(S.queue.shift());
  }
  function prev() {
    if (pos() > 5 || !S.history.length) { setPos(0); return; }
    if (S.current) S.queue.unshift(S.current);
    S.current = null;
    play(S.history.pop());
  }

  function renderNow() {
    renderRepeat(); // repeat belongs to one song, so a new song turns the button off
    const t = S.current;
    $("#title").textContent = t ? t.title : "Nothing playing";
    document.title = t ? `${t.title}${t.artist ? " · " + t.artist : ""} — Claude de Loon` : "Claude de Loon";
    $("#artist").innerHTML = !t ? "Press play to start your first queue"
      : [t.artist && t.artist_id ? `<button class="link" data-aopen="${esc(t.artist_id)}" title="Open ${esc(t.artist)}'s page">${esc(t.artist)}</button>` : esc(t.artist || ""),
        esc(t.album || "")].filter(Boolean).join(" · ");
    $("#why").textContent = t ? t.why : "";
    artStyle(t, $("#art"));
    $("#btnUp").classList.toggle("on", !!t && (t.rating > 0 || !!t.liked));
    $("#btnDown").classList.toggle("on", !!t && t.rating < 0);
    renderRadar(t);
    refreshBelow();
    if ("mediaSession" in navigator && t) {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: t.title, artist: t.artist || "", album: t.album || "",
        artwork: t.thumb ? [{ src: big(t.thumb), sizes: "600x600", type: "image/jpeg" }] : [],
      });
    }
  }

  // "Why this track?" radar. Each spoke is one feature's contribution to the score. The dashed
  // ring is zero: outside it raised the score, inside it (toward the centre) lowered it.
  const PENALTIES = new Set(["artist_fatigue", "skips"]);
  const signed = (v) => (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(2);
  const RADAR_CAP = "Outside the dashed ring raised this song's score, inside it lowered it. Tap a point for details.";

  // The card under "Why this track?": album art on the front, the radar on the back.
  function setFlip(on) {
    $("#flip").classList.toggle("on", on);
    $("#art").inert = on; // keep focus and screen readers on the visible face
    $("#scoreFace").inert = !on;
    $("#btnWhy").textContent = on ? "Show album art" : "Why this track?";
    $("#btnWhy").setAttribute("aria-pressed", String(on));
  }
  $("#btnWhy").onclick = () => setFlip(!$("#flip").classList.contains("on"));
  setFlip(false);

  function renderRadar(t) {
    const box = $("#scoreBars");
    $("#btnWhy").hidden = !(t && t.contrib);
    if (!t || !t.contrib) { box.innerHTML = ""; setFlip(false); return; }
    const c = t.contrib;
    const keys = Object.keys(FEATURES).filter((k) => k in c && (c[k] !== 0 || !["closeness", "fresh"].includes(k)));
    const W = 400, H = 290, cx = 200, cy = 145, R = 90, n = keys.length;
    const max = Math.max(1, ...keys.map((k) => Math.abs(c[k])));
    const ang = (i) => -Math.PI / 2 + (2 * Math.PI * i) / n;
    const at = (i, r) => [cx + r * Math.cos(ang(i)), cy + r * Math.sin(ang(i))];
    const rad = (v) => R * (0.5 + (0.5 * v) / max); // -max at the centre, 0 on the ring, +max at the rim
    const xy = ([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`;

    const spokes = keys.map((_, i) => { const [x, y] = at(i, R); return `<line x1="${cx}" y1="${cy}" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}"/>`; }).join("");
    const area = keys.map((k, i) => xy(at(i, rad(c[k])))).join(" ");
    const points = keys.map((k, i) => {
      const [x, y] = at(i, rad(c[k]));
      return `<g class="pt" data-k="${k}" tabindex="0" role="button" aria-label="${FEATURES[k][0]} ${signed(c[k])}">
        <circle class="hit" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="16"/><circle class="dot${c[k] < 0 ? " neg" : c[k] === 0 ? " nil" : ""}" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4.5"/></g>`;
    }).join("");
    const labels = keys.map((k, i) => {
      const a = ang(i), [x, y] = at(i, R + 14);
      const anchor = Math.abs(Math.cos(a)) < 0.3 ? "middle" : Math.cos(a) > 0 ? "start" : "end";
      const dy = Math.sin(a) < -0.3 ? -17 : Math.sin(a) > 0.3 ? 12 : -3;
      return `<text x="${x.toFixed(1)}" y="${(y + dy).toFixed(1)}" text-anchor="${anchor}"><tspan class="nm">${FEATURES[k][0]}</tspan><tspan class="val" x="${x.toFixed(1)}" dy="15">${signed(c[k])}</tspan></text>`;
    }).join("");

    box.innerHTML = `
      <svg class="radar" viewBox="0 0 ${W} ${H}" role="img" aria-label="Score breakdown: ${keys.map((k) => `${FEATURES[k][0]} ${signed(c[k])}`).join(", ")}">
        <circle class="negzone" cx="${cx}" cy="${cy}" r="${R / 2}"/>
        <circle class="ring" cx="${cx}" cy="${cy}" r="${R}"/>
        <g class="spokes">${spokes}</g>
        <circle class="zero" cx="${cx}" cy="${cy}" r="${R / 2}"/>
        <text class="zl" x="${cx + 4}" y="${cy - R / 2 - 4}">0</text>
        <polygon class="area" points="${area}"/>
        ${points}${labels}
      </svg>
      <p class="radar-cap" aria-live="polite">${RADAR_CAP}</p>
      <p class="desc">Pool: ${POOLS[t.pool][0]} · total score ${t.score.toFixed(2)}</p>`;

    const cap = box.querySelector(".radar-cap");
    const detail = (k) => {
      const v = c[k], f = t.features && t.features[k];
      const what = FEATURES[k][1].split(" · ")[0];
      if (!f) return `${FEATURES[k][0]} ${signed(v)}: doesn't apply to this song. (${what}.)`;
      const w = v / ((PENALTIES.has(k) ? -1 : 1) * f);
      return `${FEATURES[k][0]} ${signed(v)}: this song scores ${f.toFixed(2)} of 1 here, × your weight ${w.toFixed(1)}. (${what}.)`;
    };
    box.querySelectorAll(".pt").forEach((g) => {
      const show = () => { box.querySelectorAll(".pt.on").forEach((o) => o.classList.remove("on")); g.classList.add("on"); cap.textContent = detail(g.dataset.k); };
      const hide = () => { g.classList.remove("on"); cap.textContent = RADAR_CAP; };
      g.addEventListener("pointerenter", show);
      g.addEventListener("click", show);
      g.addEventListener("focus", show);
      g.addEventListener("pointerleave", (e) => { if (e.pointerType === "mouse") hide(); });
      g.addEventListener("blur", hide);
    });
  }

  onAudio("play", () => document.body.classList.add("playing"));
  onAudio("pause", () => { document.body.classList.remove("playing"); if (S.current && !fadeT) persist(); }); // save the exact position
  onAudio("playing", () => {
    S.errStreak = 0; $("#playBanner").hidden = true; playedOnce = true; setLoading(false);
    clearTimeout(bufT); bufT = setTimeout(bufferAhead, 4000); // after this song has a head start
    if (tape.on) setMediaHandlers(); // iOS listens to the handlers set once the page is "now playing"
  });
  onAudio("waiting", () => {
    if (pastEnd(-1.5)) return songEnded(); // Safari ran out of song but thinks there's more: move on
    if (!audio.paused) setLoading(true); // buffering mid-song, e.g. after a seek
  });
  onAudio("loadedmetadata", () => {
    if (tape.on) { if (tape.seekTo != null) { audio.currentTime = tape.seekTo; tape.seekTo = null; } return; }
    if (S.resumeAt) { audio.currentTime = S.resumeAt; S.resumeAt = 0; }
  });
  onAudio("seeking", () => { if (tape.on) tapePump(); });
  onAudio("ended", () => songEnded());
  function songEnded() {
    if (repeating()) {
      // Repeat: count the full listen, then play it once more and switch repeat off.
      const d = songLength();
      api("event", { video_id: S.current.video_id, listened: d, duration: d, skipped: false, ...origin(S.current) }).catch(() => {});
      setRepeat(false);
      setPos(0); if (!tape.on) audio.play().catch(() => {});
      return;
    }
    if (S.sleep && S.sleep.endOfSong) { // sleep timer: stop here, with the next song ready to go
      S.sleep = null; renderSleep(); finish(false);
      const t = S.queue.shift();
      if (t) play(t, { autoplay: false });
      toast("Sleep timer: stopped at the end of the song");
      return;
    }
    next(false);
  }
  onAudio("error", () => {
    if (tape.on) return tapeFail(new Error("the browser stopped reading the tape" + (audio.error ? ` (${audio.error.code})` : "")));
    if (!S.current || !audio.getAttribute("src")) return;
    setLoading(false);
    const t = S.current; S.current = null; S.history.push(t);
    S.errStreak++;
    if (S.errStreak >= 2) $("#playBanner").hidden = false; // likely YouTube changed something, not this one song
    if (S.errStreak >= 3) { // stop rather than burn through the whole queue
      S.current = S.queue.shift() || null; renderNow(); renderQueue();
      toast("Stopped: several songs in a row wouldn't play");
      return;
    }
    toast(`Couldn't play “${t.title}” — skipping`);
    setTimeout(() => { if (!S.current) play(S.queue.shift()); }, 1200);
  });
  $("#playBannerX").onclick = () => { $("#playBanner").hidden = true; };
  let seeking = false;
  const seek = $("#seek");
  let lastSave = 0;
  onAudio("timeupdate", () => {
    if (tape.on) tapeTick(); // may move on to the next song
    // Lengths are whole seconds, so allow one more before deciding Safari is playing silence.
    if (pastEnd(1)) return songEnded();
    const d = songLength(), at = pos();
    const remaining = d ? d - at : Infinity;
    preloadNext(remaining);
    const cf = +S.settings.crossfade || 0;
    if (cf > 0 && !fadeT && !repeating() && !(S.sleep && S.sleep.endOfSong) && !audio.paused && remaining <= cf
        && S.queue[0] && canReuse(S.queue[0]) && standby.readyState >= 3) {
      finish(false); play(S.queue.shift(), { fade: cf }); return;
    }
    checkSleep();
    if (Date.now() - lastSave > 15000) { lastSave = Date.now(); persist(); } // remember the position
    if (lyr) syncLyrics();
    $("#tCur").textContent = fmt(at);
    $("#tDur").textContent = fmt(d);
    if (!seeking && d) { seek.value = (1000 * Math.min(at, d)) / d; seek.style.setProperty("--p", seek.value / 10 + "%"); }
    if ("mediaSession" in navigator && d && navigator.mediaSession.setPositionState) {
      try { navigator.mediaSession.setPositionState({ duration: d, position: Math.min(at, d), playbackRate: 1 }); } catch {}
      // on the tape, iOS's lock screen also needs telling it's playing again after each position update
      if (tape.on) navigator.mediaSession.playbackState = audio.paused ? "paused" : "playing";
    }
  });
  // While dragging, a bubble above the handle shows the time you'd land on.
  const seekTip = $("#seekTip");
  const hideSeekTip = () => { seekTip.hidden = true; };
  seek.addEventListener("input", () => {
    seeking = true;
    const p = seek.value / 10;
    seek.style.setProperty("--p", p + "%");
    const d = songLength();
    if (!d) return hideSeekTip();
    seekTip.textContent = fmt((seek.value / 1000) * d);
    seekTip.style.left = `calc(${p}% + ${7 - 0.14 * p}px)`; // follow the 14px handle's centre
    seekTip.hidden = false;
  });
  seek.addEventListener("change", () => { const d = songLength(); if (d) setPos((seek.value / 1000) * d); seeking = false; hideSeekTip(); });
  ["pointerup", "pointercancel", "blur"].forEach((ev) => seek.addEventListener(ev, hideSeekTip));

  // Volume. iPhones and iPads ignore page volume (only the hardware buttons work), so hide it there.
  const vol = $("#vol");
  // squared, so the slider feels even to the ear; times the song's loudness correction and any fade
  const volFor = (el) => (+vol.value / 100) ** 2 * (S.settings.normalize_volume ? el._norm ?? 1 : 1) * (el._fade ?? 1);
  function applyVolume() {
    const v = +vol.value;
    for (const el of [audio, standby]) {
      if (volWorks) el.volume = Math.max(0, Math.min(1, volFor(el)));
      el.muted = !!S.muted;
    }
    vol.style.setProperty("--p", (S.muted ? 0 : v) + "%");
    const off = S.muted || v === 0;
    $("#btnMute").classList.toggle("muted", off);
    $("#btnMute").setAttribute("aria-label", off ? "Unmute" : "Mute");
    store.set("volume", { v, muted: !!S.muted });
  }
  if (volWorks) {
    const saved = store.get("volume", { v: 100, muted: false });
    vol.value = saved.v; S.muted = saved.muted;
    vol.addEventListener("input", () => { if (S.muted && +vol.value > 0) S.muted = false; applyVolume(); });
    $("#btnMute").onclick = () => {
      if (+vol.value === 0) { vol.value = 50; S.muted = false; } else S.muted = !S.muted;
      applyVolume();
    };
    applyVolume();
  } else $("#volumeBox").classList.add("hidden");

  // Repeat: plays the current song once more, then switches itself off. It holds the song's id,
  // so skipping to another song turns it off too.
  const storedRepeat = store.get("repeat", false);
  S.repeat = typeof storedRepeat === "string" ? storedRepeat : false;
  function repeating() { return !!(S.repeat && S.current && S.repeat === S.current.video_id); }
  function setRepeat(vid) { S.repeat = vid || false; store.set("repeat", S.repeat); renderRepeat(); }
  function renderRepeat() {
    if (S.repeat && S.current && !repeating()) { S.repeat = false; store.set("repeat", false); } // moved to another song
    const on = repeating();
    $("#btnRepeat").classList.toggle("on", on);
    $("#btnRepeat").setAttribute("aria-pressed", String(on));
  }
  $("#btnRepeat").onclick = () => {
    if (repeating()) { setRepeat(false); toast("Repeat off"); return; }
    if (!S.current) return toast("Nothing playing to repeat");
    setRepeat(S.current.video_id); toast("This song will play once more");
  };
  renderRepeat();

  $("#btnPlay").onclick = async () => {
    if (!S.current) { await fill(1); return play(S.queue.shift()); }
    if (audio.paused) {
      if (!loadedNow()) play(S.current, { at: S.resumeAt || 0 });
      else startPlayback();
    } else { endFade(); audio.pause(); setLoading(false); }
  };
  $("#btnNext").onclick = () => next(true);
  $("#btnPrev").onclick = prev;

  // Keyboard shortcuts: Space play/pause, J next, K previous, H / L jump 10 s back / ahead, M mute.
  // Ignored while typing, while the ⋮ menu is open, and with Ctrl/Cmd/Alt (browser shortcuts).
  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || e.repeat && e.key === " ") return;
    if (e.target.closest?.("input, textarea, select, [contenteditable]") || $("#sheet").open) return;
    const keys = {
      " ": () => $("#btnPlay").click(),
      j: () => next(true),
      k: prev,
      h: () => setPos(Math.max(0, pos() - 10)), // jump 10 seconds back
      l: () => { // jump 10 seconds ahead, stopping short of the end
        const d = songLength();
        if (d) setPos(Math.min(pos() + 10, Math.max(0, d - 1)));
      },
      m: () => { if (volWorks) { $("#btnMute").click(); toast(S.muted ? "Muted" : `Volume ${vol.value}%`); } },
    };
    const run = keys[e.key.length === 1 ? e.key.toLowerCase() : e.key];
    if (!run) return;
    e.preventDefault(); // Space doesn't scroll the page or also press a focused button
    run();
  });
  function setMediaHandlers() {
    if (!("mediaSession" in navigator)) return;
    const ms = navigator.mediaSession;
    ms.setActionHandler("play", () => audio.play());
    ms.setActionHandler("pause", () => { endFade(); audio.pause(); setLoading(false); });
    ms.setActionHandler("nexttrack", () => next(true));
    ms.setActionHandler("previoustrack", prev);
    try { ms.setActionHandler("seekto", (e) => setPos(e.seekTime)); } catch {}
    // no ±10 s buttons: with these cleared, iOS shows next and previous instead
    for (const a of ["seekbackward", "seekforward"]) try { ms.setActionHandler(a, null); } catch {}
  }
  setMediaHandlers();

  async function rate(r) {
    const t = S.current; if (!t) return;
    // Pressing a lit thumb again takes it back to no opinion. A song you liked in YouTube Music
    // shows thumbs up lit too, so pressing it un-likes it there as well (if ratings sync).
    const on = r > 0 ? t.rating > 0 || !!t.liked : t.rating < 0;
    const nr = on ? 0 : r;
    try { await api("rate", { video_id: t.video_id, rating: nr }); }
    catch (e) { if (e.message !== "locked") toast(`Couldn't save that: ${e.message}`); return; }
    t.rating = nr; t.liked = nr > 0 ? 1 : 0;
    renderNow();
    if (nr < 0) { toast("Won't play that again"); next(true); }
    else if (nr > 0) toast("Liked");
    else toast(r > 0 ? "Like removed" : "Thumbs down removed");
  }
  $("#btnUp").onclick = () => rate(1);
  $("#btnDown").onclick = () => rate(-1);
  $("#btnBlock").onclick = async () => {
    const t = S.current; if (!t || !t.artist_id) return;
    if (!confirm(`Stop playing ${t.artist}? You can undo this in Settings.`)) return;
    await api(`artist/${encodeURIComponent(t.artist_id)}/block`, { blocked: true }, "PUT");
    S.queue = S.queue.filter((q) => q.artist_id !== t.artist_id);
    toast(`Blocked ${t.artist}`); next(true);
  };
  async function startSeed(body) {
    try {
      toast("Building a session…");
      S.blend = null; // a session replaces a blend
      S.seed = await api("seed", body);
      await fill(15, true); go("queue");
    } catch (e) { toast(e.message); }
  }
  $("#btnSeed").onclick = () => S.current && startSeed({ video_id: S.current.video_id });
  $("#clearSeed").onclick = () => { S.seed = null; fill(15, true); };

  // ---------------------------------------------------------------- ⋮ menu: playlist, open, copy
  const sheet = $("#sheet");
  const ytmUrl = (t) => "https://music.youtube.com/watch?v=" + encodeURIComponent(t.video_id);
  const ytmAlbum = (x) => "https://music.youtube.com/browse/" + encodeURIComponent(x.id); // album, EP or single page
  sheet.addEventListener("click", (e) => { if (e.target === sheet) sheet.close(); }); // tap outside closes
  function openSheet(html) { $("#sheetBody").innerHTML = html; if (!sheet.open) sheet.showModal(); }

  function moreMenu(t) {
    openSheet(`
      <h4>${esc(t.title)} · ${esc(t.artist || "")}</h4>
      <button class="item" data-act="playlist">＋ Save to playlist…</button>
      <button class="item" data-act="snooze">◔ Not now: snooze for a month</button>
      <button class="item" data-act="sleep">☾ Sleep timer…${S.sleep ? `<small>${sleepLabel()}</small>` : ""}</button>
      <a class="item" href="${ytmUrl(t)}" target="_blank" rel="noopener" data-act="open">↗ Open in YouTube Music</a>
      <button class="item" data-act="copy">⧉ Copy link</button>`);
    $("#sheetBody").onclick = async (e) => {
      const el = e.target.closest("[data-act]"); if (!el) return;
      if (el.dataset.act === "open") { sheet.close(); return; } // the link itself opens it
      if (el.dataset.act === "copy") {
        toast((await copyText(ytmUrl(t))) ? "Link copied" : "Couldn't copy — " + ytmUrl(t));
        sheet.close();
      }
      if (el.dataset.act === "playlist") playlistPicker(`“${t.title}”`, [t.video_id]);
      if (el.dataset.act === "sleep") sleepMenu();
      if (el.dataset.act === "snooze") {
        try {
          await api("snooze", { video_id: t.video_id, days: 30 });
          sheet.close(); toast(`Snoozed “${t.title}” for a month`);
          if (S.current && S.current.video_id === t.video_id) skipQuietly();
        } catch (err) { toast(err.message); }
      }
    };
  }

  // ---------------------------------------------------------------- sleep timer
  const minsLeft = () => Math.max(1, Math.ceil((S.sleep.until - Date.now()) / 60000));
  const sleepLabel = () => (!S.sleep ? "" : S.sleep.endOfSong ? "end of this song" : `${minsLeft()} min left`);
  function renderSleep() {
    const b = $("#sleepBadge");
    b.hidden = !S.sleep;
    b.textContent = S.sleep ? "☾ " + (S.sleep.endOfSong ? "end" : minsLeft() + "m") : "";
    tapeSync(); // "end of song" means nothing lined up after it
  }
  function sleepMenu() {
    const opts = [[15, "15 minutes"], [30, "30 minutes"], [45, "45 minutes"], [60, "1 hour"], ["end", "End of this song"]];
    openSheet(`<h4>Sleep timer${S.sleep ? " · " + sleepLabel() : ""}</h4>
      ${opts.map(([v, l]) => `<button class="item" data-sleep="${v}">${l}</button>`).join("")}
      ${S.sleep ? `<button class="item" data-sleep="off">Turn off</button>` : ""}`);
    $("#sheetBody").onclick = (e) => {
      const b = e.target.closest("[data-sleep]"); if (!b) return;
      const v = b.dataset.sleep;
      S.sleep = v === "off" ? null : v === "end" ? { endOfSong: true } : { until: Date.now() + v * 60000 };
      renderSleep(); sheet.close();
      toast(S.sleep ? "Sleep timer: " + sleepLabel() : "Sleep timer off");
    };
  }
  function checkSleep() { // runs on a timer and on every timeupdate (timers can stall while a phone is locked)
    if (!S.sleep || !S.sleep.until) return;
    if (Date.now() >= S.sleep.until) { S.sleep = null; fadeOutAndPause(); toast("Sleep timer: paused"); }
    renderSleep();
  }
  setInterval(checkSleep, 5000);
  // Backstop for Safari's long guesses: playing, at the real end, and the clock hasn't moved.
  let lastAt = -1;
  setInterval(() => {
    const at = audio.currentTime;
    if (!audio.paused && at === lastAt && pastEnd(-1.5)) songEnded();
    lastAt = at;
  }, 2500);
  function fadeOutAndPause() { // a gentle 6-second fade, then pause
    endFade();
    if (!volWorks) { audio.pause(); return; }
    const el = audio, t0 = performance.now();
    const iv = setInterval(() => {
      const k = Math.min(1, (performance.now() - t0) / 6000);
      el._fade = 1 - k; applyVolume();
      if (k >= 1) { clearInterval(iv); el.pause(); el._fade = 1; applyVolume(); }
    }, 100);
  }

  async function playlistPicker(label, ids) { // label: what's being saved, e.g. “Song title” or “12 finds”
    openSheet(`<h4>Save ${esc(label)} to…</h4><p class="desc sheet-note">Loading your playlists…</p>`);
    let pls;
    try { pls = (await api("playlists")).playlists; }
    catch (e) { openSheet(`<h4>Save to playlist</h4><p class="desc sheet-note">${esc(e.message)}</p>`); return; }
    openSheet(`<h4>Save ${esc(label)} to…</h4>
      <button class="item" data-new="1">＋ New playlist…</button>
      ${pls.map((p) => `<button class="item" data-pl="${esc(p.id)}" data-title="${esc(p.title)}">${esc(p.title)}${p.count != null ? `<small>${esc(p.count)}</small>` : ""}</button>`).join("")}`);
    $("#sheetBody").onclick = async (e) => {
      const b = e.target.closest("button"); if (!b) return;
      try {
        if (b.dataset.new) {
          const name = prompt("Name for the new playlist:", ""); if (!name || !name.trim()) return;
          const r = await api("playlists", { title: name.trim(), video_ids: ids });
          toast(`Saved to new playlist “${r.title}”`);
        } else {
          const r = await api(`playlists/${encodeURIComponent(b.dataset.pl)}/add`, { video_ids: ids });
          toast(ids.length === 1 ? `Saved to “${b.dataset.title}”`
            : `Added ${r.added} to “${b.dataset.title}”` + (r.skipped ? ` (${r.skipped} already there)` : ""));
        }
        sheet.close();
      } catch (err) { toast(err.message); }
    };
  }

  async function copyText(s) {
    try { await navigator.clipboard.writeText(s); return true; } catch {}
    // navigator.clipboard needs https; on plain http (e.g. http://tower:8077) fall back to the old way.
    // The textarea goes inside the open dialog, because a modal dialog makes the rest of the page inert.
    const ta = document.createElement("textarea");
    ta.value = s; ta.setAttribute("readonly", ""); ta.style.cssText = "position:fixed;opacity:0;pointer-events:none";
    (sheet.open ? sheet : document.body).appendChild(ta);
    ta.select();
    let ok = false; try { ok = document.execCommand("copy"); } catch {}
    ta.remove();
    return ok;
  }
  $("#btnMore").onclick = () => { if (S.current) moreMenu(S.current); else toast("Nothing playing"); };

  // search → start a session, play next, or add to queue
  let qT, lastResults = {};
  $("#q").addEventListener("input", (e) => {
    clearTimeout(qT);
    const v = e.target.value.trim();
    if (v.length < 2) { $("#results").innerHTML = ""; return; }
    qT = setTimeout(async () => {
      const r = await api("search?q=" + encodeURIComponent(v));
      lastResults = Object.fromEntries(r.tracks.map((t) => [t.video_id, t]));
      $("#results").innerHTML =
        r.artists.map((a) => `<button data-aopen="${esc(a.id)}" title="Open this artist's page">♪ ${esc(a.name)}<small>artist${a.in_library ? " · yours" : ""}</small></button>`).join("") +
        r.tracks.map((t) => `<div class="res">
          <button class="res-main" data-track="${esc(t.video_id)}" title="Start a session around this song">◎ ${esc(t.title)}<small>${esc(t.artist)}${len(t) ? " · " + len(t) : ""}${t.in_library ? " · in library" : ""}</small></button>
          <button class="ghost sm" data-next="${esc(t.video_id)}">Play next</button>
          <button class="ghost sm" data-add="${esc(t.video_id)}">Add to queue</button></div>`).join("");
    }, 200);
  });
  // Like YouTube Music: "Play next" goes to the top; "Add to queue" goes after the other songs
  // you've added, ahead of Deepcut's own picks.
  function enqueue(t, playNext) {
    const item = { ...t, manual: true, pool: "", why: "Added by you", contrib: null };
    S.queue = S.queue.filter((q) => q.video_id !== t.video_id);
    if (!S.current && playNext) { play(item); toast(`Playing “${t.title}”`); return; }
    let i = 0;
    if (!playNext) while (i < S.queue.length && S.queue[i].manual) i++;
    S.queue.splice(i, 0, item);
    renderQueue(); persist();
    if (i === 0) prefetchNext();
    toast(playNext ? `Playing next: “${t.title}”` : `Added “${t.title}” to the queue`);
  }
  $("#results").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    if (b.dataset.next || b.dataset.add) { enqueue(lastResults[b.dataset.next || b.dataset.add], !!b.dataset.next); return; }
    $("#results").innerHTML = ""; $("#q").value = "";
    if (b.dataset.track) startSeed({ video_id: b.dataset.track });
  });

  // ---------------------------------------------------------------- tune
  function slider(id, label, hint, min, max, step, value, onInput) {
    const d = document.createElement("div");
    d.className = "slider";
    d.innerHTML = `<div class="lab"><span>${label}</span><b></b></div><input type="range" min="${min}" max="${max}" step="${step}" value="${value}" id="${id}"><div class="hint">${hint}</div>`;
    const inp = d.querySelector("input"), out = d.querySelector("b");
    const dec = String(step).includes(".") ? String(step).split(".")[1].length : 0;
    const upd = () => { out.textContent = (+inp.value).toFixed(dec); inp.style.setProperty("--p", ((inp.value - min) / (max - min)) * 100 + "%"); };
    inp.addEventListener("input", () => { upd(); onInput(+inp.value); S.dirty = true; });
    upd();
    return d;
  }
  function renderMixbar() {
    const m = S.profile.mix, tot = Object.values(m).reduce((a, b) => a + b, 0) || 1;
    $("#mixbar").innerHTML = Object.keys(POOLS).map((k) => `<div style="flex:${m[k] / tot};background:${POOLS[k][2]}"></div>`).join("");
  }
  function renderTune() {
    const p = S.profile; if (!p) return;
    $("#profileList").innerHTML = S.profiles.map((x) => `<button class="${x.name === p.name ? "on" : ""}" data-p="${esc(x.name)}">${esc(x.name)}${x.custom && !x.preset ? "" : ""}</button>`).join("");
    $("#profileDesc").textContent = p.description || "";
    const mixS = $("#mixSliders"); mixS.innerHTML = "";
    for (const [k, [lab, hint, color]] of Object.entries(POOLS)) {
      const el = slider("mix-" + k, `<span class="dot ${k}"></span>${lab}`, hint, 0, 100, 5, p.mix[k] ?? 0, (v) => { p.mix[k] = v; renderMixbar(); });
      mixS.appendChild(el);
    }
    renderMixbar();
    const ws = $("#weightSliders"); ws.innerHTML = "";
    for (const [k, [lab, hint, min, max]] of Object.entries(FEATURES)) ws.appendChild(slider("w-" + k, lab, hint, min, max, 0.1, p.weights[k] ?? 0, (v) => (p.weights[k] = v)));
    const fs = $("#feelSliders"); fs.innerHTML = "";
    for (const [k, [lab, hint, min, max, step]] of Object.entries(FEEL)) fs.appendChild(slider("f-" + k, lab, hint, min, max, step, p[k], (v) => (p[k] = v)));
    $("#neverOnly").checked = !!p.never_played_only;
    $("#freshOnly").checked = !!p.fresh_only;
    $("#btnDelete").classList.toggle("hidden", !(S.profiles.find((x) => x.name === p.name) || {}).custom);
    $("#profileChip").textContent = p.name + (S.dirty ? " •" : "");
    api("queue", { profile: p, n: 0 }).then((r) => {
      $("#poolSizes").textContent = Object.entries(r.pools).map(([k, v]) => `${POOLS[k][0]}: ${v.toLocaleString()}`).join(" · ");
    }).catch(() => {});
    loadSuggestions();
  }
  $("#freshOnly").onchange = (e) => { S.profile.fresh_only = e.target.checked; S.dirty = true; };
  $("#neverOnly").onchange = (e) => { S.profile.never_played_only = e.target.checked; S.dirty = true; };
  $("#profileList").addEventListener("click", (e) => {
    const b = e.target.closest("[data-p]"); if (!b) return;
    if (S.dirty && !confirm("Discard your unsaved tweaks?")) return;
    selectProfile(b.dataset.p); renderTune(); $("#preview").innerHTML = "";
  });
  function selectProfile(name) {
    const p = S.profiles.find((x) => x.name === name) || S.profiles[0];
    S.profile = JSON.parse(JSON.stringify(p)); S.dirty = false;
    $("#profileChip").textContent = S.profile.name;
    api("active/" + encodeURIComponent(S.profile.name), {}, "PUT").catch(() => {});
    store.set("profile", S.profile);
  }
  $("#btnApply").onclick = async () => {
    store.set("profile", S.profile);
    await fill(15, true);
    toast("Queue rebuilt with these settings"); go("queue");
  };
  $("#btnPreview").onclick = async () => {
    const r = await api("queue", { profile: S.profile, n: 12, seed: S.seed });
    $("#preview").innerHTML = r.queue.map((t) => `<li>${thumbHtml(t)}<div class="tt"><div class="t1">${esc(t.title)}</div>
      ${sub(t)}<div class="t3"><span class="dot ${t.pool}"></span>${esc(t.why)}</div></div><span class="sc">${t.score.toFixed(2)}</span></li>`).join("");
  };
  $("#btnSaveAs").onclick = async () => {
    const base = S.profile.name;
    const name = prompt("Save this tuning as:", S.profiles.find((x) => x.name === base && x.preset) ? base + " (mine)" : base);
    if (!name) return;
    const desc = S.profile.description;
    const saved = await api("profiles/" + encodeURIComponent(name), { ...S.profile, description: desc }, "PUT");
    await loadProfiles(); selectProfile(saved.name); renderTune(); toast("Saved " + name);
  };
  $("#btnDelete").onclick = async () => {
    if (!confirm(`Delete “${S.profile.name}”?`)) return;
    await api("profiles/" + encodeURIComponent(S.profile.name), null, "DELETE");
    await loadProfiles(); selectProfile(S.profiles[0].name); renderTune();
  };
  // ---------------------------------------------------------------- sharing a tuning
  // A tuning travels as a short code (LOON1.…) holding just the sliders and toggles: nothing about
  // your library or listening. Anyone running Claude de Loon pastes the code or link into Import.
  const shareLink = (code) => `${location.origin}${location.pathname}#station=${code}`;
  $("#btnShare").onclick = async () => {
    const p = S.profile;
    let code;
    try { code = (await api("share", { profile: p })).code; } catch (e) { return toast(e.message); }
    const link = shareLink(code);
    openSheet(`<h4>Share “${esc(p.name)}”</h4>
      <p class="desc sheet-note">Anyone running Claude de Loon can add this tuning to their Tune tab: send them the link or the code,
      and they paste it into <b>Import a shared tuning</b>. It holds only these settings, nothing about your library or listening.${S.dirty ? " Your unsaved tweaks are included." : ""}</p>
      ${navigator.share ? `<button class="item" data-act="native">↗ Share…</button>` : ""}
      <button class="item" data-act="link">⧉ Copy link</button>
      <button class="item" data-act="code">⧉ Copy code<small>${esc(code.slice(0, 14))}…</small></button>`);
    $("#sheetBody").onclick = async (e) => {
      const b = e.target.closest("[data-act]"); if (!b) return;
      const a = b.dataset.act;
      if (a === "native") {
        try { await navigator.share({ title: `${p.name} · Claude de Loon tuning`, text: `My “${p.name}” tuning for Claude de Loon. Paste into Tune → Import: ${code}`, url: link }); sheet.close(); }
        catch (err) { if (err.name !== "AbortError") toast("Couldn't share: " + err.message); }
        return;
      }
      const txt = a === "link" ? link : code;
      toast((await copyText(txt)) ? (a === "link" ? "Link copied" : "Code copied") : "Couldn't copy. Select it from the box instead.");
      sheet.close();
    };
  };
  function uniqueName(name) {
    if (!S.profiles.some((x) => x.name === name)) return name;
    for (let i = 1; ; i++) { const n = `${name} (shared${i > 1 ? " " + i : ""})`; if (!S.profiles.some((x) => x.name === n)) return n; }
  }
  function importSheet(text = "") {
    openSheet(`<h4>Import a shared tuning</h4>
      <p class="desc sheet-note">Paste the link or code someone shared with you (it starts with LOON1.).</p>
      <div class="sheet-form"><textarea id="importText" rows="3" placeholder="LOON1.…" aria-label="Shared link or code">${esc(text)}</textarea>
      <button class="primary" data-act="read">Preview</button></div>`);
    $("#importText").focus();
    $("#sheetBody").onclick = async (e) => {
      if (!e.target.closest('[data-act="read"]')) return;
      let p;
      try { p = (await api("share/open", { text: $("#importText").value })).profile; } catch (err) { return toast(err.message); }
      importPreview(p);
    };
  }
  function importPreview(p) {
    const tot = Object.values(p.mix).reduce((a, b) => a + b, 0) || 1;
    const top = Object.entries(p.weights).filter(([k, v]) => v && k !== "closeness").sort((a, b) => Math.abs(b[1]) - Math.abs(a[1])).slice(0, 4);
    openSheet(`<h4>Shared tuning</h4>
      <div class="sheet-form">
        <label class="lab-sm" for="importName">Name</label>
        <input id="importName" type="text" maxlength="40" value="${esc(uniqueName(p.name))}">
        ${p.description ? `<p class="desc">${esc(p.description)}</p>` : ""}
        <div class="mixbar">${Object.keys(POOLS).map((k) => `<div style="flex:${p.mix[k] / tot};background:${POOLS[k][2]}"></div>`).join("")}</div>
        <p class="desc">${Object.keys(POOLS).map((k) => `<span class="dot ${k}"></span>${POOLS[k][0]} ${Math.round((100 * p.mix[k]) / tot)}%`).join(" · ")}</p>
        <p class="desc">Leans on: ${top.map(([k, v]) => `${FEATURES[k][0]} ${v}`).join(", ") || "nothing in particular"} · Adventure ${p.temperature}
          ${p.never_played_only ? " · never-played songs only" : ""}${p.fresh_only ? " · new releases only" : ""}</p>
        <div class="btns"><button class="primary" data-act="add">Add to my tunings</button><button class="ghost" data-act="try">Just try it</button></div>
      </div>`);
    $("#sheetBody").onclick = async (e) => {
      const b = e.target.closest("[data-act]"); if (!b) return;
      if (S.dirty && !confirm("Discard your unsaved tweaks?")) return;
      const name = ($("#importName").value || "").trim() || p.name;
      if (b.dataset.act === "add") {
        if (S.profiles.some((x) => x.name === name) && !confirm(`Replace your “${name}”?`)) return;
        try { await api("profiles/" + encodeURIComponent(name), { ...p, name }, "PUT"); } catch (err) { return toast(err.message); }
        await loadProfiles(); selectProfile(name); toast(`Added “${name}”`);
      } else {
        S.profile = { ...p, name }; S.dirty = true; // not saved: Save as… keeps it
        toast(`Trying “${name}”: Apply to queue to hear it, Save as… to keep it`);
      }
      sheet.close(); go("tune");
    };
  }
  $("#btnImport").onclick = () => importSheet();
  function openSharedLink() { // someone opened a share link on this server
    const m = location.hash.match(/station=(LOON1\.[A-Za-z0-9_-]+)/);
    if (!m) return;
    history.replaceState(null, "", location.pathname + location.search);
    go("tune");
    api("share/open", { text: m[1] }).then((r) => importPreview(r.profile), (e) => toast(e.message));
  }
  window.addEventListener("hashchange", openSharedLink);

  async function loadProfiles() {
    const r = await api("profiles");
    S.profiles = r.profiles; S.active = r.active;
  }

  // ---------------------------------------------------------------- new releases
  // Albums, EPs and singles from your artists (and YouTube Music's own picks) that just came out.
  // The badge on the tab counts releases by your artists found since you last looked.
  function ago(ts) {
    const d = Math.floor((Date.now() / 1000 - ts) / 86400);
    return d <= 0 ? "Out today" : d === 1 ? "Out yesterday" : d < 14 ? `Out ${d} days ago` : `Out ${Math.floor(d / 7)} weeks ago`;
  }
  async function loadReleases(looking = false) {
    let r;
    try { r = await api("releases"); } catch { return; }
    const seen = store.get("relSeen", 0);
    const mine = r.releases.filter((x) => x.yours), sug = r.releases.filter((x) => !x.yours);
    const fresh = mine.filter((x) => x.first_seen > seen).length;
    $("#newBadge").hidden = looking || !fresh || !seen; // nothing to flag before your first look
    $("#newBadge").textContent = fresh > 9 ? "9+" : fresh;
    // the star fills in while there are releases from your artists you haven't seen yet
    const tab = document.querySelector('.tabs [data-go="new"]');
    tab.classList.toggle("has-new", !looking && fresh > 0);
    tab.setAttribute("aria-label", !looking && fresh > 0 ? `New releases: ${fresh} you haven't seen` : "New releases");
    if (!looking) return;
    store.set("relSeen", Math.max(seen, ...r.releases.map((x) => x.first_seen)));
    S.releases = r.releases;
    const row = (x) => {
      const i = S.releases.indexOf(x), n = x.tracks.length, played = x.tracks.filter((t) => t.played).length;
      const secs = x.tracks.reduce((a, t) => a + (t.duration || 0), 0), kind = x.kind || "Album";
      return `<li data-ri="${i}">${thumbHtml({ thumb: x.thumb, artist: x.artist, title: x.title })}
        <button class="tt rel-open" data-ropen="${i}" aria-expanded="false" title="Show songs">
          <div class="t1">${esc(x.title)}</div><div class="t2">${esc(x.artist || "")} · ${esc(kind)}</div>
          <div class="t3">${ago(x.released)} · ${played ? `${played} of ${n} played` : n === 1 ? "1 song" : `${n} songs`}${secs ? " · " + total(secs) : ""}${seen && x.first_seen > seen ? ' · <b class="new">new</b>' : ""}</div></button>
        <div class="rel-btns"><button class="ghost sm" data-rplay="${i}">Play</button><button class="ghost sm" data-radd="${i}" title="Add all its songs to the queue">Queue</button><a class="x ytm" href="${ytmAlbum(x)}" target="_blank" rel="noopener" aria-label="Open ${esc(x.title)} in YouTube Music" title="Open the full ${esc(kind.toLowerCase())} in YouTube Music">↗</a><button class="x" data-rhide="${i}" aria-label="Hide ${esc(x.title)}" title="Hide">✕</button></div>
        <ol class="rel-tracks" hidden>${x.tracks.map((t, k) => `<li><button data-rtrack="${i}:${k}" title="Play next"><span class="rt">${t.played ? "✓" : "·"} ${esc(t.title)}</span><span class="len">${len(t)}</span></button></li>`).join("")}
          <li><a class="rel-ytm" href="${ytmAlbum(x)}" target="_blank" rel="noopener">↗ Open the full ${esc(kind.toLowerCase())} in YouTube Music</a></li></ol></li>`;
    };
    $("#relMine").innerHTML = mine.map(row).join("");
    $("#relSug").innerHTML = sug.map(row).join("");
    $("#relMineBox").hidden = !mine.length; $("#relSugBox").hidden = !sug.length;
    $("#btnShuffleNew").hidden = !r.releases.length;
    $("#newDesc").textContent = !r.checked
      ? "Not checked yet. Each sync looks at your artists' albums and singles (each artist every few days); run one in Settings."
      : (mine.length ? "" : `Nothing new from your artists in the last ${r.days} days. `) +
        `Albums, EPs and singles out in the last ${r.days} days. Last checked ${new Date(r.checked * 1000).toLocaleString()}.`;
  }
  const relItems = (x) => x.tracks.map((t) => ({ ...t, manual: true, pool: x.yours ? "known_artists" : "new_artists", why: `${x.kind || "Album"}: ${x.title}`, contrib: null }));
  $("#view-new").addEventListener("click", async (e) => {
    const b = e.target.closest("button"); if (!b) return;
    const d = b.dataset;
    if (d.ropen) {
      const ol = b.closest("li").querySelector(".rel-tracks");
      ol.hidden = !ol.hidden; b.setAttribute("aria-expanded", String(!ol.hidden));
    } else if (d.rplay || d.radd) {
      const x = S.releases[+(d.rplay || d.radd)], items = relItems(x), ids = new Set(items.map((t) => t.video_id));
      S.queue = S.queue.filter((q) => !ids.has(q.video_id));
      if (d.rplay) { S.queue.unshift(...items); skipQuietly(); toast(`Playing “${x.title}”`); return; }
      let i = 0; while (i < S.queue.length && S.queue[i].manual) i++;
      S.queue.splice(i, 0, ...items); renderQueue(); persist();
      if (i === 0) prefetchNext();
      toast(`Added “${x.title}” to the queue`);
    } else if (d.rhide) {
      const x = S.releases[+d.rhide];
      await api(`releases/${encodeURIComponent(x.id)}/hide`, { hidden: true });
      toast(`Hid “${x.title}”`); loadReleases(true);
    } else if (d.rtrack) {
      const [i, k] = d.rtrack.split(":").map(Number), x = S.releases[i];
      enqueue(relItems(x)[k], true);
    }
  });
  $("#btnShuffleNew").onclick = async () => {
    if (S.dirty && !confirm("Discard your unsaved tweaks?")) return;
    selectProfile("New Releases"); S.seed = null; S.queue = []; // start over, songs you added too
    await fill(15, true);
    if (!S.queue.length) return;
    skipQuietly(); toast("Shuffling new releases");
    go("now");
  };

  // ---------------------------------------------------------------- tuning suggestions
  // Changes your last month of listening points to, for the tuning on screen. Apply tries one
  // (as an unsaved tweak: Save as… keeps it); Dismiss hides it for a month.
  async function loadSuggestions() {
    const box = $("#suggestions");
    let r;
    try { r = await api("suggestions", { profile: S.profile }); } catch { box.hidden = true; return; }
    S.suggestions = r.suggestions;
    box.hidden = !r.suggestions.length;
    box.innerHTML = `<h3>Suggestions from your listening</h3>` + r.suggestions.map((x, i) => `
      <div class="sugg"><b>${esc(x.title)}</b><p>${esc(x.detail)}</p>
        <div class="btns"><button class="primary sm" data-sapply="${i}">Apply</button><button class="ghost sm" data-sdismiss="${i}">Dismiss</button></div></div>`).join("");
  }
  $("#suggestions").addEventListener("click", async (e) => {
    const b = e.target.closest("[data-sapply],[data-sdismiss]"); if (!b) return;
    const x = S.suggestions[+(b.dataset.sapply ?? b.dataset.sdismiss)];
    api(`suggestions/${encodeURIComponent(x.id)}/dismiss`, {}).catch(() => {}); // either way, don't suggest it again soon
    if (b.dataset.sdismiss !== undefined) { b.closest(".sugg").remove(); if (!$("#suggestions .sugg")) $("#suggestions").hidden = true; return; }
    for (const [k, v] of Object.entries(x.change)) S.profile[k] = v && typeof v === "object" ? { ...S.profile[k], ...v } : v;
    S.dirty = true; store.set("profile", S.profile);
    renderTune();
    await fill(15, true);
    toast(`Applied: ${x.title}. Your queue uses it now; Save as… keeps it`);
  });

  // ---------------------------------------------------------------- stats
  let statsDays = 30;
  const pct = (x) => (x == null ? "–" : Math.round(100 * x) + "%");
  function hours(mins) { return mins < 60 ? `${mins} min` : `${Math.floor(mins / 60)} hr${mins % 60 ? ` ${mins % 60} min` : ""}`; }
  const POOL_COLOR = { library: "var(--lib)", known_artists: "var(--known)", new_artists: "var(--new)", blend: "var(--blend)", manual: "var(--ink3)" };
  async function loadStats(days = statsDays) {
    statsDays = days;
    document.querySelectorAll("#statsDays button").forEach((b) => b.classList.toggle("on", +b.dataset.days === days));
    const body = $("#statsBody");
    let s;
    try { s = await api("insights?days=" + days); } catch (e) { body.innerHTML = `<p class="desc">${esc(e.message)}</p>`; return; }
    if (!s.plays) { body.innerHTML = `<p class="desc">No plays here in this period yet. Listen for a while and come back.</p>`; return; }
    const tile = (v, l) => `<div class="stat"><b>${v}</b><span>${l}</span></div>`;
    const since = s.since_recorded ? new Date(s.since_recorded * 1000).toLocaleDateString() : null;
    body.innerHTML = `
      <div class="stats">
        ${tile(s.plays.toLocaleString(), "plays")}${tile(hours(s.minutes), "listening")}
        ${tile(pct(s.skip_rate), "skipped")}${tile(s.artists.toLocaleString(), "artists")}
        ${tile(s.new_songs.toLocaleString(), "songs heard for the first time")}${tile(s.new_artists.toLocaleString(), "artists heard for the first time")}
      </div>
      <h3>Where your songs came from</h3>
      <ul class="meters">${s.pools.map((p) => `<li>
        <div class="m-lab"><span><span class="dot" style="background:${POOL_COLOR[p.pool] || "var(--ink3)"}"></span>${esc(p.name)}</span>
          <span class="m-val">${p.plays} plays · ${pct(p.skip_rate)} skipped</span></div>
        <div class="meter" role="img" aria-label="${esc(p.name)}: ${pct(p.skip_rate)} skipped"><div style="width:${Math.round(100 * (p.skip_rate || 0))}%;background:${POOL_COLOR[p.pool] || "var(--ink3)"}"></div></div>
        ${p.keepers != null && p.pool !== "manual" ? `<div class="m-note">${p.keepers ? `You kept ${p.keepers} of the ${p.songs} songs you heard (liked or saved them)` : `${p.songs} songs heard, none kept yet`}</div>` : ""}
      </li>`).join("")}</ul>
      <p class="desc small">The bars show how often you skipped. ${since ? "" : "Plays from before this page existed are sorted by where each song came from."}</p>
      ${s.tunings.length ? `<h3>Your tunings</h3>
        <table class="tunings"><thead><tr><th>Tuning</th><th>Plays</th><th>Skipped</th></tr></thead><tbody>
        ${s.tunings.map((t) => `<tr><td>${esc(t.name)}</td><td>${t.plays}</td><td>${pct(t.skip_rate)}</td></tr>`).join("")}</tbody></table>
        <p class="desc small">Each play remembers the tuning that picked it${since ? `, since ${since}` : ""}. Compare a tuning before and after a change to see what it did.</p>` : ""}
      <h3>Top artists</h3>
      <ol class="toplist">${s.top_artists.map((a) => `<li><button class="link" data-aopen="${esc(a.id)}">${esc(a.name || "Unknown")}</button><span>${a.plays}</span></li>`).join("")}</ol>
      <h3>Top songs</h3>
      <ol class="tracks">${s.top_songs.map((t, i) => `<li>${thumbHtml(t)}<div class="tt"><div class="t1">${esc(t.title)}</div>${sub(t)}
        <div class="t3">${t.plays} ${t.plays === 1 ? "play" : "plays"}</div></div><button class="ghost sm" data-stnext="${i}">Play next</button></li>`).join("")}</ol>`;
    S.topSongs = s.top_songs;
  }
  $("#statsDays").addEventListener("click", (e) => { const b = e.target.closest("[data-days]"); if (b) loadStats(+b.dataset.days); });
  $("#statsBody").addEventListener("click", (e) => { const b = e.target.closest("[data-stnext]"); if (b) enqueue(S.topSongs[+b.dataset.stnext], true); });
  $("#btnStats").onclick = () => { go("stats", { push: true }); loadStats(); };

  // ---------------------------------------------------------------- artist pages
  // Their songs, most popular first (so the deep cuts are at the bottom), new releases and related
  // artists. The first visit to an artist Deepcut hasn't explored fetches their catalogue.
  async function openArtist(id, { push = true } = {}) {
    go("artist", { push }); // (before S.artistId changes, so Back returns to the artist you came from)
    S.artistId = id;
    const body = $("#artistBody");
    body.innerHTML = `<p class="desc">Loading…</p>`;
    let a;
    try { a = await api("artist/" + encodeURIComponent(id)); } catch (e) { body.innerHTML = `<p class="desc">${esc(e.message)}</p>`; return; }
    if (S.artistId !== id) return; // moved on meanwhile
    S.artist = a;
    const songRow = (t, i) => {
      const bits = [t.plays ? `played ${t.plays}×` : "never played"];
      if (t.artist_rank != null && t.artist_rank >= 10) bits.push(`deep cut #${t.artist_rank + 1}`);
      if (t.in_library) bits.push("in your library"); else if (t.liked) bits.push("liked");
      return `<li>${t.artist_rank != null ? `<span class="rank">${t.artist_rank + 1}</span>` : `<span class="rank">·</span>`}
        <div class="tt"><div class="t1">${esc(t.title)}</div><div class="t2">${esc(t.album || "")}${len(t) ? `${t.album ? " · " : ""}${len(t)}` : ""}</div>
        <div class="t3">${bits.join(" · ")}</div></div>
        <button class="ghost sm" data-anext="${i}">Play next</button></li>`;
    };
    const kind = (r) => r.kind || "Album";
    body.innerHTML = `
      <div class="artist-head">${thumbHtml({ thumb: a.thumb, artist: a.name, title: a.name })}
        <div><h2>${esc(a.name)}</h2><p class="desc">${a.in_library ? "In your library" : "Not in your library"} · ${a.tracks.length} ${a.tracks.length === 1 ? "song" : "songs"} here · ${a.played} played</p></div></div>
      <div class="btns">
        <button class="primary" data-aseed>◎ Session around ${esc(a.name)}</button>
        ${a.on_ytm ? `<a class="ghost" href="https://music.youtube.com/channel/${encodeURIComponent(a.id)}" target="_blank" rel="noopener">↗ YouTube Music</a>` : ""}
        <button class="ghost${a.blocked ? "" : " danger"}" data-ablock>${a.blocked ? "Unblock" : "⊘ Less of this artist"}</button>
      </div>
      ${a.blocked ? `<p class="desc">Blocked: their songs don't play. Unblock to hear them again.</p>` : ""}
      ${a.releases.length ? `<h3>New releases</h3><ul class="plain">${a.releases.map((r) => `<li><a href="${ytmAlbum(r)}" target="_blank" rel="noopener">${esc(r.title)}</a> <span class="desc">${esc(kind(r))} · ${ago(r.released)}</span></li>`).join("")}</ul>` : ""}
      <h3>Songs, most popular first</h3>
      ${a.tracks.length ? `<ol class="tracks artist-songs">${a.tracks.map(songRow).join("")}</ol>` : `<p class="desc">No songs from ${esc(a.name)} here yet. Run a full sync, or open them in YouTube Music.</p>`}
      ${a.related.length ? `<h3>Related artists</h3><div class="chips wrap">${a.related.map((r) => `<button data-aopen="${esc(r.id)}">${esc(r.name)}${r.in_library ? " · yours" : ""}</button>`).join("")}</div>` : ""}`;
  }
  $("#artistBody").addEventListener("click", async (e) => {
    const b = e.target.closest("[data-anext],[data-aseed],[data-ablock]"); if (!b) return;
    const a = S.artist;
    if (b.dataset.anext !== undefined) return enqueue(a.tracks[+b.dataset.anext], true);
    if (b.dataset.aseed !== undefined) return startSeed({ artist_id: a.id });
    if (!a.blocked && !confirm(`Stop playing ${a.name}? You can undo this here or in Settings.`)) return;
    await api(`artist/${encodeURIComponent(a.id)}/block`, { blocked: !a.blocked }, "PUT");
    if (!a.blocked) { S.queue = S.queue.filter((q) => q.artist_id !== a.id); renderQueue(); persist(); }
    toast(a.blocked ? `Unblocked ${a.name}` : `Blocked ${a.name}`);
    openArtist(a.id, { push: false });
  });

  // ---------------------------------------------------------------- blend
  // Your picks and a friend's library, in turn. Only people who switched Blend on are listed.
  $("#btnBlend").onclick = async () => {
    openSheet(`<h4>Blend with…</h4><p class="desc sheet-note">Loading…</p>`);
    let r;
    try { r = await api("blend/people"); } catch (e) { openSheet(`<h4>Blend</h4><p class="desc sheet-note">${esc(e.message)}</p>`); return; }
    openSheet(`<h4>Blend with…</h4>
      <p class="desc sheet-note">Your queue alternates between your own picks and songs from their library: their favourites, songs you haven't heard, and songs you both have.</p>
      ${r.people.map((u) => `<button class="item" data-blend="${u.id}" data-name="${esc(u.username)}">⇄ ${esc(u.username)}</button>`).join("")
        || `<p class="desc sheet-note">Nobody on this server has switched Blend on yet. Each person does it in <b>Settings → Blend</b>.</p>`}
      ${S.blend ? `<button class="item" data-blend="off">End the blend with ${esc(S.blend.name)}</button>` : ""}`);
    $("#sheetBody").onclick = async (e) => {
      const b = e.target.closest("[data-blend]"); if (!b) return;
      sheet.close();
      S.blend = b.dataset.blend === "off" ? null : { id: +b.dataset.blend, name: b.dataset.name };
      if (S.blend) S.seed = null;
      await fill(15, true);
      toast(S.blend ? `Blending with ${S.blend.name}` : "Blend ended");
    };
  };
  $("#clearBlend").onclick = () => { S.blend = null; fill(15, true); toast("Blend ended"); };
  $("#blendOk").onchange = async (e) => {
    await api("settings", { blend_ok: e.target.checked }, "PUT");
    toast(e.target.checked ? "Others on this server can now blend with your library" : "Blend with your library is off");
  };

  // ---------------------------------------------------------------- accounts
  const ROLE = { root: "Root", admin: "Admin", user: "User", guest: "Guest" };
  const ROLE_HINT = {
    admin: "Can add, edit and remove accounts",
    user: "Their own library, plays and settings",
    guest: "Like a user, but can't change their own password",
  };
  function renderAccount(st) {
    S.me = st.me;
    $("#accountStatus").innerHTML = `Signed in as <b>${esc(st.me.username)}</b> · ${ROLE[st.me.role]}`;
    $("#btnPassword").hidden = !st.me.can_change_password;
    $("#version").textContent = `Claude de Loon ${st.version}`;
    const admin = st.me.role === "root" || st.me.role === "admin";
    $("#usersCard").hidden = !admin;
    if (admin) loadUsers();
  }
  const ago2 = (ts) => {
    if (!ts) return "never signed in";
    const m = Math.floor((Date.now() / 1000 - ts) / 60);
    return m < 5 ? "active now" : m < 60 ? `seen ${m} min ago` : m < 1440 ? `seen ${Math.floor(m / 60)} h ago` : `seen ${Math.floor(m / 1440)} days ago`;
  };
  async function loadUsers() {
    let r; try { r = await api("users"); } catch { return; }
    S.users = r.users;
    $("#users").innerHTML = r.users.map((u, i) => `<li><button class="user-row" data-user="${i}">
      <span class="u-name">${esc(u.username)}${u.id === S.me.id ? " (you)" : ""}</span>
      <span class="u-role ${u.role}">${ROLE[u.role]}</span>
      <span class="u-meta">${u.disabled ? "<b>Disabled</b> · " : ""}${u.connected ? "YouTube Music connected" : "not connected yet"} · ${ago2(u.last_seen)}</span>
    </button></li>`).join("");
  }
  const roleOptions = (cur) => ["admin", "user", "guest"].map((k) => `<option value="${k}" ${k === cur ? "selected" : ""}>${ROLE[k]}: ${ROLE_HINT[k]}</option>`).join("");
  function randomPassword() {
    const a = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789", b = new Uint32Array(14);
    crypto.getRandomValues(b);
    return Array.from(b, (x) => a[x % a.length]).join("");
  }
  $("#btnAddUser").onclick = () => {
    openSheet(`<h4>Add an account</h4>
      <p class="desc sheet-note">Give them the username and password. They sign in, connect their own YouTube Music account in Settings, and can change the password.</p>
      <div class="sheet-form">
        <label class="lab-sm" for="nuName">Username</label><input id="nuName" type="text" maxlength="32" autocomplete="off" autocapitalize="none">
        <label class="lab-sm" for="nuPw">Password (8+ characters)</label>
        <div class="pw-row"><input id="nuPw" type="text" autocomplete="off" value="${randomPassword()}"><button class="ghost sm" data-act="gen" type="button">New</button></div>
        <label class="lab-sm" for="nuRole">Account type</label><select id="nuRole">${roleOptions("user")}</select>
        <div class="btns"><button class="primary" data-act="add">Add account</button></div>
      </div>`);
    $("#nuName").focus();
    $("#sheetBody").onclick = async (e) => {
      const b = e.target.closest("[data-act]"); if (!b) return;
      if (b.dataset.act === "gen") { $("#nuPw").value = randomPassword(); return; }
      const name = $("#nuName").value.trim(), pw = $("#nuPw").value;
      try { await api("users", { username: name, password: pw, role: $("#nuRole").value }); }
      catch (err) { return toast(err.message); }
      const copied = await copyText(`Claude de Loon: ${location.origin}${location.pathname}\nUsername: ${name}\nPassword: ${pw}`);
      sheet.close(); loadUsers();
      toast(copied ? `Added ${name}. Their sign-in details are copied, ready to send.` : `Added ${name}`);
    };
  };
  $("#users").addEventListener("click", (e) => {
    const b = e.target.closest("[data-user]"); if (!b) return;
    const u = S.users[+b.dataset.user], self = u.id === S.me.id, isRoot = u.role === "root";
    const canEdit = !isRoot || S.me.role === "root";
    const canDelete = !self && !isRoot && (u.role !== "admin" || S.me.role === "root");
    if (!canEdit) return toast("Only the root account can change the root account.");
    openSheet(`<h4>${esc(u.username)} · ${ROLE[u.role]}</h4>
      <div class="sheet-form">
        <label class="lab-sm" for="euName">Username</label><input id="euName" type="text" maxlength="32" value="${esc(u.username)}" autocapitalize="none">
        ${isRoot || self ? "" : `<label class="lab-sm" for="euRole">Account type</label><select id="euRole">${roleOptions(u.role)}</select>`}
        <label class="lab-sm" for="euPw">${self ? "New password" : "Reset password"} (leave empty to keep it)</label>
        <div class="pw-row"><input id="euPw" type="text" autocomplete="off" placeholder="New password"><button class="ghost sm" data-act="gen" type="button">New</button></div>
        ${isRoot || self ? "" : `<label class="toggle"><input type="checkbox" id="euOff" ${u.disabled ? "checked" : ""}><span>Disabled: keep the account, but it can't sign in</span></label>`}
        <div class="btns"><button class="primary" data-act="save">Save</button>${canDelete ? `<button class="ghost danger" data-act="del">Delete account…</button>` : ""}</div>
      </div>`);
    $("#sheetBody").onclick = async (e) => {
      const b2 = e.target.closest("[data-act]"); if (!b2) return;
      const act = b2.dataset.act;
      if (act === "gen") { $("#euPw").value = randomPassword(); return; }
      if (act === "del") {
        if (!confirm(`Delete ${u.username} and their data on this server?\n\nTheir plays, thumbs, tunings and settings here are deleted for good. Their YouTube Music account isn't touched.`)) return;
        try { await api("users/" + u.id, null, "DELETE"); } catch (err) { return toast(err.message); }
        sheet.close(); loadUsers(); toast(`Deleted ${u.username}`); return;
      }
      const body = {};
      const name = $("#euName").value.trim(); if (name !== u.username) body.username = name;
      if ($("#euRole") && $("#euRole").value !== u.role) body.role = $("#euRole").value;
      if ($("#euOff") && $("#euOff").checked !== u.disabled) body.disabled = $("#euOff").checked;
      if ($("#euPw").value) body.password = $("#euPw").value;
      if (!Object.keys(body).length) { sheet.close(); return; }
      try { await api("users/" + u.id, body, "PUT"); } catch (err) { return toast(err.message); }
      if (body.password && !self) await copyText(`Username: ${name}\nNew password: ${body.password}`);
      sheet.close(); loadUsers();
      toast(body.password && !self ? `Saved. The new password is copied, ready to send.` : "Saved");
      if (self) refreshSettings();
    };
  });
  $("#btnPassword").onclick = () => {
    openSheet(`<h4>Change your password</h4>
      <div class="sheet-form">
        <label class="lab-sm" for="pwCur">Current password</label><input id="pwCur" type="password" autocomplete="current-password">
        <label class="lab-sm" for="pwNew">New password (8+ characters)</label><input id="pwNew" type="password" autocomplete="new-password">
        <label class="lab-sm" for="pwNew2">New password again</label><input id="pwNew2" type="password" autocomplete="new-password">
        <p class="desc">You'll stay signed in here, and be signed out everywhere else.</p>
        <div class="btns"><button class="primary" data-act="save">Change password</button></div>
      </div>`);
    $("#pwCur").focus();
    $("#sheetBody").onclick = async (e) => {
      if (!e.target.closest('[data-act="save"]')) return;
      if ($("#pwNew").value !== $("#pwNew2").value) return toast("The new passwords don't match");
      try {
        const r = await api("me/password", { current: $("#pwCur").value, new: $("#pwNew").value });
        S.streamKey = r.stream_key; sheet.close(); toast("Password changed");
      } catch (err) { toast(err.message); }
    };
  };
  $("#btnSignOut").onclick = async () => {
    if (S.current) persist();
    audio.pause(); standby.pause();
    await fetch("logout", { method: "POST" }).catch(() => {});
    location.href = "./";
  };

  // ---------------------------------------------------------------- settings
  let pollT;
  async function refreshSettings() {
    const st = await api("status");
    S.settings = st.settings; S.streamKey = st.stream_key || "";
    const c = st.counts;
    renderAccount(st);
    $("#connStatus").innerHTML = st.demo ? "Demo mode — a made-up account so you can try things out."
      : st.sync_via === "cookies" ? "Connected through your cookies file."
      : st.connected ? "Connected." : "Not connected yet.";
    $("#setupBox").open = !st.connected;
    renderCookies(st.cookies || {});
    const sy = st.sync;
    $("#syncStatus").textContent = sy.running ? `Syncing: ${sy.stage}…`
      : sy.error ? `Last sync failed: ${sy.error}`
      : sy.last ? `Last synced ${new Date(sy.last * 1000).toLocaleString()} · ${(c.lib || 0).toLocaleString()} library songs${c.uploads ? ` (${c.uploads.toLocaleString()} uploaded)` : ""}, ${(c.total || 0).toLocaleString()} known songs, ${c.artists || 0} artists`
      : "Never synced.";
    $("#btnSync").disabled = $("#btnSyncLib").disabled = sy.running;
    const ss = $("#syncSettings"); ss.innerHTML = "";
    for (const [k, [lab, hint]] of Object.entries(SYNC_SETTINGS)) {
      const d = document.createElement("label"); d.className = "num";
      d.innerHTML = `<span>${lab}<small class="hint">${hint}</small></span><input type="number" min="0" value="${st.settings[k]}">`;
      d.querySelector("input").onchange = (e) => api("settings", { [k]: +e.target.value }, "PUT");
      ss.appendChild(d);
    }
    const aiLab = "Hide songs YouTube labels as AI-generated" + (st.counts.ai_hidden ? ` (${st.counts.ai_hidden.toLocaleString()} hidden so far)` : "");
    for (const [k, lab] of [["auto_sync", "Sync automatically: your library daily, everything weekly"], ["hide_ai", aiLab], ["sync_ratings", "Thumbs up/down also likes/dislikes in YouTube Music"], ["report_history", "Add plays to my YouTube Music history"]]) {
      const d = document.createElement("label"); d.className = "toggle";
      d.innerHTML = `<input type="checkbox" ${st.settings[k] ? "checked" : ""}><span>${lab}</span>`;
      d.querySelector("input").onchange = async (e) => {
        await api("settings", { [k]: e.target.checked }, "PUT");
        if (k === "hide_ai") fill(15, true); // re-pick what's queued so the change applies now
      };
      ss.appendChild(d);
    }
    renderPlaybackSettings(st.settings);
    $("#blendOk").checked = !!st.settings.blend_ok;
    const s = await api("stats");
    const pct = s.library ? Math.round((100 * s.never_played) / s.library) : 0;
    $("#stats").innerHTML = `
      <div class="stat"><b>${s.library.toLocaleString()}</b><span>songs in library</span></div>
      <div class="stat"><b>${pct}%</b><span>never played (${s.never_played.toLocaleString()})</span></div>
      <div class="stat"><b>${s.plays_30d}</b><span>plays here, last 30 days</span></div>
      <div class="stat"><b>${s.top_artists_30d.length}</b><span>artists, last 30 days</span></div>
      <div class="wide">${s.top_artists_30d.length ? "Most played lately: " + s.top_artists_30d.map((a) => `${esc(a.name)} (${a.n})`).join(", ") : ""}</div>`;
    $("#blocked").innerHTML = s.blocked.length ? s.blocked.map((a) => `<button class="ghost sm" data-unblock="${esc(a.id)}">${esc(a.name || a.id)} ✕</button>`).join(" ") : "None";
    const [fd, sz] = await Promise.all([api("finds"), api("snoozed")]);
    S.finds = fd.tracks;
    $("#finds").innerHTML = fd.tracks.slice(0, 50).map((t, i) => `<li>${thumbHtml(t)}
      <div class="tt"><div class="t1">${esc(t.title)}</div>${sub(t)}
      <div class="t3">${FOUND_VIA[t.source] || ""} · first played ${new Date(t.first_played * 1000).toLocaleDateString()}</div></div>
      <button class="ghost sm" data-findnext="${i}">Play next</button></li>`).join("")
      + (fd.tracks.length > 50 ? `<p class="desc">…and ${fd.tracks.length - 50} more.</p>` : "")
      || `<p class="desc">None yet. Like or save a song Deepcut found for you and it'll show up here.</p>`;
    $("#btnFindsPlaylist").hidden = !fd.tracks.length;
    $("#snoozed").innerHTML = sz.tracks.length
      ? sz.tracks.map((t) => `<button class="ghost sm" data-wake="${esc(t.video_id)}" title="Snoozed until ${new Date(t.snoozed_until * 1000).toLocaleDateString()}">${esc(t.title)}${t.artist ? " · " + esc(t.artist) : ""} ✕</button>`).join(" ")
      : "None";
    clearTimeout(pollT);
    if (sy.running) pollT = setTimeout(refreshSettings, 2000);
  }
  const FOUND_VIA = { artist: "From your artists' catalogues", related: "From a related artist", radio: "From YT Music radio", release: "From a new release", blend: "From a Blend" };
  function renderPlaybackSettings(st) {
    const pb = $("#playbackSettings"); pb.innerHTML = "";
    const norm = document.createElement("label"); norm.className = "toggle";
    norm.innerHTML = `<input type="checkbox" ${st.normalize_volume ? "checked" : ""} ${volWorks ? "" : "disabled"}>
      <span>Even out loudness: turn loud songs down to YouTube's target level${volWorks ? "" : " (not available on iPhone and iPad)"}</span>`;
    norm.querySelector("input").onchange = async (e) => {
      await api("settings", { normalize_volume: e.target.checked }, "PUT");
      S.settings.normalize_volume = e.target.checked; applyVolume();
    };
    pb.appendChild(norm);
    const cf = document.createElement("label"); cf.className = "num";
    cf.innerHTML = `<span>Crossfade (seconds)<small class="hint">${volWorks
      ? "0 = gapless, songs follow on with no gap. Higher = songs overlap and fade into each other for longer"
      : "Not available on iPhone and iPad, which don't let web pages change the volume"}</small></span>
      <input type="number" min="0" max="12" value="${st.crossfade}" ${volWorks ? "" : "disabled"}>`;
    cf.querySelector("input").onchange = async (e) => {
      const v = Math.max(0, Math.min(12, Math.round(+e.target.value || 0)));
      e.target.value = v;
      await api("settings", { crossfade: v }, "PUT");
      S.settings.crossfade = v;
    };
    pb.appendChild(cf);
    const buf = document.createElement("label"); buf.className = "toggle";
    buf.innerHTML = `<input type="checkbox" ${st.buffer_ahead ? "checked" : ""}>
      <span>Download the next two songs ahead, so music keeps playing through tunnels and dead spots (uses a little more data when you skip)</span>`;
    buf.querySelector("input").onchange = async (e) => {
      await api("settings", { buffer_ahead: e.target.checked }, "PUT");
      S.settings.buffer_ahead = e.target.checked;
      if (e.target.checked) bufferAhead(); else dropBuffers();
    };
    pb.appendChild(buf);
    if (tapeCan) { // iPhone and iPad: this device only
      const lock = document.createElement("label"); lock.className = "toggle";
      lock.innerHTML = `<input type="checkbox" ${store.get("lockstream", true) ? "checked" : ""}>
        <span>Keep playing when the phone is locked: each song follows straight on from the last, so the next one starts without opening the app. It steps aside by itself while you use AirPlay${tape.dead ? " (off for now: this device couldn't play a song this way)" : ""}</span>`;
      lock.querySelector("input").onchange = (e) => {
        store.set("lockstream", e.target.checked);
        if (e.target.checked) tape.dead = false;
        if (S.current && loadedNow()) { // switch now, from the same spot
          const at = pos(), was = !audio.paused;
          if (!e.target.checked) tapeDetach();
          play(S.current, { at, autoplay: was });
        }
      };
      pb.appendChild(lock);
    }
  }
  $("#finds").addEventListener("click", (e) => {
    const b = e.target.closest("[data-findnext]"); if (!b) return;
    enqueue(S.finds[+b.dataset.findnext], true);
  });
  $("#btnFindsPlaylist").onclick = () => playlistPicker(`${S.finds.length} finds`, S.finds.map((t) => t.video_id));
  $("#snoozed").addEventListener("click", async (e) => {
    const b = e.target.closest("[data-wake]"); if (!b) return;
    await api("snooze", { video_id: b.dataset.wake, days: 0 });
    toast("Unsnoozed"); refreshSettings();
  });
  $("#blocked").addEventListener("click", async (e) => {
    const b = e.target.closest("[data-unblock]"); if (!b) return;
    await api(`artist/${encodeURIComponent(b.dataset.unblock)}/block`, { blocked: false }, "PUT");
    refreshSettings();
  });
  $("#btnConnect").onclick = async () => {
    try { const r = await api("setup", { headers: $("#headers").value }); $("#headers").value = ""; toast(`Connected${r.account ? " as " + r.account : ""} — starting a sync`); await api("sync", { full: true }); refreshSettings(); }
    catch (e) { toast(e.message); }
  };
  // cookies.txt: read in the browser, sent once to the server, never shown or sent back.
  const when = (ts) => new Date(ts * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  const COOKIE_PROBLEM = {
    rejected: "YouTube stopped accepting your cookies",
    bot: "YouTube asked to confirm you're not a bot, even with your cookies",
  };
  function renderCookies(c) {
    const p = c.present && c.problem;
    $("#cookieState").textContent = !c.present ? "· none" : p ? "· stopped working" : "· added";
    $("#cookieState").classList.toggle("bad", !!p);
    $("#cookieProblem").hidden = !p;
    if (p) {
      $("#cookieProblem").textContent = `${COOKIE_PROBLEM[p.reason] || "Your cookies stopped working"} (${when(p.at)}). ` +
        (p.reason === "bot" ? "A fresh file may help. If it keeps happening, YouTube is limiting your server for now."
          : "Export a fresh file the same way, then use Replace below.");
      $("#cookieBox").open = true;
    }
    // "refreshed": yt-dlp saves YouTube's renewed cookies back into the file as songs play.
    const fresh = c.refreshed && (!c.added || c.refreshed - c.added > 60) ? `last refreshed ${when(c.refreshed)}` : "";
    const parts = [c.added ? `Added ${when(c.added)}` : "", fresh, c.count ? (c.count === 1 ? "1 cookie" : `${c.count} cookies`) : ""].filter(Boolean).join(" · ");
    $("#cookieStatus").textContent = !c.present ? "" : parts.charAt(0).toUpperCase() + parts.slice(1) + ". Used for your uploads, and when YouTube won't play a song without a sign-in.";
    $("#cookieStatus").hidden = !c.present;
    $("#btnCookieAdd").textContent = c.present ? "Replace cookies.txt…" : "Add cookies.txt…";
    $("#btnCookieRemove").hidden = !c.present;
  }
  function warnCookies(c) { // once per problem, so it's noticed without opening Settings
    const p = c && c.present && c.problem;
    if (!p || store.get("cookieWarned", 0) >= p.at) return;
    store.set("cookieWarned", p.at);
    toast("Your cookies.txt stopped working. See Settings → YouTube Music");
  }
  $("#btnCookieAdd").onclick = () => $("#cookieFile").click();
  $("#cookieFile").onchange = async (e) => {
    const f = e.target.files[0]; e.target.value = ""; // so picking the same file again still works
    if (!f) return;
    if (f.size > 512 * 1024) return toast("That file is too big to be a cookies.txt");
    try {
      const r = await api("cookies", { text: await f.text() });
      renderCookies(r.cookies); toast("Cookies added");
    } catch (err) { toast(err.message); }
  };
  $("#btnCookieRemove").onclick = async () => {
    if (!confirm("Remove your cookies.txt from the server? Your uploads won't play until you add one again (or paste fresh headers).")) return;
    try { const r = await api("cookies", null, "DELETE"); renderCookies(r.cookies); toast("Cookies removed"); }
    catch (err) { toast(err.message); }
  };
  $("#btnSync").onclick = async () => { await api("sync", { full: true }); refreshSettings(); };
  $("#btnSyncLib").onclick = async () => { await api("sync", { full: false }); refreshSettings(); };

  // ---------------------------------------------------------------- continue on another device
  // Every change is also saved on the server. When this device is idle and another one has moved on
  // since, take over its queue and position.
  async function adoptRemoteSession() {
    try {
      const r = await api("session");
      const local = store.get("session", null) || {};
      if (!r.saved || r.device === device || r.saved <= (local.updated || 0) + 5 || !audio.paused) return;
      if (!r.current && !(r.queue || []).length) return;
      S.queue = r.queue || []; S.history = r.history || []; S.current = r.current || null; S.seed = r.seed || null; S.blend = r.blend || null;
      S.resumeAt = r.position || 0;
      store.set("session", { ...r, updated: r.saved, device });
      renderNow(); renderQueue();
      toast("Picked up where you left off on your other device");
    } catch {}
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") { if (audio.paused) adoptRemoteSession(); loadReleases($("#view-new").classList.contains("active")); }
    else if (S.current) persist(); // leaving the tab: save where we are
  });

  // ---------------------------------------------------------------- cast
  // Chrome's Remote Playback (Chromecast and similar) or Safari's AirPlay picker. The button only
  // appears when the browser finds a device. While casting, songs play on one element (no crossfade).
  const castSeen = new Set();
  const showCast = () => { $("#btnCast").hidden = !castSeen.size; };
  for (const el of [$("#audio"), $("#audio2")]) {
    if (el.remote && el.remote.watchAvailability) {
      el.remote.watchAvailability((a) => { a ? castSeen.add(el) : castSeen.delete(el); showCast(); }).catch(() => {});
      el.remote.addEventListener("connect", () => { S.casting = true; endFade(); $("#btnCast").classList.add("on"); });
      el.remote.addEventListener("disconnect", () => { S.casting = false; $("#btnCast").classList.remove("on"); });
    } else if (window.WebKitPlaybackTargetAvailabilityEvent) {
      el.addEventListener("webkitplaybacktargetavailabilitychanged", (e) => {
        // the tape turns AirPlay off, so Safari stops looking for speakers: keep the button meanwhile
        if (e.availability === "available") castSeen.add(el); else if (!tape.on) castSeen.delete(el);
        showCast();
      });
      el.addEventListener("webkitcurrentplaybacktargetiswirelesschanged", () => {
        if (el !== audio) return;
        S.casting = !!el.webkitCurrentPlaybackTargetIsWireless; $("#btnCast").classList.toggle("on", S.casting);
        if (S.casting) { clearTimeout(airplayT); if (tape.on) { tape.airplay = true; tapeLeave(); } }
        else if (tape.airplay) backToTape(); // back on the iPhone's speaker, AirPods or the car
      });
    }
  }
  // AirPlay needs the usual player, so the tape steps aside while it's in use and comes back by
  // itself afterwards, from the same spot. Switching players while locked could stop the music,
  // so if the app isn't on screen it waits until it is.
  let airplayT = 0;
  function backToTape() {
    clearTimeout(airplayT); tape.airplay = false;
    if (!tapeWanted() || tape.on || !loadedNow()) return;
    if (document.visibilityState !== "visible") { tape.backPending = true; return; }
    tape.backPending = false;
    play(S.current, { at: pos(), autoplay: !audio.paused });
  }
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && tape.backPending) backToTape(); });
  $("#btnCast").onclick = () => {
    if (!audio.getAttribute("src")) return toast("Start a song first, then pick a device");
    if (tape.on) { // switch to the usual player for the picker, carrying on from here
      tape.airplay = true; tapeLeave();
      // picked the iPhone itself (or nothing): no AirPlay started, so come back
      clearTimeout(airplayT); airplayT = setTimeout(() => { if (!S.casting) backToTape(); }, 20000);
    }
    if (audio.remote && audio.remote.prompt) {
      audio.remote.prompt().catch((e) => { if (e.name !== "AbortError" && e.name !== "NotAllowedError") toast("Couldn't start casting: " + e.message); });
    } else if (audio.webkitShowPlaybackTargetPicker) audio.webkitShowPlaybackTargetPicker();
  };

  // ---------------------------------------------------------------- boot
  (async function boot() {
    try {
      const me = await api("me");
      S.me = me; ns = me.id === 1 ? "dc:" : `dc:u${me.id}:`;
      await loadProfiles();
      const saved = store.get("profile", null);
      const base = saved && S.profiles.find((p) => p.name === saved.name);
      if (base) { // fill in anything added since this copy was saved (e.g. a new weight)
        S.profile = { ...base, ...saved, mix: { ...base.mix, ...saved.mix }, weights: { ...base.weights, ...saved.weights } };
        $("#profileChip").textContent = saved.name;
      }
      else selectProfile(S.active);
      const sess = store.get("session", null);
      if (sess) { S.queue = sess.queue || []; S.history = sess.history || []; S.current = sess.current; S.seed = sess.seed; S.blend = sess.blend || null; S.resumeAt = sess.position || 0; }
      renderNow(); renderQueue(); renderSleep();
      openSharedLink(); // works before your account is connected, too
      const st = await api("status");
      S.settings = st.settings; S.streamKey = st.stream_key || "";
      applyVolume(); warnCookies(st.cookies);
      await adoptRemoteSession();
      if (!st.connected) { go("settings"); return; }
      if (!st.counts.total && !st.sync.running) { toast("First sync — pulling your library…"); await api("sync", { full: true }); go("settings"); return; }
      fill();
      loadReleases();
    } catch (e) { toast(e.message); }
  })();
})();
