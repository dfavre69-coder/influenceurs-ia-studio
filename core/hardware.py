"""Profils matériel : l'appli détecte la carte graphique et la mémoire vive, puis règle ce qui en dépend
(taille d'animation, durée des tranches, LTX ou photo pour le clip de base, LatentSync 1.5/1.6, lots de voix…).

Repères :
- LTX-2.3 (22 milliards de paramètres, ~24 Go + encodeur de texte ~11 Go) ne tient dans aucune carte grand
  public : ComfyUI en garde une partie en mémoire vive. Sous 14 Go de VRAM, il faut beaucoup de RAM (48 Go+)
  pour qu'il reste supportable ; sinon on s'en passe : le clip de base devient une photo animée (lent mouvement)
  et LatentSync anime la bouche dessus. Plus de téléchargement de 40 Go, plus d'heures de rendu.
- LatentSync 1.6 demande 18 Go de VRAM, 1.5 environ 8 Go (RTX 3080 10 Go : OK).
- Cartes RTX 50 (Blackwell, sm_120) : PyTorch 2.7 + CUDA 12.8 au minimum.
"""
import ctypes
import os
import subprocess

from . import config

_NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

# Réglages appliqués par profil. « base_engine » : ltx = clip de base animé par LTX ; photo = photo animée ;
# auto = LTX s'il est installé et réussit, sinon photo.
PROFILES = {
    "24": {"label": "24 Go et plus (RTX 3090/4090/5090…)",
           "talk_short_size": "720x1280", "talk_long_size": "1280x720", "talk_max_seconds": 20,
           "lipsync_version": "auto", "tts_batch": 4, "base_engine": "auto", "labial_auto": True,
           "lowvram": False, "watch_stall_s": 900, "watch_grace_s": 240},
    "20": {"label": "18 à 22 Go (RTX A4500 du Shadow, RTX 4000 Ada…)",
           "talk_short_size": "720x1280", "talk_long_size": "1280x720", "talk_max_seconds": 20,
           "lipsync_version": "auto", "tts_batch": 4, "base_engine": "auto", "labial_auto": True,
           "lowvram": True, "watch_stall_s": 900, "watch_grace_s": 240},
    "16": {"label": "14 à 18 Go (RTX 4080/5080, 4070 Ti Super, 5070 Ti…)",
           "talk_short_size": "640x1152", "talk_long_size": "1152x640", "talk_max_seconds": 12,
           "lipsync_version": "1.5", "tts_batch": 4, "base_engine": "auto", "labial_auto": True,
           "lowvram": True, "watch_stall_s": 1200, "watch_grace_s": 400},
    "12": {"label": "11 à 14 Go (RTX 3080 12 Go, 3080 Ti, 3060 12 Go, 4070…)",
           "talk_short_size": "576x1024", "talk_long_size": "1024x576", "talk_max_seconds": 8,
           "lipsync_version": "1.5", "tts_batch": 2, "base_engine": "photo", "labial_auto": False, "talk_engine": "rapide",
           "lowvram": True, "watch_stall_s": 1800, "watch_grace_s": 600},
    "10": {"label": "8 à 11 Go (RTX 3080 10 Go, 3070, 2080 Ti…)",
           "talk_short_size": "576x1024", "talk_long_size": "1024x576", "talk_max_seconds": 6,
           "lipsync_version": "1.5", "tts_batch": 2, "base_engine": "photo", "labial_auto": False, "talk_engine": "rapide",
           "lowvram": True, "watch_stall_s": 1800, "watch_grace_s": 600},
}


def _smi():
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,compute_cap",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10,
                             creationflags=_NOWIN).stdout.strip().splitlines()
        name, total, cc = [x.strip() for x in out[0].split(",")]
        return name, float(total), float(cc) if cc.replace(".", "").isdigit() else None
    except Exception:
        return None


def ram_mb():
    try:
        if os.name == "nt":
            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MS()
            m.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.ullTotalPhys / 2**20
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**20
    except Exception:
        return None


def detect():
    s = _smi()
    return {"gpu": s[0] if s else None, "vram_mb": s[1] if s else None, "cc": s[2] if s else None,
            "ram_mb": ram_mb()}


def pick(hw):
    v = hw.get("vram_mb")
    if not v:
        return None
    gb = v / 1024
    if gb >= 22:
        return "24"
    if gb >= 17.5:          # A4500 : 20 Go annoncés, ~19,2 Go vus
        return "20"
    if gb >= 13.5:
        return "16"
    if gb >= 11:
        return "12"
    return "10"


def settings_for(key, hw):
    """Réglages du profil, ajustés selon la mémoire vive."""
    p = dict(PROFILES[key])
    ram = (hw.get("ram_mb") or 0) / 1024
    if key in ("12", "10") and ram >= 60:
        # beaucoup de RAM : LTX devient jouable pour le clip de base (une fois par influenceur)
        p.update(base_engine="auto", labial_auto=True)
    if key in ("24", "20", "16") and ram and ram < 30:
        p["talk_max_seconds"] = min(p["talk_max_seconds"], 15)
    return p


def blackwell(hw=None):
    hw = hw or detect()
    return bool(hw.get("cc") and hw["cc"] >= 12)


def signature(hw):
    return f"{hw.get('gpu')}|{round((hw.get('vram_mb') or 0) / 1024)}|{round((hw.get('ram_mb') or 0) / 1024)}"


def apply(key=None, log=lambda m: None, hw=None):
    """Applique un profil (celui détecté si key est None). Renvoie (clé, réglages appliqués)."""
    hw = hw or detect()
    key = key or pick(hw)
    if key not in PROFILES:
        return None, {}
    p = settings_for(key, hw)
    args = [a for a in (config.get("comfy_args") or "").split() if a not in ("--lowvram", "--normalvram")]
    if p.pop("lowvram"):
        args.insert(0, "--lowvram")
    values = {k: v for k, v in p.items() if k != "label"}
    values.update(comfy_args=" ".join(args), hw_profile=key, hw_signature=signature(hw))
    config.update(values)
    log(f"Profil matériel « {PROFILES[key]['label']} » appliqué ({hw.get('gpu') or 'carte inconnue'}, "
        f"{(hw.get('vram_mb') or 0) / 1024:.0f} Go de VRAM, {(hw.get('ram_mb') or 0) / 1024:.0f} Go de RAM) : "
        f"animation {values['talk_short_size']}, clip de base {values['base_engine']}, "
        f"LatentSync {values['lipsync_version']}.")
    return key, values


def auto_apply(log=lambda m: None):
    """Au démarrage : applique le profil la première fois ou quand l'appli change de machine.
    « hw_profile = manuel » : l'utilisateur a choisi lui-même, on n'y touche plus."""
    if config.get("hw_profile") == "manuel":
        return
    hw = detect()
    if not hw.get("vram_mb"):
        return
    if config.get("hw_signature") != signature(hw):
        apply(None, log, hw)


def status():
    hw = detect()
    key = pick(hw)
    return {**hw, "suggested": key, "suggested_label": PROFILES[key]["label"] if key else None,
            "current": config.get("hw_profile"), "blackwell": blackwell(hw),
            "profiles": {k: v["label"] for k, v in PROFILES.items()}}
