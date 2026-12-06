"""Fabrication du film, étape par étape : références → premières images → voix → vidéos → montage.

Chaque étape peut être lancée seule (depuis l'interface ou la ligne de commande) et ne refait que ce
qui manque, sauf demande contraire. Le film est enregistré après chaque élément produit : on peut
arrêter à tout moment et reprendre plus tard.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import comfy, comfy_local, forfait, tts, video, voix
from .config import Reglages
from .projet import Film, Plan, Prise, identifiant

ORIENTATION = {"16:9": "paysage 16:9 (1536 × 1024 pixels)", "9:16": "portrait 9:16 (1024 × 1536 pixels)",
               "1:1": "carré (1024 × 1024 pixels)"}


# Attente avant une reprise automatique, en secondes
DELAI_IMAGES_MANQUANTES = 60   # nouvel essai des images manquantes (secondes)
DELAIS_REPRISE = {"comfy": 30, "voix": 30}
REPRISES_SANS_PROGRES = 3        # au-delà, l'incident n'est sans doute pas passager : on s'arrête
HEURES_MAX_REPRISE = 12          # on n'attend pas un quota au-delà


def incident_comfy(message: str) -> bool:
    """ComfyUI injoignable, planté, trop lent ou à court de mémoire : un redémarrage peut suffire."""
    m = message.lower()
    return any(x in m for x in ("ne répond pas", "s'est arrêté", "n'a pas démarré", "trop long", "out of memory",
                                "outofmemory", "allocat", "cuda error", "connection"))


class ErreurProduction(RuntimeError):
    pass


class Arrete(Exception):
    pass


@dataclass
class Bilan:
    faits: list[str] = field(default_factory=list)
    problemes: list[str] = field(default_factory=list)
    reprise: float = 0       # incident passager : relancer dans ce nombre de secondes (0 = rien à reprendre)

    def ajouter(self, autre: "Bilan") -> "Bilan":
        self.faits += autre.faits
        self.problemes += autre.problemes
        self.reprise = max(self.reprise, autre.reprise)
        return self

    def texte(self) -> str:
        lignes = list(self.faits)
        if self.problemes:
            lignes += ["", "À revoir :"] + [f"• {p}" for p in self.problemes]
        return "\n".join(lignes) or "Rien à faire : tout est déjà prêt."


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------
def _personnages_du_plan(film: Film, plan: Plan):
    return [p for p in (film.personnage(i) for i in plan.personnages) if p is not None]


def prompt_reference_personnage(film: Film, perso) -> str:
    return (
        "$imagegen Dessine la fiche de référence d'un personnage de film d'animation.\n"
        f"Personnage : {perso.nom} — {perso.apparence or perso.description}\n"
        f"Style : {film.style}\n"
        "Cadrage : le personnage en entier, vu de trois-quarts face, pose neutre, expression calme, "
        "sur un fond uni gris clair, éclairage doux et uniforme. Un seul personnage. "
        "Aucun texte, aucune légende, aucun cadre.\n"
        "Format : carré (1024 × 1024 pixels).\n"
        f"Enregistre l'image en PNG dans le dossier courant sous le nom « perso_{perso.id}.png ». "
        "Ne fais rien d'autre."
    )


def prompt_reference_lieu(film: Film, lieu) -> str:
    return (
        "$imagegen Dessine le décor de référence d'un film d'animation, sans aucun personnage.\n"
        f"Lieu : {lieu.nom} — {lieu.apparence or lieu.description}\n"
        f"Style : {film.style}\n"
        "Cadrage : plan d'ensemble qui montre bien le lieu, sa lumière et ses couleurs. Aucun texte.\n"
        f"Format : {ORIENTATION.get(film.format, ORIENTATION['16:9'])}.\n"
        f"Enregistre l'image en PNG dans le dossier courant sous le nom « lieu_{lieu.id}.png ». "
        "Ne fais rien d'autre."
    )


def prompt_image_plan(film: Film, i: int) -> tuple[str, list[Path]]:
    """Prompt de la première image du plan i, et images de référence à joindre."""
    plan = film.plans[i]
    references: list[Path] = []
    lignes = ["$imagegen Dessine la première image d'un plan de film d'animation (une image fixe, "
              "qui servira de point de départ à la vidéo).",
              f"Format : {ORIENTATION.get(film.format, ORIENTATION['16:9'])}.",
              f"Style : {film.style}"]
    lieu = film.lieu(plan.lieu) if plan.lieu else None
    persos = _personnages_du_plan(film, plan)
    joints = []
    for p in persos:
        f = film.chemin(p.image)
        if f and f.exists():
            references.append(f)
            joints.append(f"{len(references)} = {p.nom}")
    if lieu:
        f = film.chemin(lieu.image)
        if f and f.exists():
            references.append(f)
            joints.append(f"{len(references)} = le lieu « {lieu.nom} »")
    if joints:
        lignes.append("Images jointes (dans l'ordre) : " + " ; ".join(joints) + ". Respecte EXACTEMENT "
                      "l'apparence des personnages et le décor de ces images (formes, couleurs, vêtements, "
                      "proportions), mais compose une image nouvelle.")
    if lieu:
        lignes.append(f"Lieu : {lieu.nom} — {lieu.apparence or lieu.description}")
    for p in persos:
        lignes.append(f"Personnage : {p.nom} — {p.apparence or p.description}")
    lignes.append(f"Composition : {plan.image_prompt or plan.action}")
    if plan.camera:
        lignes.append(f"Cadrage : {plan.camera}")
    lignes.append("Aucun texte, aucune bulle, aucun sous-titre, aucun logo.")
    lignes.append(f"Enregistre l'image en PNG dans le dossier courant sous le nom « plan_{i + 1:02d}.png ». "
                  "Ne fais rien d'autre.")
    return "\n".join(lignes), references


def prompt_image_comfy(film: Film, i: int | None = None, perso=None, lieu=None) -> str:
    """Prompt (anglais) pour un workflow d'images local, sans images de référence."""
    if perso is not None:
        return (f"character reference sheet, full body, three-quarter view, neutral pose, plain light grey "
                f"background, {perso.apparence or perso.description}. {film.style}")
    if lieu is not None:
        return f"establishing shot, no people, {lieu.apparence or lieu.description}. {film.style}"
    plan = film.plans[i]
    morceaux = [plan.image_prompt or plan.action]
    for p in _personnages_du_plan(film, plan):
        morceaux.append(f"{p.nom}: {p.apparence}")
    lieu = film.lieu(plan.lieu) if plan.lieu else None
    if lieu:
        morceaux.append(f"setting: {lieu.apparence}")
    morceaux.append(film.style)
    return ". ".join(m for m in morceaux if m)


