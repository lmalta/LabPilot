"""Audit en lecture seule des adresses MAC déclarées dans Proxmox."""

from .audit_mac_collecte import _collecter_configurations_mac
from .audit_mac_contrats import construire_audit_mac


def audit_mac_proxmox() -> dict:
    """Agrège une seule collecte des configurations des invités visibles."""
    try:
        collecte = _collecter_configurations_mac()
    except Exception:
        message = "La collecte interne des adresses MAC Proxmox a échoué."
    else:
        try:
            resultat = construire_audit_mac(
                collecte.couverture, collecte.occurrences, diagnostics=collecte.diagnostics,
            )
            if collecte.etat_execution not in ("fin_normale", "erreur_enfant", "interruption_superviseur"):
                raise ValueError("État d’exécution inconnu.")
            if collecte.etat_execution != "fin_normale" and not any(
                diagnostic["source"] in ("inventaire", "audit")
                and diagnostic["code"] not in ("cible_non_resolue", "plafond_configurations")
                for diagnostic in resultat["diagnostics"]
            ):
                raise ValueError("Une collecte interrompue exige un diagnostic d’exécution.")
            return resultat
        except Exception:
            message = "Le résultat interne de l’audit des adresses MAC Proxmox est invalide."

    erreur = RuntimeError(message)
    try:
        raise erreur
    finally:
        # Python rattache le contexte actif au moment de la levée, même hors de nos except.
        erreur.__context__ = None
