import json
import subprocess

import pytest

from labpilot.stockage import stockage_processus
from labpilot.stockage.zfs import stockage_zfs
from labpilot.stockage.stockage_contrats import CAPACITE_MAX, construire_resultat_stockage
from labpilot.stockage.linux.stockage_local import _PERIMETRE, _composer_profil


pytestmark = pytest.mark.usefixtures("interdire_commandes_stockage")
_PROFIL, _DEMANDE = _composer_profil(stockage_zfs)


def ligne(nom="tank", guid="4", size="1000", alloc="300", free="700", health="ONLINE"):
    return "\t".join((nom, guid, size, alloc, free, health)).encode() + b"\n"


def inventaire():
    sections, diagnostics = stockage_zfs._inventaire_pools_zfs()
    return construire_resultat_stockage(_PROFIL, dict(_PERIMETRE), _DEMANDE, sections, diagnostics)


def pools(resultat):
    return resultat["sections"]["zfs_pools"]["ressources"]


def codes(resultat):
    return {d["code"] for d in resultat["diagnostics"]}


@pytest.mark.parametrize("etat,sante,disponibilite", [
    ("ONLINE", "sain", "accessible"), ("DEGRADED", "degrade", "accessible"),
    ("FAULTED", "critique", "inaccessible"), ("OFFLINE", "hors_ligne", "inaccessible"),
    ("REMOVED", "hors_ligne", "inaccessible"), ("UNAVAIL", None, "inaccessible"),
])
def test_etats_observes_et_collecte_complete(simuler_processus_stockage, etat, sante, disponibilite):
    simuler_processus_stockage(ligne(health=etat))
    resultat = inventaire()
    pool, = pools(resultat)
    assert resultat["statut"] == "complete" and resultat["diagnostics"] == []
    assert pool["etat_natif"]["valeur"] == etat
    assert pool["sante"]["valeur"] == sante
    assert pool["sante"]["etat"] == ("inconnu" if sante is None else "connu")
    assert pool["disponibilite"]["valeur"] == disponibilite
    assert pool["occupation"]["utilisation_reelle"]["valeur"] == 3000


@pytest.mark.parametrize("etat,natif", [("HEALTHY", None), ("etat-source-prive", None), ("SUSPENDED", "SUSPENDED")])
def test_etat_sans_normalisation_et_pas_d_echo(simuler_processus_stockage, etat, natif):
    simuler_processus_stockage(ligne(health=etat))
    resultat = inventaire()
    pool, = pools(resultat)
    assert resultat["statut"] == "partielle" and codes(resultat) == {"etat_zfs_inconnu"}
    assert resultat["sections"]["zfs_pools"]["couverture"] == "complete"
    assert pool["etat_natif"]["valeur"] == natif
    assert pool["sante"] == pool["disponibilite"] == {"etat": "inconnu", "valeur": None}
    assert "etat-source-prive" not in json.dumps(resultat)


def test_unavail_et_suspended_distinguent_observation_et_completude(simuler_processus_stockage):
    # UNAVAIL établit l'inaccessibilité. La santé reste facultative dans le profil.
    simuler_processus_stockage(ligne(health="UNAVAIL"))
    inaccessible = inventaire()
    pool, = pools(inaccessible)
    assert pool["etat_natif"]["etat"] == "connu"
    assert pool["sante"]["etat"] == "inconnu"
    assert pool["disponibilite"]["valeur"] == "inaccessible"
    assert inaccessible["statut"] == "complete" and inaccessible["diagnostics"] == []

    # SUSPENDED est observé, mais sans failmode on ne sait pas si les lectures sont
    # encore possibles. Le diagnostic limite la complétude, même avec la couverture complète.
    simuler_processus_stockage(ligne(health="SUSPENDED"))
    suspendu = inventaire()
    pool, = pools(suspendu)
    assert pool["etat_natif"]["etat"] == "connu" and pool["etat_natif"]["valeur"] == "SUSPENDED"
    assert pool["sante"] == pool["disponibilite"] == {"etat": "inconnu", "valeur": None}
    assert suspendu["sections"]["zfs_pools"]["couverture"] == "complete"
    assert suspendu["statut"] == "partielle"
    diagnostic, = suspendu["diagnostics"]
    assert diagnostic["code"] == "etat_zfs_inconnu" and diagnostic["niveau"] == "limitation"


