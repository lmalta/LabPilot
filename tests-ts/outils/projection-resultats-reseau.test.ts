import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import test from "node:test";
import { promisify } from "node:util";

import { DepotConversationsSQLite } from "../../src/conversations/depot-conversations-sqlite.js";
import { Orchestrateur } from "../../src/agent/orchestrateur.js";
import { PontPython } from "../../src/bridge/pont-python.js";
import { lireBudgetResultatsReseau, preparerMessagesOllama } from "../../src/outils/projection-resultats-reseau.js";
import { ServiceConversations } from "../../src/conversations/service-conversations.js";
import type { Message, MessageAssistant, MessageTool } from "../../src/commun/types.js";

const audit = "audit_mac_proxmox";
const invite = "inventaire_reseau_invite_proxmox";
const octets = (contenu: string) => Buffer.byteLength(contenu, "utf8");

function messageOutil(tool_name: string, result: unknown): MessageTool {
  return { role: "tool", tool_name, content: JSON.stringify({ success: true, result }) };
}

function reseau(messages: readonly Message[]): MessageTool[] {
  return messages.filter((m): m is MessageTool => m.role === "tool" && [audit, invite,
    "etat_reseau_local", "inventaire_reseau_noeud_proxmox"].includes(m.tool_name));
}

function volume(messages: readonly Message[]): number {
  return reseau(messages).reduce((total, m) => total + octets(m.content), 0);
}

const { stdout } = await promisify(execFile)(".venv/bin/python", ["tests-ts/fixtures/projection_reseau.py"], {
  encoding: "utf8", maxBuffer: 4 * 1024 * 1024, env: { PYTHONDONTWRITEBYTECODE: "1", PYTHON_DOTENV_DISABLED: "1" },
});
const fixtures = JSON.parse(stdout);

function auditFictif(taille = 22) {
  return structuredClone(fixtures.audits[taille]);
}

function contenuUnique(messages: readonly Message[]): string {
  const [message] = reseau(messages);
  assert.ok(message);
  return message.content;
}

test("le budget est strict, positif et sûr", () => {
  assert.equal(lireBudgetResultatsReseau(undefined), 2048);
  assert.equal(lireBudgetResultatsReseau("4096"), 4096);
  assert.equal(lireBudgetResultatsReseau("9007199254740991"), Number.MAX_SAFE_INTEGER);
  for (const valeur of ["", " 2048", "2048\n", "0", "-1", "+1", "1.5", "2e3", "0x40",
    "NaN", "Infinity", "9007199254740992"]) {
    assert.throws(() => lireBudgetResultatsReseau(valeur), /entier sûr strictement positif/u);
  }
});

test("un JSON réseau reconnu est transmis exactement au seuil UTF-8", () => {
  const erreur: MessageTool = {
    role: "tool", tool_name: audit,
    content: JSON.stringify({ success: false, error: { type: "RuntimeError", message: "Échec assaini." } }),
  };
  assert.ok(octets(erreur.content) > erreur.content.length);
  assert.equal(preparerMessagesOllama([erreur], octets(erreur.content))[0], erreur);
  assert.throws(() => preparerMessagesOllama([erreur], octets(erreur.content) - 1), /insuffisant/u);
  const petit = messageOutil(audit, auditFictif(1));
  assert.equal(preparerMessagesOllama([petit], 2048)[0], petit);
});

test("les historiques réseau inconnus ont un marqueur borné sans reprendre leur contenu", () => {
  const nonValides: MessageTool[] = [{ role: "tool", tool_name: audit, content: "confidentiel-fictif" },
    messageOutil(audit, { statut: "complete" }),
    messageOutil(invite, { statut: "futur" }),
  ];
  for (const original of nonValides) {
    const contenu = contenuUnique(preparerMessagesOllama([original], 2048));
    assert.deepEqual(JSON.parse(contenu), {
      projection: "non_reconnue", message: "Résultat réseau historique non interprétable. Détails indisponibles dans ce contexte.",
    });
    assert.ok(!contenu.includes(original.content));
  }
  assert.throws(() => preparerMessagesOllama(nonValides, 12), /insuffisant/u);
});

