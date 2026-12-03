"""Montage ffmpeg : découpage de l'audio, assemblage, sous-titres, mention IA."""
import os
import re
import subprocess

from . import config

W, H = 1080, 1920
_NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def _run(args, cwd=None):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", creationflags=_NOWIN)
    if p.returncode != 0:
        raise RuntimeError("ffmpeg : " + p.stderr[-1200:])
    return p


def duration(path):
    p = _run([config.ffprobe_bin(), "-v", "error", "-show_entries", "format=duration",
              "-of", "default=nw=1:nk=1", path])
    return float(p.stdout.strip() or 0)


def split_audio(path, max_seconds, out_dir):
    """Découpe l'audio en segments ≤ max_seconds, de préférence dans les silences."""
    total = duration(path)
    if total <= max_seconds + 0.5:
        return [(path, total)]
    p = subprocess.run([config.ffmpeg_bin(), "-i", path, "-af", "silencedetect=noise=-35dB:d=0.15", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=_NOWIN)
    starts = [float(x) for x in re.findall(r"silence_start: ([\d\.]+)", p.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d\.]+)", p.stderr)]
    mids = [(s + e) / 2 for s, e in zip(starts, ends)]
    cuts, last = [], 0.0
    while total - last > max_seconds:
        cands = [m for m in mids if last + max_seconds * 0.5 < m <= last + max_seconds]
        cut = max(cands) if cands else last + max_seconds
        cuts.append(cut)
        last = cut
    bounds = [0.0] + cuts + [total]
    segs = []
    for i in range(len(bounds) - 1):
        out = os.path.join(out_dir, f"seg_{i:02d}.wav")
        _run([config.ffmpeg_bin(), "-y", "-i", path, "-ss", f"{bounds[i]:.3f}", "-to", f"{bounds[i+1]:.3f}",
              "-ar", "24000", "-ac", "1", out])
        segs.append((out, bounds[i + 1] - bounds[i]))
    return segs


def preview_clip(image, seconds, out):
    """Sans workflow de parole : portrait animé (zoom lent) — sert d'aperçu."""
    frames = int(seconds * 25) + 1
    vf = (f"scale={W*2}:{H*2}:force_original_aspect_ratio=increase,crop={W*2}:{H*2},"
          f"zoompan=z='min(zoom+0.0006,1.08)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={W}x{H}:fps=25")
    _run([config.ffmpeg_bin(), "-y", "-loop", "1", "-i", image, "-vf", vf, "-t", f"{seconds:.3f}",
          "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", out])
    return out


def _ts(t):
    h, r = divmod(max(t, 0), 3600)
    m, s = divmod(r, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def make_ass(script, total, path, label):
    """Sous-titres façon Shorts (2 à 4 mots à la fois) + mention IA permanente."""
    words = script.split()
    groups, cur = [], []
    for w in words:
        cur.append(w)
        if len(cur) >= 3 or re.search(r"[\.\!\?,;:…]$", w):
            groups.append(" ".join(cur))
            cur = []
    if cur:
        groups.append(" ".join(cur))
    weights = [max(len(g), 4) for g in groups]
    tot_w = sum(weights) or 1
    t = 0.0
    lines = []
    if config.get("subtitles"):
        for g, wgt in zip(groups, weights):
            d = total * wgt / tot_w
            txt = g.replace("{", "(").replace("}", ")")
            lines.append(f"Dialogue: 0,{_ts(t)},{_ts(t + d)},Sub,,0,0,0,,{txt}")
            t += d
    if label:
        lines.append(f"Dialogue: 1,{_ts(0)},{_ts(total + 1)},Label,,0,0,0,,{label}")
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,Arial,78,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,5,2,2,80,80,520,1
Style: Label,Arial,34,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,0,0,0,0,100,100,0,0,3,2,0,8,40,40,70,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    with open(path, "w", encoding="utf-8-sig") as f:
        f.write(header + "\n".join(lines) + "\n")
    return path


_nvenc = None


def _encoder_args():
    """Encodeur matériel NVIDIA (NVENC) s'il est disponible : bien plus rapide, et il n'utilise pas
    les cœurs de calcul de la carte graphique (pas de conflit avec ComfyUI ni Qwen3-TTS)."""
    global _nvenc
    if _nvenc is None:
        try:
            p = subprocess.run([config.ffmpeg_bin(), "-hide_banner", "-encoders"], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", creationflags=_NOWIN)
            _nvenc = "h264_nvenc" in p.stdout
        except Exception:
            _nvenc = False
    if _nvenc:
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "20", "-b:v", "0", "-maxrate", "12M",
                "-bufsize", "24M", "-profile:v", "high", "-pix_fmt", "yuv420p", "-r", "25", "-g", "50"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-maxrate", "12M", "-bufsize", "24M",
            "-profile:v", "high", "-pix_fmt", "yuv420p", "-r", "25", "-g", "50"]


def assemble(clips, audio, script, out):
    """Un seul encodage : clips mis au format 1080×1920, enchaînés, voix propre, sous-titres et mention IA."""
    global _nvenc
    work = os.path.dirname(out)
    total = duration(audio)
    label = config.get("ai_label_text") if config.get("ai_label") else ""
    make_ass(script, total, os.path.join(work, "subs.ass"), label)
    args = [config.ffmpeg_bin(), "-y"]
    for c in clips:
        args += ["-i", os.path.abspath(c)]
    args += ["-i", os.path.abspath(audio)]
    norm = "".join(f"[{i}:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps=25,setsar=1[v{i}];"
                   for i in range(len(clips)))
    chain = "".join(f"[v{i}]" for i in range(len(clips))) + f"concat=n={len(clips)}:v=1:a=0,tpad=stop_mode=clone:stop_duration=3"
    if config.get("subtitles") or label:
        chain += ",subtitles=subs.ass"     # chemin relatif (cwd = dossier de travail) : pas d'échappement de « C:\ »
    fc = norm + chain + "[vout]"
    tail = ["-filter_complex", fc, "-map", "[vout]", "-map", f"{len(clips)}:a",
            "-af", "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000",
            # loudnorm sort en 96/192 kHz : on revient à 48 kHz stéréo, format exigé par les réseaux sociaux
            "-ar", "48000", "-ac", "2", "-c:a", "aac", "-b:a", "192k",
            "-shortest", "-movflags", "+faststart", os.path.basename(out)]
    try:
        _run(args + _encoder_args() + tail, cwd=work)
    except RuntimeError:
        if not _nvenc:
            raise
        _nvenc = False                      # NVENC refusé (pilote, session pleine…) : repli logiciel
        _run(args + _encoder_args() + tail, cwd=work)
    return out