def test_commande_fixe_environnement_et_lanceur_commun(simuler_processus_stockage):
    processus, appels, tailles = simuler_processus_stockage(ligne())
    inventaire()
    assert appels == [((('/usr/bin/zpool', 'list', '-H', '-p', '-o', 'name,guid,size,alloc,free,health'),), {
        "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "shell": False,
        "env": {"LC_ALL": "C", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}, "cwd": "/", "start_new_session": True,
    })]
    assert len(processus.attentes) == 1 and 0 <= processus.attentes[0] <= 2
    assert processus.verifications_groupe == [processus.pid]
    assert processus.stdout.ferme and processus.stderr.ferme
    assert max(taille for demandes in tailles.values() for taille in demandes) <= 65536


def test_capacites_entieres_et_provenance_du_taux(simuler_processus_stockage):
    total = CAPACITE_MAX
    alloue = 2**127 + 100
    # valid_char() autorise l'espace ASCII et les deux-points. Le séparateur est la tabulation.
    simuler_processus_stockage(ligne("Pool local:1", str(2**64 - 1), str(total), str(alloue), str(total - alloue)))
    pool, = pools(json.loads(json.dumps(inventaire())))
    assert pool["identite"]["identifiant_natif"] == str(2**64 - 1)
    assert pool["attributs"]["nom"]["valeur"] == "Pool local:1"
    capacites = pool["capacites"]
    assert {nom: info["valeur"] for nom, info in capacites.items()} == {
        "capacite_totale_octets": str(total), "capacite_utilisee_octets": str(alloue),
        "capacite_disponible_octets": str(total - alloue),
    }
    mesure = {"ressource": pool["identite"], "portee": "allocation_pool_zfs", "nature": "logique"}
    for information in capacites.values():
        assert information["provenance"]["perimetre_mesure"] == mesure
        assert information["provenance"]["methode"] == "zpool_list"
        assert information["provenance"]["observation"] == "zpool-list-1"
    taux = pool["occupation"]["utilisation_reelle"]
    assert taux["valeur"] == 5000 and taux["provenance"]["operandes"] == {
        "numerateur": {"champ": "capacite_utilisee_octets", "perimetre_mesure": mesure},
        "denominateur": {"champ": "capacite_totale_octets", "perimetre_mesure": mesure},
    }


@pytest.mark.parametrize("size,alloc,free,attendu,diagnostic", [
    ("0", "0", "0", None, "taux_indetermine"), ("3", "1", "2", 3333, None),
    ("1000", "0", "1000", 0, None), ("-", "30", "70", None, None), ("", "30", "70", None, None),
    ("100", "30", "-", 3000, None), ("100", "30", "100.5", 3000, "mesures_zfs_invalides"),
    ("100", "80", "30", None, "capacites_zfs_incoherentes"),
    ("100", "110", "0", None, "capacites_zfs_incoherentes"),
    ("100", "-", "101", None, "capacites_zfs_incoherentes"),
])
def test_mesures_partielles_et_coherence_sans_recalcul_du_libre(
    simuler_processus_stockage, size, alloc, free, attendu, diagnostic,
):
    simuler_processus_stockage(ligne(size=size, alloc=alloc, free=free))
    resultat = inventaire()
    pool, = pools(resultat)
    assert pool["occupation"]["utilisation_reelle"]["valeur"] == attendu
    assert pool["capacites"]["capacite_disponible_octets"]["valeur"] == (free if free.isdecimal() else None)
    assert pool["capacites"]["capacite_utilisee_octets"]["valeur"] == (alloc if alloc.isdecimal() else None)
    assert codes(resultat) == ({diagnostic} if diagnostic else set())
    attendu_complet = all(texte.isdecimal() for texte in (size, alloc, free)) and diagnostic != "capacites_zfs_incoherentes"
    assert resultat["statut"] == ("complete" if attendu_complet else "partielle")


