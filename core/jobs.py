"""File de tâches GPU (une seule à la fois : 20 Go de VRAM partagés entre ComfyUI, Qwen3-TTS et Ollama)."""
import json
import os
import random
import shutil
import threading
import time
import traceback

from . import comfy, config, db, labial, llm, seed, tts, video

_wake = threading.Event()
_comfy_wait_until = 0.0
_job_wait = {}          # id de tâche -> heure avant laquelle on ne la reprend pas


class Wait(Exception):
    """La tâche attend une ressource (ex. modèles en téléchargement) : elle reste en file."""
_cancel = set()
LOG = []


def log(msg):
    line = time.strftime("%H:%M:%S ") + str(msg)
    LOG.append(line)
    del LOG[:-300]
    print(line, flush=True)


def rel(path):
    return os.path.relpath(path, config.MEDIA).replace("\\", "/")


def absmedia(relpath):
    return os.path.join(config.MEDIA, relpath) if relpath else None


# ---------------------------------------------------------------- file
def add(kind, influencer_id=None, post_id=None, params=None, priority=0):
    jid = db.x("INSERT INTO jobs (kind,influencer_id,post_id,params,priority,status,progress,created,updated) "
               "VALUES (?,?,?,?,?,'queued','En attente',?,?)",
               (kind, influencer_id, post_id, json.dumps(params or {}, ensure_ascii=False), priority,
                time.time(), time.time()))
    _wake.set()
    return jid


def set_progress(jid, text, status=None):
    if status:
        db.x("UPDATE jobs SET progress=?, status=?, updated=? WHERE id=?", (text, status, time.time(), jid))
    else:
        db.x("UPDATE jobs SET progress=?, updated=? WHERE id=?", (text, time.time(), jid))


def cancel(jid):
    _cancel.add(jid)
    j = db.q1("SELECT * FROM jobs WHERE id=?", (jid,))
    db.x("UPDATE jobs SET status='cancelled', progress='Annulée' WHERE id=? AND status='queued'", (jid,))
    if j and j.get("post_id") and j["status"] == "queued":
        db.update_post(j["post_id"], status="interrompue")


def retry_failed():
    db.x("UPDATE jobs SET status='queued', progress='Relancée', error=NULL WHERE status='error'")
    _wake.set()


def clear_finished():
    db.x("DELETE FROM jobs WHERE status IN ('done','cancelled')")


# ---------------------------------------------------------------- premier démarrage
def first_run():
    if db.count_influencers() > 0:
        return False
    people = seed.build_seed()
    ids = [db.insert_influencer(p) for p in people]
    log(f"Premier démarrage : {len(ids)} influenceurs créés (30 femmes, 30 hommes).")
    # 1) les portraits d'abord (rapides, visibles tout de suite)
    if config.get("auto_portraits_on_first_run"):
        for i in ids:
            add("portrait", influencer_id=i, priority=PRIO_PORTRAIT)
    # 2) puis les voix, par lots de 10 (le modèle n'est chargé qu'une fois par lot,
    #    et une vidéo demandée entre-temps peut passer entre deux lots)
    add_voice_batches(ids)
    return True


PRIO_VIDEO, PRIO_PORTRAIT, PRIO_VOICES = 10, 2, 0
VOICE_BATCH = 10


def add_voice_batches(ids, force=False, priority=PRIO_VOICES):
    for k in range(0, len(ids), VOICE_BATCH):
        add("voices", params={"ids": ids[k:k + VOICE_BATCH], "force": force}, priority=priority)


def migrate_queue():
    """Corrige une file créée par la version 1.0 : énorme lot de voix passé devant les portraits."""
    db.x("UPDATE jobs SET priority=? WHERE kind='portrait' AND status='queued' AND priority<?",
         (PRIO_PORTRAIT, PRIO_PORTRAIT))
    for j in db.q("SELECT * FROM jobs WHERE kind='voices' AND status='queued'"):
        ids = (j["params"] or {}).get("ids") or []
        if len(ids) > VOICE_BATCH or j["priority"] > PRIO_VOICES:
            db.x("DELETE FROM jobs WHERE id=?", (j["id"],))
            add_voice_batches(ids, bool((j["params"] or {}).get("force")))


