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
    # emplacements habituels sous Windows, même quand ils ne sont pas dans le PATH de cette fenêtre
    for p in (r"~\.local\bin\claude.exe", r"~\.claude\local\claude.exe", r"~\.claude\local\claude.cmd",
              r"%APPDATA%\npm\claude.cmd", r"%LOCALAPPDATA%\Microsoft\WinGet\Links\claude.exe",
              r"%LOCALAPPDATA%\Programs\claude\claude.exe", r"%ProgramFiles%\nodejs\claude.cmd"):
        p = os.path.expanduser(os.path.expandvars(p))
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


def _ask_claude(prompt, image=None):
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
    if image:                                # Claude regarde une image : copie réduite, outil Read seulement
        import cv2
        from . import faces
        img = faces._read(image)
        h, w = img.shape[:2]
        k = min(1.0, 1024 / max(h, w))
        img = cv2.resize(img, (int(w * k), int(h * k))) if k < 1 else img
        cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tofile(os.path.join(work, "image.jpg"))
        args += ["--allowedTools", "Read"]
        prompt = "Ouvre le fichier image.jpg du dossier courant avec l'outil Read et regarde-le attentivement.\n\n" + prompt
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


def look_duplicate(image, expected=""):
    """Claude regarde l'image : une même personne y figure-t-elle deux fois ? Renvoie la raison ou None.
    Seulement avec Claude (Ollama ne voit pas les images ici) ; jamais bloquant."""
    if not claude_available():
        return None
    q = ("Personnes prévues dans l'image : " + (expected or "non précisé") + "\n\n"
         "Une même personne est-elle représentée DEUX fois (ou plus) dans l'image ? Compte comme un doublon : même "
         "visage, même coiffure, mêmes vêtements, même vue sous un autre angle, à un autre âge ou dans une autre pose. "
         "Ce n'est PAS un doublon : des personnes différentes, une foule lointaine, un reflet voulu par la scène.\n"
         'Réponds UNIQUEMENT en JSON : {"double": true ou false, "raison": "explication très courte en français"}')
    try:
        d = _ask_claude(q, image=image)
    except Exception:
        return None
    if d.get("double") is True:
        return "même personne en double (" + str(d.get("raison") or "vu par Claude")[:120] + ")"
    return None


def uses_gpu():
    """Vrai si l'écriture du script passera par Ollama (donc par la carte graphique)."""
    return engine() == "ollama"


def _scenes_context(v):
    sc = v.get("scenes") or []
    if not sc:
        return ""
    lines = "\n".join(f"  Scène {i}. {x.get('title', '')} — {x.get('resume_fr') or x.get('setting', '')}"
                      for i, x in enumerate(sc, 1))
    return (f"Le personnage se déplace pendant la vidéo et traverse ces scènes, DANS CET ORDRE ; le texte parlé "
            f"décrit ce qu'il voit et fait dans chacune (pour une vidéo longue : une partie par scène) :\n{lines}\n")


def voyage_context(v):
    """Consignes du « voyage dans le temps » ajoutées aux prompts d'écriture."""
    if not v:
        return ""
    return f"""
VOYAGE DANS LE TEMPS (fiction assumée) : le personnage s'est « téléporté » et se filme en direct depuis
{v['place']}, en {v['era']}. Il décrit ce qu'il voit autour de lui (architecture, rues, vêtements, bruits, odeurs,
métiers, prix, habitudes), s'étonne, compare avec aujourd'hui avec humour, et glisse des faits historiques.
Exactitude historique OBLIGATOIRE : uniquement des faits établis et vérifiables, aucun anachronisme (pas d'objet,
de mot ou d'événement qui n'existe pas encore à cette date) ; en cas de doute sur un détail, ne pas l'inventer.
Les sujets graves de l'époque sont évoqués avec respect, sans les tourner en dérision.
{_scenes_context(v)}
Les descriptions d'images demandées (scene, broll) doivent montrer {v['place']} en {v['era']} de façon fidèle :
architecture, vêtements et objets d'époque, sans rien de moderne. Chaque description commence par le lieu et
l'année, et nomme les moyens de transport et objets de l'époque (ex. avant 1886 : calèches, jamais de voiture ;
pas de gobelet jetable, de lunettes de soleil modernes, de lampadaire électrique s'ils n'existent pas encore).
"""


