import json

import pytest

from labpilot.reseau import reseau_local
from labpilot.bridge.bridge import traiter_requete
from labpilot.reseau.reseau_contrats import construire_resultat_reseau, valider_parametres_reseau


LOCAL = "etat_reseau_local"
NOEUD = "inventaire_reseau_noeud_proxmox"
INVITE = "inventaire_reseau_invite_proxmox"
MARQUEUR = "contenu-confidentiel-fictif"


def connu(*lignes):
    return {"etat": "connu", "lignes": list(lignes)}


def sections_locales():
    return {
        "interfaces": connu({"index": 2, "nom": "eth-exemple", "actif_administratif": True}),
        "adresses": connu({"index": 2, "adresse": "192.0.2.10", "prefixe": 24}),
        "routes_ipv4": connu({
            "destination": "0.0.0.0/0", "table": "main",
            "sauts": [{"interface": "eth-exemple", "passerelle": "192.0.2.1"}],
        }),
        "routes_ipv6": connu(),
    }


@pytest.mark.parametrize(("outil", "arguments"), [
    (LOCAL, {"extra": MARQUEUR}),
    (LOCAL, []),
    (NOEUD, {}),
    (NOEUD, {"noeud": "../" + MARQUEUR}),
    (NOEUD, {"noeud": ".."}),
    (NOEUD, {"noeud": "pve.example", "url": MARQUEUR}),
    (INVITE, {"vmid": True}),
    (INVITE, {"vmid": -1}),
    (INVITE, {"vmid": 2**53}),
    (INVITE, {"vmid": 1.0}),
    (INVITE, {"vmid": "101"}),
    (INVITE, {"vmid": 101, "observer": "false"}),
    (INVITE, {"vmid": 101, "observer": 1}),
    (INVITE, {"vmid": 101, "noeud": MARQUEUR}),
    ("outil_inconnu", {}),
])
def test_parametres_invalides_sans_echo(outil, arguments):
    with pytest.raises(ValueError) as erreur:
        valider_parametres_reseau(outil, arguments)
    assert MARQUEUR not in str(erreur.value)


def test_parametres_valides_et_observation_desactivee_par_defaut():
    assert valider_parametres_reseau(LOCAL, {}) == {}
    assert valider_parametres_reseau(NOEUD, {"noeud": "pve-exemple"}) == {"noeud": "pve-exemple"}
    assert valider_parametres_reseau(INVITE, {"vmid": 101}) == {"vmid": 101, "observer": False}
    assert valider_parametres_reseau(INVITE, {"vmid": 101, "observer": True})["observer"] is True


def test_collecte_locale_deterministe_stricte_et_partielle():
    sections = sections_locales()
    lignes = sections["interfaces"]["lignes"]
    lignes[0]["commentaire"] = MARQUEUR
    lignes.extend([
        {"index": 10, "nom": "bond-exemple", "type": "bond"},
        {"index": 1, "nom": "lo", "type": "loopback", "mac": {"etat": "non_applicable"}},
    ])
    sections["routes_ipv6"] = {
        "etat": "indisponible", "diagnostics": ["delai_depasse", "delai_depasse"],
        "message_brut": MARQUEUR,
    }
    resultat = construire_resultat_reseau(LOCAL, {}, sections)
    lignes.reverse()
    inverse = dict(reversed(list(sections.items())))

    assert resultat == construire_resultat_reseau(LOCAL, {}, inverse)
    assert MARQUEUR not in json.dumps(resultat, allow_nan=False)
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["routes_ipv6"]["lignes"] is None
    assert resultat["diagnostics"] == [
        {"section": "routes_ipv6", "source": "ip_route_ipv6", "code": "delai_depasse"}
    ]
    assert resultat["sections"]["interfaces"]["lignes"][0]["mac"] == {
        "etat": "non_applicable", "valeur": None
    }


