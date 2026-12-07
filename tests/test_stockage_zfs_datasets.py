import json
import subprocess
from dataclasses import replace

import pytest

from labpilot import stockage_processus, stockage_zfs, stockage_zfs_datasets as datasets
from labpilot.stockage_contrats import CAPACITE_MAX, FormatIdentifiant, construire_resultat_stockage
from labpilot.stockage_local import _PERIMETRE, _composer_profil


pytestmark = pytest.mark.usefixtures("interdire_commandes_stockage")
_COMPOSE, _DEMANDE = _composer_profil(datasets)
_FORMAT_LINUX = _COMPOSE.reference_native
# Simule l’union des formats de références proposée pour la future intégration.
_PROFIL = replace(_COMPOSE, reference_native=FormatIdentifiant(
    rf"(?:{_FORMAT_LINUX.motif})|(?:{datasets._NOM_NATIF.motif})",
    _FORMAT_LINUX.minimum, datasets._NOM_NATIF.maximum,
))


def ligne(nom="tank", guid="1", genre="filesystem", **mesures):
    valeurs = {
        "used": "300", "available": "513", "referenced": "200", "logicalused": "400",
        "compressratio": "1.25", "reservation": "0", "refreservation": "0",
        "quota": "-" if genre == "volume" else "0",
        "refquota": "-" if genre == "volume" else "none",
        "volsize": "256" if genre == "volume" else "-",
    }
    valeurs.update(mesures)
    return "\t".join((nom, guid, genre, *valeurs.values())).encode() + b"\n"


def inventaire():
    sections, diagnostics = datasets._inventaire_datasets_zfs()
    return construire_resultat_stockage(_PROFIL, dict(_PERIMETRE), _DEMANDE, sections, diagnostics)


def section(resultat):
    return resultat["sections"]["zfs_datasets"]


def codes(resultat):
    return {d["code"] for d in resultat["diagnostics"]}


def par_guid(resultat):
    return {r["identite"]["identifiant_natif"]: r for r in section(resultat)["ressources"]}


def test_commande_fixe(simuler_processus_stockage):
    processus, appels, _ = simuler_processus_stockage(ligne())
    assert inventaire()["statut"] == "complete"
    assert appels == [((('/usr/bin/zfs', 'list', '-H', '-p', '-t', 'filesystem,volume', '-o',
                         'name,guid,type,used,available,referenced,logicalused,compressratio,reservation,'
                         'refreservation,quota,refquota,volsize'),), {
        "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "shell": False,
        "env": {"LC_ALL": "C", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}, "cwd": "/", "start_new_session": True,
    })]
    assert len(processus.attentes) == 1 and 0 <= processus.attentes[0] <= 2
    assert processus.stdout.ferme and processus.stderr.ferme


def test_hierarchie_zvol_et_plusieurs_pools(simuler_processus_stockage):
    simuler_processus_stockage(
        ligne("tank/donnees/documents", "3") + ligne("ailleurs", "9") + ligne("tank") +
        ligne("tank/donnees/vm-100-disk-0", "4", "volume") + ligne("tank/donnees", "2")
    )
    resultat = inventaire()
    ressources = par_guid(resultat)
    assert resultat["statut"] == "complete" and not codes(resultat)
    for guid in ("1", "9"):
        assert ressources[guid]["relations"]["valeur"] == []
    for guid, parent in (("2", "1"), ("3", "2"), ("4", "2")):
        relation, = ressources[guid]["relations"]["valeur"]
        assert relation["etat"] == "confirmee"
        assert relation["cible"] == ressources[parent]["identite"]
        assert relation["provenance"]["preuve"] == "hierarchie_meme_rapport"
    volume = ressources["4"]
    assert volume["identite"]["type_ressource"] == "zfs_zvol"
    assert volume["capacites"]["capacite_provisionnee_octets"]["valeur"] == "256"
    assert volume["metriques"]["quota_octets"]["etat"] == "non_applicable"
    assert volume["metriques"]["quota_reference_octets"]["etat"] == "non_applicable"
    racine = ressources["1"]
    assert racine["identite"]["type_ressource"] == "zfs_filesystem"
    assert racine["capacites"]["capacite_provisionnee_octets"]["etat"] == "non_applicable"
    for ressource in ressources.values():
        assert "capacite_totale_octets" not in ressource["capacites"]
        for etat in ("sante", "disponibilite", "etat_natif", "etat_administratif"):
            assert ressource[etat] == {"etat": "non_demande", "valeur": None}
        assert all(taux["etat"] == "non_demande" for taux in ressource["occupation"].values())


