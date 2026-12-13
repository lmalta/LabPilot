import json
import os
import subprocess

import pytest

from labpilot.reseau import reseau_local


COMMANDES = [
    ("ip", "-j", "-details", "link", "show"),
    ("ip", "-j", "address", "show"),
    ("ip", "-j", "-4", "route", "show", "table", "all"),
    ("ip", "-j", "-6", "route", "show", "table", "all"),
]
MARQUEUR = "contenu-confidentiel-fictif"


class ProcessusSimule:
    """Pipe réel alimenté par une fixture, sans démarrer de programme."""

    def __init__(self, sortie=b"[]", code=0, attente=False, pipe_ouvert=False, nettoyage_bloque=False):
        lecture, ecriture = os.pipe()
        self.stdout = os.fdopen(lecture, "rb")
        os.write(ecriture, sortie)
        self.ecriture = ecriture if pipe_ouvert else None
        if not pipe_ouvert:
            os.close(ecriture)
        self.code = code
        self.attente = attente
        self.nettoyage_bloque = nettoyage_bloque
        self.termine = False
        self.tue = False
        self.delais_attente = []

    def wait(self, *, timeout):
        self.delais_attente.append(timeout)
        if self.tue:
            assert timeout == reseau_local._DELAI_NETTOYAGE_SECONDES
            if self.nettoyage_bloque:
                raise subprocess.TimeoutExpired(MARQUEUR, timeout, output=MARQUEUR)
        else:
            assert 0 <= timeout <= reseau_local._DELAI_SECONDES
            if self.attente:
                raise subprocess.TimeoutExpired(MARQUEUR, timeout, output=MARQUEUR)
        self.termine = True
        return self.code

    def poll(self):
        return self.code if self.termine else None

    def kill(self):
        self.tue = True
        if self.ecriture is not None:
            os.close(self.ecriture)
            self.ecriture = None


@pytest.fixture
def simuler(monkeypatch):
    def installer(reponses):
        appels = []
        processus = []

        def lancement(commande, **options):
            sortie = reponses[len(appels)]
            appels.append((commande, options))
            if isinstance(sortie, Exception):
                raise sortie
            if not isinstance(sortie, ProcessusSimule):
                if not isinstance(sortie, bytes):
                    sortie = json.dumps(sortie).encode()
                sortie = ProcessusSimule(sortie)
            processus.append(sortie)
            return sortie

        monkeypatch.setattr(reseau_local.subprocess, "Popen", lancement)
        return appels, processus

    return installer


def lien(index, nom, **champs):
    return {"ifindex": index, "ifname": nom, **champs}


def donnees_completes():
    return [
        [
            lien(7, "vlan-exemple", link="bond-exemple", linkinfo={"info_kind": "vlan"}),
            lien(2, "carte-exemple", link_type="ether", parentbus="pci",
                 address="02:00:00:00:00:AB", flags=["UP"], operstate="DOWN", master="bond-exemple",
                 ifalias=MARQUEUR),
            lien(5, "bond-exemple", linkinfo={"info_kind": "bond"}, master="vmbr-exemple"),
            lien(1, "lo", link_type="loopback", address="00:00:00:00:00:00"),
            lien(6, "vmbr-exemple", linkinfo={"info_kind": "bridge"}),
            lien(8, "pair-exemple", link_index=2, linkinfo={"info_kind": "veth"}),
            lien(9, "eno-exemple", link_type="ether"),
        ],
        [
            lien(2, "carte-exemple", addr_info=[
                {"family": "inet6", "local": "2001:0db8::2", "prefixlen": 64, "scope": "link"},
                {"family": "inet", "local": "192.0.2.9", "prefixlen": 24, "scope": "global"},
            ]),
            lien(8, "pair-exemple", addr_info=[]),
        ],
        [
            {"dst": "default", "gateway": "192.0.2.1", "dev": "carte-exemple", "metric": 100},
            {"dst": "192.0.2.0/24", "dev": "carte-exemple", "table": "100"},
            {"dst": "192.0.2.9", "type": "local", "table": "local", "dev": "carte-exemple"},
            {"dst": "198.51.100.0/24", "type": "blackhole"},
            {"dst": "203.0.113.0/24", "nexthops": [
                {"dev": "pair-exemple", "gateway": "192.0.2.3", "weight": 2},
                {"dev": "carte-exemple", "gateway": "192.0.2.4", "weight": 1},
            ]},
        ],
        [
            {"dst": "default", "dev": "carte-exemple", "via": {"family": "inet6", "host": "fe80::1"}},
            {"dst": "2001:db8::2", "dev": "carte-exemple"},
        ],
    ]


