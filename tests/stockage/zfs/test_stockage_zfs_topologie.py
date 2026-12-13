import json
import subprocess

import pytest

from labpilot.stockage import stockage_processus
from labpilot.stockage.zfs import stockage_zfs, stockage_zfs_datasets, stockage_zfs_topologie as topologie
from labpilot.stockage.stockage_contrats import construire_resultat_stockage
from labpilot.stockage.linux.stockage_local import _PERIMETRE, _composer_profil


pytestmark = pytest.mark.usefixtures("interdire_commandes_stockage")
_PROFIL, _DEMANDE = _composer_profil(topologie)
_VERSION = {"command": "zpool status", "vers_major": 0, "vers_minor": 1}


def vdev(nom, guid, genre="disk", etat="ONLINE", **champs):
    return {"name": nom, "guid": guid, "vdev_type": genre, "state": etat, **champs}


def arbre(*noeuds):
    return {noeud["name"]: noeud for noeud in noeuds}


def pool(nom="tank", guid="1", enfants=None, **classes):
    if enfants is None:
        enfants = arbre(vdev("sda", "2"))
    return {"name": nom, "guid": guid, "state": "ONLINE", "status": "OK",
            "vdevs": {nom: {"name": nom, "total_space": "1.82T", "vdevs": enfants}}, **classes}


def rapport(*pools, version=None):
    return json.dumps({"output_version": _VERSION if version is None else version, "pools": arbre(*pools)}).encode()


def inventaire():
    sections, diagnostics = topologie._inventaire_topologie_zfs()
    return construire_resultat_stockage(_PROFIL, dict(_PERIMETRE), _DEMANDE, sections, diagnostics)


def section(resultat):
    return resultat["sections"]["zfs_vdevs"]


def codes(resultat):
    return {diagnostic["code"] for diagnostic in resultat["diagnostics"]}


def ressources(resultat):
    return {r["identite"]["identifiant_natif"]: r for r in section(resultat)["ressources"]}


def genre(ressource):
    return ressource["attributs"]["genre_bloc"]["valeur"]


def test_commande_fixe_racine_de_pool_et_disque(simuler_processus_stockage):
    processus, appels, _ = simuler_processus_stockage(rapport(pool()))
    resultat = inventaire()
    assert resultat["statut"] == "complete" and codes(resultat) == set()
    assert set(ressources(resultat)) == {"1:2"}
    disque = ressources(resultat)["1:2"]
    assert genre(disque) == "data.disk" and disque["relations"]["valeur"] == []
    assert appels == [((('/usr/bin/zpool', 'status', '-j'),), {
        "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "shell": False,
        "env": {"LC_ALL": "C", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}, "cwd": "/", "start_new_session": True,
    })]
    assert len(processus.attentes) == 1 and 0 <= processus.attentes[0] <= 2
    assert processus.stdout.ferme and processus.stderr.ferme


@pytest.mark.parametrize("type_vdev,nom", [
    ("mirror", "mirror-0"), ("raidz", "raidz2-0"), ("draid", "draid1:2d:4c:1s-0"),
    ("replacing", "replacing-0"), ("spare", "spare-0"),
])
def test_groupes_imbriques_et_parents_confirmes(simuler_processus_stockage, type_vdev, nom):
    bilan = vdev(nom, "10", type_vdev, "DEGRADED",
                 vdevs=arbre(vdev("sda", "11", etat="CANT_OPEN"), vdev("sdb", "12")))
    simuler_processus_stockage(rapport(pool(enfants=arbre(bilan, vdev("sdc", "13")))))
    resultat = inventaire()
    index = ressources(resultat)
    assert resultat["statut"] == "complete"
    assert genre(index["1:10"]) == f"data.{type_vdev}"
    assert index["1:10"]["sante"]["valeur"] == "degrade"
    assert index["1:11"]["disponibilite"]["valeur"] == "inaccessible"
    assert index["1:11"]["sante"]["etat"] == "inconnu"
    assert index["1:12"]["sante"]["valeur"] == "sain"
    for identifiant in ("1:11", "1:12"):
        lien, = index[identifiant]["relations"]["valeur"]
        assert lien["etat"] == "confirmee" and lien["cible"] == index["1:10"]["identite"]
        assert lien["provenance"]["preuve"] == "imbrication_zpool_status"
    assert index["1:13"]["relations"]["valeur"] == []


