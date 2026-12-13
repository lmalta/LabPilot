"""Contrat des seules requêtes documentées pour la famille stable 25.10."""

import json
import re
from dataclasses import dataclass

from .transport import Echec


@dataclass(frozen=True)
class Lecture:
    methode: str
    sections: tuple[str, ...]
    limite: int
    champs: tuple[str, ...]
    proprietes: tuple[str, ...] = ()

    def parametres(self):
        # Une ligne sentinelle évite de qualifier un résultat tronqué de complet.
        options = {"limit": self.limite + 1, "select": list(self.champs)}
        if self.proprietes:
            options["extra"] = {"properties": list(self.proprietes)}
        if self.methode == "pool.dataset.query":
            options["extra"].update(flat=True, retrieve_user_props=False, snapshots=False)
        return [[], options]


_PROPRIETES = ("used", "available", "volsize", "quota", "refquota", "compression", "compressratio")
LECTURES_2510 = (
    Lecture("pool.query", ("pools", "vdevs", "scrubs"), 32,
            ("id", "name", "status", "healthy", "warning", "size", "allocated", "free", "topology", "scan")),
    Lecture("disk.query", ("disques",), 128, ("name", "size", "type")),
    Lecture("pool.dataset.query", ("datasets", "zvols"), 256, ("id", "type", "pool", *_PROPRIETES), _PROPRIETES),
    Lecture("pool.snapshot.query", ("snapshots",), 512, ("id", "dataset", "properties"), ("used",)),
    Lecture("pool.scrub.query", ("taches_scrub",), 64, ("id", "pool", "enabled")),
    Lecture("replication.query", ("replications",), 128, ("id", "enabled", "state")),
)


def verifier_appel(methode, params, rang):
    if rang == 0 and methode == "auth.login_ex" and type(params) is list and len(params) == 1:
        p = params[0]
        if (type(p) is dict and set(p) == {"mechanism", "username", "api_key", "login_options"}
                and p["mechanism"] == "API_KEY_PLAIN" and type(p["login_options"]) is dict
                and set(p["login_options"]) == {"user_info"} and p["login_options"]["user_info"] is False
                and all(type(p[k]) is str and p[k].isprintable() and 0 < len(p[k]) <= maximum
                        for k, maximum in (("username", 128), ("api_key", 1024)))):
            return
    if rang == 1 and methode == "system.version" and params == []:
        return
    if 2 <= rang < 2 + len(LECTURES_2510):
        lecture = LECTURES_2510[rang - 2]
        if (methode == lecture.methode and params == lecture.parametres()
                and json.dumps(params, sort_keys=True) == json.dumps(lecture.parametres(), sort_keys=True)):
            return
    raise Echec("appel_refuse")


def identifier(session, configuration):
    try:
        reponse = session.echanger("auth.login_ex", [{
            "mechanism": "API_KEY_PLAIN", "username": configuration.utilisateur,
            "api_key": configuration.cle, "login_options": {"user_info": False},
        }])
    except Echec as erreur:
        if erreur.args[0] in ("erreur_rpc", "methode_indisponible"):
            raise Echec("authentification") from None
        raise
    if type(reponse) is not dict or reponse.get("response_type") != "SUCCESS":
        raise Echec("authentification")
    version = session.echanger("system.version", [])
    if type(version) is not str or not re.fullmatch(r"TrueNAS-(?:SCALE-)?25\.10\.(?:[0-7]|[023]\.1)", version):
        raise Echec("version_non_qualifiee")
    return LECTURES_2510
