import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import test, { type TestContext } from "node:test";
import { promisify } from "node:util";

import { DepotConversationsSQLite } from "../../src/conversations/depot-conversations-sqlite.js";
import { HistoriqueMessages } from "../../src/conversations/historique.js";
import { Orchestrateur } from "../../src/agent/orchestrateur.js";
import { PontPython } from "../../src/bridge/pont-python.js";
import { ServiceConversations } from "../../src/conversations/service-conversations.js";
import type { Message, MessageAssistant, MessageTool, ToolExecution, ToolResult } from "../../src/commun/types.js";

const local = "etat_reseau_local";
const noeud = "inventaire_reseau_noeud_proxmox";
const invite = "inventaire_reseau_invite_proxmox";
const audit = "audit_mac_proxmox";
const outilsReseau = new Set([local, noeud, invite, audit]);

const { stdout } = await promisify(execFile)(".venv/bin/python", ["tests-ts/fixtures/projection_reseau.py"], {
  encoding: "utf8", maxBuffer: 4 * 1024 * 1024, timeout: 5000,
  env: { PYTHONDONTWRITEBYTECODE: "1", PYTHON_DOTENV_DISABLED: "1" },
});
const fixtures = JSON.parse(stdout);

const reponseFinale: MessageAssistant = { role: "assistant", content: "Réponse simulée." };
const succes = (result: unknown): ToolResult => ({ success: true, result });

function appel(name: string, argumentsOutil: ToolExecution["arguments"] = {}): ToolExecution {
  return { name, arguments: argumentsOutil };
}

function demander(...appels: ToolExecution[]): MessageAssistant {
  return { role: "assistant", content: "", tool_calls: appels.map((execution) => ({ function: execution })) };
}

function resultatOutil(tool_name: string, resultat: ToolResult): MessageTool {
  return { role: "tool", tool_name, content: JSON.stringify(resultat) };
}

function messagesOutils(messages: readonly Message[]): MessageTool[] {
  return messages.filter((message): message is MessageTool => message.role === "tool");
}

function messagesReseau(messages: readonly Message[]): MessageTool[] {
  return messagesOutils(messages).filter((message) => outilsReseau.has(message.tool_name));
}

function volumeReseau(messages: readonly Message[]): number {
  return messagesReseau(messages).reduce((total, message) => total + Buffer.byteLength(message.content, "utf8"), 0);
}

function signal<T>() {
  let resoudre!: (valeur: T) => void;
  const attente = new Promise<T>((resolve) => { resoudre = resolve; });
  return { attente, resoudre };
}

function simuler(
  t: TestContext,
  reponses: MessageAssistant[],
  repondreAuPont: (execution: ToolExecution) => Promise<ToolResult> | ToolResult,
) {
  const requetes: Message[][] = [];
  const executions: ToolExecution[] = [];
  const pont = new PontPython();
  t.mock.method(pont, "executer", async (execution: ToolExecution) => {
    executions.push(execution);
    return repondreAuPont(execution);
  });
  const ollama = {
    async chat(messages: Message[]): Promise<MessageAssistant> {
      requetes.push(structuredClone(messages));
      const reponse = reponses[requetes.length - 1];
      assert.ok(reponse, "Appel Ollama inattendu.");
      return reponse;
    },
  };
  return { orchestrateur: new Orchestrateur(pont, ollama), requetes, executions };
}

test("une réponse directe du modèle ne déclenche aucun outil", async (t) => {
  const { orchestrateur, requetes, executions } = simuler(t, [reponseFinale], () =>
    assert.fail("Un outil a été déclenché sans appel du modèle."));
  const message: Message = { role: "user", content: "Explique ce que tu peux consulter." };
  assert.deepEqual(await orchestrateur.traiter([message]), reponseFinale);
  assert.deepEqual(requetes, [[message]]);
  assert.deepEqual(executions, []);
});

