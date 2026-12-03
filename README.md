# Influenceurs IA Studio

Application locale (Windows) qui crée et anime des **influenceurs virtuels ultra réalistes** : chaque personnage a son portrait photoréaliste, **sa propre voix** et parle face caméra avec une **synchronisation labiale**.

Au **premier démarrage**, l'application crée automatiquement **60 influenceurs** (30 femmes, 30 hommes, de 21 à 29 ans), tous fictifs et répartis sur 20 thèmes (fitness, mode, tech, cuisine, voyage, IA, finance perso…), puis génère en arrière-plan :

- **60 voix uniques** (Qwen3-TTS VoiceDesign : hauteur, timbre, débit et énergie différents pour chacun) ;
- **60 portraits** verticaux photoréalistes (ComfyUI + Z-Image Turbo).

Ensuite, un clic suffit pour produire une vidéo verticale 9:16 : script → voix → animation labiale → montage avec sous-titres.

## Comment ça marche

| Étape | Outil local |
|---|---|
| Script dans le style du personnage | **Claude via Claude Code** (ton abonnement, sans API) — Ollama en secours |
| Voix (création puis clonage pour rester identique) | Qwen3-TTS — VoiceDesign + Base |
| Portrait | ComfyUI — Z-Image Turbo |
| Visage qui parle (synchronisation labiale) | ComfyUI — workflow « LTX-2.3 Image Audio to Video » ou InfiniteTalk |
| Montage, sous-titres, mention IA | ffmpeg |

Toutes les tâches GPU passent dans **une seule file d'attente**, organisée pour limiter les changements de moteur sur la carte graphique (voir « Performances »).

## Prérequis

- Windows 10/11, GPU NVIDIA (20 Go de VRAM conseillés pour l'animation labiale)
- Python 3.10 ou plus récent
- [ComfyUI](https://github.com/comfyanonymous/ComfyUI) (version récente)
- Un environnement Python avec `qwen-tts` installé (par exemple `qwen_env` de [qwen-tts-studio](https://github.com/dfavre69-coder/qwen-tts-studio))
- [Ollama](https://ollama.com)
- ffmpeg dans le PATH (`winget install Gyan.FFmpeg`)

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

- **Scripts écrits par Claude** (`claude -p`, abonnement Claude) : la carte graphique n'est plus sollicitée pour le texte. Ollama ne sert qu'en secours. Réglable dans Réglages › Texte des vidéos.
- **Qwen3-TTS reste chargé** tant que les tâches de voix s'enchaînent : les 60 voix du premier démarrage n'entraînent qu'un seul chargement du modèle.
- **Voix créées par paquets** de 4 en un seul passage sur le GPU (le paquet se réduit tout seul si la mémoire manque), et **toutes les phrases d'une vidéo synthétisées en une fois**, avec l'empreinte de voix gardée en mémoire.
- **Vidéos en deux étapes** : quand plusieurs vidéos sont demandées, toutes les voix passent d'abord, puis toutes les animations. Qwen3-TTS et ComfyUI ne s'échangent plus la carte graphique à chaque vidéo.
- **La file enchaîne les tâches du moteur déjà chargé** quand les priorités sont égales.
- **Montage en un seul encodage**, avec l'encodeur matériel NVIDIA (NVENC) s'il est disponible.
- L'animation labiale ne s'installe qu'**après** les portraits et les voix.

Avant chaque passage par ComfyUI, Qwen3-TTS est arrêté pour libérer la mémoire ; il s'arrête aussi tout seul si l'appli est fermée. L'onglet **Tâches** affiche la mémoire de la carte graphique, avec un bouton **Libérer la VRAM**, et le journal indique la durée de chaque étape (chargement du modèle, script, voix, animation).

## Utilisation

- **Influenceurs** : la grille des 60 profils (filtre femmes/hommes/favoris, recherche). Clique sur un profil pour :
  - écouter sa voix, modifier sa description et la recréer ;
  - régénérer son portrait ;
  - créer une vidéo : sujet (ou idées proposées par l'IA), texte libre si tu veux, durée, consignes ;
  - modifier sa personnalité, sa phrase signature et son prompt de portrait.
- **Fil vidéo** : toutes les vidéos produites, avec leur légende et leurs hashtags.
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
