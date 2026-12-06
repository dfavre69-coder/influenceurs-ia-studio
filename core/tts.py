"""Client du service Qwen3-TTS (processus persistant dans l'environnement qwen_env).

Le service reste chargé tant que les tâches de voix s'enchaînent ; il est arrêté (VRAM libérée)
juste avant qu'une tâche ComfyUI ait besoin de la carte graphique.
"""
import json
import os
import subprocess
import threading
import time

from . import comfy, config

WORKER = os.path.join(config.ROOT, "engines", "tts_worker.py")
PID_FILE = os.path.join(config.DATA, "tts_worker.pid")

_proc = None
_lock = threading.RLock()   # réentrant : _ensure appelle kill_leftover
_tail = []


def _python(log=lambda m: None):
    """python.exe de Qwen3-TTS : celui des Réglages, sinon retrouvé ou installé automatiquement."""
    from . import qwen_setup
    return qwen_setup.ensure(log)


def _kill_pid(pid):
    if os.name == "nt":
        r = subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        return r.returncode == 0
    try:
        os.kill(pid, 9)
        return True
    except OSError:
        return False


def kill_leftover(log=lambda m: None):
    """Arrête le service Qwen3-TTS (le nôtre, ou un fantôme laissé par une session précédente)."""
    global _proc
    killed = False
    with _lock:
        if _proc is not None and _proc.poll() is None:
            try:
                _proc.stdin.close()          # arrêt propre : le service quitte sa boucle
                _proc.wait(timeout=10)
            except Exception:
                _kill_pid(_proc.pid)
            killed = True
        _proc = None
        if os.path.exists(PID_FILE):
            try:
                pid = int(open(PID_FILE).read().strip() or 0)
            except Exception:
                pid = 0
            if pid and not killed:
                killed = _kill_pid(pid)
            try:
                os.remove(PID_FILE)
            except OSError:
                pass
    if killed:
        log("Qwen3-TTS arrêté : VRAM libérée pour ComfyUI.")
    return killed


def is_loaded():
    return _proc is not None and _proc.poll() is None


def _ensure(log):
    global _proc
    if is_loaded():
        return _proc
    py = _python(log)            # d'abord : pendant une installation, inutile de libérer la carte
    kill_leftover(log)
    from . import lipsync                 # une seule IA à la fois sur la carte graphique
    lipsync.kill(log)
    comfy.release_for_tts(log)   # ComfyUI garde ~24 Go en RAM : on les rend avant de charger Qwen3-TTS
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    _proc = subprocess.Popen([py, "-u", WORKER, "--serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", env=env,
                             creationflags=flags, bufsize=1)
    with open(PID_FILE, "w") as f:
        f.write(str(_proc.pid))
    log("Service Qwen3-TTS démarré.")
    return _proc


def _run(job, on_progress, log, _retry=True):
    try:
        return _run_once(job, on_progress, log)
    except _Crashed as e:
        if not _retry:
            raise RuntimeError(str(e))
        log(str(e) + " — nouvel essai.")
        kill_leftover(log)
        return _run(job, on_progress, log, _retry=False)


class _Crashed(RuntimeError):
    pass


def _crash_message():
    useful = [l for l in _tail if "SoX" not in l and "sox" not in l and "Fetching" not in l and l.strip()]
    return ("Le service Qwen3-TTS s'est arrêté brutalement (mémoire vive saturée le plus souvent : "
            "ComfyUI ou un autre programme en occupe trop). Dernières lignes :\n" + "\n".join(useful[-6:]))


def _run_once(job, on_progress, log):
    with _lock:
        proc = _ensure(log)
        try:
            proc.stdin.write(json.dumps(job, ensure_ascii=False) + "\n")
            proc.stdin.flush()
        except OSError:
            raise _Crashed(_crash_message())
        while True:
            line = proc.stdout.readline()
            if not line:
                raise _Crashed(_crash_message())
            line = line.rstrip()
            if line.startswith("@@PROGRESS "):
                ev = json.loads(line[11:])
                if ev.get("step") == "loaded":
                    log(f"Qwen3-TTS : {ev['model']} chargé en {ev['seconds']} s ({ev['device']}, attention {ev['attn']})")
                elif ev.get("step") == "warning":
                    log("Qwen3-TTS : " + ev.get("message", ""))
                on_progress(ev)
            elif line.startswith("@@DONE"):
                return
            elif line.startswith("@@FAILED "):
                ev = json.loads(line[9:])
                log(ev.get("trace", ""))
                raise RuntimeError("Qwen3-TTS : " + ev.get("error", "erreur"))
            elif line.startswith("@@READY"):
                continue
            elif line:
                _tail.append(line)
                del _tail[:-30]


def design_voices(items, on_progress, log=lambda m: None, candidates=None):
    """items : [{id, instruct, text, out}] — plusieurs candidates par voix, notées ; la meilleure est gardée."""
    _run({"mode": "design", "model_design": config.get("tts_model_design"), "language": config.get("tts_language"),
          "batch": config.get("tts_batch"), "candidates": candidates or config.get("voice_candidates"),
          "asr_model": config.get("asr_model"), "items": items}, on_progress, log)


def speak(ref_audio, ref_text, text, out, on_progress=lambda e: None, log=lambda m: None, sections=None):
    """Renvoie la liste des instants de début de chaque partie (une seule partie si sections=None)."""
    result = {}

    def prog(ev):
        if ev.get("step") == "speak_done":
            result.update(ev)
        on_progress(ev)
    _run({"mode": "speak", "model_base": config.get("tts_model_base"), "language": config.get("tts_language"),
          "ref_audio": ref_audio, "ref_text": ref_text, "text": text, "sections": sections, "out": out,
          "batch": 8, "verify": config.get("speech_verify"), "asr_model": config.get("asr_model"),
          "max_wer": 0.2}, prog, log)
    if not os.path.exists(out):
        raise RuntimeError("Qwen3-TTS n'a pas produit de fichier audio.")
    return result.get("section_starts", [0.0])


def prepare_clone(source, out, test_out, text, on_progress, log=lambda m: None):
    """Extrait choisi, nettoyé, retranscrit, puis testé. Renvoie l'évènement final (texte, note, détails)."""
    result = {}

    def prog(ev):
        if ev.get("step") == "clone_done":
            result.update(ev)
        on_progress(ev)
    _run({"mode": "prepare_clone", "model_base": config.get("tts_model_base"), "language": config.get("tts_language"),
          "asr_model": config.get("asr_model"), "source": source, "out": out, "test_out": test_out,
          "text": text}, prog, log)
    if not result:
        raise RuntimeError("Le clonage n'a rien produit.")
    return result
