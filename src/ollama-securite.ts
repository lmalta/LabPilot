import http from "node:http";
import net from "node:net";
import tls from "node:tls";
import { X509Certificate } from "node:crypto";
import { MAX_ADRESSES, resoudreSysteme } from "./ollama-resolution.js";

const MESSAGES = {
  ollama_configuration_absente: "L’origine Ollama est absente.",
  ollama_configuration_invalide: "La configuration Ollama est invalide.",
  ollama_politique_absente: "La politique de destination Ollama est absente.",
  ollama_politique_invalide: "La politique de destination Ollama est invalide.",
  ollama_schema_non_autorise: "Le schéma de l’origine Ollama est refusé.",
  ollama_destination_non_admissible: "L’adresse Ollama est hors des plages admises.",
  ollama_destination_non_approuvee: "L’origine Ollama n’est pas approuvée.",
  ollama_resolution_echouee: "La résolution système d’Ollama a échoué.",
  ollama_resolution_delai_depasse: "Le délai de résolution d’Ollama a expiré.",
  ollama_resolution_vide: "La résolution d’Ollama n’a retourné aucune adresse.",
  ollama_resolution_invalide: "La réponse de résolution d’Ollama est invalide.",
  ollama_resolution_interdite: "La résolution d’Ollama contient une adresse interdite.",
  ollama_pair_inattendu: "Le pair Ollama ne correspond pas à la destination approuvée.",
  ollama_redirection_refusee: "La redirection HTTP Ollama a été refusée.",
  ollama_tls: "La validation TLS d’Ollama a échoué.",
  ollama_connexion: "La connexion à Ollama a échoué.",
  ollama_delai_depasse: "Le délai de connexion ou de réponse Ollama a expiré.",
  ollama_http: "Ollama a retourné une erreur HTTP.",
  ollama_reponse_invalide: "La réponse Ollama est invalide.",
} as const;

type Code = keyof typeof MESSAGES;

export class ErreurOllama extends Error {
  constructor(public readonly code: Code) {
    super(MESSAGES[code]);
    this.name = "ErreurOllama";
  }
}

function refuser(code: Code): never {
  throw new ErreurOllama(code);
}

interface Adresse {
  famille: 4 | 6;
  texte: string;
  bits: bigint;
}

interface Origine {
  readonly schema: "http" | "https";
  readonly hote: string;
  readonly autorite: string;
  readonly port: number;
  readonly canonique: string;
  readonly typeHote: "dns" | 4 | 6;
}

export type OrigineApprouvee = Readonly<Origine>;
export type PlanConnexion = Readonly<{ adresse: string; famille: 4 | 6 }>;
const approbations = new WeakSet<OrigineApprouvee>();
const plans = new WeakMap<PlanConnexion, OrigineApprouvee>();

function analyserIp(valeur: unknown): Adresse | undefined {
  if (typeof valeur !== "string" || valeur.includes("%")) return;
  const famille = net.isIP(valeur);
  if (famille === 4) {
    const bits = valeur.split(".").reduce((acc, octet) => acc * 256n + BigInt(octet), 0n);
    return { famille, texte: valeur, bits };
  }
  if (famille !== 6 || valeur.includes(".")) return;

  const [debut = "", fin = ""] = valeur.toLowerCase().split("::");
  const avant = debut ? debut.split(":") : [];
  const apres = fin ? fin.split(":") : [];
  const groupes = valeur.includes("::")
    ? [...avant, ...Array<string>(8 - avant.length - apres.length).fill("0"), ...apres]
    : avant;
  const canon = groupes.map((groupe) => parseInt(groupe, 16).toString(16));
  const bits = canon.reduce((acc, groupe) => (acc << 16n) + BigInt(`0x${groupe}`), 0n);

  let debutMax = 0;
  let longueurMax = 1;
  for (let i = 0; i < canon.length;) {
    if (canon[i] !== "0") {
      i++;
      continue;
    }
    const debutNuls = i;
    while (canon[i] === "0") i++;
    if (i - debutNuls > longueurMax) {
      debutMax = debutNuls;
      longueurMax = i - debutNuls;
    }
  }
  const texte = longueurMax > 1
    ? `${canon.slice(0, debutMax).join(":")}::${canon.slice(debutMax + longueurMax).join(":")}`
    : canon.join(":");
  return { famille, texte, bits };
}

function admissible(ip: Adresse, dns: boolean): boolean {
  const { bits, famille } = ip;
  if (famille === 6) return bits >> 121n === 126n || (!dns && bits === 1n);
  return bits >> 24n === 10n || bits >> 20n === 0xac1n || bits >> 16n === 0xc0a8n ||
    (!dns && bits >> 24n === 127n);
}

const GRAMMAIRE = /^([a-z][a-z0-9+.-]*):\/\/(\[[0-9a-fA-F:]+\]|[A-Za-z0-9.-]+):([1-9][0-9]{0,4})\/?(?![\s\S])/;
const LABEL = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;

