"""Voyages dans le temps : l'influenceur se filme dans un décor historique ultra réaliste.

Le portrait de l'influenceur est retouché par FLUX.2 Klein (édition avec image de référence) : même visage,
costume d'époque, décor historique. Cette image sert ensuite de point de départ à l'animation.
Klein 4B (par défaut) : licence Apache 2.0, usage commercial autorisé. Klein 9B : meilleur rendu mais licence
FLUX non commerciale (vidéos monétisées exclues).
"""
import json
import os
import random
import time

from . import comfy, config, labial

# clé : (libellé, époque, lieu, décor EN ANGLAIS, costume EN ANGLAIS)
PRESETS = {
    "rome80": ("Rome antique", "80 apr. J.-C.", "Rome, près du Colisée tout juste inauguré",
               "ancient Rome in 80 AD, the newly built Colosseum with fresh travertine stone, busy street with "
               "Roman citizens in togas, market stalls, warm Mediterranean light",
               "an ancient Roman tunic and draped wool cloak, leather sandals"),
    "gizeh": ("Égypte des pyramides", "vers 2500 av. J.-C.", "plateau de Gizeh",
              "the Giza plateau around 2500 BC, the Great Pyramid gleaming with smooth white limestone casing, "
              "workers and wooden sledges, desert light",
              "a simple white linen garment of ancient Egypt, beaded collar"),
    "pompei": ("Pompéi", "78 apr. J.-C.", "une rue de Pompéi, le Vésuve au loin",
               "a lively street of Pompeii in 78 AD, painted house facades, stepping stones, thermopolium counters, "
               "Mount Vesuvius peaceful in the background",
               "a Roman linen tunic with a colored mantle"),
    "carcassonne": ("Moyen Âge", "1250", "la cité de Carcassonne",
                    "the medieval walled city of Carcassonne in 1250, stone ramparts and towers, muddy lane, "
                    "craftsmen and merchants, banners",
                    "medieval wool tunic and hooded cloak, leather belt"),
    "florence": ("Renaissance", "1504", "Florence, place de la Seigneurie",
                 "Florence in 1504, Piazza della Signoria with Palazzo Vecchio, Renaissance merchants and artists, "
                 "golden afternoon light",
                 "Renaissance doublet or gown in rich velvet, period headwear"),
    "versailles": ("Cour de Louis XIV", "1685", "la galerie des Glaces, Versailles",
                   "the Hall of Mirrors at Versailles in 1685, crystal chandeliers, gilded decor, courtiers in silk, "
                   "candlelight and tall windows",
                   "17th-century French court attire, silk and lace, embroidered details"),
    "paris1789": ("Révolution française", "juillet 1789", "Paris, faubourg Saint-Antoine",
                  "a Paris street in July 1789, cobblestones, tricolour cockades, crowds of Parisians, "
                  "18th-century facades, tense summer atmosphere",
                  "late 18th-century French clothing, waistcoat or dress with fichu, tricolour cockade"),
    "londres1888": ("Londres victorien", "1888", "Londres, au bord de la Tamise",
                    "Victorian London in 1888 by the Thames, gas lamps, horse-drawn cabs, fog and brick buildings, "
                    "Tower Bridge under construction",
                    "Victorian clothing, wool coat, bowler hat or bustle dress"),
    "paris1889": ("Exposition universelle", "1889", "Paris, au pied de la tour Eiffel toute neuve",
                  "Paris during the 1889 World's Fair, the brand new Eiffel Tower painted red-brown, crowds, "
                  "pavilions of the Exposition universelle, Belle Époque elegance",
                  "Belle Époque attire, tailored jacket, hat, gloves"),
    "lyon1900": ("Lyon Belle Époque", "1900", "Lyon, place Bellecour",
                 "Lyon in 1900, Place Bellecour with the equestrian statue, horse-drawn trams, Fourvière basilica "
                 "on the hill, Belle Époque passers-by",
                 "Belle Époque clothing, waistcoat and boater hat or long skirt and blouse"),
    "ny1925": ("Années folles", "1925", "New York, Times Square",
               "New York City in 1925, Times Square with early electric signs, Ford Model T cars, Art Deco details, "
               "Roaring Twenties crowd",
               "1920s fashion, flapper dress with pearls or three-piece suit with fedora"),
    "kyoto1800": ("Japon d'Edo", "1800", "Kyoto, quartier de Gion",
                  "Kyoto's Gion district around 1800, wooden machiya houses, paper lanterns, stone lanes, "
                  "people in kimono, soft evening light",
                  "an Edo-period kimono with obi"),
    "apollo1969": ("Conquête spatiale", "juillet 1969", "Cap Canaveral, lancement d'Apollo 11",
                   "Cape Kennedy in July 1969, the Saturn V rocket on the launch pad in the distance, spectators, "
                   "1960s cars and cameras, Florida sun",
                   "late 1960s clothing, short-sleeved shirt or A-line dress, sunglasses"),
}