def test_collecte_noeud_indisponible_puis_vide_connue():
    aucune = {"etat": "indisponible", "diagnostics": ["permissions"]}
    resultat = construire_resultat_reseau(
        NOEUD, {"noeud": "pve-exemple"}, {"configuration": aucune, "activite": aucune}
    )
    assert resultat["statut"] == "indisponible"

    resultat = construire_resultat_reseau(
        NOEUD, {"noeud": "pve-exemple"}, {"configuration": connu(), "activite": connu()}
    )
    assert resultat["statut"] == "complete"
    assert resultat["sections"]["activite"]["lignes"] == []


def test_noeud_n_expose_que_la_configuration_et_l_activite_autorisees():
    resultat = construire_resultat_reseau(NOEUD, {"noeud": "pve-exemple"}, {
        "configuration": connu({
            "nom": "vmbr-exemple", "type": "bridge", "ports": ["bond-exemple"],
            "actif": True, "config_brute": MARQUEUR,
        }),
        "activite": connu({
            "nom": "vmbr-exemple", "actif": False,
            "adresses": [{"adresse": "192.0.2.10", "prefixe": 24}],
        }),
    })
    sections = resultat["sections"]
    pont = sections["configuration"]["lignes"][0]
    assert pont["ports"] == {"etat": "connu", "valeur": ["bond-exemple"]}
    assert "actif" not in pont
    assert sections["configuration"]["nature"] == "declaree"
    assert sections["activite"]["nature"] == "observee"
    assert sections["activite"]["lignes"] == [
        {"nom": "vmbr-exemple", "actif": {"etat": "connu", "valeur": False}}
    ]
    assert MARQUEUR not in json.dumps(resultat)


def test_invite_separe_configuration_et_observation_avec_provenance():
    configuration = connu({
        "cle": "net0", "mac": "02:00:00:00:00:AB", "bridge": "vmbr-exemple",
        "mode_ipv4": "dhcp", "config_brute": MARQUEUR,
    })
    observation = connu({
        "nom": "eth-exemple", "mac": "02:00:00:00:00:ab", "bridge": "vmbr-non-observe",
        "adresses": [{"adresse": "2001:0db8::1", "prefixe": 64, "commentaire": MARQUEUR}],
    })
    resultat = construire_resultat_reseau(
        INVITE, {"vmid": 101, "observer": True},
        {"configuration": configuration, "observation": observation},
        type_invite="lxc", noeud_invite="pve-exemple",
    )
    sections = resultat["sections"]
    declare = sections["configuration"]["lignes"][0]
    observe = sections["observation"]["lignes"][0]
    assert resultat["cible"] == {"type": "lxc", "vmid": 101, "noeud": "pve-exemple"}
    assert declare["mac"]["valeur"] == observe["mac"]["valeur"] == "02:00:00:00:00:ab"
    assert declare["adresses"]["etat"] == "inconnu"
    assert observe["adresses"]["valeur"] == [
        {
            "adresse": "2001:db8::1", "famille": "ipv6", "prefixe": 64,
            "portee": {"etat": "inconnu", "valeur": None},
        }
    ]
    assert "bridge" not in observe
    assert sections["observation"]["source"] == "proxmox_interfaces_lxc"
    assert MARQUEUR not in json.dumps(resultat)


def test_observation_facultative():
    configuration = {"configuration": connu()}
    cible = {"type_invite": "qemu", "noeud_invite": "pve-exemple"}
    resultat = construire_resultat_reseau(INVITE, {"vmid": 101}, configuration, **cible)
    assert resultat["statut"] == "complete"
    assert resultat["sections"]["observation"]["etat"] == "non_demande"
    resultat = construire_resultat_reseau(
        INVITE, {"vmid": 101, "observer": True},
        {**configuration, "observation": {"etat": "non_applicable"}}, **cible
    )
    assert resultat["sections"]["observation"]["etat"] == "non_applicable"
    with pytest.raises(ValueError):
        construire_resultat_reseau(
            INVITE, {"vmid": 101}, {**configuration, "observation": connu()}, **cible
        )


