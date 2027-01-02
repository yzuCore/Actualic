"use strict";

function addStage({address, playback, refresh, clock}) {
  const stage = el("stage"), list = el("stage-lyrics"), seek = el("stage-seek");
  const calm = matchMedia("(prefers-reduced-motion: reduce)");
  const EARLY = 250;
  const LOOPS = ["off", "this song", "the queue"];
  const BANDS = [25, 40, 63, 100, 160, 250, 400, 630, 1000, 1600, 2500, 4000, 6300, 10000, 16000];
  const decibels = (level) => (level > 0 ? "+" : "") + Number(level);
  let hint = 0, now = null, readAt = 0, shown = "", times = [], lines = [], active = -2, frame = 0, handsOff = 0, seeking = false;

  function position() {
    if (!now) return 0;
    const at = now.position + (now.paused ? 0 : performance.now() - readAt);
    return now.duration ? Math.min(at, now.duration) : at;
  }
  function lineAt(at) {
    let found = -1;
    while (found + 1 < times.length && times[found + 1] <= at) found++;
    return found;
  }
  function centre(line, smooth) {
    if (!line || performance.now() < handsOff) return;
    list.scrollTo({
      top: line.offsetTop - list.clientHeight * 0.4 + line.offsetHeight / 2,
      behavior: smooth && !calm.matches ? "smooth" : "instant",
    });
  }
  function paint() {
    const at = position();
    if (!seeking) {
      seek.value = at;
      el("stage-time").textContent = clock(at);
    }
    seek.style.setProperty("--done", (now?.duration ? seek.value / now.duration * 100 : 0) + "%");
    const next = lineAt(at + EARLY);
    if (next === active) return;
    const jumped = Math.abs(next - active) > 2;
    active = next;
    lines.forEach((line, index) => {
      line.dataset.state = index < next ? "sung" : index === next ? "now" : "next";
      if (index === next) line.setAttribute("aria-current", "true");
      else line.removeAttribute("aria-current");
    });
    centre(lines[Math.max(0, next)], !jumped);
  }
  function tick() {
    paint();
    frame = stage.open ? requestAnimationFrame(tick) : 0;
  }
  function message(text) {
    times = []; lines = []; active = -2;
    const item = document.createElement("li");
    item.className = "stage__none";
    item.textContent = text;
    list.replaceChildren(item);
  }
  function drawLyrics(rows) {
    if (!rows.length) return message(now ? "No timed lyrics for this song." : "Nothing is playing.");
    times = rows.map(([time]) => time);
    active = -2;
    lines = rows.map(([time, words]) => {
      const item = document.createElement("li"), button = document.createElement("button");
      button.type = "button";
      button.textContent = words || "♪";
      button.disabled = !now.controls || !now.seekable;
      button.onclick = () => { handsOff = 0; playback("seek", {value: time}); };
      item.append(button);
      return item;
    });
    list.replaceChildren(...lines);
    list.scrollTop = 0;
    paint();
  }
  async function loadSong(key) {
    shown = key;
    const cover = address() + "cover&key=" + key;
    for (const image of [el("stage-cover"), el("stage-glow")]) {
      image.hidden = true;
      image.onload = () => { image.hidden = false; };
      image.src = cover;
    }
    message("Finding the words…");
    let song = {lines: [], colour: null};
    try { song = await api(address() + "song&key=" + key); } catch {  }
    if (shown !== key) return;
    if (song.colour !== null) stage.style.setProperty("--cover", "#" + song.colour.toString(16).padStart(6, "0"));
    else stage.style.removeProperty("--cover");
    drawLyrics(song.lines);
  }
  function tell(text) {
    hint = performance.now() + 6000;
    el("stage-hint").textContent = text;
    el("stage-hint").hidden = false;
  }
  function lock(id, reason) {
    if (reason) el(id).dataset.locked = reason;
    else delete el(id).dataset.locked;
  }
  const sound = el("stage-preset"), panel = el("stage-eq");
  let listed = "", sending = false, moved = false;
  async function sendBands() {
    moved = true;
    if (sending) return;
    sending = true;
    while (moved) {
      moved = false;
      await playback("eq", {value: sliders.map((one) => Number(one.value))});
    }
    sending = false;
  }
  const sliders = BANDS.map((hertz) => {
    const label = document.createElement("label"), level = document.createElement("output"), slider = document.createElement("input");
    const name = document.createElement("span");
    Object.assign(slider, {type: "range", min: -12, max: 12, step: 1, value: 0});
    name.textContent = hertz < 1000 ? hertz : hertz / 1000 + "k";
    slider.setAttribute("aria-label", hertz + " hertz");
    slider.oninput = () => { level.textContent = decibels(slider.value); };
    slider.onchange = sendBands;
    label.append(level, slider, name);
    el("stage-bands").append(label);
    return slider;
  });
  function showBands(open) {
    panel.hidden = !open;
    el("stage-eq-open").setAttribute("aria-expanded", String(open));
  }
  function drawSound(latest, locked) {
    for (const control of panel.querySelectorAll("button, input")) control.disabled = locked || !latest;
    if (!latest) return showBands(false);
    const key = JSON.stringify([latest.presets, latest.eq.key === "custom"]);
    if (document.activeElement !== sound || key !== listed) {
      if (key !== listed) {
        sound.replaceChildren(...latest.presets.map(([title, presets]) => {
          const group = document.createElement("optgroup");
          group.label = title;
          group.append(...presets.map(([value, name]) => new Option(name, value)));
          return group;
        }));
        if (latest.eq.key === "custom") sound.prepend(new Option("Custom", "custom"));
        listed = key;
      }
      sound.value = latest.eq.key;
    }
    if (sending || panel.querySelector("input[type=range]:active")) return;
    sliders.forEach((slider, band) => {
      slider.value = latest.eq.bands[band];
      slider.previousSibling.textContent = decibels(latest.eq.bands[band]);
      slider.setAttribute("aria-valuetext", decibels(latest.eq.bands[band]) + " decibels");
    });
  }
  function update(latest, at) {
    now = latest; readAt = at;
    if (!stage.open) return;
    el("stage-title").textContent = latest?.title || "Nothing is playing";
    el("stage-artist").textContent = latest?.artist || "";
    el("stage-source").textContent = latest ? [latest.source, latest.server].filter(Boolean).join(" · ") : "";
    seek.max = latest?.duration || 1;
    seek.disabled = !latest?.controls || !latest.seekable;
    el("stage-length").textContent = latest?.duration ? clock(latest.duration) : latest ? "Live" : "0:00";
    const locked = latest && !latest.controls ? latest.locked : "";
    el("stage-controls").hidden = !latest;
    lock("stage-controls", locked);
    lock("stage-progress", latest?.seekable && locked);
    for (const control of el("stage-controls").querySelectorAll("button, input, select")) control.disabled = Boolean(locked);
    if (performance.now() > hint) {
      el("stage-hint").textContent = locked;
      el("stage-hint").hidden = !locked;
    }
    const loop = latest?.loop, looping = el("stage-loop"), shuffling = el("stage-shuffle");
    looping.hidden = shuffling.hidden = !latest || loop === null;
    looping.dataset.one = loop === 1 ? "yes" : "";
    looping.setAttribute("aria-pressed", String(Boolean(loop)));
    looping.setAttribute("aria-label", "Loop: " + (LOOPS[loop] || "off"));
    looping.title = locked ? "" : "Loop: " + (LOOPS[loop] || "off");
    shuffling.setAttribute("aria-pressed", String(Boolean(latest?.shuffle)));
    shuffling.title = locked ? "" : "Shuffle: " + (latest?.shuffle ? "on" : "off");
    el("stage-toggle").dataset.paused = latest?.paused ? "yes" : "";
    el("stage-toggle").setAttribute("aria-label", latest?.paused ? "Resume" : "Pause");
    stage.dataset.paused = !latest || latest.paused ? "yes" : "";
    if (latest && document.activeElement !== el("stage-volume")) el("stage-volume").value = latest.volume;
    drawSound(latest, Boolean(locked));
    for (const line of lines) line.firstChild.disabled = seek.disabled;
    if (!latest) { shown = ""; el("stage-cover").hidden = el("stage-glow").hidden = true; message("Nothing is playing."); }
    else if (latest.key !== shown) loadSong(latest.key);
  }

  function open() {
    if (!stage.open) stage.showModal();
    shown = "";
    hint = 0;
    update(now, readAt);
    if (!frame) tick();
    refresh();
  }
  el("stage-open").onclick = open;
  el("stage-close").onclick = () => stage.close();
  stage.addEventListener("close", () => { shown = ""; message(""); });
  el("stage-toggle").onclick = () => playback("toggle");
  el("stage-skip").onclick = () => playback("skip");
  el("stage-loop").onclick = () => playback("loop", {value: {0: 2, 2: 1, 1: 0}[now?.loop] ?? 0});
  el("stage-shuffle").onclick = () => playback("shuffle", {value: !now?.shuffle});
  sound.onchange = () => playback("preset", {value: sound.value});
  el("stage-eq-flat").onclick = () => playback("preset", {value: "flat"});
  el("stage-eq-open").onclick = () => showBands(el("stage-eq").hidden);
  el("stage-eq-save").onsubmit = async (event) => {
    event.preventDefault();
    const name = el("stage-eq-name");
    await playback("eqsave", {value: name.value});
    name.value = "";
  };
  el("stage-volume").onchange = (event) => playback("volume", {value: Number(event.target.value)});
  seek.oninput = () => { seeking = true; el("stage-time").textContent = clock(Number(seek.value)); };
  seek.onchange = async () => {
    handsOff = 0;
    await playback("seek", {value: Math.min(Math.round(Number(seek.value)), (now?.duration || 1) - 1)});
    seeking = false;
  };
  for (const kind of ["wheel", "touchmove"])
    list.addEventListener(kind, () => { handsOff = performance.now() + 4000; }, {passive: true});
  addEventListener("resize", () => { if (stage.open) centre(lines[Math.max(0, active)], false); });
  setInterval(() => { if (stage.open) refresh(); }, 3000);
  return {update, open, tell, message, close: () => stage.close(), closed: (run) => stage.addEventListener("close", run)};
}