@pytest.mark.parametrize("logique", ["100", str(CAPACITE_MAX)])
def test_mesures_independantes_exactes(simuler_processus_stockage, logique):
    used = str(2**90 + 123)
    simuler_processus_stockage(ligne(guid=str(2**64 - 1), used=used, available="513",
                                    referenced="200", logicalused=logique))
    resultat = inventaire()
    ressource = par_guid(resultat)[str(2**64 - 1)]
    assert resultat["statut"] == "complete"
    mesures = [
        ressource["capacites"]["capacite_utilisee_octets"], ressource["capacites"]["capacite_disponible_octets"],
        ressource["metriques"]["espace_reference_octets"], ressource["metriques"]["espace_logique_utilise_octets"],
    ]
    assert [info["valeur"] for info in mesures] == [used, "513", "200", logique]
    assert len({info["provenance"]["perimetre_mesure"]["portee"] for info in mesures}) == 4
    for info in mesures:
        provenance = info["provenance"]
        assert provenance["observation"] == "zfs-list-1"
        assert provenance["perimetre_mesure"]["ressource"] == ressource["identite"]


@pytest.mark.parametrize("valeur,mode", [
    ("none", {"mode": "illimite"}), ("0", {"mode": "illimite"}),
    ("1000", {"mode": "borne", "octets": "1000"}), ("-", None),
])
def test_quotas_et_reservations(simuler_processus_stockage, valeur, mode):
    simuler_processus_stockage(ligne(quota=valeur, refquota=valeur, reservation="none", refreservation="150"))
    metriques = par_guid(inventaire())["1"]["metriques"]
    for champ in ("quota_octets", "quota_reference_octets"):
        assert metriques[champ]["valeur"] == mode
        assert metriques[champ]["etat"] == ("inconnu" if mode is None else "connu")
    assert metriques["reservation_octets"]["valeur"] == "0"
    assert metriques["reservation_reference_octets"]["valeur"] == "150"


def test_refreservation_automatique_sans_estimation(simuler_processus_stockage):
    simuler_processus_stockage(ligne() + ligne("tank/vol", "2", "volume", refreservation="auto"))
    resultat = inventaire()
    assert resultat["statut"] == "partielle"
    assert par_guid(resultat)["2"]["metriques"]["reservation_reference_octets"]["valeur"] is None
    diagnostic, = resultat["diagnostics"]
    assert diagnostic["code"] == "refreservation_zfs_automatique"
    assert diagnostic["niveau"] == "information"


@pytest.mark.parametrize("valeur,attendu", [("1.00x", 10000), ("1.25x", 12500), ("1.25", 12500),
                                            ("0.00", None), ("1,25x", None), ("1.25xx", None),
                                            ("999999999999.99", None), ("-", None)])
def test_compression(simuler_processus_stockage, valeur, attendu):
    simuler_processus_stockage(ligne(compressratio=valeur))
    resultat = inventaire()
    assert par_guid(resultat)["1"]["metriques"]["ratio_compression_rapporte"]["valeur"] == attendu
    assert ("mesure_dataset_invalide" in codes(resultat)) == (attendu is None and valeur != "-")


