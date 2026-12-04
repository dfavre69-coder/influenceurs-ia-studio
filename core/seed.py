"""Création des 60 influenceurs fictifs au premier démarrage (30 femmes, 30 hommes).

Tout est généré localement et de façon déterministe (pas besoin d'IA pour démarrer).
Les personnages sont inventés ; tous sont majeurs (21 à 29 ans).
"""
import random
import re
import unicodedata

# (prénom, nom, origine visuelle pour le prompt image)
WOMEN = [
    ("Léa", "Morvan", "French"), ("Inès", "Belkacem", "North African"), ("Chloé", "Garnier", "French"),
    ("Aïcha", "Diallo", "West African"), ("Manon", "Leclerc", "French"), ("Yuna", "Takeda", "Japanese"),
    ("Camille", "Rousset", "French"), ("Sofia", "Marquez", "Latina"), ("Jade", "Nguyen", "Vietnamese-French"),
    ("Emma", "Lindqvist", "Scandinavian"), ("Nour", "Haddad", "Lebanese"), ("Zoé", "Perrin", "French"),
    ("Priya", "Raman", "South Indian"), ("Lina", "Ferreira", "Portuguese"), ("Maëlys", "Kouassi", "Ivorian"),
    ("Clara", "Bianchi", "Italian"), ("Mei", "Chen", "Chinese"), ("Anaïs", "Lambert", "French"),
    ("Salomé", "Ortega", "Spanish"), ("Hana", "Kim", "Korean"), ("Lou", "Delmas", "French"),
    ("Amira", "Saïdi", "Tunisian"), ("Romane", "Vidal", "French"), ("Kenza", "Amrani", "Moroccan"),
    ("Alice", "Weber", "Swiss German"), ("Naïa", "Etxeberria", "Basque"), ("Fatou", "Ndiaye", "Senegalese"),
    ("Margaux", "Fontaine", "French"), ("Elena", "Petrova", "Eastern European"), ("Louna", "Martins", "Brazilian"),
]
MEN = [
    ("Hugo", "Lefèvre", "French"), ("Yanis", "Benali", "Algerian"), ("Lucas", "Moreau", "French"),
    ("Moussa", "Traoré", "Malian"), ("Théo", "Girard", "French"), ("Kenji", "Watanabe", "Japanese"),
    ("Nathan", "Roux", "French"), ("Diego", "Alvarez", "Latino"), ("Minh", "Tran", "Vietnamese-French"),
    ("Erik", "Johansson", "Scandinavian"), ("Karim", "Nassar", "Lebanese"), ("Louis", "Mercier", "French"),
    ("Arjun", "Mehta", "Indian"), ("Tiago", "Costa", "Portuguese"), ("Ibrahim", "Koné", "Ivorian"),
    ("Matteo", "Romano", "Italian"), ("Wei", "Zhang", "Chinese"), ("Gabriel", "Dumont", "French"),
    ("Pablo", "Navarro", "Spanish"), ("Joon", "Park", "Korean"), ("Arthur", "Chevalier", "French"),
    ("Sami", "Ben Youssef", "Tunisian"), ("Raphaël", "Blanc", "French"), ("Adam", "El Idrissi", "Moroccan"),
    ("Noah", "Keller", "Swiss German"), ("Enzo", "Lucchesi", "Corsican"), ("Malick", "Sow", "Senegalese"),
    ("Jules", "Marchand", "French"), ("Nikolai", "Volkov", "Eastern European"), ("Davi", "Oliveira", "Brazilian"),
]

CITIES = ["Lyon", "Paris", "Marseille", "Bordeaux", "Lille", "Nantes", "Toulouse", "Montpellier",
          "Genève", "Lausanne", "Bruxelles", "Montréal", "Nice", "Grenoble", "Strasbourg",
          "Rennes", "Annecy", "Biarritz", "Villeurbanne", "Dijon"]