@pytest.mark.parametrize(("section", "ligne"), [
    ("interfaces", {"index": 1, "nom": MARQUEUR + "\n"}),
    ("interfaces", {"index": 1, "nom": "lo", "mac": {"etat": "inconnu", "valeur": MARQUEUR}}),
    ("adresses", {"index": 1, "adresse": MARQUEUR, "prefixe": 24}),
    ("adresses", {"index": 1, "adresse": "192.0.2.10", "prefixe": 64}),
    ("adresses", {"index": 1, "adresse": "fe80::1%eth-exemple", "prefixe": 64}),
    ("routes_ipv4", {"destination": "::/0", "table": "main", "sauts": []}),
])
def test_donnees_invalides_rejetees_sans_coercition_ni_echo(section, ligne):
    sections = sections_locales()
    sections[section] = connu(ligne)
    with pytest.raises(ValueError) as erreur:
        construire_resultat_reseau(LOCAL, {}, sections)
    assert MARQUEUR not in str(erreur.value)
    assert erreur.value.__context__ is None


def test_diagnostic_et_presence_des_donnees_sont_controles():
    sections = sections_locales()
    for invalide in (
        {"etat": "indisponible"},
        {"etat": "indisponible", "diagnostics": [MARQUEUR]},
        {"etat": "inconnu", "lignes": []},
        {"etat": "non_demande"},
        {"etat": "connu"},
    ):
        sections["interfaces"] = invalide
        with pytest.raises(ValueError) as erreur:
            construire_resultat_reseau(LOCAL, {}, sections)
        assert MARQUEUR not in str(erreur.value)


def test_contrat_traverse_le_pont_par_l_outil_enregistre(monkeypatch):
    resultat = construire_resultat_reseau(LOCAL, {}, sections_locales())
    monkeypatch.setattr(reseau_local, "etat_reseau_local", lambda: resultat)
    enveloppe = traiter_requete({"name": LOCAL})
    assert json.loads(json.dumps(enveloppe, allow_nan=False)) == {
        "success": True, "result": resultat
    }


def test_correspondances_invite_projectees_sans_correlation_automatique():
    cible = {"type_invite": "qemu", "noeud_invite": "pve-exemple"}
    sections = {
        "configuration": connu(*({"cle": f"net{i}"} for i in range(3))),
        "observation": connu(*({"nom": f"eth{i}"} for i in range(3))),
    }
    arguments = {"vmid": 101, "observer": True}
    sans_correspondances = construire_resultat_reseau(INVITE, arguments, sections, **cible)
    assert sans_correspondances["correspondances"]["etat"] == "non_renseignee"
    correspondances = [
        {"cle": "net2", "etat": "non_resolue", "interfaces_observees": []},
        {"cle": "net1", "etat": "ambigue", "interfaces_observees": ["eth2", "eth1"]},
        {"cle": "net0", "etat": "etablie", "interfaces_observees": ["eth0"], "brut": MARQUEUR},
    ]
    resultat = construire_resultat_reseau(
        INVITE, arguments, sections, correspondances=correspondances, **cible
    )
    assert resultat == construire_resultat_reseau(
        INVITE, arguments, sections, correspondances=correspondances[::-1], **cible
    )
    assert resultat["correspondances"] == {
        "etat": "renseignee", "source_configuration": "proxmox_config_courante",
        "source_observation": "qemu_guest_agent",
        "lignes": [
            {"cle": "net0", "etat": "etablie", "interfaces_observees": ["eth0"]},
            {"cle": "net1", "etat": "ambigue", "interfaces_observees": ["eth1", "eth2"]},
            {"cle": "net2", "etat": "non_resolue", "interfaces_observees": []},
        ],
    }
    assert MARQUEUR not in json.dumps(resultat)
    correspondances[-1]["interfaces_observees"] = ["eth-inexistante"]
    with pytest.raises(ValueError, match="interface absente"):
        construire_resultat_reseau(
            INVITE, arguments, sections, correspondances=correspondances, **cible
        )