@pytest.mark.parametrize("valeur", ["-", "", "-1", "1.5", "+42", "1K", str(CAPACITE_MAX + 1), "chemin-prive"])
def test_mesure_partielle_sans_perdre_la_ressource(simuler_processus_stockage, valeur):
    simuler_processus_stockage(ligne(used=valeur))
    resultat = inventaire()
    assert resultat["statut"] == "partielle" and section(resultat)["couverture"] == "complete"
    capacites = par_guid(resultat)["1"]["capacites"]
    assert capacites["capacite_utilisee_octets"] == {"etat": "inconnu", "valeur": None}
    assert capacites["capacite_disponible_octets"]["valeur"] == "513"
    assert ("mesure_dataset_invalide" in codes(resultat)) == (valeur != "-")
    assert "chemin-prive" not in json.dumps(resultat)


def test_proprietes_inattendues_ne_deviennent_pas_applicables(simuler_processus_stockage):
    simuler_processus_stockage(ligne(volsize="100") + ligne("tank/vol", "2", "volume", quota="100", refquota="0"))
    resultat = inventaire()
    assert resultat["statut"] == "partielle"
    assert codes(resultat) == {"propriete_dataset_inattendue"}
    assert len(resultat["diagnostics"]) == 2


@pytest.mark.parametrize("longueur", [128, 129, 255, 256])
def test_longueur_du_nom_natif_et_limite_descriptive(simuler_processus_stockage, longueur):
    nom = "tank/" + "a" * (longueur - 5)
    simuler_processus_stockage(ligne() + ligne(nom, "2"))
    resultat = inventaire()
    ressources = par_guid(resultat)
    if longueur == 256:
        assert set(ressources) == {"1"} and "lignes_rejetees" in codes(resultat)
    else:
        assert ressources["2"]["attributs"]["nom"]["valeur"] == (nom if longueur == 128 else None)
        assert ressources["2"]["relations"]["valeur"][0]["etat"] == "confirmee"
        assert ("nom_dataset_non_representable" in codes(resultat)) == (longueur > 128)


@pytest.mark.parametrize("nom", [
    "/prive", "tank/", "tank//prive", "tank/.", "tank/..", "tank/prive@snap", "tank/prive#signet",
    "tank/prive\\nom", "tank/prive%interne", "tank/privé", "tank/priv*e", "1tank/prive", "mirror/prive",
])
def test_noms_invalides_non_divulgues(simuler_processus_stockage, nom):
    simuler_processus_stockage(ligne() + ligne(nom, "2"))
    resultat = inventaire()
    assert set(par_guid(resultat)) == {"1"}
    assert section(resultat)["nombre_rejets"] == 1
    assert nom not in json.dumps(resultat, ensure_ascii=False)


def test_noms_avec_espaces_deux_points_et_tirets(simuler_processus_stockage):
    nom = "Pool local:1/space ._-:2"
    simuler_processus_stockage(ligne("Pool local:1") + ligne(nom, "2"))
    resultat = inventaire()
    assert resultat["statut"] == "complete"
    assert par_guid(resultat)["2"]["attributs"]["nom"]["valeur"] == nom


@pytest.mark.parametrize("invalide", [
    ligne(guid="-1"), ligne(guid=str(2**64)), ligne(guid="1.0"), ligne(guid=""),
    ligne(genre="snapshot"), ligne(genre="volume"), b"tank\t1\tfilesystem\n",
    ligne().rstrip(b"\n") + b"\textra\n", b"\xff\n", b"\n",
])
def test_rejet_integral_ne_signifie_pas_vide(simuler_processus_stockage, invalide):
    simuler_processus_stockage(invalide)
    resultat = inventaire()
    assert section(resultat) == {"etat": "indisponible", "ressources": None,
                                 "couverture": "limitee", "nombre_rejets": 1}


def test_collisions_doublons_et_ordre_deterministe(simuler_processus_stockage):
    lignes = [
        ligne("tank", "8"), ligne("tank", "0008"), ligne("tank/a", "2"), ligne("tank/b", "2"),
        ligne("tank/b", "3"), ligne("tank/a", "4"), ligne("tank/a/enfant", "5"), ligne("autre", "7"),
    ]
    simuler_processus_stockage(b"".join(lignes))
    resultat = inventaire()
    simuler_processus_stockage(b"".join(reversed(lignes)))
    assert inventaire() == resultat
    assert set(par_guid(resultat)) == {"5", "7", "8"}
    assert section(resultat)["nombre_rejets"] == 4
    assert "identites_datasets_zfs_contradictoires" in codes(resultat)
    assert par_guid(resultat)["5"]["relations"]["valeur"][0]["etat"] == "non_resolue"


