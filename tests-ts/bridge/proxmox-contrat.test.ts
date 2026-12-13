import { fileURLToPath } from "node:url";
import assert from "node:assert/strict";
import processusEnfants from "node:child_process";
import { syncBuiltinESMExports } from "node:module";
import { devNull } from "node:os";
import test from "node:test";
import { PontPython } from "../../src/bridge/pont-python.js";
import type { Message, MessageAssistant } from "../../src/commun/types.js";

const jetonFictif = "jeton-fictif-contrat-proxmox";
const motifFictif = "motif-sensible-fictif-proxmox";
const corpsFictif = "corps-sensible-fictif-proxmox";

const demarragePython = `
import json
import ssl
import sys
from email.message import Message
from io import BytesIO
from urllib.error import HTTPError
from urllib.request import AbstractHTTPHandler
from urllib.response import addinfourl
from unittest.mock import patch

from labpilot.bridge.bridge import main

jeton, motif, corps = sys.argv[1:]
base = "https://proxmox.example:8006"
ressources = "/api2/json/cluster/resources"
appels = iter([
    (ressources, 401, None),
    (ressources, 403, None),
    (ressources, 200, [
        {"type": "qemu", "node": "pve", "vmid": 101, "status": "running"},
        {"type": "qemu", "node": "pve", "vmid": 102, "status": "running"},
    ]),
    ("/api2/json/nodes/pve/qemu/101/agent/get-osinfo", 403, None),
    ("/api2/json/nodes/pve/qemu/102/agent/get-osinfo", 200, {
        "result": {"pretty-name": "Debian"},
    }),
])

def repondre(gestionnaire, connexion, requete, **options):
    chemin, statut, donnees = next(appels)
    assert requete.full_url == base + chemin
    assert requete.get_method() == "GET"
    assert requete.get_header("Authorization") == f"PVEAPIToken=test@pve!readonly={jeton}"
    if statut != 200:
        raise HTTPError(requete.full_url, statut, motif, Message(), BytesIO(corps.encode()))
    reponse = addinfourl(
        BytesIO(json.dumps({"data": donnees}).encode()), Message(), requete.full_url, statut
    )
    reponse.msg = "OK"
    return reponse

with (
    patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
    patch("labpilot.proxmox.proxmox_http.ssl.create_default_context",
          return_value=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)),
    patch.object(AbstractHTTPHandler, "do_open", autospec=True, side_effect=repondre) as transport,
):
    main()
    assert transport.call_count == 5
`;

