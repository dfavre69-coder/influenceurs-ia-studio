"""Cherche des fichiers abîmés par une fusion git ratée (marques de conflit en début de ligne).
Affiche le premier trouvé et sort avec le code 1 ; sinon sort avec le code 0. Utilisé par publier_github.bat."""
import os
import sys

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IGNORES = {".git", ".venv", "data", "__pycache__", "node_modules", ".pytest_cache"}
EXTS = (".py", ".bat", ".md", ".txt", ".js", ".css", ".html", ".json", ".toml", ".cfg", ".ini", ".yml", ".yaml")


def abime(chemin):
    debut = fin = False
    try:
        with open(chemin, "r", encoding="utf-8", errors="replace") as f:
            for ligne in f:
                if ligne.startswith("<<<<<<< "):
                    debut = True
                elif ligne.startswith(">>>>>>> ") and debut:
                    fin = True
                    break
    except OSError:
        return False
    return debut and fin


for dossier, sous, fichiers in os.walk(RACINE):
    sous[:] = [d for d in sous if d not in IGNORES]
    for nom in fichiers:
        if nom.lower().endswith(EXTS):
            p = os.path.join(dossier, nom)
            if abime(p):
                print(os.path.relpath(p, RACINE))
                sys.exit(1)
sys.exit(0)
