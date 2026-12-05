"""Surveillance de la carte graphique pendant les calculs longs (animation labiale).

- mémoire vidéo et charge : nvidia-smi ;
- débordement vers la mémoire partagée (Windows : la VRAM pleine « déborde » en RAM et tout ralentit
  de 5 à 20 fois au lieu de planter) : compteur Windows « GPU Adapter Memory \\ Shared Usage » ;
- avancement réel : barre de progression de ComfyUI lue dans data/comfyui.log (pas en cours, s/pas).
"""
import json
import os
import re
import subprocess
import time

from . import config

_NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
_shared_cache = {"t": 0.0, "mb": None}


def _smi():
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10,
                             creationflags=_NOWIN).stdout.strip().splitlines()[0]
        used, total, util = [float(x.strip()) for x in out.split(",")]
        return used, total, util
    except Exception:
        return None


def shared_mb(max_age=20):
    """Mémoire partagée (RAM) utilisée par la carte graphique, en Mo — Windows uniquement."""
    if os.name != "nt":
        return None
    if time.time() - _shared_cache["t"] < max_age:
        return _shared_cache["mb"]
    try:
        ps = ("(Get-Counter '\\GPU Adapter Memory(*)\\Shared Usage' -ErrorAction SilentlyContinue)"
              ".CounterSamples | Measure-Object -Property CookedValue -Maximum | "
              "Select-Object -ExpandProperty Maximum")
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                             timeout=15, creationflags=_NOWIN).stdout.strip()
        mb = float(out.replace(",", ".")) / 1048576 if out else None
    except Exception:
        mb = None
    _shared_cache.update(t=time.time(), mb=mb)
    return mb


def snapshot():
    s = _smi()
    if not s:
        return None
    used, total, util = s
    return {"used": used, "total": total, "util": util, "ratio": used / total if total else 0,
            "shared": shared_mb()}


_TQDM = re.compile(r"(\d+)/(\d+) \[(?:\d+:)?\d+:\d+<(?:\d+:)?[\d:?]+,\s*([\d.]+)(s/it|it/s)")


def comfy_progress(log_path):
    """Dernière barre de progression de ComfyUI : (pas, total, secondes par pas) ou None."""
    try:
        with open(log_path, "rb") as f:
            f.seek(max(0, os.path.getsize(log_path) - 6000))
            tail = f.read().decode("utf-8", "replace")
    except OSError:
        return None
    found = _TQDM.findall(tail.replace("\r", "\n"))
    if not found:
        return None
    step, total, val, unit = found[-1]
    spi = float(val) if unit == "s/it" else (1 / float(val) if float(val) else None)
    return int(step), int(total), spi


# ---------------------------------------------------------------- carnet des temps de calcul
PERF_PATH = os.path.join(config.DATA, "perf.json")


