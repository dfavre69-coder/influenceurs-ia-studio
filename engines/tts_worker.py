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


def run_design(job):
    model = load_model(job["model_design"])
    items = job["items"]
    lang = job.get("language", "French")
    batch = max(1, int(job.get("batch", 4)))
    total = len(items)
    done = 0
    i = 0
    while i < total:
        group = items[i:i + batch]
        progress(step="design", index=done + 1, total=total, batch=len(group))
        t0 = time.time()
        try:
            wavs, sr = model.generate_voice_design(
                text=[g["text"] for g in group], language=[lang] * len(group),
                instruct=[g["instruct"] for g in group], max_new_tokens=2048)
            for g, w in zip(group, wavs):
                save(g["out"], w, sr)
                done += 1
                progress(step="design_done", index=done, total=total, id=g["id"], out=g["out"],
                         seconds=round((time.time() - t0) / len(group), 1))
            i += len(group)
        except Exception as e:
            if len(group) > 1 and _is_oom(e):
                _free_cuda()
                batch = max(1, batch // 2)          # paquet trop gros pour la VRAM : on réduit
                progress(step="warning", message=f"Mémoire insuffisante : paquets de {batch} voix.")
                continue
            if len(group) > 1:
                batch = 1                            # autre erreur : on isole la voix fautive
                continue
            progress(step="design_error", index=done + 1, total=total, id=group[0]["id"], error=str(e))
            done += 1
            i += 1


def run_speak(job):
    import numpy as np
    model = load_model(job["model_base"])
    lang = job.get("language", "French")
    chunks = split_text(job["text"])
    key = (job["ref_audio"], os.path.getmtime(job["ref_audio"]))
    prompt = _prompts.get(key)
    if prompt is None:
        try:
            prompt = model.create_voice_clone_prompt(ref_audio=job["ref_audio"], ref_text=job["ref_text"])
            _prompts[key] = prompt
        except Exception:
            prompt = None
    kw = {"voice_clone_prompt": prompt} if prompt is not None else {"ref_audio": job["ref_audio"], "ref_text": job["ref_text"]}
    progress(step="speak", index=1, total=len(chunks))
    try:   # toutes les phrases en un seul passage
        wavs, sr = model.generate_voice_clone(text=chunks, language=[lang] * len(chunks), max_new_tokens=2048, **kw)
    except Exception as e:
        if not _is_oom(e) and len(chunks) == 1:
            raise
        _free_cuda()
        wavs = []
        for n, ch in enumerate(chunks, 1):
            progress(step="speak", index=n, total=len(chunks))
            w, sr = model.generate_voice_clone(text=ch, language=lang, max_new_tokens=2048, **kw)
            wavs.append(w[0])
    out = []
    for w in wavs:
        out.append(np.asarray(w, dtype="float32"))
        out.append(np.zeros(int(sr * 0.18), dtype="float32"))   # courte respiration entre phrases
    save(job["out"], np.concatenate(out[:-1]) if len(out) > 1 else out[0], sr)
    progress(step="speak_done", out=job["out"])


def handle(job):
    if job["mode"] == "design":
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
