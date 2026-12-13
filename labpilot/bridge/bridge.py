import json
import sys

from labpilot.commun.json_strict import lire_flottant_fini, refuser_constante
from labpilot.agent.tools import OUTILS


def traiter_requete(requete: dict) -> dict:
    nom_outil = requete["name"]
    arguments = requete.get("arguments", {})

    outil = OUTILS.get(nom_outil)

    if outil is None:
        return {
            "success": False,
            "error": {
                "type": "OutilInconnu",
                "message": f'L outil "{nom_outil}" n existe pas.',
            },
        }

    try:
        resultat = outil(**arguments)

        return {
            "success": True,
            "result": resultat,
        }

    except Exception as erreur:
        return {
            "success": False,
            "error": {
                "type": type(erreur).__name__,
                "message": str(erreur),
            },
        }


def main() -> None:
    for ligne in sys.stdin:
        ligne = ligne.strip()

        if not ligne:
            continue

        try:
            requete = json.loads(
                ligne,
                parse_constant=refuser_constante,
                parse_float=lire_flottant_fini,
            )
        except (ValueError, RecursionError):
            reponse = _erreur_protocole("La requête du pont Python est invalide.")
        else:
            try:
                reponse = traiter_requete(requete)
            except Exception:
                reponse = _erreur_protocole("La requête du pont Python est invalide.")

        try:
            sortie = json.dumps(reponse, allow_nan=False)
        except (TypeError, ValueError, RecursionError, OverflowError):
            sortie = json.dumps(
                _erreur_protocole("Le résultat du pont Python est invalide."),
                allow_nan=False,
            )
        print(sortie, flush=True)


def _erreur_protocole(message: str) -> dict:
    return {"success": False, "error": {"type": "ErreurProtocole", "message": message}}


if __name__ == "__main__":
    main()
