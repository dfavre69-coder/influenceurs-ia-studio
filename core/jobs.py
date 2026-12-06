"""File de tâches GPU (une seule à la fois : 20 Go de VRAM partagés entre ComfyUI, Qwen3-TTS et Ollama)."""
import json
import os
import random
import re
import shutil
import subprocess
import threading
import time
import traceback

from . import comfy, config, db, faces, gpu, hardware, labial, lipsync, llm, seed, tts, video, voyage

_wake = threading.Event()
_comfy_wait_until = 0.0
_job_wait = {}          # id de tâche -> heure avant laquelle on ne la reprend pas


from .qwen_setup import Pending as Wait   # la tâche attend une ressource : elle reste en file
_cancel = set()
LOG = []


LOG_FILE = os.path.join(config.DATA, "app.log")
_log_lock = threading.Lock()


def log(msg):
    """Journal en mémoire (interface) ET sur disque (data/app.log, 5 Mo max, l'ancien est gardé en .1)."""
    line = time.strftime("%H:%M:%S ") + str(msg)
    LOG.append(line)
    del LOG[:-300]
    print(line, flush=True)
    try:
        with _log_lock:
            if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 5 * 1024 * 1024:
                os.replace(LOG_FILE, LOG_FILE + ".1")
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d ") + line + "\n")
    except OSError:
        pass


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
_family = [None]


def before_comfy(family=None):
    """Qwen3-TTS et LatentSync ne doivent plus occuper la carte graphique quand ComfyUI travaille.
    family : « ltx » (animation) ou « zimage » (images). En changeant de famille, on décharge d'abord les
    modèles de la précédente : avec 28 Go de RAM, LTX (~24 Go) et Z-Image ne tiennent pas ensemble
    (« Using RAM pressure cache », calcul 10 à 15 fois plus lent)."""
    tts.kill_leftover(log)
    lipsync.kill(log)
    comfy.ensure_started(log)
    if family and _family[0] and family != _family[0]:
        log(f"ComfyUI : passage de {_family[0]} à {family}, modèles précédents déchargés.")
        comfy.free_memory()
        _wait_queue_empty(120)
    if family:
        _family[0] = family


def age_text(inf):
    """Rappel de l'âge pour tous les prompts où l'influenceur apparaît : les modèles vieillissent volontiers
    un visage (costume d'époque, éclairage dur, « texture de peau »)."""
    a = inf.get("age") if inf else None
    if not a:
        return "young adult in their twenties, youthful face"
    return f"{a}-year-old young adult, looks exactly {a}, youthful face and skin, not older"


def with_age(prompt, inf):
    """« A young content creator… » → « A 24-year-old young content creator (…) … »."""
    a = inf.get("age") if inf else None
    if a and "A young content creator" in prompt:
        return prompt.replace("A young content creator", f"A {a}-year-old young content creator", 1) + \
            f", the person stays exactly {a} years old with the same face as in the image"
    return prompt + ", " + age_text(inf) + ", same face as in the image"


def do_portrait(job):
    inf = db.q1("SELECT * FROM influencers WHERE id=?", (job["influencer_id"],))
    params = job["params"] or {}
    before_comfy("zimage")
    wf = comfy.load_workflow(config.get("workflow_portrait"))
    wide = bool(params.get("wide"))
    s = params.get("seed") or (inf["seed"] if not params.get("new_seed") else random.randint(1, 2**31 - 1))
    prompt = (wide_prompt(inf["portrait_prompt"]) if wide else inf["portrait_prompt"]) + \
        (", " + params["extra"] if params.get("extra") else "") + ", " + age_text(inf)
    wf0 = wf
    d = config.influencer_dir(inf["id"])
    for attempt in (1, 2, 3):
        wf = comfy.patch(wf0, {"prompt": prompt if attempt == 1 else "A single person alone in the photo. " + prompt,
                               "seed": s,
                               "negative": "cartoon, illustration, 3d render, plastic skin, deformed, extra fingers, text, "
                                           "watermark, blurry, older person, middle-aged, wrinkles, grey hair, two people, twins",
                               "width": config.get("wide_width" if wide else "portrait_width"),
                               "height": config.get("wide_height" if wide else "portrait_height"),
                               "prefix": f"influencer_studio/inf_{inf['id']:03d}{'_16x9' if wide else ''}"})
        set_progress(job["id"], "Génération du portrait 16:9…" if wide else "Génération du portrait…")
        files = comfy.run(wf, lambda m: set_progress(job["id"], m))
        item = comfy.pick(files, comfy.IMAGE_EXT)
        if not item:
            raise RuntimeError("Le workflow portrait n'a produit aucune image.")
        dest = os.path.join(d, f"portrait{'_16x9' if wide else ''}_{int(time.time())}.png")
        comfy.download(item, dest)
        n = len(faces.faces(dest))
        if n < 2 or attempt == 3:
            break
        log(f"Portrait de {inf['name']} : {n} visages au lieu d'un → nouvelle image.")
        os.remove(dest)
        s = random.randint(1, 2**31 - 1)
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


def ltx_ready():
    """Le workflow de parole LTX-2.3 et tous ses modèles sont-ils là ?"""
    return os.path.exists(config.workflow_path(config.get("workflow_talk"))) and not labial.missing_models()


def _needs_ltx():
    """LTX est-il nécessaire ? Non en mode rapide avec un clip de base « photo » (petites cartes graphiques),
    ni en « auto » tant que LTX n'est pas installé (le clip de base se fait alors depuis la photo)."""
    if config.get("talk_engine") != "rapide":
        return True
    # « auto » : LTX sera utilisé s'il est prêt, sinon la photo — jamais bloquant
    return config.get("base_engine") not in ("photo", "auto")


def _talk_mode(params):
    if params.get("preview"):
        return "preview"
    if os.path.exists(config.workflow_path(config.get("workflow_talk"))):
        return "talk"
    return "talk" if not _needs_ltx() else "preview"


