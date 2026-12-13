"""Collecte séquentielle. Seule une erreur RPC correctement corrélée autorise la suite."""

import ssl

from . import transport
from .api import LECTURES_2510, identifier
from .assemblage import assembler
from .normalisation import Adaptateur2510, Lot
from .transport import Configuration, Echec


def etat_stockage_truenas() -> dict:
    lots = {nom: Lot(erreur="collecte_interrompue") for lecture in LECTURES_2510 for nom in lecture.sections}
    en_cours = tuple(lots)
    try:
        configuration = Configuration.charger()
        with transport.ouvrir(configuration) as session:
            lectures = identifier(session, configuration)
            adaptateur = Adaptateur2510()
            for lecture in lectures:
                en_cours = lecture.sections
                try:
                    lignes = session.echanger(lecture.methode, lecture.parametres())
                except Echec as erreur:
                    if erreur.args[0] not in ("erreur_rpc", "methode_indisponible"):
                        raise
                    for nom in en_cours:
                        lots[nom].erreur = erreur.args[0]
                    continue
                for nom in en_cours:
                    lots[nom].erreur = None
                adaptateur.integrer(lecture, lignes, lots)
            en_cours = ()
    except Echec as erreur:
        code = erreur.args[0]
    except ssl.SSLError:
        code = "tls"
    except TimeoutError:
        code = "delai_depasse"
    except OSError:
        code = "connexion"
    else:
        return assembler(lots)
    for nom in en_cours:
        lots[nom].erreur = code
    return assembler(lots)
