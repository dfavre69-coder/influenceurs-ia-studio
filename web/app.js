// Influenceurs IA Studio — interface
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const api = async (url, opt = {}) => {
  const o = {...opt};
  if (o.body && !(o.body instanceof FormData)) { o.headers = {"Content-Type": "application/json"}; o.body = JSON.stringify(o.body); }
  const r = await fetch(url, o);
  const j = await r.json().catch(() => ({}));
  if (!r.ok && j.error) throw new Error(j.error);
  return j;
};
const copyText = async (t) => { try { await navigator.clipboard.writeText(t); toast("Description copiée"); } catch (e) { prompt("Copie ce texte :", t); } };
const toast = (m, ms = 2600) => { const t = $("#toast"); t.textContent = m; t.classList.remove("hidden"); clearTimeout(t._h); t._h = setTimeout(() => t.classList.add("hidden"), ms); };
const KIND = {portrait: "Portrait", voices: "Voix", voice_clone: "Clonage de voix", video_lipsync: "Vidéo · lèvres", video: "Vidéo", video_voice: "Vidéo · voix", video_anim: "Vidéo · animation"};
const STATUS = {queued: "en file", running: "en cours", done: "terminé", error: "erreur", cancelled: "annulé"};

let state = {view: "grid", gender: "", q: "", openId: null, status: {}};

// ------------------------------------------------------------ navigation
$$("nav button").forEach(b => b.onclick = () => show(b.dataset.view));
function show(v) {
  state.view = v;
  $$("nav button").forEach(b => b.classList.toggle("active", b.dataset.view === v));
  $$(".view").forEach(s => s.classList.add("hidden"));
  $("#view-" + v).classList.remove("hidden");
  ({grid: loadGrid, feed: loadFeed, long: loadLong, voyage: loadVoyage, jobs: loadJobs, settings: loadSettings})[v]();
}

// ------------------------------------------------------------ statut
async function refreshStatus() {
  try {
    const s = await api("/api/status"); state.status = s;
    const d = (on, label) => `<span><i class="dot ${on ? "on" : ""}"></i>${label}</span>`;
    $("#status").innerHTML = d(s.comfy, "ComfyUI") + (s.llm === "claude" ? d(s.claude, "Claude") : d(s.ollama, "Ollama")) +
      d(s.tts, "Qwen3-TTS" + (s.tts_loaded ? " (chargé)" : "")) +
      d(s.workflow_talk.ok, "Labial");
    const pending = (s.jobs.queued || 0) + (s.jobs.running || 0);
    const b = $("#jobBadge"); b.textContent = pending; b.classList.toggle("hidden", !pending);
    const ban = $("#progressBanner");
    if (s.with_portrait < s.influencers || s.with_voice < s.influencers) {
      const tot = s.influencers * 2, done = s.with_portrait + s.with_voice;
      ban.innerHTML = `<b>Préparation des influenceurs</b> — portraits ${s.with_portrait}/${s.influencers} · voix ${s.with_voice}/${s.influencers}
        ${!s.comfy ? " · <span class='ko'>ComfyUI hors ligne</span>" : ""}${!s.tts ? (s.tts_setup ? ` · <span class='ko'>Qwen3-TTS : ${esc(s.tts_setup)}</span>` : " · <span class='ko'>Qwen3-TTS : recherche ou installation automatique…</span>") : ""}
        <div class="bar"><i style="width:${Math.round(done * 100 / tot)}%"></i></div>`;
      ban.classList.remove("hidden");
    } else ban.classList.add("hidden");
  } catch (e) {}
}

async function refreshLabial() {
  try {
    const l = await api("/api/labial/status"); state.labial = l;
    const b = $("#labialBanner");
    if (l.running || (l.needed && (l.error || (l.installed && l.missing.length)))) {
      b.innerHTML = `<b>Animation labiale (LTX-2.3)</b> — ${esc(l.error ? "Erreur : " + l.error : l.step)}
        ${l.files && l.files.length ? `<div style="font-size:13px;margin-top:6px">${l.files.map(f => `${esc(f.name)} : ${esc(f.status)}`).join("<br>")}</div>` : ""}
        ${!l.running ? `<div class="row"><button class="ghost" onclick="installLabial()">${l.error ? "Réessayer" : "Reprendre"}</button></div>` : ""}`;
      b.classList.remove("hidden");
    } else b.classList.add("hidden");
  } catch (e) {}
}
async function refreshLipsync() {
  try {
    const l = await api("/api/lipsync/status");
    const b = $("#lipsyncBanner");
    if (l.engine === "rapide" && (l.running || l.error)) {
      b.innerHTML = `<b>Mode rapide (LatentSync ${esc(l.version || "")})</b> — ${esc(l.error ? "Erreur : " + l.error.slice(0, 400) : l.step)}
        ${!l.running ? `<div class="row"><button class="ghost" onclick="installLipsync()">Réessayer</button></div>` : ""}
        <div class="muted" style="font-size:12px">En attendant, les vidéos utilisent le mode complet (LTX).</div>`;
      b.classList.remove("hidden");
    } else b.classList.add("hidden");
  } catch (e) {}
}
async function installLipsync() { await api("/api/lipsync/install", {method: "POST", body: {}}); toast("Installation de LatentSync lancée"); refreshLipsync(); }
async function installSage() { await api("/api/sage/install", {method: "POST", body: {}}); toast("Installation de SageAttention lancée"); }

async function installLabial() { await api("/api/labial/install", {method: "POST", body: {}}); toast("Installation de l'animation labiale lancée"); refreshLabial(); }

// ------------------------------------------------------------ grille
$("#search").oninput = e => { state.q = e.target.value; clearTimeout(state._t); state._t = setTimeout(loadGrid, 200); };
$$("#genderSeg button").forEach(b => b.onclick = () => {
  $$("#genderSeg button").forEach(x => x.classList.remove("on")); b.classList.add("on"); state.gender = b.dataset.g; loadGrid();
});
$("#btnNew").onclick = async () => {
  const g = prompt("Nouvel influenceur : F (femme) ou M (homme) ?", "F");
  if (g === null) return;
  const r = await api("/api/influencers/new", {method: "POST", body: {gender: g.trim().toUpperCase()}});
  toast("Influenceur créé — voix et portrait en cours"); loadGrid(); openProfile(r.id);
};

