import { accessSync, constants, statSync } from "node:fs";
import { basename, dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

export function localiserEnvironnementPython(): { racine: string; interpreteur: string } {
  const module = fileURLToPath(import.meta.url);
  const dossierSources = dirname(dirname(module));
  const parent = dirname(dossierSources);
  const compile = module.endsWith(".js");
  const racine = compile ? dirname(parent) : parent;
  const interpreteur = join(racine, ".venv", "bin", "python");

  try {
    if (basename(dossierSources) !== "src" || (compile && basename(parent) !== "dist")) {
      throw new Error();
    }
    const fichiers = [
      join(racine, "package.json"),
      join(racine, "labpilot", "bridge", "__main__.py"),
      join(racine, "labpilot", "bridge", "bridge.py"),
      join(racine, "labpilot", "ollama", "ollama_resolution.py"),
      join(racine, ".venv", "pyvenv.cfg"),
      interpreteur,
    ];
    if (!fichiers.every((fichier) => statSync(fichier).isFile())) throw new Error();
    accessSync(interpreteur, constants.X_OK);
  } catch {
    throw new Error("L’environnement Python de LabPilot est introuvable ou invalide.");
  }
  // Conserver le chemin du lien de la venv pour que Python trouve pyvenv.cfg.
  return { racine, interpreteur };
}
