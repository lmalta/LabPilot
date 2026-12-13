
import { definitionsOutils } from "../labpilot.js";
import type { PontPython } from "../bridge/pont-python.js";
import type { ToolDefinition, ToolExecution, ToolResult } from "../commun/types.js";

export async function executerOutil(
  pont: Pick<PontPython, "executer">,
  execution: ToolExecution,
): Promise<ToolResult> {
  const outil = definitionsOutils.find(
    (definition) => definition.function.name === execution.name,
  );

  if (!outil) {
    return {
      success: false,
      error: {
        type: "OutilInconnu",
        message: `L outil "${execution.name}" n existe pas.`,
      },
    };
  }

  const schema = outil.function.parameters;
  if (schema.additionalProperties !== false) {
    return pont.executer(execution);
  }

  const argumentsValides = validerArgumentsReseau(execution.arguments, schema);
  if (argumentsValides === null) {
    return {
      success: false,
      error: {
        type: "ParametresInvalides",
        message: "Les paramètres de l’outil réseau sont invalides.",
      },
    };
  }

  return pont.executer({ ...execution, arguments: argumentsValides });
}

function validerArgumentsReseau(
  argumentsRecus: ToolExecution["arguments"],
  schema: ToolDefinition["function"]["parameters"],
): ToolExecution["arguments"] | null {
  if (
    typeof argumentsRecus !== "object" || argumentsRecus === null ||
    Array.isArray(argumentsRecus) ||
    schema.required.some((cle) => !Object.hasOwn(argumentsRecus, cle))
  ) {
    return null;
  }

  const prototype = Object.getPrototypeOf(argumentsRecus);
  if (prototype !== Object.prototype && prototype !== null) {
    return null;
  }

  const resultat: ToolExecution["arguments"] = {};
  for (const cle of Reflect.ownKeys(argumentsRecus)) {
    if (typeof cle !== "string" || !Object.hasOwn(schema.properties, cle)) {
      return null;
    }
    const parametre = schema.properties[cle];
    if (!parametre) {
      return null;
    }
    const valeur = argumentsRecus[cle];
    if (parametre.type === "integer") {
      // En JavaScript, 101 et 101.0 représentent la même valeur numérique.
      if (
        typeof valeur !== "number" || !Number.isSafeInteger(valeur) ||
        (parametre.minimum !== undefined && valeur < parametre.minimum) ||
        (parametre.maximum !== undefined && valeur > parametre.maximum)
      ) {
        return null;
      }
    } else if (typeof valeur !== parametre.type) {
      return null;
    }
    if (cle === "noeud" && typeof valeur === "string" && (
      valeur.length === 0 || valeur.length > 253 ||
      valeur === "." || valeur === ".." || /[^A-Za-z0-9_.-]/u.test(valeur)
    )) {
      return null;
    }
    resultat[cle] = valeur;
  }

  for (const [cle, parametre] of Object.entries(schema.properties)) {
    if (!Object.hasOwn(resultat, cle) && parametre.default !== undefined) {
      resultat[cle] = parametre.default;
    }
  }
  return resultat;
}
