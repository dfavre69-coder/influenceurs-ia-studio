"""Mode rapide : synchronisation labiale LatentSync (ByteDance), qui ne retouche que la bouche.

Installation automatique (environnement séparé dans data/engines) et client du service persistant
engines/latentsync_worker.py. Version du modèle : 1.6 (512 px, lèvres et dents nettes, 18 Go de VRAM)
si la carte le permet, sinon 1.5 (8 Go de VRAM).
"""
import glob
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import zipfile

import requests

from . import comfy, config, gpu, tts

ENG = os.path.join(config.DATA, "engines")
REPO = os.path.join(ENG, "LatentSync")
VENV = os.path.join(ENG, "latentsync_env")
WORKER = os.path.join(config.ROOT, "engines", "latentsync_worker.py")
PID_FILE = os.path.join(config.DATA, "latentsync_worker.pid")
HF = "https://huggingface.co/ByteDance/LatentSync-{v}/resolve/main/{f}"
INSIGHTFACE_WHL = ("https://github.com/Gourieff/Assets/raw/main/Insightface/"
                   "insightface-0.7.3-cp{v}-cp{v}-win_amd64.whl")
DEPS = ["diffusers==0.32.2", "transformers==4.48.0", "decord==0.6.0", "accelerate==0.26.1", "einops==0.7.0",
        "omegaconf==2.3.0", "opencv-python==4.9.0.80", "python_speech_features==0.6", "librosa==0.10.1",
        "ffmpeg-python==0.2.0", "imageio==2.31.1", "imageio-ffmpeg==0.5.1", "huggingface-hub==0.30.2",
        "numpy==1.26.4", "kornia==0.8.0", "onnxruntime-gpu==1.21.0", "DeepCache==0.1.1", "matplotlib",
        "soundfile", "tqdm", "packaging"]
# Versions imposées à TOUTES les installations de l'environnement : la roue insightface pour Windows est
# compilée pour numpy 1.x ; sans garde-fou, ses dépendances (albumentations → opencv récent) montent numpy
# en 2.x et « import insightface » échoue (erreur vue sur le Shadow).
CONSTRAINTS = ["numpy==1.26.4", "opencv-python==4.9.0.80", "opencv-python-headless==4.9.0.80",
               "albumentations==1.4.3"]
RECIPE = "4"          # change quand la méthode d'installation change : une installation ratée est retentée une fois
_NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

STATE = {"running": False, "step": "", "error": "", "done": False}
_lock = threading.RLock()
_proc = None
_tail = []


def py_exe():
    return os.path.join(VENV, "Scripts", "python.exe") if os.name == "nt" else os.path.join(VENV, "bin", "python")


def version():
    v = config.get("lipsync_version")
    if v in ("1.5", "1.6"):
        return v
    snap = gpu.snapshot()
    return "1.6" if snap and snap["total"] >= 18000 else "1.5"   # 1.6 : 18 Go de VRAM minimum (ByteDance)


def ckpt_paths(v):
    return [os.path.join(REPO, "checkpoints", f"latentsync_unet_{v}.pt"),
            os.path.join(REPO, "checkpoints", "whisper", "tiny.pt")]


def ready(v=None):
    v = v or version()
    return os.path.exists(py_exe()) and os.path.exists(os.path.join(REPO, "scripts", "inference.py")) \
        and all(os.path.exists(p) for p in ckpt_paths(v)) and config.get("lipsync_installed")


# ---------------------------------------------------------------- installation
def _run(args, step, cwd=None, timeout=7200):
    STATE["step"] = step
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, creationflags=_NOWIN)
    if p.returncode != 0:
        raise RuntimeError(f"{step} : échec.\n" + (p.stderr or p.stdout)[-1500:])
    return p.stdout


def _find_python():
    """Python 3.10 à 3.12 (LatentSync est prévu pour 3.10)."""
    if os.name == "nt":
        for v in ("3.10", "3.11", "3.12"):
            try:
                out = subprocess.run(["py", f"-{v}", "-c", "import sys;print(sys.executable)"], capture_output=True,
                                     text=True, timeout=30, creationflags=_NOWIN)
                if out.returncode == 0 and out.stdout.strip():
                    return out.stdout.strip(), v
            except Exception:
                pass
    v = f"{sys.version_info.major}.{sys.version_info.minor}"
    if v in ("3.10", "3.11", "3.12"):
        return sys.executable, v
    raise RuntimeError("Python 3.10, 3.11 ou 3.12 introuvable pour LatentSync. Installe Python 3.10 "
                       "(winget install Python.Python.3.10) puis relance l'installation.")