function analyserOrigine(valeur: unknown): Origine {
  const match = typeof valeur === "string" ? GRAMMAIRE.exec(valeur) : null;
  if (!match) refuser("ollama_configuration_invalide");
  const [, schema, brut = "", portBrut] = match;
  if (schema !== "http" && schema !== "https") refuser("ollama_schema_non_autorise");
  const port = Number(portBrut);
  if (port > 65535) refuser("ollama_configuration_invalide");

  const crochets = brut.startsWith("[");
  const ip = analyserIp(crochets ? brut.slice(1, -1) : brut);
  if (crochets && (ip?.famille !== 6 || ip.bits >> 32n === 0xffffn)) {
    refuser("ollama_configuration_invalide");
  }
  const hote = ip?.texte ?? brut.toLowerCase().replace(/\.$/, "");
  if (ip) {
    if (!admissible(ip, false)) refuser("ollama_destination_non_admissible");
  } else {
    const labels = hote.split(".");
    const dernier = labels.at(-1) ?? "";
    if (hote.length > 253 || labels.length < 2 || !/^[a-z]/.test(dernier) ||
        dernier === "localhost" || labels.some((label) => !LABEL.test(label) || label.startsWith("xn--"))) {
      refuser("ollama_configuration_invalide");
    }
  }

  const autorite = `${crochets ? `[${hote}]` : hote}:${port}`;
  return { schema, hote, autorite, port, canonique: `${schema}://${autorite}`, typeHote: ip?.famille ?? "dns" };
}

export function autoriserOrigine(url: unknown, liste: unknown): OrigineApprouvee {
  if (url == null || url === "") refuser("ollama_configuration_absente");
  if (liste == null || liste === "") refuser("ollama_politique_absente");
  if (typeof liste !== "string") refuser("ollama_politique_invalide");

  const entrees = liste.split(",");
  let canonique: Set<string>;
  try {
    canonique = new Set(entrees.map((entree) => analyserOrigine(entree.replace(/^ +| +$/g, "")).canonique));
  } catch {
    refuser("ollama_politique_invalide");
  }
  if (canonique.size !== entrees.length) refuser("ollama_politique_invalide");
  const origine = Object.freeze(analyserOrigine(url));
  if (!canonique.has(origine.canonique)) refuser("ollama_destination_non_approuvee");
  approbations.add(origine);
  return origine;
}

export function selectionnerAdresse(reponse: unknown): Adresse {
  if (!Array.isArray(reponse) || reponse.length > MAX_ADRESSES) refuser("ollama_resolution_invalide");
  const adresses = new Map<string, Adresse>();
  for (const ligne of reponse as unknown[]) {
    if (!Array.isArray(ligne) || ligne.length !== 3 || ligne[2] !== 0) refuser("ollama_resolution_invalide");
    const ip = analyserIp(ligne[1]);
    if (!ip || ip.famille !== ligne[0]) refuser("ollama_resolution_invalide");
    adresses.set(ip.texte, ip);
  }
  if (!adresses.size) refuser("ollama_resolution_vide");
  const triees = [...adresses.values()];
  if (triees.some((ip) => !admissible(ip, true))) refuser("ollama_resolution_interdite");
  triees.sort((a, b) => a.famille - b.famille || (a.bits < b.bits ? -1 : a.bits === b.bits ? 0 : 1));
  return triees[0]!;
}

export async function preparerConnexion(origine: OrigineApprouvee): Promise<PlanConnexion> {
  if (!approbations.has(origine)) refuser("ollama_destination_non_approuvee");
  let ip: Adresse;
  if (origine.typeHote === "dns") {
    const reponse = await resoudreSysteme(`${origine.hote}.`);
    if ("code" in reponse) refuser(reponse.code);
    ip = selectionnerAdresse(reponse.donnees);
  } else {
    ip = analyserIp(origine.hote)!;
  }
  const plan = Object.freeze({ adresse: ip.texte, famille: ip.famille });
  plans.set(plan, origine);
  return plan;
}

function codeConnexion(erreur: unknown, repli: Code): Code {
  return typeof erreur === "object" && erreur !== null && "code" in erreur && erreur.code === "ETIMEDOUT"
    ? "ollama_delai_depasse" : repli;
}

function attendreConnexion(socket: net.Socket, evenement: "connect" | "secureConnect", code: Code): Promise<void> {
  return new Promise((resoudre, rejeter) => {
    // Une erreur peut arriver entre la connexion et la prise en charge
    // de la socket par TLS ou HTTP. Garder une protection jusqu’à close.
    const ignorerErreur = () => {};
    socket.on("error", ignorerErreur);
    socket.once("close", () => socket.off("error", ignorerErreur));

    const nettoyer = () => {
      socket.off(evenement, succes);
      socket.off("error", echec);
      socket.off("close", fermeture);
    };
    const succes = () => {
      nettoyer();
      resoudre();
    };
    const echec = (erreur: Error) => {
      nettoyer();
      rejeter(new ErreurOllama(codeConnexion(erreur, code)));
    };
    const fermeture = () => echec(new ErreurOllama(code));

    socket.once(evenement, succes);
    socket.once("error", echec);
    socket.once("close", fermeture);
  });
}

