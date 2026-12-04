"""Pilotage de ComfyUI par son API HTTP.

Les workflows sont des fichiers « API » (ComfyUI : Exporter > API) rangés dans workflows/.
Ils sont adaptés automatiquement avant chaque exécution :
  * balises explicites dans n'importe quel texte : {{IMAGE}} {{AUDIO}} {{PROMPT}} {{NEGATIVE}}
    {{SEED}} {{WIDTH}} {{HEIGHT}} {{FRAMES}} {{FPS}} {{PREFIX}}
  * sinon, détection par type de nœud : LoadImage, LoadAudio, textes reliés à « positive » /
    « negative », graines, dimensions des latents vides, nombre d'images, fps, préfixe de sortie.
"""
import copy
import json
import os
import random
import subprocess
import sys
import time
import uuid

import requests

from . import config

_proc = None


class Unavailable(RuntimeError):
    """ComfyUI injoignable : la tâche reste en file au lieu de passer en erreur."""
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp")
VIDEO_EXT = (".mp4", ".webm", ".mov", ".mkv", ".gif")


def url(path=""):
    return config.get("comfy_url").rstrip("/") + path


def is_up(timeout=2):
    try:
        return requests.get(url("/system_stats"), timeout=(min(timeout, 5), timeout)).ok
    except Exception:
        return False


_start_lock = __import__("threading").RLock()   # réentrant : relance sans SageAttention
LOG_PATH = os.path.join(config.DATA, "comfyui.log")


def _has_torch(py):
    try:
        r = subprocess.run([py, "-c", "import torch, aiohttp"], capture_output=True, timeout=120,
                           creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        return r.returncode == 0
    except Exception:
        return False


def _guess_python(comfy_dir):
    """Python capable de lancer ComfyUI : réglage, version portable, venv… sinon le premier qui a torch."""
    custom = config.get("comfy_python")
    if custom and os.path.exists(custom):
        return custom
    import glob
    parent = os.path.dirname(os.path.abspath(comfy_dir))
    pats = [
        os.path.join(parent, "python_embeded", "python.exe"),        # ComfyUI portable
        os.path.join(comfy_dir, "python_embeded", "python.exe"),
        os.path.join(comfy_dir, "venv", "Scripts", "python.exe"),
        os.path.join(comfy_dir, ".venv", "Scripts", "python.exe"),
        os.path.join(comfy_dir, "*", "Scripts", "python.exe"),
        os.path.join(parent, "*", "Scripts", "python.exe"),
        os.path.join(parent, "*", "python.exe"),
        os.path.join(comfy_dir, "venv", "bin", "python"),
    ]
    mine = os.path.abspath(sys.executable).lower()
    seen = []
    for pat in pats:
        for c in glob.glob(pat):
            c = os.path.abspath(c)
            if c.lower() != mine and c not in seen:
                seen.append(c)
    for c in seen:
        if _has_torch(c):
            config.update({"comfy_python": c})     # mémorisé : la détection ne se refait pas
            return c
    if _has_torch(sys.executable):
        return sys.executable
    raise RuntimeError("Aucun Python avec torch trouvé pour lancer ComfyUI (cherché : " +
                       (", ".join(seen) or "aucun candidat") + "). Indique « Python de ComfyUI » dans Réglages, "
                       "ou lance ComfyUI toi-même : l'appli l'utilisera.")


def _tail(path, n=12):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-n:])
    except OSError:
        return ""


