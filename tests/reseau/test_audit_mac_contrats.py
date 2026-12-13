import json

import pytest

from labpilot.reseau.audit_mac_contrats import construire_audit_mac


MAC = "02:00:5e:00:53:0a"
INDICE = "indice_ligne_rejetee"


def couverture(recenses=0, **compteurs):
    return {
        "recenses": recenses, "cibles_non_resolues": 0, "completes": 0, "partielles": 0,
        "indisponibles": 0, "non_tentees": 0, "interrompues": 0, **compteurs,
    }


def occurrence(vmid=101, **champs):
    return {
        "vmid": vmid, "type": "qemu", "noeud": "pve-exemple", "interface": "net0",
        "mac": MAC, "qualite": "validee", "etat": "actif", **champs,
    }


@pytest.mark.parametrize(("compteurs", "statut", "constat"), [
    (couverture(), "complete", "aucun_doublon_detecte"),
    (couverture(1, completes=1), "complete", "aucun_doublon_detecte"),
    (couverture(1, partielles=1), "partielle", "aucun_doublon_detecte"),
    (couverture(6, completes=1, partielles=1, indisponibles=1, non_tentees=1, interrompues=1,
                cibles_non_resolues=1), "partielle", "aucun_doublon_detecte"),
    (couverture(2, non_tentees=1, interrompues=1), "indisponible", "indeterminable"),
    (couverture(None), "indisponible", "indeterminable"),
])
def test_couverture_et_statut(compteurs, statut, constat):
    diagnostics = [{"source": "inventaire", "code": "connexion"}] if compteurs["recenses"] is None else []
    resultat = construire_audit_mac(compteurs, [], diagnostics=diagnostics)
    assert resultat["statut"] == statut
    assert resultat["constat"] == constat
    assert resultat["couverture"] == compteurs
    assert resultat["perimetre"]["visibilite"] == "invites_visibles_par_acl"


@pytest.mark.parametrize("compteurs", [
    couverture(2, completes=1), couverture(1, completes=True), couverture(0, interrompues=-1),
    couverture(None, non_tentees=1), couverture(None),
    couverture(501, completes=500, interrompues=1),
])
def test_couverture_incoherente_refusee(compteurs):
    with pytest.raises(ValueError):
        construire_audit_mac(compteurs, [])


def test_plafond_autorise_des_cibles_non_tentees():
    resultat = construire_audit_mac(couverture(503, completes=500, non_tentees=3), [])
    assert resultat["statut"] == "partielle"


@pytest.mark.parametrize("champs", [
    {"vmid": True}, {"vmid": 0}, {"interface": "../net0"}, {"interface": "net01"},
    {"noeud": "pve/exemple"}, {"type": "node"}, {"mac": "invalide-fictif"}, {"link_down": "1"},
    {"qualite": INDICE, "bridge": "vmbr0"},
])
def test_reference_et_champs_invalides_refuses(champs):
    with pytest.raises(ValueError):
        construire_audit_mac(couverture(1, partielles=1), [occurrence(**champs)])


@pytest.mark.parametrize("autre", [
    occurrence(mac=MAC.upper()),
    occurrence(mac="02:00:5e:00:53:0b"),
    occurrence(noeud="pve-autre-exemple", interface="net1"),
    occurrence(etat="arrete", interface="net1"),
])
def test_occurrences_incoherentes_refusees(autre):
    with pytest.raises(ValueError):
        construire_audit_mac(couverture(1, completes=1), [occurrence(), autre])


def test_occurrences_et_indices_doivent_correspondre_a_la_couverture():
    with pytest.raises(ValueError):
        construire_audit_mac(couverture(1, completes=1), [occurrence(), occurrence(102)])
    with pytest.raises(ValueError):
        construire_audit_mac(couverture(1, completes=1), [occurrence(qualite=INDICE)])