test("l’orchestrateur enchaîne les appels dans l’ordre et continue après les erreurs", { timeout: 5000 }, async (t) => {
  const premierLot = demander(appel(local), appel(noeud, { noeud: "pve-exemple" }), appel("heure_actuelle"));
  const secondLot = demander(appel(invite, { vmid: true }), appel("outil_fictif_inconnu"),
    appel(noeud, { noeud: "pve-autre-exemple" }), appel("heure_dans", { minutes: 1 }));
  const erreurMetier: ToolResult = {
    success: false, error: { type: "RuntimeError", message: "Authentification Proxmox refusée." },
  };
  const retourLocal = signal<ToolResult>();
  const entreeLocale = signal<void>();
  const { orchestrateur, requetes, executions } = simuler(t, [premierLot, secondLot, reponseFinale], (execution) => {
    switch (execution.name) {
      case local:
        entreeLocale.resoudre();
        return retourLocal.attente;
      case noeud:
        return execution.arguments.noeud === "pve-exemple" ? succes(fixtures.noeud) : erreurMetier;
      case "heure_actuelle":
      case "heure_dans":
        return succes("heure fictive");
      default:
        return assert.fail("Le pont a reçu un appel inattendu.");
    }
  });
  const utilisateur: Message = { role: "user", content: "Consulte le réseau et donne l’heure." };
  const enCours = orchestrateur.traiter([utilisateur]);
  await Promise.race([entreeLocale.attente, enCours.then(() => assert.fail("Appel local absent."))]);
  assert.deepEqual(executions, [appel(local)]);
  assert.equal(requetes.length, 1);
  retourLocal.resoudre(succes(fixtures.local));

  assert.deepEqual(await enCours, reponseFinale);
  assert.deepEqual(executions, [
    appel(local), appel(noeud, { noeud: "pve-exemple" }), appel("heure_actuelle"),
    appel(noeud, { noeud: "pve-autre-exemple" }), appel("heure_dans", { minutes: 1 }),
  ]);
  assert.equal(requetes.length, 3);
  assert.ok(requetes.every((messages) => volumeReseau(messages) <= 2048));
  const [initiale, deuxieme, troisieme] = requetes;
  assert.deepEqual(initiale, [utilisateur]);
  assert.ok(deuxieme && troisieme);
  assert.deepEqual(deuxieme.slice(0, 2), [utilisateur, premierLot]);
  assert.deepEqual(deuxieme.slice(2).map((m) => m.role), ["tool", "tool", "tool"]);
  assert.deepEqual(messagesOutils(deuxieme).map((m) => m.tool_name), [local, noeud, "heure_actuelle"]);
  assert.deepEqual(troisieme[5], secondLot);
  assert.deepEqual(troisieme.slice(6).map((m) => m.role), ["tool", "tool", "tool", "tool"]);
  assert.deepEqual(messagesOutils(troisieme).slice(3).map((m) => m.tool_name),
    [invite, "outil_fictif_inconnu", noeud, "heure_dans"]);
  const [reseauLocal, reseauNoeud] = messagesReseau(troisieme);
  assert.ok(reseauLocal && reseauNoeud);
  assert.equal(JSON.parse(reseauLocal.content).result.statut, "partielle");
  assert.equal(JSON.parse(reseauNoeud.content).result.statut, "indisponible");
  const [invalide, inconnu, metier, heure] = messagesOutils(troisieme).slice(3);
  assert.ok(invalide && inconnu && metier && heure);
  assert.equal(JSON.parse(invalide.content).error.type, "ParametresInvalides");
  assert.equal(JSON.parse(inconnu.content).error.type, "OutilInconnu");
  assert.deepEqual(JSON.parse(metier.content), erreurMetier);
  assert.deepEqual(JSON.parse(heure.content), succes("heure fictive"));
});

test("l’inventaire déclaré et l’observation demandée restent deux appels distincts", async (t) => {
  const declare = demander(appel(invite, { vmid: 101 }));
  const observe = demander(appel(invite, { vmid: 101, observer: true }));
  const { orchestrateur, requetes, executions } = simuler(t, [declare, observe, reponseFinale], (execution) =>
    succes(execution.arguments.observer ? fixtures.observe : fixtures.invite));
  assert.deepEqual(await orchestrateur.traiter([{ role: "user", content: "Compare la configuration et l’observation." }]),
    reponseFinale);
  assert.deepEqual(executions, [appel(invite, { vmid: 101, observer: false }), appel(invite, { vmid: 101, observer: true })]);
  assert.deepEqual(declare.tool_calls?.[0]?.function.arguments, { vmid: 101 });
  const derniere = requetes.at(-1);
  assert.ok(derniere);
  assert.ok(volumeReseau(derniere) <= 2048);
  const [configuration, observation] = messagesReseau(derniere).map((m) => JSON.parse(m.content));
  assert.equal(configuration.result.sections.observation.etat, "non_demande");
  assert.equal(configuration.result.statut, "partielle");
  assert.equal(observation.result.sections.observation.etat, "connu");
});

