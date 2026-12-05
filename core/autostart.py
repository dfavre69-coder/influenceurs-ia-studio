"""Lancement de l'appli à l'ouverture de session Windows (dossier Démarrage), sans ouvrir le navigateur :
après un redémarrage du PC, l'appli repart seule et reprend la vidéo en cours."""
import os

from . import config

NAME = "Influenceurs IA Studio.bat"


def _path():
    appdata = os.environ.get("APPDATA")
    if os.name != "nt" or not appdata:
        return None
    return os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs", "Startup", NAME)


def enabled():
    p = _path()
    return bool(p and os.path.exists(p))


def set_enabled(on):
    p = _path()
    if not p:
        raise RuntimeError("Disponible uniquement sous Windows.")
    if on:
        py = os.path.join(config.ROOT, ".venv", "Scripts", "python.exe")
        with open(p, "w", encoding="utf-8", newline="\r\n") as f:
            f.write("@echo off\n"
                    f'cd /d "{config.ROOT}"\n'
                    f'start "Influenceurs IA Studio" /min "{py}" app.py --no-browser\n')
    elif os.path.exists(p):
        os.remove(p)
    return enabled()