def _check_talk_models():
    if not _needs_ltx():
        return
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
    vy = post.get("voyage") if isinstance(post.get("voyage"), dict) else None
    if vy and not (post.get("topic") or "").strip() and not post["script"]:
        post["topic"] = f"Je me suis téléporté(e) à {vy['place']}, en {vy['era']} : je te fais visiter !"
    if vy and config.get("voyage_mode") == "film":
        return _voice_film(job, post, inf, params, work, fmt, vy)
    engine = "Claude" if llm.engine() == "claude" else "Ollama"
    scene, titles, meta, brolls = params.get("scene", ""), [], {}, []
    t0 = time.time()
    screen = None
    if vy and not post["script"]:
        # Voyage : scénario visuel détaillé (plusieurs lieux de l'époque), vérifié par un « historien »,
        # PUIS le texte parlé qui le suit scène par scène.
        screen = _screenplay(inf, vy, _scene_count(fmt, params), jid, topic=post["topic"])
        if screen:
            vy = {**vy, "scenes": screen["scenes"], "costume": screen["costume"]}
    if fmt == "long":
        if post["script"]:                       # texte fourni : gardé mot pour mot, découpé en parties
            sections = llm.split_long_text(post["script"])
            set_progress(jid, f"Titre, description et chapitres ({engine})…")
            try:
                meta = llm.describe_long_text(inf, sections, vy)
                titles = list(meta.get("section_titles") or [])
                brolls = list(meta.get("broll") or [])
            except Exception as e:
                log(f"Description automatique impossible ({e}) : vidéo sans chapitres.")
        else:
            set_progress(jid, f"Écriture du script long ({engine})…")
            meta = llm.write_long_script(inf, post["topic"], params.get("minutes"), params.get("extra", ""), vy)
            sections = [x["text"] for x in meta["sections"]]
            titles = [x.get("title", "") for x in meta["sections"]]
            brolls = [x.get("broll") or [] for x in meta["sections"]]
        scene = meta.get("scene", scene)
        script = "\n\n".join(sections)
    else:
        script, sections = post["script"], None
        if not script:
            set_progress(jid, f"Écriture du script ({engine})…")
            meta = llm.write_script(inf, post["topic"], params.get("seconds"), params.get("extra", ""), vy)
            script, scene = meta["script"], meta.get("scene", "")
    if vy and post["script"] and not screen:      # texte fourni : le scénario suit le texte
        screen = _screenplay(inf, vy, _scene_count(fmt, params), jid, text=script)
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
    timing = {"sections": sections or [script], "starts": starts, "titles": titles, "broll": brolls}
    if screen:
        n = len(screen["scenes"])
        if sections and len(sections) > 1:          # vidéo longue : chaque partie va à une scène, dans l'ordre
            first = {}
            for i, st in enumerate(starts[:len(sections)]):
                first.setdefault(min(n - 1, i * n // len(sections)), st)
            sstarts = [first.get(k) for k in range(n)]
            sstarts = [x if x is not None else dur * k / n for k, x in enumerate(sstarts)]
        else:
            sstarts = [round(dur * k / n, 3) for k in range(n)]
        timing["voyage"] = {**screen, "starts": sstarts}
        with open(os.path.join(work, "scenario.json"), "w", encoding="utf-8") as f:
            json.dump(timing["voyage"], f, ensure_ascii=False, indent=1)
    post = db.q1("SELECT * FROM posts WHERE id=?", (post["id"],))
    db.update_post(post["id"], audio=rel(audio), status="animation en file",
                   chapters=json.dumps(timing, ensure_ascii=False),
                   description=compose_description(post, timing, dur, fmt))
    add("video_anim", influencer_id=inf["id"], post_id=post["id"], priority=PRIO_VIDEO - 1,
        params={**params, "scene": scene})


# ---------------------------------------------------------------- voyages en mini-film (comme Film Studio)
def _ensure_voice(inf, jid):
    if not (inf["voice_ref"] and os.path.exists(absmedia(inf["voice_ref"]))):
        set_progress(jid, "Création de la voix de l'influenceur…")
        do_voices({"id": jid, "influencer_id": inf["id"], "params": {"ids": [inf["id"]]}})
        inf = db.q1("SELECT * FROM influencers WHERE id=?", (inf["id"],))
    return inf


def _voice_film(job, post, inf, params, work, fmt, vy):
    """Étape 1 du film : découpage en plans (Claude), relecture historique, puis voix off de l'influenceur
    plan par plan (chaque plan dure le temps de sa phrase)."""
    jid = job["id"]
    film_path = os.path.join(work, "film.json")
    film = None
    if os.path.exists(film_path):                  # reprise : le découpage déjà écrit est gardé
        try:
            with open(film_path, "r", encoding="utf-8") as f:
                film = json.load(f)
        except (OSError, ValueError):
            film = None
    if not film:
        eng = "Claude" if llm.engine() == "claude" else "Ollama"
        set_progress(jid, f"Découpage du film en plans ({eng})…")
        t0 = time.time()
        film = llm.write_voyage_film(inf, vy, fmt, params.get("seconds"), params.get("minutes"),
                                     topic=post.get("topic") or "", text=post.get("script") or "",
                                     extra=params.get("extra", ""))
        set_progress(jid, "Vérification historique des plans (anachronismes)…")
        try:
            film, fixes = llm.check_film(vy, film)
        except Exception as e:
            fixes = []
            log(f"Relecture historique impossible ({str(e)[:150]}).")
        log(f"Film « {film.get('title', '')} » : {len(film['shots'])} plans écrits par {llm.LAST_ENGINE['name']} "
            f"en {time.time() - t0:.0f} s" + (f" ; {len(fixes)} anachronisme(s) corrigé(s) : " + " ; ".join(fixes[:6])
                                              if fixes else " ; aucun anachronisme relevé."))
        with open(film_path, "w", encoding="utf-8") as f:
            json.dump(film, f, ensure_ascii=False, indent=1)
    narr = [sh["narration"].strip() for sh in film["shots"]]
    script = "\n\n".join(narr)
    db.update_post(post["id"], script=script, caption=film.get("caption", ""), hashtags=film.get("hashtags", ""),
                   topic=post.get("topic") or film.get("title", ""), status="voix")
    _check_cancel(jid)
    inf = _ensure_voice(inf, jid)
    audio = os.path.join(work, "voix.wav")
    set_progress(jid, "Voix off de l'influenceur (Qwen3-TTS)…")
    t0 = time.time()
    starts = tts.speak(absmedia(inf["voice_ref"]), inf["voice_ref_text"], script, audio,
                       lambda ev: set_progress(jid, f"Voix off : phrases {ev.get('index', 0)}–"
                                                    f"{min(ev.get('index', 0) + 7, ev.get('total', 0))} sur "
                                                    f"{ev.get('total', 0)}") if ev.get("step") == "speak" else None,
                       log, sections=narr)
    dur = video.duration(audio)
    log(f"Voix off du film #{post['id']} : {dur:.0f} s en {time.time() - t0:.0f} s")
    timing = {"sections": narr, "starts": starts, "titles": [], "broll": [], "film": True}
    post = db.q1("SELECT * FROM posts WHERE id=?", (post["id"],))
    db.update_post(post["id"], audio=rel(audio), status="animation en file",
                   chapters=json.dumps(timing, ensure_ascii=False),
                   description=compose_description(post, timing, dur, fmt))
    add("video_anim", influencer_id=inf["id"], post_id=post["id"], priority=PRIO_VIDEO - 1, params=params)


def _shot_chars(film, sh):
    looks = {c["name"]: c.get("look", "") for c in film.get("characters") or []}
    return [f"{n} ({looks.get(n, '')})" for n in (sh.get("characters") or [])]


def _staging(film, sh, inf_name=""):
    """Nombre exact de personnes visibles et place de chacune : la première défense contre les doublons."""
    if sh.get("people"):
        return sh["people"]
    names = ([inf_name] if sh.get("influencer") and inf_name else []) + list(sh.get("characters") or [])
    if not names:
        return ""                 # figurants éventuels décrits dans l'image : ne pas contredire la description
    return (f"exactly {len(names)} {'person' if len(names) == 1 else 'people'} in the frame: "
            f"{', '.join(names)}, each appearing only once")


def _shot_prompt(film, sh, vy, inf_name=""):
    looks = {c["name"]: c.get("look", "") for c in film.get("characters") or []}
    extra = [f"what {n} looks like: {looks[n]}" for n in (sh.get("characters") or []) if looks.get(n)]
    st = _staging(film, sh, inf_name)
    return (((st + ". ") if st else "") + sh["image"] + (". " + "; ".join(extra) if extra else "")
            + ". Each person appears only once in the image")


def _film_images(film, vy, inf, work, fmt, jid):
    """Image de départ de chaque plan : l'influenceur (visage et âge gardés) avec FLUX.2 Klein,
    les autres plans avec Z-Image. Faites une fois, gardées pour les reprises."""
    key = "portrait_wide" if fmt == "long" else "portrait"
    if not (inf[key] and os.path.exists(absmedia(inf[key]))):
        do_portrait({"id": jid, "influencer_id": inf["id"], "params": {"wide": fmt == "long"}})
        inf = db.q1("SELECT * FROM influencers WHERE id=?", (inf["id"],))
    ref = absmedia(inf[key])
    shots = film["shots"]
    paths = [os.path.join(work, f"shot_{i + 1:02d}.png") for i in range(len(shots))]
    # regroupés par modèle : un seul chargement de Klein puis de Z-Image
    with_inf = [i for i, sh in enumerate(shots) if sh.get("influencer") and not os.path.exists(paths[i])]
    others = [i for i, sh in enumerate(shots) if not sh.get("influencer") and not os.path.exists(paths[i])]
    if with_inf:
        before_comfy("klein")
    for n, i in enumerate(with_inf, 1):
        _check_cancel(jid)
        v2 = {**vy, "scene": _shot_prompt(film, shots[i], vy, inf["name"]), "costume": film.get("costume") or vy.get("costume")}
        chars = _shot_chars(film, shots[i])
        voyage.make_scene(ref, paths[i], v2, lambda m, n=n: set_progress(jid, f"Images des plans avec "
                          f"{inf['name']} {n}/{len(with_inf)} : {m}"), log, age=inf.get("age"), framing="film",
                          expected=1 + len(chars),
                          describe="; ".join([f"{inf['name']} (personnage principal, {inf.get('age')} ans)"] + chars))
    if others:
        before_comfy("zimage")
        wf0 = comfy.load_workflow(config.get("workflow_portrait"))
        w, h = (config.get("wide_width"), config.get("wide_height")) if fmt == "long" else \
            (config.get("portrait_width"), config.get("portrait_height"))
        for n, i in enumerate(others, 1):
            _check_cancel(jid)
            set_progress(jid, f"Images des autres plans {n}/{len(others)} (Z-Image)…")
            prompt = voyage.guard_prompt(_shot_prompt(film, shots[i], vy, inf["name"]), vy) + \
                ", cinematic film still, photorealistic, natural light, high detail, no text, no watermark"
            for attempt in (1, 2, 3):
                wf = comfy.patch(wf0, {"prompt": (faces.ONE_PERSON if attempt > 1 else "") + prompt,
                                       "negative": "text, watermark, logo, deformed, blurry, cartoon, duplicate person, twins",
                                       "seed": random.randint(1, 2**31 - 1), "width": w, "height": h,
                                       "prefix": f"influencer_studio/shot_{i + 1:02d}"})
                item = comfy.pick(comfy.run(wf, lambda m: set_progress(jid, f"Images des autres plans {n}/{len(others)} : {m}")),
                                  comfy.IMAGE_EXT)
                if not item:
                    raise RuntimeError(f"Z-Image n'a pas produit l'image du plan {i + 1}.")
                comfy.download(item, paths[i])
                chars = _shot_chars(film, shots[i])
                why = faces.duplicate(paths[i], None, len(chars) or None, "; ".join(chars))
                if not why or attempt == 3:
                    break
                log(f"Plan {i + 1} : {why} → nouvelle image (essai {attempt + 1}/3).")
    return paths


def _film_clips(film, paths, durs, inf, work, fmt, jid, post):
    """Anime chaque plan : LTX (image + silence → mouvement, sans parole) si installé, sinon lent mouvement de
    caméra sur l'image. Un plan plus long que la limite LTX est prolongé en aller-retour."""
    use_ltx = config.get("base_engine") != "photo" and ltx_ready()
    tw, th = (int(x) for x in config.get("talk_long_size" if fmt == "long" else "talk_short_size").lower().split("x"))
    cap = float(config.get("talk_max_seconds"))
    fps = config.get("talk_fps")
    wf0, clips, fixes = (comfy.load_workflow(config.get("workflow_talk")) if use_ltx else None), [], 0
    t_all = time.time()
    for i, (img, d) in enumerate(zip(paths, durs)):
        _check_cancel(jid)
        out = os.path.join(work, f"plan_{i + 1:02d}.mp4")
        if os.path.exists(out) and os.path.getsize(out) > 10000:
            clips.append(out)
            continue
        label = f"Plan {i + 1}/{len(paths)}"
        if not use_ltx:
            video.still_clip(img, d, out, fmt, i)
            clips.append(out)
            continue
        secs = min(d, cap)
        sh = film["shots"][i]
        prompt = (f"Cinematic shot. {sh.get('motion', '')}. Nobody speaks, mouths closed, natural movements, "
                  f"realistic period scene")
        if sh.get("influencer"):
            prompt = with_age(prompt, inf)
        set_progress(jid, f"Animation {label} (LTX)…")
        try:
            before_comfy("ltx")
            sil = video.silence(secs, os.path.join(work, f"silence_{i + 1:02d}.wav"))
            wf = comfy.patch(wf0, {"image": comfy.upload(img), "audio": comfy.upload(sil), "prompt": prompt,
                                   "width": tw, "height": th, "seed": random.randint(1, 2**31 - 1), "fps": fps,
                                   "frames": comfy.frames_for(secs, fps, config.get("talk_frame_rule")),
                                   "seconds": comfy.seconds_for(secs),
                                   "prefix": f"influencer_studio/post_{post['id']:04d}_plan{i + 1:02d}"})
            wd = gpu.Watchdog(f"{tw}x{th}", secs, comfy.LOG_PATH,
                              lambda m: set_progress(jid, f"Animation {label} : {m}")) if config.get("watch_enabled") else None
            ts = time.time()
            item = comfy.pick(comfy.run(wf, lambda m: set_progress(jid, f"Animation {label} : {m}"), watchdog=wd),
                              comfy.VIDEO_EXT)
            if not item:
                raise RuntimeError("aucune vidéo produite")
            raw = comfy.download(item, os.path.join(work, f"plan_{i + 1:02d}_ltx" + os.path.splitext(item["filename"])[1]))
            gpu.record(f"{tw}x{th}", secs, time.time() - ts)
            if d > secs + 0.3:          # plan plus long que la limite LTX : aller-retour pour couvrir la phrase
                video.loop_cut(video.pingpong(raw, os.path.join(work, f"plan_{i + 1:02d}_pp.mp4")), 0, d, out)
            else:
                shutil.copyfile(raw, out)
            log(f"Film #{post['id']} : {label} ({secs:.0f} s) animé en {time.time() - ts:.0f} s")
        except (InterruptedError, comfy.Unavailable):
            raise
        except Exception as e:
            fixes += 1                   # la vidéo va au bout : ce plan garde un mouvement de caméra sur l'image
            video.still_clip(img, d, out, fmt, i)
            log(f"Film #{post['id']} : {label} non animé par LTX ({str(e)[:160]}) → mouvement de caméra sur l'image.")
            comfy.free_memory()
        clips.append(out)
    log(f"Film #{post['id']} : {len(paths)} plans en {time.time() - t_all:.0f} s"
        + ("" if use_ltx else " (sans LTX : mouvements de caméra)") + (f", {fixes} sans LTX" if fixes else ""))
    return clips


def _anim_film(job, post, inf, work, fmt, timing):
    jid = job["id"]
    with open(os.path.join(work, "film.json"), "r", encoding="utf-8") as f:
        film = json.load(f)
    vy = post.get("voyage") if isinstance(post.get("voyage"), dict) else {}
    db.update_post(post["id"], status="animation")
    audio = absmedia(post["audio"])
    total = video.duration(audio)
    starts = list(timing.get("starts") or [0.0])
    n = len(film["shots"])
    starts = (starts + [total] * n)[:n]
    durs = [max(0.8, (starts[i + 1] if i + 1 < n else total) - starts[i]) for i in range(n)]
    paths = _film_images(film, vy, inf, work, fmt, jid)
    clips = _film_clips(film, paths, durs, inf, work, fmt, jid, post)
    _finish(post, inf, work, fmt, timing, clips, durs, "prête", jid)


def _scene_count(fmt, params):
    if fmt == "long":
        return max(3, min(8, round(params.get("minutes") or config.get("long_minutes")) + 1))
    return 2 if (params.get("seconds") or config.get("script_seconds")) <= 25 else 3


def _screenplay(inf, vy, n, jid, topic="", text=""):
    """Scénario du voyage + relecture historique. En cas d'échec : None (un seul décor, comme avant)."""
    try:
        set_progress(jid, f"Scénario du voyage : {n} scènes ({'Claude' if llm.engine() == 'claude' else 'Ollama'})…")
        sp = llm.write_voyage_screenplay(inf, vy, n, topic=topic, text=text)
        set_progress(jid, "Vérification historique du scénario (anachronismes)…")
        sp, fixes = llm.check_anachronisms(vy, sp)
        log(f"Scénario du voyage : {len(sp['scenes'])} scènes"
            + (f", {len(fixes)} anachronisme(s) corrigé(s) : " + " ; ".join(fixes[:6]) if fixes else
               ", aucun anachronisme relevé."))
        return sp
    except InterruptedError:
        raise
    except Exception as e:
        log(f"Scénario du voyage impossible ({str(e)[:200]}) : un seul décor.")
        return None


def scene_at(timing, t):
    st = ((timing or {}).get("voyage") or {}).get("starts") or [0.0]
    return max([k for k, x in enumerate(st) if x <= t + 1e-6] or [0])


def scene_variant(vy, timing, k):
    """Le voyage vu depuis la scène k : décor et action du scénario, costume commun."""
    sp = (timing or {}).get("voyage")
    if not sp:
        return vy
    sc = sp["scenes"][min(k, len(sp["scenes"]) - 1)]
    return {**vy, "scene": f"{sc['setting'].rstrip(' .')}. The person {sc.get('action', '').rstrip(' .')}", "costume": sp.get("costume")
            or vy.get("costume")}


def _engine(jid=None):
    """« rapide » (LatentSync : seule la bouche est recalculée) ou « complet » (LTX recalcule toute l'image).
    Si LatentSync manque, on l'installe AVANT d'animer plutôt qu'en parallèle d'un rendu LTX : l'installation
    (pip, torch) prend la RAM dont LTX a besoin, et le mode rapide finit bien plus vite que le mode complet."""
    if config.get("talk_engine") != "rapide":
        return "complet"
    if lipsync.ready():
        return "rapide"
    if not lipsync.STATE["running"]:
        if not lipsync.auto_allowed():
            return "complet"
        log("Mode rapide demandé : installation de LatentSync d'abord (une seule fois), la vidéo attend.")
        lipsync.start_install(log)
        time.sleep(1)
    while lipsync.STATE["running"]:
        if jid:
            _check_cancel(jid)
            set_progress(jid, "Installation de LatentSync (mode rapide) : " + (lipsync.STATE["step"] or "…"))
        time.sleep(3)
    if lipsync.ready():
        return "rapide"
    log("LatentSync indisponible : animation en mode complet (LTX).")
    return "complet"


def _plan(segs, fmt, timing, post, inf):
    """Liste des tranches : « face » (l'influenceur parle) ou « broll » (plan d'illustration, voix continue)."""
    ratio = config.get("broll_ratio") / 100 if (fmt == "long" or config.get("broll_shorts")) else 0
    starts = (timing.get("starts") or [0.0]) if timing else [0.0]
    titles = (timing.get("titles") or []) if timing else []
    brolls = (timing.get("broll") or []) if timing else []
    plan, t, n, used = [], 0.0, len(segs), {}
    for i, (seg, secs) in enumerate(segs):
        kind = "face"
        if ratio > 0 and 0 < i < n - 1 and secs >= 2.5 and int(i * ratio) > int((i - 1) * ratio):
            kind = "broll"
        item = {"seg": seg, "secs": round(secs, 3), "start": round(t, 3), "kind": kind,
                "scene": scene_at(timing, t + secs / 2)}
        if kind == "broll":
            mid = t + secs / 2
            sec = max([k for k, st in enumerate(starts) if st <= mid] or [0])
            options = brolls[sec] if sec < len(brolls) and brolls[sec] else []
            sp = (timing or {}).get("voyage")
            if sp:   # voyage : les illustrations vérifiées de la scène en cours
                options = sp["scenes"][min(item["scene"], len(sp["scenes"]) - 1)].get("broll") or options
            k = used.get(sec, 0)
            used[sec] = k + 1
            title = titles[sec] if sec < len(titles) and titles[sec] else (post.get("topic") or "")
            vy = post.get("voyage") if isinstance(post.get("voyage"), dict) else None
            item["prompt"] = options[k % len(options)] if options else (
                scene_variant(vy, timing, item["scene"])["scene"] if vy else f"{title}, illustration of the topic for a {inf['niche']} YouTube video")
            item["prompt"] = broll_prompt(item["prompt"], inf, vy)
        plan.append(item)
        t += secs
    return plan


_PERSON = re.compile(r"\b(woman|women|man|men|girl|boy|lady|guy|person|someone|influencer|creator|vlogger|"
                     r"host|presenter|she|he|her|his|driver|traveler|traveller|tourist)\b", re.I)


def broll_prompt(p, inf, vy=None):
    """Description d'illustration → prompt Z-Image : époque imposée pour un voyage, et si une personne y figure,
    l'âge de l'influenceur (sinon Z-Image invente quelqu'un de plus âgé, pris pour l'influenceur)."""
    if _PERSON.search(p) and inf:
        who = "woman" if inf.get("gender") == "F" else "man"
        p += f", the main person is a {inf.get('age') or 25}-year-old young {who}, youthful face, not older"
    if vy:
        p = voyage.guard_prompt(p, vy)
    return p


def _broll_images(plan, work, fmt, jid):
    """Images d'illustration (Z-Image), créées une fois ; réutilisées en cas de reprise.
    Avancement affiché en direct. Si une image dépasse le délai (ComfyUI bloqué), les illustrations restantes
    sont abandonnées : ces tranches redeviennent des tranches où l'influenceur parle (la vidéo continue)."""
    todo = [(i, it) for i, it in enumerate(plan) if it["kind"] == "broll"
            and not os.path.exists(os.path.join(work, f"broll_{i:02d}.png"))]
    if not todo:
        return plan
    before_comfy("zimage")
    wf0 = comfy.load_workflow(config.get("workflow_portrait"))
    w, h = (config.get("wide_width"), config.get("wide_height")) if fmt == "long" else \
        (config.get("portrait_width"), config.get("portrait_height"))
    limit = config.get("broll_timeout_s")
    t_all = time.time()
    for n, (i, it) in enumerate(todo, 1):
        _check_cancel(jid)
        label = f"Plans d'illustration {n}/{len(todo)} (Z-Image)"
        set_progress(jid, label + "…")
        wf = comfy.patch(wf0, {"prompt": it["prompt"] + ", photorealistic editorial photo, cinematic natural light, "
                                                        "high detail, no text, no watermark, no logo",
                               "negative": "text, watermark, logo, deformed, blurry, cartoon",
                               "seed": random.randint(1, 2**31 - 1), "width": w, "height": h,
                               "prefix": f"influencer_studio/broll_{n:02d}"})
        t0 = time.time()
        qstate = {"t": 0.0, "txt": ""}

        def watch():
            el = time.time() - t0
            if time.time() - qstate["t"] > 8:          # file d'attente de ComfyUI (autre calcul en cours ?)
                qstate["t"] = time.time()
                q = comfy.queue_info()
                qstate["txt"] = (f" — file ComfyUI : {q[0]} en cours, {q[1]} en attente"
                                 if q and (q[1] or el > 20) else "")
            prog = gpu.comfy_progress(comfy.LOG_PATH)
            last = comfy.status_line()
            set_progress(jid, f"{label} — {el:.0f} s" + (f", pas {prog[0]}/{prog[1]}" if prog else "")
                         + qstate["txt"] + (f" — ComfyUI : {last[:90]}" if last and not prog else ""))
            if el > limit:
                return ("illustration non terminée après " +
                        (f"{limit // 60} min" if limit >= 60 else f"{limit} s"))
            return None
        try:
            item = comfy.pick(comfy.run(wf, lambda m: None, watchdog=watch), comfy.IMAGE_EXT)
        except comfy.Saturated as e:
            rest = [j for j, _ in todo[n - 1:]]
            for j in rest:
                plan[j]["kind"] = "face"
            log(f"Plans d'illustration : {e} — les {len(rest)} illustration(s) restante(s) sont remplacées par "
                f"l'influenceur qui parle. Fin du journal ComfyUI :\n{comfy._tail(comfy.LOG_PATH, 6)}")
            break
        if item:
            dest = os.path.join(work, f"broll_{i:02d}.png")
            comfy.download(item, dest)
            why = faces.duplicate(dest)
            if why:                   # un seul nouvel essai : les illustrations ne doivent pas ralentir la vidéo
                log(f"Illustration {n}/{len(todo)} : {why} → nouvelle image.")
                wf2 = comfy.patch(wf0, {"prompt": faces.ONE_PERSON + it["prompt"] + ", photorealistic editorial photo, "
                                                  "cinematic natural light, high detail, no text, no watermark, no logo",
                                        "negative": "text, watermark, logo, deformed, blurry, cartoon, duplicate person, twins",
                                        "seed": random.randint(1, 2**31 - 1), "width": w, "height": h,
                                        "prefix": f"influencer_studio/broll_{n:02d}"})
                try:
                    item2 = comfy.pick(comfy.run(wf2, lambda m: None, watchdog=watch), comfy.IMAGE_EXT)
                    if item2:
                        comfy.download(item2, dest)
                except comfy.Saturated:
                    pass
            log(f"Illustration {n}/{len(todo)} en {time.time() - t0:.0f} s")
        else:
            plan[i]["kind"] = "face"
    log(f"Plans d'illustration : {time.time() - t_all:.0f} s au total")
    with open(os.path.join(work, "plan.json"), "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False)
    return plan


def _broll_clip(plan, i, work, fmt):
    out = os.path.join(work, f"clip_{i + 1:02d}.mp4")
    if not os.path.exists(out):
        img = os.path.join(work, f"broll_{i:02d}.png")
        video.still_clip(img, plan[i]["secs"], out, fmt, i)
    return out


def _scene_action(timing, k):
    sp = (timing or {}).get("voyage") if isinstance(timing, dict) else None
    if not sp:
        return ""
    return sp["scenes"][min(k, len(sp["scenes"]) - 1)].get("action", "")


def _base_clip(inf, fmt, portrait, jid, tw, th, store=None, action=""):
    """Clip de base de l'influenceur (mode rapide) : ~10 s de mouvements naturels, bouche fermée, créé une fois
    par format avec LTX à partir du portrait, puis joué en aller-retour. LatentSync n'anime ensuite que la bouche."""
    key = "base_clip_wide" if fmt == "long" else "base_clip"
    if store:
        if os.path.exists(store):
            return store
    elif inf.get(key) and os.path.exists(absmedia(inf[key])):
        return absmedia(inf[key])
    d = os.path.dirname(store) if store else config.influencer_dir(inf["id"])
    secs = float(config.get("base_seconds"))
    be = config.get("base_engine")
    if be == "photo" or (be == "auto" and not ltx_ready()):
        pp = _photo_base(inf, fmt, portrait, jid, tw, th, d, secs, store)
    else:
        try:
            pp = _ltx_base(inf, fmt, portrait, jid, tw, th, d, secs, store, action)
        except (InterruptedError, comfy.Unavailable):
            raise
        except Exception as e:
            if be != "auto":
                raise
            log(f"Clip de base LTX impossible ({str(e)[:200]}) → photo animée à la place.")
            pp = _photo_base(inf, fmt, portrait, jid, tw, th, d, secs, store)
    if not store:
        key = "base_clip_wide" if fmt == "long" else "base_clip"
        db.update_influencer(inf["id"], **{key: rel(pp)})
    return pp


def _photo_base(inf, fmt, portrait, jid, tw, th, d, secs, store):
    """Clip de base sans LTX : la photo avec un mouvement de caméra très lent (léger zoom et dérive).
    LatentSync anime ensuite la bouche. Quelques secondes de calcul, aucune VRAM."""
    set_progress(jid, "Clip de base de l'influenceur (photo animée)…")
    raw = video.photo_motion(portrait, secs, os.path.join(d, f"base_{fmt}_photo_{int(time.time())}.mp4"), tw, th)
    pp = video.pingpong(raw, store or os.path.splitext(raw)[0] + "_boucle.mp4")
    log(f"Clip de base créé pour {inf['name']} ({fmt}, photo animée).")
    return pp


def _ltx_base(inf, fmt, portrait, jid, tw, th, d, secs, store, action=""):
    sil = video.silence(secs, os.path.join(d, "silence_base.wav"))
    before_comfy("ltx")
    wf0 = comfy.load_workflow(config.get("workflow_talk"))
    set_progress(jid, "Clip de base de l'influenceur (une seule fois, LTX)…")
    wf = comfy.patch(wf0, {"image": comfy.upload(portrait), "audio": comfy.upload(sil), "prompt": with_age(config.get("base_prompt"), inf)
                           + (f". {action} The mouth stays closed." if action else ""),
                           "width": tw, "height": th, "seed": random.randint(1, 2**31 - 1), "fps": config.get("talk_fps"),
                           "frames": comfy.frames_for(secs, config.get("talk_fps"), config.get("talk_frame_rule")),
                           "seconds": comfy.seconds_for(secs), "prefix": f"influencer_studio/base_{inf['id']:03d}"})
    wd = gpu.Watchdog(f"{tw}x{th}", secs, comfy.LOG_PATH,
                      lambda m: set_progress(jid, "Clip de base : " + m)) if config.get("watch_enabled") else None
    item = comfy.pick(comfy.run(wf, lambda m: set_progress(jid, "Clip de base : " + m), watchdog=wd), comfy.VIDEO_EXT)
    if not item:
        raise RuntimeError("Le clip de base n'a pas été produit.")
    raw = comfy.download(item, os.path.join(d, f"base_{fmt}_{int(time.time())}" + os.path.splitext(item["filename"])[1]))
    pp = video.pingpong(raw, store or os.path.splitext(raw)[0] + "_boucle.mp4")
    log(f"Clip de base créé pour {inf['name']} ({fmt}, LTX).")
    return pp


def do_video_lipsync(job):
    """Mode rapide, dernière étape : LatentSync cale la bouche du clip de base sur chaque tranche de voix,
    puis montage. Les tranches déjà faites sont gardées (reprise)."""
    post = db.q1("SELECT * FROM posts WHERE id=?", (job["post_id"],))
    inf = db.q1("SELECT * FROM influencers WHERE id=?", (post["influencer_id"],))
    jid = job["id"]
    work = os.path.join(config.influencer_dir(inf["id"]), f"post_{post['id']:04d}")
    fmt = post.get("format") or "short"
    timing = post.get("chapters") if isinstance(post.get("chapters"), dict) else {}
    with open(os.path.join(work, "plan.json"), "r", encoding="utf-8") as f:
        plan = json.load(f)
    db.update_post(post["id"], status="lèvres")
    vbase = os.path.join(work, "voyage_base_boucle.mp4")
    base0 = vbase if isinstance(post.get("voyage"), dict) and os.path.exists(vbase) else \
        absmedia(inf["base_clip_wide" if fmt == "long" else "base_clip"])
    bases = {}

    def base_for(k):
        """Clip de base de la scène k (voyage en plusieurs lieux), sinon le clip habituel."""
        p = os.path.join(work, f"voyage_base_{k + 1}_boucle.mp4")
        p = p if os.path.exists(p) else base0
        if p not in bases:
            bases[p] = video.duration(p)
        return p, bases[p]
    faces = [i for i, it in enumerate(plan) if it["kind"] == "face"]
    fixes = []
    t0 = time.time()
    clips = []
    for i, it in enumerate(plan):
        _check_cancel(jid)
        if it["kind"] == "broll":
            clips.append(_broll_clip(plan, i, work, fmt))
            continue
        out = os.path.join(work, f"clip_{i + 1:02d}.mp4")
        if not (os.path.exists(out) and os.path.getsize(out) > 10000):
            k = faces.index(i) + 1
            set_progress(jid, f"Synchronisation des lèvres {k}/{len(faces)} (LatentSync)…")
            base, loop_len = base_for(it.get("scene", 0))
            drive = video.loop_cut(base, it["start"] % loop_len, it["secs"] + 0.2,
                                   os.path.join(work, f"drive_{i + 1:02d}.mp4"))
            ts = time.time()
            for attempt in (1, 2):
                try:
                    lipsync.sync(drive, it["seg"], out, log)
                    gpu.record("lipsync", it["secs"], time.time() - ts)
                    break
                except InterruptedError:
                    raise
                except Exception as e:
                    if attempt == 1:
                        log(f"Vidéo #{post['id']} : lèvres {k}/{len(faces)}, échec ({str(e)[:200]}) → nouvel essai.")
                        continue
                    # Visage introuvable (chapeau, perruque, pénombre d'époque…) ou autre échec persistant :
                    # on garde le clip de base sur cette tranche, la vidéo va au bout.
                    import shutil as _sh
                    _sh.copyfile(drive, out)
                    fixes.append(k)
                    log(f"Vidéo #{post['id']} : lèvres {k}/{len(faces)} impossibles ({str(e)[:200]}) → "
                        f"clip de base conservé sur cette tranche.")
            left = sum(gpu.expected("lipsync", plan[j]["secs"]) or 0 for j in faces[k:])
            if not (fixes and fixes[-1] == k):
                log(f"Vidéo #{post['id']} : lèvres {k}/{len(faces)} ({it['secs']:.0f} s) en {time.time() - ts:.0f} s"
                    + (f", reste ~{left / 60:.0f} min" if left else ""))
        clips.append(out)
    log(f"Vidéo #{post['id']} : {len(faces)} tranche(s) synchronisée(s) en {time.time() - t0:.0f} s "
        f"(+ {len(plan) - len(faces)} plan(s) d'illustration)"
        + (f" ; {len(fixes)} sans synchronisation" if fixes else ""))
    _finish(post, inf, work, fmt, timing, clips, [it["secs"] for it in plan], "prête", jid)


def _finish(post, inf, work, fmt, timing, clips, durations, status, jid):
    set_progress(jid, "Montage final (sous-titres, mention IA)…")
    audio = absmedia(post["audio"])
    out = os.path.join(work, f"{inf['handle']}_{post['id']:04d}{'_16x9' if fmt == 'long' else ''}.mp4")
    video.assemble(clips, audio, timing.get("sections") or [post["script"]], timing.get("starts") or [0.0], out, fmt,
                   durations)
    db.update_post(post["id"], video=rel(out), srt=rel(os.path.splitext(out)[0] + ".srt"), status=status)


def do_video_anim(job):
    """Étape 2 de la vidéo : animation labiale (ComfyUI) + montage."""
    _p = db.q1("SELECT * FROM posts WHERE id=?", (job["post_id"],))
    _t = _p.get("chapters") if _p and isinstance(_p.get("chapters"), dict) else {}
    if _t.get("film"):
        _i = db.q1("SELECT * FROM influencers WHERE id=?", (_p["influencer_id"],))
        return _anim_film(job, _p, _i, os.path.join(config.influencer_dir(_i["id"]), f"post_{_p['id']:04d}"),
                          _p.get("format") or "short", _t)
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
    vy = post.get("voyage") if isinstance(post.get("voyage"), dict) else None
    scenes = []          # voyage : une image (l'influenceur dans le décor) par scène du scénario
    if vy:
        os.makedirs(work, exist_ok=True)
        sp = timing.get("voyage") if isinstance(timing, dict) else None
        n = len(sp["scenes"]) if sp else 1
        for k in range(n):
            name = f"voyage_scene_{k + 1}.png" if sp else "voyage_scene.png"
            if not os.path.exists(os.path.join(work, name)):
                before_comfy("klein")      # sinon rien à calculer : inutile de décharger / recharger LTX
            lbl = f"Scène {k + 1}/{n} : " if n > 1 else ""
            scenes.append(voyage.make_scene(portrait, os.path.join(work, name), scene_variant(vy, timing, k),
                                            lambda m, lbl=lbl: set_progress(jid, lbl + m), log, age=inf.get("age")))
        portrait = scenes[0]

    clips, durs = [], []
    if mode == "talk":
        engine = _engine(jid)
        if engine == "complet" and not ltx_ready():
            raise RuntimeError("LatentSync (mode rapide) n'est pas disponible et LTX-2.3 (mode complet) n'est pas "
                               "installé : installe LatentSync dans Réglages › Accélérations, puis « Reprendre ».")
        seg_max = config.get("lipsync_segment_s") if engine == "rapide" else config.get("talk_max_seconds")
        if fmt == "long" and config.get("broll_ratio") > 0:
            seg_max = min(seg_max, 15)          # tranches courtes : rythme des plans d'illustration
        if len(scenes) > 1:                     # au moins une tranche par scène
            seg_max = min(seg_max, max(6, video.duration(audio) / len(scenes)))
        segs = video.split_audio(audio, seg_max, work)
        plan = _plan(segs, fmt, timing, post, inf)
        with open(os.path.join(work, "plan.json"), "w", encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False)
        n_broll = sum(1 for it in plan if it["kind"] == "broll")
        log(f"Vidéo #{post['id']} : mode {engine}, {len(plan)} tranche(s) dont {n_broll} plan(s) d'illustration.")
        wf0 = comfy.load_workflow(config.get("workflow_talk")) if engine == "complet" else None
        scene = params.get("scene", "")
        prompt = with_age(config.get("talk_prompt"), inf) + (". " + scene if scene else "")
        fps = config.get("talk_fps")
        # Reprise : les segments déjà animés pour la même voix et le même format sont réutilisés.
        manifest_path = os.path.join(work, "segments.json")
        manifest = {"audio_mtime": os.path.getmtime(audio), "size": f"{tw}x{th}", "portrait": inf[key],
                    "scenes": len(scenes),
                    "segments": [round(x[1], 2) for x in segs], "engine": engine,
                    "kinds": [it["kind"] for it in plan]}
        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                reuse = json.load(f) == manifest
        except (OSError, ValueError):
            reuse = False
        if not reuse:
            for old in os.listdir(work):
                if old.startswith(("clip_", "broll_", "drive_")):
                    os.remove(os.path.join(work, old))
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(manifest, f)
        plan = _broll_images(plan, work, fmt, jid)
        if engine == "rapide":
            if len(scenes) > 1:
                for k, img in enumerate(scenes):
                    if not os.path.exists(os.path.join(work, f"voyage_base_{k + 1}_boucle.mp4")):
                        _base_clip(inf, fmt, img, jid, tw, th, store=os.path.join(work, f"voyage_base_{k + 1}_boucle.mp4"),
                                   action=_scene_action(timing, k))
            else:
                _base_clip(inf, fmt, portrait, jid, tw, th,
                           store=os.path.join(work, "voyage_base_boucle.mp4") if vy else None)
            db.update_post(post["id"], status="lèvres en file")
            add("video_lipsync", influencer_id=inf["id"], post_id=post["id"], priority=PRIO_VIDEO - 2, params=params)
            return
        state = {"img": None, "fixes": [], "scene": 0, "imgs": {}}
        size_key = f"{tw}x{th}"

        def render_once(seg, secs, label, tag, scale):
            if state["img"] is None:
                before_comfy("ltx")                  # redémarre ComfyUI s'il s'est arrêté
                state["img"] = True
                state["imgs"] = {}
            k = state["scene"] if scenes else 0
            if k not in state["imgs"]:
                state["imgs"][k] = comfy.upload(scenes[k] if scenes else portrait)
            act = _scene_action(timing, k)
            w2, h2 = (tw, th) if scale == 1 else (int(tw * scale) // 32 * 32, int(th * scale) // 32 * 32)
            wf = comfy.patch(wf0, {"image": state["imgs"][k], "audio": comfy.upload(seg),
                                   "prompt": prompt + (". While talking, " + act if act else ""),
                                   "width": w2, "height": h2, "seed": random.randint(1, 2**31 - 1), "fps": fps,
                                   "frames": comfy.frames_for(secs, fps, config.get("talk_frame_rule")),
                                   "seconds": comfy.seconds_for(secs),
                                   "prefix": f"influencer_studio/post_{post['id']:04d}_{tag}"})
            wd = gpu.Watchdog(size_key, secs, comfy.LOG_PATH,
                              lambda m: set_progress(jid, f"Animation {label} : {m}")) if config.get("watch_enabled") else None
            ts = time.time()
            files = comfy.run(wf, lambda m: set_progress(jid, f"Animation {label} : {m}"), watchdog=wd)
            item = comfy.pick(files, comfy.VIDEO_EXT)
            if not item:
                raise RuntimeError("le workflow de parole n'a produit aucune vidéo")
            dest = os.path.join(work, f"clip_{tag}" + os.path.splitext(item["filename"])[1])
            comfy.download(item, dest)
            took = time.time() - ts
            if scale == 1:
                gpu.record(size_key, secs, took)
            log(f"Vidéo #{post['id']} : {label} ({secs:.0f} s) animé en {took:.0f} s" +
                (f" (résolution réduite {w2}×{h2})" if scale != 1 else ""))
            return dest

        def render(seg, secs, label, tag, depth=0):
            """Anime une tranche. Si la mémoire vidéo sature et que le calcul se bloque ou traîne :
            1) on vide la mémoire et on réessaie ; 2) on coupe la tranche en deux ; 3) ComfyUI relancé
            en mode --lowvram (gardé ensuite) ; 4) dernier recours : résolution réduite pour cette tranche."""
            ladder = ["vider", "couper", "lowvram", "reduire"] if depth == 0 else ["lowvram", "reduire"]
            scale, errors = 1, 0
            while True:
                _check_cancel(jid)
                set_progress(jid, f"Animation {label} (ComfyUI)…")
                try:
                    return [(render_once(seg, secs, label, tag, scale), secs)]
                except (InterruptedError, comfy.Unavailable):
                    raise
                except comfy.Saturated as e:
                    log(f"{label} : {e}.")
                    step = ladder.pop(0) if ladder else None
                    while step == "couper" and secs < 6:
                        step = ladder.pop(0) if ladder else None
                    while step == "lowvram" and ("--lowvram" in (config.get("comfy_args") or "") or not comfy.owned()):
                        step = ladder.pop(0) if ladder else None
                    if step == "vider":
                        log("→ mémoire vidée, nouvel essai.")
                        comfy.free_memory()
                        _wait_queue_empty()
                    elif step == "couper":
                        sub = os.path.join(work, f"split_{tag}")
                        os.makedirs(sub, exist_ok=True)
                        parts = video.split_audio(seg, secs / 2 + 0.6, sub)
                        log(f"→ tranche coupée en {len(parts)} morceaux plus légers.")
                        comfy.free_memory()
                        _wait_queue_empty()
                        out = []
                        for k, (pseg, psecs) in enumerate(parts):
                            out += render(pseg, psecs, f"{label}{chr(97 + k)}", f"{tag}{chr(97 + k)}", depth + 1)
                        return out
                    elif step == "lowvram":
                        log("→ ComfyUI relancé en mode économe en mémoire vidéo (--lowvram), gardé pour la suite.")
                        comfy.restart_with(((config.get("comfy_args") or "") + " --lowvram").strip(), log)
                        state["img"] = None
                    elif step == "reduire":
                        scale = 0.75
                        log("→ dernier recours : cette tranche est animée en résolution réduite (75 %).")
                        comfy.free_memory()
                        _wait_queue_empty()
                    else:
                        # Plutôt que d'abandonner toute la vidéo : cette tranche devient un plan fixe animé
                        # (lent zoom sur l'influenceur), la voix continue. La vidéo va au bout.
                        out = os.path.join(work, f"clip_{tag}.mp4")
                        video.still_clip(scenes[state["scene"]] if scenes else portrait, secs, out, fmt,
                                         variant=len(state["fixes"]))
                        state["fixes"].append(label)
                        log(f"→ {label} : mémoire insuffisante malgré tout, remplacé par un plan fixe animé "
                            f"(sans mouvement des lèvres) pour que la vidéo aille au bout.")
                        return [(out, secs)]
                except Exception as e:
                    errors += 1
                    dead = comfy.process_alive() is False or isinstance(e, comfy.Busy)
                    log(f"{label}, tentative {errors} : {e}")
                    if errors >= 3:
                        raise
                    if dead:
                        comfy.stop()                         # vraiment planté ou bloqué : relancé à la tentative suivante
                        state["img"] = None
                    else:
                        comfy.free_memory()                  # occupé ou à court de mémoire : on vide et on réessaie
                        _wait_queue_empty()

        t0 = time.time()
        for i, (seg, secs) in enumerate(segs, 1):
            _check_cancel(jid)
            tag = f"{i:02d}"
            state["scene"] = min(plan[i - 1].get("scene", 0), max(0, len(scenes) - 1))
            if plan[i - 1]["kind"] == "broll":
                clips.append(_broll_clip(plan, i - 1, work, fmt))
                durs.append(secs)
                continue
            whole = [f for f in os.listdir(work) if f.startswith(f"clip_{tag}.") and f.lower().endswith(comfy.VIDEO_EXT)
                     and os.path.getsize(os.path.join(work, f)) > 10000]
            parts_file = os.path.join(work, f"clip_{tag}.parts")
            if whole:
                clips.append(os.path.join(work, whole[0]))
                durs.append(secs)
                continue
            if os.path.exists(parts_file):
                with open(parts_file, "r", encoding="utf-8") as f:
                    parts = [(os.path.join(work, x), d) for x, d in json.load(f)]
                if all(os.path.exists(x) for x, _ in parts):
                    clips.extend(x for x, _ in parts)
                    durs.extend(d for _, d in parts)
                    continue
            exp = gpu.expected(size_key, secs)
            label = f"segment {i}/{len(segs)}"
            try:
                got = render(seg, secs, label, tag)
            except (InterruptedError, comfy.Unavailable):
                raise
            except Exception as e:
                raise RuntimeError(
                    f"Animation du {label} impossible : {e}"
                    + ("" if comfy.process_alive() is not False else
                       "\nComfyUI s'est arrêté. Fin de data/comfyui.log :\n" + comfy._tail(comfy.LOG_PATH))
                    + f"\n{i - 1} segment(s) déjà animé(s) sont conservés : « Reprendre » repartira du segment {i}.")
            if len(got) > 1:
                with open(parts_file, "w", encoding="utf-8") as f:
                    json.dump([[os.path.basename(x), d] for x, d in got], f)
            clips.extend(x for x, _ in got)
            durs.extend(d for _, d in got)
            if exp:
                left = sum(gpu.expected(size_key, s2) or 0 for _, s2 in segs[i:])
                if left:
                    log(f"Vidéo #{post['id']} : reste environ {left / 60:.0f} min d'animation.")
        log(f"Animation de la vidéo #{post['id']} : {len(segs)} segment(s) en {time.time() - t0:.0f} s"
            + (f" ; {len(state['fixes'])} en plan fixe faute de mémoire ({', '.join(state['fixes'])})"
               if state["fixes"] else ""))
    else:
        set_progress(jid, "Aperçu sans animation labiale…")
        clips.append(video.preview_clip(portrait, video.duration(audio) + 0.2, os.path.join(work, "apercu.mp4"), fmt))
        durs = None

    _finish(post, inf, work, fmt, timing, clips, durs, "prête" if mode == "talk" else "aperçu", jid)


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


def auto_resume():
    """Au démarrage : relance les vidéos interrompues (appli fermée, plantage, redémarrage du PC) ou restées en
    erreur passagère, à partir de l'étape atteinte. Les erreurs de configuration restent signalées sans relance."""
    if not config.get("auto_resume"):
        return 0
    n = 0
    for p_ in db.q("SELECT id, status FROM posts WHERE video IS NULL AND status IN ('interrompue','erreur','nouvel essai')"):
        last = db.q1("SELECT error FROM jobs WHERE post_id=? ORDER BY id DESC LIMIT 1", (p_["id"],))
        if p_["status"] == "erreur" and last and last.get("error") and _fatal(last["error"]):
            continue
        if resume_post(p_["id"]):
            n += 1
    if n:
        log(f"Reprise automatique : {n} vidéo(s) relancée(s) là où elles s'étaient arrêtées.")
    return n


def resume_post(post_id):
    """Reprend une vidéo interrompue ou en erreur à la bonne étape (les segments déjà animés sont gardés)."""
    p_ = db.q1("SELECT * FROM posts WHERE id=?", (post_id,))
    if not p_:
        return None
    active = db.q1("SELECT id FROM jobs WHERE post_id=? AND status IN ('queued','running') ORDER BY id DESC LIMIT 1",
                   (post_id,))
    if active:
        return active["id"]          # déjà en cours ou en file : pas de doublon
    db.x("UPDATE jobs SET status='cancelled' WHERE post_id=? AND status='error'", (post_id,))
    last = db.q1("SELECT params FROM jobs WHERE post_id=? ORDER BY id DESC LIMIT 1", (post_id,))
    params = (last or {}).get("params") or {}
    has_audio = bool(p_.get("audio") and os.path.exists(absmedia(p_["audio"])) and p_.get("chapters") is not None)
    kind = "video_anim" if has_audio else "video_voice"
    if has_audio and p_.get("status") in ("lèvres en file", "lèvres", "erreur", "interrompue"):
        last_kind = db.q1("SELECT kind FROM jobs WHERE post_id=? ORDER BY id DESC LIMIT 1", (post_id,))
        if last_kind and last_kind["kind"] == "video_lipsync":
            kind = "video_lipsync"
    db.update_post(post_id, status="animation en file" if has_audio else "en file")
    return add(kind, influencer_id=p_["influencer_id"], post_id=post_id, params=params,
               priority=PRIO_VIDEO - 1 if has_audio else PRIO_VIDEO)


def _wait_queue_empty(limit=300):
    t_wait = time.time()
    while not comfy.queue_empty() and time.time() - t_wait < limit:
        time.sleep(3)
    time.sleep(5)


FATAL_HINTS = ("introuvable", "indique", "consentement", "refusé", "manquants", "format non pris en charge",
               "n'a presque rien compris", "aucun python", "workflow absent", "format « interface »")


def _fatal(e):
    """Erreur de configuration : inutile de réessayer automatiquement."""
    m = str(e).lower()
    return any(h in m for h in FATAL_HINTS)


# ---------------------------------------------------------------- superviseur anti-blocage
DIAG_DIR = os.path.join(config.DATA, "diagnostics")
_stall_actions = {}


def diagnostic_report(reason=""):
    """Rapport complet pour comprendre un blocage : état des tâches, de ComfyUI, de la carte graphique,
    journaux, et pile d'exécution de chaque fil de l'appli. Enregistré dans data/diagnostics."""
    import sys
    import platform
    out = [f"Influenceurs IA Studio — rapport de diagnostic {time.strftime('%Y-%m-%d %H:%M:%S')}",
           f"Motif : {reason or 'demandé depuis l’interface'}",
           f"Python {sys.version.split()[0]} — {platform.platform()}", ""]
    cfg = dict(config.load())
    try:
        hw = hardware.detect()
        out.append(f"Matériel : {hw.get('gpu')} — {(hw.get('vram_mb') or 0) / 1024:.1f} Go de VRAM, "
                   f"{(hw.get('ram_mb') or 0) / 1024:.1f} Go de RAM, capacité CUDA {hw.get('cc')} ; "
                   f"profil suggéré {hardware.pick(hw)}, appliqué {cfg.get('hw_profile') or '—'}\n")
    except Exception:
        pass
    out.append("== Réglages ==")
    out += [f"{k} = {v}" for k, v in sorted(cfg.items()) if k not in ("signature_text", "base_prompt", "talk_prompt")]
    out.append("\n== Tâches (30 dernières) ==")
    for j in db.q("SELECT id, kind, status, attempts, progress, error, created, updated FROM jobs ORDER BY id DESC LIMIT 30"):
        age = time.time() - (j["updated"] or 0)
        out.append(f"#{j['id']} {j['kind']} {j['status']} essais={j.get('attempts') or 0} "
                   f"(il y a {age / 60:.0f} min) — {j['progress']}" + (f"\n    ERREUR : {j['error'][:600]}" if j["error"] else ""))
    out.append("\n== Carte graphique ==")
    try:
        out.append(subprocess.run(["nvidia-smi"], capture_output=True, text=True, timeout=15,
                                  creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0).stdout[-3000:])
    except Exception as e:
        out.append(f"nvidia-smi indisponible : {e}")
    snap = gpu.snapshot()
    out.append(f"Instantané : {snap}")
    out.append("\n== ComfyUI ==")
    out.append(f"url={config.get('comfy_url')} répond={comfy.is_up(3)} lancé_par_l_appli={comfy.process_alive()} "
               f"file={comfy.queue_info()} options={config.get('comfy_args')}")
    out.append(comfy._tail(comfy.LOG_PATH, 80))
    out.append("\n== Services ==")
    out.append(f"Qwen3-TTS chargé={tts.is_loaded()} — LatentSync chargé={lipsync.is_loaded()} "
               f"prêt={lipsync.ready()} — installation LatentSync={lipsync.STATE}")
    out.append("\n== Journal de l'appli (fin) ==")
    try:
        with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
            out.append("".join(f.readlines()[-300:]))
    except OSError:
        out.append("\n".join(LOG[-300:]))
    out.append("\n== Fils d'exécution de l'appli (où chaque fil est en train d'attendre) ==")
    names = {t.ident: t.name for t in threading.enumerate()}
    for tid, frame in sys._current_frames().items():
        out.append(f"--- {names.get(tid, tid)}")
        out.append("".join(traceback.format_stack(frame)[-8:]))
    os.makedirs(DIAG_DIR, exist_ok=True)
    path = os.path.join(DIAG_DIR, f"diagnostic_{time.strftime('%Y%m%d_%H%M%S')}.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(str(x) for x in out))
    return path


def supervisor():
    """Toutes les 30 s : si la tâche en cours n'a plus avancé depuis trop longtemps, rapport de diagnostic,
    puis déblocage du programme concerné (la tâche échoue proprement et repart par un nouvel essai)."""
    while True:
        time.sleep(30)
        try:
            j = db.q1("SELECT * FROM jobs WHERE status='running' ORDER BY updated LIMIT 1")
            if not j:
                continue
            limit = (config.get("stall_minutes") or {}).get(j["kind"], 30) * 60
            idle = time.time() - (j["updated"] or time.time())
            if idle < limit:
                continue
            n = _stall_actions.get(j["id"], 0)
            if n and idle < limit + n * 300:          # on laisse 5 min à chaque action pour agir
                continue
            _stall_actions[j["id"]] = n + 1
            res = RESOURCE.get(j["kind"])
            path = diagnostic_report(f"tâche #{j['id']} ({j['kind']}) sans avancement depuis {idle / 60:.0f} min "
                                     f"— « {j['progress']} »")
            log(f"⚠ Tâche #{j['id']} bloquée depuis {idle / 60:.0f} min (« {j['progress']} »). "
                f"Diagnostic : {os.path.basename(path)}. Déblocage…")
            set_progress(j["id"], f"Bloquée depuis {idle / 60:.0f} min : déblocage automatique…")
            if n == 0:
                comfy.cancel_prompt()                  # calcul ComfyUI en cours interrompu
                if res == "tts":
                    tts.kill_leftover(log)             # Qwen3-TTS figé : le fil qui l'attend reçoit une erreur
                elif res == "lipsync":
                    lipsync.kill(log)
            else:                                      # toujours bloqué : on arrête tout ce qui peut retenir le fil
                tts.kill_leftover(log)
                lipsync.kill(log)
                comfy.cancel_prompt()
                if comfy.process_alive():
                    comfy.stop()
                    log("ComfyUI arrêté pour débloquer la tâche (relancé automatiquement ensuite).")
        except Exception as e:
            log(f"Superviseur : {e}")


def _check_cancel(jid):
    if jid in _cancel:
        raise InterruptedError("Annulée")


HANDLERS = {"portrait": do_portrait, "voices": do_voices, "voice_clone": do_voice_clone,
            "video_lipsync": do_video_lipsync,
            "video": do_video_voice,          # ancien nom (file créée par une version précédente)
            "video_voice": do_video_voice, "video_anim": do_video_anim}

# Moteur occupé par chaque type de tâche : la file enchaîne de préférence les tâches du moteur déjà chargé.
RESOURCE = {"portrait": "comfy", "video_anim": "comfy", "voices": "tts", "voice_clone": "tts",
            "video_lipsync": "lipsync",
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
            cond += " AND kind IN ('voices','voice_clone','video_voice','video','video_lipsync')"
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
            attempts = (job.get("attempts") or 0) + 1
            if attempts <= config.get("auto_retry") and not _fatal(e):
                db.x("UPDATE jobs SET status='queued', attempts=?, error=?, progress=?, updated=? WHERE id=?",
                     (attempts, str(e)[:2000], f"Nouvel essai automatique dans 1 min ({attempts}/{config.get('auto_retry')})",
                      time.time(), job["id"]))
                _job_wait[job["id"]] = time.time() + 60
                if job.get("post_id"):
                    db.update_post(job["post_id"], status="nouvel essai")
                log(f"Tâche #{job['id']} : {str(e)[:300]} — nouvel essai automatique dans 1 min "
                    f"({attempts}/{config.get('auto_retry')}).")
                log(traceback.format_exc()[-1200:])
                continue
            db.x("UPDATE jobs SET status='error', error=?, progress='Erreur', updated=? WHERE id=?",
                 (str(e)[:2000], time.time(), job["id"]))
            if job.get("post_id"):
                db.update_post(job["post_id"], status="erreur")
            log(f"Tâche #{job['id']} en erreur : {e}")
            log(traceback.format_exc()[-1500:])


def keep_awake():
    """Windows : empêche la mise en veille tant qu'une tâche est en file ou en cours (rendu long sur un PC
    cloud comme Shadow, qui se met en veille quand il est inactif)."""
    if os.name != "nt":
        return
    import ctypes
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_AWAYMODE_REQUIRED = 0x80000000, 0x00000001, 0x00000040
    awake = False
    while True:
        try:
            busy = db.q1("SELECT COUNT(*) n FROM jobs WHERE status IN ('queued','running')")["n"] > 0
            if busy and config.get("prevent_sleep"):
                ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED)
                if not awake:
                    log("Rendu en cours : mise en veille de Windows bloquée jusqu'à la fin des tâches.")
                awake = True
            elif awake:
                ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
                log("Plus aucune tâche : mise en veille de Windows de nouveau autorisée.")
                awake = False
        except Exception:
            pass
        time.sleep(30)


def start():
    threading.Thread(target=supervisor, daemon=True, name="superviseur").start()
    threading.Thread(target=keep_awake, daemon=True, name="anti-veille").start()
    reconcile_posts()
    auto_resume()
    tts.kill_leftover(log)
    labial.upgrade_size_tokens(log)
    migrate_queue()
    t = threading.Thread(target=worker, daemon=True, name="gpu-worker")
    t.start()
    return t


def delete_influencer_media(inf_id):
    d = os.path.join(config.MEDIA, f"inf_{inf_id:03d}")
    shutil.rmtree(d, ignore_errors=True)