@pytest.mark.parametrize("parent", [b"", ligne("tank/donnees", "bad"), ligne("tank/donnees", "2", "volume")])
def test_parent_absent_rejete_ou_incompatible(simuler_processus_stockage, parent):
    simuler_processus_stockage(ligne() + parent + ligne("tank/donnees/documents", "3"))
    resultat = inventaire()
    assert resultat["statut"] == "partielle"
    relation, = par_guid(resultat)["3"]["relations"]["valeur"]
    assert relation["etat"] == "non_resolue"
    assert relation["cible"] == {"reference_native": "tank/donnees", "type_ressource": "zfs_filesystem"}
    assert "relation_non_resolue" in codes(resultat)


def test_nom_natif_ambigu_pour_le_contrat_non_publie(simuler_processus_stockage):
    simuler_processus_stockage(ligne("tank:/absent/enfant"))
    resultat = inventaire()
    assert resultat["statut"] == "partielle"
    assert "tank:/" not in json.dumps(resultat)
    assert codes(resultat) == {"nom_dataset_non_representable", "parent_dataset_non_representable"}


def test_inventaire_vide_observe(simuler_processus_stockage):
    simuler_processus_stockage(b"")
    resultat = inventaire()
    assert resultat["statut"] == "complete" and not codes(resultat)
    assert section(resultat) == {"etat": "connu", "ressources": [], "couverture": "complete", "nombre_rejets": 0}


@pytest.mark.parametrize("stderr,retour,code,couverture", [
    (b"cannot open 'prive': permission denied\n", 1, "permissions_insuffisantes", "inconnue"),
    (b"cannot open 'prive': permission denied\n", 0, "permissions_insuffisantes", "limitee"),
    (b"bad property list: invalid property 'prive'\n", 2, "format_non_supporte", "inconnue"),
    (b"invalid option 'p'\n", 2, "format_non_supporte", "inconnue"),
    (b"message prive\n", 1, "echec_commande", "inconnue"),
    (b"no datasets available\n", 0, "avertissement_zfs_list", "inconnue"),
])
def test_echecs_et_avertissements_sans_inventaire_vide(simuler_processus_stockage, stderr, retour, code, couverture):
    simuler_processus_stockage(b"", stderr, retour)
    resultat = inventaire()
    assert resultat["statut"] == "indisponible" and code in codes(resultat)
    assert section(resultat)["couverture"] == couverture and section(resultat)["ressources"] is None
    assert "prive" not in json.dumps(resultat)


@pytest.mark.parametrize("stderr,code,couverture", [
    (b"source privee\n", "avertissement_zfs_list", "inconnue"),
    (b"cannot open 'prive': permission denied\n", "permissions_insuffisantes", "limitee"),
])
def test_avertissement_avec_lignes_exploitables(simuler_processus_stockage, stderr, code, couverture):
    simuler_processus_stockage(ligne(), stderr)
    resultat = inventaire()
    assert resultat["statut"] == "partielle" and code in codes(resultat)
    assert section(resultat)["couverture"] == couverture and set(par_guid(resultat)) == {"1"}
    assert "prive" not in json.dumps(resultat)


@pytest.mark.parametrize("erreur,code", [
    (FileNotFoundError(), "outil_absent"), (PermissionError("chemin prive"), "permissions_insuffisantes"),
])
def test_recherche_executable_limitee(monkeypatch, erreur, code):
    chemins = []

    def echouer(commande, **kwargs):
        chemins.append(commande[0])
        raise erreur

    monkeypatch.setattr(stockage_processus.subprocess, "Popen", echouer)
    resultat = inventaire()
    assert code in codes(resultat) and section(resultat)["ressources"] is None
    attendus = ["/usr/bin/zfs", "/bin/zfs", "/usr/sbin/zfs", "/sbin/zfs"]
    assert chemins == (attendus if code == "outil_absent" else attendus[:1])
    assert "chemin prive" not in json.dumps(resultat)


