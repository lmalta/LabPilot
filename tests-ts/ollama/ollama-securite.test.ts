import assert from "node:assert/strict";
import processus from "node:child_process";
import { EventEmitter } from "node:events";
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import http from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { performance } from "node:perf_hooks";
import { pathToFileURL } from "node:url";
import net from "node:net";
import { Duplex, PassThrough } from "node:stream";
import test, { type TestContext } from "node:test";
import tls from "node:tls";
import { localiserEnvironnementPython } from "../../src/bridge/environnement-python.js";
import { autoriserOrigine, echangerChat, preparerConnexion } from "../../src/ollama/ollama-securite.js";

const DNS = "https://ollama.example.test:443";
const IP = "http://[::1]:11434";
const FICTIF = "confidentiel-fictif";
const corpus = JSON.parse(readFileSync("tests/fixtures/ollama_destinations.json", "utf8")) as {
  configuration: { id: string; ollama_url: string | null; ollama_allowed_endpoints: string | null;
    decision: string; origine_canonique?: string; code?: string }[];
  resolution: { id: string; origine: string; adresses?: unknown; erreur_simulee?: string;
    decision: string; adresse_selectionnee?: string; code?: string }[];
};

function verifierErreur(code: string | undefined) {
  return (erreur: unknown) => {
    assert.ok(erreur instanceof Error);
    assert.equal(erreur.name, "ErreurOllama");
    assert.equal((erreur as Error & { code?: string }).code, code);
    assert.equal(erreur.cause, undefined);
    assert.doesNotMatch(erreur.stack ?? "", /confidentiel-fictif/);
    return true;
  };
}

for (const cas of corpus.configuration) {
  test(`politique commune · ${cas.id}`, () => {
    const autoriser = () => autoriserOrigine(cas.ollama_url, cas.ollama_allowed_endpoints);
    if (cas.decision === "acceptee") assert.equal(autoriser().canonique, cas.origine_canonique);
    else assert.throws(autoriser, verifierErreur(cas.code));
  });
}

function simulerEnfant(t: TestContext, repondre: (enfant: EnfantSimule) => void) {
  const appels: string[] = [];
  class FauxEnfant extends EventEmitter implements EnfantSimule {
    stdout = new PassThrough();
    signaux: string[] = [];
    kill(signal: string) {
      this.signaux.push(signal);
      return true;
    }
  }
  t.mock.method(processus, "spawn", (commande: string, args: string[], options: object) => {
    assert.match(commande, /\/\.venv\/bin\/python$/);
    assert.deepEqual(args.slice(0, 4), ["-I", "-B", "-S", "-c"]);
    assert.equal(args[6], "64");
    assert.deepEqual(options, { env: {}, shell: false, stdio: ["ignore", "pipe", "ignore"] });
    appels.push(args[5]!);
    const enfant = new FauxEnfant();
    queueMicrotask(() => repondre(enfant));
    return enfant;
  });
  return appels;
}

interface EnfantSimule extends EventEmitter {
  stdout: PassThrough;
  signaux: string[];
  kill(signal: string): boolean;
}

function terminer(enfant: EnfantSimule, sortie: string, code = 0) {
  if (sortie) enfant.stdout.write(sortie);
  enfant.stdout.end();
  enfant.emit("close", code);
}

for (const cas of corpus.resolution) {
  test(`résolution commune · ${cas.id}`, async (t) => {
    const appels = simulerEnfant(t, (enfant) => {
      if (cas.erreur_simulee === "ollama_resolution_delai_depasse") {
        t.mock.timers.tick(3000);
        assert.deepEqual(enfant.signaux, ["SIGKILL"]);
        terminer(enfant, "");
        return;
      }
      if (cas.erreur_simulee) terminer(enfant, "", 2);
      else terminer(enfant, JSON.stringify(cas.adresses) + "\n");
    });
    if (cas.erreur_simulee === "ollama_resolution_delai_depasse") {
      t.mock.timers.enable({ apis: ["setTimeout"] });
    }
    const origine = autoriserOrigine(cas.origine, cas.origine);
    const plan = preparerConnexion(origine);
    if (cas.decision === "acceptee") assert.equal((await plan).adresse, cas.adresse_selectionnee);
    else await assert.rejects(plan, verifierErreur(cas.code));
    assert.deepEqual(appels, ["ollama.example.test."]);
  });
}