@pytest.mark.parametrize("taille", ["-1", "+1", "1.0", "1e3", "12K", " 100", "١٠٠", str(2**128)])
def test_mesure_invalide_conserve_les_autres_champs(simuler_processus_stockage, taille):
    simuler_processus_stockage(ligne(size=taille))
    resultat = inventaire()
    pool, = pools(resultat)
    assert resultat["statut"] == "partielle" and codes(resultat) == {"mesures_zfs_invalides"}
    assert pool["capacites"]["capacite_totale_octets"] == {"etat": "inconnu", "valeur": None}
    assert pool["capacites"]["capacite_utilisee_octets"]["valeur"] == "300"
    assert pool["etat_natif"]["valeur"] == "ONLINE"


def test_compteurs_absents_sur_pool_indisponible(simuler_processus_stockage):
    simuler_processus_stockage(ligne(size="-", alloc="-", free="-", health="UNAVAIL"))
    resultat = inventaire()
    pool, = pools(resultat)
    assert resultat["statut"] == "partielle" and pool["disponibilite"]["valeur"] == "inaccessible"
    assert all(info == {"etat": "inconnu", "valeur": None} for info in pool["capacites"].values())
    assert "mesures_zfs_invalides" not in codes(resultat)


@pytest.mark.parametrize("invalide", [
    ligne(guid=str(2**64)), ligne(guid="-1"), ligne(guid="+1"), ligne(guid="1e3"), ligne(guid="١"),
    ligne(guid=""), ligne(nom="/dev/chemin-confidentiel"), ligne(nom="tank/enfant"), ligne(nom="5tank"),
    ligne(nom="mirror"), ligne(nom="raidz"), ligne(nom="draid"), ligne(nom="tank*"), ligne(nom="tânk"),
    ligne(nom="tank\rsecret"), b"tank\t50\n", b"\xff\n", b"\n",
    ligne()[:-1] + b"\tsupplement\n",
])
def test_ligne_rejetee_preserve_les_pools_valides(simuler_processus_stockage, invalide):
    simuler_processus_stockage(invalide + ligne("valide", "7"))
    resultat = inventaire()
    assert resultat["statut"] == "partielle" and resultat["sections"]["zfs_pools"]["couverture"] == "limitee"
    assert resultat["sections"]["zfs_pools"]["nombre_rejets"] == 1
    assert {"lignes_rejetees", "couverture_limitee"} == codes(resultat)
    assert [pool["identite"]["identifiant_natif"] for pool in pools(resultat)] == ["7"]
    assert "confidentiel" not in json.dumps(resultat)


@pytest.mark.parametrize("longueur", [129, 239])
def test_nom_valide_hors_borne_descriptive_garde_identite_et_mesures(simuler_processus_stockage, longueur):
    nom = "A" * longueur
    simuler_processus_stockage(ligne(nom))
    resultat = inventaire()
    pool, = pools(resultat)
    assert resultat["statut"] == "partielle" and codes(resultat) == {"nom_pool_non_representable"}
    assert pool["identite"]["identifiant_natif"] == "4"
    assert pool["attributs"]["nom"]["etat"] == "inconnu" and nom not in json.dumps(resultat)
    assert pool["capacites"]["capacite_totale_octets"]["valeur"] == "1000"


def test_longueur_maximale_native_comptee_en_octets_ascii(simuler_processus_stockage):
    # pool_namecheck() refuse strlen >= 256 - 2 - 2 * strlen("$ORIGIN"), soit 240.
    nom = "A" * 128
    simuler_processus_stockage(ligne(nom) + ligne("B" * 240, "5"))
    resultat = inventaire()
    pool, = pools(resultat)
    assert pool["attributs"]["nom"]["valeur"] == nom
    assert resultat["sections"]["zfs_pools"]["nombre_rejets"] == 1
    assert codes(resultat) == {"lignes_rejetees", "couverture_limitee"}