@pytest.mark.parametrize("observation", [
    None,
    {"etat": "indisponible", "diagnostics": ["delai_depasse"]},
    {"etat": "non_applicable"},
])
def test_absence_observation_explicite(observation):
    sections = {"configuration": connu({"cle": "net0"})}
    if observation is not None:
        sections["observation"] = observation
    arguments = {"vmid": 101, "observer": observation is not None}
    cible = {"type_invite": "lxc", "noeud_invite": "pve-exemple"}
    resultat = construire_resultat_reseau(INVITE, arguments, sections, **cible)
    assert resultat["correspondances"]["etat"] == "absence_observation"
    assert resultat["correspondances"]["lignes"] is None
    with pytest.raises(ValueError, match="corrélation exige"):
        construire_resultat_reseau(INVITE, arguments, sections, correspondances=[], **cible)


def test_lignes_rejetees_conservent_les_lignes_valides_et_degradent_le_statut():
    sections = sections_locales()
    sections["interfaces"]["nombre_rejets"] = 2
    sections["interfaces"]["lignes_rejetees_brutes"] = [MARQUEUR]
    resultat = construire_resultat_reseau(LOCAL, {}, sections)
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["interfaces"]["nombre_rejets"] == 2
    assert len(resultat["sections"]["interfaces"]["lignes"]) == 1
    assert resultat["diagnostics"] == [
        {"section": "interfaces", "source": "ip_link", "code": "lignes_rejetees", "nombre": 2}
    ]
    assert MARQUEUR not in json.dumps(resultat)
    sections["interfaces"]["lignes"] = [{"index": 2, "nom": MARQUEUR + "\n"}]
    with pytest.raises(ValueError, match="Identifiant réseau invalide") as erreur:
        construire_resultat_reseau(LOCAL, {}, sections)
    assert MARQUEUR not in str(erreur.value)


def test_rejet_integral_ne_devient_pas_une_liste_vide_connue():
    etat = {"etat": "connu", "lignes": [], "nombre_rejets": 2}
    resultat = construire_resultat_reseau(
        NOEUD, {"noeud": "pve-exemple"}, {"configuration": etat, "activite": etat}
    )
    assert resultat["statut"] == "indisponible"
    assert resultat["sections"]["configuration"]["etat"] == "indisponible"
    assert resultat["sections"]["configuration"]["lignes"] is None


@pytest.mark.parametrize("type_route", [
    "unicast", "local", "broadcast", "blackhole", "unreachable", "prohibit", "throw", None,
])
def test_type_route_et_portee_adresse(type_route):
    sections = sections_locales()
    sections["routes_ipv4"] = connu({
        "destination": "192.0.2.0/24", "table": "main", "sauts": [], "type": type_route,
    })
    sections["adresses"]["lignes"][0]["portee"] = "global"
    resultat = construire_resultat_reseau(LOCAL, {}, sections)["sections"]
    assert resultat["adresses"]["lignes"][0]["portee"] == {"etat": "connu", "valeur": "global"}
    route = resultat["routes_ipv4"]["lignes"][0]
    assert route["type"] == {"etat": "connu" if type_route else "inconnu", "valeur": type_route}
    assert route["sauts"] == []