EDIT_MODELS = {
    "4b": {"unet": "flux-2-klein-4b-fp8.safetensors", "clip": "qwen_3_4b.safetensors", "vae": "flux2-vae.safetensors",
           "models": [
               {"name": "flux-2-klein-4b-fp8.safetensors", "directory": "diffusion_models",
                "url": "https://huggingface.co/black-forest-labs/FLUX.2-klein-4b-fp8/resolve/main/flux-2-klein-4b-fp8.safetensors"},
               {"name": "qwen_3_4b.safetensors", "directory": "text_encoders",
                "url": "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/text_encoders/qwen_3_4b.safetensors"},
               {"name": "flux2-vae.safetensors", "directory": "vae",
                "url": "https://huggingface.co/Comfy-Org/flux2-dev/resolve/main/split_files/vae/flux2-vae.safetensors"}]},
    "9b": {"unet": "flux-2-klein-9b-fp8.safetensors", "clip": "qwen_3_8b_fp8mixed.safetensors",
           "vae": "full_encoder_small_decoder.safetensors",
           "models": [
               {"name": "flux-2-klein-9b-fp8.safetensors", "directory": "diffusion_models",
                "url": "https://huggingface.co/black-forest-labs/FLUX.2-klein-9b-fp8/resolve/main/flux-2-klein-9b-fp8.safetensors"},
               {"name": "qwen_3_8b_fp8mixed.safetensors", "directory": "text_encoders",
                "url": "https://huggingface.co/Comfy-Org/flux2-klein-9B/resolve/main/split_files/text_encoders/qwen_3_8b_fp8mixed.safetensors"},
               {"name": "full_encoder_small_decoder.safetensors", "directory": "vae",
                "url": "https://huggingface.co/black-forest-labs/FLUX.2-small-decoder/resolve/main/full_encoder_small_decoder.safetensors"}]},
}


def resolve(choice):
    """{key, label, era, place, scene, costume} à partir d'une clé de destination ou d'un voyage libre."""
    if isinstance(choice, dict) and choice.get("key") in PRESETS:
        choice = choice["key"]
    if isinstance(choice, str) and choice in PRESETS:
        label, era, place, scene, costume = PRESETS[choice]
        return {"key": choice, "label": label, "era": era, "place": place, "scene": scene, "costume": costume}
    c = choice or {}
    era, place = (c.get("era") or "").strip(), (c.get("place") or "").strip()
    if not (era and place):
        raise ValueError("Indique une époque et un lieu.")
    return {"key": "libre", "label": f"{place}, {era}", "era": era, "place": place,
            "scene": c.get("scene") or f"{place} in {era}, historically accurate architecture, people and street life",
            "costume": c.get("costume") or f"authentic everyday clothing of {era}"}


