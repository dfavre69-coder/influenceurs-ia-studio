"""Configuration persistante (data/config.json)."""
import json
import os
import shutil
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
MEDIA = os.path.join(DATA, "media")
CONFIG_PATH = os.path.join(DATA, "config.json")

DEFAULTS = {
    "version": 1,
    # --- ComfyUI ---
    "comfy_url": "http://127.0.0.1:8188",
    "comfy_dir": "",              # dossier ComfyUI (contenant main.py) pour démarrage auto
    "comfy_python": "",           # python de ComfyUI (vide = auto : python_embeded ou venv)
    "comfy_autostart": True,
    "comfy_args": "",             # options de lancement de ComfyUI (ex. --lowvram, ajouté tout seul si besoin)
    # surveillance des tranches d'animation (mémoire vidéo saturée + calcul bloqué ou très lent)
    "watch_enabled": True,
    "watch_grace_s": 240,         # temps laissé au chargement du modèle avant de surveiller
    "watch_stall_s": 900,         # aucun pas de calcul depuis… -> bloqué
    "watch_slow_factor": 2.5,     # … ou plus de X fois le temps habituel
    "watch_hold_s": 90,           # la situation doit durer au moins…
    "workflow_portrait": "portrait_zimage.json",
    "workflow_talk": "parler.json",
    "labial_auto": True,          # installe tout seul le workflow LTX-2.3 + ses modèles au démarrage
    "talk_fps": 24,
    "talk_frame_rule": "ltx",     # ltx = 8k+1 images ; wan = 4k+1 ; none
    "talk_max_seconds": 20,       # au-delà, l'audio est découpé en segments
    # --- Mode rapide (LatentSync : seule la bouche est recalculée) ---
    "talk_engine": "rapide",      # rapide (LatentSync) ou complet (LTX recalcule toute l'image)
    "lipsync_auto": True,         # installe LatentSync tout seul si le mode rapide est choisi
    "lipsync_installed": False,
    "lipsync_fail": "",           # méthode d'installation qui a échoué (pas de nouvel essai automatique)
    "cfg_rev": 2,
    "base_engine": "auto",
    "voyage_mode": "film",        # film = mini-film en plans, voix off de l'influenceur (comme Film Studio) ; selfie = face caméra + lèvres        # clip de base : auto (LTX s'il est installé, sinon photo) / ltx / photo
    "hw_profile": "",             # profil matériel appliqué (24, 20, 16, 12, 10) ou « manuel »
    "hw_signature": "",
    "lipsync_version": "auto",    # auto = 1.6 si la carte a 18 Go ou plus, sinon 1.5
    "lipsync_steps": 20,
    "lipsync_segment_s": 30,
    "base_seconds": 10,           # durée du clip de base (mouvements naturels, bouche fermée)
    "base_prompt": ("A young content creator looks into the camera, calm and attentive, with natural subtle head "
                    "movements, blinking, a slight friendly smile, mouth closed, photorealistic, static camera, "
                    "smartphone vlog framing"),
    # --- Voyages dans le temps ---
    "voyage_edit_model": "4b",    # FLUX.2 Klein 4B (Apache 2.0, usage commercial) ou 9b (licence non commerciale)
    # --- Plans d'illustration (vidéos longues) ---
    "broll_ratio": 35,            # % de tranches remplacées par une illustration (0 = aucune)
    "broll_shorts": False,        # aussi dans les Shorts
    "broll_timeout_s": 300,       # au-delà, les illustrations restantes sont abandonnées (la vidéo continue)
    "talk_prompt": ("A young content creator talks directly to the camera with natural, "
                    "expressive facial movements, subtle head motion, blinking, "
                    "realistic lip movements matching the speech, smartphone vlog style, "
                    "photorealistic, static camera"),
    "portrait_width": 768,
    "portrait_height": 1344,
    "wide_width": 1344,           # portrait paysage pour les vidéos longues 16:9
    "wide_height": 768,
    "talk_short_size": "720x1280",   # taille d'animation labiale (largeur x hauteur)
    "talk_long_size": "1280x720",
    "long_minutes": 5,            # durée visée par défaut d'une vidéo longue écrite par l'IA
    "long_subtitles": False,      # sous-titres incrustés dans les vidéos longues (un .srt est toujours fourni)
    "long_jumpcut_zoom": True,    # léger zoom alterné à chaque raccord (style YouTube)
    "signature": True,            # ajoute la mention de l'outil aux descriptions prêtes à copier
    "signature_text": ("🤖 Cette vidéo a été entièrement générée par IA avec mon outil Influenceurs IA Studio : "
                       "personnage, voix, synchronisation des lèvres et montage. Le personnage est fictif.\n"
                       "👉 https://github.com/dfavre69-coder/influenceurs-ia-studio"),
    # --- Voix (Qwen3-TTS) ---
    "tts_python": r"D:\ai\qwen3-tts\qwen_env\Scripts\python.exe",
    "tts_model_design": "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign",
    "tts_model_base": "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
    "tts_language": "French",
    # --- Texte ---
    "llm_engine": "auto",         # auto = Claude Code s'il est installé, sinon Ollama ; ou "claude" / "ollama"
    "claude_cli": "",             # chemin de « claude » (vide = recherche automatique)
    "claude_model": "",           # vide = modèle par défaut de Claude Code
    "tts_batch": 4,
    "voice_candidates": 3,        # voix candidates générées par influenceur ; la mieux notée est gardée
    "voice_min_score": 70,        # en dessous : seconde chance automatique avec 5 candidates
    "asr_model": "openai/whisper-large-v3-turbo",   # Whisper (via transformers) pour noter l'intelligibilité
    "speech_verify": True,        # vidéos : les phrases mal prononcées sont régénérées               # voix créées en même temps sur le GPU (réduit tout seul si la VRAM manque)
    "ollama_url": "http://127.0.0.1:11434",
    "ollama_model": "gemma4:12b",
    "script_seconds": 30,
    # --- Montage ---
    "ffmpeg": "",                 # vide = ffmpeg du PATH
    "ai_label": True,             # mention « Contenu généré par IA » incrustée
    "ai_label_text": "Personnage et vidéo générés par IA",
    "subtitles": True,
    # --- Robustesse ---
    "auto_retry": 2,              # nouveaux essais automatiques après une erreur passagère
    "auto_resume": True,          # au démarrage, reprise des vidéos interrompues là où elles s'étaient arrêtées
    "prevent_sleep": True,        # Windows : pas de mise en veille pendant un rendu
    "stall_minutes": {"portrait": 10, "voices": 25, "voice_clone": 15, "video_voice": 25,
                      "video_anim": 40, "video_lipsync": 25},   # sans aucun avancement -> déblocage
    # --- Démarrage ---
    "auto_portraits_on_first_run": True,
    "port": 7861,
}