def test_noms_de_pools_existants_acceptes_malgre_les_regles_de_creation(simuler_processus_stockage):
    simuler_processus_stockage(ligne("mirror-pool", "4") + ligne("log", "5") + ligne("spare", "6"))
    resultat = inventaire()
    assert resultat["statut"] == "complete"
    assert [pool["attributs"]["nom"]["valeur"] for pool in pools(resultat)] == ["mirror-pool", "log", "spare"]


def test_doublons_identiques_guid_canonique_et_ordre(simuler_processus_stockage):
    lignes = [ligne("tank", "004"), ligne("media", "2"), ligne("tank", "4"), ligne("media", "2")]
    simuler_processus_stockage(b"".join(lignes))
    resultat = inventaire()
    assert resultat["statut"] == "complete"
    assert [pool["identite"]["identifiant_natif"] for pool in pools(resultat)] == ["2", "4"]
    simuler_processus_stockage(b"".join(reversed(lignes)))
    assert json.dumps(inventaire()) == json.dumps(resultat)


def test_collisions_de_nom_et_guid_independantes_de_l_ordre(simuler_processus_stockage):
    lignes = [ligne("tank", "4"), ligne("tank", "5"), ligne("autre", "5"), ligne("autre", "6"),
              ligne("contradictoire", "8"), ligne("contradictoire", "8", alloc="10"), ligne("valide", "7")]
    simuler_processus_stockage(b"".join(lignes))
    resultat = inventaire()
    assert resultat["statut"] == "partielle" and resultat["sections"]["zfs_pools"]["nombre_rejets"] == 6
    assert {"lignes_rejetees", "identites_zfs_contradictoires", "couverture_limitee"} == codes(resultat)
    assert [pool["identite"]["identifiant_natif"] for pool in pools(resultat)] == ["7"]
    simuler_processus_stockage(b"".join(reversed(lignes)))
    assert json.dumps(inventaire()) == json.dumps(resultat)


def test_rejet_integral_ne_signifie_pas_inventaire_vide(simuler_processus_stockage):
    simuler_processus_stockage(ligne("tank", "4") + ligne("autre", "4"))
    resultat = inventaire()
    assert resultat["statut"] == "indisponible" and pools(resultat) is None
    assert resultat["sections"]["zfs_pools"]["nombre_rejets"] == 2


def test_inventaire_vide_script_e_silencieux(simuler_processus_stockage):
    simuler_processus_stockage(b"")
    resultat = inventaire()
    assert resultat["statut"] == "complete" and resultat["diagnostics"] == []
    assert resultat["sections"]["zfs_pools"] == {
        "etat": "connu", "couverture": "complete", "ressources": [], "nombre_rejets": 0,
    }


@pytest.mark.parametrize("stdout,stderr,retour,code,etat,couverture", [
    (b"no pools available\n", b"", 0, "format_non_supporte", "indisponible", "inconnue"),
    (b"", b"no pools available\n", 1, "echec_commande", "indisponible", "inconnue"),
    (b"", b"no pools available\n", 0, "avertissement_zpool", "inconnu", "inconnue"),
    (b"", b"avertissement: chemin-confidentiel", 0, "avertissement_zpool", "inconnu", "inconnue"),
    (b"", b"zpool: cannot open 'prive': permission denied\n", 0, "permissions_insuffisantes", "inconnu", "limitee"),
    (b"", b"zpool: cannot open 'prive': Permission denied\n", 1, "permissions_insuffisantes", "indisponible", "inconnue"),
    (b"", b"invalid property 'prive'\n", 2, "format_non_supporte", "indisponible", "inconnue"),
    (b"", b"zpool: invalid option 'p'\n", 2, "format_non_supporte", "indisponible", "inconnue"),
])
def test_absence_de_donnees_avec_diagnostic_n_est_pas_un_inventaire_vide(
    simuler_processus_stockage, stdout, stderr, retour, code, etat, couverture,
):
    simuler_processus_stockage(stdout, stderr, retour)
    resultat = inventaire()
    assert resultat["statut"] == "indisponible" and code in codes(resultat)
    assert resultat["sections"]["zfs_pools"] == {
        "etat": etat, "couverture": couverture, "ressources": None, "nombre_rejets": 0,
    }
    assert all(texte not in json.dumps(resultat) for texte in ("no pools available", "Permission denied", "confidentiel", "prive"))


