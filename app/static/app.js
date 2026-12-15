/* Deepcut player UI — vanilla JS, no build step. All URLs are relative so it works under a sub-path. */
(() => {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const audio = $("#audio");

  const FEATURES = {
    staleness: ["Unheard lately", "Songs you haven't heard in ages rise", 0, 3],
    rarity: ["Few plays", "Never/rarely played songs rise", 0, 3],
    depth: ["Deep cut", "Songs far down the artist's popularity list rise (negative = favour hits)", -2, 3],
    liked: ["Liked", "Songs you've liked or thumbed up rise", 0, 3],
    artist_fatigue: ["Artist fatigue", "Penalty for artists you've played a lot lately", 0, 3],
    skips: ["Skip penalty", "Penalty for songs you tend to skip", 0, 3],
    closeness: ["Near the seed", "In a session, how strongly to stay near the seed", 0, 3],
  };
  const POOLS = {
    library: ["Your library", "Songs you saved or liked", "var(--lib)"],
    known_artists: ["Your artists, unsaved", "Catalogue tracks by artists you already have", "var(--known)"],
    new_artists: ["New artists", "Related artists and radio finds you've never saved", "var(--new)"],
  };
  const FEEL = {
    temperature: ["Adventure", "0 = always the top-scored song · 1 = loose and surprising", 0, 1, 0.05],
    artist_spacing: ["Artist spacing", "Songs before the same artist can repeat", 0, 10, 1],
    cooldown_hours: ["Repeat cooldown (hours)", "Don't replay a song within this window", 0, 336, 6],
    staleness_days: ["'Stale' after (days)", "How long until a song counts as fully forgotten", 5, 365, 5],
    fatigue_days: ["Fatigue window (days)", "How far back artist fatigue looks", 1, 60, 1],
  };
  const SYNC_SETTINGS = {
    expand_artists: "Library artists to explore",
    catalog_depth: "Songs per artist catalogue",
    related_per_artist: "Related artists per artist",
    radio_seeds: "Radio seeds per sync",
  };

  // ---------------------------------------------------------------- state
  const S = {
    profiles: [], profile: null, active: null,
    queue: [], history: [], current: null, seed: null,
    started: 0, dirty: false, loadingQueue: false,
  };
  const store = {
    get(k, d) { try { const v = localStorage.getItem("dc:" + k); return v ? JSON.parse(v) : d; } catch { return d; } },
    set(k, v) { try { localStorage.setItem("dc:" + k, JSON.stringify(v)); } catch {} },
  };
  const persist = () => store.set("session", { queue: S.queue, history: S.history.slice(-50), current: S.current, seed: S.seed });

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
  function go(name) {
    document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + name));
    document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("on", b.dataset.go === name));
    if (name === "settings") refreshSettings();
    if (name === "tune") renderTune();
    window.scrollTo(0, 0);
  }
  document.querySelectorAll("[data-go]").forEach((b) => b.addEventListener("click", () => go(b.dataset.go)));

  // ---------------------------------------------------------------- queue
  function recentArtists() {
    const n = (S.profile && S.profile.artist_spacing) || 4;
    return [...S.history.map((t) => t.artist_id), S.current && S.current.artist_id, ...S.queue.map((t) => t.artist_id)].filter(Boolean).slice(-n);
  }
  async function fill(min = 6, replace = false) {
    if (S.loadingQueue || (!replace && S.queue.length >= min)) return;
    S.loadingQueue = true;
    try {
      if (replace) S.queue = [];
      const exclude = [...S.queue, ...S.history.slice(-100), S.current].filter(Boolean).map((t) => t.video_id);
      const r = await api("queue", { profile: S.profile, n: 15, exclude, recent_artists: recentArtists(), seed: S.seed });
      S.queue.push(...r.queue);
      if (!r.queue.length && !S.queue.length) toast(S.seed ? "Nothing left near this seed — try ending the session" : "Nothing to play yet — run a sync in Settings");
      renderQueue(); persist();
    } catch (e) { toast("Queue: " + e.message); }
    finally { S.loadingQueue = false; }
  }

  function renderQueue() {
    $("#queue").innerHTML = S.queue.map((t, i) => `
      <li data-i="${i}">${thumbHtml(t)}
        <div class="tt"><div class="t1">${esc(t.title)}</div><div class="t2">${esc(t.artist)}</div>
        <div class="t3"><span class="dot ${t.pool}"></span>${esc(t.why)}</div></div>
        <button class="x" data-rm="${i}" aria-label="Remove">✕</button></li>`).join("") || `<p class="desc">Queue is empty.</p>`;
    $("#history").innerHTML = S.history.slice(-15).reverse().map((t) => `
      <li>${thumbHtml(t)}<div class="tt"><div class="t1">${esc(t.title)}</div><div class="t2">${esc(t.artist)}</div></div><span></span></li>`).join("");
    const sb = $("#seedBanner");
    sb.classList.toggle("hidden", !S.seed);
    if (S.seed) sb.querySelector("span").textContent = "Session around " + (S.seed.label || "seed");
  }
  $("#queue").addEventListener("click", (e) => {
    const rm = e.target.closest("[data-rm]");
    if (rm) { S.queue.splice(+rm.dataset.rm, 1); renderQueue(); persist(); fill(); return; }
    const li = e.target.closest("li[data-i]");
    if (li) { const [t] = S.queue.splice(+li.dataset.i, 1); finish(true); play(t); }
  });
  $("#btnReroll").onclick = () => fill(15, true);

  // ---------------------------------------------------------------- playback
  function play(t) {
    if (!t) return;
    S.current = t; S.started = Date.now();
    audio.src = "api/stream/" + encodeURIComponent(t.video_id);
    audio.play().catch(() => {});
    renderNow(); renderQueue(); persist();
    fill().then(prefetchNext, prefetchNext);
  }
  function prefetchNext() {
    const n = S.queue[0];
    if (n) api("prefetch/" + encodeURIComponent(n.video_id), {}).catch(() => {});
  }
  function finish(skippedByUser) {
    const t = S.current;
    if (!t) return;
    const listened = audio.currentTime || 0;
    const dur = audio.duration && isFinite(audio.duration) ? audio.duration : t.duration || 0;
    const skipped = skippedByUser && dur > 0 && listened < dur * 0.5;
    api("event", { video_id: t.video_id, listened, duration: dur, skipped }).catch(() => {});
    S.history.push(t);
    S.current = null;
  }
  async function next(byUser = true) {
    finish(byUser);
    if (!S.queue.length) await fill(1);
    play(S.queue.shift());
  }
  function prev() {
    if (audio.currentTime > 5 || !S.history.length) { audio.currentTime = 0; return; }
    if (S.current) S.queue.unshift(S.current);
    S.current = null;
    play(S.history.pop());
  }

  function renderNow() {
    const t = S.current;
    $("#title").textContent = t ? t.title : "Nothing playing";
    $("#artist").textContent = t ? [t.artist, t.album].filter(Boolean).join(" · ") : "Press play to start your first queue";
    $("#why").textContent = t ? t.why : "";
    artStyle(t, $("#art"));
    $("#btnUp").classList.toggle("on", !!t && (t.rating > 0 || !!t.liked));
    $("#btnDown").classList.toggle("on", !!t && t.rating < 0);
    const bars = $("#scoreBars");
    if (t && t.contrib) {
      const max = Math.max(1, ...Object.values(t.contrib).map(Math.abs));
      bars.innerHTML = Object.entries(t.contrib).filter(([k, v]) => v !== 0 || k !== "closeness").map(([k, v]) => `
        <div class="bar"><span>${FEATURES[k][0]}</span><div class="track"><div class="fill ${v < 0 ? "neg" : ""}" style="left:${v < 0 ? 50 - (50 * -v) / max : 50}%;width:${(50 * Math.abs(v)) / max}%"></div></div><b>${v > 0 ? "+" : ""}${v.toFixed(2)}</b></div>`).join("") +
        `<p class="desc">Pool: ${POOLS[t.pool][0]} · total score ${t.score.toFixed(2)}</p>`;
    } else bars.innerHTML = "";
    if ("mediaSession" in navigator && t) {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: t.title, artist: t.artist || "", album: t.album || "",
        artwork: t.thumb ? [{ src: big(t.thumb), sizes: "600x600", type: "image/jpeg" }] : [],
      });
    }
  }

  audio.addEventListener("play", () => document.body.classList.add("playing"));
  audio.addEventListener("pause", () => document.body.classList.remove("playing"));
  audio.addEventListener("ended", () => next(false));
  audio.addEventListener("error", () => {
    if (!S.current) return;
    toast(`Couldn't play “${S.current.title}” — skipping`);
    const t = S.current; S.current = null;
    setTimeout(() => { if (!S.current) { S.history.push(t); play(S.queue.shift()); } }, 1200);
  });
  let seeking = false;
  const seek = $("#seek");
  audio.addEventListener("timeupdate", () => {
    const d = audio.duration && isFinite(audio.duration) ? audio.duration : (S.current && S.current.duration) || 0;
    $("#tCur").textContent = fmt(audio.currentTime);
    $("#tDur").textContent = fmt(d);
    if (!seeking && d) { seek.value = (1000 * audio.currentTime) / d; seek.style.setProperty("--p", seek.value / 10 + "%"); }
    if ("mediaSession" in navigator && d && navigator.mediaSession.setPositionState) {
      try { navigator.mediaSession.setPositionState({ duration: d, position: Math.min(audio.currentTime, d), playbackRate: 1 }); } catch {}
    }
  });
  seek.addEventListener("input", () => { seeking = true; seek.style.setProperty("--p", seek.value / 10 + "%"); });
  seek.addEventListener("change", () => { const d = audio.duration; if (d) audio.currentTime = (seek.value / 1000) * d; seeking = false; });

  $("#btnPlay").onclick = async () => {
    if (!S.current) { await fill(1); return play(S.queue.shift()); }
    if (audio.paused) {
      if (!audio.src) play(S.current); else audio.play();
    } else audio.pause();
  };
  $("#btnNext").onclick = () => next(true);
  $("#btnPrev").onclick = prev;
  if ("mediaSession" in navigator) {
    const ms = navigator.mediaSession;
    ms.setActionHandler("play", () => audio.play());
    ms.setActionHandler("pause", () => audio.pause());
    ms.setActionHandler("nexttrack", () => next(true));
    ms.setActionHandler("previoustrack", prev);
    try { ms.setActionHandler("seekto", (e) => { audio.currentTime = e.seekTime; }); } catch {}
  }

  async function rate(r) {
    const t = S.current; if (!t) return;
    const nr = t.rating === r ? 0 : r;
    await api("rate", { video_id: t.video_id, rating: nr });
    t.rating = nr; if (nr > 0) t.liked = 1;
    renderNow();
    if (nr < 0) { toast("Won't play that again"); next(true); }
    else if (nr > 0) toast("Liked");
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
      S.seed = await api("seed", body);
      await fill(15, true); go("queue");
    } catch (e) { toast(e.message); }
  }
  $("#btnSeed").onclick = () => S.current && startSeed({ video_id: S.current.video_id });
  $("#clearSeed").onclick = () => { S.seed = null; fill(15, true); };

  // search → seed
  let qT;
  $("#q").addEventListener("input", (e) => {
    clearTimeout(qT);
    const v = e.target.value.trim();
    if (v.length < 2) { $("#results").innerHTML = ""; return; }
    qT = setTimeout(async () => {
      const r = await api("search?q=" + encodeURIComponent(v));
      $("#results").innerHTML =
        r.artists.map((a) => `<button data-artist="${esc(a.id)}">◎ ${esc(a.name)}<small>artist${a.in_library ? " · yours" : ""}</small></button>`).join("") +
        r.tracks.map((t) => `<button data-track="${esc(t.video_id)}">${esc(t.title)}<small>${esc(t.artist)}${t.in_library ? " · in library" : ""}</small></button>`).join("");
    }, 200);
  });
  $("#results").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    $("#results").innerHTML = ""; $("#q").value = "";
    startSeed(b.dataset.artist ? { artist_id: b.dataset.artist } : { video_id: b.dataset.track });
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
    $("#btnDelete").classList.toggle("hidden", !(S.profiles.find((x) => x.name === p.name) || {}).custom);
    $("#profileChip").textContent = p.name + (S.dirty ? " •" : "");
    api("queue", { profile: p, n: 0 }).then((r) => {
      $("#poolSizes").textContent = Object.entries(r.pools).map(([k, v]) => `${POOLS[k][0]}: ${v.toLocaleString()}`).join(" · ");
    }).catch(() => {});
  }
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
      <div class="t2">${esc(t.artist)}</div><div class="t3"><span class="dot ${t.pool}"></span>${esc(t.why)}</div></div><span class="sc">${t.score.toFixed(2)}</span></li>`).join("");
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
  async function loadProfiles() {
    const r = await api("profiles");
    S.profiles = r.profiles; S.active = r.active;
  }

  // ---------------------------------------------------------------- settings
  let pollT;
  async function refreshSettings() {
    const st = await api("status");
    const c = st.counts;
    $("#connStatus").innerHTML = st.demo ? "Demo mode — a made-up account so you can try things out."
      : st.connected ? "Connected." : "Not connected yet.";
    $("#setupBox").open = !st.connected;
    const sy = st.sync;
    $("#syncStatus").textContent = sy.running ? `Syncing: ${sy.stage}…`
      : sy.error ? `Last sync failed: ${sy.error}`
      : sy.last ? `Last synced ${new Date(sy.last * 1000).toLocaleString()} · ${(c.lib || 0).toLocaleString()} library songs${c.uploads ? ` (${c.uploads.toLocaleString()} uploaded)` : ""}, ${(c.total || 0).toLocaleString()} known songs, ${c.artists || 0} artists`
      : "Never synced.";
    $("#btnSync").disabled = $("#btnSyncLib").disabled = sy.running;
    const ss = $("#syncSettings"); ss.innerHTML = "";
    for (const [k, lab] of Object.entries(SYNC_SETTINGS)) {
      const d = document.createElement("label"); d.className = "num";
      d.innerHTML = `<span>${lab}</span><input type="number" min="0" value="${st.settings[k]}">`;
      d.querySelector("input").onchange = (e) => api("settings", { [k]: +e.target.value }, "PUT");
      ss.appendChild(d);
    }
    for (const [k, lab] of [["sync_ratings", "Thumbs up/down also likes/dislikes in YouTube Music"], ["report_history", "Add plays to my YouTube Music history"]]) {
      const d = document.createElement("label"); d.className = "toggle";
      d.innerHTML = `<input type="checkbox" ${st.settings[k] ? "checked" : ""}><span>${lab}</span>`;
      d.querySelector("input").onchange = (e) => api("settings", { [k]: e.target.checked }, "PUT");
      ss.appendChild(d);
    }
    const s = await api("stats");
    const pct = s.library ? Math.round((100 * s.never_played) / s.library) : 0;
    $("#stats").innerHTML = `
      <div class="stat"><b>${s.library.toLocaleString()}</b><span>songs in library</span></div>
      <div class="stat"><b>${pct}%</b><span>never played (${s.never_played.toLocaleString()})</span></div>
      <div class="stat"><b>${s.plays_30d}</b><span>plays here, last 30 days</span></div>
      <div class="stat"><b>${s.top_artists_30d.length}</b><span>artists, last 30 days</span></div>
      <div class="wide">${s.top_artists_30d.length ? "Most played lately: " + s.top_artists_30d.map((a) => `${esc(a.name)} (${a.n})`).join(", ") : ""}</div>`;
    $("#blocked").innerHTML = s.blocked.length ? s.blocked.map((a) => `<button class="ghost sm" data-unblock="${esc(a.id)}">${esc(a.name || a.id)} ✕</button>`).join(" ") : "None";
    clearTimeout(pollT);
    if (sy.running) pollT = setTimeout(refreshSettings, 2000);
  }
  $("#blocked").addEventListener("click", async (e) => {
    const b = e.target.closest("[data-unblock]"); if (!b) return;
    await api(`artist/${encodeURIComponent(b.dataset.unblock)}/block`, { blocked: false }, "PUT");
    refreshSettings();
  });
  $("#btnConnect").onclick = async () => {
    try { const r = await api("setup", { headers: $("#headers").value }); $("#headers").value = ""; toast(`Connected${r.account ? " as " + r.account : ""} — starting a sync`); await api("sync", { full: true }); refreshSettings(); }
    catch (e) { toast(e.message); }
  };
  $("#btnSync").onclick = async () => { await api("sync", { full: true }); refreshSettings(); };
  $("#btnSyncLib").onclick = async () => { await api("sync", { full: false }); refreshSettings(); };

  // ---------------------------------------------------------------- boot
  (async function boot() {
    try {
      await loadProfiles();
      const saved = store.get("profile", null);
      if (saved && S.profiles.some((p) => p.name === saved.name)) { S.profile = saved; $("#profileChip").textContent = saved.name; }
      else selectProfile(S.active);
      const sess = store.get("session", null);
      if (sess) { S.queue = sess.queue || []; S.history = sess.history || []; S.current = sess.current; S.seed = sess.seed; }
      renderNow(); renderQueue();
      const st = await api("status");
      if (!st.connected) { go("settings"); return; }
      if (!st.counts.total && !st.sync.running) { toast("First sync — pulling your library…"); await api("sync", { full: true }); go("settings"); return; }
      fill();
    } catch (e) { toast(e.message); }
  })();
})();