# ---------------------------------------------------------------- exécutants
def before_comfy():
    """Qwen3-TTS ne doit plus occuper la carte graphique quand ComfyUI travaille."""
    tts.kill_leftover(log)
    comfy.ensure_started(log)


def do_portrait(job):
    inf = db.q1("SELECT * FROM influencers WHERE id=?", (job["influencer_id"],))
    params = job["params"] or {}
    before_comfy()
    wf = comfy.load_workflow(config.get("workflow_portrait"))
    wide = bool(params.get("wide"))
    s = params.get("seed") or (inf["seed"] if not params.get("new_seed") else random.randint(1, 2**31 - 1))
    prompt = (wide_prompt(inf["portrait_prompt"]) if wide else inf["portrait_prompt"]) + \
        (", " + params["extra"] if params.get("extra") else "")
    wf = comfy.patch(wf, {"prompt": prompt, "seed": s,
                          "negative": "cartoon, illustration, 3d render, plastic skin, deformed, extra fingers, text, watermark, blurry",
                          "width": config.get("wide_width" if wide else "portrait_width"),
                          "height": config.get("wide_height" if wide else "portrait_height"),
                          "prefix": f"influencer_studio/inf_{inf['id']:03d}{'_16x9' if wide else ''}"})
    set_progress(job["id"], "Génération du portrait 16:9…" if wide else "Génération du portrait…")
    files = comfy.run(wf, lambda m: set_progress(job["id"], m))
    item = comfy.pick(files, comfy.IMAGE_EXT)
    if not item:
        raise RuntimeError("Le workflow portrait n'a produit aucune image.")
    d = config.influencer_dir(inf["id"])
    dest = os.path.join(d, f"portrait{'_16x9' if wide else ''}_{int(time.time())}.png")
    comfy.download(item, dest)
    if wide:
        db.update_influencer(inf["id"], portrait_wide=rel(dest))
    else:
        db.update_influencer(inf["id"], portrait=rel(dest), seed=s)


def wide_prompt(p):
    """Version paysage (vidéo YouTube 16:9) du prompt de portrait : même personne, même graine."""
    p = p.replace("vertical smartphone photo", "horizontal 16:9 YouTube video frame")
    p = p.replace("Head and shoulders framing", "Medium shot from the chest up, person centered, background visible on both sides")
    p = p.replace("shot on a modern smartphone", "shot on a mirrorless camera for a YouTube video")
    return p + ", horizontal widescreen composition, YouTube talking-head setup"