def test_classes_sep_alimentation_et_secours(simuler_processus_stockage):
    classes = {
        "logs": arbre(vdev("log-disk", "3", **{"class": "log"})),
        "special": arbre(vdev("mirror-1", "4", "mirror", vdevs=arbre(vdev("special-leaf", "5", **{"class": "normal"})))),
        "dedup": arbre(vdev("ddt", "6", **{"class": "dedup"})),
        "l2cache": arbre(vdev("cache-disk", "7", **{"class": "l2cache"})),
        "spares": arbre(vdev("spare-disk", "8", etat="AVAIL", **{"class": "spare"}),
                        vdev("spare-externe", "9", etat="INUSE", used_by="pool-confidentiel")),
    }
    simuler_processus_stockage(rapport(pool(**classes)))
    resultat = inventaire()
    assert resultat["statut"] == "complete"
    index = ressources(resultat)
    assert [genre(index[f"1:{guid}"]) for guid in range(2, 10)] == [
        "data.disk", "log.disk", "special.mirror", "special.disk", "dedup.disk", "cache.disk", "spare.disk", "spare.disk",
    ]
    disponible, utilise = index["1:8"], index["1:9"]
    assert disponible["etat_natif"]["valeur"] == "AVAIL" and disponible["disponibilite"]["valeur"] == "accessible"
    assert utilise["etat_natif"]["valeur"] == "INUSE" and utilise["disponibilite"]["valeur"] is None
    assert disponible["etat_administratif"]["etat"] == utilise["etat_administratif"]["etat"] == "non_demande"
    assert "pool-confidentiel" not in json.dumps(resultat)


@pytest.mark.parametrize("etat_actif,disponibilite,sante", [
    ("ONLINE", "accessible", "sain"), ("DEGRADED", "accessible", "degrade"),
    ("CANT_OPEN", "inaccessible", None), ("UNKNOWN", None, None), (None, None, None),
])
def test_secours_actif_affiche_deux_fois_dans_le_meme_pool(
    simuler_processus_stockage, etat_actif, disponibilite, sante,
):
    actif = vdev("secours", "4", etat=etat_actif, **{"class": "spare"})
    if etat_actif is None:
        del actif["state"]
    groupe = vdev("spare-0", "3", "spare", vdevs=arbre(vdev("ancien", "2", etat="REMOVED"), actif))
    simuler_processus_stockage(rapport(pool(enfants=arbre(groupe), spares=arbre(vdev("secours", "4", etat="INUSE")))))
    resultat = inventaire()
    index = ressources(resultat)
    assert set(index) == {"1:2", "1:3", "1:4"}
    assert resultat["statut"] == ("partielle" if disponibilite is None else "complete")
    assert ("etat_vdev_inconnu" in codes(resultat)) == (disponibilite is None)
    assert index["1:4"]["etat_natif"]["valeur"] == etat_actif
    assert index["1:4"]["disponibilite"]["valeur"] == disponibilite
    assert index["1:4"]["sante"]["valeur"] == sante
    assert genre(index["1:4"]) == "spare.disk"
    lien, = index["1:4"]["relations"]["valeur"]
    assert lien["cible"] == index["1:3"]["identite"]


def test_secours_partage_entre_pools_et_guid_maximal(simuler_processus_stockage):
    grand = str(2**64 - 1)
    spares = arbre(vdev("sda", grand, etat="AVAIL"))
    simuler_processus_stockage(rapport(pool(guid=grand, spares=spares), pool("autre", "7", spares=spares)))
    resultat = inventaire()
    assert resultat["statut"] == "complete"
    assert set(ressources(resultat)) == {f"{grand}:2", f"{grand}:{grand}", "7:2", f"7:{grand}"}


@pytest.mark.parametrize("etat,disponibilite,sante,natif", [
    ("OFFLINE", "inaccessible", "hors_ligne", "OFFLINE"), ("REMOVED", "inaccessible", "hors_ligne", "REMOVED"),
    ("CLOSED", "inaccessible", None, "CLOSED"), ("FAULTED", "inaccessible", "critique", "FAULTED"),
    ("UNKNOWN", None, None, "UNKNOWN"), ("UNAVAIL", None, None, None),
    ("source-privee", None, None, None),
])
def test_etats_natifs_effectifs(simuler_processus_stockage, etat, disponibilite, sante, natif):
    simuler_processus_stockage(rapport(pool(enfants=arbre(vdev("sda", "2", etat=etat)))))
    resultat = inventaire()
    disque = ressources(resultat)["1:2"]
    assert disque["etat_natif"]["valeur"] == natif
    assert disque["sante"]["valeur"] == sante and disque["disponibilite"]["valeur"] == disponibilite
    assert ("etat_vdev_inconnu" in codes(resultat)) == (disponibilite is None)
    assert "source-privee" not in json.dumps(resultat)