def prompt_video(film: Film, plan: Plan) -> str:
    morceaux = [plan.mouvement or plan.action]
    persos = _personnages_du_plan(film, plan)
    if persos:
        morceaux.append("Characters: " + "; ".join(f"{p.nom}, {p.apparence}" for p in persos if p.apparence))
    lieu = film.lieu(plan.lieu) if plan.lieu else None
    if lieu and lieu.apparence:
        morceaux.append(f"Setting: {lieu.apparence}")
    if plan.camera:
        morceaux.append(f"Camera: {plan.camera}")
    morceaux.append(film.style)
    if film.mode_voix == "modele" and plan.repliques:
        dits = " ".join(f'{r.personnage} says in {film.langue}: "{r.texte}"' for r in plan.repliques)
        morceaux.append(dits)
    return ". ".join(m.strip().rstrip(".") for m in morceaux if m and m.strip()) + "."


def image_valide(chemin: Path | None) -> bool:
    """L'image existe et se décode entièrement (pas un fichier tronqué par une coupure)."""
    if not chemin or not chemin.is_file() or chemin.stat().st_size == 0:
        return False
    try:
        from PIL import Image
        with Image.open(chemin) as img:
            img.load()
            return img.width > 0 and img.height > 0
    except Exception:
        return False


def media_valide(chemin: Path | None) -> bool:
    """Le son ou la vidéo existe et ffmpeg en lit la durée."""
    if not chemin or not chemin.is_file() or chemin.stat().st_size == 0:
        return False
    try:
        return video.duree(chemin) > 0
    except Exception:
        return False


def fiche_publication(film: Film) -> str:
    """Titre, description et hashtags prêts à copier (écrits par l'IA avec le découpage)."""
    pub = film.publication or {}
    titre = pub.get("titre") or film.titre
    description = pub.get("description") or film.pitch or ""
    tags = list(pub.get("hashtags") or ["animation", "IA"])
    if film.short and not any(t.lower() == "shorts" for t in tags):
        tags.append("Shorts")
    hashtags = " ".join("#" + re.sub(r"\s+", "", t.lstrip("#")) for t in tags if t)
    return (f"TITRE\n{titre}\n\nDESCRIPTION\n{description}\n\n{hashtags}\n\n"
            "(Ajoutez ici vos liens : chaîne, dépôt GitHub, autres vidéos…)\n")