def ensure_started(log=lambda m: None, wait=600):
    global _proc
    if is_up():
        return True
    with _start_lock:                 # l'installation labiale et la file GPU ne le lancent qu'une fois
        if is_up():
            return True
        d = config.get("comfy_dir")
        if not (config.get("comfy_autostart") and d and os.path.exists(os.path.join(d, "main.py"))):
            raise Unavailable("ComfyUI ne répond pas sur " + config.get("comfy_url") +
                              ". Lance-le, ou indique son dossier dans Réglages pour un démarrage automatique.")
        if _proc is None or _proc.poll() is not None:
            py = _guess_python(d)
            port = config.get("comfy_url").rsplit(":", 1)[-1].strip("/") or "8188"
            log(f"Démarrage de ComfyUI avec {py} (journal : data/comfyui.log)…")
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            logf = open(LOG_PATH, "w", encoding="utf-8", errors="replace")
            env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
            extra = (config.get("comfy_args") or "").split()
            if extra:
                log("Options de ComfyUI : " + " ".join(extra))
            _proc = subprocess.Popen([py, "-u", "main.py", "--port", port] + extra, cwd=d, stdout=logf,
                                     stderr=subprocess.STDOUT, creationflags=flags, env=env)
        t0 = time.time()
        while time.time() - t0 < wait:
            if is_up():
                log(f"ComfyUI prêt en {int(time.time() - t0)} s.")
                return True
            if _proc.poll() is not None:
                args = config.get("comfy_args") or ""
                if "--use-sage-attention" in args:
                    # option incompatible avec cette installation : on la retire et on relance sans
                    config.update({"comfy_args": " ".join(a for a in args.split() if a != "--use-sage-attention")})
                    log("ComfyUI ne démarre pas avec SageAttention : option retirée, relance normale. "
                        "Fin du journal :\n" + _tail(LOG_PATH, 6))
                    _proc = None
                    return ensure_started(log, wait)
                raise RuntimeError("ComfyUI s'est arrêté au démarrage (code " + str(_proc.returncode) +
                                   "). Fin du journal data/comfyui.log :\n" + _tail(LOG_PATH))
            time.sleep(2)
        raise Unavailable("ComfyUI ne répond toujours pas après " + str(wait) + " s. Fin du journal :\n" + _tail(LOG_PATH))


def stop():
    """Arrête le ComfyUI lancé par l'appli (après un plantage), pour qu'il soit relancé proprement."""
    global _proc
    if _proc is not None and _proc.poll() is None:
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(_proc.pid)], capture_output=True,
                               creationflags=subprocess.CREATE_NO_WINDOW)
            else:
                _proc.kill()
        except Exception:
            pass
    _proc = None


def owned():
    """Vrai si ComfyUI a été démarré par l'appli (on peut alors le relancer avec d'autres options)."""
    return process_alive() is True or (config.get("comfy_autostart") and bool(config.get("comfy_dir"))
                                       and os.path.exists(os.path.join(config.get("comfy_dir"), "main.py")))


def restart_with(args, log=lambda m: None):
    """Relance ComfyUI avec des options (ex. --lowvram) et les garde pour la suite."""
    config.update({"comfy_args": args})
    cancel_prompt()
    stop()
    time.sleep(3)
    ensure_started(log)


def status_line():
    """Dernière ligne utile du journal de ComfyUI (affichée pendant le démarrage)."""
    lines = [l.strip() for l in _tail(LOG_PATH, 6).splitlines() if l.strip()]
    return lines[-1][:160] if lines else ""


def free_memory():
    """Décharge les modèles de ComfyUI pour laisser la VRAM à Qwen3-TTS."""
    try:
        requests.post(url("/free"), json={"unload_models": True, "free_memory": True}, timeout=10)
    except Exception:
        pass


def upload(path):
    with open(path, "rb") as f:
        r = requests.post(url("/upload/image"),
                          files={"image": (os.path.basename(path), f)},
                          data={"type": "input", "overwrite": "true"}, timeout=(10, 600))
    r.raise_for_status()
    j = r.json()
    return (j.get("subfolder") + "/" if j.get("subfolder") else "") + j["name"]


# ---------------------------------------------------------------- adaptation
def _links_to(wf):
    """Pour chaque nœud, noms des entrées auxquelles il est relié (positive / negative…)."""
    roles = {}
    for nid, node in wf.items():
        for inp, val in node.get("inputs", {}).items():
            if isinstance(val, list) and len(val) == 2 and isinstance(val[0], str):
                roles.setdefault(val[0], set()).add(inp)
    return roles