def edit_workflow(model="4b"):
    """Workflow API de retouche FLUX.2 Klein (distillé, 4 pas), reconstruit d'après le modèle officiel ComfyUI."""
    m = EDIT_MODELS[model]
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": m["unet"], "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": m["clip"], "type": "flux2", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": m["vae"]}},
        "4": {"class_type": "LoadImage", "inputs": {"image": "{{IMAGE}}"}},
        "5": {"class_type": "GetImageSize", "inputs": {"image": ["4", 0]}},
        "6": {"class_type": "VAEEncode", "inputs": {"pixels": ["4", 0], "vae": ["3", 0]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": "{{PROMPT}}"}},
        "8": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["7", 0]}},
        "9": {"class_type": "ReferenceLatent", "inputs": {"conditioning": ["7", 0], "latent": ["6", 0]}},
        "10": {"class_type": "ReferenceLatent", "inputs": {"conditioning": ["8", 0], "latent": ["6", 0]}},
        "11": {"class_type": "CFGGuider", "inputs": {"model": ["1", 0], "positive": ["9", 0], "negative": ["10", 0], "cfg": 1.0}},
        "12": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "13": {"class_type": "Flux2Scheduler", "inputs": {"steps": 4, "width": ["5", 0], "height": ["5", 1]}},
        "14": {"class_type": "RandomNoise", "inputs": {"noise_seed": 1}},
        "15": {"class_type": "EmptyFlux2LatentImage", "inputs": {"width": ["5", 0], "height": ["5", 1], "batch_size": 1}},
        "16": {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["14", 0], "guider": ["11", 0], "sampler": ["12", 0],
                                                                 "sigmas": ["13", 0], "latent_image": ["15", 0]}},
        "17": {"class_type": "VAEDecode", "inputs": {"samples": ["16", 0], "vae": ["3", 0]}},
        "18": {"class_type": "SaveImage", "inputs": {"images": ["17", 0], "filename_prefix": "{{PREFIX}}"}},
    }


def year(v):
    """Année du voyage (négative avant J.-C.), ou None si l'époque est floue."""
    import re
    era = (v or {}).get("era") or ""
    m = re.search(r"(\d{1,4})", era)
    if not m:
        return None
    y = int(m.group(1))
    return -y if re.search(r"av\.?\s*J|BC|avant", era, re.I) else y


def era_rules(v):
    """Interdits explicites selon l'année : Z-Image suit mal une consigne vague comme « nothing modern »."""
    y = year(v)
    if y is None:
        return "everything in the image existed at that time, nothing modern"
    rules = [f"strictly period-accurate for the year {abs(y)}{' BC' if y < 0 else ''}: every object, vehicle, "
             f"building, clothing and material existed at that date"]
    if y < 1895:
        rules.append("no cars, no motor vehicles, no asphalt road, only horses, carts or carriages if any transport")
    elif y < 1910:
        rules.append("very few early automobiles only, mostly horse-drawn carriages and trams")
    elif y < 1950:
        rules.append(f"only vehicles built before {y}")
    if y < 1880:
        rules.append("no electric light, lighting by candles, oil lamps or daylight")
    if y < 1940:
        rules.append("no plastic, no paper takeaway cups, no modern sunglasses")
    rules.append("no smartphone, no modern signage, no modern car")
    return ", ".join(rules)


def guard_prompt(prompt, v):
    """Ancre une description d'illustration dans l'époque et remplace les anachronismes les plus fréquents."""
    import re
    y = year(v)
    p = prompt
    if y is not None and y < 1895:
        p = re.sub(r"\b(driv\w*|sitting in|inside)\s+(a|an|the|their|her|his)?\s*(car|automobile|vehicle|truck|taxi)\b",
                   "riding in a horse-drawn carriage", p, flags=re.I)
        p = re.sub(r"\b(cars?|automobiles?|vehicles?|trucks?|bus(es)?|taxis?)\b", "horse-drawn carriage", p, flags=re.I)
    if y is not None and y < 1940:
        p = re.sub(r"\b(paper|takeaway|to-go|plastic) (coffee )?cups?\b", "porcelain cup", p, flags=re.I)
    scene = (v.get("scene") or "").split(",")[0]
    return f"Historical scene, {scene}. {p}. {era_rules(v)}"