def test_resultat_exploitable_malgre_avertissement(simuler_processus_stockage):
    simuler_processus_stockage(ligne(), b"restriction privee")
    resultat = inventaire()
    assert resultat["statut"] == "partielle" and len(pools(resultat)) == 1
    assert resultat["sections"]["zfs_pools"]["couverture"] == "inconnue"
    assert "avertissement_zpool" in codes(resultat) and "privee" not in json.dumps(resultat)


@pytest.mark.parametrize("erreur,diagnostic", [
    (FileNotFoundError(), "outil_absent"), (PermissionError("prive"), "permissions_insuffisantes"),
])
def test_echec_lancement_et_chemins_de_confiance(monkeypatch, erreur, diagnostic):
    chemins = []

    def executer(commande, **kwargs):
        chemins.append(commande[0])
        raise erreur

    monkeypatch.setattr(stockage_processus.subprocess, "Popen", executer)
    resultat = inventaire()
    assert resultat["statut"] == "indisponible" and diagnostic in codes(resultat)
    assert pools(resultat) is None and "prive" not in json.dumps(resultat)
    attendus = ["/usr/bin/zpool", "/bin/zpool", "/usr/sbin/zpool", "/sbin/zpool"]
    assert chemins == (attendus if diagnostic == "outil_absent" else attendus[:1])


@pytest.mark.parametrize("stdout,stderr", [(b"x", b"a" * 1024**2), (b"a" * (1024**2 + 1), b"")])
def test_plafond_combine_des_flux(simuler_processus_stockage, stdout, stderr):
    processus, _, _ = simuler_processus_stockage(stdout, stderr)
    resultat = inventaire()
    assert "sortie_trop_grande" in codes(resultat) and pools(resultat) is None
    assert processus.stdout.ferme and processus.stderr.ferme and processus.signaux_groupe


def test_delai_et_residuel_suspendent_uniquement_zfs(simuler_processus_stockage):
    processus, appels, _ = simuler_processus_stockage(ligne(), bloque=True, delai_flux=True)
    assert "delai_depasse" in codes(inventaire())
    assert processus.attentes == [0.2] and processus.signaux_groupe
    assert processus.stdout.ferme and processus.stderr.ferme
    assert stockage_processus._PROCESSUS_RESIDUELS == {"zfs": processus}
    assert "processus_zfs_residuel" in codes(inventaire()) and len(appels) == 1
    assert stockage_processus._famille_disponible("lsblk")
    processus.termine = True
    _, nouveaux_appels, _ = simuler_processus_stockage(ligne())
    assert inventaire()["statut"] == "complete" and len(nouveaux_appels) == 1
    assert stockage_processus._PROCESSUS_RESIDUELS == {}


def test_un_verrou_zfs_occupe_refuse_un_second_lancement():
    with stockage_processus._VERROU_ZFS:
        resultat = inventaire()
    assert "collecte_zfs_en_cours" in codes(resultat) and pools(resultat) is None


@pytest.mark.parametrize("ligne,indices", [
    (b"tank", {("tank", None)}),
    (b"a" * 239, {("a" * 239, None)}),
    (b"a" * 240, set()),
    (b"mirror", set()),
    (b"tank\xff", set()),
])
def test_ligne_pool_a_un_seul_champ(ligne, indices):
    lignes, rejets, contradictoires, (acceptes, rejetes) = stockage_zfs._indexer_pools(ligne)
    assert lignes == {} and acceptes == set()
    assert rejets == 1 and not contradictoires
    assert rejetes == indices
