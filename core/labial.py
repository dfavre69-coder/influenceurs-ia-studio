"""Installation automatique de l'animation labiale (workflow officiel ComfyUI « LTX-2.3 : Image Audio to Video »).

Étapes, sans passer par l'interface de ComfyUI :
  1. récupère le modèle de workflow officiel (depuis ton ComfyUI, sinon depuis GitHub) ;
  2. le règle pour l'appli : vertical 720×1280, texte et durée pilotés par l'appli, sans réécriture Gemma ;
  3. le convertit au format API avec l'interface de ComfyUI elle-même, ouverte dans un navigateur
     invisible (Edge, présent sur Windows) — exactement la conversion que fait ComfyUI ;
  4. télécharge les modèles listés dans le workflow (≈ 40 Go), avec reprise si coupure.
"""
import json
import os
import threading
import time

import requests

from . import comfy, config

TEMPLATE = "video_ltx2_3_ia2v"
GITHUB_RAW = "https://raw.githubusercontent.com/Comfy-Org/workflow_templates/main/templates/{}.json"
SECONDS_SENTINEL = 9.87          # valeur repère, remplacée par {{SECONDS}} après conversion
WIDTH_SENTINEL, HEIGHT_SENTINEL = 1111, 2222   # remplacées par {{WIDTH}} / {{HEIGHT}} (vertical ou 16:9)

STATE = {"running": False, "step": "", "error": "", "done": False, "files": []}
_lock = threading.Lock()


def _set(**kw):
    STATE.update(kw)


# ---------------------------------------------------------------- 1. modèle de workflow
def fetch_template():
    try:
        r = requests.get(comfy.url(f"/templates/{TEMPLATE}.json"), timeout=20)
        if r.ok and r.headers.get("content-type", "").startswith("application/json"):
            return r.json(), "ComfyUI local"
    except Exception:
        pass
    r = requests.get(GITHUB_RAW.format(TEMPLATE), timeout=60)
    r.raise_for_status()
    return r.json(), "GitHub (Comfy-Org/workflow_templates)"


def required_models(ui):
    seen = {}
    nodes = list(ui.get("nodes", []))
    for sg in ui.get("definitions", {}).get("subgraphs", []):
        nodes += sg.get("nodes", [])
    for n in nodes:
        for m in (n.get("properties") or {}).get("models", []) or []:
            if m.get("name") and m.get("url") and m.get("directory"):
                seen[m["name"]] = m
    return list(seen.values())


def model_path(m):
    return os.path.join(config.get("comfy_dir"), "models", m["directory"], m["name"])


def missing_models():
    p = config.workflow_path("parler_ltx23_models.json")
    if not os.path.exists(p) or not config.get("comfy_dir"):
        return []
    with open(p, "r", encoding="utf-8") as f:
        models = json.load(f)
    return [m for m in models if not os.path.exists(model_path(m))]


# ---------------------------------------------------------------- 2. réglages
def _link_table(sg):
    t = {}
    for l in sg.get("links", []):
        if isinstance(l, dict):
            t[l["id"]] = (l["origin_id"], l["origin_slot"], l["target_id"], l["target_slot"])
        else:
            t[l[0]] = (l[1], l[2], l[3], l[4])
    return t


