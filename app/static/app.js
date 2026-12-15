/* Deepcut player UI — vanilla JS, no build step. All URLs are relative so it works under a sub-path. */
(() => {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const audio = $("#audio");

  // Hints say what each control is, then what turning it up does.
  const FEATURES = {
    staleness: ["Unheard lately", "Songs you haven't heard in ages rise · higher = they rise faster", 0, 3],
    rarity: ["Few plays", "Never or rarely played songs rise · higher = they rise faster", 0, 3],
    depth: ["Deep cut", "Songs far down an artist's popularity list rise · higher = deeper cuts, below 0 = more hits", -2, 3],
    liked: ["Liked", "Songs you've liked or thumbed up rise · higher = more favourites, 0 = likes don't count", 0, 3],
    artist_fatigue: ["Artist fatigue", "Artists you've played a lot lately sink · higher = they sink further, for more variety", 0, 3],
    skips: ["Skip penalty", "Songs you tend to skip sink · higher = they sink faster", 0, 3],
    closeness: ["Near the seed", "In a session, the songs closest to the seed rise · higher = stays tighter around the seed", 0, 3],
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
      if (replace) S.queue = S.queue.filter((t) => t.manual); // songs you added stay put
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
    document.title = t ? `${t.title}${t.artist ? " · " + t.artist : ""} — Claude de Loon` : "Claude de Loon";
    $("#artist").textContent = t ? [t.artist, t.album].filter(Boolean).join(" · ") : "Press play to start your first queue";
    $("#why").textContent = t ? t.why : "";
    artStyle(t, $("#art"));
    $("#btnUp").classList.toggle("on", !!t && (t.rating > 0 || !!t.liked));
    $("#btnDown").classList.toggle("on", !!t && t.rating < 0);
    renderRadar(t);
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
    const keys = Object.keys(FEATURES).filter((k) => k in c && (c[k] !== 0 || k !== "closeness"));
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

  audio.addEventListener("play", () => document.body.classList.add("playing"));
  audio.addEventListener("pause", () => document.body.classList.remove("playing"));
  audio.addEventListener("ended", () => {
    if (S.repeat && S.current) {
      // Repeat one: count the full listen, then go round again.
      const d = audio.duration && isFinite(audio.duration) ? audio.duration : S.current.duration || 0;
      api("event", { video_id: S.current.video_id, listened: d, duration: d, skipped: false }).catch(() => {});
      audio.currentTime = 0; audio.play().catch(() => {});
      return;
    }
    next(false);
  });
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

  // Volume. iPhones and iPads ignore page volume (only the hardware buttons work), so hide it there.
  const volWorks = (() => { const a = document.createElement("audio"); a.volume = 0.5; return a.volume === 0.5; })();
  const vol = $("#vol");
  function applyVolume() {
    const v = +vol.value;
    audio.volume = (v / 100) ** 2; // squared, so the slider feels even to the ear
    audio.muted = !!S.muted;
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

  // Repeat one: replays the current song until you turn it off or skip.
  S.repeat = store.get("repeat", false);
  function renderRepeat() {
    $("#btnRepeat").classList.toggle("on", S.repeat);
    $("#btnRepeat").setAttribute("aria-pressed", String(S.repeat));
  }
  $("#btnRepeat").onclick = () => { S.repeat = !S.repeat; store.set("repeat", S.repeat); renderRepeat(); toast(S.repeat ? "Repeating this song" : "Repeat off"); };
  renderRepeat();

  $("#btnPlay").onclick = async () => {
    if (!S.current) { await fill(1); return play(S.queue.shift()); }
    if (audio.paused) {
      if (!audio.src) play(S.current); else audio.play();
    } else audio.pause();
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
      h: () => { audio.currentTime = Math.max(0, audio.currentTime - 10); }, // jump 10 seconds back
      l: () => { // jump 10 seconds ahead, stopping short of the end
        const d = audio.duration && isFinite(audio.duration) ? audio.duration : 0;
        if (d) audio.currentTime = Math.min(audio.currentTime + 10, Math.max(0, d - 1));
      },
      m: () => { if (volWorks) { $("#btnMute").click(); toast(S.muted ? "Muted" : `Volume ${vol.value}%`); } },
    };
    const run = keys[e.key.length === 1 ? e.key.toLowerCase() : e.key];
    if (!run) return;
    e.preventDefault(); // Space doesn't scroll the page or also press a focused button
    run();
  });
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

  // ---------------------------------------------------------------- ⋮ menu: playlist, open, copy
  const sheet = $("#sheet");
  const ytmUrl = (t) => "https://music.youtube.com/watch?v=" + encodeURIComponent(t.video_id);
  sheet.addEventListener("click", (e) => { if (e.target === sheet) sheet.close(); }); // tap outside closes
  function openSheet(html) { $("#sheetBody").innerHTML = html; if (!sheet.open) sheet.showModal(); }

  function moreMenu(t) {
    openSheet(`
      <h4>${esc(t.title)} · ${esc(t.artist || "")}</h4>
      <button class="item" data-act="playlist">＋ Save to playlist…</button>
      <a class="item" href="${ytmUrl(t)}" target="_blank" rel="noopener" data-act="open">↗ Open in YouTube Music</a>
      <button class="item" data-act="copy">⧉ Copy link</button>`);
    $("#sheetBody").onclick = async (e) => {
      const el = e.target.closest("[data-act]"); if (!el) return;
      if (el.dataset.act === "open") { sheet.close(); return; } // the link itself opens it
      if (el.dataset.act === "copy") {
        toast((await copyText(ytmUrl(t))) ? "Link copied" : "Couldn't copy — " + ytmUrl(t));
        sheet.close();
      }
      if (el.dataset.act === "playlist") playlistPicker(t);
    };
  }

  async function playlistPicker(t) {
    openSheet(`<h4>Save “${esc(t.title)}” to…</h4><p class="desc sheet-note">Loading your playlists…</p>`);
    let pls;
    try { pls = (await api("playlists")).playlists; }
    catch (e) { openSheet(`<h4>Save to playlist</h4><p class="desc sheet-note">${esc(e.message)}</p>`); return; }
    openSheet(`<h4>Save “${esc(t.title)}” to…</h4>
      <button class="item" data-new="1">＋ New playlist…</button>
      ${pls.map((p) => `<button class="item" data-pl="${esc(p.id)}" data-title="${esc(p.title)}">${esc(p.title)}${p.count != null ? `<small>${esc(p.count)}</small>` : ""}</button>`).join("")}`);
    $("#sheetBody").onclick = async (e) => {
      const b = e.target.closest("button"); if (!b) return;
      try {
        if (b.dataset.new) {
          const name = prompt("Name for the new playlist:", ""); if (!name || !name.trim()) return;
          const r = await api("playlists", { title: name.trim(), video_id: t.video_id });
          toast(`Saved to new playlist “${r.title}”`);
        } else {
          await api(`playlists/${encodeURIComponent(b.dataset.pl)}/add`, { video_id: t.video_id });
          toast(`Saved to “${b.dataset.title}”`);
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
        r.artists.map((a) => `<button data-artist="${esc(a.id)}" title="Start a session around this artist">◎ ${esc(a.name)}<small>artist${a.in_library ? " · yours" : ""}</small></button>`).join("") +
        r.tracks.map((t) => `<div class="res">
          <button class="res-main" data-track="${esc(t.video_id)}" title="Start a session around this song">◎ ${esc(t.title)}<small>${esc(t.artist)}${t.in_library ? " · in library" : ""}</small></button>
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
    for (const [k, [lab, hint]] of Object.entries(SYNC_SETTINGS)) {
      const d = document.createElement("label"); d.className = "num";
      d.innerHTML = `<span>${lab}<small class="hint">${hint}</small></span><input type="number" min="0" value="${st.settings[k]}">`;
      d.querySelector("input").onchange = (e) => api("settings", { [k]: +e.target.value }, "PUT");
      ss.appendChild(d);
    }
    const aiLab = "Hide songs YouTube labels as AI-generated" + (st.counts.ai_hidden ? ` (${st.counts.ai_hidden.toLocaleString()} hidden so far)` : "");
    for (const [k, lab] of [["hide_ai", aiLab], ["sync_ratings", "Thumbs up/down also likes/dislikes in YouTube Music"], ["report_history", "Add plays to my YouTube Music history"]]) {
      const d = document.createElement("label"); d.className = "toggle";
      d.innerHTML = `<input type="checkbox" ${st.settings[k] ? "checked" : ""}><span>${lab}</span>`;
      d.querySelector("input").onchange = async (e) => {
        await api("settings", { [k]: e.target.checked }, "PUT");
        if (k === "hide_ai") fill(15, true); // re-pick what's queued so the change applies now
      };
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
