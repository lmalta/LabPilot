from commun import lancer


def controle(lire):
    resultat = lire("/api/")
    return isinstance(resultat, dict) and resultat.get("message") == "API running."


if __name__ == "__main__":
    raise SystemExit(lancer("Home Assistant", controle))
