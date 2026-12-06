"""Qwen3-TTS : retrouve un environnement existant (qwen_env de qwen-tts-studio, Film Studio…) ou, à défaut,
en installe un tout seul dans data/engines/qwen_env. Les modèles se téléchargent ensuite au premier usage."""
import glob
import os
import subprocess
import threading

from . import config

ENV = os.path.join(config.DATA, "engines", "qwen_env")
_NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
STATE = {"running": False, "step": "", "error": "", "done": False}
_lock = threading.Lock()


class Pending(Exception):
    """Ressource en cours de préparation : la tâche reste en file et réessaie plus tard."""


def own_python():
    return os.path.join(ENV, "Scripts", "python.exe") if os.name == "nt" else os.path.join(ENV, "bin", "python")


def works(py, timeout=120):
    """Ce Python sait-il importer qwen_tts ?"""
    if not py or not os.path.exists(py):
        return False
    try:
        r = subprocess.run([py, "-c", "import qwen_tts, soundfile, torch; print('ok')"], capture_output=True,
                           text=True, timeout=timeout, creationflags=_NOWIN)
        return "ok" in r.stdout
    except Exception:
        return False


def candidates():
    home = os.path.expanduser("~")
    drives = [d + ":\\" for d in "CDEFG" if os.path.exists(d + ":\\")] if os.name == "nt" else ["/"]
    exe = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    pats = [own_python()]
    for root in drives + [home, os.path.join(home, "Documents"), os.path.join(home, "Desktop")]:
        for mid in (("ai", "qwen3-tts", "*env*"), ("ai", "*", "qwen_env"), ("*", "qwen_env"), ("*", "*", "qwen_env"),
                    ("github", "*", "qwen_env"), ("*", "*", "*", "qwen_env"), ("*", "*tts*", "*env*"),
                    ("*", "*", "*tts*", ".venv"), ("*", "*tts*", ".venv")):
            pats.append(os.path.join(root, *mid, *exe))
    seen, out = set(), []
    for p in pats:
        for h in sorted(glob.glob(p)):
            h = os.path.abspath(h)
            if h.lower() not in seen:
                seen.add(h.lower())
                out.append(h)
    return out[:25]


def find(log=lambda m: None):
    cur = config.get("tts_python")
    if works(cur):
        return cur
    for p in candidates():
        if works(p):
            config.update({"tts_python": p})
            log(f"Qwen3-TTS trouvé : {p}")
            return p
    return None


def _run(args, step, timeout=7200):
    STATE["step"] = step
    p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                       creationflags=_NOWIN)
    if p.returncode != 0:
        raise RuntimeError(f"{step} : échec.\n" + (p.stderr or p.stdout)[-1500:])
    return p.stdout


def install(log=lambda m: None):
    with _lock:
        if STATE["running"]:
            return
        STATE.update(running=True, error="", done=False, step="Démarrage…")
    try:
        from . import hardware, lipsync
        if not os.path.exists(own_python()):
            base, pv = lipsync._find_python()
            log(f"Qwen3-TTS : création de l'environnement (Python {pv})…")
            _run([base, "-m", "venv", ENV], "Création de l'environnement Qwen3-TTS")
        py = own_python()
        _run([py, "-m", "pip", "install", "-q", "--upgrade", "pip"], "Mise à jour de pip")
        if hardware.blackwell():
            tv, idx = "2.7.1", "https://download.pytorch.org/whl/cu128"
        else:
            tv, idx = "2.5.1", "https://download.pytorch.org/whl/cu121"
        _run([py, "-m", "pip", "install", "-q", f"torch=={tv}", f"torchaudio=={tv}", "--index-url", idx],
             f"Installation de torch {tv} (~2,5 Go)")
        cons = os.path.join(os.path.dirname(ENV), "qwen_constraints.txt")
        with open(cons, "w", encoding="utf-8") as f:
            f.write(f"torch=={tv}\ntorchaudio=={tv}\n")
        _run([py, "-m", "pip", "install", "-q", "-c", cons, "qwen-tts", "soundfile"], "Installation de qwen-tts")
        if not works(py, timeout=300):
            raise RuntimeError("Vérification : qwen_tts ne s'importe pas dans le nouvel environnement.")
        config.update({"tts_python": py})
        STATE.update(step="Qwen3-TTS prêt.", done=True)
        log("Qwen3-TTS installé (les modèles se téléchargent à la première voix, ~4 Go chacun).")
    except Exception as e:
        STATE.update(error=str(e)[:1500], step="Erreur")
        tail = [ln.strip() for ln in str(e).splitlines() if ln.strip()][-2:]
        log("Installation de Qwen3-TTS : " + " | ".join(tail))
    finally:
        STATE["running"] = False


def start_install(log):
    threading.Thread(target=install, args=(log,), daemon=True, name="qwen-install").start()


def ensure(log=lambda m: None):
    """Renvoie le python.exe de Qwen3-TTS, ou lève Pending pendant qu'on le trouve / l'installe."""
    p = config.get("tts_python")
    if p and os.path.exists(p):
        return p
    if STATE["running"]:
        raise Pending("Installation de Qwen3-TTS : " + (STATE["step"] or "…"))
    p = find(log)
    if p:
        return p
    if STATE["error"]:
        raise RuntimeError("Installation automatique de Qwen3-TTS impossible : " + STATE["error"][-400:] +
                           "\nIndique le python.exe d'un environnement qwen_env dans Réglages › Voix.")
    log("Qwen3-TTS introuvable sur cette machine : installation automatique (une seule fois, ~15 min).")
    start_install(log)
    raise Pending("Installation de Qwen3-TTS (une seule fois)…")


def startup(log):
    """Au démarrage : chemin absent ou invalide → recherche puis installation, en arrière-plan."""
    def run():
        try:
            ensure(log)
        except Exception:
            pass
    threading.Thread(target=run, daemon=True, name="qwen-find").start()