test("la projection d’inventaire conserve les états et les vrais compteurs", () => {
  const resultat = fixtures.invite;
  const message = Object.freeze(messageOutil(invite, resultat));
  const contenu = contenuUnique(preparerMessagesOllama([message], 1100));
  const vue = JSON.parse(contenu);
  assert.equal(vue.projection, "reduite");
  assert.ok(octets(contenu) <= 1100);
  assert.partialDeepStrictEqual(vue.result, {
    statut: "partielle", cible: resultat.cible, diagnostics: resultat.diagnostics,
    sections: {
      configuration: { lignes_disponibles: 10, nombre_rejets: 2, nature: "declaree" },
      observation: { etat: "non_demande", lignes_disponibles: null, nature: "observee" },
    },
    correspondances: { etat: "absence_observation", par_etat: null },
    lignes_omises_du_contexte: {
      configuration: 10 - (vue.details?.length ?? 0), observation: 0, correspondances: 0,
    },
  });
  assert.deepEqual(JSON.parse(message.content).result, resultat);
  assert.equal(contenuUnique(preparerMessagesOllama([message], 1100)), contenu);
});

test("les sections locales et du nœud gardent les états indisponibles et les listes connues vides", () => {
  const local = messageOutil("etat_reseau_local", { ...fixtures.local, extension_fictive: "é".repeat(1500) });
  const noeud = messageOutil("inventaire_reseau_noeud_proxmox", {
    ...fixtures.noeud, extension_fictive: "é".repeat(1500),
  });
  const [a, b] = reseau(preparerMessagesOllama([local, noeud], 2048));
  assert.ok(a && b);
  assert.partialDeepStrictEqual(JSON.parse(a.content).result, {
    statut: "partielle",
    sections: { interfaces: { lignes_disponibles: null }, adresses: { lignes_disponibles: 0 } },
  });
  assert.partialDeepStrictEqual(JSON.parse(b.content).result, {
    statut: "indisponible", sections: { configuration: { lignes_disponibles: null, nature: "declaree" } },
  });
});

test("les audits distinguent les omissions de présentation et la troncature métier", () => {
  for (const taille of [10, 22, 100, 500, 1000]) {
    const resultat = auditFictif(taille);
    const original = messageOutil(audit, resultat);
    const contenu = contenuUnique(preparerMessagesOllama([original], 2048));
    const vue = JSON.parse(contenu);
    assert.ok(octets(contenu) <= 2048);
    assert.equal(vue.projection, "reduite");
    assert.partialDeepStrictEqual(vue.result, {
      statut: "complete", couverture: resultat.couverture, constat: "doublons_declares_detectes",
      nombre_paires: resultat.nombre_paires, evaluations_tronquees: resultat.evaluations_tronquees,
      risque_l2: "indetermine",
      totaux_derives: { groupes: 1, occurrences_dans_groupes: taille, evaluations: Math.min(200, resultat.nombre_paires) },
    });
    const details: { index?: number; paire?: number[] }[] = vue.details ?? [];
    const membresVisibles = new Set(details.flatMap((detail) => detail.index === undefined ? [] : [detail.index]));
    const pairesVisibles = details.flatMap((detail) => detail.paire ? [detail.paire] : []);
    assert.equal(vue.result.omis_du_contexte.evaluations, Math.min(200, resultat.nombre_paires) - pairesVisibles.length);
    assert.equal(vue.result.omis_du_contexte.occurrences_dans_groupes, taille - membresVisibles.size);
    for (const paire of pairesVisibles) {
      assert.ok(paire.every((index) => membresVisibles.has(index)));
    }
    assert.equal(contenuUnique(preparerMessagesOllama([original], 2048)), contenu);
  }
});

test("plusieurs groupes, indices et interruption conservent leurs diagnostics et leurs totaux", () => {
  const resultat = fixtures.mixte;
  assert.equal(resultat.groupes.reduce((total: number, groupe: { evaluations: unknown[] }) =>
    total + groupe.evaluations.length, 0), 200);
  const vue = JSON.parse(contenuUnique(preparerMessagesOllama([messageOutil(audit, resultat)], 1600)));
  assert.partialDeepStrictEqual(vue.result, {
    statut: "partielle", couverture: resultat.couverture, diagnostics: resultat.diagnostics,
    totaux_derives: { groupes: 2, occurrences_dans_groupes: 24, doublon_declare: 1, indice_a_confirmer: 1 },
  });
});

test("le budget est global, maintient la séquence et favorise le résultat récent", () => {
  const ancien = messageOutil(audit, auditFictif(22));
  const recent = messageOutil(audit, auditFictif(100));
  const autre = messageOutil("etat_proxmox", { texte: "é".repeat(2000) });
  const tous = Object.freeze([ancien, autre, recent]);
  const vues = preparerMessagesOllama(tous, 2048);
  assert.equal(vues.length, 3);
  assert.equal(vues[1], autre);
  assert.ok(volume(vues) <= 2048);
  const [a, b] = reseau(vues).map((m) => JSON.parse(m.content));
  assert.ok((b.details?.length ?? 0) > (a.details?.length ?? 0));
  assert.equal(a.result.totaux_derives.occurrences_dans_groupes, 22);
  assert.equal(b.result.totaux_derives.occurrences_dans_groupes, 100);
  assert.throws(() => preparerMessagesOllama(tous, 100), /insuffisant/u);
});