function connexionTls(socket: net.Socket, origine: OrigineApprouvee): tls.TLSSocket {
  return tls.connect({
    socket,
    ...(origine.typeHote === "dns" ? { servername: origine.hote } : {}),
    rejectUnauthorized: true,
    checkServerIdentity: (_nom, certificat) => {
      try {
        const x509 = new X509Certificate(certificat.raw);
        const identite = origine.typeHote === "dns"
          ? x509.checkHost(origine.hote, { subject: "never", wildcards: false })
          : x509.checkIP(origine.hote);
        if (identite) return undefined;
      } catch {
        // Le callback TLS doit retourner une erreur assainie, même si
        // le certificat ne peut pas être décodé.
      }
      return new ErreurOllama("ollama_tls");
    },
  });
}

function demanderChat(socket: net.Socket, origine: OrigineApprouvee, corps: string): Promise<unknown> {
  // Agent privé à usage unique, sans configuration de proxy ni accès au DNS.
  const agent = new http.Agent();
  let remise = false;
  agent.createConnection = () => {
    if (remise || socket.destroyed) refuser("ollama_connexion");
    remise = true;
    return socket;
  };
  return new Promise<unknown>((resoudre, rejeter) => {
    const requete = http.request({
      hostname: origine.hote,
      port: origine.port,
      method: "POST",
      path: "/api/chat",
      agent,
      headers: {
        Host: origine.autorite,
        Connection: "close",
        "Content-Type": "application/json",
        "Content-Length": Buffer.byteLength(corps),
      },
    }, (reponse) => {
      const refuserReponse = () => rejeter(new ErreurOllama("ollama_reponse_invalide"));
      // Un corps interrompu peut émettre aborted avant close sur la requête.
      reponse.once("aborted", refuserReponse);
      reponse.on("error", refuserReponse);
      const statut = reponse.statusCode ?? 0;
      if (statut < 200 || statut >= 300) {
        rejeter(new ErreurOllama(statut >= 300 && statut < 400 ? "ollama_redirection_refusee" : "ollama_http"));
        return;
      }
      const blocs: Buffer[] = [];
      reponse.on("data", (bloc: Buffer) => blocs.push(bloc));
      reponse.on("end", () => {
        try {
          const texte = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(Buffer.concat(blocs));
          resoudre(JSON.parse(texte, (_cle, valeur: unknown) => {
            if (typeof valeur === "number" && !Number.isFinite(valeur)) refuser("ollama_reponse_invalide");
            return valeur;
          }) as unknown);
        } catch {
          rejeter(new ErreurOllama("ollama_reponse_invalide"));
        }
      });
    });
    requete.once("close", () => rejeter(new ErreurOllama("ollama_connexion")));
    requete.on("error", (erreur: NodeJS.ErrnoException) => {
      // Node signale les erreurs de syntaxe et de limites de llhttp par HPE_*.
      const code = typeof erreur.code === "string" && erreur.code.startsWith("HPE_")
        ? "ollama_reponse_invalide"
        : codeConnexion(erreur, "ollama_connexion");
      rejeter(new ErreurOllama(code));
    });
    requete.end(corps);
  }).finally(() => agent.destroy());
}

export async function echangerChat(origine: OrigineApprouvee, plan: PlanConnexion, payload: unknown): Promise<unknown> {
  if (!approbations.has(origine) || plans.get(plan) !== origine) refuser("ollama_destination_non_approuvee");
  let phase: Code = "ollama_reponse_invalide";
  let tcp: net.Socket | undefined;
  let chiffree: tls.TLSSocket | undefined;
  try {
    const corps = JSON.stringify(payload, (_cle, valeur: unknown) => {
      if (typeof valeur === "number" && !Number.isFinite(valeur)) refuser("ollama_reponse_invalide");
      return valeur;
    });
    if (corps === undefined) refuser("ollama_reponse_invalide");

    phase = "ollama_connexion";
    tcp = net.createConnection({
      host: plan.adresse, port: origine.port, family: plan.famille, autoSelectFamily: false,
      lookup: (_nom, _options, rappel) => rappel(new ErreurOllama("ollama_connexion"), "", plan.famille),
    });
    await attendreConnexion(tcp, "connect", phase);
    if (tcp.remotePort !== origine.port || analyserIp(tcp.remoteAddress)?.texte !== plan.adresse) {
      refuser("ollama_pair_inattendu");
    }

    if (origine.schema === "https") {
      phase = "ollama_tls";
      chiffree = connexionTls(tcp, origine);
      await attendreConnexion(chiffree, "secureConnect", phase);
      if (!chiffree.authorized) refuser("ollama_tls");
    }
    phase = "ollama_connexion";
    return await demanderChat(chiffree ?? tcp, origine, corps);
  } catch (erreur) {
    if (erreur instanceof ErreurOllama) throw erreur;
    refuser(codeConnexion(erreur, phase));
  } finally {
    chiffree?.destroy();
    tcp?.destroy();
  }
}