def do_voices(job):
    """Crée les voix : plusieurs candidates par influenceur, notées (intelligibilité Whisper, débit, propreté),
    la meilleure est gardée. Les voix restées sous le seuil ont droit à une seconde chance automatique."""
    params = job["params"] or {}
    ids = params.get("ids") or [job["influencer_id"]]
    marks = ",".join("?" * len(ids))
    infs = db.q(f"SELECT * FROM influencers WHERE id IN ({marks})", ids)
    if not params.get("replace_clone"):
        infs = [i for i in infs if i.get("voice_source") not in ("clone", "copie")]   # voix clonées protégées
    if not params.get("force"):
        infs = [i for i in infs if not (i["voice_ref"] and os.path.exists(absmedia(i["voice_ref"])))]
    if not infs:
        return
    candidates = params.get("candidates") or config.get("voice_candidates")
    items = []
    for inf in infs:
        instruct, ref = inf["voice_instruct"], inf["voice_ref_text"] or ""
        if params.get("force") or params.get("retry"):
            # recréation : formulations à risque remplacées, phrase de référence enrichie si trop courte
            for bad, good in seed.RISKY.items():
                instruct = instruct.replace(bad, good)
            if len(ref.split()) < 25:
                ref = ref.rstrip() + seed.RICH_TAIL
            if (instruct, ref) != (inf["voice_instruct"], inf["voice_ref_text"]):
                db.update_influencer(inf["id"], voice_instruct=instruct, voice_ref_text=ref)
        out = os.path.join(config.influencer_dir(inf["id"]), f"voix_{int(time.time())}.wav")
        items.append({"id": inf["id"], "instruct": instruct, "text": ref, "out": out})
    errors, durations, weak, scores = [], [], [], []

    def on_prog(ev):
        st = ev.get("step")
        if st == "design":
            txt = (f"Création des voix : {ev['index']}/{ev['total']} "
                   f"({ev.get('candidates', 1)} candidates par voix, la meilleure est gardée)")
            if durations:
                avg = sum(durations) / len(durations)
                left = (ev["total"] - ev["index"] + 1) * avg
                txt += f" — {avg:.0f} s par voix, fin dans ~{max(1, round(left / 60))} min"
            set_progress(job["id"], txt)
        elif st == "design_done":
            if ev.get("seconds"):
                durations.append(ev["seconds"])
            sc = ev.get("score")
            db.update_influencer(ev["id"], voice_ref=rel(ev["out"]), voice_score=sc, voice_source="design",
                                 voice_consent=None, voice_test=None,
                                 voice_info={**(ev.get("details") or {}), "candidates": ev.get("scores")})
            if sc is not None:
                scores.append(sc)
                if sc < config.get("voice_min_score"):
                    weak.append(ev["id"])
        elif st == "design_error":
            errors.append(f"#{ev['id']} : {ev.get('error')}")
            log(f"Voix #{ev['id']} : {ev.get('error')}")

    set_progress(job["id"], f"Qwen3-TTS VoiceDesign : {len(items)} voix…" +
                 ("" if tts.is_loaded() else " (chargement du modèle)"))
    tts.design_voices(items, on_prog, log, candidates=candidates)
    if scores:
        log(f"Voix créées : note moyenne {sum(scores) / len(scores):.0f}/100 ({len(weak)} sous le seuil)")
    if weak and not params.get("retry"):
        log(f"Seconde chance automatique pour {len(weak)} voix faibles (5 candidates chacune).")
        add("voices", params={"ids": weak, "force": True, "retry": True, "candidates": 5}, priority=job.get("priority", 0))
    if errors:
        raise RuntimeError(f"{len(errors)} voix en échec : " + " | ".join(errors[:3]))


def do_voice_clone(job):
    """Clone une voix existante à partir d'un extrait audio (attestation de consentement obligatoire)."""
    params = job["params"] or {}
    inf = db.q1("SELECT * FROM influencers WHERE id=?", (job["influencer_id"],))
    if not params.get("consent"):
        raise RuntimeError("Clonage refusé : l'attestation de consentement n'a pas été cochée.")
    d = config.influencer_dir(inf["id"])
    stamp = int(time.time())
    src = os.path.join(d, f"clone_source_{stamp}.wav")
    set_progress(job["id"], "Conversion de l'extrait…")
    video.to_wav(absmedia(params["upload"]), src)
    out = os.path.join(d, f"voix_clone_{stamp}.wav")
    test_out = os.path.join(d, f"voix_clone_test_{stamp}.wav")

    def prog(ev):
        if ev.get("step") == "clone":
            set_progress(job["id"], {"ref": f"Extrait choisi ({ev.get('seconds')} s), transcription par Whisper…",
                                     "test": "Phrase test avec la voix clonée…"}.get(ev.get("stage"), "Clonage…"))
    res = tts.prepare_clone(src, out, test_out, params.get("text", ""), prog, log)
    db.update_influencer(inf["id"], voice_ref=rel(out), voice_ref_text=res["text"], voice_score=res["score"],
                         voice_source="clone", voice_test=rel(test_out),
                         voice_info={**(res.get("details") or {}), "extrait_s": res.get("ref_seconds"),
                                     "extrait_note": res.get("ref_score")},
                         voice_consent=json.dumps({"attestation": params["consent"], "date": time.strftime("%Y-%m-%d %H:%M"),
                                                   "fichier": params.get("filename", "")}, ensure_ascii=False))
    log(f"Voix clonée pour {inf['name']} : note {res['score']}/100 (extrait de {res.get('ref_seconds')} s)")