_lock = threading.Lock()
_cfg = None


def _migrate(cfg, saved):
    rev = saved.get("cfg_rev") or 1
    if rev < 2:
        # 2.2.1 : surveillance moins pressée. LTX (24 Go) ne tient pas dans 20 Go de VRAM : des pas de
        # 3 à 5 min sont normaux avec 28 Go de RAM ; 5 ou 10 min d'attente arrêtaient des rendus qui avançaient.
        if (cfg.get("watch_stall_s") or 0) < 900:
            cfg["watch_stall_s"] = 900
    cfg["cfg_rev"] = 2


def load():
    global _cfg
    with _lock:
        if _cfg is None:
            os.makedirs(DATA, exist_ok=True)
            os.makedirs(MEDIA, exist_ok=True)
            cfg = dict(DEFAULTS)
            if os.path.exists(CONFIG_PATH):
                try:
                    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                        saved = json.load(f)
                    cfg.update(saved)
                    _migrate(cfg, saved)
                except Exception:
                    pass
            _cfg = cfg
            _save_locked()
        return _cfg


def get(key):
    return load().get(key, DEFAULTS.get(key))


def update(values: dict):
    load()
    with _lock:
        for k, v in values.items():
            if k in DEFAULTS:
                default = DEFAULTS[k]
                if isinstance(default, bool):
                    v = v in (True, "true", "1", 1, "on")
                elif isinstance(default, int) and not isinstance(default, bool):
                    try:
                        v = int(v)
                    except (TypeError, ValueError):
                        continue
                _cfg[k] = v
        _save_locked()
    return _cfg


def _save_locked():
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(_cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


def ffmpeg_bin():
    p = get("ffmpeg")
    if p and os.path.exists(p):
        return p
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise RuntimeError("ffmpeg introuvable : installe-le ou indique son chemin dans Réglages.")


def ffprobe_bin():
    ff = ffmpeg_bin()
    d = os.path.dirname(ff)
    for name in ("ffprobe.exe", "ffprobe"):
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
    found = shutil.which("ffprobe")
    if found:
        return found
    raise RuntimeError("ffprobe introuvable (normalement livré avec ffmpeg).")


def workflow_path(name):
    return os.path.join(ROOT, "workflows", name)


def influencer_dir(inf_id):
    p = os.path.join(MEDIA, f"inf_{inf_id:03d}")
    os.makedirs(p, exist_ok=True)
    return p