# niche : (libellé, tenue, décor, sujets)
NICHES = {
    "fitness": ("Fitness & bien-être", "a fitted athletic top", "a bright modern gym in the background",
                ["routine de 10 minutes sans matériel", "mythes sur les abdos", "ma motivation du lundi"]),
    "mode": ("Mode & style", "a trendy oversized blazer over a simple top", "a sunny Parisian street in the background",
             ["3 pièces pour une garde-robe minimaliste", "tendances de la saison", "friperie challenge"]),
    "beaute": ("Beauté & skincare", "a soft knit sweater", "a softly lit bathroom vanity in the background",
               ["ma routine du matin en 3 étapes", "les erreurs de skincare", "maquillage naturel en 5 minutes"]),
    "tech": ("Tech & gadgets", "a casual hoodie", "a tidy desk setup with RGB lights in the background",
             ["le gadget qui a changé ma semaine", "astuces smartphone cachées", "mon avis cash sur la dernière nouveauté"]),
    "gaming": ("Gaming", "a graphic t-shirt and headphones around the neck", "a gaming room with neon lights in the background",
               ["le jeu indé à ne pas rater", "mes réglages pour progresser", "souvenirs de mon premier jeu"]),
    "cuisine": ("Cuisine facile", "a linen apron over a t-shirt", "a warm home kitchen in the background",
                ["recette express à 5 ingrédients", "mon secret pour des pâtes parfaites", "le petit-déj qui tient au corps"]),
    "voyage": ("Voyage & aventure", "a light denim jacket", "a scenic mountain viewpoint in the background",
               ["voyager sans se ruiner", "la pépite cachée de ma dernière escapade", "mes indispensables dans le sac"]),
    "finance": ("Argent & budget", "a smart casual shirt", "a minimalist bright apartment in the background",
                ["la règle 50/30/20 expliquée", "3 dépenses que j'ai supprimées", "épargner quand on est étudiant"]),
    "devperso": ("Développement personnel", "a cozy neutral sweater", "a calm room with plants in the background",
                 ["ma routine du soir anti-stress", "arrêter de procrastiner", "la phrase qui m'a changé"]),
    "musique": ("Musique", "a vintage band-style t-shirt", "a home music studio with a guitar in the background",
                ["le morceau que j'écoute en boucle", "apprendre un instrument à 25 ans", "les coulisses de ma dernière compo"]),
    "humour": ("Humour & lifestyle", "a colorful casual shirt", "a lively living room in the background",
               ["les galères de la colocation", "ce que personne ne dit sur le lundi", "mon top 3 des moments gênants"]),
    "eco": ("Écologie au quotidien", "an organic cotton t-shirt", "a balcony garden with plants in the background",
            ["zéro déchet : par où commencer", "réparer plutôt que racheter", "mon potager sur balcon"]),
    "outdoor": ("Sports outdoor", "a technical outdoor jacket", "a forest trail in the background",
                ["ma première rando en solo", "le matos qui suffit pour commencer", "pourquoi le froid me fait du bien"]),
    "livres": ("Livres & culture", "a chunky cardigan", "a cozy bookshop shelf in the background",
               ["le roman que j'ai dévoré en une nuit", "lire plus sans se forcer", "3 livres pour l'hiver"]),
    "ia": ("IA & futur", "a minimalist black t-shirt", "a modern workspace with screens in the background",
           ["l'outil IA qui me fait gagner une heure par jour", "IA : mythe ou réalité ?", "ce qui va changer cette année"]),
    "photo": ("Photo & création", "a utility vest over a t-shirt", "an urban rooftop at golden hour in the background",
              ["réussir ses photos au smartphone", "la règle des tiers en 30 secondes", "mon réglage préféré"]),
    "danse": ("Danse", "a loose crop sweatshirt", "a dance studio with mirrors in the background",
              ["un pas facile à apprendre ce soir", "danser pour se libérer", "les coulisses d'une chorégraphie"]),
    "deco": ("Déco & DIY", "a casual overshirt", "a stylish renovated loft in the background",
             ["transformer une pièce avec 50 €", "mon meuble chiné relooké", "les couleurs qui agrandissent"]),
    "etudes": ("Études & productivité", "a simple crewneck sweatshirt", "a library study desk in the background",
               ["ma méthode pour réviser efficacement", "Pomodoro : mon avis", "organiser sa semaine en 10 minutes"]),
    "auto": ("Auto & mobilité", "a leather jacket", "an urban parking garage with soft lights in the background",
             ["vélo ou voiture en ville ?", "entretenir sa voiture soi-même", "le road trip parfait"]),
}

PERSONALITIES = [
    ("solaire et enthousiaste", "énergique, phrases courtes, beaucoup d'exclamations"),
    ("posé(e) et bienveillant(e)", "calme, chaleureux, rassurant"),
    ("drôle et autodérisoire", "humour, anecdotes, petites blagues sur soi"),
    ("direct(e) et cash", "va droit au but, avis tranchés mais respectueux"),
    ("curieux/curieuse et passionné(e)", "pose des questions, partage des découvertes"),
    ("pédagogue", "explique simplement, étape par étape"),
    ("rêveur/rêveuse et poétique", "images, émotions, ton doux"),
    ("compétitif/compétitive et motivant(e)", "défis, encouragements, ton coach"),
]