test("un enfant en cours ou en terminaison bloque les résolutions jusqu’à sa fermeture", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let courant: EnfantSimule | undefined;
  const appels = simulerEnfant(t, (enfant) => { courant = enfant; });
  const origine = autoriserOrigine(DNS, DNS);
  const premier = preparerConnexion(origine);
  const diagnostic = assert.rejects(premier, verifierErreur("ollama_resolution_delai_depasse"));
  await assert.rejects(preparerConnexion(origine), verifierErreur("ollama_resolution_echouee"));
  t.mock.timers.tick(3000);
  await diagnostic;
  assert.ok(courant);
  assert.deepEqual(courant.signaux, ["SIGKILL"]);
  assert.ok(courant.stdout.destroyed);
  await assert.rejects(preparerConnexion(origine), verifierErreur("ollama_resolution_echouee"));
  assert.equal(appels.length, 1);
  terminer(courant, "");
  const prochain = preparerConnexion(origine);
  await Promise.resolve();
  terminer(courant, '[[4,"10.0.0.5",0]]\n');
  assert.equal((await prochain).adresse, "10.0.0.5");
  assert.equal(appels.length, 2);
});

for (const sortie of ["", "[]", "[]\n[]\n", "x".repeat(8193)]) {
  test(`protocole résolveur invalide · ${sortie.length} octets`, async (t) => {
    simulerEnfant(t, (enfant) => terminer(enfant, sortie));
    await assert.rejects(
      preparerConnexion(autoriserOrigine(DNS, DNS)),
      verifierErreur("ollama_resolution_invalide"),
    );
  });
}

test("zéro résolution pour une IP et refus des plans reconstitués ou interchangés", async (t) => {
  const spawn = t.mock.method(processus, "spawn", () => assert.fail("Résolution inattendue"));
  const connecter = t.mock.method(net, "createConnection", () => assert.fail("Socket inattendue"));
  const origine = autoriserOrigine(IP, IP);
  const plan = await preparerConnexion(origine);
  assert.ok(Object.isFrozen(origine));
  assert.ok(Object.isFrozen(plan));
  for (const appel of [
    () => preparerConnexion({ ...origine }),
    () => echangerChat(origine, { ...plan }, {}),
    () => echangerChat(autoriserOrigine(IP, IP), plan, {}),
  ]) {
    await assert.rejects(appel, verifierErreur("ollama_destination_non_approuvee"));
  }
  assert.equal(spawn.mock.callCount(), 0);
  assert.equal(connecter.mock.callCount(), 0);
});

function transportSimule(t: TestContext, options: {
  statut?: number; corps?: string; reponseBrute?: string; pair?: string; portPair?: number;
  tlsRefuse?: boolean; erreurTcp?: boolean; delaiTcp?: boolean;
} = {}) {
  const ordre: string[] = [];
  let requete = "";
  let envoyee = false;
  const socket = Object.assign(new Duplex({
    read() {},
    write(bloc: Buffer, _encodage, rappel) {
      ordre.push("http");
      requete += bloc.toString();
      rappel();
      if (envoyee || !requete.includes("\r\n\r\n")) return;
      envoyee = true;
      const corps = options.corps ?? '{"message":{"role":"assistant","content":"exemple"}}';
      queueMicrotask(() => {
        socket.push(options.reponseBrute ?? (`HTTP/1.1 ${options.statut ?? 200} Fictif\r\nContent-Length: ${Buffer.byteLength(corps)}\r\n` +
          `Location: http://${FICTIF}.example.test:80\r\nConnection: close\r\n\r\n${corps}`));
        socket.push(null);
      });
    },
  }), {
    remotePort: 0,
    authorized: !options.tlsRefuse,
    setTimeout() { return this; },
  });
  let adresse: string | undefined;
  Object.defineProperty(socket, "remoteAddress", { get() {
    ordre.push("pair");
    return options.pair ?? adresse;
  } });
  const connecter = t.mock.method(net, "createConnection", (parametres: net.TcpNetConnectOpts) => {
    ordre.push("tcp");
    adresse = parametres.host;
    socket.remotePort = options.portPair ?? parametres.port;
    assert.equal(parametres.autoSelectFamily, false);
    assert.equal(net.isIP(adresse ?? ""), parametres.family);
    queueMicrotask(() => {
      if (options.delaiTcp) socket.emit("error", Object.assign(new Error(FICTIF), { code: "ETIMEDOUT" }));
      else if (options.erreurTcp) socket.emit("error", new Error(FICTIF));
      else socket.emit("connect");
    });
    return socket;
  });
  const chiffrer = t.mock.method(tls, "connect", (parametres: tls.ConnectionOptions) => {
    ordre.push("tls");
    assert.equal(parametres.rejectUnauthorized, true);
    assert.equal(parametres.socket, socket);
    assert.equal(typeof parametres.checkServerIdentity, "function");
    queueMicrotask(() => socket.emit("secureConnect"));
    return socket;
  });
  return { ordre, connecter, chiffrer, socket, requete: () => requete };
}