test("le pont transmet les refus Proxmox et continue les collectes dans le même processus", {
  timeout: 15_000,
}, async (contexte) => {
  const cheminDotenv = process.env.DOTENV_CONFIG_PATH;
  process.env.DOTENV_CONFIG_PATH = devNull;
  const { Orchestrateur } = await import("../../src/agent/orchestrateur.js").finally(() => {
    if (cheminDotenv === undefined) {
      delete process.env.DOTENV_CONFIG_PATH;
    } else {
      process.env.DOTENV_CONFIG_PATH = cheminDotenv;
    }
  });

  const spawn = processusEnfants.spawn;
  let fermeture: Promise<{ code: number | null; signal: NodeJS.Signals | null }> | undefined;
  const lancement = contexte.mock.method(
    processusEnfants,
    "spawn",
    (commande: string, argumentsPython: string[], options: { cwd: string }) => {
      const racine = fileURLToPath(new URL("../../..", import.meta.url)).replace(/\/$/, "");
      assert.equal(commande, fileURLToPath(new URL("../../../.venv/bin/python", import.meta.url)));
      assert.equal(options.cwd, racine);
      assert.deepEqual(argumentsPython, ["-m", "labpilot.bridge"]);
      assert.equal(fermeture, undefined, "Un seul processus Python doit être lancé.");
      const processus = spawn(
        commande,
        ["-c", demarragePython, jetonFictif, motifFictif, corpsFictif],
        {
          cwd: options.cwd,
          env: {
            PYTHON_DOTENV_DISABLED: "1",
            PYTHONDONTWRITEBYTECODE: "1",
            PROXMOX_URL: "https://proxmox.example:8006",
            PROXMOX_TOKEN_ID: "test@pve!readonly",
            PROXMOX_TOKEN_SECRET: jetonFictif,
          },
          timeout: 10_000,
          killSignal: "SIGKILL",
        },
      );
      fermeture = new Promise((resoudre) => {
        processus.once("close", (code, signal) => resoudre({ code, signal }));
      });
      return processus;
    },
  );
  syncBuiltinESMExports();

  const pont = new PontPython();
  const reponseFinale = "L’inventaire Proxmox est partiel. L’heure a été obtenue.";
  let appelsOllama = 0;
  const ollama = {
    async chat(messages: Message[]): Promise<MessageAssistant> {
      appelsOllama += 1;
      if (appelsOllama === 1) {
        return {
          role: "assistant",
          content: "",
          tool_calls: [
            { function: { name: "etat_proxmox", arguments: {} } },
            { function: { name: "inventaire_os_proxmox", arguments: {} } },
            { function: { name: "inventaire_os_proxmox", arguments: {} } },
            { function: { name: "heure_actuelle", arguments: {} } },
          ],
        };
      }

      assert.equal(appelsOllama, 2);
      const outils = messages.filter((message) => message.role === "tool");
      assert.deepEqual(outils.map((message) => message.tool_name), [
        "etat_proxmox", "inventaire_os_proxmox", "inventaire_os_proxmox", "heure_actuelle",
      ]);

      const [authentification, permissions, inventaire, heureActuelle] = outils;
      assert.ok(authentification && permissions && inventaire && heureActuelle);
      const historique = JSON.stringify(messages);
      for (const marqueur of [jetonFictif, motifFictif, corpsFictif, "test@pve!readonly"]) {
        assert.ok(!historique.includes(marqueur));
      }
      assert.deepEqual(JSON.parse(authentification.content), {
        success: false,
        error: { type: "RuntimeError", message: "Authentification Proxmox refusée (HTTP 401)." },
      });
      assert.deepEqual(JSON.parse(permissions.content), {
        success: false,
        error: { type: "RuntimeError", message: "Permissions Proxmox insuffisantes (HTTP 403)." },
      });
      const partiel = JSON.parse(inventaire.content);
      assert.equal(partiel.success, true);
      assert.equal(partiel.result.disponible, true);
      assert.equal(partiel.result.nombre_vm_qemu_en_fonctionnement, 2);
      assert.equal(partiel.result.nombre_os_identifies, 1);
      const [vmRefusee, vmIdentifiee] = partiel.result.machines;
      assert.equal(vmRefusee.etat_collecte, "erreur_api");
      assert.deepEqual(vmRefusee.diagnostic_collecte, {
        code: "permissions",
        message: "Permissions Proxmox insuffisantes (HTTP 403).",
      });
      assert.equal(vmIdentifiee.etat_collecte, "collecte_ok");
      assert.equal(vmIdentifiee.nom_os, "Debian");

      const heure = JSON.parse(heureActuelle.content);
      assert.equal(heure.success, true);
      assert.equal(typeof heure.result, "string");
      assert.match(heure.result, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}/);
      assert.ok(Number.isFinite(Date.parse(heure.result)));

      return { role: "assistant", content: reponseFinale };
    },
  };

  try {
    pont.démarrer();
    const resultat = await new Orchestrateur(pont, ollama).traiter([
      { role: "user", content: "Vérifie Proxmox puis donne l’heure." },
    ]);

    assert.deepEqual(resultat, { role: "assistant", content: reponseFinale });
    assert.equal(appelsOllama, 2);
    assert.equal(lancement.mock.callCount(), 1);
  } finally {
    pont.arrêter();
    lancement.mock.restore();
    syncBuiltinESMExports();
    await fermeture;
  }
  assert.deepEqual(await fermeture, { code: 0, signal: null });
});
