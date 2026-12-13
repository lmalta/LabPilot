import "dotenv/config";
import { lireBudgetResultatsReseau } from "../outils/projection-resultats-reseau.js";

export const OLLAMA_URL = process.env.OLLAMA_URL;
export const OLLAMA_ALLOWED_ENDPOINTS = process.env.OLLAMA_ALLOWED_ENDPOINTS;

export const OLLAMA_MODEL =
  process.env.OLLAMA_MODEL ?? "<MODELE_OLLAMA>";


export const OLLAMA_BUDGET_RESULTATS_RESEAU_OCTETS =
  lireBudgetResultatsReseau(process.env.OLLAMA_BUDGET_RESULTATS_RESEAU_OCTETS);