def test_collecte_complete_et_commandes_strictes(simuler):
    appels, processus = simuler(donnees_completes())
    resultat = reseau_local.etat_reseau_local()
    assert appels == [
        (commande, {
            "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL, "shell": False,
        }) for commande in COMMANDES
    ]
    assert all(p.termine and p.stdout.closed and not p.tue for p in processus)
    assert resultat["statut"] == "complete"
    assert resultat["diagnostics"] == []
    sections = resultat["sections"]

    interfaces = {ligne["nom"]: ligne for ligne in sections["interfaces"]["lignes"]}
    carte = interfaces["carte-exemple"]
    assert carte["type"]["valeur"] == "physique"
    assert carte["mac"]["valeur"] == "02:00:00:00:00:ab"
    assert carte["actif_administratif"]["valeur"] is True
    assert carte["etat_operationnel"]["valeur"] == "inactif"
    assert carte["maitre"]["valeur"] == "bond-exemple"
    assert interfaces["bond-exemple"]["maitre"]["valeur"] == "vmbr-exemple"
    assert interfaces["vmbr-exemple"]["type"]["valeur"] == "bridge"
    assert interfaces["vlan-exemple"]["type"]["valeur"] == "vlan"
    assert interfaces["vlan-exemple"]["parent"]["valeur"] == "bond-exemple"
    assert interfaces["pair-exemple"]["type"]["valeur"] == "virtuelle"
    assert interfaces["pair-exemple"]["parent"]["valeur"] == "carte-exemple"
    assert interfaces["lo"]["type"]["valeur"] == "loopback"
    assert interfaces["lo"]["mac"]["etat"] == "non_applicable"
    assert interfaces["eno-exemple"]["type"]["etat"] == "inconnu"
    assert interfaces["eno-exemple"]["actif_administratif"]["etat"] == "inconnu"

    adresses = {ligne["famille"]: ligne for ligne in sections["adresses"]["lignes"]}
    assert adresses["ipv4"]["adresse"] == "192.0.2.9"
    assert adresses["ipv4"]["portee"]["valeur"] == "global"
    assert adresses["ipv6"]["adresse"] == "2001:db8::2"
    assert adresses["ipv6"]["portee"]["valeur"] == "link"
    assert adresses["ipv6"]["index"] == 2

    ipv4 = {ligne["destination"]: ligne for ligne in sections["routes_ipv4"]["lignes"]}
    assert ipv4["0.0.0.0/0"]["type"]["valeur"] == "unicast"
    assert ipv4["0.0.0.0/0"]["table"] == "main"
    assert ipv4["0.0.0.0/0"]["metrique"]["valeur"] == 100
    assert ipv4["192.0.2.9/32"]["table"] == "local"
    assert ipv4["192.0.2.0/24"]["table"] == "100"
    assert ipv4["192.0.2.0/24"]["sauts"][0]["passerelle"]["etat"] == "non_applicable"
    assert ipv4["192.0.2.0/24"]["metrique"]["etat"] == "inconnu"
    assert ipv4["198.51.100.0/24"]["type"]["valeur"] == "blackhole"
    assert ipv4["198.51.100.0/24"]["sauts"] == []
    assert [saut["poids"]["valeur"] for saut in ipv4["203.0.113.0/24"]["sauts"]] == [1, 2]
    ipv6 = {ligne["destination"]: ligne for ligne in sections["routes_ipv6"]["lignes"]}
    assert ipv6["::/0"]["sauts"][0]["passerelle"]["valeur"] == "fe80::1"
    assert "2001:db8::2/128" in ipv6
    assert MARQUEUR not in json.dumps(resultat, allow_nan=False)


