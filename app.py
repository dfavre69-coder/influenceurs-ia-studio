"""Influenceurs IA Studio — serveur local (Flask) + interface web."""
import json
import os
import random
import sys
import threading
import time
import webbrowser

from flask import Flask, abort, jsonify, request, send_file, send_from_directory

from core import comfy, config, db, faces, hardware, jobs, labial, lipsync, llm, qwen_setup, sage, seed, voyage

ROOT = config.ROOT
WEB = os.path.join(ROOT, "web")
app = Flask(__name__, static_folder=None)
VERSION = "2.8.5"


def media_url(rel):
    return "/media/" + rel if rel else None


def enrich(inf):
    inf["portrait_url"] = media_url(inf.get("portrait"))
    inf["voice_url"] = media_url(inf.get("voice_ref"))
    inf["portrait_wide_url"] = media_url(inf.get("portrait_wide"))
    inf["voice_test_url"] = media_url(inf.get("voice_test"))
    inf["base_clip_url"] = media_url(inf.get("base_clip"))
    inf["base_clip_wide_url"] = media_url(inf.get("base_clip_wide"))
    return inf


# ---------------------------------------------------------------- pages
@app.get("/")
def index():
    return send_from_directory(WEB, "index.html")


@app.get("/static/<path:p>")
def static_files(p):
    return send_from_directory(WEB, p)


@app.get("/media/<path:p>")
def media(p):
    return send_from_directory(config.MEDIA, p)


# ---------------------------------------------------------------- statut / réglages
@app.get("/api/status")
def status():
    tp = config.get("tts_python")
    counts = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM jobs GROUP BY status")}
    return jsonify({
        "version": VERSION,
        "comfy": comfy.is_up(1),
        "ollama": llm.is_up(),
        "llm": llm.engine(),
        "claude": llm.claude_available(),
        "tts_loaded": __import__("core.tts", fromlist=["tts"]).is_loaded(),
        "tts": bool(tp and os.path.exists(tp)),
        "tts_setup": qwen_setup.STATE["step"] if qwen_setup.STATE["running"] else
                     ("Erreur : " + qwen_setup.STATE["error"][-200:] if qwen_setup.STATE["error"] else ""),
        "workflow_portrait": comfy.describe(config.get("workflow_portrait")),
        "workflow_talk": comfy.describe(config.get("workflow_talk")),
        "influencers": db.count_influencers(),
        "with_portrait": db.q1("SELECT COUNT(*) n FROM influencers WHERE portrait IS NOT NULL")["n"],
        "with_voice": db.q1("SELECT COUNT(*) n FROM influencers WHERE voice_ref IS NOT NULL")["n"],
        "voice_avg": (db.q1("SELECT AVG(voice_score) a FROM influencers WHERE voice_score IS NOT NULL") or {}).get("a"),
        "voice_weak": db.q1("SELECT COUNT(*) n FROM influencers WHERE voice_ref IS NOT NULL AND "
                            "(voice_score IS NULL OR voice_score < ?)", (config.get("voice_min_score"),))["n"],
        "jobs": counts,
    })


@app.get("/api/settings")
def get_settings():
    return jsonify({"settings": config.load(), "ollama_models": llm.models()})


@app.post("/api/settings")
def set_settings():
    return jsonify(config.update(request.get_json(force=True)))


@app.post("/api/workflows/import")
def import_workflow():
    kind = request.get_json(force=True).get("kind", "talk")
    try:
        wf = comfy.import_last(kind)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    name = config.get("workflow_talk" if kind == "talk" else "workflow_portrait")
    if kind == "portrait" and name == "portrait_zimage.json":
        name = "portrait_perso.json"
        config.update({"workflow_portrait": name})
    with open(config.workflow_path(name), "w", encoding="utf-8") as f:
        json.dump(wf, f, ensure_ascii=False, indent=1)
    return jsonify({"ok": True, "file": name, "info": comfy.describe(name)})


@app.post("/api/workflows/upload")
def upload_workflow():
    kind = request.form.get("kind", "talk")
    f = request.files.get("file")
    if not f:
        abort(400)
    try:
        wf = json.load(f.stream)
    except Exception:
        return jsonify({"ok": False, "error": "Fichier JSON invalide"}), 400
    if "nodes" in wf and "links" in wf:
        return jsonify({"ok": False, "error": "Format « interface » : exporte le workflow au format API "
                                              "(ComfyUI > Workflow > Exporter (API))."}), 400
    name = config.get("workflow_talk") if kind == "talk" else "portrait_perso.json"
    if kind != "talk":
        config.update({"workflow_portrait": name})
    with open(config.workflow_path(name), "w", encoding="utf-8") as fp:
        json.dump(wf, fp, ensure_ascii=False, indent=1)
    return jsonify({"ok": True, "file": name, "info": comfy.describe(name)})