test("une reprise projette un ancien audit sans le rejouer, puis conserve le nouvel audit intégral", async (t) => {
  const depot = new DepotConversationsSQLite(":memory:");
  t.after(() => depot.fermer());
  const { id } = depot.creerConversation();
  const ancienAppel = demander(appel(audit));
  const ancien = resultatOutil(audit, succes(fixtures.audits[22]));
  depot.ajouterMessage(id, { role: "user", content: "Lancer un premier audit." });
  depot.ajouterMessage(id, ancienAppel);
  depot.ajouterMessage(id, ancien);
  const historiqueInitial = depot.obtenirMessages(id);

  const nouvelAudit = resultatOutil(audit, succes(fixtures.mixte));
  const lot = demander(appel(audit), appel("heure_actuelle"));
  const supplement = demander(appel("heure_dans", { minutes: 1 }));
  const { orchestrateur, requetes, executions } = simuler(t, [lot, supplement, reponseFinale], (execution) =>
    execution.name === audit ? succes(fixtures.mixte) : succes("heure fictive"));
  const service = new ServiceConversations(depot, orchestrateur);
  service.reprendreConversation(id);
  assert.deepEqual(await service.envoyerMessage(id, "Lance un nouvel audit et indique l’heure."), reponseFinale);
  assert.deepEqual(executions, [appel(audit), appel("heure_actuelle"), appel("heure_dans", { minutes: 1 })]);
  assert.deepEqual(requetes.map((m) => messagesReseau(m).length), [1, 2, 2]);
  for (const messages of requetes) {
    assert.ok(volumeReseau(messages) <= 2048);
    const [ancienneVue, nouvelleVue] = messagesReseau(messages).map((m) => JSON.parse(m.content));
    assert.equal(ancienneVue.projection, "reduite");
    assert.equal(ancienneVue.result.statut, "complete");
    assert.equal(ancienneVue.result.nombre_paires, 231);
    assert.ok(ancienneVue.result.omis_du_contexte.evaluations > 0);
    if (nouvelleVue) {
      assert.equal(nouvelleVue.projection, "reduite");
      assert.deepEqual(nouvelleVue.result.couverture, fixtures.mixte.couverture);
      assert.equal(nouvelleVue.result.statut, "partielle");
      assert.equal(nouvelleVue.result.evaluations_tronquees, fixtures.mixte.evaluations_tronquees);
      assert.ok(nouvelleVue.result.omis_du_contexte.evaluations > 0);
    }
  }
  const relus = depot.obtenirMessages(id);
  assert.deepEqual(relus.slice(0, historiqueInitial.length), historiqueInitial);
  assert.deepEqual(messagesReseau(relus), [ancien, nouvelAudit]);
});

test("plusieurs audits peuvent épuiser le budget minimal par défaut sans perdre leurs réponses", async (t) => {
  const depot = new DepotConversationsSQLite(":memory:");
  t.after(() => depot.fermer());
  const { id } = depot.creerConversation();
  const resultat = succes(fixtures.audits[22]);
  const lot = demander(...Array.from({ length: 4 }, () => appel(audit)));
  const { orchestrateur, requetes, executions } = simuler(t, [lot], () => resultat);
  const service = new ServiceConversations(depot, orchestrateur);
  await assert.rejects(service.envoyerMessage(id, "Lance les audits demandés."), /Budget des résultats réseau insuffisant/u);
  assert.equal(requetes.length, 1);
  assert.deepEqual(executions, Array.from({ length: 4 }, () => appel(audit)));
  assert.deepEqual(messagesReseau(depot.obtenirMessages(id)),
    Array.from({ length: 4 }, () => resultatOutil(audit, resultat)));
});

test("la limite d’orchestration s’applique après dix cycles et refuse un onzième appel Ollama", async (t) => {
  const lot = demander(appel("heure_actuelle"), appel("heure_dans", { minutes: 1 }));
  const { orchestrateur, requetes, executions } = simuler(t, Array.from({ length: 10 }, () => lot),
    () => succes("heure fictive"));
  const historique = new HistoriqueMessages([{ role: "user", content: "Vérifie la limite fictive." }]);
  await assert.rejects(orchestrateur.traiter([], historique), /limite de 10 itérations/u);
  assert.deepEqual(requetes.map((messages) => messagesOutils(messages).length),
    Array.from({ length: 10 }, (_, index) => index * 2));
  assert.deepEqual(executions, Array.from({ length: 10 }, () =>
    [appel("heure_actuelle"), appel("heure_dans", { minutes: 1 })]).flat());
  assert.equal(messagesOutils(historique.obtenir()).length, 20);
});