async function loadGrid() {
  const p = new URLSearchParams();
  if (state.gender === "fav") p.set("fav", "1"); else if (state.gender) p.set("gender", state.gender);
  if (state.q) p.set("q", state.q);
  const list = await api("/api/influencers?" + p);
  $("#grid").innerHTML = list.map(i => `
    <div class="card" data-id="${i.id}">
      <div class="ring"></div>
      <div class="ph ${i.portrait_url ? "" : "empty"}" style="${i.portrait_url ? `background-image:url('${i.portrait_url}')` : ""}">
        ${i.portrait_url ? "" : esc(i.name.split(" ").map(w => w[0]).join(""))}</div>
      <div class="flags">${i.favorite ? '<span class="flag fav">★</span>' : ""}${i.voice_url ? `<span class="flag" title="${i.voice_source === "clone" ? "Voix clonée" : "Qualité estimée de la voix"}" style="color:${i.voice_score == null ? "#ccc" : i.voice_score >= 80 ? "#7ef0a6" : i.voice_score >= 65 ? "#f6d77a" : "#ff9b9b"}">${i.voice_source === "clone" ? "🧬" : "🎙"} ${i.voice_score == null ? "" : Math.round(i.voice_score)}</span>` : ""}${i.posts ? `<span class="flag">▶ ${i.posts}</span>` : ""}</div>
      <div class="info"><div class="name">${esc(i.name)}, ${i.age}</div>
        <div class="handle">@${esc(i.handle)} · ${esc(i.city)}</div>
        <span class="niche">${esc(i.niche)}</span></div>
    </div>`).join("") || `<div class="empty-state">Aucun influenceur.</div>`;
  $$(".card").forEach(c => c.onclick = () => openProfile(+c.dataset.id));
}

// ------------------------------------------------------------ fiche
$("#drawer").addEventListener("click", e => { if (e.target.dataset.close !== undefined) closeProfile(); });
document.addEventListener("keydown", e => { if (e.key === "Escape") closeProfile(); });
function closeProfile() { $("#drawer").classList.add("hidden"); state.openId = null; if (state.view === "grid") loadGrid(); }

async function openProfile(id) {
  state.openId = id;
  const i = await api("/api/influencers/" + id);
  const p = i.persona || {};
  const t = Date.now();
  $("#drawerPanel").innerHTML = `
    <button class="close" data-close>×</button>
    <div class="prof">
      <div>
        <div class="pic" style="${i.portrait_url ? `background-image:url('${i.portrait_url}?${t}')` : ""}"></div>
        <div class="row">
          <button class="ghost" id="pNew">↻ Nouveau portrait</button>
          <button class="ghost" id="pFav">${i.favorite ? "★ Favori" : "☆ Favori"}</button>
        </div>
        <div class="box"><h3>🖼 Portrait 16:9 (vidéos longues)</h3>
          ${i.portrait_wide_url ? `<div class="wide" style="background-image:url('${i.portrait_wide_url}?${t}')"></div>` : `<div class="muted" style="font-size:13px">Créé automatiquement à la première vidéo longue.</div>`}
          <div class="row"><button class="ghost" id="pWide">${i.portrait_wide_url ? "↻ Nouveau portrait 16:9" : "Créer le portrait 16:9"}</button>
            <button class="ghost" id="pLong">🎬 Vidéo longue 16:9</button></div>
        </div>
        <div class="box"><h3>🎞 Clip de base (mode rapide)</h3>
          ${i.base_clip_url || i.base_clip_wide_url ? `<div class="row">${i.base_clip_url ? `<video src="${i.base_clip_url}" muted loop autoplay playsinline style="width:45%;border-radius:10px"></video>` : ""}
            ${i.base_clip_wide_url ? `<video src="${i.base_clip_wide_url}" muted loop autoplay playsinline style="width:100%;border-radius:10px"></video>` : ""}</div>`
            : `<div class="muted" style="font-size:13px">Créé automatiquement à la première vidéo en mode rapide : quelques secondes de mouvements naturels, bouche fermée. LatentSync n'anime ensuite que les lèvres.</div>`}
          <div class="row"><button class="ghost" id="bReset">↻ Refaire le clip de base</button></div>
        </div>
        <div class="box"><h3>🎙 Voix</h3>
          ${i.voice_url ? `<audio controls src="${i.voice_url}?${t}"></audio>` : `<div class="muted">Voix en cours de création…</div>`}
          ${i.voice_score != null ? `<div style="font-size:13px;margin-top:6px"><b>Qualité estimée : ${Math.round(i.voice_score)}/100</b>
            ${i.voice_info ? `<span class="muted"> — ${i.voice_info.intelligibilite != null ? "intelligibilité " + i.voice_info.intelligibilite + " %, " : ""}débit ${i.voice_info.debit} mots/s${i.voice_info.candidates ? ", candidates notées " + i.voice_info.candidates.join(" / ") : ""}</span>` : ""}
            ${i.voice_info && i.voice_info.transcription ? `<div class="muted" style="font-size:12px">Whisper a entendu : « ${esc(i.voice_info.transcription)} »</div>` : ""}</div>`
            : i.voice_url ? `<div class="muted" style="font-size:12px;margin-top:6px">Voix créée par une ancienne version (non notée) : « Recréer la voix » pour l'optimiser.</div>` : ""}
          <label>Description de la voix (Qwen3-TTS VoiceDesign)</label>
          <textarea id="fVoice">${esc(i.voice_instruct)}</textarea>
          <label>Phrase de référence</label>
          <textarea id="fRef">${esc(i.voice_ref_text)}</textarea>
          ${i.voice_source === "clone" ? `<div class="muted" style="font-size:12px;margin-top:6px">🧬 Voix clonée${(() => { try { const c = JSON.parse(i.voice_consent || "{}"); return c.date ? " le " + esc(c.date) + (c.fichier ? " depuis « " + esc(c.fichier) + " »" : "") + " — consentement attesté" : ""; } catch (e) { return ""; } })()}</div>
            ${i.voice_test_url ? `<label>Phrase test avec la voix clonée</label><audio controls src="${i.voice_test_url}?${t}"></audio>` : ""}`
          : i.voice_source === "copie" ? `<div class="muted" style="font-size:12px;margin-top:6px">🔁 Voix copiée d'un autre influenceur</div>` : ""}
          <div class="row"><button class="ghost" id="vNew">↻ ${["clone", "copie"].includes(i.voice_source) ? "Remplacer par une voix inventée" : "Recréer la voix"}</button>
            <button class="ghost" id="vCloneBtn">🧬 Cloner une voix…</button></div>
          <div id="vCloneBox" class="hidden" style="border-top:1px solid var(--line);margin-top:8px;padding-top:8px">
            <label>Extrait audio ou vidéo (idéal : 10 à 30 s de parole nette, une seule voix, sans musique)</label>
            <input type="file" id="cFile" accept="audio/*,video/*,.wav,.mp3,.m4a,.flac,.ogg,.mp4">
            <label>Texte exact prononcé (facultatif : sinon Whisper le retranscrit et choisit le meilleur passage)</label>
            <textarea id="cText" style="min-height:50px"></textarea>
            <label class="check" style="display:flex;gap:8px;align-items:flex-start;color:var(--text);font-size:13px;margin-top:8px">
              <input type="checkbox" id="cConsent" style="width:auto;margin-top:3px">
              <span>Je certifie que cette voix est la mienne, ou que la personne m'a donné son accord pour la cloner et l'utiliser dans des vidéos générées par IA.</span></label>
            <div class="row"><button class="btn" id="cGo">Cloner cette voix</button></div>
          </div>
          <div class="row" style="align-items:center"><select id="vCopyFrom" style="flex:1"><option value="">Copier la voix d'un autre influenceur…</option></select>
            <button class="ghost" id="vCopy">Copier</button></div>
        </div>
      </div>
      <div>
        <h2>${esc(i.name)} <span class="muted" style="font-weight:400">· ${i.age} ans · ${esc(i.city)}</span></h2>
        <div class="muted">@${esc(i.handle)} — ${esc(i.niche)}</div>

        <div class="box" style="margin-top:14px"><h3>🎬 Nouveau Short (9:16)</h3>
          <label>Sujet</label>
          <input id="vTopic" placeholder="Laisse vide pour un sujet choisi par l'IA">
          <div class="chips" id="topicChips" style="margin-top:8px">${(p.topics || []).map(x => `<span class="chip">${esc(x)}</span>`).join("")}
            <span class="chip" id="moreTopics">✨ Autres idées</span></div>
          <label>Texte parlé (optionnel — sinon écrit par l'IA)</label>
          <textarea id="vScript" placeholder="Colle ici ton propre texte si tu veux…"></textarea>
          <div class="row">
            <div style="flex:1"><label>Durée visée</label>
              <select id="vSec"><option>15</option><option>20</option><option selected>30</option><option>45</option><option>60</option></select></div>
            <div style="flex:3"><label>Consignes (ton, appel à l'action…)</label><input id="vExtra"></div>
          </div>
          <label class="check" style="display:flex;gap:8px;align-items:center;color:var(--text)"><input type="checkbox" id="vPrev" style="width:auto"> Aperçu rapide sans animation labiale</label>
          <div class="row"><button class="btn" id="vGo">Générer la vidéo</button></div>
        </div>

        <div class="box"><h3>Vidéos</h3>
          <div class="posts">${i.posts_list.map(po => `
            <div class="post">${po.video_url ? `<video src="${po.video_url}" controls preload="metadata"></video>` : `<div class="muted">${esc(po.topic || "Sans titre")}</div>`}
              <div class="meta"><span class="pill ${esc(po.status)}">${esc(po.status)}</span> <span class="pill">${po.format === "long" ? "16:9" : "9:16"}</span> ${esc(po.topic || "")}</div>
              ${po.caption ? `<div class="muted" style="font-size:12px">${esc(po.caption)} <span style="color:#8fb4ff">${esc(po.hashtags || "")}</span></div>` : ""}
              <div class="row"><button class="ghost" data-del="${po.id}">Supprimer</button>${po.video_url ? `<a class="ghost" href="${po.video_url}" download>Télécharger</a>` : ""}</div>
            </div>`).join("") || `<div class="muted">Aucune vidéo pour l'instant.</div>`}</div>
        </div>

        <div class="box"><h3>Personnage</h3>
          <label>Nom</label><input id="fName" value="${esc(i.name)}">
          <label>Bio</label><textarea id="fBio">${esc(i.bio)}</textarea>
          <label>Personnalité</label><input id="fPerso" value="${esc(p.personality)}">
          <label>Façon de parler</label><input id="fSpeech" value="${esc(p.speech_style)}">
          <label>Phrase signature</label><input id="fCatch" value="${esc(p.catchphrase)}">
          <label>Prompt du portrait</label><textarea id="fPrompt" style="min-height:110px">${esc(i.portrait_prompt)}</textarea>
          <div class="row"><button class="ghost" id="fSave">Enregistrer</button><span class="grow"></span>
            <button class="ghost" id="fDel" style="color:var(--err)">Supprimer l'influenceur</button></div>
        </div>
        ${i.jobs.length ? `<div class="box"><h3>Tâches récentes</h3>${i.jobs.map(j => `<div class="muted" style="font-size:13px">#${j.id} ${KIND[j.kind]} — ${STATUS[j.status]} — ${esc(j.progress || "")}${j.error ? ` <span class="ko">${esc(j.error.slice(0, 200))}</span>` : ""}</div>`).join("")}</div>` : ""}
      </div>
    </div>`;
  $("#drawer").classList.remove("hidden");

  const save = () => api("/api/influencers/" + id, {method: "POST", body: {
    name: $("#fName").value, bio: $("#fBio").value, portrait_prompt: $("#fPrompt").value,
    voice_instruct: $("#fVoice").value, voice_ref_text: $("#fRef").value,
    persona: {personality: $("#fPerso").value, speech_style: $("#fSpeech").value, catchphrase: $("#fCatch").value}}});
  $("#fSave").onclick = async () => { await save(); toast("Enregistré"); };
  $("#pFav").onclick = async () => { await api("/api/influencers/" + id, {method: "POST", body: {favorite: i.favorite ? 0 : 1}}); openProfile(id); };
  $("#bReset").onclick = async () => { await api(`/api/influencers/${id}/reset_base`, {method: "POST", body: {}}); toast("Le clip de base sera refait à la prochaine vidéo"); openProfile(id); };
  $("#pWide").onclick = async () => { await save(); await api(`/api/influencers/${id}/portrait`, {method: "POST", body: {new_seed: false, wide: true}}); toast("Portrait 16:9 en file"); };
  $("#pLong").onclick = () => { closeProfile(); state.longInf = id; show("long"); };
  $("#pNew").onclick = async () => { await save(); await api(`/api/influencers/${id}/portrait`, {method: "POST", body: {new_seed: true}}); toast("Nouveau portrait en file"); };
  $("#vNew").onclick = async () => {
    const isClone = ["clone", "copie"].includes(i.voice_source);
    if (isClone && !confirm("Remplacer la voix clonée par une voix inventée d'après la description ?")) return;
    await save(); await api(`/api/influencers/${id}/voice`, {method: "POST", body: {replace_clone: isClone}}); toast("Nouvelle voix en file");
  };
  $("#vCloneBtn").onclick = () => $("#vCloneBox").classList.toggle("hidden");
  $("#cGo").onclick = async () => {
    const f = $("#cFile").files[0];
    if (!f) return toast("Choisis d'abord un fichier audio");
    if (!$("#cConsent").checked) return toast("Coche l'attestation pour cloner une voix", 4000);
    const fd = new FormData(); fd.append("file", f); fd.append("text", $("#cText").value); fd.append("consent", "1");
    try { await api(`/api/influencers/${id}/clone`, {method: "POST", body: fd}); toast("Clonage en file — la voix sera testée et notée"); openProfile(id); }
    catch (e) { toast(e.message, 5000); }
  };
  api("/api/influencers").then(all => {
    $("#vCopyFrom").innerHTML += all.filter(x => x.id !== id && x.voice_url)
      .map(x => `<option value="${x.id}">${esc(x.name)}${x.voice_score != null ? " — " + Math.round(x.voice_score) + "/100" : ""}${x.voice_source === "clone" ? " (clonée)" : ""}</option>`).join("");
  });
  $("#vCopy").onclick = async () => {
    const from = $("#vCopyFrom").value;
    if (!from) return toast("Choisis l'influenceur dont copier la voix");
    try { await api(`/api/influencers/${id}/copy_voice`, {method: "POST", body: {from: +from}}); toast("Voix copiée"); openProfile(id); }
    catch (e) { toast(e.message, 4000); }
  };
  $("#fDel").onclick = async () => { if (!confirm(`Supprimer ${i.name} et toutes ses vidéos ?`)) return; await api("/api/influencers/" + id, {method: "DELETE"}); closeProfile(); };
  $$("#topicChips .chip").forEach(c => { if (c.id !== "moreTopics") c.onclick = () => $("#vTopic").value = c.textContent; });
  $("#moreTopics").onclick = async () => {
    $("#moreTopics").textContent = "…";
    const r = await api(`/api/influencers/${id}/topics`, {method: "POST", body: {}});
    if (!r.ok) toast("Ollama indisponible : " + (r.error || ""));
    $("#topicChips").innerHTML = r.topics.map(x => `<span class="chip">${esc(x)}</span>`).join("");
    $$("#topicChips .chip").forEach(c => c.onclick = () => $("#vTopic").value = c.textContent);
  };
  $$("[data-del]").forEach(b => b.onclick = async () => { await api("/api/posts/" + b.dataset.del, {method: "DELETE"}); openProfile(id); });
  $("#vGo").onclick = async () => {
    await api("/api/posts", {method: "POST", body: {influencer_id: id, topic: $("#vTopic").value, script: $("#vScript").value,
      seconds: $("#vSec").value, extra: $("#vExtra").value, preview: $("#vPrev").checked}});
    toast("Vidéo en file — suis l'avancement dans Tâches"); openProfile(id);
  };
}

// ------------------------------------------------------------ fil
async function loadFeed() {
  const posts = await api("/api/posts");
  $("#feed").innerHTML = posts.map(p => `
    <div class="fitem">
      <div class="fh"><div class="av" style="${p.portrait_url ? `background-image:url('${p.portrait_url}')` : ""}"></div>
        <div><b>${esc(p.name)}</b>${p.voyage ? `<span class="vbadge">⏳ ${esc(p.voyage.label)}</span>` : ""}<div class="muted" style="font-size:12px">@${esc(p.handle)}</div></div></div>
      <video src="${p.video_url}" controls preload="metadata"></video>
      <div class="cap" style="margin-top:8px">${esc(p.caption || p.topic || "")} <span class="tags">${esc(p.hashtags || "")}</span>
        ${p.description ? `<div class="row"><button class="ghost" data-copy="${p.id}">Copier la description</button><a class="ghost" href="${p.video_url}" download>Télécharger</a></div>` : ""}</div>
    </div>`).join("") || `<div class="empty-state">Aucune vidéo encore. Ouvre un influenceur et clique sur « Générer la vidéo ».</div>`;
  bindCopy(posts);
}

function bindCopy(list) {
  $$("[data-copy]").forEach(b => b.onclick = () => { const p = list.find(x => x.id == b.dataset.copy); copyText(p.description || ""); });
}

// ------------------------------------------------------------ vidéos longues
let longMode = "topic", longInfs = [];
$$("#lMode button").forEach(b => b.onclick = () => {
  $$("#lMode button").forEach(x => x.classList.remove("on")); b.classList.add("on"); longMode = b.dataset.m;
  $("#lTopicBox").classList.toggle("hidden", longMode !== "topic"); $("#lTextBox").classList.toggle("hidden", longMode !== "text");
});
$("#lText").oninput = () => {
  const w = ($("#lText").value.trim().match(/\S+/g) || []).length;
  $("#lCount").textContent = w ? `${w} mots — environ ${Math.max(1, Math.round(w / 145))} min de vidéo` : "";
};
$("#lInf").onchange = () => { state.longInf = +$("#lInf").value; longChips(); };
function longChips() {
  const i = longInfs.find(x => x.id == $("#lInf").value);
  $("#lChips").innerHTML = i ? (i.persona.topics || []).map(t => `<span class="chip">${esc(t)}</span>`).join("") : "";
  $$("#lChips .chip").forEach(c => c.onclick = () => $("#lTopic").value = c.textContent);
}
$("#lGo").onclick = async () => {
  const body = {influencer_id: +$("#lInf").value, format: "long", preview: $("#lPrev").checked};
  if (longMode === "text") { body.script = $("#lText").value; if (!body.script.trim()) return toast("Colle d'abord un texte"); }
  else { body.topic = $("#lTopic").value; body.minutes = +$("#lMin").value; body.extra = $("#lExtra").value;
         if (!body.topic.trim()) return toast("Indique un sujet (ou clique une idée)"); }
  try { await api("/api/posts", {method: "POST", body}); toast("Vidéo longue en file — suis l'avancement ici ou dans Tâches");
        $("#lText").value = ""; $("#lTopic").value = ""; $("#lCount").textContent = ""; loadLong(); }
  catch (e) { toast(e.message, 4000); }
};
async function loadLong() {
  if (!longInfs.length || state.longInf) {
    longInfs = await api("/api/influencers");
    const cur = state.longInf || +$("#lInf").value || (longInfs[0] && longInfs[0].id);
    $("#lInf").innerHTML = longInfs.map(i => `<option value="${i.id}" ${i.id == cur ? "selected" : ""}>${esc(i.name)} — ${esc(i.niche)}</option>`).join("");
    state.longInf = null; longChips();
  }
  const posts = await api("/api/posts?format=long&all=1");
  // ne redessine que si quelque chose a changé (sinon la vidéo en cours de lecture serait coupée)
  const sig = JSON.stringify(posts.map(p => [p.id, p.status, p.video, p.description, p.job]));
  if (sig === state.longSig) return;
  state.longSig = sig;
  $("#longFeed").innerHTML = posts.map(p => `
    <div class="litem">
      ${p.video_url ? `<video src="${p.video_url}" controls preload="metadata"></video>` :
        `<div class="ph169" style="flex-direction:column;gap:6px;padding:16px;text-align:center">
           <div>${["erreur", "interrompue"].includes(p.status) ? "⚠ " + esc(p.status) : "⏳ " + esc(p.status || "en file")}</div>
           ${p.job ? `<div style="font-size:12px">${esc(p.job.status === "running" ? p.job.progress || "" : p.job.status === "queued" ? "en attente : " + (p.job.progress || "") : "")}</div>` : ""}
           ${p.job && p.job.error ? `<div style="font-size:11px;color:var(--err);max-height:70px;overflow:auto">${esc(p.job.error.slice(0, 300))}</div>` : ""}
           ${["erreur", "interrompue"].includes(p.status) ? `<button class="btn" data-resume="${p.id}">Reprendre</button>` : ""}
         </div>`}
      <div class="body"><h4>${esc(p.topic || "Vidéo longue")}${p.voyage ? `<span class="vbadge">⏳ ${esc(p.voyage.label)}</span>` : ""}</h4>
        <div class="muted" style="font-size:12px">${esc(p.name)} · @${esc(p.handle)} · <span class="pill ${esc(p.status)}">${esc(p.status)}</span></div>
        ${p.description ? `<div class="desc">${esc(p.description)}</div>` : ""}
        <div class="row">${p.description ? `<button class="ghost" data-copy="${p.id}">Copier la description</button>` : ""}
          ${p.video_url ? `<a class="ghost" href="${p.video_url}" download>Télécharger la vidéo</a>` : ""}
          ${p.srt_url && p.video_url ? `<a class="ghost" href="${p.srt_url}" download>Sous-titres .srt</a>` : ""}
          <button class="ghost" data-ldel="${p.id}">Supprimer</button></div>
      </div>
    </div>`).join("") || `<div class="empty-state">Aucune vidéo longue pour l'instant.</div>`;
  bindCopy(posts);
  $$("[data-resume]").forEach(b => b.onclick = async () => { await api(`/api/posts/${b.dataset.resume}/resume`, {method: "POST", body: {}}); toast("Reprise en file (les segments déjà animés sont gardés)"); state.longSig = null; loadLong(); });
  $$("[data-ldel]").forEach(b => b.onclick = async () => { if (confirm("Supprimer cette vidéo ?")) { await api("/api/posts/" + b.dataset.ldel, {method: "DELETE"}); state.longSig = null; loadLong(); } });
}

// ------------------------------------------------------------ voyages dans le temps
let tFmt = "short", tLoaded = false;
$$("#tFmt button").forEach(b => b.onclick = () => {
  $$("#tFmt button").forEach(x => x.classList.remove("on")); b.classList.add("on"); tFmt = b.dataset.f;
  $("#tMinBox").classList.toggle("hidden", tFmt !== "long");
});
async function startVoyage(voy, topic) {
  const body = {influencer_id: +$("#tInf").value, format: tFmt, voyage: voy, topic: topic || "",
                minutes: +$("#tMin").value, preview: $("#tPrev").checked};
  try { await api("/api/posts", {method: "POST", body}); toast("Voyage en file — la vidéo apparaîtra dans " + (tFmt === "long" ? "Vidéos longues" : "Shorts")); }
  catch (e) { toast(e.message, 4000); }
}
async function loadVoyage() {
  if (tLoaded) return;
  const [infs, v] = await Promise.all([api("/api/influencers"), api("/api/voyages")]);
  $("#tInf").innerHTML = infs.map(i => `<option value="${i.id}">${esc(i.name)} — ${esc(i.niche)}</option>`).join("");
  $("#tPresets").innerHTML = v.presets.map(p => `<div class="voycard" data-k="${p.key}"><div class="era">${esc(p.era)}</div>
    <div class="lab">${esc(p.label)}</div><div class="pl">${esc(p.place)}</div></div>`).join("");
  $$("#tPresets .voycard").forEach(c => c.onclick = () => {
    const p = v.presets.find(x => x.key === c.dataset.k);
    if (confirm(`Envoyer ${$("#tInf").selectedOptions[0].text.split(" — ")[0]} à ${p.place}, ${p.era} ?`)) startVoyage(p.key, $("#tTopic").value);
  });
  $("#tGoFree").onclick = () => {
    if (!$("#tEra").value.trim() || !$("#tPlace").value.trim()) return toast("Indique une époque et un lieu");
    startVoyage({era: $("#tEra").value, place: $("#tPlace").value}, $("#tTopic").value);
  };
  tLoaded = true;
}

// ------------------------------------------------------------ tâches
$("#btnFree").onclick = async () => { const r = await api("/api/gpu/free", {method: "POST", body: {}}); toast(r.tts_killed ? "Qwen3-TTS fantôme arrêté, VRAM libérée" : "ComfyUI déchargé"); loadGpu(); };
async function loadGpu() {
  const g = await api("/api/gpu");
  $("#gpuInfo").textContent = g.ok ? `${g.name} : ${(g.used / 1024).toFixed(1)} / ${(g.total / 1024).toFixed(1)} Go utilisés` +
    (g.procs.length ? " — " + g.procs.map(p => p.mb != null ? `${p.name} ${(p.mb / 1024).toFixed(1)} Go` : p.name).join(", ") : " — aucun programme IA ne l'occupe") : "";
}
$("#btnRetry").onclick = async () => { await api("/api/jobs/retry", {method: "POST", body: {}}); loadJobs(); };
$("#btnClear").onclick = async () => { await api("/api/jobs/clear", {method: "POST", body: {}}); loadJobs(); };
$("#btnDiag").onclick = async () => {
  toast("Rapport en cours…");
  const r = await api("/api/diagnostic", {method: "POST", body: {}});
  const a = document.createElement("a"); a.href = "/api/diagnostic/" + r.file; a.download = r.file; document.body.appendChild(a); a.click(); a.remove();
  toast("Rapport téléchargé : " + r.file + " (aussi dans data\\diagnostics)", 5000);
};
$("#btnLog").onclick = async () => { const l = $("#log"); l.classList.toggle("hidden"); if (!l.classList.contains("hidden")) l.textContent = (await api("/api/log")).join("\n"); };
async function loadComfyState() {
  const c = await api("/api/comfy/state");
  $("#comfyState").innerHTML = `<b>ComfyUI</b> (${esc(c.url)}) : ${c.up ? `<span class="ok">répond</span>${c.version ? " — version " + esc(c.version) : ""}`
      : `<span class="ko">ne répond pas</span>${c.http ? " (HTTP " + c.http + (c.server ? ", serveur « " + esc(c.server) + " »" : "") + ")" : ""}${c.error ? " — " + esc(c.error) : ""}`}
    ${c.running != null ? ` — file : <b>${c.running}</b> en cours, <b>${c.pending}</b> en attente` : ""}
    ${c.owned ? " — lancé par l'appli" : c.up ? " — lancé en dehors de l'appli" : ""}${c.args ? " — options : " + esc(c.args) : ""}
    ${c.running || c.pending ? ` <button class="ghost" id="comfyClear">Vider la file de ComfyUI</button>` : ""}
    ${c.log ? `<details style="margin-top:6px"><summary class="muted">Dernières lignes de ComfyUI</summary><pre class="log" style="max-height:160px">${esc(c.log)}</pre></details>` : ""}`;
  const b = $("#comfyClear");
  if (b) b.onclick = async () => { if (confirm("Vider la file de ComfyUI et interrompre le calcul en cours ?")) { await api("/api/comfy/clear", {method: "POST", body: {}}); toast("File de ComfyUI vidée"); loadComfyState(); } };
}
async function loadJobs() {
  loadGpu().catch(() => {});
  if (!document.querySelector("#comfyState details[open]")) loadComfyState().catch(() => {});
  const js = await api("/api/jobs");
  $("#jobs").innerHTML = js.map(j => `
    <div class="job"><span class="muted">#${j.id}</span><span class="k">${KIND[j.kind] || j.kind}</span>
      <span>${esc(j.name || (j.kind === "voices" ? `lot de ${(j.params && j.params.ids || []).length} voix` : ""))} <span class="muted">— ${esc(j.progress || "")}</span></span>
      <span style="display:flex;gap:6px;align-items:center"><span class="st ${j.status}">${STATUS[j.status]}</span>
        ${j.status === "queued" || j.status === "running" ? `<button class="ghost" data-cancel="${j.id}">Annuler</button>` : ""}</span>
      ${j.error ? `<div class="err">${esc(j.error)}</div>` : ""}
    </div>`).join("") || `<div class="empty-state">Aucune tâche.</div>`;
  $$("[data-cancel]").forEach(b => b.onclick = async () => { await api(`/api/jobs/${b.dataset.cancel}/cancel`, {method: "POST", body: {}}); loadJobs(); });
}

// ------------------------------------------------------------ réglages
const FIELDS = [
  ["ComfyUI", [
    ["comfy_url", "Adresse de ComfyUI"], ["comfy_dir", "Dossier ComfyUI (contient main.py) — pour le démarrage automatique"],
    ["comfy_python", "Python de ComfyUI (vide = détection auto)"], ["comfy_autostart", "Démarrer ComfyUI automatiquement", "bool"],
    ["portrait_width", "Largeur portrait", "int"], ["portrait_height", "Hauteur portrait", "int"]]],
  ["Vitesse de l'animation", [
    ["base_engine", "Clip de base : auto = LTX s'il est installé, sinon photo animée ; photo = sans LTX (petites cartes, aucun téléchargement de 40 Go) ; ltx = toujours LTX", "sel:auto|photo|ltx"],
    ["talk_engine", "Moteur : rapide = LatentSync ne recalcule que la bouche (5 à 10× plus rapide) ; complet = LTX recalcule toute l'image", "sel:rapide|complet"],
    ["lipsync_version", "Version de LatentSync (auto = 1.6 si 18 Go de VRAM ou plus, sinon 1.5)", "sel:auto|1.6|1.5"],
    ["lipsync_steps", "Pas de calcul LatentSync (20 conseillé ; moins = plus rapide)", "int"],
    ["base_seconds", "Durée du clip de base de chaque influenceur (s)", "int"],
    ["broll_ratio", "Plans d'illustration dans les vidéos longues (% des tranches, 0 = aucun)", "int"],
    ["broll_shorts", "Plans d'illustration aussi dans les Shorts", "bool"]]],
  ["Animation labiale", [
    ["talk_prompt", "Prompt d'animation", "text"], ["talk_fps", "Images/seconde du workflow", "int"],
    ["talk_frame_rule", "Règle du nombre d'images", "sel:ltx|wan|none"], ["talk_max_seconds", "Durée max d'un segment (s)", "int"],
    ["watch_enabled", "Surveiller la mémoire vidéo pendant l'animation (vider, couper, --lowvram, résolution réduite si saturée)", "bool"],
    ["comfy_args", "Options de lancement de ComfyUI (--lowvram est ajouté tout seul si nécessaire)"],
    ["watch_grace_s", "Temps laissé au chargement du modèle avant de surveiller (s)", "int"],
    ["watch_stall_s", "Calcul considéré bloqué après (s sans avancer)", "int"]]],
  ["Voix (Qwen3-TTS)", [
    ["tts_python", "python.exe de l'environnement qwen_env"], ["tts_model_design", "Modèle VoiceDesign"],
    ["tts_model_base", "Modèle de clonage (Base)"], ["tts_language", "Langue"],
    ["tts_batch", "Voix créées en même temps sur le GPU (réduit tout seul si la mémoire manque)", "int"],
    ["voice_candidates", "Candidates par voix (la mieux notée est gardée ; plus = meilleur mais plus long)", "int"],
    ["voice_min_score", "Note minimale (en dessous : seconde chance automatique avec 5 candidates)", "int"],
    ["asr_model", "Modèle Whisper pour noter l'intelligibilité"],
    ["speech_verify", "Vidéos : réécouter chaque phrase et refaire celles mal prononcées", "bool"]]],
  ["Texte des vidéos", [["llm_engine", "Moteur (auto = Claude Code s'il est installé, sinon Ollama)", "sel:auto|claude|ollama"],
    ["claude_cli", "Chemin de Claude Code (vide = recherche automatique)"], ["claude_model", "Modèle Claude (vide = celui par défaut)"],
    ["ollama_url", "Adresse d'Ollama (secours)"], ["ollama_model", "Modèle Ollama", "model"], ["script_seconds", "Durée par défaut (s)", "int"]]],
  ["Vidéos longues 16:9", [["long_minutes", "Durée visée par défaut (min)", "int"], ["talk_long_size", "Taille d'animation (largeur x hauteur)"],
    ["long_subtitles", "Sous-titres incrustés (un .srt est toujours fourni)", "bool"], ["long_jumpcut_zoom", "Léger zoom alterné à chaque raccord", "bool"]]],
  ["Voyages dans le temps", [["voyage_mode", "Forme des voyages : film = mini-film en plans (lieux, personnages, mouvements) avec la voix off de l'influenceur, sans synchronisation labiale ; selfie = l'influenceur parle face caméra (lèvres synchronisées)", "sel:film|selfie"],
    ["voyage_edit_model", "Modèle de mise en scène : 4b = FLUX.2 Klein 4B (Apache 2.0, usage commercial autorisé) ; 9b = meilleur rendu mais licence NON commerciale (pas de vidéos monétisées)", "sel:4b|9b"]]],
  ["Robustesse", [["auto_retry", "Nouveaux essais automatiques après une erreur passagère", "int"],
    ["auto_resume", "Au démarrage, reprendre automatiquement les vidéos interrompues", "bool"],
    ["prevent_sleep", "Empêcher la mise en veille de Windows pendant un rendu", "bool"]]],
  ["Descriptions", [["signature", "Ajouter la mention de l'outil aux descriptions", "bool"], ["signature_text", "Texte de la mention", "text"]]],
  ["Montage", [["ffmpeg", "Chemin de ffmpeg (vide = PATH)"], ["subtitles", "Sous-titres incrustés (Shorts)", "bool"],
    ["ai_label", "Mention « généré par IA » incrustée (recommandé)", "bool"], ["ai_label_text", "Texte de la mention"]]],
];
async function loadHardware() {
  try {
    const h = await api("/api/hardware");
    const gb = x => x ? (x / 1024).toFixed(0) + " Go" : "?";
    $("#hwInfo").innerHTML = h.gpu
      ? `${esc(h.gpu)} — ${gb(h.vram_mb)} de VRAM, ${gb(h.ram_mb)} de RAM${h.blackwell ? " (RTX 50 : PyTorch CUDA 12.8 installé pour LatentSync)" : ""}.<br>
         Profil conseillé : <b>${esc(h.suggested_label || "?")}</b> — appliqué : <b>${esc(h.profiles[h.current] || h.current || "aucun")}</b>`
      : "Carte NVIDIA non détectée (nvidia-smi absent).";
    const opts = Object.entries(h.profiles).map(([k, l]) => `<option value="${k}" ${k === (h.current || h.suggested) ? "selected" : ""}>${esc(l)}${k === h.suggested ? " — conseillé" : ""}</option>`);
    opts.push(`<option value="manuel" ${h.current === "manuel" ? "selected" : ""}>manuel (ne plus rien changer automatiquement)</option>`);
    $("#hwSel").innerHTML = opts.join("");
    $("#hwApply").onclick = async () => {
      try { await api("/api/hardware/apply", {method: "POST", body: {profile: $("#hwSel").value}}); toast("Profil appliqué"); loadSettings(); }
      catch (e) { toast(e.message, 5000); }
    };
  } catch (e) { $("#hwInfo").textContent = "Détection impossible : " + e.message; }
}

async function loadSettings() {
  const {settings: s, ollama_models} = await api("/api/settings");
  const st = await api("/api/status");
  const wf = (info) => info.ok ? `<span class="ok">✔ ${info.nodes} nœuds${info.load_audio ? " · audio ✔" : ""}${info.load_image ? " · image ✔" : ""}</span>` : `<span class="ko">✖ ${esc(info.error)}</span>`;
  let html = FIELDS.map(([title, fs]) => `<div class="box"><h3>${title}</h3>${fs.map(([k, label, type]) => {
    if (type === "bool") return `<label class="check"><input type="checkbox" name="${k}" ${s[k] ? "checked" : ""}> ${label}</label>`;
    if (type === "text") return `<label>${label}</label><textarea name="${k}">${esc(s[k])}</textarea>`;
    if (type && type.startsWith("sel:")) return `<label>${label}</label><select name="${k}">${type.slice(4).split("|").map(o => `<option ${s[k] === o ? "selected" : ""}>${o}</option>`).join("")}</select>`;
    if (type === "model") return `<label>${label}</label><input name="${k}" list="ollamaList" value="${esc(s[k])}"><datalist id="ollamaList">${ollama_models.map(m => `<option value="${esc(m)}">`).join("")}</datalist>`;
    return `<label>${label}</label><input name="${k}" value="${esc(s[k])}">`;
  }).join("")}</div>`).join("");
  html += `<div class="box"><h3>Workflows ComfyUI</h3>
    <label>Portrait — workflows/${esc(s.workflow_portrait)}</label><div class="wfinfo">${wf(st.workflow_portrait)}</div>
    <div class="row"><button type="button" class="ghost" data-imp="portrait">Importer le dernier workflow image exécuté dans ComfyUI</button>
      <label class="ghost" style="margin:0;cursor:pointer">Charger un JSON (API)<input type="file" accept=".json" data-up="portrait" hidden></label>
      <button type="button" class="ghost" id="wfReset">Revenir à Z-Image Turbo</button></div>
    <label>Parole / labial — workflows/${esc(s.workflow_talk)}</label><div class="wfinfo">${wf(st.workflow_talk)}</div>
    <div class="row"><button type="button" class="ghost" data-imp="talk">Importer le dernier workflow audio exécuté dans ComfyUI</button>
      <label class="ghost" style="margin:0;cursor:pointer">Charger un JSON (API)<input type="file" accept=".json" data-up="talk" hidden></label></div>
    <div class="row"><button type="button" class="btn" id="labialAuto">Installer maintenant l'animation labiale (LTX-2.3)</button></div>
    <div class="muted" style="font-size:13px">Récupère le workflow officiel « LTX-2.3 : Image Audio to Video », le règle en vertical, le convertit et télécharge ses modèles (≈ 40 Go, reprise possible). Au démarrage, elle se lance toute seule une fois les portraits et les voix terminés, pour ne pas ralentir la synthèse vocale.</div>
    <label class="check"><input type="checkbox" name="labial_auto" ${s.labial_auto ? "checked" : ""}> Installation automatique au démarrage</label></div>
    <div class="box"><h3>Matériel</h3>
      <div id="hwInfo" class="muted" style="font-size:13px">Détection…</div>
      <div class="row"><select id="hwSel"></select>
        <button type="button" class="ghost" id="hwApply">Appliquer ce profil</button></div>
      <div class="muted" style="font-size:12px">Le profil règle la taille d'animation, la durée des tranches, le clip de base (LTX ou photo animée), LatentSync 1.5/1.6, les lots de voix et --lowvram. Il est appliqué tout seul au premier démarrage et quand l'appli change de machine ; « manuel » le fige.</div></div>
    <div class="box"><h3>Démarrage</h3>
      <label class="check"><input type="checkbox" id="autostartBox"> Lancer l'appli à l'ouverture de session Windows (sans ouvrir le navigateur) : après un redémarrage du PC, la vidéo en cours reprend toute seule</label></div>
    <div class="box"><h3>Accélérations</h3>
      <div id="accelInfo" class="muted" style="font-size:13px"></div>
      <div class="row"><button type="button" class="ghost" onclick="installLipsync()">Installer LatentSync maintenant (mode rapide)</button>
        <button type="button" class="ghost" onclick="installSage()">Installer SageAttention dans ComfyUI</button></div>
      <div class="muted" style="font-size:12px">LatentSync s'installe dans son propre environnement (data\\engines, ~8 Go avec le modèle).
        SageAttention accélère ComfyUI ; s'il empêche ComfyUI de démarrer, il est retiré automatiquement.</div></div>
    <div class="box"><h3>Lots</h3>
      <div class="row"><button type="button" class="ghost" id="allPortraits">Générer les portraits manquants</button>
      <button type="button" class="ghost" id="allVoices">Créer les voix manquantes</button>
      <button type="button" class="ghost" id="allVoicesForce">Recréer toutes les voix</button>
      <button type="button" class="ghost" id="improveVoices">Améliorer les voix faibles ou non notées</button></div>
      ${st.voice_avg != null ? `<div class="muted" style="font-size:13px">Note moyenne des voix : ${Math.round(st.voice_avg)}/100 — ${st.voice_weak} voix faibles ou non notées.</div>` : ""}</div>
    <div><button class="btn" type="submit">Enregistrer les réglages</button></div>`;
  const f = $("#settingsForm"); f.innerHTML = html;
  loadHardware();
  f.onsubmit = async e => {
    e.preventDefault();
    const data = {};
    $$("[name]", f).forEach(el => data[el.name] = el.type === "checkbox" ? el.checked : el.value);
    await api("/api/settings", {method: "POST", body: data}); toast("Réglages enregistrés"); refreshStatus();
  };
  $$("[data-imp]", f).forEach(b => b.onclick = async () => {
    try { const r = await api("/api/workflows/import", {method: "POST", body: {kind: b.dataset.imp}}); toast("Workflow importé : " + r.file); loadSettings(); }
    catch (e) { toast(e.message, 5000); }
  });
  $$("[data-up]", f).forEach(inp => inp.onchange = async () => {
    const fd = new FormData(); fd.append("kind", inp.dataset.up); fd.append("file", inp.files[0]);
    try { const r = await api("/api/workflows/upload", {method: "POST", body: fd}); toast("Workflow chargé : " + r.file); loadSettings(); }
    catch (e) { toast(e.message, 5000); }
  });
  $("#labialAuto").onclick = () => { installLabial(); show("grid"); };
  $("#wfReset").onclick = async () => { await api("/api/workflows/reset_portrait", {method: "POST", body: {}}); loadSettings(); };
  $("#allPortraits").onclick = async () => { const r = await api("/api/portraits/all", {method: "POST", body: {missing_only: true}}); toast(r.count + " portraits en file"); };
  $("#allVoices").onclick = async () => { await api("/api/voices/all", {method: "POST", body: {}}); toast("Voix manquantes en file"); };
  api("/api/autostart").then(a => {
    const b = $("#autostartBox"); b.checked = a.enabled; b.disabled = !a.available;
    b.onchange = async () => { try { const r = await api("/api/autostart", {method: "POST", body: {enabled: b.checked}});
      toast(r.enabled ? "L'appli se lancera avec Windows" : "Lancement automatique désactivé"); } catch (e) { toast(e.message, 4000); b.checked = !b.checked; } };
  });
  Promise.all([api("/api/lipsync/status"), api("/api/sage/status")]).then(([l, g]) => {
    $("#accelInfo").innerHTML = `LatentSync : ${l.ready ? "<span class='ok'>prêt</span> (version " + esc(l.version) + ")" : l.running ? esc(l.step) : "<span class='ko'>non installé</span>"}
      — SageAttention : ${g.enabled ? "<span class='ok'>activé</span>" : g.running ? esc(g.step) : g.error ? "<span class='ko'>" + esc(g.error.slice(0, 200)) + "</span>" : "non installé"}`;
  });
  $("#improveVoices").onclick = async () => { const r = await api("/api/voices/improve", {method: "POST", body: {}}); toast(r.count + " voix à améliorer mises en file"); };
  $("#allVoicesForce").onclick = async () => { if (confirm("Recréer les 60 voix ?")) { await api("/api/voices/all", {method: "POST", body: {force: true}}); toast("Toutes les voix en file"); } };
}

// ------------------------------------------------------------ boucle
refreshStatus(); refreshLabial(); refreshLipsync(); loadGrid();
setInterval(() => {
  refreshStatus(); refreshLabial(); refreshLipsync();
  if (state.view === "jobs") loadJobs();
  if (state.view === "grid" && !state.openId) loadGrid();
  if (state.view === "long") loadLong();   // ne touche qu'à la liste : la saisie en cours n'est jamais effacée
}, 5000);