@app.post("/api/workflows/reset_portrait")
def reset_portrait_wf():
    config.update({"workflow_portrait": "portrait_zimage.json"})
    return jsonify({"ok": True})


@app.post("/api/labial/install")
def labial_install():
    labial.start_install(jobs.log)
    return jsonify({"ok": True})


@app.get("/api/labial/status")
def labial_status():
    st = dict(labial.STATE)
    st["installed"] = os.path.exists(config.workflow_path(config.get("workflow_talk")))
    st["missing"] = [m["name"] for m in labial.missing_models()]
    st["needed"] = config.get("base_engine") != "photo" or config.get("talk_engine") != "rapide"
    return jsonify(st)


@app.post("/api/lipsync/install")
def lipsync_install():
    lipsync.STATE["error"] = ""
    config.update({"lipsync_fail": ""})
    lipsync.start_install(jobs.log)
    return jsonify({"ok": True})


@app.get("/api/lipsync/status")
def lipsync_status():
    st = dict(lipsync.STATE)
    st["ready"] = lipsync.ready()
    st["engine"] = config.get("talk_engine")
    st["version"] = lipsync.version() if st["ready"] or st["running"] else config.get("lipsync_version")
    return jsonify(st)


@app.post("/api/sage/install")
def sage_install():
    sage.start_install(jobs.log)
    return jsonify({"ok": True})


@app.get("/api/sage/status")
def sage_status():
    st = dict(sage.STATE)
    st["enabled"] = sage.enabled()
    return jsonify(st)


@app.post("/api/influencers/<int:iid>/reset_base")
def reset_base(iid):
    db.update_influencer(iid, base_clip=None, base_clip_wide=None)
    return jsonify({"ok": True})


@app.get("/api/comfy/state")
def comfy_state():
    """État de ComfyUI vu par l'appli (sans passer par son interface web)."""
    import requests as rq
    st = {"url": config.get("comfy_url"), "up": False, "owned": comfy.process_alive() is True,
          "args": config.get("comfy_args") or "", "log": comfy._tail(comfy.LOG_PATH, 8)}
    try:
        r = rq.get(comfy.url("/system_stats"), timeout=(3, 15))
        st["http"] = r.status_code
        st["server"] = r.headers.get("Server", "")
        if r.ok:
            st["up"] = True
            dev = (r.json().get("devices") or [{}])[0]
            st["version"] = (r.json().get("system") or {}).get("comfyui_version", "")
            st["vram_free"] = round((dev.get("vram_free") or 0) / 2**30, 1)
    except Exception as e:
        st["error"] = str(e)[:200]
    q = comfy.queue_info()
    if q:
        st["running"], st["pending"] = q
    return jsonify(st)


@app.post("/api/comfy/clear")
def comfy_clear():
    comfy.cancel_prompt()           # vide la file et interrompt le calcul en cours
    return jsonify({"ok": True})


@app.post("/api/diagnostic")
def diagnostic():
    path = jobs.diagnostic_report("demandé depuis l'interface")
    return jsonify({"ok": True, "file": os.path.basename(path)})


@app.get("/api/diagnostic/<name>")
def diagnostic_file(name):
    if not name.startswith("diagnostic_") or "/" in name or "\\" in name:
        abort(404)
    return send_file(os.path.join(jobs.DIAG_DIR, name), as_attachment=True)


@app.get("/api/autostart")
def autostart_get():
    from core import autostart
    return jsonify({"enabled": autostart.enabled(), "available": os.name == "nt"})


@app.post("/api/autostart")
def autostart_set():
    from core import autostart
    try:
        on = autostart.set_enabled(bool(request.get_json(force=True).get("enabled")))
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    return jsonify({"ok": True, "enabled": on})


@app.get("/api/hardware")
def hardware_status():
    return jsonify(hardware.status())


@app.post("/api/hardware/apply")
def hardware_apply():
    key = (request.get_json(force=True) or {}).get("profile") or None
    if key == "manuel":
        config.update({"hw_profile": "manuel"})
        return jsonify({"ok": True, "profile": "manuel"})
    k, values = hardware.apply(key, jobs.log)
    if not k:
        return jsonify({"ok": False, "error": "Carte graphique NVIDIA non détectée."}), 400
    return jsonify({"ok": True, "profile": k, "values": values})


