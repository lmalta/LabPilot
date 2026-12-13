import json
from io import StringIO

import pytest

from labpilot.bridge import bridge


@pytest.mark.parametrize("constante", ["NaN", "Infinity", "-Infinity", "1e999"])
def test_le_pont_refuse_un_nombre_non_fini_en_entree(monkeypatch, capsys, constante):
    requete = '{"name":"outil_fictif","arguments":{"nombre":' + constante + '}}'
    monkeypatch.setattr(bridge.sys, "stdin", StringIO(requete + "\n"))
    appels = []
    monkeypatch.setitem(bridge.OUTILS, "outil_fictif", lambda nombre: appels.append(nombre))

    bridge.main()

    assert appels == []
    assert json.loads(capsys.readouterr().out) == {
        "success": False,
        "error": {"type": "ErreurProtocole", "message": "La requête du pont Python est invalide."},
    }


@pytest.mark.parametrize("valeur", [float("nan"), float("inf"), float("-inf")])
def test_le_pont_emet_une_erreur_json_assainie_puis_reprend(monkeypatch, capsys, valeur):
    requetes = '{"name":"outil_fictif"}\n{"name":"autre_outil_fictif"}\n'
    monkeypatch.setattr(bridge.sys, "stdin", StringIO(requetes))
    monkeypatch.setitem(
        bridge.OUTILS, "outil_fictif", lambda: {"valeur": valeur, "texte": "marqueur-fictif"}
    )
    monkeypatch.setitem(bridge.OUTILS, "autre_outil_fictif", lambda: "résultat suivant")

    bridge.main()

    sortie = capsys.readouterr().out
    assert all(texte not in sortie for texte in ("NaN", "Infinity", "marqueur-fictif"))
    lignes = [json.loads(ligne) for ligne in sortie.splitlines()]
    assert lignes == [
        {
            "success": False,
            "error": {"type": "ErreurProtocole", "message": "Le résultat du pont Python est invalide."},
        },
        {"success": True, "result": "résultat suivant"},
    ]