def _download(url, dest):
    if os.path.exists(dest) and os.path.getsize(dest) > 1000:
        return
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"
    done = os.path.getsize(part) if os.path.exists(part) else 0
    with requests.get(url, headers={"Range": f"bytes={done}-"} if done else {}, stream=True, timeout=60) as r:
        if r.status_code == 416:
            os.replace(part, dest)
            return
        r.raise_for_status()
        if done and r.status_code != 206:
            done = 0
        total = done + int(r.headers.get("content-length", 0))
        last = 0
        with open(part, "ab" if done else "wb") as f:
            for chunk in r.iter_content(8 << 20):
                f.write(chunk)
                done += len(chunk)
                if time.time() - last > 1 and total:
                    last = time.time()
                    STATE["step"] = f"Téléchargement {os.path.basename(dest)} : {done * 100 // total} %"
    os.replace(part, dest)


def download_checkpoints(v):
    _download(HF.format(v=v, f="latentsync_unet.pt"), ckpt_paths(v)[0])
    _download(HF.format(v=v, f="whisper/tiny.pt"), ckpt_paths(v)[1])


def install(log=lambda m: None):
    with _lock:
        if STATE["running"]:
            return
        STATE.update(running=True, error="", done=False, step="Démarrage…")
    try:
        os.makedirs(ENG, exist_ok=True)
        if not os.path.exists(os.path.join(REPO, "scripts", "inference.py")):
            STATE["step"] = "Récupération de LatentSync (ByteDance)…"
            if shutil.which("git"):
                _run(["git", "clone", "--depth", "1", "https://github.com/bytedance/LatentSync.git", REPO], "git clone")
            else:
                z = os.path.join(ENG, "latentsync.zip")
                _download("https://github.com/bytedance/LatentSync/archive/refs/heads/main.zip", z)
                with zipfile.ZipFile(z) as zf:
                    zf.extractall(ENG)
                os.replace(os.path.join(ENG, "LatentSync-main"), REPO)
                os.remove(z)
        if not os.path.exists(py_exe()):
            base, pv = _find_python()
            log(f"LatentSync : environnement Python {pv} ({base})")
            _run([base, "-m", "venv", VENV], "Création de l'environnement")
        py = py_exe()
        cons = os.path.join(ENG, "latentsync_constraints.txt")
        with open(cons, "w", encoding="utf-8") as f:
            f.write("\n".join(CONSTRAINTS) + "\n")
        pip = [py, "-m", "pip", "install", "-q", "-c", cons]
        _run([py, "-m", "pip", "install", "-q", "--upgrade", "pip"], "Mise à jour de pip")
        from . import hardware
        if hardware.blackwell():     # RTX 50 (sm_120) : torch 2.5 ne les reconnaît pas
            _run([py, "-m", "pip", "install", "-q", "torch==2.7.1", "torchvision==0.22.1",
                  "--index-url", "https://download.pytorch.org/whl/cu128"], "Installation de torch (CUDA 12.8, ~3 Go)")
        else:
            _run([py, "-m", "pip", "install", "-q", "torch==2.5.1", "torchvision==0.20.1",
                  "--index-url", "https://download.pytorch.org/whl/cu121"], "Installation de torch (CUDA 12.1, ~2,5 Go)")
        _run(pip + DEPS, "Installation des dépendances")
        pv = _run([py, "-c", "import sys;print(f'{sys.version_info.major}{sys.version_info.minor}')"], "Version").strip()
        if os.name == "nt":       # version Windows toute prête (sinon compilation C++ nécessaire)
            _run(pip + [INSIGHTFACE_WHL.format(v=pv)], "Installation d'insightface")
        else:
            _run(pip + ["insightface==0.7.3"], "Installation d'insightface")
        # remet numpy 1.26 / opencv 4.9 si une installation précédente les avait montés en version
        _run(pip + ["--force-reinstall", "--no-deps"] + CONSTRAINTS, "Réparation de numpy / opencv")
        _patch_insightface(py)
        v = version()
        STATE["step"] = f"Téléchargement du modèle LatentSync {v}…"
        download_checkpoints(v)
        for mod in ("numpy", "cv2", "torch", "insightface.app", "decord", "DeepCache",
                    "latentsync.pipelines.lipsync_pipeline"):
            _run([py, "-c", f"import {mod}"], f"Vérification ({mod})", cwd=REPO)
        config.update({"lipsync_installed": True, "lipsync_fail": ""})
        STATE.update(step=f"LatentSync {v} prêt.", done=True)
        log(f"LatentSync {v} installé : mode rapide disponible.")
    except Exception as e:
        msg = str(e)
        STATE.update(error=msg[:1500], step="Erreur")
        config.update({"lipsync_fail": RECIPE})
        head, _, rest = msg.partition("\n")
        tail = [ln for ln in rest.strip().splitlines() if ln.strip()][-3:]
        log("Installation de LatentSync : " + head + (" — " + " | ".join(t.strip() for t in tail) if tail else "")
            + " → mode complet (LTX) en attendant ; bouton « Installer » dans Réglages pour réessayer.")
    finally:
        STATE["running"] = False