@app.get("/api/gpu")
def gpu():
    """Diagnostic : mémoire de la carte graphique et programmes qui l'occupent (nvidia-smi)."""
    import subprocess
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        mem = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.used,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10, creationflags=flags).stdout.strip()
        procs = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory",
                                "--format=csv,noheader,nounits"],
                               capture_output=True, text=True, timeout=10, creationflags=flags).stdout.strip()
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})
    name, used, total = [x.strip() for x in mem.split("\n")[0].split(",")]
    # Sous Windows (pilote WDDM), nvidia-smi liste aussi l'interface de Windows et ne donne pas
    # la mémoire par programme ([N/A]) : on ne garde que les programmes de calcul utiles.
    plist = []
    for line in procs.splitlines():
        parts = [x.strip() for x in line.split(",")]
        if len(parts) != 3:
            continue
        name = os.path.basename(parts[1].replace("\\", "/"))
        mb = int(parts[2]) if parts[2].isdigit() else None
        if mb is not None or name.lower().startswith(("python", "ollama", "comfy")):
            plist.append({"pid": parts[0], "name": name, "mb": mb})
    return jsonify({"ok": True, "name": name, "used": int(used), "total": int(total), "procs": plist,
                    "tts_worker_alive": os.path.exists(os.path.join(config.DATA, "tts_worker.pid"))})


@app.post("/api/gpu/free")
def gpu_free():
    from core import tts
    killed = tts.kill_leftover(jobs.log)
    comfy.free_memory()
    return jsonify({"ok": True, "tts_killed": killed})


@app.get("/api/log")
def get_log():
    return jsonify(jobs.LOG[-200:])


# ---------------------------------------------------------------- influenceurs
@app.get("/api/influencers")
def list_influencers():
    sql = ("SELECT i.*, (SELECT COUNT(*) FROM posts p WHERE p.influencer_id=i.id AND p.video IS NOT NULL) posts "
           "FROM influencers i WHERE 1=1")
    args = []
    g = request.args.get("gender")
    if g in ("F", "M"):
        sql += " AND gender=?"
        args.append(g)
    qs = request.args.get("q")
    if qs:
        sql += " AND (name LIKE ? OR handle LIKE ? OR niche LIKE ? OR city LIKE ?)"
        args += [f"%{qs}%"] * 4
    if request.args.get("fav") == "1":
        sql += " AND favorite=1"
    sql += " ORDER BY favorite DESC, id"
    return jsonify([enrich(i) for i in db.q(sql, args)])


@app.get("/api/influencers/<int:iid>")
def get_influencer(iid):
    inf = db.q1("SELECT * FROM influencers WHERE id=?", (iid,))
    if not inf:
        abort(404)
    posts = db.q("SELECT * FROM posts WHERE influencer_id=? ORDER BY id DESC", (iid,))
    for p in posts:
        p["video_url"] = media_url(p.get("video"))
        p["audio_url"] = media_url(p.get("audio"))
        p["srt_url"] = media_url(p.get("srt"))
    inf = enrich(inf)
    inf["posts_list"] = posts
    inf["jobs"] = db.q("SELECT * FROM jobs WHERE influencer_id=? OR post_id IN "
                       "(SELECT id FROM posts WHERE influencer_id=?) ORDER BY id DESC LIMIT 10", (iid, iid))
    return jsonify(inf)


EDITABLE = {"name", "handle", "age", "city", "niche", "bio", "portrait_prompt", "voice_instruct",
            "voice_ref_text", "favorite"}


@app.post("/api/influencers/<int:iid>")
def edit_influencer(iid):
    data = request.get_json(force=True)
    fields = {k: v for k, v in data.items() if k in EDITABLE}
    persona = data.get("persona")
    if isinstance(persona, dict):
        cur = db.q1("SELECT persona FROM influencers WHERE id=?", (iid,))["persona"] or {}
        cur.update({k: v for k, v in persona.items() if k in ("personality", "speech_style", "catchphrase")})
        fields["persona"] = cur
    db.update_influencer(iid, **fields)
    return jsonify({"ok": True})


