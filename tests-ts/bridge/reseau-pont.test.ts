import { fileURLToPath } from "node:url";
import assert from "node:assert/strict";
import processusEnfants from "node:child_process";
import { syncBuiltinESMExports } from "node:module";
import { createInterface } from "node:readline";
import test from "node:test";

import { executerOutil } from "../../src/outils/outils.js";
import { PontPython } from "../../src/bridge/pont-python.js";
import type { ToolExecution, ToolResult } from "../../src/commun/types.js";

const local = "etat_reseau_local";
const noeud = "inventaire_reseau_noeud_proxmox";
const invite = "inventaire_reseau_invite_proxmox";
const audit = "audit_mac_proxmox";
const marqueur = "configuration-privee-fictive-exclue";

function succes(reponse: ToolResult): unknown {
  assert.equal(reponse.success, true, JSON.stringify(reponse.error));
  return reponse.result;
}

interface AuditTeste {
  statut: string;
  couverture: Record<string, number | null>;
  diagnostics: { source: string; code: string }[];
  nombre_paires: number;
  evaluations_tronquees: boolean;
  groupes: {
    constat: string;
    membres: { vmid: number; link_down: { etat: string; valeur: boolean | null } }[];
    evaluations: { paire: number[]; preuves: string[]; risque: string }[];
    nombre_paires: number;
  }[];
}