def copy_voice(dst_id, src_id):
    """Donne à un influenceur la voix d'un autre (copie du fichier de référence)."""
    import shutil
    src = db.q1("SELECT * FROM influencers WHERE id=?", (src_id,))
    if not (src and src["voice_ref"] and os.path.exists(absmedia(src["voice_ref"]))):
        raise RuntimeError("Cet influenceur n'a pas encore de voix.")
    out = os.path.join(config.influencer_dir(dst_id), f"voix_copie_{int(time.time())}.wav")
    shutil.copyfile(absmedia(src["voice_ref"]), out)
    db.update_influencer(dst_id, voice_ref=rel(out), voice_ref_text=src["voice_ref_text"],
                         voice_score=src.get("voice_score"), voice_info=src.get("voice_info"),
                         voice_source="copie", voice_test=src.get("voice_test"),
                         voice_consent=json.dumps({"copie_de": src["name"]}, ensure_ascii=False))


def improve_weak_voices():
    """Recrée (meilleure de 5 candidates) les voix notées sous le seuil ou jamais notées (anciennes versions)."""
    rows = db.q("SELECT id FROM influencers WHERE (voice_score IS NULL OR voice_score < ?) "
                "AND COALESCE(voice_source,'design') NOT IN ('clone','copie')", (config.get("voice_min_score"),))
    ids = [r["id"] for r in rows]
    for k in range(0, len(ids), VOICE_BATCH):
        add("voices", params={"ids": ids[k:k + VOICE_BATCH], "force": True, "retry": True, "candidates": 5},
            priority=PRIO_VOICES)
    return len(ids)


def _talk_mode(params):
    talk_wf = config.workflow_path(config.get("workflow_talk"))
    return "talk" if os.path.exists(talk_wf) and not params.get("preview") else "preview"


def _check_talk_models():
    missing = labial.missing_models()
    if missing:
        if labial.STATE["running"]:
            raise Wait(f"Modèles LTX-2.3 en cours de téléchargement ({len(missing)} restants)…")
        raise RuntimeError("Modèles du workflow de parole manquants : " + ", ".join(m["name"] for m in missing) +
                           ". Relance « Installer l'animation labiale » dans Réglages.")


