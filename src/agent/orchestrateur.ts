import { OLLAMA_BUDGET_RESULTATS_RESEAU_OCTETS } from "../commun/configuration.js";
import { preparerMessagesOllama } from "../outils/projection-resultats-reseau.js";
import {
  convertirResultatEnMessageOutil,
  convertirToolCallEnExecution,
  OllamaClient,
} from "../ollama/ollama.js";
import { executerOutil } from "../outils/outils.js";
import { PontPython } from "../bridge/pont-python.js";
import type {
  Message,
  MessageAssistant,
  ToolResult,
} from "../commun/types.js";
import { HistoriqueMessages } from "../conversations/historique.js";

export class Orchestrateur {
  public constructor(
    private readonly pont: PontPython,
    private readonly ollama: OllamaClient,
    private readonly maxIterations = 10,
    private readonly budgetResultatsReseau = OLLAMA_BUDGET_RESULTATS_RESEAU_OCTETS,
  ) {}

  public async executerAppelOutil(
    message: Extract<Message, { role: "assistant" }>,
  ): Promise<ToolResult> {
    if (message.tool_calls === undefined) {
      throw new Error(
        "Le message assistant ne contient aucun appel d outil.",
      );
    }

    const appel = message.tool_calls[0];

    if (appel === undefined) {
      throw new Error(
        "Le message assistant contient une liste d appels d outils vide.",
      );
    }

    const execution =
      convertirToolCallEnExecution(appel);

    return executerOutil(this.pont, execution);
  }

  public async traiter(
    messages: Message[],
    historiqueExistant?: HistoriqueMessages,
  ): Promise<MessageAssistant> {
    const historique =
      historiqueExistant ??
      new HistoriqueMessages(messages);

  for (
    let iteration = 0;
    iteration < this.maxIterations;
    iteration += 1
  ) {
    const reponse = await this.ollama.chat(
      preparerMessagesOllama(historique.obtenir(), this.budgetResultatsReseau),
    );

    if (
      reponse.tool_calls === undefined ||
      reponse.tool_calls.length === 0
    ) {
      return reponse;
    }

      historique.ajouter(reponse);

      for (const appel of reponse.tool_calls) {
        const execution =
          convertirToolCallEnExecution(appel);

        const resultat = await executerOutil(
          this.pont,
          execution,
        );

        const messageOutil =
          convertirResultatEnMessageOutil(
            execution.name,
            resultat,
          );

        historique.ajouter(messageOutil);
      }

  }

  throw new Error(
    `La limite de ${this.maxIterations} itérations d orchestration a été atteinte.`,
  );
}
}