test("HTTP direct sur IPv6 · route fixe, Host avec port, fermeture", async (t) => {
  const transport = transportSimule(t);
  const origine = autoriserOrigine(IP, IP);
  assert.deepEqual(await echangerChat(origine, await preparerConnexion(origine), { stream: false }),
    { message: { role: "assistant", content: "exemple" } });
  assert.match(transport.requete(), /^POST \/api\/chat HTTP\/1\.1\r\nHost: \[::1\]:11434\r\n/i);
  assert.match(transport.requete(), /\{"stream":false\}$/);
  assert.deepEqual(transport.ordre.slice(0, 3), ["tcp", "pair", "http"]);
  assert.ok(transport.socket.destroyed);
});

test("HTTPS DNS · sélection numérique, pair, TLS puis HTTP", async (t) => {
  const appels = simulerEnfant(t, (enfant) => terminer(enfant, '[[6,"fc00::1",0],[4,"10.0.0.2",0]]\n'));
  const transport = transportSimule(t);
  const origine = autoriserOrigine(DNS, DNS);
  await echangerChat(origine, await preparerConnexion(origine), {});
  assert.deepEqual(appels, ["ollama.example.test."]);
  assert.equal((transport.connecter.mock.calls[0]?.arguments[0] as net.TcpNetConnectOpts).host, "10.0.0.2");
  assert.equal((transport.chiffrer.mock.calls[0]?.arguments[0] as tls.ConnectionOptions).servername, "ollama.example.test");
  assert.deepEqual(transport.ordre.slice(0, 4), ["tcp", "pair", "tls", "http"]);
  assert.match(transport.requete(), /\r\nHost: ollama.example.test:443\r\n/i);
});

for (const [options, code, ordre] of [
  [{ pair: "::2" }, "ollama_pair_inattendu", ["tcp", "pair"]],
  [{ portPair: 444 }, "ollama_pair_inattendu", ["tcp"]],
  [{ tlsRefuse: true }, "ollama_tls", ["tcp", "pair", "tls"]],
  [{ erreurTcp: true }, "ollama_connexion", ["tcp"]],
  [{ delaiTcp: true }, "ollama_delai_depasse", ["tcp"]],
] as const) {
  test(`aucune émission HTTP · ${code}`, async (t) => {
    const transport = transportSimule(t, options);
    const url = "https://[::1]:443";
    const origine = autoriserOrigine(url, url);
    await assert.rejects(echangerChat(origine, await preparerConnexion(origine), {}), verifierErreur(code));
    assert.deepEqual(transport.ordre, ordre);
    assert.equal(transport.connecter.mock.callCount(), 1);
    assert.equal(transport.requete(), "");
    assert.ok(transport.socket.destroyed);
    if (code === "ollama_tls") {
      assert.equal((transport.chiffrer.mock.calls[0]?.arguments[0] as tls.ConnectionOptions).servername, undefined);
    }
  });
}

for (const [statut, corps, code] of [
  [300, FICTIF, "ollama_redirection_refusee"],
  [304, FICTIF, "ollama_redirection_refusee"],
  [307, FICTIF, "ollama_redirection_refusee"],
  [399, FICTIF, "ollama_redirection_refusee"],
  [403, FICTIF, "ollama_http"],
  [200, FICTIF, "ollama_reponse_invalide"],
  [200, '{"message":{"nombre":1e999}}', "ollama_reponse_invalide"],
] as const) {
  test(`réponse assainie · ${statut} ${code}`, async (t) => {
    const transport = transportSimule(t, { statut, corps });
    const origine = autoriserOrigine(IP, IP);
    await assert.rejects(echangerChat(origine, await preparerConnexion(origine), {}), verifierErreur(code));
    assert.equal(transport.connecter.mock.callCount(), 1);
    assert.ok(transport.socket.destroyed);
  });
}

for (const [scenario, reponseBrute, code] of [
  ["ligne de statut malformée", `BROKEN ${FICTIF}\r\n\r\n`, "ollama_reponse_invalide"],
  ["fermeture avant réponse", "", "ollama_connexion"],
  ["corps tronqué après les en-têtes", `HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n${FICTIF}`,
    "ollama_reponse_invalide"],
] as const) {
  test(`parseur HTTP réel · ${scenario}`, async (t) => {
    const transport = transportSimule(t, { reponseBrute });
    const origine = autoriserOrigine(IP, IP);
    await assert.rejects(echangerChat(origine, await preparerConnexion(origine), {}), verifierErreur(code));
    assert.equal(transport.connecter.mock.callCount(), 1);
    assert.deepEqual(transport.ordre.slice(0, 3), ["tcp", "pair", "http"]);
    assert.ok(transport.socket.destroyed);
  });
}