def do_video_voice(job):
    """Étape 1 de la vidéo : script (Claude/Ollama) + voix (Qwen3-TTS). Puis l'animation est mise en file :
    quand plusieurs vidéos sont demandées, toutes les voix passent d'abord, puis toutes les animations
    (Qwen3-TTS et ComfyUI ne s'échangent plus la carte graphique à chaque vidéo)."""
    post = db.q1("SELECT * FROM posts WHERE id=?", (job["post_id"],))
    inf = db.q1("SELECT * FROM influencers WHERE id=?", (post["influencer_id"],))
    params = job["params"] or {}
    jid = job["id"]
    work = os.path.join(config.influencer_dir(inf["id"]), f"post_{post['id']:04d}")
    os.makedirs(work, exist_ok=True)
    if _talk_mode(params) == "talk":
        _check_talk_models()      # avant tout travail, pour ne pas refaire la voix à chaque tentative

    fmt = post.get("format") or "short"
    engine = "Claude" if llm.engine() == "claude" else "Ollama"
    scene, titles, meta = params.get("scene", ""), [], {}
    t0 = time.time()
    if fmt == "long":
        if post["script"]:                       # texte fourni : gardé mot pour mot, découpé en parties
            sections = llm.split_long_text(post["script"])
            set_progress(jid, f"Titre, description et chapitres ({engine})…")
            try:
                meta = llm.describe_long_text(inf, sections)
                titles = list(meta.get("section_titles") or [])
            except Exception as e:
                log(f"Description automatique impossible ({e}) : vidéo sans chapitres.")
        else:
            set_progress(jid, f"Écriture du script long ({engine})…")
            meta = llm.write_long_script(inf, post["topic"], params.get("minutes"), params.get("extra", ""))
            sections = [x["text"] for x in meta["sections"]]
            titles = [x.get("title", "") for x in meta["sections"]]
        scene = meta.get("scene", scene)
        script = "\n\n".join(sections)
    else:
        script, sections = post["script"], None
        if not script:
            set_progress(jid, f"Écriture du script ({engine})…")
            meta = llm.write_script(inf, post["topic"], params.get("seconds"), params.get("extra", ""))
            script, scene = meta["script"], meta.get("scene", "")
    if meta:
        log(f"Texte préparé par {llm.LAST_ENGINE['name']} en {time.time() - t0:.0f} s")
        db.update_post(post["id"], script=script, caption=meta.get("caption") or meta.get("description", ""),
                       hashtags=meta.get("hashtags", ""), topic=post["topic"] or meta.get("title", ""))
    db.update_post(post["id"], status="voix")
    _check_cancel(jid)

    if not (inf["voice_ref"] and os.path.exists(absmedia(inf["voice_ref"]))):
        set_progress(jid, "Création de la voix de l'influenceur…")
        do_voices({"id": jid, "influencer_id": inf["id"], "params": {"ids": [inf["id"]]}})
        inf = db.q1("SELECT * FROM influencers WHERE id=?", (inf["id"],))
    audio = os.path.join(work, "voix.wav")
    set_progress(jid, "Synthèse vocale (Qwen3-TTS)…")
    t0 = time.time()
    def speak_prog(ev):
        st = ev.get("step")
        if st == "speak":
            set_progress(jid, f"Voix : phrases {ev['index']}–{min(ev['index'] + 7, ev['total'])} sur {ev['total']}")
        elif st == "verify":
            set_progress(jid, f"Vérification Whisper : {ev['redo']} phrase(s) mal prononcée(s) refaite(s) "
                              f"(essai {ev['attempt']}/2)…")
        elif st == "verified" and ev.get("redone"):
            log(f"Vidéo #{post['id']} : prononciation vérifiée, pire phrase à {round((1 - ev['worst']) * 100)} % "
                f"d'intelligibilité.")

    starts = tts.speak(absmedia(inf["voice_ref"]), inf["voice_ref_text"], script, audio, speak_prog, log,
                       sections=sections)
    dur = video.duration(audio)
    log(f"Voix de la vidéo #{post['id']} : {dur:.0f} s d'audio en {time.time() - t0:.0f} s")
    timing = {"sections": sections or [script], "starts": starts, "titles": titles}
    post = db.q1("SELECT * FROM posts WHERE id=?", (post["id"],))
    db.update_post(post["id"], audio=rel(audio), status="animation en file",
                   chapters=json.dumps(timing, ensure_ascii=False),
                   description=compose_description(post, timing, dur, fmt))
    add("video_anim", influencer_id=inf["id"], post_id=post["id"], priority=PRIO_VIDEO - 1,
        params={**params, "scene": scene})