const demandeAudit: MessageAssistant = {
  role: "assistant", content: "", tool_calls: [{ function: { name: audit, arguments: {} } }],
};
const fin: MessageAssistant = { role: "assistant", content: "Réponse simulée." };

test("SQLite garde les originaux et la reprise reprojette chaque appel Ollama", async (t) => {
  const depot = new DepotConversationsSQLite(":memory:");
  t.after(() => depot.fermer());
  const conversation = depot.creerConversation();
  const ancien = messageOutil(audit, auditFictif(22));
  const autres = ["heure_actuelle", "heure_dans", "etat_systeme", "etat_gpu", "etat_ollama",
    "etat_home_assistant", "etat_proxmox", "inventaire_os_proxmox", "rechercher_cve"]
    .map((nom) => messageOutil(nom, { statut: "partielle", preuve: "origine" }));
  depot.ajouterMessage(conversation.id, demandeAudit);
  depot.ajouterMessage(conversation.id, ancien);
  for (const autre of autres) {
    depot.ajouterMessage(conversation.id, autre);
  }

  const pont = new PontPython();
  const nouveau = auditFictif(100);
  t.mock.method(pont, "executer", async () => ({ success: true, result: nouveau }));
  const requetes: Message[][] = [];
  const ollama = { async chat(messages: Message[]) {
    requetes.push(messages);
    return requetes.length === 1 ? demandeAudit : fin;
  } };
  const service = new ServiceConversations(depot, new Orchestrateur(pont, ollama));
  service.reprendreConversation(conversation.id);
  assert.deepEqual(await service.envoyerMessage(conversation.id, "Reprendre l’audit."), fin);
  assert.equal(requetes.length, 2);
  assert.deepEqual(requetes.map((m) => reseau(m).length), [1, 2]);
  for (const messages of requetes) {
    assert.ok(volume(messages) <= 2048);
    assert.ok(reseau(messages).every((m) => JSON.parse(m.content).projection === "reduite"));
    for (const autre of autres) {
      assert.ok(messages.some((m) => m.role === "tool" && m.tool_name === autre.tool_name &&
        m.content === autre.content));
    }
  }
  const relus = depot.obtenirMessages(conversation.id);
  assert.deepEqual(relus.slice(0, 2 + autres.length), [demandeAudit, ancien, ...autres]);
  assert.deepEqual(reseau(relus), [ancien, messageOutil(audit, nouveau)]);
});

test("un budget minimal insuffisant bloque Ollama et sauvegarde l’original", async (t) => {
  const depot = new DepotConversationsSQLite(":memory:");
  t.after(() => depot.fermer());
  const pont = new PontPython();
  const resultat = auditFictif(22);
  t.mock.method(pont, "executer", async () => ({ success: true, result: resultat }));
  let appels = 0;
  const ollama = { async chat() { appels++; return demandeAudit; } };
  const service = new ServiceConversations(depot, new Orchestrateur(pont, ollama, 10, 100));
  const conversation = service.creerConversation();
  await assert.rejects(service.envoyerMessage(conversation.id, "Lancer l’audit."), /insuffisant/u);
  assert.equal(appels, 1);
  assert.deepEqual(reseau(depot.obtenirMessages(conversation.id)), [messageOutil(audit, resultat)]);
  await assert.rejects(service.envoyerMessage(conversation.id, "Reprendre."), /insuffisant/u);
  assert.equal(appels, 1);
});

