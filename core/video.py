"""Montage ffmpeg : découpage de l'audio, assemblage, sous-titres, mention IA."""
import os
import re
import subprocess

from . import config

W, H = 1080, 1920
SIZES = {"short": (1080, 1920), "long": (1920, 1080)}
_NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def _run(args, cwd=None, timeout=4 * 3600):
    """ffmpeg sans jamais attendre de saisie au clavier (-nostdin, stdin fermé) et avec un délai maximal."""
    if args and "ffmpeg" in os.path.basename(str(args[0])).lower() and "-nostdin" not in args:
        args = [args[0], "-nostdin"] + list(args[1:])
    try:
        p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, creationflags=_NOWIN, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"ffmpeg bloqué depuis plus de {timeout // 60} min : arrêté.")
    if p.returncode != 0:
        raise RuntimeError("ffmpeg : " + p.stderr[-1200:])
    return p


def duration(path):
    p = _run([config.ffprobe_bin(), "-v", "error", "-show_entries", "format=duration",
              "-of", "default=nw=1:nk=1", path], timeout=120)
    return float(p.stdout.strip() or 0)


def split_audio(path, max_seconds, out_dir):
    """Découpe l'audio en segments ≤ max_seconds, de préférence dans les silences."""
    total = duration(path)
    if total <= max_seconds + 0.5:
        return [(path, total)]
    p = subprocess.run([config.ffmpeg_bin(), "-nostdin", "-i", path, "-af", "silencedetect=noise=-35dB:d=0.15", "-f",
                        "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       stdin=subprocess.DEVNULL, creationflags=_NOWIN, timeout=1800)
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


def preview_clip(image, seconds, out, fmt="short"):
    """Sans workflow de parole : portrait animé (zoom lent) — sert d'aperçu."""
    w, h = SIZES[fmt]
    frames = int(seconds * 25) + 1
    vf = (f"scale={w*2}:{h*2}:force_original_aspect_ratio=increase,crop={w*2}:{h*2},"
          f"zoompan=z='min(zoom+0.0006,1.08)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={w}x{h}:fps=25")
    _run([config.ffmpeg_bin(), "-y", "-loop", "1", "-i", image, "-vf", vf, "-t", f"{seconds:.3f}",
          "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-an", out])
    return out


def _ts(t):
    h, r = divmod(max(t, 0), 3600)
    m, s = divmod(r, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _srt_ts(t):
    t = max(t, 0)
    h, r = divmod(t, 3600)
    m, s = divmod(r, 60)
    return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{int(round((s - int(s)) * 1000)) % 1000:03d}"


def _group(text, max_words):
    groups, cur = [], []
    for w in text.split():
        cur.append(w)
        if len(cur) >= max_words or re.search(r"[\.\!\?…]$", w) or (len(cur) >= 3 and re.search(r"[,;:]$", w)):
            groups.append(" ".join(cur))
            cur = []
    if cur:
        groups.append(" ".join(cur))
    return groups


def timeline(sections, starts, total, max_words):
    """Répartit le texte de chaque partie entre son début (mesuré à la synthèse) et le début suivant."""
    starts = list(starts or [0.0])[:len(sections)] + [0.0] * max(0, len(sections) - len(starts or [0.0]))
    out = []
    for i, sec in enumerate(sections):
        a = starts[i]
        b = starts[i + 1] - 0.6 if i + 1 < len(sections) else total
        groups = _group(sec, max_words)
        weights = [max(len(g), 4) for g in groups]
        tot = sum(weights) or 1
        t = a
        for g, wgt in zip(groups, weights):
            d = (b - a) * wgt / tot
            out.append((t, t + d, g))
            t += d
    return out


def write_srt(sections, starts, total, path):
    with open(path, "w", encoding="utf-8") as f:
        for n, (a, b, g) in enumerate(timeline(sections, starts, total, 10), 1):
            f.write(f"{n}\n{_srt_ts(a)} --> {_srt_ts(b)}\n{g}\n\n")
    return path


def make_ass(sections, starts, total, path, label, fmt="short", burn=True):
    """Sous-titres incrustés (courts pour les Shorts, plus longs en 16:9) + mention IA permanente."""
    w, h = SIZES[fmt]
    lines = []
    if burn:
        for a, b, g in timeline(sections, starts, total, 3 if fmt == "short" else 9):
            txt = g.replace("{", "(").replace("}", ")")
            lines.append(f"Dialogue: 0,{_ts(a)},{_ts(b)},Sub,,0,0,0,,{txt}")
    if label:
        lines.append(f"Dialogue: 1,{_ts(0)},{_ts(total + 1)},Label,,0,0,0,,{label}")
    if fmt == "short":
        sub = "Style: Sub,Arial,78,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,5,2,2,80,80,520,1"
        lab = "Style: Label,Arial,34,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,0,0,0,0,100,100,0,0,3,2,0,8,40,40,70,1"
    else:
        sub = "Style: Sub,Arial,54,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,2,160,160,70,1"
        lab = "Style: Label,Arial,28,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,0,0,0,0,100,100,0,0,3,2,0,9,30,30,30,1"
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{sub}
{lab}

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
            p = subprocess.run([config.ffmpeg_bin(), "-nostdin", "-hide_banner", "-encoders"], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                               creationflags=_NOWIN, timeout=60)
            _nvenc = "h264_nvenc" in p.stdout
        except Exception:
            _nvenc = False
    if _nvenc:
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "20", "-b:v", "0", "-maxrate", "12M",
                "-bufsize", "24M", "-profile:v", "high", "-pix_fmt", "yuv420p", "-r", "25", "-g", "50"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-maxrate", "12M", "-bufsize", "24M",
            "-profile:v", "high", "-pix_fmt", "yuv420p", "-r", "25", "-g", "50"]


def assemble(clips, audio, sections, starts, out, fmt="short", durations=None):
    """Un seul encodage : clips mis au format (1080×1920 ou 1920×1080), enchaînés, voix propre,
    sous-titres, mention IA ; un fichier .srt est écrit à côté de la vidéo."""
    global _nvenc
    w, h = SIZES[fmt]
    if isinstance(sections, str):
        sections = [sections]
    work = os.path.dirname(out)
    total = duration(audio)
    label = config.get("ai_label_text") if config.get("ai_label") else ""
    burn = config.get("subtitles") if fmt == "short" else config.get("long_subtitles")
    make_ass(sections, starts, total, os.path.join(work, "subs.ass"), label, fmt, burn)
    write_srt(sections, starts, total, os.path.splitext(out)[0] + ".srt")
    args = [config.ffmpeg_bin(), "-y"]
    for c in clips:
        args += ["-i", os.path.abspath(c)]
    args += ["-i", os.path.abspath(audio)]
    norm = ""
    for i in range(len(clips)):
        zoom = fmt == "long" and config.get("long_jumpcut_zoom") and i % 2 == 1
        if zoom:   # raccord : léger zoom avant sur un segment sur deux (montage façon YouTube)
            z = 1.1
            norm += (f"[{i}:v]scale={int(w * z)}:{int(h * z)}:force_original_aspect_ratio=increase,"
                     f"crop={w}:{h}:(iw-{w})/2:(ih-{h})/3,fps=25,setsar=1[v{i}];")
        else:
            norm += f"[{i}:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps=25,setsar=1[v{i}];"
        if durations and i < len(durations) and durations[i]:
            # chaque morceau est recalé à la durée exacte de son audio : pas de dérive des lèvres sur la voix
            norm = norm[:-len(f"[v{i}];")] + (f",tpad=stop_mode=clone:stop_duration=2,trim=duration={durations[i]:.3f},"
                                              f"setpts=PTS-STARTPTS[v{i}];")
    chain = "".join(f"[v{i}]" for i in range(len(clips))) + f"concat=n={len(clips)}:v=1:a=0,tpad=stop_mode=clone:stop_duration=3"
    if burn or label:
        chain += ",subtitles=subs.ass"     # chemin relatif (cwd = dossier de travail) : pas d'échappement de « C:\\ »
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


def to_wav(src, out, sr=24000):
    """N'importe quel fichier audio ou vidéo -> WAV mono (extrait à cloner)."""
    _run([config.ffmpeg_bin(), "-y", "-i", src, "-vn", "-ac", "1", "-ar", str(sr), "-c:a", "pcm_s16le", out])
    return out


def silence(seconds, out, sr=24000):
    _run([config.ffmpeg_bin(), "-y", "-f", "lavfi", "-i", f"anullsrc=r={sr}:cl=mono", "-t", f"{seconds:.3f}",
          "-c:a", "pcm_s16le", out])
    return out


def photo_motion(image, seconds, out, w, h):
    """Clip de base « photo » : zoom très lent (1 → 1,04) avec une légère dérive, 25 i/s. Le visage reste
    grand et net pour LatentSync ; l'aller-retour (pingpong) rend la boucle continue."""
    frames = max(2, int(seconds * 25) + 1)
    step = 0.04 / frames
    vf = (f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2},"
          f"zoompan=z='min(1.0+{step:.6f}*on,1.04)':d={frames}"
          f":x='iw/2-(iw/zoom/2)+sin(on/{frames}*3.1416)*iw*0.006':y='ih/2-(ih/zoom/2)':s={w}x{h}:fps=25")
    _run([config.ffmpeg_bin(), "-y", "-loop", "1", "-i", image, "-vf", vf, "-t", f"{seconds:.3f}",
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", "-an", out])
    return out


def pingpong(src, out):
    """Clip de base joué à l'endroit puis à l'envers : boucle sans saut, de durée illimitée."""
    _run([config.ffmpeg_bin(), "-y", "-i", src, "-filter_complex",
          "[0:v]fps=25,setsar=1,split[a][b];[b]reverse[r];[a][r]concat=n=2:v=1:a=0[v]", "-map", "[v]", "-an",
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", out])
    return out


def loop_cut(src, offset, seconds, out):
    """Extrait `seconds` secondes de la boucle `src` à partir de `offset` (continuité d'une tranche à l'autre)."""
    _run([config.ffmpeg_bin(), "-y", "-stream_loop", "-1", "-i", src, "-ss", f"{offset:.3f}", "-t", f"{seconds:.3f}",
          "-an", "-r", "25", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", out])
    return out


def still_clip(image, seconds, out, fmt="long", variant=0):
    """Plan d'illustration : lent zoom avant ou arrière, légèrement décentré selon la variante."""
    w, h = SIZES[fmt]
    frames = max(2, int(seconds * 25) + 1)
    step = 0.10 / frames
    z = f"min(1.0+{step:.6f}*on,1.10)" if variant % 2 == 0 else f"max(1.10-{step:.6f}*on,1.0)"
    x = ["iw/2-(iw/zoom/2)", "iw*0.45-(iw/zoom/2)", "iw*0.55-(iw/zoom/2)"][variant % 3]
    vf = (f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2},"
          f"zoompan=z='{z}':d={frames}:x='{x}':y='ih/2-(ih/zoom/2)':s={w}x{h}:fps=25")
    _run([config.ffmpeg_bin(), "-y", "-loop", "1", "-i", image, "-vf", vf, "-t", f"{seconds:.3f}",
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-an", out])
    return out
