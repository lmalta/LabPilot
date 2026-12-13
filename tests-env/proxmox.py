from commun import lancer


def controle(lire):
    resultat = lire("/api2/json/version")
    version = resultat.get("version") if isinstance(resultat, dict) else None
    return isinstance(version, str) and bool(version.strip())


if __name__ == "__main__":
    raise SystemExit(lancer("Proxmox", controle))