def _load():
    try:
        with open(PERF_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def record(size, video_seconds, compute_seconds):
    """Mémorise le rapport « secondes de calcul par seconde de vidéo » (20 dernières mesures)."""
    if video_seconds <= 0:
        return
    data = _load()
    data.setdefault(size, []).append(round(compute_seconds / video_seconds, 2))
    data[size] = data[size][-20:]
    with open(PERF_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f)


def expected(size, video_seconds):
    """Durée de calcul attendue (médiane des mesures passées), ou None sans historique."""
    vals = sorted(_load().get(size, []))
    if len(vals) < 2:
        return None
    return vals[len(vals) // 2] * video_seconds


class Watchdog:
    """Surveille une tranche en cours. Signale « saturé » si la mémoire vidéo est pleine (ou déborde en RAM)
    ET que le calcul est bloqué ou anormalement lent, de façon durable."""

    def __init__(self, size, video_seconds, log_path, on_status=lambda m: None):
        self.expected = expected(size, video_seconds)
        self.log_path = log_path
        self.on_status = on_status
        self.t0 = time.time()
        self.last_check = 0.0
        self.sat_since = None
        self.last_step = None
        self.step_changed = time.time()
        self.cfg_grace = config.get("watch_grace_s")          # temps de chargement du modèle toléré
        self.cfg_stall = config.get("watch_stall_s")          # pas bloqué depuis…
        self.cfg_slow = config.get("watch_slow_factor")       # … ou X fois plus lent que d'habitude
        self.cfg_hold = config.get("watch_hold_s")            # condition tenue au moins…
        self.reason = None
        self.max_spi = 0.0             # pas le plus long observé pendant ce rendu
        self.log_size = None
        self.activity = time.time()    # dernière écriture de ComfyUI dans son journal

    def __call__(self):
        now = time.time()
        elapsed = now - self.t0
        if now - self.last_check < 15:
            return None
        self.last_check = now
        prog = comfy_progress(self.log_path)
        if prog and prog[:2] != self.last_step:
            self.last_step, self.step_changed = prog[:2], now
        if prog and prog[2]:
            self.max_spi = max(self.max_spi, prog[2])
        try:
            size = os.path.getsize(self.log_path)
            if size != self.log_size:
                self.log_size, self.activity = size, now     # ComfyUI écrit : il charge ou calcule
        except OSError:
            pass
        snap = snapshot()
        # affichage : avancement, temps restant estimé, mémoire vidéo
        bits = []
        if prog:
            bits.append(f"pas {prog[0]}/{prog[1]}" + (f", {prog[2]:.0f} s/pas" if prog[2] else ""))
        if self.expected:
            bits.append(f"~{max(0, self.expected - elapsed) / 60:.0f} min restantes (habituel)")
        if snap:
            bits.append(f"VRAM {snap['used'] / 1024:.1f}/{snap['total'] / 1024:.1f} Go, GPU {snap['util']:.0f} %"
                        + (f", modèle en partie en RAM ({snap['shared'] / 1024:.1f} Go, normal pour LTX)"
                           if snap.get("shared") and snap["shared"] > 512 else ""))
        self.on_status(" — ".join(bits))
        if elapsed < self.cfg_grace or not snap:
            return None
        saturated = snap["ratio"] > 0.97 or (snap.get("shared") or 0) > 1024
        # « bloqué » seulement si l'on voit l'avancement (journal disponible quand l'appli a lancé ComfyUI).
        # Étape terminée (pas = total) : ComfyUI peut recharger le modèle pendant de longues minutes entre
        # deux étapes, carte presque à l'arrêt : c'est normal, on laisse deux fois plus de temps.
        # « Bloqué » = ni pas de calcul ni écriture dans le journal depuis longtemps. La limite suit les pas
        # observés : avec LTX en partie en RAM, un pas de 3 à 5 min est normal et ne doit pas faire abandonner.
        limit = max(self.cfg_stall, 4 * self.max_spi)
        if self.last_step and self.last_step[0] >= self.last_step[1]:
            limit *= 2         # entre deux étapes : rechargement du modèle, souvent long
        stalled = self.last_step is not None and now - max(self.step_changed, self.activity) > limit
        # « trop lent » : seulement très au-delà de l'habitude (le temps varie du simple au triple selon la RAM)
        slow = bool(self.expected) and elapsed > max(self.cfg_slow * 1.6 * self.expected, self.expected + 1800)
        # une carte au ralenti seule ne suffit PAS (rechargement du modèle entre deux étapes)
        if saturated and (stalled or slow):
            self.sat_since = self.sat_since or now
            if now - self.sat_since >= self.cfg_hold:
                why = "calcul bloqué" if stalled else "bien plus lent que d'habitude"
                self.reason = (f"mémoire vidéo saturée ({snap['used'] / 1024:.1f}/{snap['total'] / 1024:.1f} Go"
                               + (f", {snap['shared'] / 1024:.1f} Go en RAM" if snap.get("shared") else "")
                               + f") et {why}")
                return self.reason
        else:
            self.sat_since = None
        return None