@pytest.mark.parametrize(("valeur", "attendu"), [
    (True, {"etat": "connu", "valeur": True}),
    (False, {"etat": "connu", "valeur": False}),
    (None, {"etat": "inconnu", "valeur": None}),
    ({"etat": "indisponible"}, {"etat": "indisponible", "valeur": None}),
])
def test_activite_noeud_qualifiee_et_relations_sourcees(valeur, attendu):
    resultat = construire_resultat_reseau(NOEUD, {"noeud": "pve-exemple"}, {
        "configuration": connu(
            {"nom": "bond-exemple"},
            {"nom": "vmbr-exemple", "relations": [
                {"type": "port", "cible": "bond-exemple", "etat": "resolue"},
                {"type": "port", "cible": "eth-masquee", "etat": "non_resolue",
                 "source": MARQUEUR, "brut": MARQUEUR},
            ]},
        ),
        "activite": connu({"nom": "vmbr-exemple", "actif": valeur}),
    })
    sections = resultat["sections"]
    assert sections["activite"]["lignes"][0]["actif"] == attendu
    relations = sections["configuration"]["lignes"][1]["relations"]["valeur"]
    assert [(r["etat"], r["source"]) for r in relations] == [
        ("resolue", "proxmox_noeud"), ("non_resolue", "proxmox_noeud")
    ]
    assert MARQUEUR not in json.dumps(resultat)


@pytest.mark.parametrize("section", [
    {"etat": "connu", "lignes": [], "nombre_rejets": True},
    {"etat": "connu", "lignes": [], "nombre_rejets": -1},
    {"etat": "connu", "lignes": [], "diagnostics": ["lignes_rejetees"]},
    {"etat": "indisponible", "diagnostics": ["connexion"], "nombre_rejets": 1},
])
def test_rejets_contradictoires_refuses(section):
    sections = sections_locales()
    sections["interfaces"] = section
    with pytest.raises(ValueError):
        construire_resultat_reseau(LOCAL, {}, sections)


def test_type_de_route_et_portee_non_reconnus_refuses_sans_echo():
    sections = sections_locales()
    route = sections["routes_ipv4"]["lignes"][0]
    route["type"] = MARQUEUR
    with pytest.raises(ValueError) as erreur:
        construire_resultat_reseau(LOCAL, {}, sections)
    assert MARQUEUR not in str(erreur.value)

    route["type"] = "unicast"
    sections["adresses"]["lignes"][0]["portee"] = MARQUEUR
    with pytest.raises(ValueError) as erreur:
        construire_resultat_reseau(LOCAL, {}, sections)
    assert MARQUEUR not in str(erreur.value)


@pytest.mark.parametrize("reference", [0, -1, True, 1.0, "7", None, 2**32, MARQUEUR])
def test_reference_nexthop_invalide_refusee_sans_echo(reference):
    sections = sections_locales()
    route = sections["routes_ipv4"]["lignes"][0]
    route["reference_nexthop"] = reference
    route["sauts"] = None
    with pytest.raises(ValueError) as erreur:
        construire_resultat_reseau(LOCAL, {}, sections)
    assert MARQUEUR not in str(erreur.value)


def test_sauts_nuls_exigent_une_reference_nexthop():
    sections = sections_locales()
    sections["routes_ipv4"]["lignes"][0]["sauts"] = None
    with pytest.raises(ValueError, match="référence nexthop"):
        construire_resultat_reseau(LOCAL, {}, sections)


@pytest.mark.parametrize("sauts", [None, [], [{"interface": "eth-exemple"}]])
def test_reference_nexthop_preserve_les_trois_formes_de_sauts(sauts):
    sections = sections_locales()
    sections["routes_ipv4"]["lignes"][0].update(reference_nexthop=7, sauts=sauts)
    resultat = construire_resultat_reseau(LOCAL, {}, sections)
    route = resultat["sections"]["routes_ipv4"]["lignes"][0]
    assert route["reference_nexthop"] == 7
    if sauts is None:
        assert route["sauts"] is None
        assert resultat["statut"] == "partielle"
        assert resultat["diagnostics"] == [
            {"section": "routes_ipv4", "source": "ip_route_ipv4", "code": "nexthop_non_resolu"}
        ]
    else:
        assert len(route["sauts"]) == len(sauts)
        assert resultat["statut"] == "complete"
        assert resultat["diagnostics"] == []