test("résolveur réel avec getaddrinfo simulé dans l’enfant isolé", async (t) => {
  const lancer = processus.spawn;
  const substitut = `
import socket
import sys
def resoudre(nom, port, famille, type_socket, protocole):
    assert nom == "ollama.example.test."
    assert port is None and famille == socket.AF_UNSPEC
    assert type_socket == socket.SOCK_STREAM and protocole == socket.IPPROTO_TCP
    return [
        (socket.AF_INET6, type_socket, protocole, "", ("fc00::1", 0, 0, 2)),
        (socket.AF_INET, type_socket, protocole, "", ("10.0.0.1", 0)),
    ]
socket.getaddrinfo = resoudre
`;
  t.mock.method(processus, "spawn", (commande: string, args: string[], options: object) =>
    lancer(commande, [...args.slice(0, 4), substitut + args[4], ...args.slice(5)], options));
  const origine = autoriserOrigine(DNS, DNS);
  await assert.rejects(preparerConnexion(origine), verifierErreur("ollama_resolution_invalide"));
});

// Certificat public de test autosigné. Seuls ses SAN sont évalués ici.
const CERTIFICAT_FICTIF = `-----BEGIN CERTIFICATE-----
MIIB2jCCAYCgAwIBAgIUIyjA5xv77A0SVTgGClQF3VqKpqwwCgYIKoZIzj0EAwIw
GjEYMBYGA1UEAwwPY24uZXhhbXBsZS50ZXN0MB4XDTI2MTIwNjE4NTAxNloXDTI2
MTIwNzE4NTAxNlowGjEYMBYGA1UEAwwPY24uZXhhbXBsZS50ZXN0MFkwEwYHKoZI
zj0CAQYIKoZIzj0DAQcDQgAEZ0WZtJO0eSP1hd+dsPymlbr5J11kpRDZlAG6pPGc
lx7FfI9Iee0g5yDHAMZg1GuaNZBySr5edohUh09OumdrnqOBozCBoDAdBgNVHQ4E
FgQUWOI1AwsZ0Gme2Inn/qJxEAu/uskwHwYDVR0jBBgwFoAUWOI1AwsZ0Gme2Inn
/qJxEAu/uskwDwYDVR0TAQH/BAUwAwEB/zBNBgNVHREERjBEghNPbGxhbWEuRXhh
bXBsZS5UZXN0ghUqLmZpY3RpZi5leGFtcGxlLnRlc3SHBH8AAAGHEAAAAAAAAAAA
AAAAAAAAAAEwCgYIKoZIzj0EAwIDSAAwRQIhALilpbkAbUAfkNn6N6VvatAmzm4M
gZl2tEemblN8NKZMAiBnft5J6ZGdO/HbWe2UujOHmo0mX+n77nxQcg1zSu1jLw==
-----END CERTIFICATE-----`;

for (const [url, identiteValide] of [
  [DNS, true],
  ["https://nom.fictif.example.test:443", false],
  ["https://cn.example.test:443", false],
  ["https://127.0.0.1:443", true],
  ["https://127.0.0.2:443", false],
  ["https://[::1]:443", true],
] as const) {
  test(`identité TLS exacte · ${url}`, async (t) => {
    const { X509Certificate } = await import("node:crypto");
    const certificat = new X509Certificate(CERTIFICAT_FICTIF);
    const origine = autoriserOrigine(url, url);
    simulerEnfant(t, (enfant) => terminer(enfant, '[[4,"10.0.0.1",0]]\n'));
    const transport = transportSimule(t);
    t.mock.method(tls, "connect", (options: tls.ConnectionOptions) => {
      assert.equal(options.rejectUnauthorized, true);
      assert.ok(options.checkServerIdentity);
      assert.equal(options.servername, origine.typeHote === "dns" ? origine.hote : undefined);
      // Le nom fourni par la couche TLS ne peut remplacer l’origine approuvée.
      const erreur = options.checkServerIdentity("nom-inattendu.example.test", {
        raw: certificat.raw,
      } as tls.PeerCertificate);
      queueMicrotask(() => {
        if (erreur) transport.socket.emit("error", erreur);
        else transport.socket.emit("secureConnect");
      });
      return transport.socket;
    });
    const echange = echangerChat(origine, await preparerConnexion(origine), {});
    if (identiteValide) await echange;
    else await assert.rejects(echange, verifierErreur("ollama_tls"));
    assert.equal(transport.requete().includes("POST /api/chat"), identiteValide);
  });
}