HAIR_W = ["long wavy chestnut hair", "straight black hair in a sleek ponytail", "curly dark hair",
          "shoulder-length blonde hair", "long braided hair", "short pixie cut", "auburn hair in a messy bun",
          "long dark brown hair with soft curtain bangs", "honey-brown balayage waves", "natural afro hair",
          "copper red wavy hair", "bob cut with dark hair"]
HAIR_M = ["short textured dark hair", "a clean fade haircut", "curly brown hair", "short blond hair",
          "medium-length wavy hair", "a buzz cut", "black hair styled back", "short twists",
          "messy light brown hair", "short dark hair and a trimmed beard", "wavy hair and light stubble",
          "a short afro"]
EYES = ["brown eyes", "dark brown eyes", "hazel eyes", "green eyes", "blue eyes", "grey-blue eyes", "amber eyes"]

CATCH_W = ["On se retrouve en bas en commentaire !", "Allez, on y va !", "Prends soin de toi, vraiment.",
           "Dis-moi tout en commentaire !", "C'était le petit conseil du jour !", "On avance ensemble."]
CATCH_M = ["Allez, on passe à l'action !", "Dis-moi ce que t'en penses !", "Et ça, ça change tout.",
           "On se capte au prochain épisode !", "Simple, efficace.", "Force à toi !"]

# voix (Qwen3-TTS VoiceDesign : description en anglais, plus fiable).
# Combinaison hauteur × timbre × débit × énergie -> 60 voix toutes différentes.
PITCH_W = ["fairly high", "medium-high", "medium", "medium-low", "slightly low"]
PITCH_M = ["medium-high", "medium", "medium-low", "low", "deep"]
# Les timbres « soufflés » ou « rauques » donnent souvent des voix ratées : remplacés par des timbres nets.
TIMBRE = ["bright and clear", "warm and round", "soft and clear", "crisp and articulate",
          "warm and slightly textured", "velvety and smooth", "light and clear", "rich and resonant"]
PACE = ["relaxed pace", "natural conversational pace", "slightly fast pace", "lively, quick pace", "slow, deliberate pace"]
ENERGY = ["smiling and upbeat", "calm and reassuring", "playful with a hint of laughter", "confident and direct",
          "enthusiastic and expressive", "gentle and intimate", "motivating like a coach", "curious and friendly"]

# phrase de référence prononcée lors de la création de la voix (devient la référence de clonage)
REF_LINES = [
    "Salut, c'est {first} ! Aujourd'hui, au programme : {topic}. Et crois-moi, ça vaut vraiment le coup, "
    "parce que j'ai testé plein de choses avant de trouver ce qui marche. {catch}",
    "Coucou, ici {first}. Petit moment ensemble, sujet du jour : {topic}. Installe-toi tranquillement, "
    "prends un café si tu veux, et on regarde tout ça pas à pas. {catch}",
    "Hey, c'est {first} ! Le thème d'aujourd'hui, c'est : {topic}. J'ai deux ou trois choses à te dire, "
    "et je pense sincèrement qu'elles peuvent t'aider dès cette semaine. {catch}",
]


def _coherent(pitch, timbre, pace, energy):
    """Écarte les combinaisons contradictoires, sources de voix bizarres."""
    if ("deep" in pitch or "low" in pitch) and "light" in timbre:
        return False
    if "slow" in pace and any(w in energy for w in ("upbeat", "enthusiastic", "coach")):
        return False
    if ("quick" in pace or "fast" in pace) and any(w in energy for w in ("calm", "gentle")):
        return False
    return True


# Pour les voix déjà créées : formulations à risque remplacées lors d'une recréation.
RISKY = {"soft and slightly breathy": "soft and clear", "slightly husky": "warm and slightly textured",
         "light and airy": "light and clear"}
RICH_TAIL = (" J'adore partager mes découvertes avec toi, que ce soit en voyage, en cuisine "
             "ou dans la vie de tous les jours.")