test("les quatre outils réseau traversent le même pont Python avec des sources fictives", {
  timeout: 15_000,
}, async (contexte) => {
  const spawn = processusEnfants.spawn;
  const lignes: string[] = [];
  const reponses: ToolResult[] = [];
  let fermeture: Promise<{ code: number | null; signal: NodeJS.Signals | null }> | undefined;
  const lancement = contexte.mock.method(
    processusEnfants,
    "spawn",
    (commande: string, argumentsPython: string[], options: { cwd: string }) => {
      const racine = fileURLToPath(new URL("../../..", import.meta.url)).replace(/\/$/, "");
      assert.equal(commande, fileURLToPath(new URL("../../../.venv/bin/python", import.meta.url)));
      assert.equal(options.cwd, racine);
      assert.deepEqual(argumentsPython, ["-m", "labpilot.bridge"]);
      assert.equal(fermeture, undefined);
      const processus = spawn(commande, ["tests-ts/fixtures/pont_reseau.py"], {
        cwd: options.cwd,
        env: { PYTHON_DOTENV_DISABLED: "1", PYTHONDONTWRITEBYTECODE: "1" },
        timeout: 12_000,
        killSignal: "SIGKILL",
      });
      const lecture = createInterface({ input: processus.stdout });
      lecture.on("line", (ligne) => lignes.push(ligne));
      fermeture = new Promise((resoudre) => {
        processus.once("close", (code, signal) => resoudre({ code, signal }));
      });
      return processus;
    },
  );
  syncBuiltinESMExports();
  const pont = new PontPython();

  async function appeler(
    name: string, argumentsOutil: ToolExecution["arguments"] = {}, direct = false,
  ): Promise<ToolResult> {
    const execution = { name, arguments: argumentsOutil };
    const resultat = await (direct ? pont.executer(execution) : executerOutil(pont, execution));
    reponses.push(resultat);
    return resultat;
  }

  try {
    pont.démarrer();

    const invalides: ToolExecution[] = [
      { name: local, arguments: { observer: true } },
      { name: noeud, arguments: { noeud: "../invalide" } },
      { name: invite, arguments: { vmid: true } },
      { name: invite, arguments: { vmid: 101, observer: "true" } },
      { name: audit, arguments: { delai: 1 } },
    ];
    for (const execution of invalides) {
      const invalide = await executerOutil(pont, execution);
      assert.equal(invalide.success, false);
      assert.equal(invalide.error?.type, "ParametresInvalides");
      const invalidePython = await appeler(execution.name, execution.arguments, true);
      assert.equal(invalidePython.success, false);
      assert.match(invalidePython.error?.type ?? "", /^(TypeError|ValueError)$/);
    }

    assert.partialDeepStrictEqual(succes(await appeler(local)), {
      statut: "complete", sections: { interfaces: { lignes: [{
        nom: "eth0", actif_administratif: { etat: "connu", valeur: true },
        mac: { etat: "inconnu", valeur: null },
      }] } },
    });
    assert.partialDeepStrictEqual(succes(await appeler(local)), {
      statut: "partielle",
      diagnostics: [{ section: "routes_ipv6", code: "delai_depasse" }],
      sections: { routes_ipv6: { etat: "indisponible", lignes: null } },
    });
    assert.partialDeepStrictEqual(succes(await appeler(local)), { statut: "indisponible" });

    const nomNoeud = { noeud: "pve-exemple" };
    assert.partialDeepStrictEqual(succes(await appeler(noeud, nomNoeud)), {
      statut: "complete",
      sections: { activite: { lignes: [{ nom: "eno1", actif: { etat: "connu", valeur: true } }] } },
    });
    assert.partialDeepStrictEqual(succes(await appeler(noeud, nomNoeud)), { statut: "partielle" });
    assert.partialDeepStrictEqual(succes(await appeler(noeud, nomNoeud)), {
      statut: "indisponible", diagnostics: [{ code: "permissions" }],
    });

    assert.partialDeepStrictEqual(succes(await appeler(invite, { vmid: 101 })), {
      statut: "complete", sections: { observation: { etat: "non_demande", lignes: null } },
    });
    assert.partialDeepStrictEqual(succes(await appeler(invite, { vmid: 101, observer: true })), {
      statut: "complete",
      sections: {
        observation: { lignes: [{ nom: "ens3", adresses: { etat: "inconnu", valeur: null } }] },
      },
      correspondances: { lignes: [{ cle: "net0", etat: "etablie", interfaces_observees: ["ens3"] }] },
    });
    assert.partialDeepStrictEqual(succes(await appeler(invite, { vmid: 101, observer: true })), {
      statut: "partielle", diagnostics: [{ section: "observation", code: "http" }],
    });
    assert.partialDeepStrictEqual(succes(await appeler(invite, { vmid: 101 })), {
      statut: "indisponible", sections: { configuration: { lignes: null } },
    });
    const erreurInvite = await appeler(invite, { vmid: 101 });
    assert.deepEqual(erreurInvite, {
      success: false,
      error: { type: "RuntimeError", message: "Connexion à Proxmox impossible." },
    });

    const premierAudit = appeler(audit);
    await assert.rejects(executerOutil(pont, { name: "heure_actuelle", arguments: {} }), {
      message: "Une exécution Python est déjà en attente.",
    });
    const complet = succes(await premierAudit) as AuditTeste;
    assert.equal(complet.statut, "complete");
    assert.equal(complet.couverture.completes, 22);
    assert.equal(complet.nombre_paires, 231);
    assert.equal(complet.evaluations_tronquees, true);
    assert.equal(complet.groupes.length, 1);
    const groupe = complet.groupes[0];
    assert.ok(groupe);
    assert.equal(groupe.constat, "doublon_declare");
    assert.equal(groupe.membres.length, 22);
    assert.equal(groupe.evaluations.length, 200);
    assert.equal(groupe.nombre_paires, 231);
    assert.deepEqual(groupe.membres[0]?.link_down, { etat: "inconnu", valeur: null });
    assert.partialDeepStrictEqual(groupe.evaluations[0], {
      paire: [0, 1], preuves: ["mac_declaree_identique"], risque: "indetermine",
    });
    assert.equal(typeof succes(await appeler("heure_actuelle")), "string");

    const interrompu = succes(await appeler(audit)) as AuditTeste;
    assert.equal(interrompu.statut, "partielle");
    assert.partialDeepStrictEqual(interrompu.couverture, {
      recenses: 6, completes: 2, interrompues: 2, non_tentees: 2,
    });
    assert.deepEqual(interrompu.diagnostics, [{ source: "audit", code: "budget_temps_atteint" }]);
    assert.deepEqual(interrompu.groupes[0]?.membres.map((membre) => membre.vmid), [101, 102]);
    assert.equal(interrompu.nombre_paires, 1);
    assert.equal(typeof succes(await appeler("heure_dans", { minutes: 1 })), "string");

    const erreurFinale = succes(await appeler(audit)) as AuditTeste;
    assert.equal(erreurFinale.statut, "complete");
    assert.equal(erreurFinale.couverture.completes, 2);
    assert.equal(erreurFinale.nombre_paires, 1);
    assert.deepEqual(erreurFinale.diagnostics, [{ source: "audit", code: "collecte_interrompue" }]);

    const indisponible = succes(await appeler(audit)) as AuditTeste;
    assert.equal(indisponible.statut, "indisponible");
    assert.equal(indisponible.couverture.recenses, null);
    assert.deepEqual(indisponible.diagnostics, [{ source: "inventaire", code: "tls" }]);
    assert.equal(typeof succes(await appeler("heure_actuelle")), "string");
    assert.equal(lancement.mock.callCount(), 1);
  } finally {
    pont.arrêter();
    lancement.mock.restore();
    syncBuiltinESMExports();
    await fermeture;
  }

  assert.deepEqual(await fermeture, { code: 0, signal: null });
  assert.equal(lignes.length, reponses.length);
  for (const [index, ligne] of lignes.entries()) {
    assert.ok(!ligne.includes(marqueur));
    assert.deepEqual(JSON.parse(ligne), reponses[index]);
  }
});