def configure(ui):
    """Repère, par leur branchement, les réglages exposés du sous-graphe et les fixe pour l'appli."""
    outer = next((n for n in ui["nodes"] if any(sg["id"] == n.get("type")
                                                for sg in ui.get("definitions", {}).get("subgraphs", []))), None)
    if not outer:
        raise RuntimeError("Structure du modèle inattendue (sous-graphe introuvable).")
    sg = next(s for s in ui["definitions"]["subgraphs"] if s["id"] == outer["type"])
    nodes = {n["id"]: n for n in sg["nodes"]}
    links = _link_table(sg)

    def outgoing(nid):
        res = []
        for o, _, t, ts in links.values():
            if o == nid and t in nodes:
                tn = nodes[t]
                name = tn["inputs"][ts]["name"] if ts < len(tn.get("inputs", [])) else ""
                res.append((tn["type"], name, t))
        return res

    def role(target_id):
        n = nodes.get(target_id)
        if not n:
            return None
        if n["type"] == "PrimitiveStringMultiline":
            return "prompt"
        outs = outgoing(target_id)
        for typ, name, t in outs:
            if typ == "ComfySwitchNode" and name == "switch":
                return "enhancer"
            if typ == "TrimAudioDuration" and name == "duration":
                return "seconds"
            if typ.startswith("ResizeImage") and name.endswith("width"):
                return "width"
            if typ.startswith("ResizeImage") and name.endswith("height"):
                return "height"
            if typ == "ComfyMathExpression":
                for typ2, name2, _ in outgoing(t):
                    if (typ2, name2) in (("CreateVideo", "fps"), ("LTXVConditioning", "frame_rate")):
                        return "fps"
        return None

    widget_inputs = [i for i in sg["inputs"] if i.get("type") not in ("IMAGE,MASK", "IMAGE", "AUDIO", "MASK")]
    values = list(outer.get("widgets_values") or [])
    found = {}
    for idx, inp in enumerate(widget_inputs):
        if idx >= len(values):
            break
        for lid in inp.get("linkIds", []):
            if lid in links:
                r = role(links[lid][2])
                if r:
                    found[r] = idx
                    break
    needed = {"prompt", "seconds", "width", "height"}
    if not needed <= set(found):
        raise RuntimeError(f"Réglages du modèle non reconnus (trouvés : {sorted(found)}). "
                           "Le modèle officiel a peut-être changé : utilise l'import manuel dans Réglages.")
    values[found["prompt"]] = "{{PROMPT}}"
    values[found["seconds"]] = SECONDS_SENTINEL
    values[found["width"]] = WIDTH_SENTINEL
    values[found["height"]] = HEIGHT_SENTINEL
    if "enhancer" in found:
        values[found["enhancer"]] = False     # pas de réécriture du texte par Gemma : plus rapide, plus fidèle
    fps = values[found["fps"]] if "fps" in found else 24
    outer["widgets_values"] = values
    return ui, int(fps)


# ---------------------------------------------------------------- 3. conversion au format API
JS_READY = """() => { const a = window.app || (window.comfyAPI && window.comfyAPI.app && window.comfyAPI.app.app);
  return !!(a && (a.rootGraph || a.graph) && a.graphToPrompt); }"""
JS_CONVERT = """async (wf) => {
  const a = window.app || window.comfyAPI.app.app;
  await a.loadGraphData(wf, true, false, null);
  await new Promise(r => setTimeout(r, 1500));
  const p = await a.graphToPrompt();
  return p.output;
}"""


