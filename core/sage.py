"""SageAttention pour ComfyUI : calcul d'attention plus rapide (souvent 20 à 40 % sur les modèles vidéo).

Installé dans le Python de ComfyUI (version 1, à base de Triton : pas de compilation). Sous Windows, la version
de triton-windows doit suivre celle de torch. Si ComfyUI ne démarre plus avec l'option, elle est retirée
automatiquement (voir comfy.ensure_started).
"""
import os
import subprocess
import threading

from . import comfy, config

FLAG = "--use-sage-attention"
STATE = {"running": False, "step": "", "error": "", "done": False}
_NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def _run(args, step):
    STATE["step"] = step
    p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600,
                       creationflags=_NOWIN)
    if p.returncode != 0:
        raise RuntimeError(f"{step} : échec.\n" + (p.stderr or p.stdout)[-1200:])
    return p.stdout.strip()


def enabled():
    return FLAG in (config.get("comfy_args") or "")


def install(log=lambda m: None):
    if STATE["running"]:
        return
    STATE.update(running=True, error="", done=False, step="Démarrage…")
    try:
        d = config.get("comfy_dir")
        if not d:
            raise RuntimeError("Indique d'abord le dossier de ComfyUI dans Réglages.")
        py = comfy._guess_python(d)
        tv = _run([py, "-c", "import torch;print(torch.__version__.split('+')[0])"], "Version de torch")
        major, minor = (int(x) for x in tv.split(".")[:2])
        pkgs = ["sageattention==1.0.6"]
        if os.name == "nt":
            # correspondance torch -> triton-windows (2.5 -> 3.1, 2.6 -> 3.2, 2.7 -> 3.3, 2.8 -> 3.4…)
            tri = f"triton-windows<3.{minor - 3}" if major == 2 and minor >= 5 else "triton-windows"
            pkgs.insert(0, tri)
        else:
            pkgs.insert(0, "triton")
        _run([py, "-m", "pip", "install", "-q"] + pkgs, f"Installation de SageAttention (torch {tv})")
        _run([py, "-c", "import sageattention, triton; print('ok')"], "Vérification")
        if not enabled():
            config.update({"comfy_args": ((config.get("comfy_args") or "") + " " + FLAG).strip()})
        STATE.update(step="SageAttention activé (au prochain démarrage de ComfyUI).", done=True)
        log("SageAttention installé : ComfyUI sera relancé avec " + FLAG)
        if comfy.process_alive():
            comfy.cancel_prompt()
            comfy.stop()             # relancé avec l'option à la prochaine tâche
    except Exception as e:
        STATE.update(error=str(e)[:1200], step="Erreur")
        log("SageAttention : " + str(e)[:400])
    finally:
        STATE["running"] = False


def start_install(log):
    threading.Thread(target=install, args=(log,), daemon=True, name="sage-install").start()