def test_determinisme_si_les_lignes_arrivent_dans_un_autre_ordre(simuler):
    donnees = donnees_completes()
    simuler(donnees)
    attendu = reseau_local.etat_reseau_local()
    donnees[1][0]["addr_info"].reverse()
    donnees[2][-1]["nexthops"].reverse()
    simuler([lignes[::-1] for lignes in donnees])
    assert reseau_local.etat_reseau_local() == attendu


def test_adresses_non_rattachees_conservees_et_donnees_invalides_rejetees(simuler):
    donnees = donnees_completes()
    donnees[1].extend([
        lien(99, "interface-disparue", addr_info=[{"local": "192.0.2.100", "prefixlen": 24}]),
        lien(2, "index-reutilise", addr_info=[{"local": "192.0.2.101", "prefixlen": 24}]),
    ])
    donnees[1][0]["addr_info"].extend([
        {"local": MARQUEUR, "prefixlen": 24},
        {"family": "inet6", "local": "192.0.2.102", "prefixlen": 24},
    ])
    donnees[2].append({"dst": "192.0.2.1", "dev": MARQUEUR + "\n"})
    simuler(donnees)
    resultat = reseau_local.etat_reseau_local()
    assert resultat["statut"] == "partielle"
    adresses = {ligne["adresse"]: ligne for ligne in resultat["sections"]["adresses"]["lignes"]}
    assert len(adresses) == 4
    assert adresses["192.0.2.9"]["rattachement"] == "confirme"
    assert adresses["192.0.2.100"]["rattachement"] == "absent_instantane_liens"
    assert adresses["192.0.2.101"]["rattachement"] == "index_et_nom_incoherents"
    assert adresses["192.0.2.101"]["nom_interface_observe"] == "index-reutilise"
    assert resultat["diagnostics"] == [
        {"section": "adresses", "source": "ip_address", "code": "instantanes_incoherents"},
        {"section": "adresses", "source": "ip_address", "code": "lignes_rejetees", "nombre": 2},
        {"section": "routes_ipv4", "source": "ip_route_ipv4", "code": "lignes_rejetees", "nombre": 1},
    ]
    assert MARQUEUR not in json.dumps(resultat)


def test_rejet_integral_et_conservation_des_adresses_si_liens_indisponibles(simuler):
    simuler([
        [lien(True, MARQUEUR)],
        [lien(2, "eth-exemple", addr_info=[{"local": "192.0.2.9", "prefixlen": 24}])],
        [], [],
    ])
    resultat = reseau_local.etat_reseau_local()
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["interfaces"]["etat"] == "indisponible"
    assert resultat["sections"]["interfaces"]["lignes"] is None
    assert resultat["sections"]["interfaces"]["nombre_rejets"] == 1
    assert resultat["sections"]["adresses"]["lignes"][0]["index"] == 2


@pytest.mark.parametrize(("fabrique", "code"), [
    (lambda: FileNotFoundError(MARQUEUR), "commande_indisponible"),
    (lambda: ProcessusSimule(MARQUEUR.encode(), code=1), "sortie_invalide"),
    (lambda: ProcessusSimule(attente=True), "delai_depasse"),
    (lambda: b'["' + MARQUEUR.encode() + b'", NaN]', "json_invalide"),
    (lambda: b"[Infinity]", "json_invalide"),
    (lambda: b"[-Infinity]", "json_invalide"),
    (lambda: b"[1e999]", "json_invalide"),
    (lambda: b"\xff", "json_invalide"),
    (lambda: b'{"sortie": "fictive"}', "structure_invalide"),
])
def test_erreur_ipv6_isolee_et_assainie(simuler, fabrique, code):
    donnees = donnees_completes()
    donnees[-1] = fabrique()
    _, processus = simuler(donnees)
    resultat = reseau_local.etat_reseau_local()
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["interfaces"]["lignes"]
    assert resultat["sections"]["routes_ipv4"]["lignes"]
    assert resultat["sections"]["routes_ipv6"]["lignes"] is None
    assert resultat["diagnostics"] == [
        {"section": "routes_ipv6", "source": "ip_route_ipv6", "code": code}
    ]
    assert MARQUEUR not in json.dumps(resultat)
    if code == "delai_depasse":
        assert processus[-1].tue and processus[-1].stdout.closed and processus[-1].termine
        assert len(processus[-1].delais_attente) == 2