def _voice_instruct(rng, gender, used):
    who = "a young woman in her twenties" if gender == "F" else "a young man in his twenties"
    pitches = PITCH_W if gender == "F" else PITCH_M
    for _ in range(500):
        combo = (rng.choice(pitches), rng.choice(TIMBRE), rng.choice(PACE), rng.choice(ENERGY))
        if not _coherent(*combo):
            continue
        if (gender,) + combo not in used:
            used.add((gender,) + combo)
            break
    pitch, timbre, pace, energy = combo
    return (f"{who} with a {pitch}-pitched, {timbre} voice, {energy}, {pace}; "
            f"native French speaker with a natural accent, social media vlog delivery, close microphone, clean studio sound")


def slug(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def _make(rng, gender, first, last, origin, niche_key, used_handles, used_voices):
    niche_label, outfit, setting, topics = NICHES[niche_key]
    age = rng.randint(21, 29)
    hair = rng.choice(HAIR_W if gender == "F" else HAIR_M)
    if origin in ("West African", "Ivorian", "Senegalese", "Malian") and "blond" in hair:
        hair = "natural curly black hair"
    eyes = rng.choice(EYES)
    if origin not in ("Scandinavian", "French", "Swiss German", "Eastern European", "Italian") and eyes in ("blue eyes", "grey-blue eyes", "green eyes"):
        eyes = rng.choice(["brown eyes", "dark brown eyes", "hazel eyes"])
    perso, speech = rng.choice(PERSONALITIES)
    city = rng.choice(CITIES)
    catch = rng.choice(CATCH_W if gender == "F" else CATCH_M)
    voice = _voice_instruct(rng, gender, used_voices)
    who = "young woman" if gender == "F" else "young man"

    base = slug(first) + "." + slug(niche_key)
    handle, i = base, 2
    while handle in used_handles:
        handle = f"{base}{i}"
        i += 1
    used_handles.add(handle)

    appearance = {"origin": origin, "hair": hair, "eyes": eyes, "outfit": outfit, "setting": setting}
    prompt = (
        f"Ultra-realistic vertical smartphone photo of a {age}-year-old {origin} {who}, {hair}, {eyes}, "
        f"wearing {outfit}, {setting}. Head and shoulders framing, facing the camera, looking straight into the lens, "
        f"relaxed natural expression with closed lips, soft natural window light, natural skin texture with visible pores, "
        f"subtle imperfections, shot on a modern smartphone, sharp focus on the eyes, shallow depth of field, "
        f"candid social media influencer portrait, photorealistic, 8k, no text, no watermark"
    )
    e = "e" if gender == "F" else ""
    bio = (f"{first}, {age} ans, {city}. {niche_label} — {perso.split(' et ')[0]}. "
           f"Je partage ce qui m'aide au quotidien, sans filtre (enfin presque). "
           f"Personnage virtuel créé par IA.")
    return {
        "handle": handle,
        "name": f"{first} {last}",
        "gender": gender,
        "age": age,
        "city": city,
        "niche": niche_label,
        "bio": bio,
        "persona": {
            "niche_key": niche_key,
            "personality": perso,
            "speech_style": speech,
            "catchphrase": catch,
            "topics": topics,
            "language": "fr",
            "accord": e,
        },
        "appearance": appearance,
        "portrait_prompt": prompt,
        "voice_instruct": voice,
        "voice_ref_text": rng.choice(REF_LINES).format(first=first, topic=rng.choice(topics), catch=catch),
        "seed": rng.randint(1, 2**31 - 1),
    }


def build_seed():
    rng = random.Random(20261129)
    niche_keys = list(NICHES.keys())
    used = set()
    used_voices = set()
    people = []
    # Chaque niche reçoit au moins une femme et un homme (20 niches × 2 = 40), le reste au hasard.
    w_niches = niche_keys + rng.sample(niche_keys, 10)
    m_niches = niche_keys + rng.sample(niche_keys, 10)
    rng.shuffle(w_niches)
    rng.shuffle(m_niches)
    for (first, last, origin), nk in zip(WOMEN, w_niches):
        people.append(_make(rng, "F", first, last, origin, nk, used, used_voices))
    for (first, last, origin), nk in zip(MEN, m_niches):
        people.append(_make(rng, "M", first, last, origin, nk, used, used_voices))
    # alterne femmes / hommes dans l'ordre d'affichage
    w = [p for p in people if p["gender"] == "F"]
    m = [p for p in people if p["gender"] == "M"]
    mixed = []
    for a, b in zip(w, m):
        mixed += [a, b]
    return mixed


assert len(WOMEN) == 30 and len(MEN) == 30