def test_absence_de_preuve_bloc_et_confidentialite(simuler_processus_stockage):
    disque = vdev("nom-prive", "2", path="/dev/disk/by-id/serial-prive", devid="wwn-prive",
                  phys_path="pci-prive", alloc_space="1.82T", phys_space="500G", total_space="123",
                  aux="message-prive")
    fichier = vdev("fichier-prive", "3", "file", path="/chemin-prive")
    simuler_processus_stockage(rapport(pool(enfants=arbre(disque, fichier))))
    resultat = inventaire()
    assert resultat["statut"] == "complete"
    index = ressources(resultat)
    assert all(r["capacites"] == {} for r in index.values())
    lien, = index["1:2"]["relations"]["valeur"]
    assert lien["etat"] == "non_resolue" and lien["cible"] == {"reference_native": "1:2"}
    assert index["1:3"]["relations"]["valeur"] == []
    assert "prive" not in json.dumps(resultat) and "1.82T" not in json.dumps(resultat)


def test_collision_et_enfant_du_parent_rejete_ordre_deterministe(simuler_processus_stockage):
    noeuds = [vdev("mirror-0", "3", "mirror", vdevs=arbre(vdev("enfant", "4"))),
              vdev("alias", "0003"), vdev("valide", "5")]
    simuler_processus_stockage(rapport(pool(enfants=arbre(*noeuds))))
    resultat = inventaire()
    simuler_processus_stockage(rapport(pool(enfants=arbre(*reversed(noeuds)))))
    assert inventaire() == resultat
    assert resultat["statut"] == "partielle" and section(resultat)["nombre_rejets"] == 2
    assert "identites_vdevs_contradictoires" in codes(resultat)
    lien, = ressources(resultat)["1:4"]["relations"]["valeur"]
    assert lien["etat"] == "non_resolue" and lien["cible"]["reference_native"] == "1:3"


def test_cycle_par_repetition_d_identite_et_conservation_des_branches(simuler_processus_stockage):
    cycle = vdev("mirror-0", "3", "mirror", vdevs=arbre(vdev("disque", "3")))
    simuler_processus_stockage(rapport(pool(enfants=arbre(cycle, vdev("independant", "5")))))
    resultat = inventaire()
    assert set(ressources(resultat)) == {"1:5"}
    assert "identites_vdevs_contradictoires" in codes(resultat)


def test_guid_pool_contradictoire_meme_si_les_vdevs_sont_distincts(simuler_processus_stockage):
    simuler_processus_stockage(rapport(pool(), pool("collision", "01", arbre(vdev("autre", "8"))), pool("intact", "7")))
    resultat = inventaire()
    assert set(ressources(resultat)) == {"7:2"} and section(resultat)["nombre_rejets"] == 2
    assert "identites_vdevs_contradictoires" in codes(resultat)


@pytest.mark.parametrize("noeud", [
    [], {"name": "invalide", "guid": "3"}, vdev("invalide", 3), vdev("invalide", "0"),
    vdev("invalide", str(2**64)), vdev("invalide", "3", etat=True),
    vdev("invalide", "3", **{"class": ["normal"]}), vdev("invalide", "3", parent="sda"),
    vdev("invalide", "3", **{"class": "log"}),
])
def test_rejet_localise_preserve_les_branches_valides(simuler_processus_stockage, noeud):
    simuler_processus_stockage(rapport(pool(enfants={**arbre(vdev("bon", "2")), "invalide": noeud})))
    resultat = inventaire()
    assert set(ressources(resultat)) == {"1:2"}
    assert section(resultat)["nombre_rejets"] == 1 and section(resultat)["couverture"] == "limitee"


@pytest.mark.parametrize("enfants", [[], "invalide", None, {}])
def test_enfants_inexploitables_conservent_identite_du_groupe(simuler_processus_stockage, enfants):
    groupe = vdev("mirror-0", "3", "mirror", vdevs=enfants)
    simuler_processus_stockage(rapport(pool(enfants=arbre(groupe))))
    resultat = inventaire()
    assert set(ressources(resultat)) == {"1:3"} and section(resultat)["nombre_rejets"] == 1