def _trace_role(wf, roles, nid, depth=0):
    """Remonte les conditionnements intermédiaires (ex. LTXVConditioning) jusqu'à positive/negative."""
    r = roles.get(nid, set())
    if "positive" in r:
        return "positive"
    if "negative" in r:
        return "negative"
    if depth > 4:
        return None
    for other, node in wf.items():
        for inp, val in node.get("inputs", {}).items():
            if isinstance(val, list) and val and val[0] == nid:
                if inp in ("positive", "negative"):
                    return inp
                got = _trace_role(wf, roles, other, depth + 1)
                if got:
                    return got
    return None


def frames_for(seconds, fps, rule):
    n = max(1, int(round(seconds * fps)))
    if rule == "ltx":
        return ((n - 1) // 8 + 1) * 8 + 1
    if rule == "wan":
        return ((n - 1) // 4 + 1) * 4 + 1
    return n


def seconds_for(secs):
    """Durée arrondie au tiers de seconde supérieur : à 24 i/s, secondes×24 tombe sur un multiple de 8
    (LTX attend 8k+1 images). Petite marge pour éviter les arrondis flottants vers le bas."""
    import math
    return round(math.ceil(secs * 3 - 1e-6) / 3 + 0.001, 4)


def patch(wf, values):
    """values : image, audio, prompt, negative, seed, width, height, frames, fps, prefix."""
    wf = copy.deepcopy(wf)
    tokens = {
        "{{IMAGE}}": values.get("image"), "{{AUDIO}}": values.get("audio"),
        "{{PROMPT}}": values.get("prompt"), "{{NEGATIVE}}": values.get("negative", ""),
        "{{SEED}}": values.get("seed"), "{{WIDTH}}": values.get("width"), "{{HEIGHT}}": values.get("height"),
        "{{FRAMES}}": values.get("frames"), "{{FPS}}": values.get("fps"), "{{PREFIX}}": values.get("prefix"),
        "{{SECONDS}}": values.get("seconds"),
    }
    explicit = set()
    for nid, node in wf.items():
        for k, v in list(node.get("inputs", {}).items()):
            if isinstance(v, str) and "{{" in v:
                for t, val in tokens.items():
                    if val is None or t not in v:
                        continue
                    explicit.add(t)
                    if v.strip() == t and isinstance(val, (int, float)):
                        v = val
                        break
                    v = v.replace(t, str(val))
                node["inputs"][k] = v

    roles = _links_to(wf)
    text_nodes = []
    for nid, node in wf.items():
        ct = node.get("class_type", "")
        inp = node.get("inputs", {})
        if ct == "LoadImage" and values.get("image") and "{{IMAGE}}" not in explicit:
            inp["image"] = values["image"]
        if ct in ("LoadAudio", "VHS_LoadAudioUpload", "LoadAudioUpload") and values.get("audio") and "{{AUDIO}}" not in explicit:
            inp["audio"] = values["audio"]
        for k in ("seed", "noise_seed"):
            if k in inp and isinstance(inp[k], int) and "{{SEED}}" not in explicit:
                inp[k] = values.get("seed", random.randint(1, 2**31 - 1))
        if ct.startswith("Empty") and "Latent" in ct:
            if values.get("width") and isinstance(inp.get("width"), int) and "{{WIDTH}}" not in explicit:
                inp["width"] = values["width"]
            if values.get("height") and isinstance(inp.get("height"), int) and "{{HEIGHT}}" not in explicit:
                inp["height"] = values["height"]
        if values.get("frames") and "{{FRAMES}}" not in explicit:
            for k in ("length", "num_frames", "frame_count", "video_length"):
                if isinstance(inp.get(k), int) and inp[k] > 1:
                    inp[k] = values["frames"]
        if values.get("fps") and "{{FPS}}" not in explicit:
            for k in ("frame_rate", "fps"):
                if isinstance(inp.get(k), (int, float)) and not isinstance(inp.get(k), bool):
                    inp[k] = values["fps"]
        if "filename_prefix" in inp and values.get("prefix"):
            inp["filename_prefix"] = values["prefix"]
        if isinstance(inp.get("text"), str) and ("CLIPTextEncode" in ct or "TextEncode" in ct):
            text_nodes.append(nid)

    if values.get("prompt") and "{{PROMPT}}" not in explicit and text_nodes:
        pos = [n for n in text_nodes if _trace_role(wf, roles, n) == "positive"]
        neg = [n for n in text_nodes if _trace_role(wf, roles, n) == "negative"]
        if not pos:
            pos = [n for n in text_nodes if n not in neg][:1]
        for n in pos:
            wf[n]["inputs"]["text"] = values["prompt"]
        if values.get("negative") and "{{NEGATIVE}}" not in explicit:
            for n in neg:
                wf[n]["inputs"]["text"] = values["negative"]
    return wf


def load_workflow(name):
    p = config.workflow_path(name)
    if not os.path.exists(p):
        raise FileNotFoundError(f"Workflow absent : workflows/{name}")
    with open(p, "r", encoding="utf-8") as f:
        wf = json.load(f)
    if "nodes" in wf and "links" in wf:
        raise ValueError(f"workflows/{name} est au format « interface ». Dans ComfyUI, utilise "
                         "Workflow > Exporter (API), ou le bouton « Importer depuis ComfyUI » des Réglages.")
    return wf


def describe(name):
    """Résumé d'un workflow pour l'écran Réglages."""
    try:
        wf = load_workflow(name)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    types = sorted({n.get("class_type", "?") for n in wf.values()})
    has = lambda *ts: any(n.get("class_type") in ts for n in wf.values())
    return {"ok": True, "nodes": len(wf), "types": types,
            "load_image": has("LoadImage"), "load_audio": has("LoadAudio", "VHS_LoadAudioUpload", "LoadAudioUpload")}


# ---------------------------------------------------------------- exécution
class Saturated(RuntimeError):
    """La surveillance a détecté une mémoire vidéo saturée avec un calcul bloqué ou très ralenti."""


class Busy(RuntimeError):
    """ComfyUI ne répond plus depuis trop longtemps alors que son processus tourne encore."""


def process_alive():
    """Vrai si le ComfyUI lancé par l'appli tourne toujours ; None si ComfyUI a été lancé à la main."""
    if _proc is None:
        return None
    return _proc.poll() is None


def run(wf, log=lambda m: None, timeout=4 * 3600, unresponsive_limit=900, watchdog=None):
    """Exécute un workflow. Pendant le chargement d'un gros modèle (LTX-2.3 : ~24 Go), ComfyUI peut rester
    plusieurs minutes sans répondre : ce n'est PAS un plantage, on attend (jusqu'à 15 min de silence)."""
    client_id = uuid.uuid4().hex
    r = requests.post(url("/prompt"), json={"prompt": wf, "client_id": client_id}, timeout=(10, 300))
    if not r.ok:
        try:
            detail = r.json()
        except Exception:
            detail = r.text
        raise RuntimeError("ComfyUI a refusé le workflow : " + json.dumps(detail, ensure_ascii=False)[:1500])
    pid = r.json()["prompt_id"]
    t0 = time.time()
    last_log = 0
    silent_since = None
    try:
        while time.time() - t0 < timeout:
            time.sleep(0.4 if time.time() - t0 < 30 else 2)     # réponse rapide pour les portraits (quelques s)
            try:
                h = requests.get(url(f"/history/{pid}"), timeout=(5, 60)).json()
                silent_since = None
            except (requests.ConnectionError, requests.Timeout, ValueError):
                if process_alive() is False:
                    raise RuntimeError("ComfyUI s'est arrêté pendant le calcul. Fin du journal :\n" + _tail(LOG_PATH))
                silent_since = silent_since or time.time()
                if time.time() - silent_since > unresponsive_limit:
                    raise Busy(f"ComfyUI ne répond plus depuis {unresponsive_limit // 60} min.")
                if time.time() - last_log > 15:
                    last_log = time.time()
                    log(f"ComfyUI occupé (chargement du modèle ?), on patiente… {int(time.time() - t0)} s")
                continue
            if pid in h:
                entry = h[pid]
                st = entry.get("status", {})
                if st.get("status_str") == "error":
                    msgs = [m for m in st.get("messages", []) if m[0] == "execution_error"]
                    err = msgs[0][1].get("exception_message", "erreur") if msgs else "erreur d'exécution"
                    pid = None                                  # déjà terminée : rien à annuler
                    raise RuntimeError("Erreur ComfyUI : " + str(err)[:800])
                return _collect(entry.get("outputs", {}))
            if watchdog is not None:
                why = watchdog()
                if why:
                    raise Saturated(why)
            elif time.time() - last_log > 15:
                last_log = time.time()
                log(f"ComfyUI travaille… {int(time.time() - t0)} s")
        raise TimeoutError("ComfyUI : délai dépassé")
    except BaseException:
        if pid:
            cancel_prompt(pid)        # jamais de calcul fantôme qui continuerait en arrière-plan
        raise


def cancel_prompt(pid=None):
    """Retire la demande de la file de ComfyUI et interrompt le calcul en cours."""
    try:
        if pid:
            requests.post(url("/queue"), json={"delete": [pid]}, timeout=(5, 30))
        else:
            requests.post(url("/queue"), json={"clear": True}, timeout=(5, 30))
        requests.post(url("/interrupt"), json={}, timeout=(5, 30))
    except Exception:
        pass


def queue_info():
    """(calculs en cours, calculs en attente) dans la file de ComfyUI, ou None."""
    try:
        q = requests.get(url("/queue"), timeout=(3, 10)).json()
        return len(q.get("queue_running") or []), len(q.get("queue_pending") or [])
    except Exception:
        return None


def queue_empty():
    try:
        q = requests.get(url("/queue"), timeout=(5, 30)).json()
        return not q.get("queue_running") and not q.get("queue_pending")
    except Exception:
        return process_alive() is not True


def release_for_tts(log=lambda m: None):
    """Avant Qwen3-TTS : ComfyUI garde le modèle LTX (~24 Go) en MÉMOIRE VIVE même après déchargement de la VRAM.
    Si l'appli a lancé ComfyUI, on l'arrête complètement (seule façon sûre de rendre la RAM) ;
    sinon on vide sa file, on décharge tout et on attend qu'il soit au repos."""
    if process_alive():
        cancel_prompt()
        stop()
        log("ComfyUI arrêté pour laisser la mémoire à Qwen3-TTS (relancé automatiquement ensuite).")
        time.sleep(3)
        return
    if is_up(5):
        cancel_prompt()
        free_memory()
        t0 = time.time()
        while not queue_empty() and time.time() - t0 < 120:
            time.sleep(2)
        time.sleep(3)


def _collect(outputs):
    files = []
    for node_out in outputs.values():
        for key, items in node_out.items():
            if not isinstance(items, list):
                continue
            for it in items:
                if isinstance(it, dict) and "filename" in it:
                    files.append(it)
    return files


def download(item, dest):
    params = {"filename": item["filename"], "subfolder": item.get("subfolder", ""), "type": item.get("type", "output")}
    r = requests.get(url("/view"), params=params, timeout=600, stream=True)
    r.raise_for_status()
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as f:
        for chunk in r.iter_content(1 << 20):
            f.write(chunk)
    return dest


def pick(files, exts):
    for it in files:
        if it.get("type") == "output" and it["filename"].lower().endswith(exts):
            return it
    for it in files:
        if it["filename"].lower().endswith(exts):
            return it
    return None


def import_last(kind):
    """Récupère, depuis l'historique ComfyUI, le dernier workflow exécuté (déjà au format API)."""
    h = requests.get(url("/history"), params={"max_items": 30}, timeout=30).json()
    if not h:
        raise RuntimeError("Historique ComfyUI vide : exécute d'abord le workflow une fois dans ComfyUI.")
    entries = list(h.values())
    entries.sort(key=lambda e: e.get("prompt", [0])[0], reverse=True)
    for e in entries:
        wf = e["prompt"][2]
        types = {n.get("class_type") for n in wf.values()}
        if kind == "talk" and ("LoadAudio" in types or "VHS_LoadAudioUpload" in types or "LoadAudioUpload" in types):
            return wf
        if kind == "portrait" and "LoadAudio" not in types and "SaveImage" in types:
            return wf
    raise RuntimeError("Aucun workflow correspondant dans l'historique récent de ComfyUI.")
