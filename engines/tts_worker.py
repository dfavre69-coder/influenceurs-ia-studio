"""Service Qwen3-TTS — exécuté avec le Python de l'environnement qwen_env.

Usage : python tts_worker.py --serve
Le service reste chargé : il lit des travaux JSON (un par ligne) sur stdin et garde ses modèles
en mémoire entre deux travaux (plus de rechargement à chaque lot de voix ou à chaque vidéo).
Il s'arrête tout seul si l'application se ferme (stdin fermé).

Travaux :
  {"mode": "design", "items": [{id, instruct, text, out}], "batch": 4, ...}
      crée des voix par description, plusieurs à la fois (traitement par lots sur le GPU)
  {"mode": "speak", "ref_audio", "ref_text", "text", "out", ...}
      fait parler une voix ; toutes les phrases sont générées en un seul passage
Sorties sur stdout : « @@PROGRESS {json} », puis « @@DONE {json} » ou « @@FAILED {json} » à la fin de chaque travail.
"""
import json
import os
import re
import sys
import time
import traceback

_models = {}
_prompts = {}       # empreintes de voix (clonage) déjà calculées : réutilisées d'une vidéo à l'autre


def emit(tag, **kw):
    print(f"@@{tag} " + json.dumps(kw, ensure_ascii=False), flush=True)


def progress(**kw):
    emit("PROGRESS", **kw)


def load_model(name):
    if name in _models:
        return _models[name]
    import torch
    from qwen_tts import Qwen3TTSModel
    t0 = time.time()
    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    if device == "cpu":
        progress(step="warning", message="CUDA indisponible : Qwen3-TTS tourne sur le processeur (très lent).")
    dtype = torch.bfloat16 if device != "cpu" else torch.float32
    last = None
    for attn in ("flash_attention_2", "sdpa", None):
        try:
            kw = dict(device_map=device, dtype=dtype)
            if attn:
                kw["attn_implementation"] = attn
            m = Qwen3TTSModel.from_pretrained(name, **kw)
            _models[name] = m
            progress(step="loaded", model=name.split("/")[-1], seconds=round(time.time() - t0, 1),
                     device=device, attn=attn or "défaut")
            return m
        except Exception as e:  # flash-attn absent sous Windows, etc.
            last = e
    raise last


def split_text(text, max_len=220):
    parts = re.split(r"(?<=[\.\!\?…])\s+", text.strip())
    chunks, cur = [], ""
    for p in parts:
        if not p:
            continue
        if len(cur) + len(p) + 1 <= max_len:
            cur = (cur + " " + p).strip()
        else:
            if cur:
                chunks.append(cur)
            cur = p
    if cur:
        chunks.append(cur)
    return chunks or [text]


def save(path, wav, sr):
    import soundfile as sf
    os.makedirs(os.path.dirname(path), exist_ok=True)
    sf.write(path, wav, sr)


def _is_oom(e):
    return "out of memory" in str(e).lower() or "CUDA error" in str(e)


def _free_cuda():
    try:
        import torch
        torch.cuda.empty_cache()
    except Exception:
        pass


# ---------------------------------------------------------------- qualité des voix
_asr = None          # Whisper (via transformers, déjà installé avec qwen-tts) ; False si indisponible


def get_asr(model_name):
    global _asr
    if _asr is None:
        try:
            import torch
            from transformers import pipeline
            cuda = torch.cuda.is_available()
            t0 = time.time()
            _asr = pipeline("automatic-speech-recognition", model=model_name,
                            torch_dtype=torch.float16 if cuda else torch.float32, device=0 if cuda else -1)
            progress(step="loaded", model=model_name.split("/")[-1], seconds=round(time.time() - t0, 1),
                     device="cuda:0" if cuda else "cpu", attn="—")
        except Exception as e:
            _asr = False
            progress(step="warning", message=f"Whisper indisponible ({str(e)[:120]}) : note de qualité sans intelligibilité.")
    return _asr or None