def test_plafond_reel_et_acceptation_de_la_taille_exacte(simuler, monkeypatch):
    monkeypatch.setattr(reseau_local, "_PLAFOND_OCTETS", 8)
    _, processus = simuler([b"[]      ", b"[]       ", [], []])
    resultat = reseau_local.etat_reseau_local()
    assert resultat["sections"]["interfaces"]["lignes"] == []
    assert resultat["sections"]["adresses"]["etat"] == "indisponible"
    assert resultat["diagnostics"][0]["code"] == "limite_depassee"
    assert processus[1].tue and processus[1].stdout.closed and processus[1].termine
    assert processus[1].delais_attente == [reseau_local._DELAI_NETTOYAGE_SECONDES]


def test_delai_avant_toute_sortie(simuler, monkeypatch):
    monkeypatch.setattr(reseau_local, "_DELAI_SECONDES", 0.01)
    _, processus = simuler([ProcessusSimule(b"", pipe_ouvert=True), [], [], []])
    resultat = reseau_local.etat_reseau_local()
    assert resultat["diagnostics"][0]["code"] == "delai_depasse"
    assert processus[0].tue and processus[0].stdout.closed and processus[0].termine
    assert processus[0].delais_attente == [reseau_local._DELAI_NETTOYAGE_SECONDES]


def test_toutes_les_commandes_absentes(simuler):
    appels, _ = simuler([FileNotFoundError(MARQUEUR)] * 4)
    resultat = reseau_local.etat_reseau_local()
    assert len(appels) == 4
    assert resultat["statut"] == "indisponible"
    assert all(section["lignes"] is None for section in resultat["sections"].values())
    assert {d["code"] for d in resultat["diagnostics"]} == {"commande_indisponible"}
    assert MARQUEUR not in json.dumps(resultat)


def test_erreur_de_lecture_nettoie_le_processus_et_preserve_les_autres_sources(simuler, monkeypatch):
    _, processus = simuler([[], [], [], []])
    lire = reseau_local.os.read

    def lire_avec_echec(fd, taille):
        if len(processus) == 1:
            raise OSError(MARQUEUR)
        return lire(fd, taille)

    monkeypatch.setattr(reseau_local.os, "read", lire_avec_echec)
    resultat = reseau_local.etat_reseau_local()
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["routes_ipv6"]["lignes"] == []
    assert resultat["diagnostics"] == [
        {"section": "interfaces", "source": "ip_link", "code": "sortie_invalide"},
    ]
    assert processus[0].stdout.closed and processus[0].tue and processus[0].termine
    assert processus[0].delais_attente == [reseau_local._DELAI_NETTOYAGE_SECONDES]
    assert MARQUEUR not in json.dumps(resultat)


def test_stdout_ferme_processus_actif_attente_de_nettoyage_bornee(simuler):
    bloque = ProcessusSimule(attente=True, nettoyage_bloque=True)
    simuler([bloque, [], [], []])
    resultat = reseau_local.etat_reseau_local()
    assert resultat["diagnostics"][0]["code"] == "delai_depasse"
    assert bloque.stdout.closed and bloque.tue and not bloque.termine
    assert len(bloque.delais_attente) == 2
    assert bloque.delais_attente[1] == reseau_local._DELAI_NETTOYAGE_SECONDES
    assert resultat["sections"]["routes_ipv6"]["etat"] == "connu"


