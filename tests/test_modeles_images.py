"""Modèles d'images locaux officiels : Z-Image Turbo et FLUX.2 [Klein] 4B."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from filmstudio import comfy, comfy_local
from filmstudio.config import Reglages
from filmstudio.demo import film_exemple
from filmstudio.production import Production

DONNEES = Path(__file__).parent / "donnees"
CAS = {"zimage": "image_z_image_turbo", "klein": "image_flux2_klein_text_to_image"}


def _charger(nom):
    return json.loads((DONNEES / nom).read_text(encoding="utf-8"))


@pytest.mark.parametrize("cle", ["zimage", "klein"])
def test_reperage(cle):
    api = _charger(f"{CAS[cle]}_api.json")
    carte = comfy.deviner_carte(api, "image")
    assert {"prompt", "graine", "largeur", "hauteur"} <= set(carte) and "image" not in carte
    g = comfy.appliquer(api, carte, {"prompt": "a steampunk workshop", "largeur": 1280, "hauteur": 720, "graine": 5})
    ou = carte["prompt"][0]
    assert g[ou[0]]["inputs"][ou[1]] == "a steampunk workshop"


def test_klein_seulement_la_branche_active():
    """Le modèle officiel contient aussi une variante « distilled » désactivée : on ne la télécharge pas."""
    ui = _charger(f"{CAS['klein']}.json")
    api = _charger(f"{CAS['klein']}_api.json")
    declares = {m.nom for m in comfy_local.modeles_du_template(ui)}
    utiles = {m.nom for m in comfy_local.modeles_utilises(api, comfy_local.modeles_du_template(ui))}
    assert "flux-2-klein-4b.safetensors" in declares and "flux-2-klein-4b.safetensors" not in utiles
    assert utiles == {"flux-2-klein-base-4b.safetensors", "qwen_3_4b.safetensors", "flux2-vae.safetensors"}


def test_installation_des_deux_modeles_puis_dessin(faux, tmp_path, monkeypatch):
    pytest.importorskip("comfy_cli.workflow_to_api")
    modeles = {cle: _charger(f"{t}.json") for cle, t in CAS.items()}
    infos = {cle: _charger(f"object_info_{t}.json") for cle, t in CAS.items()}
    telecharges = []
    monkeypatch.setattr(comfy_local, "telecharger_template",
                        lambda nom: next(modeles[c] for c, t in CAS.items() if t == nom))
    monkeypatch.setattr(comfy_local, "telecharger_modeles",
                        lambda dossier, liste, etat=None, arret=None, jeton=None: telecharges.extend(m.nom for m in liste))
    r = faux.reglages.copie(comfy_dossier=str(tmp_path / "comfyui"))
    for cle in ("zimage", "klein"):
        faux.comfy.object_info = infos[cle]
        wf, _ = comfy_local.installer_workflow(r, cle, choisir=(cle == "zimage"))
        assert wf.genre == "image" and wf.multiple == 16 and not wf.manquants()
    assert "flux-2-klein-4b.safetensors" not in telecharges and "z_image_turbo_bf16.safetensors" in telecharges
    relu = Reglages.charger()
    assert relu.comfy_workflow_image == "Z-Image_Turbo"
    assert set(comfy.lister_workflows("image")) == {"Z-Image_Turbo", "FLUX.2_Klein_4B"}
    # Dessin des fiches et des premières images en local, avec chacun des deux modèles
    for nom in ("Z-Image_Turbo", "FLUX.2_Klein_4B"):
        film = film_exemple()
        film.enregistrer(tmp_path / f"film_{nom}")
        prod = Production(film, relu.copie(moteur_images="comfyui", comfy_workflow_image=nom))
        assert not prod.references().problemes and not prod.images().problemes
        with Image.open(film.chemin(film.plans[0].image)) as img:
            assert img.size == (1280, 720)
        assert faux.comfy.dernier_prompt and film.style in faux.comfy.dernier_prompt