def duree_rendu(film: Film, plan: Plan, r: Reglages) -> float:
    d = plan.duree
    if film.mode_voix == "tts" and plan.duree_voix:
        d = max(d, plan.duree_voix)
    return round(min(max(d, 2.0), max(2.0, r.duree_max_plan)), 2)


# ---------------------------------------------------------------------------
# La production
# ---------------------------------------------------------------------------
class Production:
    def __init__(self, film: Film, reglages: Reglages, etat: Callable[[str], None] | None = None,
                 arret: threading.Event | None = None, sauver: Callable[[], None] | None = None):
        self.film = film
        self.r = reglages
        self._etat = etat
        self.arret = arret or threading.Event()
        self._sauver = sauver or (lambda: film.enregistrer() if film.dossier else None)
        self._client: comfy.ClientComfy | None = None

    # -- utilitaires ---------------------------------------------------------------
    def etat(self, texte: str) -> None:
        if self._etat:
            self._etat(texte)

    def verifier_arret(self) -> None:
        if self.arret.is_set():
            raise Arrete()

    def sauver(self) -> None:
        self._sauver()

    @property
    def client(self) -> comfy.ClientComfy:
        if self._client is None:
            self._client = comfy.ClientComfy(self.r.comfy_url)
        return self._client

    def liberer_comfy(self) -> None:
        """Avant Qwen3-TTS ou Ollama : rend la mémoire prise par ComfyUI.

        LTX-2.5 et son encodeur de texte pèsent plus de 30 Go : même « vidés » de la carte graphique, ils
        restent en mémoire vive et Windows se met à utiliser le disque (tout devient très lent). Le ComfyUI
        démarré par Film Studio est donc arrêté (il redémarrera tout seul pour les vidéos) ; celui que
        vous avez lancé vous-même est seulement prié de vider sa mémoire."""
        if comfy_local.GESTIONNAIRE.actif:
            self.etat("Arrêt de ComfyUI pour libérer la mémoire avant les voix…")
            comfy_local.GESTIONNAIRE.arreter()
        elif self.r.comfy_liberer_vram:
            self.client.liberer()

    def comfy_pret(self) -> comfy.ClientComfy:
        """ComfyUI prêt à rendre : démarré par Film Studio s'il ne répond pas (si c'est permis)."""
        try:
            comfy_local.GESTIONNAIRE.assurer(self.r, self.etat, self.arret)
        except comfy_local.Arrete:
            raise Arrete() from None
        except comfy_local.ErreurComfyLocal as e:
            raise comfy.ErreurComfy(str(e)) from None
        return self.client

    def _attente_comfy(self, quoi: str):
        def attente(secondes, position):
            file = "" if position in (0, None) else f" (en file d'attente : {position})"
            self.etat(f"{quoi} : ComfyUI calcule… {int(secondes // 60)} min {int(secondes % 60):02d} s{file}")
        return attente

    # -- images (fiches et premières images) ------------------------------------------
    def _dessiner(self, cle: str, dossier: Path, libelle: str, prompt_chatgpt: str, prompt_local: str,
                  references: list[Path], format_image: str) -> Path:
        moteur = self.r.moteur_images
        if moteur == "chatgpt":
            def attente(s):
                self.etat(f"{libelle} : ChatGPT dessine… {int(s)} s")
            try:
                return forfait.generer_image_codex(prompt_chatgpt, cle, dossier, self.r, references, attente, self.arret)
            except forfait.Arrete:
                raise Arrete() from None
        if moteur == "comfyui":
            if not self.r.comfy_workflow_image:
                raise ErreurProduction("« Images : ComfyUI (local) » est choisi, mais aucun workflow d'images n'est "
                                       "installé (le workflow LTX-2.5 ne fait que les vidéos). Choisissez « Images : "
                                       "ChatGPT » dans l'onglet Production, ou importez un workflow d'images dans "
                                       "Réglages → ComfyUI.")
            wf = comfy.charger_workflow(self.r.comfy_workflow_image)
            self.comfy_pret()
            largeur, hauteur = {"carre": (1024, 1024)}.get(format_image, (self.film.largeur, self.film.hauteur))
            try:
                fichier, _ = self.client.rendre(wf, dossier / f"{cle}.png", prompt_local, self.film.negatif,
                                                largeur=largeur, hauteur=hauteur,
                                                delai=self.r.comfy_delai_minutes * 60, arret=self.arret,
                                                attente=self._attente_comfy(libelle))
            except comfy.Arrete:
                raise Arrete() from None
            if fichier.suffix.lower() != ".png":
                final = dossier / f"{cle}.png"
                video.ajuster_image(fichier, final, *video.infos(fichier)["taille"] or (largeur, hauteur))
                fichier.unlink(missing_ok=True)
                fichier = final
            return fichier
        raise ErreurProduction("Moteur d'images « Mes propres images » : importez les images vous-même "
                               "(bouton « Importer… »).")

    def _erreur_image(self, e: Exception, b: Bilan) -> bool:
        """Après l'échec d'une image dessinée par ComfyUI : True s'il faut arrêter l'étape.

        ComfyUI injoignable, planté ou à court de mémoire : on le redémarre et on reprendra plus tard.
        Réglage manquant (workflow, modèle absent) : inutile d'insister. Sinon, l'image suivante est tentée."""
        message = str(e)
        if isinstance(e, comfy.ErreurComfy) and incident_comfy(message):
            b.reprise = max(b.reprise, DELAIS_REPRISE["comfy"])
            comfy_local.GESTIONNAIRE.arreter()
            return True
        bas = message.lower()
        return isinstance(e, ErreurProduction) or any(m in bas for m in (
            "aucun workflow", "n'indique pas", "not in list", "importez", "value_not_in_list"))

    def references(self, forcer: bool = False, personnages: list[str] | None = None,
                   lieux: list[str] | None = None) -> Bilan:
        """Fiches de référence des personnages et des lieux (celles qui manquent, ou toutes si forcer)."""
        b = Bilan()
        dossier = self.film.sous_dossier("references")
        taches = []
        for p in self.film.personnages:
            if personnages is not None and p.id not in personnages:
                continue
            if forcer or not (p.image and self.film.chemin(p.image).exists()):
                taches.append(("perso", p))
        for l in self.film.lieux:
            if lieux is not None and l.id not in lieux:
                continue
            if forcer or not (l.image and self.film.chemin(l.image).exists()):
                taches.append(("lieu", l))
        for n, (genre, el) in enumerate(taches, 1):
            self.verifier_arret()
            libelle = f"Référence {n}/{len(taches)} ({el.nom})"
            try:
                if genre == "perso":
                    f = self._dessiner(f"perso_{el.id}", dossier, libelle, prompt_reference_personnage(self.film, el),
                                       prompt_image_comfy(self.film, perso=el), [], "carre")
                else:
                    f = self._dessiner(f"lieu_{el.id}", dossier, libelle, prompt_reference_lieu(self.film, el),
                                       prompt_image_comfy(self.film, lieu=el), [], "film")
            except forfait.ErreurForfait as e:
                b.problemes.append(f"{el.nom} : {e}")
                b.reprise = max(b.reprise, e.reprise)
                if e.bloquante:
                    break
                continue
            except (comfy.ErreurComfy, ErreurProduction, video.ErreurVideo) as e:
                b.problemes.append(f"{el.nom} : {e}")
                if self._erreur_image(e, b):
                    break
                continue
            el.image = self.film.relatif(f)
            self.sauver()
            b.faits.append(f"Référence dessinée : {el.nom}")
        return b

    def images(self, indices: list[int] | None = None, forcer: bool = False) -> Bilan:
        """Premières images des plans (sauf les plans enchaînés, qui partent du plan précédent)."""
        b = Bilan()
        indices = list(range(len(self.film.plans))) if indices is None else indices
        dossier = self.film.sous_dossier("images")
        a_faire = [i for i in indices if not self.film.plans[i].enchainer
                   and (forcer or not (self.film.plans[i].image and self.film.chemin(self.film.plans[i].image).exists()))]
        for n, i in enumerate(a_faire, 1):
            self.verifier_arret()
            plan = self.film.plans[i]
            prompt, refs = prompt_image_plan(self.film, i)
            libelle = f"Image {n}/{len(a_faire)} (plan {i + 1})"
            try:
                f = self._dessiner(f"plan_{i + 1:02d}", dossier, libelle, prompt, prompt_image_comfy(self.film, i),
                                   refs, "film")
            except forfait.ErreurForfait as e:
                b.problemes.append(f"Plan {i + 1} : {e}")
                b.reprise = max(b.reprise, e.reprise)
                if e.bloquante:
                    break
                continue
            except (comfy.ErreurComfy, ErreurProduction, video.ErreurVideo) as e:
                b.problemes.append(f"Plan {i + 1} : {e}")
                if self._erreur_image(e, b):
                    break
                continue
            plan.image = self.film.relatif(f)
            self.sauver()
            b.faits.append(f"Première image du plan {i + 1}")
        return b

    # -- voix ----------------------------------------------------------------------
    def voix(self, indices: list[int] | None = None, forcer: bool = False) -> Bilan:
        b = Bilan()
        if self.film.mode_voix != "tts":
            return b
        indices = list(range(len(self.film.plans))) if indices is None else indices
        if not any(self.film.plans[i].repliques for i in indices):
            return b
        self.liberer_comfy()
        try:
            problemes = voix.generer_plans(self.film, indices, self.r, self.etat, self.arret, forcer)
        except tts.Annule:
            raise Arrete() from None
        except tts.ErreurTTS as e:
            b.problemes.append(str(e))
            b.reprise = DELAIS_REPRISE["voix"]
            return b
        self.sauver()
        b.problemes += problemes
        b.faits.append("Voix prêtes" + (" (avec des manques)" if problemes else ""))
        return b

    # -- vidéos -----------------------------------------------------------------------
    def image_de_depart(self, i: int) -> Path:
        plan = self.film.plans[i]
        dossier = self.film.sous_dossier("images")
        if plan.enchainer and i > 0:
            precedent = self.film.plans[i - 1].prise
            if precedent and self.film.chemin(precedent.fichier).exists():
                self.etat(f"Plan {i + 1} : reprise de la dernière image du plan {i}…")
                return video.derniere_image(self.film.chemin(precedent.fichier), dossier / f"plan_{i + 1:02d}_suite.png")
            if not (plan.image and self.film.chemin(plan.image).exists()):
                raise ErreurProduction(f"Plan {i + 1} : il s'enchaîne au plan {i}, qui n'a pas encore de vidéo. "
                                       f"Rendez d'abord le plan {i}.")
        if not (plan.image and self.film.chemin(plan.image).exists()):
            raise ErreurProduction(f"Plan {i + 1} : pas de première image. Dessinez-la ou importez-la.")
        return self.film.chemin(plan.image)

    def videos(self, indices: list[int] | None = None, nouvelle_prise: bool = False) -> Bilan:
        """Rend les plans avec ComfyUI. Sans `nouvelle_prise`, seuls les plans sans vidéo sont rendus."""
        b = Bilan()
        indices = list(range(len(self.film.plans))) if indices is None else sorted(indices)
        a_faire = [i for i in indices if nouvelle_prise or not (self.film.plans[i].prise and
                                                                 self.film.chemin(self.film.plans[i].prise.fichier).exists())]
        if not a_faire:
            return b
        wf = comfy.charger_workflow(self.r.comfy_workflow_video)
        if wf.genre != "video":
            raise ErreurProduction(f"Le workflow « {wf.nom} » produit des images, pas des vidéos.")
        tts.liberer()  # rend la mémoire vidéo à ComfyUI
        try:
            self.comfy_pret()
        except comfy.ErreurComfy as e:
            b.problemes.append(str(e))
            if incident_comfy(str(e)):
                b.reprise = DELAIS_REPRISE["comfy"]
            return b
        dossier = self.film.sous_dossier("clips")
        for n, i in enumerate(a_faire, 1):
            self.verifier_arret()
            plan = self.film.plans[i]
            try:
                depart = self.image_de_depart(i)
            except (ErreurProduction, video.ErreurVideo) as e:
                b.problemes.append(str(e))
                continue
            envoi = video.ajuster_image(depart, dossier / f"_depart_{i + 1:02d}.png", self.film.largeur, self.film.hauteur)
            d = duree_rendu(self.film, plan, self.r)
            numero = len(plan.prises) + 1
            destination = dossier / f"plan_{i + 1:02d}_prise_{numero}.mp4"
            libelle = f"Vidéo {n}/{len(a_faire)} (plan {i + 1}, {d:g} s)"
            self.etat(f"{libelle} : envoi à ComfyUI…")
            debut = time.time()
            try:
                fichier, graine = self.client.rendre(
                    wf, destination, prompt_video(self.film, plan), self.film.negatif, envoi, d, self.film.fps,
                    self.film.largeur, self.film.hauteur, delai=self.r.comfy_delai_minutes * 60, arret=self.arret,
                    attente=self._attente_comfy(libelle))
            except comfy.Arrete:
                raise Arrete() from None
            except comfy.ErreurComfy as e:
                b.problemes.append(f"Plan {i + 1} : {e}")
                if incident_comfy(str(e)):
                    # ComfyUI planté ou à court de mémoire : on le redémarre et on reprendra ce plan
                    b.reprise = max(b.reprise, DELAIS_REPRISE["comfy"])
                    comfy_local.GESTIONNAIRE.arreter()
                    break
                continue
            finally:
                envoi.unlink(missing_ok=True)
            try:
                d_reelle = video.duree(fichier)
            except video.ErreurVideo:
                d_reelle = d
            plan.prises.append(Prise(self.film.relatif(fichier), graine, round(d_reelle, 2),
                                     time.strftime("%Y-%m-%d %H:%M")))
            plan.prise_choisie = len(plan.prises) - 1
            self.sauver()
            b.faits.append(f"Plan {i + 1} rendu en {int(time.time() - debut)} s (prise {numero})")
        return b

    # -- montage ---------------------------------------------------------------------
    def exporter(self, destination: str | Path | None = None) -> tuple[Path, Bilan]:
        b = Bilan()
        plans = [(i, p) for i, p in enumerate(self.film.plans) if p.prise and self.film.chemin(p.prise.fichier).exists()]
        manquants = [i + 1 for i, p in enumerate(self.film.plans) if (i, p) not in plans]
        if not plans:
            raise ErreurProduction("Aucun plan n'a encore de vidéo : rien à monter.")
        if manquants:
            b.problemes.append("Plans sans vidéo, laissés de côté : " + ", ".join(map(str, manquants)))
        export = self.film.sous_dossier("export")
        montage = export / "_montage"
        montage.mkdir(exist_ok=True)
        clips, srt, t = [], [], 0.0
        for n, (i, plan) in enumerate(plans, 1):
            self.verifier_arret()
            self.etat(f"Montage : plan {n} sur {len(plans)}…")
            voix_plan = None
            if self.film.mode_voix == "tts" and plan.voix and self.film.chemin(plan.voix).exists():
                voix_plan = self.film.chemin(plan.voix)
            sortie = montage / f"plan_{i + 1:02d}.mp4"
            d = video.habiller_clip(self.film.chemin(plan.prise.fichier), sortie, self.film.largeur,
                                    self.film.hauteur, self.film.fps, voix_plan, self.film.son_modele,
                                    self.film.volume_modele)
            clips.append(sortie)
            if voix_plan:
                srt += [(t + a, t + z, texte) for a, z, texte in plan.sous_titres]
            elif self.film.mode_voix == "modele":
                srt += [(t + 0.3, t + d - 0.2, f"{r.texte}") for r in plan.repliques[:1]]
            t += d
        nom = identifiant(self.film.titre, longueur=60) or "film"
        destination = Path(destination) if destination else export / f"{nom}.mp4"
        self.etat("Montage : assemblage, musique et niveau sonore…")
        musique = self.film.chemin(self.film.musique) if self.film.musique else None
        if musique and not musique.exists():
            b.problemes.append(f"Musique introuvable : {musique}")
            musique = None
        video.assembler(clips, destination, musique, self.film.volume_musique)
        for c in clips:
            c.unlink(missing_ok=True)
        try:
            montage.rmdir()
        except OSError:
            pass
        if srt:
            video.ecrire_srt(srt, destination.with_suffix(".srt"))
            if self.film.sous_titres_incrustes:
                self.etat("Montage : sous-titres incrustés mot à mot…")
                from . import sous_titres
                temp = destination.with_name(destination.stem + "_st.mp4")
                sous_titres.incruster(destination, srt, temp, self.film.largeur, self.film.hauteur, self.film.fps, t)
                temp.replace(destination)
        fiche = destination.with_name(destination.stem + "_publication.txt")
        fiche.write_text(fiche_publication(self.film), encoding="utf-8")
        b.faits.append(f"Film exporté : {destination.name} ({int(t // 60)} min {int(t % 60):02d} s)")
        if self.film.short and t > 60:
            b.problemes.append(f"Le Short dure {t:.0f} s : YouTube le classera peut-être comme vidéo normale "
                               "au-delà de 60 s. Raccourcissez des plans.")
        return destination, b

    # -- tout ------------------------------------------------------------------------
    def tout(self, exporter: bool = True, reprise_auto: bool = True) -> tuple[Path | None, Bilan]:
        """Tout produire. Un incident passager (quota ChatGPT, ComfyUI planté, coupure réseau) n'arrête pas
        la production : on attend, puis on reprend là où on en était."""
        debut = time.monotonic()
        faits: list[str] = []
        controle = self.controler()
        if controle.problemes:
            faits.append(f"Contrôle des fichiers : {len(controle.problemes)} anomalie(s) corrigée(s), "
                         "les éléments concernés sont refaits")
            faits += ["  • " + x for x in controle.problemes]
        else:
            faits.append("Contrôle des fichiers : tout ce qui est déjà fait est intact")
        sans_progres = 0
        while True:
            avant = self.avancement()
            chemin, b = self._tout_une_fois(exporter)
            faits += b.faits
            if not (reprise_auto and b.reprise and b.problemes):
                b.faits = faits
                b.reprise = 0
                return chemin, self._verifier_fin(b)
            sans_progres = 0 if self.avancement() != avant else sans_progres + 1
            longue = b.reprise >= 600   # attente d'un quota : pas de limite sur le nombre d'essais
            if (sans_progres >= REPRISES_SANS_PROGRES and not longue) or \
                    time.monotonic() - debut + b.reprise > HEURES_MAX_REPRISE * 3600:
                b.faits = faits
                b.problemes.append("Reprise automatique abandonnée : l'incident se répète.")
                b.reprise = 0
                return chemin, self._verifier_fin(b)
            faits.append(f"Reprise automatique après un incident : {b.problemes[0].splitlines()[0][:140]}")
            self._patienter(b.reprise, b.problemes[0].splitlines()[0][:80])

    # -- contrôle après interruption -------------------------------------------------
    def controler(self) -> Bilan:
        """Vérifie les fichiers déjà fabriqués (utile après une coupure : un fichier peut être resté
        à moitié écrit). Les images, voix et vidéos abîmées sont mises de côté dans « _abimes » et
        seront refaites ; les références vers des fichiers disparus sont effacées."""
        b = Bilan()
        f = self.film
        abimes = []

        def ecarter(rel: str) -> None:
            source = f.chemin(rel)
            if source.exists():
                dossier = f.sous_dossier("_abimes")
                cible = dossier / f"{time.strftime('%Y%m%d-%H%M%S')}_{source.name}"
                try:
                    source.replace(cible)
                except OSError:
                    source.unlink(missing_ok=True)
            abimes.append(Path(rel).name)

        self.etat("Contrôle des fichiers déjà fabriqués…")
        for el in f.personnages + f.lieux:
            if el.image and not image_valide(f.chemin(el.image)):
                ecarter(el.image) if f.chemin(el.image).exists() else None
                b.problemes.append(f"Fiche de {el.nom} absente ou abîmée : elle sera redessinée")
                el.image = ""
        for i, plan in enumerate(f.plans):
            self.verifier_arret()
            if plan.image and not image_valide(f.chemin(plan.image)):
                ecarter(plan.image) if f.chemin(plan.image).exists() else None
                if not plan.enchainer:
                    b.problemes.append(f"Plan {i + 1} : première image absente ou abîmée, elle sera redessinée")
                plan.image = ""
            if plan.voix and not media_valide(f.chemin(plan.voix)):
                ecarter(plan.voix) if f.chemin(plan.voix).exists() else None
                b.problemes.append(f"Plan {i + 1} : voix absente ou abîmée, elle sera régénérée")
                plan.voix, plan.empreinte_voix = "", ""
            bonnes = []
            for prise in plan.prises:
                if media_valide(f.chemin(prise.fichier)):
                    bonnes.append(prise)
                else:
                    ecarter(prise.fichier) if f.chemin(prise.fichier).exists() else None
                    b.problemes.append(f"Plan {i + 1} : vidéo {Path(prise.fichier).name} absente ou abîmée, "
                                       "le plan sera rendu à nouveau")
            if len(bonnes) != len(plan.prises):
                choisie = plan.prise
                plan.prises = bonnes
                plan.prise_choisie = bonnes.index(choisie) if choisie in bonnes else len(bonnes) - 1
        if b.problemes:
            self.sauver()
        return b

    def images_manquantes(self) -> tuple[list[str], list[int]]:
        """Fiches (noms) et premières images (numéros de plan) qui n'existent pas encore sur le disque.
        Les plans enchaînés n'ont pas besoin d'image : ils partent de la fin du plan précédent."""
        f = self.film

        def existe(rel):
            return bool(rel) and f.chemin(rel).exists()
        fiches = [x.nom for x in f.personnages + f.lieux if not existe(x.image)]
        plans = [i + 1 for i, p in enumerate(f.plans) if not p.enchainer and not existe(p.image)]
        return fiches, plans

    def verification_images(self) -> tuple[bool, str]:
        fiches, plans = self.images_manquantes()
        if not fiches and not plans:
            n = sum(not p.enchainer for p in self.film.plans)
            return True, f"Vérification : toutes les images sont là ({len(self.film.personnages) + len(self.film.lieux)} fiches, {n} premières images)"
        morceaux = []
        if fiches:
            morceaux.append("fiches " + ", ".join(fiches))
        if plans:
            morceaux.append("plans " + ", ".join(map(str, plans)))
        return False, "Images manquantes : " + " ; ".join(morceaux)

    def _verifier_fin(self, b: Bilan) -> Bilan:
        """Dernier contrôle : chaque plan a-t-il son image et sa vidéo ?"""
        if self.r.moteur_images != "manuel":
            ok, message = self.verification_images()
            if not ok and not any(x.startswith("Images manquantes") for x in b.problemes[-3:]):
                b.problemes.append(message)
        sans = [i + 1 for i, p in enumerate(self.film.plans) if not (p.prise and self.film.chemin(p.prise.fichier).exists())]
        if sans:
            b.problemes.append("Vérification : plans sans vidéo : " + ", ".join(map(str, sans)))
        else:
            b.faits.append(f"Vérification : les {len(self.film.plans)} plans ont leur vidéo")
        return b

    def avancement(self) -> tuple:
        """Ce qui est déjà fabriqué (pour savoir si une passe a fait avancer le film)."""
        f = self.film

        def existe(rel):
            return bool(rel) and f.chemin(rel).exists()
        return (sum(existe(x.image) for x in f.personnages + f.lieux), sum(existe(p.image) for p in f.plans),
                sum(existe(p.voix) for p in f.plans), sum(len(p.prises) for p in f.plans))

    def _patienter(self, secondes: float, raison: str) -> None:
        fin = time.monotonic() + secondes
        while True:
            reste = fin - time.monotonic()
            if reste <= 0:
                return
            self.verifier_arret()
            minutes, sec = divmod(int(reste), 60)
            self.etat(f"Incident passager ({raison}) : reprise automatique dans {minutes} min {sec:02d} s…")
            self.arret.wait(min(1.0, reste))

    def _tout_une_fois(self, exporter: bool = True) -> tuple[Path | None, Bilan]:
        b = Bilan()
        if self.r.moteur_images != "manuel":
            b.ajouter(self.references())
            if not b.reprise:
                b.ajouter(self.images())
            ok, message = self.verification_images()
            if ok:
                b.faits.append(message)
            else:
                # Toutes les images doivent exister : on réessaiera celles qui manquent à la prochaine passe
                b.problemes.append(message + " (nouvel essai automatique)")
                b.reprise = b.reprise or DELAI_IMAGES_MANQUANTES
        b.ajouter(self.voix())
        # Les plans dont l'image manque encore sont laissés pour la prochaine passe (pas d'erreur en double)
        prets = [i for i, p in enumerate(self.film.plans) if p.enchainer or (p.image and self.film.chemin(p.image).exists())]
        b.ajouter(self.videos(prets))
        complet = all(p.prise for p in self.film.plans)
        if exporter and any(p.prise for p in self.film.plans) and (complet or not b.reprise):
            chemin, b2 = self.exporter()
            b.ajouter(b2)
            return chemin, b
        return None, b