def test_profondeur_bornee(simuler_processus_stockage):
    noeud = vdev("fond", "90")
    for profondeur in range(topologie._PROFONDEUR_MAX):
        noeud = vdev(f"mirror-{profondeur}", str(profondeur + 2), "mirror", vdevs=arbre(noeud))
    simuler_processus_stockage(rapport(pool(enfants=arbre(noeud))))
    resultat = inventaire()
    assert "1:90" not in ressources(resultat) and section(resultat)["nombre_rejets"] == 1


@pytest.mark.parametrize("texte", [
    b"", b"no pools available\n", b"{}", b"\xff", b'{"a":1,"a":2}', b'{"pools":{"a":1,"a":2}}',
    b'{"pools": NaN}', b'{"pools":1e9999}', b"[" * 1500 + b"]" * 1500,
    b'{"output_version":{"command":"zpool status","vers_major":false,"vers_minor":1},"pools":{}}',
    b'{"output_version":{"command":"zpool status","vers_major":0,"vers_minor":1},"pools":[]}',
    b'{"output_version":{"command":"zpool list","vers_major":0,"vers_minor":1},"pools":{}}',
])
def test_document_non_reconnu_n_est_pas_un_inventaire_vide(simuler_processus_stockage, texte):
    simuler_processus_stockage(texte)
    resultat = inventaire()
    assert resultat["statut"] == "indisponible"
    assert "structure_invalide" in codes(resultat) and section(resultat)["ressources"] is None


def test_rejet_integral_de_branches(simuler_processus_stockage):
    simuler_processus_stockage(rapport(pool(enfants={})))
    resultat = inventaire()
    assert resultat["statut"] == "indisponible"
    assert section(resultat)["nombre_rejets"] == 1 and section(resultat)["ressources"] is None


def test_inventaire_vide_reel_et_version_non_supportee(simuler_processus_stockage):
    simuler_processus_stockage(rapport())
    resultat = inventaire()
    assert resultat["statut"] == "complete" and section(resultat)["ressources"] == []
    simuler_processus_stockage(rapport(version={**_VERSION, "vers_minor": 2}))
    resultat = inventaire()
    assert resultat["statut"] == "indisponible" and "format_non_supporte" in codes(resultat)


@pytest.mark.parametrize("stderr,retour,code,couverture", [
    (b"invalid option 'j'\n", 2, "format_non_supporte", "inconnue"),
    (b"cannot open 'prive': Permission denied\n", 1, "permissions_insuffisantes", "inconnue"),
    (b"cannot open 'prive': Permission denied\n", 0, "permissions_insuffisantes", "limitee"),
    (b"warning prive\n", 0, "avertissement_zpool_status", "inconnue"),
    (b"erreur prive\n", 1, "echec_commande", "inconnue"),
])
def test_erreurs_et_avertissements_sans_repli(simuler_processus_stockage, stderr, retour, code, couverture):
    _, appels, _ = simuler_processus_stockage(rapport(pool()), stderr, retour)
    resultat = inventaire()
    assert len(appels) == 1 and code in codes(resultat) and section(resultat)["couverture"] == couverture
    assert resultat["statut"] == ("indisponible" if retour else "partielle")
    assert "prive" not in json.dumps(resultat)


def test_outil_absent_chemins_de_confiance(monkeypatch):
    commandes = []

    def absent(commande, **kwargs):
        commandes.append(commande)
        raise FileNotFoundError

    monkeypatch.setattr(stockage_processus.subprocess, "Popen", absent)
    assert "outil_absent" in codes(inventaire())
    assert commandes == [(f"{rep}/zpool", "status", "-j") for rep in ("/usr/bin", "/bin", "/usr/sbin", "/sbin")]


def test_plafond_combine_des_flux(simuler_processus_stockage):
    processus, appels, _ = simuler_processus_stockage(rapport(pool()), b"x" * 1024**2)
    assert "sortie_trop_grande" in codes(inventaire()) and len(appels) == 1
    assert processus.stdout.ferme and processus.stderr.ferme


