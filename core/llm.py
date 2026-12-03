"""Écriture des scripts vidéo : Claude via Claude Code (abonnement), sinon Ollama en local."""
import json
import os
import re
import subprocess

import requests

from . import config


def is_up():
    try:
        return requests.get(config.get("ollama_url").rstrip("/") + "/api/tags", timeout=3).ok
    except Exception:
        return False


def models():
    try:
        r = requests.get(config.get("ollama_url").rstrip("/") + "/api/tags", timeout=5)
        return [m["name"] for m in r.json().get("models", [])]
    except Exception:
        return []


# ---------------------------------------------------------------- Claude Code (abonnement, sans API)
_claude_ok = None


def claude_path():
    import shutil
    custom = config.get("claude_cli")
    if custom and os.path.exists(custom):
        return custom
    for name in ("claude", "claude.cmd", "claude.exe"):
        p = shutil.which(name)
        if p:
            return p
    for p in (os.path.expanduser(r"~\.local\bin\claude.exe"), os.path.expandvars(r"%APPDATA%\npm\claude.cmd")):
        if os.path.exists(p):
            return p
    return None


def claude_available():
    global _claude_ok
    if _claude_ok is None:
        _claude_ok = bool(claude_path())
    return _claude_ok


def engine():
    e = config.get("llm_engine")
    if e == "claude" or (e == "auto" and claude_available()):
        return "claude"
    return "ollama"


def _ask_claude(prompt):
    """Claude via Claude Code en mode non interactif (claude -p) : utilise l'abonnement, pas de clé API.
    Le texte passe par stdin (pas de souci de guillemets sous Windows) ; dossier de travail vide."""
    exe = claude_path()
    if not exe:
        raise RuntimeError("Claude Code introuvable (commande « claude »).")
    args = [exe, "-p", "--output-format", "json"]
    if config.get("claude_model"):
        args += ["--model", config.get("claude_model")]
    work = os.path.join(config.DATA, "claude_tmp")
    os.makedirs(work, exist_ok=True)
    env = dict(os.environ)
    env.pop("ANTHROPIC_API_KEY", None)      # force l'abonnement, jamais une facturation API
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    p = subprocess.run(args, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       cwd=work, env=env, timeout=300, creationflags=flags)
    out = p.stdout.strip()
    try:
        res = json.loads(out)
        if res.get("is_error"):
            raise RuntimeError(str(res.get("result"))[:400])
        txt = res.get("result", "")
    except json.JSONDecodeError:
        if p.returncode != 0:
            raise RuntimeError("Claude Code : " + (p.stderr or out)[-400:])
        txt = out
    return _parse_json(txt)


# ---------------------------------------------------------------- Ollama (local, secours)
def _ask_ollama(prompt):
    r = requests.post(config.get("ollama_url").rstrip("/") + "/api/generate", json={
        "model": config.get("ollama_model"), "prompt": prompt, "stream": False, "format": "json",
        "keep_alive": 0,          # libère la VRAM juste après (place pour TTS / ComfyUI)
        "options": {"temperature": 0.85},
    }, timeout=600)
    r.raise_for_status()
    return _parse_json(r.json().get("response", ""))


def _parse_json(txt):
    txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.S).strip()
    txt = re.sub(r"^```(?:json)?|```$", "", txt.strip(), flags=re.M).strip()
    m = re.search(r"\{.*\}", txt, flags=re.S)
    return json.loads(m.group(0) if m else txt)


LAST_ENGINE = {"name": ""}


def _ask(prompt):
    if engine() == "claude":
        try:
            r = _ask_claude(prompt)
            LAST_ENGINE["name"] = "Claude"
            return r
        except Exception as e:
            if config.get("llm_engine") == "claude" or not is_up():
                raise
            print("Claude Code indisponible, repli sur Ollama :", e)
    LAST_ENGINE["name"] = "Ollama"
    return _ask_ollama(prompt)


def uses_gpu():
    """Vrai si l'écriture du script passera par Ollama (donc par la carte graphique)."""
    return engine() == "ollama"


def write_script(inf, topic, seconds=None, extra=""):
    seconds = seconds or config.get("script_seconds")
    words = int(seconds * 2.4)  # ~2,4 mots/seconde en français parlé
    p = inf["persona"]
    prompt = f"""Tu écris pour un influenceur VIRTUEL (personnage fictif) qui parle face caméra dans une vidéo verticale.

Personnage : {inf['name']}, {inf['age']} ans, vit à {inf['city']}. Thème : {inf['niche']}.
Personnalité : {p.get('personality')}. Façon de parler : {p.get('speech_style')}.
Phrase signature (à placer à la fin) : « {p.get('catchphrase')} »
Sujet de la vidéo : {topic or 'choisis un sujet accrocheur dans son thème'}
{('Consignes supplémentaires : ' + extra) if extra else ''}

Règles :
- Texte PARLÉ, en français naturel, tutoiement, à la première personne. Environ {words} mots ({seconds} secondes).
- Première phrase = accroche forte (moins de 12 mots).
- Pas d'emoji, pas de didascalies, pas de hashtags dans le texte parlé, pas de liste à puces.
- Phrases courtes et faciles à prononcer. Écris les nombres en lettres.
- Aucune affirmation médicale, financière ou juridique dangereuse ; reste bienveillant.
- Ne prétends jamais être une personne réelle.

Réponds UNIQUEMENT en JSON :
{{"title": "titre court", "script": "texte parlé", "caption": "légende de publication (2 phrases max)",
  "hashtags": ["#..."], "scene": "description EN ANGLAIS en une phrase du geste/de l'attitude pendant la vidéo"}}"""
    data = _ask(prompt)
    if not data.get("script"):
        raise RuntimeError("Le LLM n'a pas renvoyé de script exploitable.")
    tags = data.get("hashtags") or []
    if isinstance(tags, str):
        tags = tags.split()
    if "#IA" not in tags and "#AI" not in tags:
        tags.append("#IA")
    data["hashtags"] = " ".join(t if t.startswith("#") else "#" + t for t in tags)
    return data


def suggest_topics(inf, n=5):
    data = _ask(f"""Propose {n} idées de vidéos courtes et virales pour {inf['name']}, influenceur virtuel du thème
« {inf['niche']} » (personnalité : {inf['persona'].get('personality')}). Réponds en JSON : {{"topics": ["..."]}}""")
    return data.get("topics", [])[:n]