def test_plafond_combine_des_flux(simuler_processus_stockage):
    processus, appels, _ = simuler_processus_stockage(ligne(), b"e" * 1024**2)
    resultat = inventaire()
    assert "sortie_trop_grande" in codes(resultat) and section(resultat)["ressources"] is None
    assert len(appels) == 1 and processus.stdout.ferme and processus.stderr.ferme


def test_delai_et_residuel_partage_avec_les_pools(simuler_processus_stockage):
    processus, appels, _ = simuler_processus_stockage(ligne(), bloque=True, delai_flux=True)
    assert "delai_depasse" in codes(inventaire())
    assert processus.attentes == [0.2] and processus.signaux_groupe
    assert stockage_processus._PROCESSUS_RESIDUELS == {"zfs": processus}
    assert "processus_zfs_residuel" in codes(inventaire())
    assert stockage_zfs._collecter_pools_zfs() == (None, "processus_zfs_residuel")
    assert len(appels) == 1
    processus.termine = True
    _, nouveaux_appels, _ = simuler_processus_stockage(ligne())
    assert inventaire()["statut"] == "complete" and len(nouveaux_appels) == 1
    assert stockage_processus._PROCESSUS_RESIDUELS == {}


def test_verrou_partage_avec_les_pools():
    with stockage_processus._VERROU_ZFS:
        assert "collecte_zfs_en_cours" in codes(inventaire())
        assert stockage_zfs._collecter_pools_zfs() == (None, "collecte_zfs_en_cours")


def test_available_independant_du_libre_du_pool(simuler_processus_stockage):
    simuler_processus_stockage(b"tank\t1\t1000\t300\t700\tONLINE\n")
    sections, diagnostics = stockage_zfs._inventaire_pools_zfs()
    assert not diagnostics
    pool, = sections["zfs_pools"]["ressources"]
    simuler_processus_stockage(ligne(available="513"))
    racine = par_guid(inventaire())["1"]
    assert pool["capacites"]["capacite_disponible_octets"]["valeur"] == 700
    assert racine["capacites"]["capacite_disponible_octets"]["valeur"] == "513"
    assert racine["relations"]["valeur"] == []


@pytest.mark.parametrize("mesures", [{"volsize": "0"}, {"volsize": "none"}, {"reservation": "auto"}])
def test_mesure_zvol_invalide(simuler_processus_stockage, mesures):
    simuler_processus_stockage(ligne() + ligne("tank/vol", "2", "volume", **mesures))
    resultat = inventaire()
    assert resultat["statut"] == "partielle"
    assert codes(resultat) == {"mesure_dataset_invalide"}
    assert par_guid(resultat)["2"]["relations"]["valeur"][0]["etat"] == "confirmee"


def test_types_contradictoires_pour_une_meme_identite(simuler_processus_stockage):
    simuler_processus_stockage(ligne() + ligne("tank/vol", "2") + ligne("tank/vol", "2", "volume"))
    resultat = inventaire()
    assert set(par_guid(resultat)) == {"1"}
    assert section(resultat)["nombre_rejets"] == 2
    assert "identites_datasets_zfs_contradictoires" in codes(resultat)