def do_video_anim(job):
    """Étape 2 de la vidéo : animation labiale (ComfyUI) + montage."""
    post = db.q1("SELECT * FROM posts WHERE id=?", (job["post_id"],))
    inf = db.q1("SELECT * FROM influencers WHERE id=?", (post["influencer_id"],))
    params = job["params"] or {}
    jid = job["id"]
    work = os.path.join(config.influencer_dir(inf["id"]), f"post_{post['id']:04d}")
    audio = absmedia(post["audio"])
    fmt = post.get("format") or "short"
    timing = post.get("chapters") if isinstance(post.get("chapters"), dict) else {}
    mode = _talk_mode(params)
    if mode == "talk":
        _check_talk_models()
    db.update_post(post["id"], status="animation")

    key = "portrait_wide" if fmt == "long" else "portrait"
    if not (inf[key] and os.path.exists(absmedia(inf[key]))):
        set_progress(jid, "Portrait 16:9 manquant : génération…" if fmt == "long" else "Portrait manquant : génération…")
        do_portrait({"id": jid, "influencer_id": inf["id"], "params": {"wide": fmt == "long"}})
        inf = db.q1("SELECT * FROM influencers WHERE id=?", (inf["id"],))
    portrait = absmedia(inf[key])
    tw, th = (int(x) for x in config.get("talk_long_size" if fmt == "long" else "talk_short_size").lower().split("x"))

    clips = []
    if mode == "talk":
        segs = video.split_audio(audio, config.get("talk_max_seconds"), work)
        before_comfy()
        wf0 = comfy.load_workflow(config.get("workflow_talk"))
        scene = params.get("scene", "")
        prompt = config.get("talk_prompt") + (". " + scene if scene else "")
        fps = config.get("talk_fps")
        # Reprise : les segments déjà animés pour la même voix et le même format sont réutilisés.
        manifest_path = os.path.join(work, "segments.json")
        manifest = {"audio_mtime": os.path.getmtime(audio), "size": f"{tw}x{th}", "portrait": inf[key],
                    "segments": [round(x[1], 2) for x in segs]}
        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                reuse = json.load(f) == manifest
        except (OSError, ValueError):
            reuse = False
        if not reuse:
            for old in os.listdir(work):
                if old.startswith("clip_"):
                    os.remove(os.path.join(work, old))
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(manifest, f)
        img_name = None
        t0 = time.time()
        for i, (seg, secs) in enumerate(segs, 1):
            _check_cancel(jid)
            done = [f for f in os.listdir(work) if f.startswith(f"clip_{i:02d}.") and os.path.getsize(os.path.join(work, f)) > 10000]
            if done:
                clips.append(os.path.join(work, done[0]))
                continue
            last_err = None
            for attempt in (1, 2, 3):
                try:
                    if img_name is None or attempt > 1:
                        before_comfy()                       # redémarre ComfyUI s'il s'est arrêté
                        img_name = comfy.upload(portrait)
                    set_progress(jid, f"Animation labiale {i}/{len(segs)} (ComfyUI)" +
                                 (f" — nouvelle tentative {attempt - 1}" if attempt > 1 else "") + "…")
                    wf = comfy.patch(wf0, {"image": img_name, "audio": comfy.upload(seg), "prompt": prompt,
                                           "width": tw, "height": th,
                                           "seed": random.randint(1, 2**31 - 1), "fps": fps,
                                           "frames": comfy.frames_for(secs, fps, config.get("talk_frame_rule")),
                                           "seconds": comfy.seconds_for(secs),
                                           "prefix": f"influencer_studio/post_{post['id']:04d}_{i:02d}"})
                    ts = time.time()
                    files = comfy.run(wf, lambda m, i=i: set_progress(jid, f"Animation {i}/{len(segs)} : {m}"))
                    item = comfy.pick(files, comfy.VIDEO_EXT)
                    if not item:
                        raise RuntimeError("le workflow de parole n'a produit aucune vidéo")
                    dest = os.path.join(work, f"clip_{i:02d}" + os.path.splitext(item["filename"])[1])
                    clips.append(comfy.download(item, dest))
                    log(f"Vidéo #{post['id']} : segment {i}/{len(segs)} ({secs:.0f} s) animé en {time.time() - ts:.0f} s")
                    last_err = None
                    break
                except (InterruptedError, comfy.Unavailable):
                    raise
                except Exception as e:
                    last_err = e
                    dead = comfy.process_alive() is False or isinstance(e, comfy.Busy)
                    log(f"Segment {i}/{len(segs)}, tentative {attempt} : {e}")
                    if dead:
                        comfy.stop()                         # vraiment planté ou bloqué : relancé à la tentative suivante
                    else:
                        comfy.free_memory()                  # occupé ou à court de mémoire : on vide et on réessaie
                        t_wait = time.time()
                        while not comfy.queue_empty() and time.time() - t_wait < 300:
                            time.sleep(3)
                        time.sleep(5)
            if last_err is not None:
                raise RuntimeError(
                    f"Animation du segment {i}/{len(segs)} impossible après 3 tentatives : {last_err}"
                    + ("" if comfy.process_alive() is not False else
                       "\nComfyUI s'est arrêté. Fin de data/comfyui.log :\n" + comfy._tail(comfy.LOG_PATH))
                    + f"\n{i - 1} segment(s) déjà animé(s) sont conservés : « Relancer les tâches en erreur » repartira du segment {i}.")
        log(f"Animation de la vidéo #{post['id']} : {len(segs)} segment(s) en {time.time() - t0:.0f} s")
    else:
        set_progress(jid, "Aperçu sans animation labiale…")
        clips.append(video.preview_clip(portrait, video.duration(audio) + 0.2, os.path.join(work, "apercu.mp4"), fmt))

    set_progress(jid, "Montage final (sous-titres, mention IA)…")
    out = os.path.join(work, f"{inf['handle']}_{post['id']:04d}{'_16x9' if fmt == 'long' else ''}.mp4")
    video.assemble(clips, audio, timing.get("sections") or [post["script"]], timing.get("starts") or [0.0], out, fmt)
    db.update_post(post["id"], video=rel(out), srt=rel(os.path.splitext(out)[0] + ".srt"),
                   status="prête" if mode == "talk" else "aperçu")