def convert_with_browser(ui, log=lambda m: None):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise RuntimeError("Playwright manquant : relance install.bat.")
    with sync_playwright() as p:
        browser, last = None, None
        for channel in ("msedge", "chrome", None):
            try:
                browser = p.chromium.launch(channel=channel, headless=True) if channel else p.chromium.launch(headless=True)
                log(f"Navigateur invisible : {channel or 'chromium'}")
                break
            except Exception as e:
                last = e
        if browser is None:
            import subprocess
            import sys
            log("Edge/Chrome indisponibles : installation de Chromium pour Playwright…")
            subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=False)
            try:
                browser = p.chromium.launch(headless=True)
            except Exception:
                raise RuntimeError("Aucun navigateur utilisable (Edge/Chrome/Chromium) : " + str(last)[:300])
        try:
            page = browser.new_page()
            page.goto(config.get("comfy_url"), wait_until="domcontentloaded", timeout=120000)
            page.wait_for_function(JS_READY, timeout=180000)
            return page.evaluate(JS_CONVERT, ui)
        finally:
            browser.close()


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def finalize(api):
    """Remplace les valeurs repères par les jetons de l'appli. Selon la version de ComfyUI, l'interface peut
    arrondir les valeurs (9,87 → 9,9 ; 1111 → 1112) ou les déplacer dans un nœud « primitive » : on les
    retrouve d'abord exactement, puis à peu près, puis par la structure (TrimAudioDuration, ResizeImage…)."""
    def scan(tol_s, tol_px):
        for node in api.values():
            for k, v in node.get("inputs", {}).items():
                if not _num(v):
                    continue
                if abs(v - SECONDS_SENTINEL) <= tol_s:
                    node["inputs"][k] = "{{SECONDS}}"
                elif abs(v - WIDTH_SENTINEL) <= tol_px:
                    node["inputs"][k] = "{{WIDTH}}"
                elif abs(v - HEIGHT_SENTINEL) <= tol_px:
                    node["inputs"][k] = "{{HEIGHT}}"

    def has(tok):
        return any(tok in json.dumps(n) for n in api.values())

    def literal_or_source(node, key, tok):
        """Met le jeton sur l'entrée, ou sur la valeur du nœud qui l'alimente (primitive)."""
        v = node["inputs"].get(key)
        if _num(v):
            node["inputs"][key] = tok
            return True
        if isinstance(v, list) and len(v) == 2 and str(v[0]) in api:
            src = api[str(v[0])]
            for k2, v2 in src.get("inputs", {}).items():
                if _num(v2):
                    src["inputs"][k2] = tok
                    return True
        return False

    scan(1e-6, 0)
    if not has("{{SECONDS}}") or not has("{{WIDTH}}") or not has("{{HEIGHT}}"):
        scan(0.06, 40)                                     # valeurs arrondies par l'interface
    if not has("{{SECONDS}}"):
        for n in api.values():
            if n.get("class_type") == "TrimAudioDuration" and literal_or_source(n, "duration", "{{SECONDS}}"):
                break
    for side in ("width", "height"):
        tok = "{{" + side.upper() + "}}"
        if has(tok):
            continue
        for n in api.values():
            if str(n.get("class_type", "")).startswith("ResizeImage"):
                keys = [k for k in n.get("inputs", {}) if k.endswith(side)]
                if keys and literal_or_source(n, keys[0], tok):
                    break
    types = {n.get("class_type") for n in api.values()}
    if "LoadAudio" not in types or "LoadImage" not in types:
        raise RuntimeError("Conversion incomplète (LoadImage/LoadAudio absents).")
    if not has("{{SECONDS}}"):
        try:
            with open(config.workflow_path("parler_echec_conversion.json"), "w", encoding="utf-8") as f:
                json.dump(api, f, ensure_ascii=False, indent=1)
        except OSError:
            pass
        raise RuntimeError("Conversion incomplète (durée non trouvée). Le résultat est gardé dans "
                           "workflows/parler_echec_conversion.json : envoie-le pour analyse.")
    return api


# ---------------------------------------------------------------- 4. téléchargements
def download(m, on_progress):
    dest = model_path(m)
    if os.path.exists(dest):
        return
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"
    done = os.path.getsize(part) if os.path.exists(part) else 0
    headers = {"Range": f"bytes={done}-"} if done else {}
    with requests.get(m["url"], headers=headers, stream=True, timeout=60) as r:
        if r.status_code == 416:      # déjà complet
            os.replace(part, dest)
            return
        r.raise_for_status()
        if done and r.status_code != 206:
            done = 0                  # le serveur ne reprend pas : on recommence
        total = done + int(r.headers.get("content-length", 0))
        with open(part, "ab" if done else "wb") as f:
            last = 0
            for chunk in r.iter_content(8 << 20):
                f.write(chunk)
                done += len(chunk)
                if time.time() - last > 1:
                    last = time.time()
                    on_progress(done, total)
    os.replace(part, dest)