def edit_prompt(v, age=None, framing="selfie"):
    keep_age = (f"Keep the person's exact age: {age} years old, youthful young-adult skin and features, do not age "
                f"them, no wrinkles, no grey hair. " if age else "Keep the person's exact age, do not age them. ")
    if framing == "film":
        return (f"Keep this exact same person: identical face, facial features, skin tone and hairstyle. {keep_age}"
                f"This person appears only ONCE in the new image (no duplicate, no twin, no reflection). "
                f"Place them in this film scene: {v['scene']}. They wear {v['costume']}. Natural pose and action "
                f"as described, not posing for the camera, face clearly recognizable. Cinematic film still, ultra "
                f"realistic, historically accurate architecture, clothing and details, natural period light, "
                f"{era_rules(v)}, no text, no watermark.")
    return (f"Keep this exact same person: identical face, facial features, skin tone, hairstyle and expression. "
            f"{keep_age}"
            f"Transport them to {v['scene']}. Dress them in {v['costume']}. Same head-and-shoulders framing, "
            f"looking straight into the camera, mouth closed, relaxed natural expression. The whole face is clearly "
            f"visible and evenly lit, large in the frame: no hat brim, veil, hair, mask or shadow over the eyes, "
            f"nose or mouth. Ultra realistic photograph, historically accurate architecture, clothing and details, "
            f"soft natural period light on the face, {era_rules(v)}, "
            f"no text, no watermark.")


def ensure_models(model, on_step=lambda m: None):
    """Télécharge les modèles Klein manquants dans ComfyUI (reprise possible)."""
    if not config.get("comfy_dir"):
        return          # ComfyUI lancé en dehors de l'appli : dossier inconnu, ComfyUI signalera un modèle manquant
    for m in EDIT_MODELS[model]["models"]:
        if os.path.exists(labial.model_path(m)):
            continue
        on_step(f"Téléchargement de {m['name']} (une seule fois)…")

        def prog(done, total, name=m["name"]):
            on_step(f"Téléchargement de {name} : {done * 100 // total if total else 0} % "
                    f"({done / 1e9:.1f}/{total / 1e9:.1f} Go)")
        labial.download(m, prog)


def make_scene(reference, out, v, on_step=lambda m: None, log=lambda m: None, age=None, framing="selfie",
               expected=None, describe=""):
    """Image de l'influenceur dans l'époque choisie (visage conservé). Renvoie le chemin de l'image."""
    if os.path.exists(out):
        return out
    model = config.get("voyage_edit_model") if config.get("voyage_edit_model") in EDIT_MODELS else "4b"
    ensure_models(model, on_step)
    from . import faces
    ref = comfy.upload(reference)
    on_step(f"Mise en scène : {v['place']}, {v['era']} (FLUX.2 Klein {model.upper()})…")
    t0 = time.time()
    for attempt in (1, 2, 3):
        prompt = edit_prompt(v, age, framing)
        if attempt > 1:     # le modèle a dédoublé la personne : consigne explicite en tête
            prompt = "Only ONE instance of this person in the image. " + faces.ONE_PERSON + prompt
        wf = comfy.patch(edit_workflow(model), {"image": ref, "prompt": prompt, "seed": random.randint(1, 2**31 - 1),
                                                 "prefix": "influencer_studio/voyage"})
        item = comfy.pick(comfy.run(wf, lambda m: on_step("Mise en scène : " + m)), comfy.IMAGE_EXT)
        if not item:
            raise RuntimeError("FLUX.2 Klein n'a pas produit d'image.")
        comfy.download(item, out)
        why = faces.duplicate(out, reference, expected, describe)
        if not why or attempt == 3:
            break
        log(f"Image « {v['label']} » : {why} → nouvelle image (essai {attempt + 1}/3).")
    log(f"Voyage dans le temps : image « {v['label']} » créée en {time.time() - t0:.0f} s")
    return out


def presets_public():
    return [{"key": k, "label": v[0], "era": v[1], "place": v[2]} for k, v in PRESETS.items()]
