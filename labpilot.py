import sys

from labpilot.agent import Agent
from labpilot.ollama import valider_configuration_ollama
from labpilot.ollama.ollama_securite import ErreurOllama


def main() -> int:
    try:
        valider_configuration_ollama()
        agent = Agent()
        reponse = agent.executer(
            "Réponds simplement : LabPilot fonctionne."
        )
    except ErreurOllama as erreur:
        print(f"{erreur.code} — {erreur}", file=sys.stderr)
        return 1
    print(reponse)
    return 0


if __name__ == "__main__":
    sys.exit(main())