def _clock(t):
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"


def chapters_lines(timing, total):
    """Chapitres YouTube : au moins 3, le premier à 0:00, chacun d'au moins 10 s."""
    titles, starts = timing.get("titles") or [], timing.get("starts") or []
    pts = [(s_, t) for s_, t in zip(starts, titles) if t]
    if len(pts) < 3:
        return []
    pts[0] = (0.0, pts[0][1])
    kept = []
    for i, (s_, t) in enumerate(pts):
        end = pts[i + 1][0] if i + 1 < len(pts) else total
        if kept and end - s_ < 10:
            continue                      # trop court : fusionné avec le précédent
        kept.append((s_, t))
    return [f"{_clock(s_)} {t}" for s_, t in kept] if len(kept) >= 3 else []


def compose_description(post, timing, total, fmt):
    parts = [post.get("caption") or ""]
    ch = chapters_lines(timing, total) if fmt == "long" else []
    if ch:
        parts.append("Chapitres :\n" + "\n".join(ch))
    if config.get("signature") and config.get("signature_text"):
        parts.append(config.get("signature_text"))
    if post.get("hashtags"):
        parts.append(post["hashtags"])
    return "\n\n".join(p_ for p_ in parts if p_.strip())


def reconcile_posts():
    """Remet d'aplomb les vidéos dont l'état ne correspond plus à la réalité :
    fichier final présent mais non enregistré -> « prête » ; plus aucune tâche active -> « interrompue »."""
    fixed = 0
    for p_ in db.q("SELECT p.*, i.handle FROM posts p JOIN influencers i ON i.id=p.influencer_id WHERE p.video IS NULL"):
        active = db.q1("SELECT COUNT(*) n FROM jobs WHERE post_id=? AND status IN ('queued','running')", (p_["id"],))["n"]
        if active:
            continue                     # en cours (le fichier final peut être en train de s'écrire)
        work = os.path.join(config.MEDIA, f"inf_{p_['influencer_id']:03d}", f"post_{p_['id']:04d}")
        finals = []
        if os.path.isdir(work):
            finals = [f for f in os.listdir(work) if f.endswith(".mp4") and f.startswith(p_["handle"] + "_")
                      and os.path.getsize(os.path.join(work, f)) > 50000]
        if finals:
            out = os.path.join(work, sorted(finals)[-1])
            srt = os.path.splitext(out)[0] + ".srt"
            db.update_post(p_["id"], video=rel(out), srt=rel(srt) if os.path.exists(srt) else None, status="prête")
            log(f"Vidéo #{p_['id']} retrouvée sur le disque et enregistrée.")
            fixed += 1
            continue
        if p_["status"] not in ("erreur", "interrompue"):
            db.update_post(p_["id"], status="interrompue")
            fixed += 1
    return fixed