@pytest.mark.parametrize(("nom", "etat"), [
    (None, "confirme"),
    ("autre-exemple", "confirme"),
    (None, "index_et_nom_incoherents"),
    ("eth-exemple", "index_et_nom_incoherents"),
    ("eth-exemple", "absent_instantane_liens"),
    (MARQUEUR + "\n", "non_verifiable"),
])
def test_rattachement_incoherent_refuse_sans_echo(nom, etat):
    sections = sections_locales()
    sections["adresses"]["lignes"][0].update(nom_interface_observe=nom, rattachement=etat)
    with pytest.raises(ValueError) as erreur:
        construire_resultat_reseau(LOCAL, {}, sections)
    assert MARQUEUR not in str(erreur.value)


def test_index_duplique_ne_peut_pas_confirmer_un_rattachement():
    sections = sections_locales()
    sections["interfaces"]["lignes"].append({"index": 2, "nom": "autre-exemple"})
    sections["adresses"]["lignes"][0].update(nom_interface_observe="eth-exemple", rattachement="confirme")
    with pytest.raises(ValueError, match="Rattachement d’adresse incompatible"):
        construire_resultat_reseau(LOCAL, {}, sections)


@pytest.mark.parametrize(("type_invite", "champs"), [
    ("qemu", {"modele": MARQUEUR}),
    ("qemu", {"type_interface": "veth"}),
    ("qemu", {"passerelles": ["192.0.2.1"]}),
    ("lxc", {"modele": "virtio"}),
    ("lxc", {"type_interface": MARQUEUR}),
    ("lxc", {"passerelles": [MARQUEUR]}),
])
def test_contrat_invite_refuse_champs_declaration_invalides_ou_inapplicables(type_invite, champs):
    with pytest.raises(ValueError) as erreur:
        construire_resultat_reseau(
            INVITE, {"vmid": 101}, {"configuration": connu({"cle": "net0", **champs})},
            type_invite=type_invite, noeud_invite="pve-exemple",
        )
    assert MARQUEUR not in str(erreur.value)


@pytest.mark.parametrize(("type_invite", "source"), [
    ("qemu", "configuration_lxc"),
    ("lxc", "cloud_init"),
    ("qemu", MARQUEUR),
    ("lxc", MARQUEUR),
    ("qemu", None),
])
def test_provenance_ip_incoherente_refusee(type_invite, source):
    with pytest.raises(ValueError) as erreur:
        construire_resultat_reseau(
            INVITE, {"vmid": 101}, {"configuration": connu({
                "cle": "net0", "mode_ipv4": "dhcp", "source_configuration_ip": source,
            })}, type_invite=type_invite, noeud_invite="pve-exemple",
        )
    assert MARQUEUR not in str(erreur.value)


@pytest.mark.parametrize("diagnostic", [
    "cloud_init_reseau_personnalise", "cloud_init_personnalisation_invalide",
])
def test_diagnostic_cicustom_qualifie_le_resultat_qemu_sans_rejet(diagnostic):
    section = {**connu({"cle": "net0", "modele": "virtio"}), "diagnostics": [diagnostic]}
    arguments = {"vmid": 101}
    cible = {"type_invite": "qemu", "noeud_invite": "pve-exemple"}
    resultat = construire_resultat_reseau(INVITE, arguments, {"configuration": section}, **cible)
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["configuration"]["nombre_rejets"] == 0

    section["lignes"] = []
    resultat = construire_resultat_reseau(INVITE, arguments, {"configuration": section}, **cible)
    assert resultat["statut"] == "indisponible"
    assert resultat["sections"]["configuration"]["lignes"] == []

    with pytest.raises(ValueError, match="réservé à la configuration QEMU"):
        construire_resultat_reseau(
            INVITE, arguments, {"configuration": section},
            type_invite="lxc", noeud_invite="pve-exemple",
        )