@app.post("/api/influencers/new")
def new_influencer():
    data = request.get_json(force=True)
    g = data.get("gender") if data.get("gender") in ("F", "M") else random.choice("FM")
    rng = random.Random()
    pool = seed.WOMEN if g == "F" else seed.MEN
    first, last, origin = rng.choice(pool)
    first = data.get("first") or first
    last = data.get("last") or last
    niche = data.get("niche") if data.get("niche") in seed.NICHES else rng.choice(list(seed.NICHES))
    used = {r["handle"] for r in db.q("SELECT handle FROM influencers")}
    p = seed._make(rng, g, first, last, origin, niche, used, set())
    iid = db.insert_influencer(p)
    jobs.add("voices", influencer_id=iid, params={"ids": [iid]}, priority=5)
    jobs.add("portrait", influencer_id=iid, priority=5)
    return jsonify({"ok": True, "id": iid})


@app.delete("/api/influencers/<int:iid>")
def delete_influencer(iid):
    db.x("DELETE FROM posts WHERE influencer_id=?", (iid,))
    db.x("DELETE FROM jobs WHERE influencer_id=? AND status!='running'", (iid,))
    db.x("DELETE FROM influencers WHERE id=?", (iid,))
    jobs.delete_influencer_media(iid)
    return jsonify({"ok": True})


@app.post("/api/influencers/<int:iid>/portrait")
def regen_portrait(iid):
    data = request.get_json(force=True) or {}
    jid = jobs.add("portrait", influencer_id=iid,
                   params={"new_seed": bool(data.get("new_seed", True)), "extra": data.get("extra", ""),
                           "wide": bool(data.get("wide"))}, priority=5)
    return jsonify({"ok": True, "job": jid})


@app.post("/api/influencers/<int:iid>/voice")
def regen_voice(iid):
    replace = bool((request.get_json(force=True) or {}).get("replace_clone"))
    jid = jobs.add("voices", influencer_id=iid, params={"ids": [iid], "force": True, "replace_clone": replace},
                   priority=5)
    return jsonify({"ok": True, "job": jid})


CLONE_EXT = (".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".mp4", ".mov", ".mkv", ".webm")
CONSENT = ("Je certifie que cette voix est la mienne, ou que la personne m'a donné son accord pour la cloner "
           "et l'utiliser dans des vidéos générées par IA.")


@app.post("/api/influencers/<int:iid>/clone")
def clone_voice(iid):
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"ok": False, "error": "Choisis un fichier audio."}), 400
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in CLONE_EXT:
        return jsonify({"ok": False, "error": "Format non pris en charge (" + ext + ")."}), 400
    if request.form.get("consent") != "1":
        return jsonify({"ok": False, "error": "Coche l'attestation de consentement pour cloner une voix."}), 400
    d = config.influencer_dir(iid)
    up = os.path.join(d, f"clone_upload_{int(time.time())}{ext}")
    f.save(up)
    jid = jobs.add("voice_clone", influencer_id=iid, priority=5,
                   params={"upload": jobs.rel(up), "text": request.form.get("text", ""), "consent": CONSENT,
                           "filename": f.filename})
    return jsonify({"ok": True, "job": jid})


@app.post("/api/influencers/<int:iid>/copy_voice")
def copy_voice(iid):
    try:
        jobs.copy_voice(iid, int(request.get_json(force=True)["from"]))
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    return jsonify({"ok": True})


@app.post("/api/influencers/<int:iid>/topics")
def topics(iid):
    inf = db.q1("SELECT * FROM influencers WHERE id=?", (iid,))
    try:
        return jsonify({"ok": True, "topics": llm.suggest_topics(inf)})
    except Exception as e:
        return jsonify({"ok": False, "topics": inf["persona"].get("topics", []), "error": str(e)})


@app.post("/api/voices/all")
def all_voices():
    force = bool((request.get_json(force=True) or {}).get("force"))
    ids = [r["id"] for r in db.q("SELECT id FROM influencers ORDER BY id")]
    jobs.add_voice_batches(ids, force)
    return jsonify({"ok": True})


@app.post("/api/voices/improve")
def improve_voices():
    return jsonify({"ok": True, "count": jobs.improve_weak_voices()})


@app.post("/api/portraits/all")
def all_portraits():
    missing = bool((request.get_json(force=True) or {}).get("missing_only", True))
    sql = "SELECT id FROM influencers" + (" WHERE portrait IS NULL" if missing else "")
    n = 0
    for r in db.q(sql):
        jobs.add("portrait", influencer_id=r["id"], params={"new_seed": not missing}, priority=jobs.PRIO_PORTRAIT)
        n += 1
    return jsonify({"ok": True, "count": n})