test("l’audit incohérent reçoit le marqueur même quand le contenu tient", () => {
  const anomalies = [
    (r: ReturnType<typeof auditFictif>) => { r.couverture.recenses++; },
    (r: ReturnType<typeof auditFictif>) => { r.couverture.recenses = null; },
    (r: ReturnType<typeof auditFictif>) => { r.statut = "partielle"; },
    (r: ReturnType<typeof auditFictif>) => { r.groupes[0].membres.length = 1; },
    (r: ReturnType<typeof auditFictif>) => { r.groupes[0].nombre_paires++; },
    (r: ReturnType<typeof auditFictif>) => { r.nombre_paires++; },
    (r: ReturnType<typeof auditFictif>) => {
      r.groupes[0].evaluations.push({ ...r.groupes[0].evaluations[0], paire: [20, 21] });
    },
    (r: ReturnType<typeof auditFictif>) => { r.groupes[0].evaluations[0].paire = [0, 22]; },
    (r: ReturnType<typeof auditFictif>) => { r.groupes[0].evaluations[1].paire = [0, 1]; },
    (r: ReturnType<typeof auditFictif>) => { r.groupes[0].membres[1] = r.groupes[0].membres[0]; },
    (r: ReturnType<typeof auditFictif>) => { r.groupes[0].constat = "indice_a_confirmer"; },
    (r: ReturnType<typeof auditFictif>) => { r.groupes[0].evaluations[0].constat = "indice_a_confirmer"; },
    (r: ReturnType<typeof auditFictif>) => { r.constat = "aucun_doublon_detecte"; },
    (r: ReturnType<typeof auditFictif>) => { r.evaluations_tronquees = false; },
    (r: ReturnType<typeof auditFictif>) => { r.groupes[0].evaluations_tronquees = false; },
  ];
  for (const modifier of anomalies) {
    const resultat = auditFictif();
    modifier(resultat);
    const original = messageOutil(audit, resultat);
    const contenu = contenuUnique(preparerMessagesOllama([original], 100_000));
    assert.equal(JSON.parse(contenu).projection, "non_reconnue", modifier.toString());
  }
});

test("l’audit accepte une collecte incomplète sans doublon et une couverture complète avec incident", () => {
  for (const resultat of [fixtures.partiel_sans, fixtures.complet_incident, fixtures.indisponible]) {
    const original = messageOutil(audit, resultat);
    assert.equal(preparerMessagesOllama([original], octets(original.content))[0], original);
  }
  assert.equal(fixtures.partiel_sans.constat, "aucun_doublon_detecte");
  assert.equal(fixtures.complet_incident.statut, "complete");
  assert.deepEqual(fixtures.complet_incident.diagnostics, [{ source: "audit", code: "collecte_interrompue" }]);
  assert.equal(fixtures.indisponible.couverture.recenses, null);
  const grand = auditFictif(1000);
  assert.equal(grand.couverture.completes, 500);
  assert.equal(new Set(grand.groupes[0].membres.map((m: { vmid: number }) => m.vmid)).size, 500);
});

test("les identifiants, états et provenances d’inventaire incompatibles restent non reconnus", () => {
  for (const modifier of [
    (r: typeof fixtures.observe) => { delete r.sections.configuration.lignes[0].cle; },
    (r: typeof fixtures.observe) => { r.sections.observation.source = "ip_link"; },
    (r: typeof fixtures.observe) => { r.sections.observation.nature = "declaree"; },
    (r: typeof fixtures.observe) => { r.sections.observation.lignes[0].mac.etat = "invalide"; },
    (r: typeof fixtures.observe) => { r.sections.observation.lignes[0].mac.valeur = null; },
    (r: typeof fixtures.observe) => { r.sections.observation.etat = "indisponible"; },
    (r: typeof fixtures.observe) => { r.correspondances.lignes[0].interfaces_observees = ["introuvable"]; },
    (r: typeof fixtures.observe) => { r.statut = "partielle"; },
  ]) {
    const resultat = structuredClone(fixtures.observe);
    modifier(resultat);
    const contenu = contenuUnique(preparerMessagesOllama([messageOutil(invite, resultat)], 10_000));
    assert.equal(JSON.parse(contenu).projection, "non_reconnue", modifier.toString());
  }
  const valide = messageOutil(invite, fixtures.observe);
  assert.equal(preparerMessagesOllama([valide], 10_000)[0], valide);
});

test("les détails réduits sélectionnent les champs métier et les enveloppes mixtes sont refusées", () => {
  const resultat = structuredClone(fixtures.invite);
  resultat.sections.configuration.lignes[0].champ_historique = "marqueur-fictif-non-projete";
  resultat.sections.configuration.lignes[0].mac.extras = "marqueur-fictif-non-projete";
  const original = messageOutil(invite, resultat);
  const contenu = contenuUnique(preparerMessagesOllama([original], 1600));
  const vue = JSON.parse(contenu);
  assert.equal(vue.projection, "reduite");
  assert.equal(vue.details[0].ligne.cle, "net0");
  assert.ok(!contenu.includes("marqueur-fictif-non-projete"));
  assert.ok(original.content.includes("marqueur-fictif-non-projete"));

  const mixte = { ...original, content: JSON.stringify({
    success: true, result: resultat, error: { type: "RuntimeError", message: "Fictif." },
  }) };
  assert.equal(JSON.parse(contenuUnique(preparerMessagesOllama([mixte], 100_000))).projection, "non_reconnue");
});
