# Influenceurs IA Studio

Application locale (Windows) qui crée et anime des **influenceurs virtuels ultra réalistes** : chaque personnage a son portrait photoréaliste, **sa propre voix** et parle face caméra avec une **synchronisation labiale**.

Au **premier démarrage**, l'application crée automatiquement **60 influenceurs** (30 femmes, 30 hommes, de 21 à 29 ans), tous fictifs et répartis sur 20 thèmes (fitness, mode, tech, cuisine, voyage, IA, finance perso…), puis génère en arrière-plan :

- **60 voix uniques** (Qwen3-TTS VoiceDesign : hauteur, timbre, débit et énergie différents pour chacun) ;
- **60 portraits** verticaux photoréalistes (ComfyUI + Z-Image Turbo).

Ensuite, un clic suffit pour produire :

- un **Short vertical 9:16** : script → voix → animation labiale → montage avec sous-titres ;
- une **vidéo longue 16:9, de durée libre**, à partir d'un sujet (script écrit par Claude, découpé en chapitres) ou d'un texte que tu colles (dit mot pour mot).

## Comment ça marche

| Étape | Outil local |
|---|---|
| Script dans le style du personnage | **Claude via Claude Code** (ton abonnement, sans API) — Ollama en secours |
| Voix (création puis clonage pour rester identique) | Qwen3-TTS — VoiceDesign + Base |
| Portrait | ComfyUI — Z-Image Turbo |
| Visage qui parle — **mode rapide** (par défaut) | Clip de base LTX-2.3 créé une fois par influenceur + **LatentSync** (ByteDance), qui ne recalcule que la bouche |
| Visage qui parle — mode complet | ComfyUI — workflow « LTX-2.3 Image Audio to Video » ou InfiniteTalk, image entière recalculée |
| Plans d'illustration (vidéos longues) | ComfyUI — Z-Image Turbo, idées d'images proposées par Claude |
| Montage, sous-titres, mention IA | ffmpeg |

Toutes les tâches GPU passent dans **une seule file d'attente**, organisée pour limiter les changements de moteur sur la carte graphique (voir « Performances »).

## Prérequis

