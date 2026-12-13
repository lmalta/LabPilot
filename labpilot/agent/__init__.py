"""Exports publics chargés à la demande pour éviter les imports circulaires."""

__all__ = ["Agent", "MAX_CYCLES_OUTILS", "executer_outil"]


def __getattr__(nom):
    if nom in __all__:
        from . import agent

        return getattr(agent, nom)
    raise AttributeError(nom)