def write_script(inf, topic, seconds=None, extra="", voyage=None):
    seconds = seconds or config.get("script_seconds")
    words = int(seconds * 2.4)  # ~2,4 mots/seconde en français parlé
    p = inf["persona"]
    prompt = f"""Tu écris pour un influenceur VIRTUEL (personnage fictif) qui parle face caméra dans une vidéo verticale.

Personnage : {inf['name']}, {inf['age']} ans, vit à {inf['city']}. Thème : {inf['niche']}.
Personnalité : {p.get('personality')}. Façon de parler : {p.get('speech_style')}.
Phrase signature (à placer à la fin) : « {p.get('catchphrase')} »
Sujet de la vidéo : {topic or 'choisis un sujet accrocheur dans son thème'}
{('Consignes supplémentaires : ' + extra) if extra else ''}
{voyage_context(voyage)}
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


# ---------------------------------------------------------------- voyages : scénario + vérification historique
SCENE_KEYS = ("title", "resume_fr", "setting", "action", "broll")


def write_voyage_screenplay(inf, v, n_scenes, topic="", text=""):
    """Scénario visuel détaillé : l'influenceur traverse plusieurs lieux de l'époque. Chaque scène décrit le
    décor (EN ANGLAIS, pour les modèles d'image), ce que fait l'influenceur, et des plans d'illustration."""
    who = "une jeune femme" if inf.get("gender") == "F" else "un jeune homme"
    base = (f"Texte parlé déjà écrit (le scénario doit le suivre dans l'ordre) :\n{text[:6000]}" if text
            else f"Sujet : {topic or 'visite guidée de ' + v['place']}")
    prompt = f"""Tu es scénariste ET historien. Écris le scénario visuel d'une vidéo « voyage dans le temps » :
{inf['name']} ({who} de {inf.get('age')} ans, influenceur virtuel) s'est téléporté(e) à {v['place']}, en {v['era']},
et se filme en selfie (smartphone tenu à bout de bras, visage bien visible et éclairé, face caméra) en se
déplaçant de lieu en lieu.
{base}

Écris exactement {n_scenes} scènes successives, dans des lieux différents et réels de {v['place']} à cette date
(rues, marché, monument, atelier, port, intérieur…), qui racontent une petite progression (arrivée, découverte,
rencontre, moment fort, départ).

EXIGENCE ABSOLUE : zéro anachronisme. Tout ce qui est décrit (bâtiments et leur état à cette date précise,
véhicules, éclairage, objets, outils, nourriture, vêtements, matériaux, animaux, enseignes) doit exister à
{v['place']} en {v['era']}. N'invente rien d'incertain : en cas de doute, ne le mentionne pas. Pas de voiture
avant leur apparition, pas d'électricité avant son arrivée, pas de plastique, pas de lunettes de soleil modernes,
pas de bâtiment pas encore construit (ou déjà détruit).
L'influenceur porte pendant tout le voyage : {v.get('costume') or 'une tenue de l’époque'}.

Réponds UNIQUEMENT en JSON :
{{"costume": "tenue de l'influenceur EN ANGLAIS, précise et d'époque",
  "scenes": [{{"title": "titre court en français",
              "resume_fr": "une phrase en français : où il est et ce qu'il voit",
              "setting": "décor EN ANGLAIS, très concret (lieu exact, moment de la journée, lumière, gens et objets d'époque visibles derrière lui), 40 à 70 mots",
              "action": "ce que fait l'influenceur EN ANGLAIS (il marche, se retourne vers un monument, montre un étal…), toujours face caméra en selfie, 15 à 25 mots",
              "broll": ["2 plans d'illustration EN ANGLAIS de cette scène, sans l'influenceur, personnes seulement au loin ou de dos"]}}]}}"""
    data = _ask(prompt)
    scenes = [x for x in (data.get("scenes") or []) if isinstance(x, dict) and x.get("setting")]
    if not scenes:
        raise RuntimeError("Le scénario du voyage n'a pas pu être écrit.")
    return {"costume": data.get("costume") or v.get("costume"), "scenes": scenes[:n_scenes]}


def check_anachronisms(v, screenplay):
    """Seconde lecture par un « historien » : corrige tout anachronisme dans les descriptions d'images."""
    prompt = f"""Tu es historien, spécialiste de {v['place']} en {v['era']}. Voici le scénario visuel d'une vidéo
qui se déroule à cette date précise. Relis CHAQUE description (costume, setting, action, broll) et corrige tout ce
qui n'existait pas encore ou plus à cette date et à cet endroit : véhicules, éclairage, objets, matériaux,
vêtements, aliments, bâtiments (pas encore construits, déjà détruits, ou dans un autre état), métiers, enseignes,
animaux. Remplace chaque élément douteux par un élément attesté de l'époque. Garde la même structure, le même
nombre de scènes, l'anglais pour les descriptions d'images.

Scénario :
{json.dumps(screenplay, ensure_ascii=False)}

Réponds UNIQUEMENT en JSON : {{"costume": "...", "scenes": [...même format...],
  "corrections": ["chaque correction faite, en français, très court"]}}"""
    data = _ask(prompt)
    scenes = [x for x in (data.get("scenes") or []) if isinstance(x, dict) and x.get("setting")]
    if len(scenes) != len(screenplay["scenes"]):
        return screenplay, []
    fixed = {"costume": data.get("costume") or screenplay["costume"],
             "scenes": [{k: (new.get(k) or old.get(k)) for k in SCENE_KEYS} for old, new in
                        zip(screenplay["scenes"], scenes)]}
    return fixed, [str(c) for c in (data.get("corrections") or [])][:20]


# ---------------------------------------------------------------- voyages : mini-film (principe de Film Studio)
def write_voyage_film(inf, v, fmt, seconds=None, minutes=None, topic="", text="", extra=""):
    """Découpage en plans d'un court film : l'influenceur est le personnage principal ET le narrateur (voix off,
    à la première personne). Chaque plan : texte dit pendant le plan + image de départ + mouvement."""
    who = "une jeune femme" if inf.get("gender") == "F" else "un jeune homme"
    p = inf["persona"]
    if fmt == "long":
        minutes = minutes or config.get("long_minutes")
        total, n = int(minutes * 145), max(12, min(70, round(minutes * 60 / 7)))
        dims = "16:9 horizontal"
    else:
        seconds = seconds or config.get("script_seconds")
        total, n = int(seconds * 2.4), max(4, min(10, round(seconds / 5)))
        dims = "9:16 vertical"
    base = (f"Texte de la voix off DÉJÀ ÉCRIT, à garder mot pour mot et à répartir dans l'ordre entre les plans :\n"
            f"{text[:12000]}" if text else
            f"Sujet : {topic or 'mon voyage à ' + v['place']}. Voix off d'environ {total} mots au total.")
    prompt = f"""Tu es scénariste, réalisateur ET historien. Écris le découpage d'un court film {dims} réaliste :
« voyage dans le temps » de {inf['name']} ({who} de {inf.get('age')} ans, influenceur virtuel fictif), téléporté(e)
à {v['place']}, en {v['era']}. {inf['name']} est le personnage principal et le NARRATEUR : la voix off est la
sienne, à la première personne, tutoiement du spectateur, au passé composé ou au présent, vivante et sensorielle.
Personnalité : {p.get('personality')}. Façon de parler : {p.get('speech_style')}.
{('Consignes supplémentaires : ' + extra) if extra else ''}
{base}

Environ {n} plans. Chaque plan dure le temps de sa phrase de voix off (8 à 20 mots, une ou deux phrases courtes).
Le film raconte une vraie petite histoire : arrivée, découverte de lieux réels de l'époque, une ou deux rencontres
(personnages de l'époque, fictifs ou historiques attestés à cette date), un moment fort, départ. Varie les plans :
plans larges de lieux, plans moyens de {inf['name']} en action, gros plans d'objets ou de gestes, personnages.
{inf['name']} apparaît dans environ la moitié des plans ; il/elle ne parle jamais face caméra (voix off seulement).
Une même personne n'apparaît JAMAIS deux fois dans une image (ni double, ni reflet) : pour chaque plan, indique dans
« people » le nombre exact de personnes visibles et la place de chacune.

EXIGENCE ABSOLUE : zéro anachronisme. Tout (bâtiments et leur état à cette date, véhicules, éclairage, objets,
outils, nourriture, vêtements, matériaux, animaux, enseignes) doit exister à {v['place']} en {v['era']}.
En cas de doute, ne le montre pas. Les descriptions d'images sont EN ANGLAIS, concrètes et visuelles.

Réponds UNIQUEMENT en JSON :
{{"title": "titre accrocheur", "caption": "légende de publication (2 phrases)", "hashtags": ["#..."],
  "costume": "tenue d'époque de {inf['name']}, EN ANGLAIS, précise (gardée tout le film)",
  "characters": [{{"name": "nom", "look": "apparence EN ANGLAIS : âge, visage, cheveux, vêtements d'époque"}}],
  "shots": [{{"narration": "voix off en français pendant ce plan",
             "influencer": true,
             "characters": ["noms des autres personnages visibles"],
             "people": "EN ANGLAIS, nombre EXACT de personnes visibles et place de chacune, ex. « exactly one person in the frame: {inf['name']}, standing on the right; the left side shows the open doorway » ou « exactly two people in the frame: {inf['name']} on the left, the baker on the right » ou « no people in the frame »",
             "image": "image de départ du plan EN ANGLAIS : cadrage, lieu exact, lumière, ce qu'on voit, 30 à 60 mots ; chaque personnage n'y est nommé qu'une fois",
             "motion": "mouvement EN ANGLAIS pendant le plan : geste des personnages et mouvement de caméra, 10 à 25 mots"}}]}}"""
    data = _ask(prompt)
    shots = [x for x in (data.get("shots") or []) if isinstance(x, dict) and x.get("narration") and x.get("image")]
    if len(shots) < 2:
        raise RuntimeError("Le découpage du film n'a pas pu être écrit.")
    data["shots"] = shots
    tags = data.get("hashtags") or []
    if isinstance(tags, str):
        tags = tags.split()
    if "#IA" not in tags:
        tags.append("#IA")
    data["hashtags"] = " ".join(t if t.startswith("#") else "#" + t for t in tags)
    data["characters"] = [c for c in (data.get("characters") or []) if isinstance(c, dict) and c.get("name")]
    return data


def check_film(v, film):
    """Relecture « historien » des descriptions d'images du film. La voix off n'est pas modifiée."""
    visual = {"costume": film.get("costume"), "characters": film.get("characters"),
              "shots": [{"image": s["image"], "motion": s.get("motion", "")} for s in film["shots"]]}
    prompt = f"""Tu es historien, spécialiste de {v['place']} en {v['era']}. Voici les descriptions d'images d'un
film qui se déroule à cette date précise. Corrige tout ce qui n'existait pas encore ou plus à cette date et à cet
endroit : véhicules, éclairage, objets, matériaux, vêtements, coiffures, aliments, bâtiments (pas encore construits,
déjà détruits, ou dans un autre état), métiers, enseignes, animaux. Remplace par des éléments attestés.
Garde exactement la même structure et le même nombre de plans, en anglais.

{json.dumps(visual, ensure_ascii=False)}

Réponds UNIQUEMENT en JSON : {{"costume": "...", "characters": [...], "shots": [{{"image": "...", "motion": "..."}}],
  "corrections": ["chaque correction, en français, très court"]}}"""
    data = _ask(prompt)
    shots = data.get("shots") or []
    if len(shots) != len(film["shots"]):
        return film, []
    out = dict(film)
    out["costume"] = data.get("costume") or film.get("costume")
    if isinstance(data.get("characters"), list) and len(data["characters"]) == len(film.get("characters") or []):
        out["characters"] = [{**a, **{k: b.get(k) or a.get(k) for k in ("name", "look")}}
                             for a, b in zip(film["characters"], data["characters"]) if isinstance(b, dict)]
    out["shots"] = [{**a, "image": (b or {}).get("image") or a["image"], "motion": (b or {}).get("motion") or a.get("motion", "")}
                    for a, b in zip(film["shots"], shots)]
    return out, [str(c) for c in (data.get("corrections") or [])][:30]


def suggest_topics(inf, n=5):
    data = _ask(f"""Propose {n} idées de vidéos courtes et virales pour {inf['name']}, influenceur virtuel du thème
« {inf['niche']} » (personnalité : {inf['persona'].get('personality')}). Réponds en JSON : {{"topics": ["..."]}}""")
    return data.get("topics", [])[:n]


# ---------------------------------------------------------------- vidéos longues (16:9)
def write_long_script(inf, topic, minutes=None, extra="", voyage=None):
    """Script long découpé en parties titrées (deviennent les chapitres YouTube)."""
    minutes = minutes or config.get("long_minutes")
    words = int(minutes * 145)
    n_sections = max(3, min(12, round(minutes * 1.2)))
    p = inf["persona"]
    prompt = f"""Tu écris une vidéo YouTube LONGUE (format horizontal) pour un influenceur VIRTUEL (personnage fictif)
qui parle face caméra.

Personnage : {inf['name']}, {inf['age']} ans, vit à {inf['city']}. Thème : {inf['niche']}.
Personnalité : {p.get('personality')}. Façon de parler : {p.get('speech_style')}.
Phrase signature (à placer à la toute fin) : « {p.get('catchphrase')} »
Sujet : {topic or 'choisis un sujet riche et utile dans son thème'}
{('Consignes supplémentaires : ' + extra) if extra else ''}
{voyage_context(voyage)}
Règles :
- Texte PARLÉ, français naturel, tutoiement, première personne. Environ {words} mots au total ({minutes} minutes).
- {n_sections} parties environ : une introduction avec une accroche forte et l'annonce du programme,
  des parties de fond concrètes (exemples, conseils, anecdotes), une conclusion avec un appel à commenter.
- Pas d'emoji, pas de didascalies, pas de listes à puces, pas de titres dans le texte parlé.
- Phrases courtes, faciles à prononcer. Nombres écrits en lettres.
- Aucune affirmation médicale, financière ou juridique dangereuse. Ne prétends jamais être une personne réelle.

Réponds UNIQUEMENT en JSON :
{{"title": "titre YouTube accrocheur (moins de 70 caractères)",
  "description": "description YouTube de 2 à 4 phrases",
  "hashtags": ["#..."],
  "sections": [{{"title": "titre court du chapitre", "text": "texte parlé de la partie",
                "broll": ["2 ou 3 descriptions EN ANGLAIS d'images d'illustration de cette partie (objets, lieux, scènes ; pas de texte à l'image ; pas l'influenceur ni de personnage en gros plan : des gens seulement au loin ou de dos)"]}}],
  "scene": "description EN ANGLAIS en une phrase de l'attitude pendant la vidéo"}}"""
    data = _ask(prompt)
    secs = [s for s in data.get("sections", []) if isinstance(s, dict) and s.get("text")]
    if not secs:
        raise RuntimeError("Le LLM n'a pas renvoyé de script long exploitable.")
    data["sections"] = secs
    data["hashtags"] = _tags(data.get("hashtags"))
    return data


def split_long_text(text, target_words=300, max_sections=15):
    """Découpe un texte collé en parties (paragraphes regroupés), sans en changer un mot."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    if len(paras) <= 1:
        paras = [p.strip() for p in text.strip().split("\n") if p.strip()] or [text.strip()]
    total = sum(len(p.split()) for p in paras)
    target = max(target_words, total // max_sections + 1)
    sections, cur, n = [], [], 0
    for p in paras:
        cur.append(p)
        n += len(p.split())
        if n >= target:
            sections.append("\n".join(cur))
            cur, n = [], 0
    if cur:
        sections.append("\n".join(cur))
    return sections


def describe_long_text(inf, sections, voyage=None):
    """Titre, description et titres de chapitres pour un texte fourni (le texte n'est pas modifié)."""
    extraits = "\n".join(f"Partie {i + 1} : {s[:400]}" for i, s in enumerate(sections))
    data = _ask(f"""Voici le texte d'une vidéo YouTube longue de {inf['name']} (influenceur virtuel, thème {inf['niche']}),
découpé en {len(sections)} parties (début de chaque partie) :
{extraits}
{voyage_context(voyage)}
Réponds UNIQUEMENT en JSON :
{{"title": "titre YouTube accrocheur (moins de 70 caractères)", "description": "description de 2 à 4 phrases",
  "hashtags": ["#..."], "section_titles": ["titre court de chaque partie, dans l'ordre ({len(sections)} titres)"],
  "broll": [["pour chaque partie, 2 ou 3 descriptions EN ANGLAIS d'images d'illustration (pas de texte à l'image ; pas de personnage en gros plan : des gens seulement au loin ou de dos)"]],
  "scene": "description EN ANGLAIS en une phrase de l'attitude pendant la vidéo"}}""")
    data["hashtags"] = _tags(data.get("hashtags"))
    return data


def _tags(tags):
    tags = tags or []
    if isinstance(tags, str):
        tags = tags.split()
    tags = [t if t.startswith("#") else "#" + t for t in tags]
    if "#IA" not in tags and "#AI" not in tags:
        tags.append("#IA")
    return " ".join(tags)