def resume_post(post_id):
    """Reprend une vidéo interrompue ou en erreur à la bonne étape (les segments déjà animés sont gardés)."""
    p_ = db.q1("SELECT * FROM posts WHERE id=?", (post_id,))
    if not p_:
        return None
    db.x("UPDATE jobs SET status='cancelled' WHERE post_id=? AND status IN ('queued','error')", (post_id,))
    last = db.q1("SELECT params FROM jobs WHERE post_id=? ORDER BY id DESC LIMIT 1", (post_id,))
    params = (last or {}).get("params") or {}
    has_audio = bool(p_.get("audio") and os.path.exists(absmedia(p_["audio"])) and p_.get("chapters") is not None)
    kind = "video_anim" if has_audio else "video_voice"
    db.update_post(post_id, status="animation en file" if has_audio else "en file")
    return add(kind, influencer_id=p_["influencer_id"], post_id=post_id, params=params,
               priority=PRIO_VIDEO - 1 if has_audio else PRIO_VIDEO)


def _check_cancel(jid):
    if jid in _cancel:
        raise InterruptedError("Annulée")


HANDLERS = {"portrait": do_portrait, "voices": do_voices, "voice_clone": do_voice_clone,
            "video": do_video_voice,          # ancien nom (file créée par une version précédente)
            "video_voice": do_video_voice, "video_anim": do_video_anim}

# Moteur occupé par chaque type de tâche : la file enchaîne de préférence les tâches du moteur déjà chargé.
RESOURCE = {"portrait": "comfy", "video_anim": "comfy", "voices": "tts", "voice_clone": "tts",
            "video_voice": "tts", "video": "tts"}
_last_resource = [None]


# ---------------------------------------------------------------- boucle
def worker():
    global _comfy_wait_until
    while True:
        now = time.time()
        skip = [j for j, t in _job_wait.items() if t > now]
        cond = "status='queued'"
        if skip:
            cond += " AND id NOT IN (" + ",".join(str(int(j)) for j in skip) + ")"
        if now < _comfy_wait_until:
            # ComfyUI absent : on avance les tâches qui n'en ont pas besoin (voix…)
            cond += " AND kind IN ('voices','voice_clone','video_voice','video')"
        same = [k for k, r in RESOURCE.items() if r == _last_resource[0]]
        affinity = ("CASE WHEN kind IN (" + ",".join(f"'{k}'" for k in same) + ") THEN 0 ELSE 1 END, ") if same else ""
        job = db.q1(f"SELECT * FROM jobs WHERE {cond} ORDER BY priority DESC, {affinity}id LIMIT 1")
        if not job:
            _wake.wait(5)
            _wake.clear()
            continue
        if job["id"] in _cancel:
            set_progress(job["id"], "Annulée", "cancelled")
            continue
        set_progress(job["id"], "Démarrage…", "running")
        log(f"Tâche #{job['id']} ({job['kind']}) démarrée")
        try:
            _last_resource[0] = RESOURCE.get(job["kind"])
            HANDLERS[job["kind"]](job)
            set_progress(job["id"], "Terminé", "done")
            log(f"Tâche #{job['id']} terminée")
        except InterruptedError:
            set_progress(job["id"], "Annulée", "cancelled")
            if job.get("post_id"):
                db.update_post(job["post_id"], status="interrompue")
        except Wait as e:
            set_progress(job["id"], str(e), "queued")
            _job_wait[job["id"]] = time.time() + 60
        except comfy.Unavailable as e:
            set_progress(job["id"], "En attente de ComfyUI…", "queued")
            if job.get("post_id"):
                db.update_post(job["post_id"], status="en attente de ComfyUI")
            log(f"{e} — nouvelle tentative dans 30 s")
            _comfy_wait_until = time.time() + 30
        except Exception as e:
            db.x("UPDATE jobs SET status='error', error=?, progress='Erreur', updated=? WHERE id=?",
                 (str(e)[:2000], time.time(), job["id"]))
            if job.get("post_id"):
                db.update_post(job["post_id"], status="erreur")
            log(f"Tâche #{job['id']} en erreur : {e}")
            log(traceback.format_exc()[-1500:])


def start():
    reconcile_posts()
    tts.kill_leftover(log)
    labial.upgrade_size_tokens(log)
    migrate_queue()
    t = threading.Thread(target=worker, daemon=True, name="gpu-worker")
    t.start()
    return t


def delete_influencer_media(inf_id):
    d = os.path.join(config.MEDIA, f"inf_{inf_id:03d}")
    shutil.rmtree(d, ignore_errors=True)