@pytest.mark.parametrize("mac", ["00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF", "01:00:5e:00:00:01"])
def test_mac_non_unicast_ou_nulle_exclue(mac):
    resultat = construire_audit_mac(couverture(2, completes=2), [occurrence(mac=mac), occurrence(102, mac=mac)])
    assert resultat["groupes"] == []


@pytest.mark.parametrize("qualite", ["validee", INDICE])
def test_indices_sans_deux_declarations_restent_a_confirmer(qualite):
    resultat = construire_audit_mac(couverture(2, completes=int(qualite == "validee"),
                                              partielles=2 - int(qualite == "validee")), [
        occurrence(qualite=qualite), occurrence(102, qualite=INDICE),
    ])
    assert resultat["constat"] == "indices_a_confirmer"
    groupe = resultat["groupes"][0]
    assert groupe["constat"] == groupe["evaluations"][0]["constat"] == "indice_a_confirmer"


def test_categories_coexistent_et_risque_reste_indetermine():
    occurrences = [
        occurrence(102, etat="arrete", bridge="vmbr0", vlan=20, trunks=[30, 20, 30], link_down=True),
        occurrence(101, interface="net1", vlan=30),
        occurrence(103, type="lxc", noeud="pve-autre-exemple", qualite=INDICE, etat=None),
        occurrence(101, mac=MAC.upper(), bridge="vmbr0", vlan=20, risque="conflit_observe",
                   commentaire="marqueur-fictif-exclu"),
    ]
    compteurs = couverture(3, completes=2, partielles=1)
    diagnostics = [{"source": "configuration_courante", "code": "lignes_rejetees", "vmid": 103,
                    "nombre": 1, "message": "marqueur-fictif-exclu"}]
    resultat = construire_audit_mac(compteurs, occurrences, diagnostics=diagnostics)
    assert resultat == construire_audit_mac(compteurs, list(reversed(occurrences)), diagnostics=diagnostics)
    assert "marqueur-fictif-exclu" not in json.dumps(resultat, allow_nan=False)
    assert resultat["constat"] == "doublons_declares_detectes"
    groupe = resultat["groupes"][0]
    assert groupe["mac"] == MAC
    assert groupe["categories"] == ["meme_invite", "meme_noeud", "inter_noeuds", "mixte_qemu_lxc"]
    assert groupe["nombre_paires"] == resultat["nombre_paires"] == 6
    assert groupe["membres"][2]["trunks"]["valeur"] == [20, 30]
    assert {e["risque"] for e in groupe["evaluations"]} == {"indetermine"}
    assert {e["constat"] for e in groupe["evaluations"]} == {"doublon_declare", "indice_a_confirmer"}
    assert {e["scenario"] for e in groupe["evaluations"]} == {"deux_actifs", "actif_arrete", "etat_inconnu"}
    assert "interface_declaree_deconnectee" in groupe["evaluations"][1]["preuves"]


def test_plafond_global_des_details_sans_perdre_occurrences_ni_couverture():
    autre = "02:00:5e:00:53:0b"
    occurrences = [occurrence(vmid) for vmid in range(101, 123)]
    occurrences += [occurrence(123, mac=autre), occurrence(124, mac=autre)]
    compteurs = couverture(24, completes=24)
    resultat = construire_audit_mac(compteurs, occurrences)
    assert resultat == construire_audit_mac(compteurs, list(reversed(occurrences)))
    assert resultat["statut"] == "complete"
    assert resultat["evaluations_tronquees"]
    assert resultat["nombre_paires"] == 232
    premier, second = resultat["groupes"]
    assert len(premier["membres"]) == 22
    assert len(premier["evaluations"]) == 200 and premier["evaluations_tronquees"]
    assert len(second["membres"]) == 2
    assert second["evaluations"] == [] and second["evaluations_tronquees"]


def test_plusieurs_indices_sur_une_interface_ne_creent_pas_un_doublon():
    resultat = construire_audit_mac(couverture(1, partielles=1), [
        occurrence(qualite=INDICE), occurrence(qualite=INDICE, mac="02:00:5e:00:53:0b"),
    ])
    assert resultat["groupes"] == []