# ---------------------------------------------------------------- publications
@app.post("/api/posts")
def create_post():
    d = request.get_json(force=True)
    iid = int(d["influencer_id"])
    fmt = "long" if d.get("format") == "long" else "short"
    script = (d.get("script") or "").strip() or None
    if fmt == "long" and not script and not (d.get("topic") or "").strip() and not d.get("voyage"):
        return jsonify({"ok": False, "error": "Indique un sujet ou colle un texte."}), 400
    vy = None
    if d.get("voyage"):
        try:
            vy = voyage.resolve(d["voyage"])
        except ValueError as e:
            return jsonify({"ok": False, "error": str(e)}), 400
    pid = db.x("INSERT INTO posts (influencer_id, topic, script, status, format, voyage, created) VALUES (?,?,?,?,?,?,?)",
               (iid, d.get("topic", ""), script, "en file", fmt, json.dumps(vy, ensure_ascii=False) if vy else None,
                time.time()))
    jid = jobs.add("video_voice", influencer_id=iid, post_id=pid, priority=jobs.PRIO_VIDEO,
                   params={"seconds": int(d.get("seconds") or config.get("script_seconds")),
                           "minutes": float(d.get("minutes") or config.get("long_minutes")),
                           "extra": d.get("extra", ""), "preview": bool(d.get("preview"))})
    return jsonify({"ok": True, "post": pid, "job": jid})


@app.post("/api/posts/<int:pid>/resume")
def resume_post(pid):
    jid = jobs.resume_post(pid)
    return jsonify({"ok": bool(jid), "job": jid})


@app.get("/api/voyages")
def voyages_list():
    return jsonify({"presets": voyage.presets_public(), "model": config.get("voyage_edit_model")})


@app.get("/api/posts")
def feed():
    jobs.reconcile_posts()
    fmt = "long" if request.args.get("format") == "long" else "short"
    posts = db.q("SELECT p.*, i.name, i.handle, i.portrait, i.portrait_wide FROM posts p "
                 "JOIN influencers i ON i.id=p.influencer_id "
                 "WHERE COALESCE(p.format,'short')=? AND (p.video IS NOT NULL OR ?) ORDER BY p.id DESC LIMIT 200",
                 (fmt, 1 if request.args.get("all") else 0))
    for p in posts:
        p["video_url"] = media_url(p["video"])
        p["srt_url"] = media_url(p.get("srt"))
        p["portrait_url"] = media_url(p["portrait"])
        if not p["video"]:
            j = db.q1("SELECT kind, status, progress, error FROM jobs WHERE post_id=? ORDER BY id DESC LIMIT 1", (p["id"],))
            p["job"] = j
    return jsonify(posts)


@app.delete("/api/posts/<int:pid>")
def delete_post(pid):
    db.x("DELETE FROM posts WHERE id=?", (pid,))
    return jsonify({"ok": True})


# ---------------------------------------------------------------- tâches
@app.get("/api/jobs")
def list_jobs():
    rows = db.q("SELECT j.*, i.name FROM jobs j LEFT JOIN influencers i ON i.id=j.influencer_id "
                "ORDER BY CASE j.status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 WHEN 'error' THEN 2 ELSE 3 END, "
                "j.priority DESC, j.id LIMIT 150")
    return jsonify(rows)


@app.post("/api/jobs/<int:jid>/cancel")
def cancel_job(jid):
    jobs.cancel(jid)
    return jsonify({"ok": True})


@app.post("/api/jobs/retry")
def retry_jobs():
    jobs.retry_failed()
    return jsonify({"ok": True})


@app.post("/api/jobs/clear")
def clear_jobs():
    jobs.clear_finished()
    return jsonify({"ok": True})


# ---------------------------------------------------------------- démarrage
def main():
    config.load()
    db.init()
    hardware.auto_apply(jobs.log)       # première fois ou nouvelle machine : réglages adaptés à la carte
    threading.Thread(target=faces.available, daemon=True, name="faces").start()   # modèles du contrôle des doublons
    tp = config.get("tts_python")
    if not (tp and os.path.exists(tp)):
        qwen_setup.startup(jobs.log)    # retrouve qwen_env ailleurs sur la machine, sinon l'installe
    if jobs.first_run():
        print("→ 60 influenceurs créés. Voix et portraits en cours de génération en arrière-plan.")
    jobs.start()
    if (config.get("labial_auto") and config.get("comfy_dir")
            and (not os.path.exists(config.workflow_path(config.get("workflow_talk"))) or labial.missing_models())):
        print("→ Animation labiale (LTX-2.3) : installation après les portraits et les voix.")
        labial.start_install(jobs.log, wait_idle=True)
    port = config.get("port")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.5, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    print(f"Influenceurs IA Studio {VERSION} — http://127.0.0.1:{port}")
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