test("client conversationnel réel · configuration, charge utile et erreur avant émission", async () => {
  const script = `
import assert from "node:assert/strict";
import net from "node:net";
import { Duplex } from "node:stream";
import { OllamaClient } from "./dist/src/ollama/ollama.js";
import { definitionsOutils } from "./dist/src/labpilot.js";
let appels = 0;
let message = "";
let repondu = false;
net.createConnection = (options) => {
  appels++;
  assert.equal(options.host, "127.0.0.1");
  const socket = Object.assign(new Duplex({
    read() {},
    write(bloc, encodage, rappel) {
      message += bloc.toString();
      rappel();
      if (repondu || !message.includes('{"model":')) return;
      repondu = true;
      const resultat = '{"message":{"role":"assistant","content":"exemple"}}';
      queueMicrotask(() => {
        socket.push("HTTP/1.1 200 OK\\r\\nContent-Length: " + Buffer.byteLength(resultat) + "\\r\\n\\r\\n" + resultat);
        socket.push(null);
      });
    },
  }), { remoteAddress: options.host, remotePort: options.port, setTimeout() { return this; } });
  queueMicrotask(() => socket.emit("connect"));
  return socket;
};
const conversation = [{ role: "user", content: "question fictive" }];
const client = new OllamaClient();
if (process.env.OLLAMA_ALLOWED_ENDPOINTS) {
  assert.deepEqual(await client.chat(conversation), { role: "assistant", content: "exemple" });
  assert.equal(appels, 1);
  assert.match(message, /^POST \\/api\\/chat HTTP\\/1\\.1/);
  assert.deepEqual(JSON.parse(message.split("\\r\\n\\r\\n")[1]), {
    model: "modele-fictif", messages: conversation, tools: definitionsOutils, stream: false, think: false,
  });
} else {
  await assert.rejects(client.chat(conversation), { code: "ollama_politique_absente" });
  assert.equal(appels, 0);
}
`;
  for (const politique of ["", "http://127.0.0.1:11434"]) {
    const enfant = processus.spawn(process.execPath, ["--input-type=module", "-e", script], {
      env: {
        DOTENV_CONFIG_PATH: "/dev/null",
        OLLAMA_URL: "http://127.0.0.1:11434",
        OLLAMA_MODEL: "modele-fictif",
        OLLAMA_ALLOWED_ENDPOINTS: politique,
      },
      stdio: ["ignore", "ignore", "pipe"],
    });
    let erreur = "";
    enfant.stderr.on("data", (bloc: Buffer) => { erreur += bloc.toString(); });
    const code = await new Promise((resoudre, rejeter) => {
      enfant.once("error", rejeter);
      enfant.once("close", resoudre);
    });
    assert.equal(code, 0, erreur);
  }
});

test("échec synchrone de spawn · diagnostic assaini et reprise", async (t) => {
  const refus = t.mock.method(processus, "spawn", () => { throw new Error(FICTIF); });
  const origine = autoriserOrigine(DNS, DNS);
  await assert.rejects(preparerConnexion(origine), verifierErreur("ollama_resolution_echouee"));
  assert.equal(refus.mock.callCount(), 1);
  refus.mock.restore();
  simulerEnfant(t, (enfant) => terminer(enfant, '[[4,"10.0.0.3",0]]\n'));
  assert.equal((await preparerConnexion(origine)).adresse, "10.0.0.3");
});

for (const source of ["enfant", "stdout", "expiration"] as const) {
  test(`course DNS · ${source}, SIGKILL en échec et fermeture tardive`, async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const enfants: EnfantSimule[] = [];
    const appels = simulerEnfant(t, (enfant) => {
      enfants.push(enfant);
      if (enfants.length === 2) {
        terminer(enfant, '[[4,"10.0.0.5",0]]\n');
        return;
      }
      t.mock.method(enfant, "kill", (signal: string) => {
        enfant.signaux.push(signal);
        throw new Error(FICTIF);
      });
      if (source === "stdout") enfant.stdout.emit("error", new Error(FICTIF));
      if (source === "enfant") enfant.emit("error", new Error(FICTIF));
    });
    const origine = autoriserOrigine(DNS, DNS);
    const resultat = preparerConnexion(origine);
    const rejet = assert.rejects(resultat, verifierErreur(source === "expiration"
      ? "ollama_resolution_delai_depasse" : "ollama_resolution_echouee"));
    await Promise.resolve();
    if (source === "expiration") t.mock.timers.tick(3000);
    await rejet;
    const ancien = enfants[0]!;
    assert.ok(ancien.stdout.destroyed);
    ancien.stdout.emit("data", Buffer.from('[[4,"10.0.0.99",0]]\n'));
    ancien.emit("error", new Error(FICTIF));
    ancien.stdout.emit("error", new Error(FICTIF));
    t.mock.timers.tick(9000);
    assert.deepEqual(ancien.signaux, ["SIGKILL"]);
    await assert.rejects(preparerConnexion(origine), verifierErreur("ollama_resolution_echouee"));
    assert.equal(appels.length, 1);
    ancien.emit("close", 0);
    assert.equal((await preparerConnexion(origine)).adresse, "10.0.0.5");
    t.mock.timers.tick(9000);
    assert.equal(appels.length, 2);
    assert.deepEqual(enfants[1]?.signaux, []);
  });
}

