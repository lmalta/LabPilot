"""Exports publics chargés à la demande pour éviter les imports circulaires."""

__all__ = ["interroger_ollama", "valider_configuration_ollama"]


def __getattr__(nom):
    if nom in __all__:
        from . import ollama

        return getattr(ollama, nom)
    raise AttributeError(nom)
