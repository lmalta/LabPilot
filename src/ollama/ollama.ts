import { OLLAMA_ALLOWED_ENDPOINTS, OLLAMA_MODEL, OLLAMA_URL } from "../commun/configuration.js";
import { autoriserOrigine, echangerChat, ErreurOllama, preparerConnexion } from "./ollama-securite.js";
import { definitionsOutils } from "../labpilot.js";
import type { OrigineApprouvee } from "./ollama-securite.js";
import type {
  Message,
  MessageAssistant,
  MessageTool,
  ToolCall,
  ToolDefinition,
  ToolExecution,
} from "../commun/types.js";

interface RequeteOllama {
  model: string;
  messages: Message[];
  tools: ToolDefinition[];
  stream: false;
  think: false;
}

export function validerConfigurationOllama(): OrigineApprouvee {
  return autoriserOrigine(OLLAMA_URL, OLLAMA_ALLOWED_ENDPOINTS);
}

export class OllamaClient {
  public async chat(
    messages: Message[],
  ): Promise<MessageAssistant> {
    const payload: RequeteOllama = {
      model: OLLAMA_MODEL,
      messages,
      tools: definitionsOutils,
      stream: false,
      think: false,
    };

    const origine = validerConfigurationOllama();
    const plan = await preparerConnexion(origine);
    const resultat = await echangerChat(origine, plan, payload);
    if (typeof resultat !== "object" || resultat === null || !("message" in resultat) ||
        typeof resultat.message !== "object" || resultat.message === null || Array.isArray(resultat.message)) {
      throw new ErreurOllama("ollama_reponse_invalide");
    }
    return resultat.message as MessageAssistant;
  }
}

export function convertirToolCallEnExecution(
  appel: ToolCall,
): ToolExecution {
  return {
    name: appel.function.name,
    arguments: appel.function.arguments,
  };
}

export function convertirResultatEnMessageOutil(
  nomOutil: string,
  resultat: unknown,
): MessageTool {
  return {
    role: "tool",
    content: JSON.stringify(resultat),
    tool_name: nomOutil,
  };
}