for (const evenement of ["data", "close"] as const) {
  test(`échéance DNS dépassée avant le callback du minuteur · ${evenement}`, async (t) => {
    let heures = 0;
    t.mock.method(performance, "now", () => heures);
    const annulerMinuteur = t.mock.method(globalThis, "clearTimeout");
    simulerEnfant(t, (enfant) => {
      if (evenement === "close") enfant.stdout.write('[[4,"10.0.0.1",0]]\n');
      heures = 3001;
      if (evenement === "data") enfant.stdout.write('[[4,"10.0.0.1",0]]\n');
      terminer(enfant, "");
      assert.deepEqual(enfant.signaux, evenement === "data" ? ["SIGKILL"] : []);
    });
    const origine = autoriserOrigine(DNS, DNS);
    await assert.rejects(preparerConnexion(origine), verifierErreur("ollama_resolution_delai_depasse"));
    assert.equal(annulerMinuteur.mock.callCount(), 1);
  });
}

test("origine non approuvée et réponse DNS interdite arrêtent la collecte avant TCP", async (t) => {
  const tcp = t.mock.method(net, "createConnection", () => assert.fail("TCP inattendu"));
  const appels = simulerEnfant(t, (enfant) => terminer(enfant, '[[4,"10.0.0.1",0],[4,"192.0.2.1",0]]\n'));
  assert.throws(() => autoriserOrigine(DNS, IP), verifierErreur("ollama_destination_non_approuvee"));
  assert.deepEqual(appels, []);
  await assert.rejects(preparerConnexion(autoriserOrigine(DNS, DNS)), verifierErreur("ollama_resolution_interdite"));
  assert.deepEqual(appels, ["ollama.example.test."]);
  assert.equal(tcp.mock.callCount(), 0);
});

for (const [options, code] of [
  [{ erreurTcp: true }, "ollama_connexion"],
  [{ tlsRefuse: true }, "ollama_tls"],
] as const) {
  test(`aucun repli vers une autre IP · ${code}`, async (t) => {
    simulerEnfant(t, (enfant) => terminer(enfant, '[[4,"10.0.0.2",0],[4,"10.0.0.1",0]]\n'));
    const transport = transportSimule(t, options);
    const origine = autoriserOrigine(DNS, DNS);
    await assert.rejects(echangerChat(origine, await preparerConnexion(origine), {}), verifierErreur(code));
    assert.deepEqual(transport.connecter.mock.calls.map((appel) =>
      (appel.arguments[0] as net.TcpNetConnectOpts).host), ["10.0.0.1"]);
    assert.equal(transport.requete(), "");
    assert.equal(transport.socket.listenerCount("connect"), 0);
    assert.equal(transport.socket.listenerCount("secureConnect"), 0);
  });
}

test("agent à usage unique et écouteurs retirés lorsque la connexion est établie", async (t) => {
  const transport = transportSimule(t);
  const demander = http.request;
  let attenteSurSocket = -1;
  let agent: http.Agent | undefined;
  t.mock.method(http, "request", (options: http.RequestOptions, rappel: (reponse: http.IncomingMessage) => void) => {
    attenteSurSocket = transport.socket.listenerCount("connect") + transport.socket.listenerCount("secureConnect");
    assert.ok(options.agent instanceof http.Agent);
    agent = options.agent;
    return demander(options, rappel);
  });
  const origine = autoriserOrigine("https://[::1]:443", "https://[::1]:443");
  await echangerChat(origine, await preparerConnexion(origine), {});
  assert.equal(attenteSurSocket, 0);
  assert.throws(() => agent!.createConnection({}, undefined), verifierErreur("ollama_connexion"));
  assert.equal(transport.connecter.mock.callCount(), 1);
  assert.ok(transport.socket.destroyed);
});

