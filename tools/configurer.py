"""Configuration automatique (appelée par install.bat) :
- retrouve le Python de Qwen3-TTS (qwen_env) et le dossier de ComfyUI ;
- télécharge les modèles Z-Image Turbo dans ComfyUI si besoin.
Aucune question n'est posée : tout reste modifiable ensuite dans Réglages.
"""
import glob  # noqa: F401
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core import config  # noqa: E402

DRIVES = [d + ":\\" for d in "CDEFG" if os.path.exists(d + ":\\")] if os.name == "nt" else ["/"]


def find_tts_python():
    from core import qwen_setup
    return qwen_setup.find(print) or ""


def is_comfy(d):
    return os.path.exists(os.path.join(d, "main.py")) and os.path.isdir(os.path.join(d, "comfy"))


def find_comfy():
    cur = config.get("comfy_dir")
    if cur and is_comfy(cur):
        return cur
    parent = os.path.dirname(ROOT)
    cands = [os.path.join(parent, "*", "ComfyUI"), os.path.join(parent, "ComfyUI"),
             os.path.join(parent, "*", "*", "ComfyUI")]
    for d in DRIVES:
        cands += [os.path.join(d, "ComfyUI"), os.path.join(d, "*", "ComfyUI"), os.path.join(d, "ai", "*", "ComfyUI"),
                  os.path.join(d, "*", "*", "ComfyUI")]
    cands.append(os.path.join(os.path.expanduser("~"), "*", "ComfyUI"))
    for pat in cands:
        for h in glob.glob(pat):
            if is_comfy(h):
                return os.path.abspath(h)
    return ""


def main():
    config.load()
    tts = find_tts_python()
    comfy = find_comfy()
    upd = {}
    if tts:
        upd["tts_python"] = tts
    if comfy:
        upd["comfy_dir"] = comfy
    config.update(upd)
    print("  Qwen3-TTS :", tts or "non trouvé : l'appli l'installera toute seule au premier lancement (~15 min)")
    print("  ComfyUI   :", comfy or "NON TROUVÉ (à indiquer dans Réglages)")
    if comfy and "--no-models" not in sys.argv:
        print("  Vérification des modèles Z-Image Turbo…")
        subprocess.call([sys.executable, os.path.join(ROOT, "tools", "telecharger_modeles.py"), comfy])


if __name__ == "__main__":
    main()