def test_delai_et_residuel_partages(simuler_processus_stockage):
    processus, appels, _ = simuler_processus_stockage(rapport(pool()), bloque=True, delai_flux=True)
    assert "delai_depasse" in codes(inventaire())
    assert processus.attentes == [0.2] and processus.signaux_groupe
    assert stockage_processus._PROCESSUS_RESIDUELS == {"zfs": processus}
    for collecter in (stockage_zfs._collecter_pools_zfs, stockage_zfs_datasets._collecter_datasets_zfs,
                      topologie._collecter_topologie_zfs):
        assert collecter() == (None, "processus_zfs_residuel")
    assert len(appels) == 1
    processus.termine = True
    simuler_processus_stockage(rapport(pool()))
    assert inventaire()["statut"] == "complete" and stockage_processus._PROCESSUS_RESIDUELS == {}


def test_verrou_et_composition_avec_les_autres_modules_zfs():
    profil, demande = _composer_profil(stockage_zfs, stockage_zfs_datasets, topologie)
    assert set(profil.sections) == set(demande) == {"zfs_pools", "zfs_datasets", "zfs_vdevs"}
    with stockage_processus._VERROU_ZFS:
        for collecter in (stockage_zfs._collecter_pools_zfs, stockage_zfs_datasets._collecter_datasets_zfs,
                          topologie._collecter_topologie_zfs):
            assert collecter() == (None, "collecte_zfs_en_cours")


def test_type_inconnu_conserve_identite_sans_divulguer_le_libelle(simuler_processus_stockage):
    simuler_processus_stockage(rapport(pool(enfants=arbre(vdev("disque", "2", "type-prive")))))
    resultat = inventaire()
    assert resultat["statut"] == "partielle" and section(resultat)["couverture"] == "complete"
    assert genre(ressources(resultat)["1:2"]) is None
    assert codes(resultat) == {"classification_vdev_inconnue"}
    assert "type-prive" not in json.dumps(resultat)


@pytest.mark.parametrize("champs", [{"path": "/dev/disk/by-id/autre"}, {"used_by": "autre-pool"}])
def test_secours_en_conflit_avec_l_arbre_actif(simuler_processus_stockage, champs):
    groupe = vdev("spare-0", "3", "spare", vdevs=arbre(
        vdev("secours", "4", path="/dev/disk/by-id/secours"), vdev("ancien", "5"),
    ))
    simuler_processus_stockage(rapport(pool(enfants=arbre(groupe), spares=arbre(
        vdev("secours", "4", etat="INUSE", **champs),
    ))))
    resultat = inventaire()
    assert set(ressources(resultat)) == {"1:3", "1:5"}
    assert section(resultat)["nombre_rejets"] == 2
    assert "identites_vdevs_contradictoires" in codes(resultat)


def test_doublons_identiques_sans_relations_dupliquees():
    observation = topologie._Vdev("disque", "disk", "data", "ONLINE", None, None, False, False, False)
    index, rejets, conflit = topologie._resoudre_identites({"1:2": [observation, observation]}, {"1": 1}, 0)
    assert index == {"1:2": observation} and rejets == 0 and not conflit


@pytest.mark.parametrize("champ", [{"class": "dedup"}, {"state": "AVAIL"}])
def test_secours_reserve_incompatible_avec_imbrication_ou_etat(simuler_processus_stockage, champ):
    actif = vdev("secours", "4", **{"class": "spare"})
    reserve = {**vdev("secours", "4", etat="INUSE"), **champ}
    groupe = vdev("spare-0", "3", "spare", vdevs=arbre(actif))
    simuler_processus_stockage(rapport(pool(enfants=arbre(groupe), spares=arbre(reserve))))
    resultat = inventaire()
    assert resultat["statut"] == "partielle"
    assert section(resultat)["couverture"] == "limitee"
    if "class" in champ:
        assert ressources(resultat)["1:4"]["etat_natif"]["valeur"] == "ONLINE"
    else:
        assert "identites_vdevs_contradictoires" in codes(resultat)
        assert "1:4" not in ressources(resultat)


@pytest.mark.parametrize("chemin_actif,chemin_reserve", [(None, "/dev/sdz"), ("/dev/sdz", None)])
def test_secours_rapproche_avec_un_seul_chemin(simuler_processus_stockage, chemin_actif, chemin_reserve):
    actif = vdev("secours", "4", etat="ONLINE")
    reserve = vdev("secours", "4", etat="INUSE", **{"class": "spare"})
    for noeud, chemin in ((actif, chemin_actif), (reserve, chemin_reserve)):
        if chemin:
            noeud["path"] = chemin
    groupe = vdev("spare-0", "3", "spare", vdevs=arbre(actif))
    simuler_processus_stockage(rapport(pool(enfants=arbre(groupe), spares=arbre(reserve))))
    resultat = inventaire()
    assert resultat["statut"] == "complete"
    secours = ressources(resultat)["1:4"]
    assert genre(secours) == "spare.disk" and secours["etat_natif"]["valeur"] == "ONLINE"
    assert "/dev/sdz" not in json.dumps(resultat)


