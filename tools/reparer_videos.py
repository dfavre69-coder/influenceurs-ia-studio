r"""Répare les vidéos déjà produites (son en 96 kHz mono refusé par Instagram, TikTok, Facebook…).

Usage : .venv\Scripts\python.exe tools\reparer_videos.py
Le son est réencodé en 48 kHz stéréo ; l'image est recopiée telle quelle (rapide, sans perte).
"""
import glob
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core import config  # noqa: E402

ff, fp = config.ffmpeg_bin(), config.ffprobe_bin()
n = 0
for path in glob.glob(os.path.join(config.MEDIA, "inf_*", "post_*", "*.mp4")):
    name = os.path.basename(path)
    if name.startswith(("clip_", "apercu", "joined")):
        continue
    info = json.loads(subprocess.run([fp, "-v", "error", "-select_streams", "a:0", "-show_entries",
                                      "stream=sample_rate,channels", "-of", "json", path],
                                     capture_output=True, text=True).stdout or "{}")
    st = (info.get("streams") or [{}])[0]
    if st.get("sample_rate") == "48000" and st.get("channels") == 2:
        continue
    tmp = path + ".tmp.mp4"
    r = subprocess.run([ff, "-y", "-i", path, "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                        "-ac", "2", "-movflags", "+faststart", tmp], capture_output=True, text=True)
    if r.returncode == 0:
        os.replace(tmp, path)
        n += 1
        print("réparée :", os.path.relpath(path, config.MEDIA))
    else:
        print("ÉCHEC :", path, r.stderr[-300:])
print(f"{n} vidéo(s) réparée(s).")
