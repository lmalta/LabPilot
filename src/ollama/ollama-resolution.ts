import processus from "node:child_process";
import { performance } from "node:perf_hooks";
import { localiserEnvironnementPython } from "../bridge/environnement-python.js";

export const MAX_ADRESSES = 64;
const MAX_OCTETS = 8192;
const BUDGET_MS = 3000;

// Réutiliser le programme getaddrinfo validé pour conserver notamment le
// scope_id IPv6, absent du contrat de retour de dns.lookup. Node supervise
// directement cet enfant unique. Aucun pont ni chargement de configuration.
const PROGRAMME = `
import sys
sys.path.insert(0, sys.argv.pop())
from labpilot.ollama.ollama_resolution import _PROGRAMME
exec(_PROGRAMME)
`;

export type CodeResolution =
  | "ollama_resolution_echouee"
  | "ollama_resolution_delai_depasse"
  | "ollama_resolution_invalide";

export type ResultatResolution = { donnees: unknown } | { code: CodeResolution };

let enfantActif: processus.ChildProcess | undefined;

export async function resoudreSysteme(nomAbsolu: string): Promise<ResultatResolution> {
  if (enfantActif) return { code: "ollama_resolution_echouee" };

  const echeance = performance.now() + BUDGET_MS;
  let enfant: processus.ChildProcessByStdio<null, import("node:stream").Readable, null>;
  try {
    const { racine, interpreteur } = localiserEnvironnementPython();
    enfant = processus.spawn(
      interpreteur,
      ["-I", "-B", "-S", "-c", PROGRAMME, nomAbsolu, String(MAX_ADRESSES), racine],
      { env: {}, shell: false, stdio: ["ignore", "pipe", "ignore"] },
    );
  } catch {
    return { code: "ollama_resolution_echouee" };
  }
  enfantActif = enfant;

  return new Promise((resoudre) => {
    const blocs: Buffer[] = [];
    let taille = 0;
    let termine = false;

    const finir = (resultat: ResultatResolution) => {
      if (termine) return;
      termine = true;
      clearTimeout(minuteur);
      resoudre(resultat);
    };
    const interrompre = (code: CodeResolution) => {
      if (termine) return;
      finir({ code });
      enfant.stdout.destroy();
      // Node récupère l’enfant de façon asynchrone. Garder la référence
      // jusqu’à close, même si le noyau retarde la terminaison.
      try {
        enfant.kill("SIGKILL");
      } catch {
        // La récupération reste suivie par l’événement close.
      }
    };
    const minuteur = setTimeout(
      () => interrompre("ollama_resolution_delai_depasse"),
      Math.max(0, Math.ceil(echeance - performance.now())),
    );

    enfant.stdout.on("data", (bloc: Buffer) => {
      if (termine) return;
      if (performance.now() >= echeance) {
        interrompre("ollama_resolution_delai_depasse");
        return;
      }
      taille += bloc.length;
      if (taille > MAX_OCTETS) interrompre("ollama_resolution_invalide");
      else blocs.push(bloc);
    });
    enfant.stdout.on("error", () => interrompre("ollama_resolution_echouee"));
    enfant.on("error", () => interrompre("ollama_resolution_echouee"));
    enfant.once("close", (code) => {
      enfantActif = undefined;
      if (termine) return;
      if (performance.now() >= echeance) {
        finir({ code: "ollama_resolution_delai_depasse" });
        return;
      }
      if (code !== 0) {
        finir({ code: code === 3 ? "ollama_resolution_invalide" : "ollama_resolution_echouee" });
        return;
      }
      const texte = Buffer.concat(blocs).toString("utf8");
      if (!/^[\x20-\x7e]*\n(?![\s\S])/.test(texte)) {
        finir({ code: "ollama_resolution_invalide" });
        return;
      }
      try {
        finir({ donnees: JSON.parse(texte) as unknown });
      } catch {
        finir({ code: "ollama_resolution_invalide" });
      }
    });
  });
}