def _to16k(wav, sr):
    import numpy as np
    wav = np.asarray(wav, dtype="float32")
    if sr == 16000:
        return wav
    n = int(len(wav) * 16000 / sr)
    return np.interp(np.linspace(0, len(wav) - 1, n), np.arange(len(wav)), wav).astype("float32")


def _norm_words(t):
    import unicodedata
    t = t.lower().replace("’", "'").replace("‘", "'")
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()
    t = re.sub(r"[^a-z0-9' ]+", " ", t)
    return [w for w in re.split(r"[\s']+", t) if w]


def wer(ref, hyp):
    r, h = _norm_words(ref), _norm_words(hyp)
    if not r:
        return 0.0
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = d[j]
            d[j] = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev = cur
    return d[len(h)] / len(r)


def transcribe(asr, wav, sr, language):
    lang = {"French": "french", "English": "english"}.get(language, language.lower())
    out = asr({"raw": _to16k(wav, sr), "sampling_rate": 16000}, generate_kwargs={"language": lang, "task": "transcribe"})
    return out.get("text", "")


def score_audio(wav, sr, text, asr=None, language="French"):
    """Note sur 100 : intelligibilité (Whisper), débit, saturation, bruit de fond."""
    import numpy as np
    wav = np.asarray(wav, dtype="float32")
    det = {}
    dur = max(len(wav) / sr, 0.1)
    score = 100.0
    # débit (mots par seconde de parole)
    words = max(1, len(_norm_words(text)))
    frame = int(sr * 0.02)
    n = max(1, len(wav) // frame)
    energy = np.array([float(np.mean(wav[k * frame:(k + 1) * frame] ** 2)) + 1e-10 for k in range(n)])
    voiced = energy > (np.max(energy) * 10 ** (-35 / 10))
    speech_s = max(0.1, voiced.sum() * 0.02)
    rate = words / speech_s
    det["debit"] = round(rate, 2)
    if rate < 1.9:
        score -= (1.9 - rate) * 35
    elif rate > 4.2:
        score -= (rate - 4.2) * 35
    # saturation
    clip = float(np.mean(np.abs(wav) > 0.99))
    det["saturation"] = round(clip * 100, 2)
    score -= min(20, clip * 2000)
    # bruit de fond : écart entre passages parlés et silences
    # (3 % les plus calmes : une phrase dite d'une traite n'a que de courtes pauses)
    snr = 10 * np.log10(np.percentile(energy, 90) / np.percentile(energy, 3))
    det["snr_db"] = round(float(snr), 1)
    if snr < 22:
        score -= min(12, (22 - snr) * 0.8)
    # silences anormalement longs (bégaiement, coupure)
    longest, cur = 0, 0
    for v in voiced:
        cur = 0 if v else cur + 1
        longest = max(longest, cur)
    det["silence_max_s"] = round(longest * 0.02, 2)
    if longest * 0.02 > 1.2:
        score -= min(15, (longest * 0.02 - 1.2) * 10)
    # intelligibilité
    if asr is not None:
        try:
            hyp = transcribe(asr, wav, sr, language)
            e = wer(text, hyp)
            det["intelligibilite"] = round(max(0.0, 1 - e) * 100)
            det["transcription"] = hyp.strip()[:200]
            score -= min(70, e * 160)
        except Exception as ex:
            det["asr_erreur"] = str(ex)[:120]
    return max(0.0, min(100.0, score)), det


def polish(wav, sr):
    """Voix de référence : silences de début/fin coupés, volume ramené à -1 dBFS (meilleur clonage)."""
    import numpy as np
    wav = np.asarray(wav, dtype="float32")
    frame = int(sr * 0.02)
    n = max(1, len(wav) // frame)
    energy = np.array([float(np.mean(wav[k * frame:(k + 1) * frame] ** 2)) + 1e-10 for k in range(n)])
    idx = np.where(energy > np.max(energy) * 10 ** (-40 / 10))[0]
    if len(idx):
        a = max(0, (idx[0] - 5) * frame)
        b = min(len(wav), (idx[-1] + 10) * frame)
        wav = wav[a:b]
    peak = float(np.max(np.abs(wav))) or 1.0
    return (wav * (0.89 / peak)).astype("float32")


def run_design(job):
    """Crée chaque voix en plusieurs candidates, les note et garde la meilleure (nettoyée)."""
    model = load_model(job["model_design"])
    lang = job.get("language", "French")
    n_cand = max(1, int(job.get("candidates", 3)))
    asr = get_asr(job["asr_model"]) if job.get("asr_model") else None
    items = job["items"]
    total = len(items)
    batch = max(1, int(job.get("batch", 4)))
    # chaque voix est demandée n_cand fois : le tirage aléatoire du modèle donne des voix différentes
    jobs_ = [(k, g) for g in items for k in range(n_cand)]
    results = {g["id"]: [] for g in items}
    done_ids = set()
    i = 0
    t0 = time.time()
    while i < len(jobs_):
        group = jobs_[i:i + batch * n_cand] if batch * n_cand > 1 else jobs_[i:i + 1]
        progress(step="design", index=len(done_ids) + 1, total=total, batch=len({g["id"] for _, g in group}),
                 candidates=n_cand)
        try:
            wavs, sr = model.generate_voice_design(
                text=[g["text"] for _, g in group], language=[lang] * len(group),
                instruct=[g["instruct"] for _, g in group], max_new_tokens=2048)
        except Exception as e:
            if len(group) > 1 and _is_oom(e):
                _free_cuda()
                batch = max(1, batch // 2) if batch > 1 else batch
                if batch == 1 and len(group) <= n_cand:
                    n_cand = max(1, n_cand - 1)      # dernier recours : moins de candidates
                progress(step="warning", message="Mémoire insuffisante : paquets réduits.")
                jobs_ = jobs_[:i] + [(k, g) for k, g in jobs_[i:] if k < n_cand]
                continue
            for _, g in group:
                if g["id"] not in done_ids and not results[g["id"]]:
                    progress(step="design_error", index=len(done_ids) + 1, total=total, id=g["id"], error=str(e))
                    done_ids.add(g["id"])
            i += len(group)
            continue
        for (_, g), w in zip(group, wavs):
            sc, det = score_audio(w, sr, g["text"], asr, lang)
            results[g["id"]].append((sc, det, w))
        i += len(group)
        # voix dont toutes les candidates sont prêtes : on garde la meilleure
        for g in items:
            if g["id"] in done_ids or len(results[g["id"]]) < n_cand:
                continue
            best = max(results[g["id"]], key=lambda r: r[0])
            save(g["out"], polish(best[2], sr), sr)
            done_ids.add(g["id"])
            progress(step="design_done", index=len(done_ids), total=total, id=g["id"], out=g["out"],
                     score=round(best[0]), details=best[1], scores=[round(r[0]) for r in results[g["id"]]],
                     seconds=round((time.time() - t0) / max(1, len(done_ids)), 1))
            results[g["id"]] = []


def run_speak(job):
    """Fait parler une voix. job["sections"] (facultatif) : liste de parties ; leurs instants de début
    sont renvoyés (chapitres des vidéos longues). Les phrases sont générées par paquets sur le GPU."""
    import numpy as np
    model = load_model(job["model_base"])
    lang = job.get("language", "French")
    sections = job.get("sections") or [job["text"]]
    key = (job["ref_audio"], os.path.getmtime(job["ref_audio"]))
    prompt = _prompts.get(key)
    if prompt is None:
        try:
            prompt = model.create_voice_clone_prompt(ref_audio=job["ref_audio"], ref_text=job["ref_text"])
            _prompts[key] = prompt
        except Exception:
            prompt = None
    kw = {"voice_clone_prompt": prompt} if prompt is not None else {"ref_audio": job["ref_audio"], "ref_text": job["ref_text"]}

    # (n° de partie, phrase) pour tout le texte
    chunks = [(si, ch) for si, sec in enumerate(sections) for ch in split_text(sec)]
    total = len(chunks)
    batch = max(1, int(job.get("batch", 8)))
    wavs, sr = [None] * total, 24000
    i = 0
    while i < total:
        group = chunks[i:i + batch]
        progress(step="speak", index=i + 1, total=total)
        try:
            out, sr = model.generate_voice_clone(text=[c[1] for c in group], language=[lang] * len(group),
                                                 max_new_tokens=2048, **kw)
            for k, w in enumerate(out):
                wavs[i + k] = np.asarray(w, dtype="float32")
            i += len(group)
        except Exception as e:
            if len(group) > 1 and _is_oom(e):
                _free_cuda()
                batch = max(1, batch // 2)
                continue
            raise

    # vérification : chaque phrase est réécoutée par Whisper ; les phrases mal prononcées sont refaites
    asr = get_asr(job["asr_model"]) if job.get("verify") and job.get("asr_model") else None
    if asr is not None:
        best = {}
        for k, (_, text) in enumerate(chunks):
            try:
                best[k] = wer(text, transcribe(asr, wavs[k], sr, lang))
            except Exception:
                best[k] = 0.0
        for attempt in (1, 2):
            bad = [k for k, e in best.items() if e > job.get("max_wer", 0.2)]
            if not bad:
                break
            progress(step="verify", redo=len(bad), total=total, attempt=attempt)
            try:
                out, sr = model.generate_voice_clone(text=[chunks[k][1] for k in bad], language=[lang] * len(bad),
                                                     max_new_tokens=2048, **kw)
            except Exception:
                break
            for k, w in zip(bad, out):
                e = wer(chunks[k][1], transcribe(asr, w, sr, lang))
                if e < best[k]:
                    best[k], wavs[k] = e, np.asarray(w, dtype="float32")
        progress(step="verified", worst=round(max(best.values()) if best else 0, 2),
                 redone=sum(1 for e in best.values() if e > 0))

    pause = np.zeros(int(sr * 0.18), dtype="float32")          # respiration entre phrases
    gap = np.zeros(int(sr * 0.6), dtype="float32")             # silence entre deux parties
    parts, starts, pos, prev = [], [], 0, None
    for (si, _), w in zip(chunks, wavs):
        if prev is not None:
            sil = gap if si != prev else pause
            parts.append(sil)
            pos += len(sil)
        if si != prev:
            starts.append(round(pos / sr, 2))
        parts.append(w)
        pos += len(w)
        prev = si
    save(job["out"], np.concatenate(parts), sr)
    progress(step="speak_done", out=job["out"], section_starts=starts, duration=round(pos / sr, 2))


# ---------------------------------------------------------------- clonage d'une voix existante
CLONE_TEST = ("Salut, c'est un petit test de ma voix. Aujourd'hui je te parle de mes découvertes du moment, "
              "et tu me dis tout en commentaire !")


def best_window(wav, sr, min_s=8.0, max_s=15.0):
    """Choisit le passage de 8 à 15 s le plus parlé, coupé dans des pauses (référence de clonage idéale)."""
    import numpy as np
    total = len(wav) / sr
    if total <= max_s:
        return 0, len(wav)
    frame = int(sr * 0.02)
    n = len(wav) // frame
    energy = np.array([float(np.mean(wav[k * frame:(k + 1) * frame] ** 2)) + 1e-10 for k in range(n)])
    voiced = energy > np.max(energy) * 10 ** (-35 / 10)
    pauses, run = [0], 0                     # milieux des pauses d'au moins 0,25 s (en trames)
    for k, v in enumerate(voiced):
        if not v:
            run += 1
        else:
            if run >= 12:
                pauses.append(k - run // 2)
            run = 0
    pauses.append(n)
    best, best_score = (0, int(max_s / 0.02)), -1
    for a in pauses:
        for b in pauses:
            d = (b - a) * 0.02
            if min_s <= d <= max_s:
                sc = voiced[a:b].mean() + d / 100          # le plus parlé, à peine favorisé s'il est plus long
                if sc > best_score:
                    best, best_score = (a, b), sc
    if best_score < 0:                       # aucune pause exploitable : coupe franche au début
        return 0, int(max_s * sr)
    return best[0] * frame, best[1] * frame


def run_prepare_clone(job):
    """Prépare une voix clonée : meilleur passage, nettoyage, transcription Whisper, phrase test notée."""
    import numpy as np
    import soundfile as sf
    lang = job.get("language", "French")
    wav, sr = sf.read(job["source"], dtype="float32", always_2d=False)
    if wav.ndim > 1:
        wav = wav.mean(axis=1)
    text = (job.get("text") or "").strip()
    a, b = (0, len(wav)) if text else best_window(wav, sr)   # texte fourni : on garde l'extrait entier
    if text and len(wav) / sr > 25:
        progress(step="warning", message="Extrait de plus de 25 s avec texte fourni : le clonage sera plus lent ; "
                                         "un extrait de 8 à 15 s suffit.")
    ref = polish(wav[a:b], sr)
    progress(step="clone", stage="ref", seconds=round(len(ref) / sr, 1))
    asr = get_asr(job["asr_model"]) if job.get("asr_model") else None
    if not text:
        if asr is None:
            raise RuntimeError("Whisper indisponible : colle le texte exact prononcé dans l'extrait.")
        text = transcribe(asr, ref, sr, lang).strip()
        if len(text.split()) < 4:
            raise RuntimeError("Whisper n'a presque rien compris dans cet extrait : choisis un passage plus net, "
                               "sans musique, ou colle le texte exact.")
    save(job["out"], ref, sr)
    # qualité de l'extrait lui-même (bruit, saturation)
    ref_score, ref_det = score_audio(ref, sr, text, None, lang)
    # phrase test avec la voix clonée : c'est elle qui juge le clonage
    progress(step="clone", stage="test")
    model = load_model(job["model_base"])
    prompt = model.create_voice_clone_prompt(ref_audio=job["out"], ref_text=text)
    _prompts[(job["out"], os.path.getmtime(job["out"]))] = prompt
    wavs, sr2 = model.generate_voice_clone(text=[CLONE_TEST], language=[lang], voice_clone_prompt=prompt,
                                           max_new_tokens=2048)
    save(job["test_out"], np.asarray(wavs[0], dtype="float32"), sr2)
    sc, det = score_audio(wavs[0], sr2, CLONE_TEST, asr, lang)
    det["extrait_snr_db"] = ref_det.get("snr_db")
    det["extrait_saturation"] = ref_det.get("saturation")
    progress(step="clone_done", out=job["out"], test_out=job["test_out"], text=text, score=round(sc),
             details=det, ref_seconds=round(len(ref) / sr, 1), ref_score=round(ref_score))


def handle(job):
    if job["mode"] == "prepare_clone":
        run_prepare_clone(job)
    elif job["mode"] == "design":
        run_design(job)
    elif job["mode"] == "speak":
        run_speak(job)
    elif job["mode"] == "ping":
        pass
    else:
        raise ValueError("mode inconnu : " + job["mode"])


def serve():
    emit("READY")
    for line in sys.stdin:          # stdin fermé (appli fermée) -> fin de boucle -> le processus s'arrête
        line = line.strip()
        if not line:
            continue
        try:
            handle(json.loads(line))
            emit("DONE")
        except Exception as e:
            emit("FAILED", error=str(e), trace=traceback.format_exc()[-2000:])
    os._exit(0)


def main():
    if "--serve" in sys.argv:
        serve()
        return
    # ancien mode : un seul travail depuis un fichier
    with open(sys.argv[1], "r", encoding="utf-8") as f:
        job = json.load(f)
    try:
        handle(job)
    except Exception as e:
        emit("FAILED", error=str(e), trace=traceback.format_exc())
        sys.exit(1)


if __name__ == "__main__":
    main()