def _patch_insightface(py):
    """LatentSync n'utilise que la détection de visage d'insightface. Son module « mask_renderer »
    (albumentations + extension compilée face3d) est la source habituelle des échecs d'import sous Windows :
    on le rend facultatif."""
    out = _run([py, "-c", "import importlib.util,os;s=importlib.util.find_spec('insightface');"
                          "print(os.path.dirname(s.origin))"], "Localisation d'insightface").strip()
    f = os.path.join(out, "app", "__init__.py")
    try:
        with open(f, "r", encoding="utf-8") as fh:
            txt = fh.read()
    except OSError:
        return
    line = "from .mask_renderer import *"
    if line in txt and "except Exception" not in txt:
        txt = txt.replace(line, "try:\n    " + line + "\nexcept Exception:\n    pass")
        with open(f, "w", encoding="utf-8") as fh:
            fh.write(txt)


def auto_allowed():
    """Installation automatique permise ? Pas si la même méthode a déjà échoué (évite de la relancer
    à chaque démarrage pendant un rendu : pip + torch occupent la RAM dont LTX a besoin)."""
    return config.get("lipsync_auto") and config.get("lipsync_fail") != RECIPE


def start_install(log):
    threading.Thread(target=install, args=(log,), daemon=True, name="latentsync-install").start()


# ---------------------------------------------------------------- service
def kill(log=lambda m: None):
    global _proc
    with _lock:
        killed = False
        if _proc is not None and _proc.poll() is None:
            try:
                _proc.stdin.close()
                _proc.wait(timeout=15)
            except Exception:
                tts._kill_pid(_proc.pid)
            killed = True
        _proc = None
        if os.path.exists(PID_FILE):
            try:
                pid = int(open(PID_FILE).read().strip() or 0)
                if pid and not killed:
                    killed = tts._kill_pid(pid)
                os.remove(PID_FILE)
            except Exception:
                pass
    if killed:
        log("LatentSync arrêté : VRAM libérée.")
    return killed


def is_loaded():
    return _proc is not None and _proc.poll() is None


def _ensure(log):
    global _proc
    if is_loaded():
        return _proc
    kill(log)
    tts.kill_leftover(log)                 # une seule IA à la fois sur la carte graphique
    comfy.release_for_tts(log)             # ComfyUI rend sa VRAM et sa RAM
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    _proc = subprocess.Popen([py_exe(), "-u", WORKER], cwd=REPO, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", env=env,
                             creationflags=_NOWIN, bufsize=1)
    with open(PID_FILE, "w") as f:
        f.write(str(_proc.pid))
    log("Service LatentSync démarré.")
    return _proc


def sync(video, audio, out, log=lambda m: None, steps=None):
    """Cale la bouche de `video` sur `audio`. Repli automatique sur LatentSync 1.5 si la VRAM manque."""
    v = version()
    for attempt in (1, 2):
        if not ready(v):
            STATE["step"] = f"Téléchargement du modèle LatentSync {v}…"
            download_checkpoints(v)
        with _lock:
            proc = _ensure(log)
            job = {"video": os.path.abspath(video), "audio": os.path.abspath(audio), "out": os.path.abspath(out),
                   "version": v, "steps": steps or config.get("lipsync_steps"), "guidance": 1.5,
                   "temp": os.path.join(os.path.dirname(os.path.abspath(out)), "ls_tmp")}
            try:
                proc.stdin.write(json.dumps(job) + "\n")
                proc.stdin.flush()
            except OSError:
                raise RuntimeError("Le service LatentSync s'est arrêté :\n" + "\n".join(_tail[-8:]))
            while True:
                line = proc.stdout.readline()
                if not line:
                    raise RuntimeError("Le service LatentSync s'est arrêté brutalement (mémoire saturée ?) :\n"
                                       + "\n".join(_tail[-8:]))
                line = line.rstrip()
                if line.startswith("@@PROGRESS "):
                    ev = json.loads(line[11:])
                    if ev.get("step") == "loaded":
                        log(f"LatentSync {ev['version']} chargé en {ev['seconds']} s")
                elif line.startswith("@@DONE"):
                    return json.loads(line[7:] or "{}") if len(line) > 7 else {}
                elif line.startswith("@@FAILED "):
                    ev = json.loads(line[9:])
                    if ev.get("oom") and v == "1.6" and attempt == 1:
                        log("LatentSync 1.6 : mémoire vidéo insuffisante -> repli sur LatentSync 1.5 (8 Go).")
                        config.update({"lipsync_version": "1.5"})
                        v = "1.5"
                        break
                    msg = ev.get("error", "erreur")
                    if "face not detected" in msg.lower() or "face" in msg.lower() and "detect" in msg.lower():
                        msg += " — visage non détecté sur certaines images : régénère le clip de base de l'influenceur."
                    raise RuntimeError("LatentSync : " + msg)
                elif line.startswith("@@READY"):
                    continue
                elif line:
                    _tail.append(line)
                    del _tail[:-30]
    raise RuntimeError("LatentSync : échec après repli.")