- Windows 10/11, GPU NVIDIA de 10 Go de VRAM ou plus (RTX 3080 et au-delà ; voir « Profils matériel »)
- Python 3.10 ou plus récent
- [ComfyUI](https://github.com/comfyanonymous/ComfyUI) (version récente)
- Qwen3-TTS : rien à faire. L'appli réutilise un `qwen_env` existant (celui de [qwen-tts-studio](https://github.com/dfavre69-coder/qwen-tts-studio), de Film Studio…) où qu'il soit sur la machine ; sinon elle installe le sien dans `data\engines\qwen_env` au premier lancement (~15 min, puis ~4 Go de modèles à la première voix)
- [Ollama](https://ollama.com)
- ffmpeg dans le PATH (`winget install Gyan.FFmpeg`)

## Profils matériel (de la RTX 3080 à la RTX 5090)

Au premier démarrage, et chaque fois que l'appli change de machine, elle détecte la carte graphique et la mémoire vive, puis applique le profil adapté (Réglages › Matériel ; « manuel » fige les réglages).

| Profil | Exemples | Animation | Clip de base | LatentSync |
|---|---|---|---|---|
| 24 Go et plus | RTX 3090, 4090, 5090 | 720×1280 | LTX (auto) | 1.6 |
| 18 à 22 Go | RTX A4500 (Shadow) | 720×1280, --lowvram | LTX (auto) | 1.6 |
| 14 à 18 Go | RTX 4080, 5080, 5070 Ti | 640×1152, --lowvram | LTX (auto) | 1.5 |
| 11 à 14 Go | RTX 3080 12 Go, 3060 12 Go, 4070 | 576×1024, --lowvram | **photo animée** | 1.5 |
| 8 à 11 Go | **RTX 3080 10 Go**, 3070 | 576×1024, --lowvram | **photo animée** | 1.5 |

**Sur une RTX 3080**, LTX-2.3 (≈ 24 Go de modèle + 11 Go d'encodeur de texte) devrait vivre presque entièrement en mémoire vive : des heures par clip, voire un blocage. Le profil s'en passe donc complètement :
- le **mode rapide** est imposé : LatentSync 1.5 (≈ 8 Go de VRAM) anime la bouche ;
- le **clip de base** de chaque influenceur est la photo avec un mouvement de caméra très lent, fabriqué en quelques secondes par ffmpeg ;
- le workflow LTX et ses ≈ 40 Go de modèles **ne sont pas téléchargés** ;
- ComfyUI reste utilisé, avec --lowvram, pour les portraits (Z-Image Turbo), les plans d'illustration et les voyages (FLUX.2 Klein 4B) ;
- Qwen3-TTS crée les voix par lots de 2 au lieu de 4 ; la surveillance de la mémoire est plus patiente.

Avec 64 Go de RAM ou plus, une carte de 10 à 14 Go repasse en clip de base « auto » (LTX une fois par influenceur, photo si LTX échoue). Sur les RTX 50 (Blackwell), LatentSync est installé avec PyTorch 2.7 / CUDA 12.8, seul compatible.

## Contrôle des doublons

Les modèles d'image dessinent parfois deux fois le même personnage. Chaque image générée (portraits, scènes de voyage, plans du film, illustrations) est vérifiée automatiquement : détection des visages (YuNet) et comparaison (SFace), modèles OpenCV d'environ 39 Mo téléchargés une fois. Si l'influenceur apparaît deux fois, ou si deux visages identiques sont détectés, l'image est refaite avec une autre graine et une consigne explicite (jusqu'à 3 essais ; 2 pour les illustrations). Les petits visages lointains (foules) ne sont pas comptés. Quand la comparaison des visages hésite (un visage baissé ou de profil ressemble peu au même visage de face), **Claude regarde l'image** — coiffure, vêtements, silhouette — et dit s'il s'agit de la même personne en double (Claude Code, outil de lecture seul ; sans Claude, ce second avis est sauté).

## Installation

1. Double-clique sur **`install.bat`**. Il :
   - crée l'environnement `.venv` et installe les dépendances ;
   - vérifie ffmpeg, Claude Code et Ollama (et télécharge `gemma4:12b` s'il manque) ;
   - **retrouve tout seul** ComfyUI et le Python de Qwen3-TTS (`qwen_env`) ;
   - télécharge les modèles **Z-Image Turbo** dans ComfyUI.
2. Double-clique sur **`lancer.bat`**. L'interface s'ouvre dans le navigateur (http://127.0.0.1:7861).

Si un chemin n'a pas été trouvé, indique-le dans **Réglages**.

## Synchronisation labiale : installation automatique

Rien à faire dans ComfyUI. Au démarrage, s'il manque le workflow de parole, l'appli :

1. récupère le workflow officiel **« LTX-2.3 : Image Audio to Video »** (depuis ton ComfyUI, sinon depuis GitHub) ;
2. le règle pour elle : vertical 720×1280, texte et durée pilotés par l'appli, sans réécriture du texte par Gemma ;
3. le convertit au format API **avec l'interface de ComfyUI elle-même**, ouverte dans un navigateur invisible (Edge, déjà présent sur Windows) ;
4. télécharge ses 5 modèles (**environ 40 Go**) dans `ComfyUI/models`, avec reprise si la connexion coupe.

La progression s'affiche en haut de l'écran Influenceurs. Pendant le téléchargement, les portraits et les voix continuent ; les vidéos attendent la fin des modèles. Le bouton **Réglages › Installer automatiquement l'animation labiale** relance l'opération si besoin.

Autre possibilité : un workflow à toi (InfiniteTalk, par exemple), importé depuis l'historique de ComfyUI ou chargé en JSON (API) dans Réglages. Les balises `{{IMAGE}}`, `{{AUDIO}}`, `{{PROMPT}}`, `{{NEGATIVE}}`, `{{SEED}}`, `{{WIDTH}}`, `{{HEIGHT}}`, `{{FRAMES}}`, `{{SECONDS}}`, `{{FPS}}`, `{{PREFIX}}` sont reconnues.

Les audios longs sont découpés dans les silences (20 s par segment), puis les segments sont réassemblés.

## Performances

**Mode rapide (LatentSync).** Au lieu de faire recalculer toute l'image par LTX-2.3 à chaque tranche, l'appli crée **une seule fois par influenceur** un clip de base (~10 s de mouvements naturels, bouche fermée, joué en aller-retour) ; **LatentSync** ne recalcule ensuite que la zone de la bouche pour la caler sur la voix. LatentSync 1.6 (512 px, lèvres et dents nettes) est utilisé si la carte a au moins 18 Go de VRAM, sinon 1.5 (8 Go) ; repli automatique sur 1.5 si la mémoire manque. Il s'installe tout seul dans son propre environnement (`data/engines`, Python 3.10 à 3.12 requis — `winget install Python.Python.3.10` s'il manque) ; en attendant, les vidéos utilisent le mode complet. Le clip de base est visible dans la fiche de l'influenceur (bouton « Refaire le clip de base »).

**Plans d'illustration (vidéos longues).** Environ 35 % des tranches (réglable) deviennent des illustrations générées par Z-Image, avec un lent zoom, pendant que la voix continue : moins de calcul d'animation et un montage plus vivant. Claude propose 2 ou 3 idées d'images par partie.

**SageAttention.** Réglages › Accélérations › « Installer SageAttention dans ComfyUI » : calcul d'attention plus rapide pour LTX et Z-Image. Si ComfyUI ne démarre plus avec cette option, elle est retirée automatiquement.

**Pas de dérive lèvres/voix.** Chaque morceau de vidéo est recalé à la durée exacte de sa tranche de voix au montage (les tranches LTX sont arrondies à un nombre d'images imposé, ce qui créait un décalage croissant sur les vidéos longues).

**Surveillance de la mémoire vidéo.** Quand la VRAM est pleine, Windows déborde en silence vers la mémoire vive : le calcul devient 5 à 20 fois plus lent au lieu de planter. Pendant chaque tranche d'animation, l'appli relève toutes les 15 s la mémoire vidéo et la charge (`nvidia-smi`), le débordement vers la mémoire partagée (compteur Windows) et l'avancement réel de ComfyUI (pas en cours, secondes par pas). Elle apprend aussi le temps de calcul habituel par seconde de vidéo, ce qui donne un temps restant. Si la mémoire est saturée **et** que le calcul est bloqué ou anormalement lent pendant plus d'1 min 30, elle réagit par étapes :

1. vider la mémoire et réessayer ;
2. couper la tranche en deux morceaux plus légers ;
3. relancer ComfyUI en mode `--lowvram` (gardé ensuite, visible dans Réglages) ;
4. animer cette tranche en résolution réduite (75 %) ;
5. si rien ne passe : la tranche devient un plan fixe animé (lent zoom, voix continue) et **la vidéo va quand même au bout**.

« Bloqué » veut dire : ni nouveau pas de calcul ni écriture de ComfyUI dans son journal depuis 15 min, ou quatre fois le pas le plus long observé. Avec LTX (24 Go) sur une carte de 20 Go et 28 Go de RAM, des pas de 3 à 5 min sont normaux : ils ne déclenchent plus rien.

En mode rapide, une tranche où LatentSync ne trouve pas le visage (chapeau, perruque, pénombre d'époque) est réessayée une fois, puis garde le clip de base : la vidéo n'est jamais bloquée pour ça. Si LatentSync n'est pas encore installé, la vidéo **attend la fin de son installation** au lieu de lancer en parallèle un long rendu LTX. Une installation ratée n'est pas relancée à chaque démarrage : bouton « Installer » dans Réglages pour réessayer.

- **Scripts écrits par Claude** (`claude -p`, abonnement Claude) : la carte graphique n'est plus sollicitée pour le texte. Ollama ne sert qu'en secours. Réglable dans Réglages › Texte des vidéos.
- **Qwen3-TTS reste chargé** tant que les tâches de voix s'enchaînent : les 60 voix du premier démarrage n'entraînent qu'un seul chargement du modèle.
- **Voix créées par paquets** de 4 en un seul passage sur le GPU (le paquet se réduit tout seul si la mémoire manque), et **toutes les phrases d'une vidéo synthétisées en une fois**, avec l'empreinte de voix gardée en mémoire.
- **Vidéos en deux étapes** : quand plusieurs vidéos sont demandées, toutes les voix passent d'abord, puis toutes les animations. Qwen3-TTS et ComfyUI ne s'échangent plus la carte graphique à chaque vidéo.
- **La file enchaîne les tâches du moteur déjà chargé** quand les priorités sont égales.
- **Montage en un seul encodage**, avec l'encodeur matériel NVIDIA (NVENC) s'il est disponible.
- L'animation labiale ne s'installe qu'**après** les portraits et les voix.

ComfyUI garde le modèle LTX-2.3 (~24 Go) en mémoire vive même après l'avoir retiré de la carte graphique. Avant Qwen3-TTS, l'appli **arrête donc complètement ComfyUI** (s'il a été lancé par elle) puis le relance au besoin ; s'il a été lancé à la main, elle vide sa file et le décharge. Pendant le chargement de LTX-2.3, ComfyUI peut rester plusieurs minutes sans répondre : l'appli patiente (jusqu'à 15 min) au lieu de conclure à un plantage. Avant chaque passage par ComfyUI, Qwen3-TTS est arrêté pour libérer la mémoire ; il s'arrête aussi tout seul si l'appli est fermée. L'onglet **Tâches** affiche la mémoire de la carte graphique, avec un bouton **Libérer la VRAM**, et le journal indique la durée de chaque étape (chargement du modèle, script, voix, animation).

## Vidéos longues 16:9

Onglet **Vidéos longues 16:9** (ou bouton « Vidéo longue 16:9 » sur la fiche d'un influenceur) :

- **Choisir un sujet** + une durée (2 à 30 min) : Claude écrit un script en parties titrées (introduction, fond, conclusion).
- **Entrer un texte** : collé tel quel, sans limite de longueur, dit mot pour mot. Une ligne vide sépare les parties. Claude propose seulement le titre, la description et les noms de chapitres.

L'appli génère au premier besoin un **portrait 16:9** de l'influenceur (même description, même graine), anime la parole en 1280×720 par segments de 20 s, et ajoute un léger zoom à un raccord sur deux (montage façon YouTube). Chaque vidéo est livrée avec :

- la vidéo 1920×1080 ;
- un fichier de sous-titres **.srt** à envoyer sur YouTube (les sous-titres incrustés sont désactivés par défaut en 16:9) ;
- une **description prête à copier** : résumé, **chapitres horodatés** (calés sur la voix réelle ; au moins 3 chapitres de 10 s, comme l'exige YouTube), mention de l'outil et hashtags.

L'animation labiale est le poste le plus long : compte plusieurs minutes de calcul par minute de vidéo. La case « Aperçu rapide » produit une version sans animation labiale en quelques secondes.

## ⏳ Voyages dans le temps

Onglet **Voyages dans le temps** : l'influenceur se filme dans une autre époque, comme s'il s'y était téléporté.

- **13 destinations prêtes** : Rome antique (80), pyramides de Gizeh, Pompéi (78), Carcassonne (1250), Florence (1504), Versailles (1685), Paris (juillet 1789), Londres victorien (1888), Exposition universelle de Paris (1889), Lyon Belle Époque (1900), New York (1925), Kyoto d'Edo (1800), lancement d'Apollo 11 (1969) — ou **une destination libre** (époque + lieu).
- Format **Short 9:16** ou **vidéo longue 16:9** (chapitres et plans d'illustration d'époque).
- **Forme « film » (par défaut)**, sur le principe de Film Studio : Claude découpe un court film en plans (4 à 10 pour un Short, 12 à 70 pour une vidéo longue) où l'influenceur est le personnage principal **et le narrateur** — voix off avec **sa** voix, sans synchronisation labiale. Lieux réels de l'époque, rencontres avec des personnages d'époque, plans larges, moyens et gros plans. Un second passage de Claude, en historien, corrige les anachronismes de chaque plan. Images de départ : FLUX.2 Klein pour les plans où figure l'influenceur (même visage, même âge, costume gardé tout le film), Z-Image pour les autres ; puis LTX anime chaque plan (mouvements, caméra) — ou, sans LTX (petites cartes), un lent mouvement de caméra. Chaque plan dure exactement le temps de sa phrase. Découpage gardé dans `film.json`. Réglages › Voyages › « selfie » revient à l'ancienne forme (face caméra, lèvres synchronisées).
- **Scénario en plusieurs lieux** (forme « selfie ») : Claude écrit d'abord un scénario visuel (2 ou 3 scènes pour un Short, 3 à 8 pour une vidéo longue : arrivée, découverte, rencontre… dans des lieux réels de l'époque), puis le relit en « historien » pour corriger tout anachronisme (véhicules, éclairage, objets, bâtiments pas encore construits…). Le texte parlé suit ensuite ces scènes dans l'ordre. Chaque scène a sa propre image (l'influenceur, même visage et même âge, dans ce décor), son clip de base et ses plans d'illustration. Le scénario est gardé dans `scenario.json`, dans le dossier de la vidéo.
- **Mise en scène** : FLUX.2 Klein retouche le portrait de l'influenceur — **même visage**, costume et décor historiques ultra réalistes. Cette image sert de point de départ à l'animation (mode rapide : un clip de base propre à chaque voyage).
- **Récit** écrit par Claude : ce que le personnage voit, entend, sent ; faits historiques établis uniquement, aucun anachronisme ; sujets graves traités avec respect.
- Modèle de mise en scène : **FLUX.2 Klein 4B** par défaut (licence **Apache 2.0**, usage commercial autorisé, partage son encodeur avec Z-Image) ; **9B** en option (meilleur rendu, mais licence FLUX **non commerciale** : pas de vidéos monétisées). Téléchargement automatique au premier voyage (~4 Go pour la 4B).

Comme toujours, la mention « générée par IA » reste incrustée : un voyage dans le temps est une fiction, à présenter comme telle.

## Qualité des voix (automatique)

La création de voix par description est aléatoire : la même description peut donner une voix réussie ou ratée. L'appli ne garde donc pas le premier essai :

1. **3 voix candidates** sont générées pour chaque influenceur, dans le même passage sur la carte graphique ;
2. chacune reçoit une **note sur 100** : intelligibilité (Whisper retranscrit la phrase, comparée mot à mot au texte demandé), débit, saturation, bruit de fond, silences anormaux ;
3. la **meilleure est gardée**, puis nettoyée (silences de début et de fin coupés, volume normalisé) : c'est la référence de clonage des vidéos ;
4. une voix restée **sous 70/100** a droit à une **seconde chance automatique** avec 5 candidates (une seule fois).

Dans les vidéos, chaque phrase est **réécoutée par Whisper** ; celles qui sont mal prononcées sont refaites (2 essais au plus).

La note de chaque voix s'affiche sur sa carte (🎙 vert, jaune ou rouge) et dans sa fiche, avec ce que Whisper a entendu. **Réglages › Lots › Améliorer les voix faibles ou non notées** recrée les voix existantes (dont celles des versions précédentes) selon ce procédé. Whisper passe par `transformers`, déjà installé avec Qwen3-TTS ; son modèle (~1,6 Go) se télécharge au premier usage. Sans Whisper, la note repose sur les autres critères.

## Cloner une voix existante

Fiche d'un influenceur › **Voix › 🧬 Cloner une voix…** :

1. envoie un extrait audio ou vidéo (WAV, MP3, M4A, FLAC, OGG, MP4…) : idéalement 10 à 30 s de parole nette, une seule voix, sans musique ;
2. **coche l'attestation** : la voix est la tienne, ou la personne a donné son accord pour la cloner et l'utiliser dans des vidéos générées par IA (obligatoire ; enregistrée avec la date et le nom du fichier) ;
3. l'appli choisit le meilleur passage de 8 à 15 s (coupé dans les pauses), le nettoie, le fait retranscrire par Whisper (ou utilise le texte exact si tu le fournis), puis fait dire une **phrase test** à la voix clonée et la **note sur 100**. Tu peux écouter l'extrait retenu et la phrase test.

Une voix clonée (🧬) n'est **jamais remplacée** par « Recréer toutes les voix » ni par « Améliorer les voix faibles » : seul le bouton « Remplacer par une voix inventée » de sa fiche le fait, après confirmation. Le menu **« Copier la voix d'un autre influenceur »** donne la même voix à plusieurs personnages.

Rappel : cloner la voix d'une personne sans son accord, ou faire passer une vidéo générée pour une vraie prise de parole, peut lui nuire et engager ta responsabilité. La mention « générée par IA » reste incrustée dans les vidéos.

## Robustesse : reprise et déblocage automatiques

- **Reprise automatique au démarrage** : les vidéos interrompues (appli fermée, plantage, redémarrage du PC) ou restées en erreur passagère repartent là où elles s'étaient arrêtées (voix, tranches et illustrations déjà faites sont gardées). Les erreurs de configuration restent signalées sans relance.
- **Nouveaux essais automatiques** : après une erreur passagère, une tâche repart seule au bout d'une minute (2 essais par défaut).
- **Superviseur anti-blocage** : si une tâche n'avance plus depuis trop longtemps (10 à 40 min selon le type), un rapport de diagnostic est enregistré puis le programme en cause est débloqué (Qwen3-TTS ou LatentSync arrêté, calcul ComfyUI interrompu, ComfyUI relancé si nécessaire) ; la tâche repart par un nouvel essai.
- **Pas de mise en veille** de Windows tant qu'une tâche est en file ou en cours.
- **Lancement avec Windows** (Réglages › Démarrage) : après un redémarrage du PC, l'appli repart seule et reprend la vidéo en cours.
- ffmpeg ne peut plus rester suspendu (délai maximal, aucune attente de saisie).
- **Journal sur disque** (`data/app.log`) et bouton **Tâches › Rapport de diagnostic** : un fichier qui rassemble réglages, tâches, état de la carte graphique et de ComfyUI, journaux et l'endroit exact où chaque fil de l'appli attend. C'est le fichier à envoyer pour analyser un blocage.

## Utilisation

- **Influenceurs** : la grille des 60 profils (filtre femmes/hommes/favoris, recherche). Clique sur un profil pour :
  - écouter sa voix, modifier sa description et la recréer ;
  - régénérer son portrait ;
  - créer une vidéo : sujet (ou idées proposées par l'IA), texte libre si tu veux, durée, consignes ;
  - modifier sa personnalité, sa phrase signature et son prompt de portrait.
- **Shorts 9:16** : les vidéos verticales, avec leur description prête à copier (mention de l'outil incluse, réglable dans Réglages › Descriptions).
- **Vidéos longues 16:9** : création et fil des vidéos longues (voir plus haut).
- **Tâches** : avancement, annulation, relance des erreurs, journal.
- **+ Nouvel influenceur** : crée un personnage supplémentaire, avec sa voix et son portrait.

Les fichiers sont rangés dans `data/media/inf_XXX/` (portraits, voix de référence, vidéos).

## Utilisation responsable

- Tous les personnages sont **fictifs et majeurs**. N'utilise pas l'application pour imiter une personne réelle.
- La mention **« Personnage et vidéo générés par IA »** est incrustée par défaut, et `#IA` est ajouté aux hashtags. Les grandes plateformes (YouTube, TikTok, Instagram) demandent de signaler les contenus réalistes générés par IA : garde cette mention activée si tu publies.

## Publication sur GitHub

`publier_github.bat` crée le dépôt public `influenceurs-ia-studio` (avec GitHub CLI) ou pousse les mises à jour. La licence Apache 2.0 est ajoutée automatiquement.

## Structure

```
app.py                 serveur local + API
core/                  configuration, base SQLite, 60 personnages, file GPU, ComfyUI, TTS, Ollama, ffmpeg
engines/tts_worker.py  worker Qwen3-TTS (exécuté avec le Python de qwen_env)
web/                   interface
workflows/             workflows ComfyUI au format API
tools/                 configuration automatique, téléchargement des modèles
```

## Licence

Apache 2.0
