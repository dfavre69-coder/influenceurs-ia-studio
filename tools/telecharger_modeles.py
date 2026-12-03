"""Télécharge dans ComfyUI les modèles du workflow portrait (Z-Image Turbo).

Usage : python tools/telecharger_modeles.py "D:\\ai\\ComfyUI"
(Les modèles du workflow « parler » — LTX-2.3 ou InfiniteTalk — se téléchargent depuis
le modèle de workflow officiel de ComfyUI, qui propose le téléchargement à l'ouverture.)
"""
import os
import sys

import requests

BASE = "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/"
FILES = [
    ("diffusion_models/z_image_turbo_bf16.safetensors", "models/diffusion_models"),
    ("text_encoders/qwen_3_4b.safetensors", "models/text_encoders"),
    ("vae/ae.safetensors", "models/vae"),
]


def fetch(src, dest):
    if os.path.exists(dest) and os.path.getsize(dest) > 1_000_000:
        print("déjà présent :", dest)
        return
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    with requests.get(BASE + src, stream=True, timeout=60) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length", 0))
        done = 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(8 << 20):
                f.write(chunk)
                done += len(chunk)
                if total:
                    print(f"\r{os.path.basename(dest)} : {done * 100 // total} %", end="", flush=True)
    os.replace(tmp, dest)
    print()


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    comfy = sys.argv[1]
    if not os.path.exists(os.path.join(comfy, "main.py")):
        print("Dossier ComfyUI invalide (main.py introuvable) :", comfy)
        sys.exit(1)
    for src, sub in FILES:
        fetch(src, os.path.join(comfy, sub, os.path.basename(src)))
    print("Modèles Z-Image Turbo prêts.")


if __name__ == "__main__":
    main()