def test_priorite_globale_des_paires_confirmees_puis_mixtes():
    mac_mixte = "02:00:5e:00:53:0b"
    mac_confirmee = "02:00:5e:00:53:0c"
    occurrences = [occurrence(vmid, qualite=INDICE) for vmid in range(101, 123)]
    occurrences += [
        occurrence(123, mac=mac_mixte, qualite=INDICE),
        occurrence(124, mac=mac_mixte),
        occurrence(125, mac=mac_mixte),
        occurrence(126, mac=mac_confirmee),
        occurrence(127, mac=mac_confirmee),
    ]
    compteurs = couverture(27, completes=4, partielles=23)
    resultat = construire_audit_mac(compteurs, occurrences)
    indices, mixte, confirme = resultat["groupes"]
    assert [g["mac"] for g in resultat["groupes"]] == [MAC, mac_mixte, mac_confirmee]
    assert [len(g["evaluations"]) for g in resultat["groupes"]] == [196, 3, 1]
    assert [len(g["membres"]) for g in resultat["groupes"]] == [22, 3, 2]
    assert resultat["nombre_paires"] == 235
    assert indices["evaluations_tronquees"] and resultat["evaluations_tronquees"]
    assert [e["paire"] for e in mixte["evaluations"]] == [[1, 2], [0, 1], [0, 2]]
    assert confirme["evaluations"][0]["constat"] == "doublon_declare"
    for groupe in resultat["groupes"]:
        membres = groupe["membres"]
        assert [m["vmid"] for m in membres] == sorted(m["vmid"] for m in membres)
        for evaluation in groupe["evaluations"]:
            gauche, droite = evaluation["paire"]
            assert 0 <= gauche < droite < len(membres)
            validees = membres[gauche]["qualite"] == membres[droite]["qualite"] == "validee"
            assert (evaluation["constat"] == "doublon_declare") == validees


def test_paires_confirmees_prioritaires_sur_un_groupe_mixte_saturant():
    mac_mixte = "02:00:5e:00:53:0b"
    mac_confirmee = "02:00:5e:00:53:0c"
    occurrences = [occurrence(vmid, qualite=INDICE) for vmid in range(101, 123)]
    occurrences += [occurrence(123, mac=mac_mixte)]
    occurrences += [occurrence(vmid, mac=mac_mixte, qualite=INDICE) for vmid in range(124, 324)]
    occurrences += [occurrence(vmid, mac=mac_confirmee) for vmid in (324, 325)]
    resultat = construire_audit_mac(couverture(225, completes=3, partielles=222), occurrences)
    indices, mixte, confirme = resultat["groupes"]
    assert not indices["evaluations"]
    assert len(indices["membres"]) == 22
    assert len(mixte["membres"]) == 201
    assert [evaluation["paire"] for evaluation in mixte["evaluations"]] == [
        [0, i] for i in range(1, 200)
    ]
    assert [evaluation["paire"] for evaluation in confirme["evaluations"]] == [[0, 1]]


def test_permutations_des_occurrences_et_diagnostics_conservent_les_repetitions():
    occurrences = [occurrence(103), occurrence(102), occurrence(101)]
    sans_nombre = {"source": "configuration_courante", "code": "lignes_rejetees", "vmid": 103}
    diagnostics = [
        {**sans_nombre, "nombre": 2}, {"source": "audit", "code": "budget_temps_atteint"},
        sans_nombre, {**sans_nombre, "vmid": 102}, sans_nombre,
        {**sans_nombre, "code": "structure_invalide"},
    ]
    compteurs = couverture(3, partielles=3)
    resultat = construire_audit_mac(compteurs, occurrences, diagnostics=diagnostics)
    assert resultat == construire_audit_mac(
        compteurs, list(reversed(occurrences)), diagnostics=list(reversed(diagnostics)),
    )
    assert resultat["diagnostics"] == [
        diagnostics[1], diagnostics[3], sans_nombre, sans_nombre, diagnostics[0], diagnostics[5],
    ]