def test_json_reconstruit_depuis_le_serialiseur_openzfs_2_3(simuler_processus_stockage):
    # Reconstruction, non issue d'une exécution. Métadonnées sans effet omises.
    # OpenZFS zfs-2.3.5, cmd/zpool/zpool_main.c : fill_pool_info, fill_vdev_info,
    # vdev_stats_nvlist, status_callback_json et zpool_do_status.
    document = b"""{
      "output_version": {"command": "zpool status", "vers_major": 0, "vers_minor": 1},
      "pools": {
        "tank": {
          "name": "tank", "state": "DEGRADED", "guid": "98210",
          "vdevs": {
            "tank": {
              "name": "tank", "total_space": "1.82T", "vdevs": {
                "raidz1-0": {
                  "name": "raidz1-0", "vdev_type": "raidz", "guid": "101",
                  "class": "normal", "state": "DEGRADED", "vdevs": {
                    "sda": {"name": "sda", "vdev_type": "disk", "guid": "102",
                            "path": "/dev/sda", "class": "normal", "state": "ONLINE"},
                    "replacing-1": {
                      "name": "replacing-1", "vdev_type": "replacing", "guid": "103",
                      "class": "normal", "state": "DEGRADED", "vdevs": {
                        "sdb": {"name": "sdb", "vdev_type": "disk", "guid": "104",
                                "class": "normal", "state": "CANT_OPEN", "aux": "OPEN_FAILED"},
                        "sdc": {"name": "sdc", "vdev_type": "disk", "guid": "105",
                                "class": "normal", "state": "ONLINE"}
                      }
                    }
                  }
                }
              }
            }
          },
          "logs": {
            "mirror-1": {
              "name": "mirror-1", "vdev_type": "mirror", "guid": "106",
              "class": "log", "state": "ONLINE", "vdevs": {
                "sdd": {"name": "sdd", "vdev_type": "disk", "guid": "107", "class": "normal", "state": "ONLINE"},
                "sde": {"name": "sde", "vdev_type": "disk", "guid": "108", "class": "normal", "state": "ONLINE"}
              }
            }
          },
          "special": {
            "sdf": {"name": "sdf", "vdev_type": "disk", "guid": "109", "class": "special", "state": "ONLINE"}
          },
          "dedup": {
            "sdg": {"name": "sdg", "vdev_type": "disk", "guid": "110", "class": "dedup", "state": "ONLINE"}
          },
          "l2cache": {
            "sdh": {"name": "sdh", "vdev_type": "disk", "guid": "111", "class": "l2cache", "state": "ONLINE"}
          },
          "spares": {
            "sdi": {"name": "sdi", "vdev_type": "disk", "guid": "112", "class": "spare", "state": "AVAIL"}
          }
        }
      }
    }"""
    simuler_processus_stockage(document)
    resultat = inventaire()
    index = ressources(resultat)
    assert resultat["statut"] == "complete" and not codes(resultat)
    assert {cle: genre(vdev_) for cle, vdev_ in index.items()} == {
        "98210:101": "data.raidz", "98210:102": "data.disk", "98210:103": "data.replacing",
        "98210:104": "data.disk", "98210:105": "data.disk", "98210:106": "log.mirror",
        "98210:107": "log.disk", "98210:108": "log.disk", "98210:109": "special.disk",
        "98210:110": "dedup.disk", "98210:111": "cache.disk", "98210:112": "spare.disk",
    }
    for enfant, parent in [(103, 101), (104, 103), (105, 103), (107, 106), (108, 106)]:
        lien, = index[f"98210:{enfant}"]["relations"]["valeur"]
        assert lien["etat"] == "confirmee" and lien["cible"] == index[f"98210:{parent}"]["identite"]
    assert index["98210:104"]["etat_natif"]["valeur"] == "CANT_OPEN"
    assert index["98210:112"]["etat_natif"]["valeur"] == "AVAIL"