test("une erreur entre connect et la prise en charge HTTP reste gérée", async (t) => {
  const transport = transportSimule(t);
  const connecter = net.createConnection;
  t.mock.method(net, "createConnection", (options: net.TcpNetConnectOpts) => {
    const socket = connecter(options);
    socket.once("connect", () => queueMicrotask(() => {
      socket.emit("error", new Error(FICTIF));
      socket.destroy();
    }));
    return socket;
  });
  const origine = autoriserOrigine(IP, IP);
  await assert.rejects(echangerChat(origine, await preparerConnexion(origine), {}), verifierErreur("ollama_connexion"));
  assert.equal(transport.requete(), "");
});

test("NODE_TLS_REJECT_UNAUTHORIZED=0 ne change pas les options TLS du client", async (t) => {
  const precedent = process.env.NODE_TLS_REJECT_UNAUTHORIZED;
  process.env.NODE_TLS_REJECT_UNAUTHORIZED = "0";
  t.after(() => {
    if (precedent === undefined) delete process.env.NODE_TLS_REJECT_UNAUTHORIZED;
    else process.env.NODE_TLS_REJECT_UNAUTHORIZED = precedent;
  });
  const transport = transportSimule(t, { tlsRefuse: true });
  const origine = autoriserOrigine("https://[::1]:443", "https://[::1]:443");
  await assert.rejects(echangerChat(origine, await preparerConnexion(origine), {}), verifierErreur("ollama_tls"));
  const options = transport.chiffrer.mock.calls[0]?.arguments[0] as tls.ConnectionOptions;
  assert.equal(options.rejectUnauthorized, true);
  assert.equal(typeof options.checkServerIdentity, "function");
  assert.equal(transport.socket.listenerCount("keylog"), 0);
  assert.equal(transport.requete(), "");
});

function dossierTemporaire(t: TestContext): string {
  const dossier = mkdtempSync(join(tmpdir(), "labpilot-ollama-ts-"));
  t.after(() => rmSync(dossier, { recursive: true, force: true }));
  return dossier;
}