def test_route_nhid_seule_et_sauts_explicites(simuler):
    donnees = [
        [], [],
        [
            {"dst": "default", "nhid": 41},
            {"dst": "192.0.2.0/24", "type": "blackhole"},
            {"dst": "198.51.100.0/24", "nhid": 42, "dev": "eth-exemple"},
            {"dst": "203.0.113.0/24", "nhid": 43, "nexthops": [
                {"dev": "eth-exemple", "gateway": "192.0.2.1"},
            ]},
        ],
        [],
    ]
    simuler(donnees)
    resultat = reseau_local.etat_reseau_local()
    assert resultat["statut"] == "partielle"
    section = resultat["sections"]["routes_ipv4"]
    assert section["nombre_rejets"] == 0
    routes = {route["destination"]: route for route in section["lignes"]}
    assert routes["0.0.0.0/0"]["reference_nexthop"] == 41
    assert routes["0.0.0.0/0"]["sauts"] is None
    assert routes["192.0.2.0/24"]["sauts"] == []
    assert routes["198.51.100.0/24"]["sauts"][0]["interface"]["valeur"] == "eth-exemple"
    assert routes["198.51.100.0/24"]["sauts"][0]["passerelle"]["etat"] == "inconnu"
    assert routes["203.0.113.0/24"]["sauts"][0]["passerelle"]["valeur"] == "192.0.2.1"
    assert resultat["diagnostics"] == [
        {"section": "routes_ipv4", "source": "ip_route_ipv4", "code": "nexthop_non_resolu"},
    ]
    donnees[2].reverse()
    simuler(donnees)
    assert reseau_local.etat_reseau_local() == resultat


def test_incoherence_seule_degrade_le_statut_sans_rejet(simuler):
    simuler([
        [lien(2, "ancienne")],
        [
            lien(2, "nouvelle", addr_info=[{"local": "192.0.2.9", "prefixlen": 24}]),
            lien(3, "apparue", addr_info=[{"local": "192.0.2.10", "prefixlen": 24}]),
        ],
        [], [],
    ])
    resultat = reseau_local.etat_reseau_local()
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["adresses"]["nombre_rejets"] == 0
    assert resultat["diagnostics"] == [
        {"section": "adresses", "source": "ip_address", "code": "instantanes_incoherents"},
    ]


@pytest.mark.parametrize("liens", [
    [lien(2, "eth-exemple")],
    [lien(2, "eth-exemple"), lien(False, MARQUEUR)],
    FileNotFoundError(MARQUEUR),
])
def test_nom_manquant_ne_confirme_pas_le_rattachement(simuler, liens):
    simuler([liens, [{"ifindex": 2, "addr_info": [{"local": "192.0.2.9", "prefixlen": 24}]}], [], []])
    resultat = reseau_local.etat_reseau_local()
    ligne = resultat["sections"]["adresses"]["lignes"][0]
    assert ligne["rattachement"] == "non_verifiable"
    assert ligne["nom_interface_observe"] is None
    assert not any(d["code"] == "instantanes_incoherents" for d in resultat["diagnostics"])


def test_liens_partiels_concordance_possible_mais_absence_non_etablie(simuler):
    simuler([
        [lien(2, "eth-exemple"), lien(3, MARQUEUR + "\n")],
        [
            lien(2, "eth-exemple", addr_info=[{"local": "192.0.2.9", "prefixlen": 24}]),
            lien(3, "apparue", addr_info=[{"local": "192.0.2.10", "prefixlen": 24}]),
        ],
        [], [],
    ])
    resultat = reseau_local.etat_reseau_local()
    assert [ligne["rattachement"] for ligne in resultat["sections"]["adresses"]["lignes"]] == [
        "confirme", "non_verifiable",
    ]
    assert MARQUEUR not in json.dumps(resultat)