def test_descendants_de_zvol_restent_non_resolus_dans_tout_rapport(simuler_processus_stockage):
    lignes = [
        ligne(), ligne("tank/vol", "2", "volume"), ligne("tank/vol/enfant", "3", used="301"),
        ligne("tank/vol/enfant/documents", "4", used="302"),
        ligne("tank/vol/enfant/documents/profond", "5", used="303"),
        ligne("tank/volume", "6"), ligne("tank/volume/documents", "7"),
    ]
    simuler_processus_stockage(b"".join(lignes))
    resultat = inventaire()
    simuler_processus_stockage(b"".join(reversed(lignes)))
    assert inventaire() == resultat
    assert resultat["statut"] == "partielle"
    assert section(resultat)["couverture"] == "complete" and section(resultat)["nombre_rejets"] == 0
    ressources = par_guid(resultat)
    for guid, parent, used in [
        ("3", "tank/vol", "301"), ("4", "tank/vol/enfant", "302"),
        ("5", "tank/vol/enfant/documents", "303"),
    ]:
        lien, = ressources[guid]["relations"]["valeur"]
        assert lien["etat"] == "non_resolue"
        assert lien["cible"]["reference_native"] == parent
        assert ressources[guid]["capacites"]["capacite_utilisee_octets"]["valeur"] == used
    assert ressources["2"]["relations"]["valeur"][0]["etat"] == "confirmee"
    assert ressources["7"]["relations"]["valeur"][0]["etat"] == "confirmee"
    assert {d["ressource"]["identifiant_natif"] for d in resultat["diagnostics"]
            if d["code"] == "relation_non_resolue"} == {"3", "4", "5"}


@pytest.mark.parametrize("collision", [False, True])
def test_ancetre_non_identifie_ne_prouve_pas_une_incompatibilite(simuler_processus_stockage, collision):
    rapport = ligne() + ligne("tank/vol/enfant", "3") + ligne("tank/vol/enfant/documents", "4")
    if collision:
        rapport += ligne("tank/vol", "2", "volume") + ligne("tank/vol", "5")
    simuler_processus_stockage(rapport)
    resultat = inventaire()
    ressources = par_guid(resultat)
    assert set(ressources) == {"1", "3", "4"}
    assert ressources["3"]["relations"]["valeur"][0]["etat"] == "non_resolue"
    relation, = ressources["4"]["relations"]["valeur"]
    assert relation["etat"] == "confirmee" and relation["cible"] == ressources["3"]["identite"]
    assert section(resultat)["nombre_rejets"] == (2 if collision else 0)


def test_composition_des_declarations_avec_les_collecteurs_linux(simuler_processus_stockage):
    from labpilot import stockage_blocs, stockage_lvm, stockage_montages

    profil, demande = _composer_profil(stockage_blocs, stockage_montages, stockage_lvm, stockage_zfs, datasets)
    assert set(profil.sections) == set(demande)
    assert {"zfs_pools", "zfs_datasets"} <= profil.sections.keys()
    assert {"zfs_pool", "zfs_filesystem", "zfs_zvol"} <= profil.types.keys()
    assert profil.reference_native == _FORMAT_LINUX
    # Valider également un rapport exploitable avec le profil composé, sans les autres collectes.
    simuler_processus_stockage(ligne() + ligne("tank/enfant", "2"))
    sections, diagnostics = datasets._inventaire_datasets_zfs()
    for nom in profil.sections.keys() - sections.keys():
        sections[nom] = {"etat": "non_demande", "ressources": None, "nombre_rejets": 0, "couverture": None}
    resultat = construire_resultat_stockage(profil, dict(_PERIMETRE), _DEMANDE, sections, diagnostics)
    assert resultat["statut"] == "complete"


@pytest.mark.parametrize("parent", ["tank/espace local:2", "tank/" + "a" * 248])
def test_reference_hierarchique_exige_un_format_global_etendu(simuler_processus_stockage, parent):
    simuler_processus_stockage(ligne(parent + "/x"))
    sections, diagnostics = datasets._inventaire_datasets_zfs()
    with pytest.raises(ValueError, match="Identifiant de stockage invalide"):
        construire_resultat_stockage(_COMPOSE, dict(_PERIMETRE), _DEMANDE, sections, diagnostics)
    resultat = construire_resultat_stockage(_PROFIL, dict(_PERIMETRE), _DEMANDE, sections, diagnostics)
    lien, = par_guid(resultat)["1"]["relations"]["valeur"]
    assert lien["etat"] == "non_resolue" and lien["cible"]["reference_native"] == parent