async function lancerNode(script: string, cwd: string, env: NodeJS.ProcessEnv = {}) {
  const enfant = processus.spawn(process.execPath, ["--input-type=module", "-e", script], {
    cwd,
    env: { DOTENV_CONFIG_PATH: "/dev/null", PYTHON_DOTENV_DISABLED: "1", PYTHONDONTWRITEBYTECODE: "1", ...env },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let stdout = "";
  let stderr = "";
  enfant.stdout.on("data", (bloc: Buffer) => { stdout += bloc.toString(); });
  enfant.stderr.on("data", (bloc: Buffer) => { stderr += bloc.toString(); });
  const code = await new Promise((resoudre, rejeter) => {
    enfant.once("error", rejeter);
    enfant.once("close", resoudre);
  });
  return { code, stdout, stderr };
}

function moduleCompile(nom: string, racine = localiserEnvironnementPython().racine): string {
  return JSON.stringify(pathToFileURL(join(racine, "dist", "src", `${nom}.js`)).href);
}

test("modules compilés et véritable pont depuis la racine et un autre répertoire", async (t) => {
  const { racine, interpreteur } = localiserEnvironnementPython();
  const ailleurs = dossierTemporaire(t);
  const script = `
import assert from "node:assert/strict";
import cp from "node:child_process";
import { syncBuiltinESMExports } from "node:module";
import { PassThrough } from "node:stream";
import { EventEmitter, once } from "node:events";
import { localiserEnvironnementPython } from ${moduleCompile("bridge/environnement-python")};
const attendu = ${JSON.stringify({ racine, interpreteur })};
assert.deepEqual(localiserEnvironnementPython(), attendu);
const envPython = cp.spawn(attendu.interpreteur, ["-c", "import sys; print(sys.prefix)"]);
let prefixe = "";
envPython.stdout.on("data", (bloc) => prefixe += bloc);
assert.equal((await once(envPython, "close"))[0], 0);
import { realpathSync } from "node:fs";
import { join } from "node:path";
import { performance } from "node:perf_hooks";
assert.equal(realpathSync(prefixe.trim()), realpathSync(join(attendu.racine, ".venv")));
const spawn = cp.spawn;
const appels = [];
let bridge;
cp.spawn = (commande, args, options) => {
  appels.push({ commande, args, options });
  if (args[0] === "-m") {
    bridge = spawn(commande, args, options);
    return bridge;
  }
  const enfant = Object.assign(new EventEmitter(), { stdout: new PassThrough() });
  queueMicrotask(() => { enfant.stdout.end('[[4,"10.0.0.1",0]]\\n'); enfant.emit("close", 0); });
  return enfant;
};
syncBuiltinESMExports();
const { PontPython } = await import(${moduleCompile("bridge/pont-python")});
const { resoudreSysteme } = await import(${moduleCompile("ollama/ollama-resolution")});
const pont = new PontPython();
pont.démarrer();
try {
  assert.equal((await pont.executer({ name: "heure_actuelle", arguments: {} })).success, true);
  assert.deepEqual(await resoudreSysteme("ollama.example.test."), { donnees: [[4,"10.0.0.1",0]] });
  assert.equal(appels.length, 2);
  assert.deepEqual(appels[0], {
    commande: attendu.interpreteur, args: ["-m", "labpilot.bridge"], options: { cwd: attendu.racine },
  });
  assert.equal(appels[1].commande, attendu.interpreteur);
  assert.equal(appels[1].args.at(-1), attendu.racine);
  assert.deepEqual(appels[1].options.env, {});
} finally {
  const fini = once(bridge, "close");
  pont.arrêter();
  assert.equal((await fini)[0], 0);
}
`;
  for (const cwd of [racine, ailleurs]) {
    const resultat = await lancerNode(script, cwd);
    assert.equal(resultat.code, 0, resultat.stderr);
  }
});

for (const interpreteurInvalide of [false, true]) {
  test(`environnement Python ${interpreteurInvalide ? "invalide" : "absent"} sans repli`, async (t) => {
    const racine = dossierTemporaire(t);
    const { racine: projet, interpreteur } = localiserEnvironnementPython();
    for (const domaine of ["bridge", "ollama"]) {
      mkdirSync(join(racine, "dist", "src", domaine), { recursive: true });
      mkdirSync(join(racine, "labpilot", domaine), { recursive: true });
    }
    for (const nom of ["bridge/environnement-python", "bridge/pont-python", "ollama/ollama-resolution"]) {
      copyFileSync(join(projet, "dist", "src", `${nom}.js`), join(racine, "dist", "src", `${nom}.js`));
    }
    writeFileSync(join(racine, "package.json"), '{"type":"module"}');
    for (const nom of ["bridge/__main__.py", "bridge/bridge.py", "ollama/ollama_resolution.py"]) writeFileSync(join(racine, "labpilot", nom), "");
    if (interpreteurInvalide) {
      mkdirSync(join(racine, ".venv", "bin", "python"), { recursive: true });
      writeFileSync(join(racine, ".venv", "pyvenv.cfg"), "");
    }
    const resultat = await lancerNode(`
import assert from "node:assert/strict";
import cp from "node:child_process";
import { syncBuiltinESMExports } from "node:module";
let lancements = 0;
cp.spawn = () => { lancements++; throw new Error("Lancement inattendu"); };
syncBuiltinESMExports();
const { PontPython } = await import(${moduleCompile("bridge/pont-python", racine)});
const { resoudreSysteme } = await import(${moduleCompile("ollama/ollama-resolution", racine)});
assert.throws(() => new PontPython().démarrer(), { message: "L’environnement Python de LabPilot est introuvable ou invalide." });
assert.deepEqual(await resoudreSysteme("ollama.example.test."), { code: "ollama_resolution_echouee" });
assert.equal(lancements, 0);
`, projet, { PATH: join(interpreteur, ".."), VIRTUAL_ENV: join(interpreteur, "..", "..") });
    assert.equal(resultat.code, 0, resultat.stderr);
  });
}

for (const politique of ["", "http://127.0.0.1:11434"]) {
  test(`démarrage bloqué avec politique ${politique ? "non correspondante" : "absente"}`, async (t) => {
    const cwd = dossierTemporaire(t);
    const resultat = await lancerNode(`
import assert from "node:assert/strict";
import cp from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import readline from "node:readline";
import { syncBuiltinESMExports } from "node:module";
let effets = 0;
const interdit = () => { effets++; throw new Error("Effet interdit fictif"); };
cp.spawn = fs.mkdirSync = net.createConnection = readline.createInterface = interdit;
console.error = (...argumentsErreur) => fs.writeSync(2, argumentsErreur.join(" ") + "\\n");
syncBuiltinESMExports();
await import(${moduleCompile("index")});
assert.equal(effets, 0);
`, cwd, {
      OLLAMA_URL: `https://${FICTIF}.example.test:443`,
      OLLAMA_ALLOWED_ENDPOINTS: politique,
      OLLAMA_MODEL: "modele-fictif",
    });
    assert.equal(resultat.code, 1);
    assert.equal(resultat.stdout, "");
    assert.match(resultat.stderr, politique ? /n’est pas approuvée/ : /politique.*absente/);
    assert.doesNotMatch(resultat.stderr, /confidentiel-fictif|Effet interdit fictif|AssertionError/);
  });
}