function addTools() {
  const section = el("tool-panels");
  const base = () => "/api/tools/" + el("server").value + "?page=";
  let revision = 0;
  const current = (gid, version) => gid === el("workspace").dataset.guild && version === revision;
  function show(result) { note(result.message, "done"); }
  function error(err) { note(err.message); }
  const status = el("player-state");
  let latest = null, readAt = 0, busy = false, writing = false, queueKey = "";

  let linked = "", song = null, songAt = 0, songBusy = false;
  const address = () => linked ? "/api/tools/" + linked + "?page=" : base();
  async function linkedSong() {
    if (songBusy || document.hidden) return;
    const gid = linked;
    songBusy = true;
    try {
      const result = await api(address() + "player");
      if (gid !== linked) return;
      song = result.player;
      songAt = performance.now();
      stage.update(song, songAt);
    } catch (err) {
      if (gid !== linked) return;
      if (sessionExpired) { linked = ""; stage.close(); return; }
      if (!song || err.status === 403) {
        song = null;
        stage.update(null, 0);
        stage.message(err.message);
        el("stage-title").textContent = "Can't show this player";
      } else stage.tell(err.message);
    } finally { songBusy = false; }
  }
  document.addEventListener("actualic:song", (event) => {
    linked = event.detail;
    song = null;
    stage.update(null, 0);
    stage.open();
  });
  document.addEventListener("actualic:server-loading", () => { if (!linked) stage.close(); });

  async function player() {
    if (!el("workspace").dataset.guild || page !== "Music" || sessionExpired || document.hidden || busy) return;
    const gid = el("server").value, version = revision;
    busy = true;
    try {
      const result = await api(base() + "player");
      if (!current(gid, version)) return;
      latest = result.player;
      readAt = performance.now();
      el("player-title").textContent = latest
        ? latest.title + (latest.artist ? " · " + latest.artist : "")
        : "Nothing is playing";
      paintPlayer();
      drawQueue();
    } catch (_) {
      if (current(gid, version)) {
        latest = null;
        el("player-title").textContent = "Player unavailable. Retrying…";
        paintPlayer();
        drawQueue();
      }
    } finally { busy = false; }
  }
  async function linkedPlayback(op, extra) {
    if (!song?.controls || writing) return;
    writing = true;
    try { await api(address() + "player", {op, ...extra, revision: song.revision}); }
    catch (err) { stage.tell(err.message); }
    finally { writing = false; linkedSong(); }
  }
  async function playback(op, extra = {}) {
    if (linked) return linkedPlayback(op, extra);
    if (!latest?.controls || writing) return;
    const gid = el("workspace").dataset.guild, version = revision;
    writing = true;
    try {
      const result = await api(base() + "player", {op, ...extra, revision: latest.revision});
      if (current(gid, version)) note(result.message, "done");
    } catch (err) {
      if (current(gid, version)) { note(err.message); stage.tell(err.message); }
    } finally {
      writing = false;
      player();
    }
  }
  function drawQueue() {
    el("stage-open").hidden = !latest;
    if (!linked) stage.update(latest, readAt);
    el("player-controls").hidden = !latest?.controls;
    el("player-toggle").textContent = latest?.paused ? "Resume" : "Pause";
    el("player-hint").textContent = latest && !latest.controls
      ? latest.locked : "";
    const key = JSON.stringify([latest?.revision, latest?.controls, latest?.queue]);
    if (key === queueKey) return;
    queueKey = key;
    const rows = latest?.queue || [];
    el("player-queue").replaceChildren(...rows.map((track, index) => {
      const li = document.createElement("li");
      li.textContent = [track.title, track.artist].filter(Boolean).join(" · ");
      if (latest.controls) {
        for (const [op, label] of [["up", "Move up"], ["remove", "Remove"]]) {
          if (op === "up" && index === 0) continue;
          const button = document.createElement("button");
          button.type = "button";
          button.textContent = label;
          button.setAttribute("aria-label", label + " " + track.title);
          button.onclick = () => playback(op, {index});
          li.append(button);
        }
      }
      return li;
    }));
    if (!rows.length) {
      const item = document.createElement("li");
      item.className = "none";
      item.textContent = "Nothing queued.";
      el("player-queue").append(item);
    }
  }
  el("player-toggle").onclick = () => playback("toggle");
  el("player-skip").onclick = () => playback("skip");
  function clock(ms) {
    const seconds = Math.floor(Math.max(0, ms) / 1000);
    return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
  }
  const stage = addStage({address, playback, refresh: () => linked ? linkedSong() : player(), clock});
  stage.closed(() => {
    if (!linked || sessionExpired) return;
    linked = "";
    remember("song", "");
    if (songInAddress()) history.replaceState(null, "", data ? "#" + slug(page) : location.pathname);
    document.title = data ? page + " · " + data.name + " · Actualic" : "Dashboard · Actualic";
    drawQueue();
  });
  function paintPlayer() {
    const progress = el("player-position");
    progress.hidden = !latest?.duration;
    if (!latest) { status.textContent = ""; return; }
    const position = latest.position + (latest.paused ? 0 : performance.now() - readAt);
    if (latest.duration) {
      progress.max = latest.duration;
      progress.value = Math.min(position, latest.duration);
    }
    status.textContent = (latest.duration
      ? clock(progress.value) + " / " + clock(latest.duration) : "Live")
      + (latest.paused ? " · Paused" : "") + " · " + latest.queued + " queued";
  }

  el("studio-form").inert = true;
  let templates = {}, events = [], studioGuild = "";
  let studioEdited = false, timelineBusy = false, timelineKey = "", profileRequest = 0;
  const drafts = new Map();
  const draftKey = () => studioGuild + "/" + kind.value;
  function stashDraft() {
    if (!studioGuild || !studioEdited) return;
    drafts.set(draftKey(), Object.fromEntries([...ids, "colour", "channel"].map(key => [key, field(key).value])));
  }
  const kind = el("studio-kind");
  const ids = ["title", "text", "footer", "thumbnail", "image", "button", "link", "layout"];
  const field = key => el("studio-" + key);
  function populate() {
    const old = templates[kind.value] || {};
    for (const name of ids) field(name).value = old.studio?.[name] ?? (name === "text" ? old.text || "" : name === "layout" ? "embed" : "");
    field("colour").value = "#" + (old.studio?.colour ?? 0x2BBBAd).toString(16).padStart(6, "0");
    field("channel").value = String(old.channel || "");
    const draft = drafts.get(draftKey());
    studioEdited = Boolean(draft);
    if (draft) for (const [key,value] of Object.entries(draft)) field(key).value = value;
    preview();
  }
  function preview() {
    const box = el("studio-preview");
    const sample = { user: "Example member", server: data?.name ?? "Your server", count: data?.members ?? 0 };
    const formatted = key => field(key).value.replace(/\{(user|server|count)\}/g, (_, name) => sample[name]);
    const title = document.createElement("strong"), body = document.createElement("p"), footer = document.createElement("small");
    title.textContent = formatted("title");
    body.textContent = formatted("text") || "Enter a message to see it here.";
    footer.textContent = formatted("footer");
    const colour = field("colour").value;
    box.replaceChildren(title, body, footer);
    box.style.borderLeftColor = colour;
    box.dataset.layout = field("layout").value;
    box.dataset.mobile = field("mobile").checked ? "true" : "false";
    el("studio-colour-preview").textContent = colour.toUpperCase();
    for (const name of ["thumbnail", "image"]) {
      try {
        const url = new URL(field(name).value);
        if (url.protocol !== "https:" || !["cdn.discordapp.com", "media.discordapp.net"].includes(url.hostname) || url.username || url.password) continue;
        const img = document.createElement("img");
        img.className = "studio-" + name;
        img.alt = name === "thumbnail" ? "Thumbnail preview" : "Image preview";
        img.referrerPolicy = "no-referrer";
        img.src = url.href;
        if (name === "thumbnail") box.prepend(img);
        else box.append(img);
      } catch (_) {  }
    }
    if (field("button").value) {
      const button = document.createElement("button");
      button.disabled = true;
      button.type = "button";
      button.textContent = field("button").value;
      box.append(button);
    }
  }
  async function loadStudio() {
    const gid = el("workspace").dataset.guild, version = revision;
    if (!gid || studioEdited && studioGuild === gid) return;
    const result = await api(base() + "studio");
    if (!current(gid, version) || studioEdited && studioGuild === gid) return;
    studioGuild = gid;
    el("studio-form").inert = false;
    templates = result.templates;
    options("studio-channel", [["", "Choose a channel"], ...data.channels.map(c => [c.id, "#" + c.name])]);
    populate();
  }
  kind.onchange = populate;
  el("studio-form").oninput = event => {
    if (event.target !== kind && event.target !== field("mobile")) {
      studioEdited = true;
      stashDraft();
    }
    preview();
  };
  el("studio-form").onsubmit = async event => {
    event.preventDefault();
    const mode = event.submitter?.value || "save";
    const gid = studioGuild, version = revision;
    if (!studioGuild || studioGuild !== el("workspace").dataset.guild) return;
    if (mode === "publish" && !confirm("Post this announcement to the selected channel?")) return;
    const submittedKind = kind.value, submittedChannel = field("channel").value;
    const values = Object.fromEntries(ids.map(name => [name, field(name).value]));
    values.colour = Number.parseInt(field("colour").value.slice(1), 16);
    try {
      const result = await api(base() + "studio", { mode, kind: kind.value, channel: field("channel").value,
        template: values, expected: templates[kind.value] || {}, confirm: mode === "publish" ? "PUBLISH" : "" });
      if (!current(gid, version)) return;
      show(result);
      if (mode !== "save") return;
      if (kind.value === submittedKind &&
          JSON.stringify(values) === JSON.stringify({ ...Object.fromEntries(ids.map(name => [name, field(name).value])),
            colour: Number.parseInt(field("colour").value.slice(1),16) }) && submittedChannel === field("channel").value) {
        drafts.delete(draftKey());
        studioEdited = false;
        await loadStudio();
      } else {
        const saved = await api(base() + "studio");
        if (current(gid, version)) templates = saved.templates;
      }
    } catch (err) { if (current(gid, version)) error(err); }
  };
  async function openProfile(reference) {
    const gid = el("workspace").dataset.guild, version = revision, request = ++profileRequest;
    if (!gid) return;
    el("passport-edit").hidden = true;
    try {
      const result = await api(base() + "profile&member=" + encodeURIComponent(reference));
      if (!current(gid, version) || request !== profileRequest) return;
      const box = document.createElement("section"), banner = document.createElement("div");
      const body = document.createElement("div"), avatar = document.createElement("img"), name = document.createElement("h3");
      const p = result.profile || {};
      box.className = "passport-card"; banner.className = "passport-banner"; body.className = "passport-body";
      if (Number.isInteger(p.colour)) banner.style.backgroundColor = "#" + p.colour.toString(16).padStart(6,"0");
      if (p.banner) {
        const image = document.createElement("img");
        image.src = p.banner; image.alt = ""; image.referrerPolicy = "no-referrer";
        banner.append(image);
      }
      avatar.width = avatar.height = 74; avatar.src = result.avatar; avatar.alt = "";
      name.textContent = result.name;
      body.append(avatar,name);
      for (const text of [result.badges, p.bio, result.joined && "Joined " + new Date(result.joined).toLocaleDateString(),
        [p.artist,p.album].filter(Boolean).join(" · "), result.scrobbles == null ? "" : result.scrobbles.toLocaleString() + " Last.fm scrobbles"]) {
        if (!text) continue;
        const line = document.createElement("p"); line.textContent = text; body.append(line);
      }
      if (Number.isInteger(result.xp)) {
        const label = document.createElement("p"), progress = document.createElement("progress");
        label.textContent = "Level " + Math.floor(result.xp/100) + " · " + result.xp.toLocaleString() + " XP";
        progress.max = 100; progress.value = result.xp % 100; progress.setAttribute("aria-label","Progress to next level");
        body.append(label,progress);
      }
      box.append(banner,body); el("passport-result").replaceChildren(box);
      if (result.own) {
        el("passport-bio").value = p.bio || "";
        el("passport-colour").value = "#" + (p.colour ?? 0xc4b0ff).toString(16).padStart(6,"0");
        el("passport-banner").value = p.banner || "";
        el("passport-private").checked = Boolean(p.private);
        el("passport-lastfm").checked = Boolean(p.lastfm);
        el("passport-edit").hidden = false;
      }
    } catch (err) { if (current(gid, version) && request === profileRequest) note(err.message); }
  }
  el("passport-self").onclick = () => openProfile("me");
  el("passport-form").onsubmit = async event => {
    event.preventDefault();
    const gid = el("workspace").dataset.guild, version = revision, request = ++profileRequest;
    try {
      const result = await api(base() + "members&q=" + encodeURIComponent(el("passport-member").value));
      if (!current(gid, version) || request !== profileRequest) return;
      el("passport-matches").replaceChildren(...result.members.map(member => {
        const button = document.createElement("button");
        button.type = "button"; button.textContent = member.name;
        button.onclick = () => openProfile(member.id);
        return button;
      }));
      if (!result.members.length) el("passport-matches").textContent = "No matching members.";
    } catch (err) { if (current(gid, version)) note(err.message); }
  };
  el("passport-edit").onsubmit = async event => {
    event.preventDefault();
    const gid = el("workspace").dataset.guild, version = revision, request = profileRequest;
    const button = event.submitter;
    button.disabled = true;
    try {
      const result = await api(base() + "profile", {
        bio: el("passport-bio").value, colour: Number.parseInt(el("passport-colour").value.slice(1),16),
        banner: el("passport-banner").value, private: el("passport-private").checked, lastfm: el("passport-lastfm").checked
      });
      if (current(gid, version) && request === profileRequest) { note(result.message, "done"); await openProfile("me"); }
    } catch (err) { if (current(gid, version)) note(err.message); }
    finally { button.disabled = false; }
  };
  el("sandbox-form").onsubmit = async event => {
    event.preventDefault();
    if (el("workspace").dataset.guild !== el("server").value) return;
    const gid = el("workspace").dataset.guild, version = revision;
    try {
      const result = await api(base() + "sandbox", {text: el("sandbox-text").value, event: el("sandbox-type").value});
      if (current(gid, version)) el("sandbox-result").textContent = result.message;
    } catch (err) {
      if (current(gid, version)) el("sandbox-result").textContent = err.message;
    }
  };
  function drawTimeline() {
    const term = el("timeline-search").value.trim().toLowerCase();
    const type = el("timeline-type").value;
    const date = el("timeline-date").value;
    const rows = events.filter(event => (!type || event.kind === type)
      && (!date || new Date(event.created * 1000).toISOString().slice(0, 10) === date)
      && (!term || [event.actor, event.subject, event.actor_name, event.subject_name,
        JSON.stringify(event.details)].join(" ").toLowerCase().includes(term)));
    const list = el("timeline-results");
    const opened = new Set([...list.querySelectorAll("details[open]")].map(row => row.dataset.record));
    const scroll = list.scrollTop;
    list.replaceChildren(...rows.map(event => {
      const panel = document.createElement("details");
      panel.dataset.record = JSON.stringify([event.kind,event.id,event.created,event.actor,event.subject,event.details.action]);
      panel.open = opened.has(panel.dataset.record);
      const heading = document.createElement("summary");
      const description = document.createElement("dl");
      heading.textContent = [
        event.details.action || event.details.setting || event.details.title || event.kind,
        event.actor_name || (event.actor && "Former or unavailable moderator"),
        new Date(event.created * 1000).toLocaleString()
      ].filter(Boolean).join(" · ");
      for (const [key, value] of Object.entries({member: event.subject_name, ...event.details})) {
        if (value == null || value === "") continue;
        const label = document.createElement("dt"), text = document.createElement("dd");
        label.textContent = key.replaceAll("_", " ");
        text.textContent = typeof value === "object" ? JSON.stringify(value, null, 2) : String(value);
        description.append(label, text);
      }
      panel.append(heading, description);
      return panel;
    }));
    list.scrollTop = scroll;
    el("timeline-count").textContent = rows.length ? rows.length + " matching events · Latest 100 loaded" : "No matching events.";
  }
  async function timeline() {
    const gid = el("workspace").dataset.guild, version = revision;
    if (!gid || page !== "Timeline" || document.hidden || timelineBusy || sessionExpired) return;
    timelineBusy = true;
    try {
      const result = await api(base() + "timeline");
      if (!current(gid, version)) return;
      const key = JSON.stringify(result.records);
      if (key !== timelineKey) {
        timelineKey = key;
        events = result.records;
        drawTimeline();
      }
    } catch (failure) {
      if (!current(gid, version)) return;
      if (failure.status === 403) {
        timelineKey = "";
        events = [];
        drawTimeline();
      }
      throw failure;
    } finally { timelineBusy = false; }
  }
  for (const id of ["timeline-search", "timeline-type", "timeline-date"]) el(id).oninput = drawTimeline;
  async function insights() {
    const gid = el("workspace").dataset.guild, version = revision;
    const result = await api(base() + "insights");
    if (!current(gid, version)) return;
    const wrap = result.wrapped;
    const wrapped = el("wrapped-stats"), busiest = el("wrapped-busiest");
    wrapped.replaceChildren();
    busiest.textContent = "";
    el("insights-wrapped").textContent = wrap?.awards
      ? wrap.month + " · Month to date" : "Nothing to show for this month yet. It needs Levels turned on.";
    if (wrap?.awards) {
      for (const [label, value] of [["Active members", wrap.members], ["XP awards", wrap.awards],
          ["Active days", wrap.active_days], ["XP awards last month", wrap.previous]]) {
        if (value == null) continue;
        const tile = document.createElement("div"), number = document.createElement("strong");
        number.textContent = value.toLocaleString();
        tile.append(number, document.createTextNode(label));
        wrapped.append(tile);
      }
      if (wrap.busiest) {
        const day = new Date(wrap.busiest[0] * 86400000).toISOString().slice(0,10);
        busiest.textContent = "Busiest day · " + day + " · " + wrap.busiest[1].toLocaleString() + " XP awards";
      }
    }
    const stats = result.insights, summary = el("insights-details");
    el("insights-table").hidden = !stats;
    if (!stats) {
      summary.textContent = "Turn on Collect activity below to compare weeks.";
      return;
    }
    const rows = Object.entries({messages:"Public messages", joins:"Members joined", leaves:"Members left",
      voice_minutes:"Estimated voice minutes"});
    el("insights-rows").replaceChildren(...rows.map(([key,label]) => {
      const row = document.createElement("tr"), heading = document.createElement("th");
      heading.scope = "row";
      heading.textContent = label;
      row.append(heading);
      for (const range of ["7","30"]) {
        const cell = document.createElement("td");
        cell.textContent = (stats.periods[range]?.[key] ?? 0).toLocaleString();
        row.append(cell);
      }
      return row;
    }));
    const lines = [];
    if (stats.peak_hour !== null) lines.push("Busiest message hour starts at " + String(stats.peak_hour).padStart(2, "0") + ":00 UTC.");
    if (stats.channels.length) lines.push("Most active public channels · " + stats.channels.map(c => "#" + c.name + " (" + c.count + ")").join(", "));
    summary.textContent = lines.join("\n");
  }
  async function mixtapes() {
    const gid = el("workspace").dataset.guild, version = revision;
    if (!gid) return;
    const result = await api(base() + "mixtapes");
    if (!current(gid, version)) return;
    const count = result.tracks.length;
    el("mixtape-state").textContent = (result.open ? "Open for contributions" : "Closed for contributions")
      + " · " + count + (count === 1 ? " saved track" : " saved tracks");
    el("mixtape-tracks").replaceChildren(...result.tracks.map(track => {
      const item = document.createElement("li"); item.textContent = track; return item;
    }));
    el("mixtape-hint").textContent = result.open
      ? "Use " + result.prefix + "mixtape add in Discord to save the current song."
      : "A server manager can reopen contributions with " + result.prefix + "mixtape open.";
  }

  let xpData = null, xpToken = "", xpRemoving = "";
  function xpRoleHelp() {
    const role = xpData?.roles.find(item => item.id === el("xp-role").value);
    el("xp-role-help").textContent = !role ? ""
      : role.ready ? "Actualic can give " + role.name + "."
      : "Actualic can't give " + role.name + " yet. " + role.problems.join(" ");
  }
  function xpCell(text) { const td = document.createElement("td"); td.textContent = text; return td; }
  function xpButton(label, action) {
    const b = document.createElement("button");
    b.type = "button"; b.textContent = label; b.className = "quiet";
    b.onclick = action;
    return b;
  }
  async function xpRoles() {
    if (page !== "Levels" || !el("workspace").dataset.guild) return;
    const gid = el("server").value, version = revision;
    const result = await api(base() + "xproles");
    if (!current(gid, version) || page !== "Levels") return;
    xpData = result;
    el("xp-roles").hidden = false;
    el("xp-level").max = String(result.max_level);
    el("xp-roles-state").textContent = (result.enabled ? "" : "Levels is off, so members don't earn XP yet. ")
      + (result.rewards.length ? "Members get these roles when they reach each level." : "No XP roles yet. Add one below.");
    const chosen = el("xp-role").value;
    el("xp-role").replaceChildren(new Option("Choose a role", ""), ...result.roles.map(role =>
      new Option(role.name + (role.ready ? "" : " (needs fixing)"), role.id)));
    if (result.roles.some(role => role.id === chosen)) el("xp-role").value = chosen;
    xpRoleHelp();
    el("xp-roles-rows").replaceChildren(...result.rewards.map(row => {
      const tr = document.createElement("tr");
      const status = row.ready ? "Ready" : "Needs fixing: " + row.problems.join(" ");
      const waiting = row.waiting ? row.waiting + (row.blocked ? " (" + row.blocked + " retrying later)" : "") : "None";
      const actions = document.createElement("td");
      actions.className = "actions";
      const key = String(row.level);
      actions.append(
        xpButton("Edit", () => {
          el("xp-level").value = key; el("xp-role").value = row.role; xpRoleHelp(); el("xp-role").focus();
        }),
        xpButton("Give to existing members", () => xpPreview(row.level)),
        xpButton(xpRemoving === key ? "Confirm removal" : "Remove", async () => {
          if (xpRemoving !== key) { xpRemoving = key; xpRoles().catch(error); return; }
          xpRemoving = "";
          await xpChange({op: "remove", level: row.level});
        }),
      );
      tr.append(xpCell(key), xpCell(row.role_name), xpCell(status), xpCell(waiting), actions);
      return tr;
    }));
  }
  async function xpChange(body) {
    const gid = el("server").value, version = revision;
    try {
      const result = await api(base() + "xproles", body);
      if (current(gid, version)) note(result.message, "done");
    } catch (err) {
      if (current(gid, version)) note(err.message);
    }
    if (current(gid, version)) await xpRoles().catch(error);
  }
  async function xpPreview(level) {
    const gid = el("server").value, version = revision;
    el("xp-backfill").hidden = true; xpToken = "";
    try {
      const {preview} = await api(base() + "xproles", {op: "preview", level});
      if (!current(gid, version)) return;
      if (!preview.count) { note("Every member at level " + level + " or above already has " + preview.role + "."); return; }
      const more = preview.count - preview.sample.length;
      el("xp-backfill-text").textContent = preview.count + " members at level " + level + " or above don't have "
        + preview.role + ": " + preview.sample.join(", ") + (more > 0 ? " and " + more + " more" : "")
        + ". This preview expires in " + preview.minutes + " minutes.";
      xpToken = preview.token;
      el("xp-backfill").hidden = false;
      el("xp-backfill-confirm").focus();
    } catch (err) { if (current(gid, version)) note(err.message); }
  }
  el("xp-role").onchange = xpRoleHelp;
  el("xp-roles-form").onsubmit = async event => {
    event.preventDefault();
    const level = Number(el("xp-level").value);
    if (!Number.isInteger(level) || !el("xp-role").value) { note("Choose a level and a role."); return; }
    await xpChange({op: "set", level, role: el("xp-role").value});
  };
  el("xp-backfill-cancel").onclick = () => { xpToken = ""; el("xp-backfill").hidden = true; };
  el("xp-backfill-confirm").onclick = async () => {
    const token = xpToken;
    xpToken = ""; el("xp-backfill").hidden = true;
    if (token) await xpChange({op: "confirm", token});
  };
  document.addEventListener("actualic:page", event => {
    el("xp-roles").hidden = true; el("xp-backfill").hidden = true; xpToken = ""; xpRemoving = "";
    if (event.detail === "Levels") xpRoles().catch(error);
  });
  document.addEventListener("actualic:server-loading", () => {
    stashDraft();
    el("studio-form").inert = true;
    el("studio-preview").replaceChildren();
    ++revision; ++profileRequest;
    busy = timelineBusy = false;
    latest = null; events = []; studioGuild = ""; studioEdited = false; timelineKey = "";
    for (const id of ["timeline-results","timeline-count","sandbox-result","passport-result","passport-matches","insights-wrapped","insights-details","wrapped-stats","wrapped-busiest","insights-rows","mixtape-state","mixtape-tracks","mixtape-hint","player-title"])
      el(id).replaceChildren();
    el("passport-edit").hidden = true;
    el("xp-roles").hidden = true; el("xp-backfill").hidden = true; xpData = null; xpToken = ""; xpRemoving = "";
    el("xp-roles-rows").replaceChildren();
    paintPlayer(); drawQueue();
    section.hidden = true;
  });
  let personaData = null, personaPick = "", personaForm = "";
  const personaArt = (key, kind, version) => base() + "personaart&name=" + encodeURIComponent(key)
    + "&kind=" + kind + (version ? "&v=" + encodeURIComponent(version) : "");
  const personaDate = (iso) => new Date(iso + "T00:00:00Z").toLocaleDateString(undefined, {day: "numeric", month: "long", timeZone: "UTC"});
  function personaWait(seconds) {
    if (seconds < 60) return seconds + (seconds === 1 ? " second" : " seconds");
    const minutes = Math.ceil(seconds / 60);
    return minutes + (minutes === 1 ? " minute" : " minutes");
  }
  function personaColours() {
    const effect = Number(el("persona-form-effect").value);
    el("persona-form-first").hidden = !effect;
    el("persona-form-second").hidden = effect !== 2;
  }
  el("persona-form-effect").onchange = personaColours;
  function paintPersona() {
    const d = personaData;
    if (!d) return;
    const pick = d.personas.find(p => p.key === personaPick) || d.personas[0];
    const own = d.custom;
    const art = (p, kind) => p.key === "custom" ? (own?.[kind] ? personaArt("custom", kind, own.version) : "")
      : drawn(p) && (kind === "banner" || p.key !== "nowplaying") ? personaArt(p.key, kind, p.key === "nowplaying" ? d.album : "") : "";
    const drawn = (p) => p.key !== "default" && (p.key !== "nowplaying" || (d.current === "nowplaying" && d.album));
    el("persona-grid").replaceChildren(...d.personas.map(p => {
      const card = document.createElement("button");
      card.type = "button";
      card.className = "persona-card";
      card.style.setProperty("--persona", p.colour);
      card.setAttribute("aria-pressed", String(p.key === pick.key));
      const face = document.createElement("img");
      face.alt = ""; face.width = 96; face.height = 96; face.loading = "lazy";
      face.src = art(p, "avatar") || "/brand/assets/actualic-mark-256.png";
      const label = document.createElement("span");
      label.textContent = p.label + (p.key === d.current ? " · in use" : "");
      card.append(face, label);
      card.onclick = () => { personaPick = p.key; paintPersona(); };
      return card;
    }));
    const banner = el("persona-banner");
    const bannerArt = art(pick, "banner");
    banner.hidden = !bannerArt;
    if (bannerArt) banner.src = bannerArt;
    banner.parentElement.style.setProperty("--persona", pick.colour);
    const avatar = el("persona-avatar");
    avatar.src = art(pick, "avatar") || "/brand/assets/actualic-mark-256.png";
    el("persona-name").textContent = pick.label;
    el("persona-nick").textContent = pick.key === "default" ? "Actualic's usual name, avatar and banner."
      : "Name: " + pick.nick + (d.nickname ? "" : " (needs Change Nickname)");
    el("persona-bio").textContent = (pick.key === "nowplaying" && d.current === "nowplaying" && d.album
      ? "Now showing: " + d.album + ". " : "") + pick.blurb;
    const custom = pick.key === "custom";
    if (custom) {
      el("persona-nick").textContent = "Name: " + (own?.nick || "Actualic's usual name") + (d.nickname ? "" : " (needs Change Nickname)");
      el("persona-bio").textContent = own ? own.bio || "Actualic's usual bio." : "Make your own look below, then put it on.";
    }
    const using = pick.key === d.current && !(custom && own?.changed);
    const apply = el("persona-apply");
    apply.disabled = using || (custom && !own);
    apply.textContent = using ? "In use" : "Use this look";
    const style = custom ? own?.style : pick.style, title = el("persona-name");
    title.classList.toggle("persona-styled", !!style);
    if (style) {
      const hex = style.colours.map(c => "#" + c.toString(16).padStart(6, "0"));
      title.style.setProperty("--name-from", hex[0]);
      title.style.setProperty("--name-to", hex.at(-1));
      const named = (list, id) => list.find(item => item.id === id)?.name || "";
      el("persona-nick").textContent += " · " + named(d.fonts, style.font) + " font, " + named(d.effects, style.effect).toLowerCase();
    }
    el("persona-form").hidden = !custom;
    el("persona-delete").disabled = !own || d.current === "custom";
    const version = String(own?.version || "none");
    if (custom && personaForm !== version) {
      personaForm = version;
      el("persona-form-nick").value = own?.nick || "";
      el("persona-form-bio").value = own?.bio || "";
      const fill = (id, items, chosen) => el(id).replaceChildren(...items.map(item => new Option(item.name, item.id, false, item.id === chosen)));
      fill("persona-form-effect", [{id: 0, name: "Plain"}, ...d.effects], own?.style?.effect || 0);
      fill("persona-form-font", d.fonts, own?.style?.font || 11);
      (own?.style?.colours || []).forEach((c, i) => { el(i ? "persona-form-colour2" : "persona-form-colour").value = "#" + c.toString(16).padStart(6, "0"); });
      personaColours();
    }
    const lines = ["Only changes Actualic in this server."];
    if (d.wait) lines.push("The look can change " + d.changes + " times every " + personaWait(d.cooldown) + ". The next change can happen in " + personaWait(d.wait) + ".");
    if (!d.nickname) lines.push("Give Actualic Change Nickname to let personas set its name.");
    el("persona-state").textContent = lines.join(" ");
    el("persona-seasonal").checked = d.seasonal;
    el("persona-seasons").replaceChildren(...d.upcoming.map(s => {
      const item = document.createElement("li");
      const range = s.start === s.end ? personaDate(s.start) : personaDate(s.start) + " to " + personaDate(s.end);
      item.textContent = s.label + " · " + range + (s.now ? " · on now" : "");
      return item;
    }));
  }
  async function personas() {
    if (page !== "Personas" || !el("workspace").dataset.guild) return;
    const gid = el("server").value, version = revision;
    const result = await api(base() + "personas");
    if (!current(gid, version) || page !== "Personas") return;
    personaData = result;
    if (!personaPick || !result.personas.some(p => p.key === personaPick)) personaPick = result.current;
    paintPersona();
  }
  async function personaChange(body, control) {
    const gid = el("server").value, version = revision;
    control.disabled = true;
    try {
      const result = await api(base() + "personas", body);
      if (current(gid, version)) note(result.message, "done");
    } catch (err) {
      if (current(gid, version)) note(err.message);
    } finally {
      control.disabled = false;
    }
    if (current(gid, version)) await personas().catch(error);
  }
  el("persona-apply").onclick = () => personaChange({op: "apply", name: personaPick}, el("persona-apply"));
  el("persona-form").onsubmit = async (event) => {
    event.preventDefault();
    const gid = el("server").value, version = revision, save = el("persona-save");
    save.disabled = true;
    try {
      const result = await api(base() + "personas", {op: "custom", nick: el("persona-form-nick").value, bio: el("persona-form-bio").value,
        style: {font: Number(el("persona-form-font").value), effect: Number(el("persona-form-effect").value),
          colours: el("persona-form-colour").value + " " + el("persona-form-colour2").value}});
      for (const kind of ["avatar", "banner"]) {
        const file = el("persona-form-" + kind).files[0];
        if (!file || !current(gid, version)) continue;
        if (file.size > 25 * 1024 * 1024) throw Error("That " + (kind === "avatar" ? "picture" : "banner") + " is over 25 MB. Choose a smaller one.");
        await api(base() + "personaimage&kind=" + kind, file);
        el("persona-form-" + kind).value = "";
      }
      if (current(gid, version)) note(result.message, "done");
    } catch (err) {
      if (current(gid, version)) note(err.message);
    } finally {
      save.disabled = false;
    }
    if (current(gid, version)) await personas().catch(error);
  };
  el("persona-delete").onclick = () => {
    if (window.confirm("Delete your look and its pictures?")) personaChange({op: "delete"}, el("persona-delete"));
  };
  el("persona-seasonal").onchange = () => personaChange({op: "seasonal", on: el("persona-seasonal").checked}, el("persona-seasonal"));
  document.addEventListener("actualic:server-loading", () => {
    personaData = null; personaPick = ""; personaForm = "";
    el("persona-form").reset(); el("persona-form").hidden = true;
    for (const id of ["persona-grid", "persona-seasons", "persona-state", "persona-name", "persona-nick", "persona-bio"])
      el(id).replaceChildren();
    el("persona-banner").hidden = true;
  });
  let backupData = null;
  const messages = (n) => n + (n === 1 ? " message" : " messages");
  function backupRow(label, detail, action) {
    const item = document.createElement("li");
    const text = document.createElement("span");
    const name = document.createElement("strong");
    name.textContent = label;
    text.append(name, document.createTextNode(detail ? " · " + detail : ""));
    item.append(text);
    if (action) item.append(action);
    return item;
  }
  function backupButton(label, body, confirmText) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.onclick = () => {
      if (confirmText && !window.confirm(confirmText)) return;
      backupChange(body, button);
    };
    return button;
  }
  function paintBackup() {
    const d = backupData;
    if (!d) return;
    const on = d.channels.filter(c => c.on).length;
    const waiting = d.starts && d.starts * 1000 > Date.now();
    el("backup-state").textContent = "Keeps each backed-up channel's newest " + d.messages + " text messages for up to "
      + d.days + " days. " + (d.server ? (waiting ? "Starts on " + new Date(d.starts * 1000).toLocaleDateString() + ". " : "")
        + on + " channels covered. " : on + " of " + d.limit + " channels in use. ") + "Members can opt out with "
      + (data?.prefix || ".") + "chatbackup optout.";
    el("backup-auto").checked = d.autorestore;
    el("backup-server").checked = d.server;
    el("backup-bots").checked = d.bots;
    const query = el("backup-search").value.trim().toLowerCase();
    el("backup-channels").replaceChildren(...[...d.channels].sort((a, b) => b.on - a.on).filter(c => !query || c.name.includes(query)).map(c =>
      backupRow("#" + c.name, c.on ? messages(c.count) + " kept" : "",
        c.on ? backupButton(d.server ? "Leave out" : "Stop", {op: "channel", channel: c.id, on: false}, "Stop backing up #" + c.name + " and delete its " + messages(c.count) + "?")
             : backupButton("Back up", {op: "channel", channel: c.id, on: true}))));
    el("backup-deleted").replaceChildren(...(d.deleted.length ? d.deleted.map(c =>
      backupRow("#" + c.name, messages(c.count) + (c.reposted ? " · reposted" : ""),
        c.reposted ? null : backupButton("Repost messages", {op: "restore", channel: c.id}))) : [backupRow("None", "", null)]));
  }
  async function chatBackup() {
    if (page !== "Chat backup" || !el("workspace").dataset.guild) return;
    const gid = el("server").value, version = revision;
    const result = await api(base() + "chatbackup");
    if (!current(gid, version) || page !== "Chat backup") return;
    backupData = result;
    paintBackup();
  }
  async function backupChange(body, control) {
    const gid = el("server").value, version = revision;
    control.disabled = true;
    try {
      const result = await api(base() + "chatbackup", body);
      if (current(gid, version)) note(result.message, "done");
    } catch (err) {
      if (current(gid, version)) note(err.message);
    } finally {
      control.disabled = false;
    }
    if (current(gid, version)) await chatBackup().catch(error);
  }
  el("backup-auto").onchange = () => backupChange({op: "autorestore", on: el("backup-auto").checked}, el("backup-auto"));
  el("backup-bots").onchange = () => backupChange({op: "embeds", on: el("backup-bots").checked}, el("backup-bots"));
  el("backup-server").onchange = () => {
    const box = el("backup-server");
    if (!box.checked && !window.confirm("Turn message backup off and delete every saved copy in this server?")) {
      box.checked = true;
      return;
    }
    backupChange({op: "server", on: box.checked}, box);
  };
  el("backup-search").oninput = paintBackup;
  document.addEventListener("actualic:server-loading", () => {
    backupData = null;
    for (const id of ["backup-channels", "backup-deleted", "backup-state"]) el(id).replaceChildren();
    el("backup-search").value = "";
  });
  async function permissionDoctor() {
    if (page !== "Permission doctor" || !el("workspace").dataset.guild) return;
    const gid = el("server").value, version = revision;
    el("doctor-refresh").disabled = true;
    el("doctor-summary").textContent = "Scanning…";
    try {
      const result = await api(base() + "permissiondoctor");
      if (!current(gid, version) || page !== "Permission doctor") return;
      const c = result.counts;
      el("doctor-summary").textContent = result.findings.length
        ? c.high + " high · " + c.medium + " medium · " + c.low + " low. Checked " + result.checked.roles + " roles and " + result.checked.channels + " channels."
        : "No problems found in " + result.checked.roles + " roles and " + result.checked.channels + " channels.";
      const ready = result.fixes.filter(f => !f.reason);
      const cant = result.fixes.filter(f => f.reason).map(f => ({text: f.text, reason: f.reason})).concat(result.manual);
      el("doctor-fixes").hidden = !ready.length && !cant.length;
      el("doctor-apply").hidden = !ready.length;
      el("doctor-fix-list").replaceChildren(...(ready.length ? ready.map(f => {
        const item = document.createElement("li");
        const label = document.createElement("label");
        const box = document.createElement("input");
        box.type = "checkbox";
        box.checked = true;
        box.value = f.id;
        label.append(box, document.createTextNode(" " + f.text));
        item.append(label);
        return item;
      }) : [doctorLine("Nothing Actualic can fix for you right now.")]));
      el("doctor-manual").replaceChildren(...(cant.length ? cant.map(f => doctorLine(f.text + ": " + f.reason)) : [doctorLine("Nothing.")]));
      el("doctor-findings").replaceChildren(...result.findings.map(f => {
        const item = document.createElement("li");
        item.className = "doctor-" + f.level;
        const level = document.createElement("span");
        level.className = "doctor-level";
        level.textContent = f.level[0].toUpperCase() + f.level.slice(1);
        const title = document.createElement("strong");
        title.textContent = f.title;
        const detail = document.createElement("p");
        detail.textContent = f.detail;
        const fix = document.createElement("p");
        fix.className = "muted";
        fix.textContent = "Fix: " + f.fix;
        item.append(level, title, detail, fix);
        return item;
      }));
    } finally {
      if (current(gid, version)) el("doctor-refresh").disabled = false;
    }
  }
  function doctorLine(text) {
    const item = document.createElement("li");
    item.textContent = text;
    return item;
  }
  el("doctor-refresh").onclick = () => { el("doctor-result").hidden = true; permissionDoctor().catch(error); };
  el("doctor-apply").onclick = async () => {
    const fixes = [...el("doctor-fix-list").querySelectorAll("input:checked")].map(box => box.value);
    if (!fixes.length) return note("Choose at least one change.");
    if (!window.confirm("Make " + fixes.length + " change" + (fixes.length === 1 ? "" : "s") + " to this server's permissions?")) return;
    const gid = el("server").value, version = revision;
    el("doctor-apply").disabled = true;
    try {
      const result = await api(base() + "permissiondoctor", {op: "apply", fixes});
      if (!current(gid, version)) return;
      el("doctor-result-list").replaceChildren(
        ...result.changed.map(t => doctorLine("Changed: " + t)),
        ...result.failed.map(f => doctorLine("Couldn't change: " + f.text + ". " + f.reason)),
        ...(result.gone ? [doctorLine(result.gone + " already fixed before you confirmed.")] : []));
      await permissionDoctor();
      el("doctor-result").hidden = false;
    } catch (err) {
      if (current(gid, version)) note(err.message);
    } finally {
      el("doctor-apply").disabled = false;
    }
  };
  document.addEventListener("actualic:server-loading", () => {
    el("doctor-findings").replaceChildren();
    el("doctor-summary").textContent = "";
    el("doctor-fixes").hidden = true;
    el("doctor-result").hidden = true;
  });
  function openPage(next) {
    if (!el("workspace").dataset.guild || sessionExpired) return;
    const load = {Music:player, Insights:insights, Studio:loadStudio, Timeline:timeline, Mixtapes:mixtapes, Personas:personas, "Chat backup":chatBackup, "Permission doctor":permissionDoctor}[next];
    if (load) load().catch(error);
  }
  document.addEventListener("actualic:page", event => openPage(event.detail));
  setInterval(() => { if (!document.hidden && page === "Music" && !sessionExpired) paintPlayer(); }, 250);
  setInterval(player, 12000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden && page !== "Permission doctor") openPage(page); });
  setInterval(() => timeline().catch(error), 25000);
  setInterval(() => {
    if (!sessionExpired && !document.hidden && (page === "Insights" || page === "Mixtapes")) openPage(page);
  }, 45000);
}
addTools();