# ---------------------------------------------------------------- orchestration
def install(log=lambda m: None, with_models=True):
    with _lock:
        if STATE["running"]:
            return
        _set(running=True, done=False, error="", step="Démarrage…", files=[])
    try:
        if not config.get("comfy_dir"):
            raise RuntimeError("Indique d'abord le dossier de ComfyUI dans Réglages.")
        _set(step="Démarrage de ComfyUI…")
        stop = threading.Event()

        def watch():
            t0 = time.time()
            while not stop.wait(3):
                last = comfy.status_line()
                _set(step=f"Démarrage de ComfyUI… {int(time.time() - t0)} s" + (f" — {last}" if last else ""))
        threading.Thread(target=watch, daemon=True).start()
        try:
            comfy.ensure_started(log)
        finally:
            stop.set()
        _set(step="Récupération du modèle officiel LTX-2.3 Image Audio to Video…")
        ui, source = fetch_template()
        log(f"Modèle de workflow récupéré depuis {source}.")
        models = required_models(ui)
        with open(config.workflow_path("parler_ltx23_models.json"), "w", encoding="utf-8") as f:
            json.dump(models, f, ensure_ascii=False, indent=1)
        ui, fps = configure(ui)
        _set(step="Conversion au format API par l'interface de ComfyUI…")
        api = finalize(convert_with_browser(ui, log))
        with open(config.workflow_path(config.get("workflow_talk")), "w", encoding="utf-8") as f:
            json.dump(api, f, ensure_ascii=False, indent=1)
        config.update({"talk_fps": fps, "talk_frame_rule": "none", "talk_max_seconds": 20})
        log(f"Workflow de parole installé ({len(api)} nœuds).")
        if with_models:
            files = [{"name": m["name"], "status": "présent" if os.path.exists(model_path(m)) else "en attente"}
                     for m in models]
            _set(files=files)
            for i, m in enumerate(models):
                if os.path.exists(model_path(m)):
                    continue

                def prog(done, total, i=i):
                    pct = f"{done * 100 // total} %" if total else f"{done >> 20} Mo"
                    files[i]["status"] = f"{pct} ({done / 1e9:.1f}/{total / 1e9:.1f} Go)"
                    _set(step=f"Téléchargement {m['name']} : {pct}", files=files)
                files[i]["status"] = "téléchargement…"
                download(m, prog)
                files[i]["status"] = "présent"
                log(f"Modèle téléchargé : {m['name']}")
        _set(step="Animation labiale prête.", done=True)
    except Exception as e:
        _set(error=str(e), step="Erreur")
        log("Installation labiale : " + str(e))
    finally:
        _set(running=False)


def _pending_setup_jobs():
    from . import db
    r = db.q1("SELECT COUNT(*) n FROM jobs WHERE kind IN ('portrait','voices') AND status IN ('queued','running')")
    return r["n"] if r else 0


_force = threading.Event()
_waiting = threading.Event()


def upgrade_size_tokens(log=lambda m: None):
    """parler.json installé par la 1.1/1.2 : taille figée en 720×1280 -> balises {{WIDTH}}/{{HEIGHT}}
    (nécessaire pour les vidéos longues 16:9)."""
    p = config.workflow_path(config.get("workflow_talk"))
    if not (os.path.exists(p) and os.path.exists(config.workflow_path("parler_ltx23_models.json"))):
        return False
    with open(p, "r", encoding="utf-8") as f:
        api = json.load(f)
    if "{{WIDTH}}" in json.dumps(api):
        return False
    changed = 0
    for node in api.values():
        if node.get("class_type", "").startswith("PrimitiveInt"):
            v = node.get("inputs", {}).get("value")
            if v == 720:
                node["inputs"]["value"] = "{{WIDTH}}"
                changed += 1
            elif v == 1280:
                node["inputs"]["value"] = "{{HEIGHT}}"
                changed += 1
    if changed == 2:
        with open(p, "w", encoding="utf-8") as f:
            json.dump(api, f, ensure_ascii=False, indent=1)
        log("Workflow de parole mis à jour : format vertical ou 16:9 au choix.")
        return True
    log("Workflow de parole : taille non convertible automatiquement ; relance « Installer maintenant » "
        "dans Réglages pour activer les vidéos 16:9.")
    return False


def start_install(log, wait_idle=False):
    """wait_idle : attendre la fin des portraits et des voix avant de commencer
    (le démarrage de ComfyUI et 40 Go de téléchargement ralentiraient Qwen3-TTS)."""
    if not wait_idle and _waiting.is_set():
        _force.set()          # une installation attend déjà : on la libère tout de suite
        return

    def run():
        if wait_idle:
            with _lock:
                if STATE["running"]:
                    return
                _set(running=True, error="", done=False)
            _waiting.set()
            _force.clear()
            try:
                while True:
                    n = _pending_setup_jobs()
                    if n == 0 or _force.is_set():
                        break
                    _set(step=f"En attente : démarrera après les portraits et les voix ({n} tâches restantes). "
                              "Bouton « Installer maintenant » dans Réglages pour forcer.")
                    _force.wait(20)
            finally:
                _waiting.clear()
                _set(running=False)
        install(log)
    threading.Thread(target=run, daemon=True, name="labial-install").start()
