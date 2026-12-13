import type { Message, MessageTool } from "../commun/types.js";

export function lireBudgetResultatsReseau(valeur: string | undefined): number {
  if (valeur === undefined) {
    return 2048;
  }
  const budget = Number(valeur);
  if (valeur.length === 0 || /[^0-9]/u.test(valeur) || !Number.isSafeInteger(budget) || budget <= 0) {
    throw new Error("OLLAMA_BUDGET_RESULTATS_RESEAU_OCTETS doit être un entier sûr strictement positif.");
  }
  return budget;
}

type Objet = Record<string, unknown>;
type Comptes = Record<string, number>;
type Detail = { donnees: Objet; compteur: Comptes; cle: string };

interface VueReseau {
  projection: "reduite";
  success: true;
  result: Objet;
  details?: Objet[];
}

interface Projection {
  vue: VueReseau;
  details(): Iterable<Detail>;
}

const sectionsParOutil: Record<string, string[]> = {
  etat_reseau_local: ["interfaces", "adresses", "routes_ipv4", "routes_ipv6"],
  inventaire_reseau_noeud_proxmox: ["configuration", "activite"],
  inventaire_reseau_invite_proxmox: ["configuration", "observation"],
};
const audit = "audit_mac_proxmox";

function objet(valeur: unknown): valeur is Objet {
  return typeof valeur === "object" && valeur !== null && !Array.isArray(valeur);
}

function objets(valeur: unknown): valeur is Objet[] {
  return Array.isArray(valeur) && valeur.every(objet);
}

function compteur(valeur: unknown): valeur is number {
  return typeof valeur === "number" && Number.isSafeInteger(valeur) && valeur >= 0;
}

function code(valeur: unknown): valeur is string {
  return typeof valeur === "string" && valeur.length > 0 && !/[^a-z0-9_]/u.test(valeur);
}

function diagnostics(valeur: unknown): Objet[] | null {
  if (!objets(valeur)) {
    return null;
  }
  const resultat = [];
  for (const diagnostic of valeur) {
    const { source, section, code: identifiant, nombre, vmid } = diagnostic;
    if (
      !code(source) || !code(identifiant) ||
      (section !== undefined && !code(section)) ||
      (nombre !== undefined && !compteur(nombre)) ||
      (vmid !== undefined && !compteur(vmid))
    ) {
      return null;
    }
    resultat.push({ source, section, code: identifiant, nombre, vmid });
  }
  return resultat;
}

function identifiant(valeur: unknown): valeur is string {
  return typeof valeur === "string" && valeur.length > 0 && !/[^A-Za-z0-9_.-]/u.test(valeur);
}

function cibleInventaire(cible: unknown, outil: string): Objet | null {
  if (!objet(cible)) {
    return null;
  }
  const { type, portee, noeud, vmid } = cible;
  if (outil === "etat_reseau_local" && type === "hote_labpilot" && portee === "espace_reseau_du_processus") {
    return { type, portee };
  }
  if (outil === "inventaire_reseau_noeud_proxmox" && type === "noeud_proxmox" && identifiant(noeud)) {
    return { type, noeud };
  }
  if (outil === "inventaire_reseau_invite_proxmox" && (type === "qemu" || type === "lxc") &&
      identifiant(noeud) && compteur(vmid) && vmid > 0) {
    return { type, noeud, vmid };
  }
  return null;
}

const etatsInformation = new Set(["connu", "inconnu", "indisponible", "non_applicable", "non_demande"]);
const sourcesSections: Record<string, string> = {
  interfaces: "ip_link", adresses: "ip_address", routes_ipv4: "ip_route_ipv4", routes_ipv6: "ip_route_ipv6",
  activite: "proxmox_noeud",
};

function interfaceValide(valeur: unknown): valeur is string {
  return typeof valeur === "string" && valeur.length > 0 && valeur.length <= 64 &&
    valeur !== "." && valeur !== ".." && !/[^A-Za-z0-9_.:-]/u.test(valeur);
}

function cleInvite(valeur: unknown): valeur is string {
  return typeof valeur === "string" && /^net[0-9]{1,4}$/u.test(valeur) && !/\s/u.test(valeur);
}

function qualifie(valeur: unknown): Objet | null {
  if (!objet(valeur) || typeof valeur.etat !== "string" || !etatsInformation.has(valeur.etat)) {
    return null;
  }
  const { etat, valeur: contenu } = valeur;
  if (etat === "connu" ? !(typeof contenu === "string" || typeof contenu === "boolean" || compteur(contenu))
    : contenu !== null) {
    return null;
  }
  return { etat, valeur: contenu };
}

// Reconnaissance des identifiants et des champs affichés, sans rejouer la normalisation Python.
function detailInventaire(ligne: Objet, section: string, type: unknown): Objet | null {
  const champs: Objet = {};
  let qualifies: string[];
  switch (section) {
    case "interfaces":
      if (!interfaceValide(ligne.nom) || !compteur(ligne.index) || ligne.index === 0) return null;
      Object.assign(champs, { nom: ligne.nom, index: ligne.index });
      qualifies = ["mac", "type", "actif_administratif", "etat_operationnel", "parent", "maitre"];
      break;
    case "adresses":
      if (!compteur(ligne.index) || ligne.index === 0 ||
          !(ligne.nom_interface_observe === null || interfaceValide(ligne.nom_interface_observe)) ||
          (ligne.famille !== "ipv4" && ligne.famille !== "ipv6") ||
          typeof ligne.adresse !== "string" || !compteur(ligne.prefixe) ||
          !["confirme", "absent_instantane_liens", "index_et_nom_incoherents", "non_verifiable"]
            .some((etat) => etat === ligne.rattachement)) return null;
      Object.assign(champs, { index: ligne.index, nom_interface_observe: ligne.nom_interface_observe,
        rattachement: ligne.rattachement, adresse: ligne.adresse, famille: ligne.famille, prefixe: ligne.prefixe });
      qualifies = ["portee"];
      break;
    case "routes_ipv4":
    case "routes_ipv6": {
      if (ligne.famille !== section.slice(-4) || typeof ligne.destination !== "string" ||
          !(compteur(ligne.table) || interfaceValide(ligne.table)) ||
          !(objets(ligne.sauts) || (ligne.sauts === null && compteur(ligne.reference_nexthop) &&
            ligne.reference_nexthop > 0))) return null;
      const sauts = [];
      for (const saut of ligne.sauts ?? []) {
        const interfaceSaut = qualifie(saut.interface);
        const passerelle = qualifie(saut.passerelle);
        const poids = qualifie(saut.poids);
        if (!interfaceSaut || !passerelle || !poids) return null;
        sauts.push({ interface: interfaceSaut, passerelle, poids });
      }
      Object.assign(champs, { famille: ligne.famille, destination: ligne.destination, table: ligne.table,
        sauts: ligne.sauts === null ? null : sauts,
        reference_nexthop: compteur(ligne.reference_nexthop) ? ligne.reference_nexthop : undefined });
      qualifies = ["metrique", "type"];
      break;
    }
    default:
      if (section === "configuration" && type !== "noeud_proxmox") {
        if (!cleInvite(ligne.cle)) return null;
        champs.cle = ligne.cle;
        qualifies = ["nom", "mac", "bridge", "vlan", "modele", "type_interface",
          "mode_ipv4", "mode_ipv6", "source_configuration_ip"];
      } else {
        if (!interfaceValide(ligne.nom)) return null;
        champs.nom = ligne.nom;
        qualifies = section === "activite" ? ["actif"] : section === "observation"
          ? ["mac"] : ["type", "vlan", "parent"];
      }
  }
  for (const nom of qualifies) {
    const information = qualifie(ligne[nom]);
    if (!information) return null;
    champs[nom] = information;
  }
  return champs;
}

function projeterInventaire(resultat: Objet, outil: string, codes: Objet[]): Projection | null {
  const cible = cibleInventaire(resultat.cible, outil);
  const sections = resultat.sections;
  const noms = sectionsParOutil[outil];
  if (!cible || !noms || !objet(sections) || Object.keys(sections).length !== noms.length) {
    return null;
  }
  const resumeSections: Objet = {};
  const lignes: { section: string; valeurs: Objet[] }[] = [];
  const lignesOmises: Comptes = {};
  let exploitables = 0;
  let manquantes = 0;
  let limite = false;
  for (const nom of noms) {
    const section = sections[nom];
    if (!objet(section)) {
      return null;
    }
    const { etat, source, nature, lignes: valeurs, nombre_rejets } = section;
    const sourceAttendue = nom === "configuration"
      ? (cible.type === "noeud_proxmox" ? "proxmox_noeud" : "proxmox_config_courante")
      : nom === "observation"
      ? (cible.type === "qemu" ? "qemu_guest_agent" : "proxmox_interfaces_lxc")
      : sourcesSections[nom];
    const codesSection = codes.filter((d) => d.section === nom && d.source === sourceAttendue);
    if (
      typeof etat !== "string" || !etatsInformation.has(etat) || source !== sourceAttendue ||
      nature !== (nom === "configuration" ? "declaree" : "observee") ||
      !compteur(nombre_rejets) || (etat === "connu" ? !objets(valeurs) : valeurs !== null) ||
      (etat === "indisponible" && codesSection.length === 0)
    ) return null;
    const facultative = etat === "non_applicable" || etat === "non_demande";
    if (facultative && (nom !== "observation" || codesSection.length !== 0)) return null;
    const nombreLignes = Array.isArray(valeurs) ? valeurs.length : null;
    const rejets = codesSection.filter((d) => d.code === "lignes_rejetees");
    if (nombre_rejets ? (
      (etat !== "indisponible" && (nombreLignes === null || nombreLignes === 0)) ||
      rejets.length !== 1 || rejets[0]?.nombre !== nombre_rejets
    ) : rejets.length !== 0) return null;

    const cloudInit = codesSection.some((d) => d.code === "cloud_init_reseau_personnalise" ||
      d.code === "cloud_init_personnalisation_invalide");
    if (cloudInit && (cible.type !== "qemu" || nom !== "configuration")) return null;
    if (etat === "connu" && !(cloudInit && nombreLignes === 0)) exploitables++;
    else if (!facultative) manquantes++;
    limite ||= nombre_rejets > 0 || cloudInit || codesSection.some((d) =>
      d.code === "nexthop_non_resolu" || d.code === "instantanes_incoherents");
    resumeSections[nom] = { etat, source, nature, lignes_disponibles: nombreLignes, nombre_rejets };
    lignesOmises[nom] = nombreLignes ?? 0;
    if (objets(valeurs)) {
      const selection = [];
      for (const ligne of valeurs) {
        const detail = detailInventaire(ligne, nom, cible.type);
        if (!detail) return null;
        selection.push(detail);
      }
      lignes.push({ section: nom, valeurs: selection });
    }
  }
  if (codes.some((d) => typeof d.section !== "string" || !Object.hasOwn(resumeSections, d.section) ||
      (resumeSections[d.section] as Objet).source !== d.source)) return null;
  const statut = !manquantes && !limite ? "complete" : exploitables ? "partielle" : "indisponible";
  if (resultat.statut !== statut) return null;
  let correspondances: Objet | undefined;
  const correlations = resultat.correspondances;
  if (outil === "inventaire_reseau_invite_proxmox") {
    if (!objet(correlations)) {
      return null;
    }
    const { etat, source_configuration, source_observation, lignes: valeurs } = correlations;
    const configuration = resumeSections.configuration as Objet;
    const observation = resumeSections.observation as Objet;
    if (source_configuration !== configuration.source || source_observation !== observation.source ||
        (observation.etat !== "connu" ? etat !== "absence_observation" :
          etat !== "non_renseignee" && etat !== "renseignee") ||
        (etat === "renseignee" ? configuration.etat !== "connu" || !objets(valeurs) : valeurs !== null)) return null;
    const parEtat = { etablie: 0, ambigue: 0, non_resolue: 0 };
    if (objets(valeurs)) {
      const declares = new Set(lignes.find((s) => s.section === "configuration")?.valeurs.map((l) => l.cle));
      const observes = new Set(lignes.find((s) => s.section === "observation")?.valeurs.map((l) => l.nom));
      const cles = new Set<string>();
      const etablies = new Set<unknown>();
      const selection = [];
      for (const { cle, etat: etatLigne, interfaces_observees: refs } of valeurs) {
        if (!cleInvite(cle) || !declares.has(cle) || cles.has(cle) ||
            !Array.isArray(refs) || !refs.every((ref) => observes.has(ref)) ||
            new Set(refs).size !== refs.length) return null;
        if (etatLigne === "etablie") {
          if (refs.length !== 1 || etablies.has(refs[0])) return null;
          etablies.add(refs[0]);
        } else if (etatLigne === "ambigue") {
          if (!refs.length) return null;
        } else if (etatLigne !== "non_resolue" || refs.length) return null;
        cles.add(cle);
        parEtat[etatLigne]++;
        selection.push({ cle, etat: etatLigne, interfaces_observees: refs });
      }
      lignes.push({ section: "correspondances", valeurs: selection });
    }
    lignesOmises.correspondances = Array.isArray(valeurs) ? valeurs.length : 0;
    correspondances = {
      etat, source_configuration, source_observation, par_etat: valeurs === null ? null : parEtat,
    };
  }
  return {
    vue: {
      projection: "reduite", success: true,
      result: { cible, sections: resumeSections, correspondances, lignes_omises_du_contexte: lignesOmises },
    },
    *details() {
      for (const { section, valeurs } of lignes) {
        for (const ligne of valeurs) {
          yield { donnees: { section, ligne }, compteur: lignesOmises, cle: section };
        }
      }
    },
  };
}

const comptesCouverture = [
  "recenses", "cibles_non_resolues", "completes", "partielles", "indisponibles", "non_tentees", "interrompues",
];

function projeterAudit(resultat: Objet, codes: Objet[]): Projection | null {
  const { perimetre, couverture, constat, groupes, nombre_paires, evaluations_tronquees } = resultat;
  if (!objet(perimetre) || perimetre.visibilite !== "invites_visibles_par_acl" ||
      perimetre.configuration !== "courante" || !objet(couverture) ||
      !comptesCouverture.every((nom) => compteur(couverture[nom]) || (nom === "recenses" && couverture[nom] === null)) ||
      !["indeterminable", "aucun_doublon_detecte", "doublons_declares_detectes", "indices_a_confirmer"]
        .some((valeur) => constat === valeur) ||
      !objets(groupes) || !compteur(nombre_paires) || typeof evaluations_tronquees !== "boolean") {
    return null;
  }
  const recenses = couverture.recenses as number | null;
  const completes = couverture.completes as number;
  const partielles = couverture.partielles as number;
  const total = comptesCouverture.slice(1).reduce((somme, nom) => somme + (couverture[nom] as number), 0);
  const exploitables = completes + partielles;
  const tentees = exploitables + (couverture.indisponibles as number) + (couverture.interrompues as number);
  if (!Number.isSafeInteger(total) || tentees > 500 ||
      (recenses === null ? total !== 0 || !codes.some((d) => d.source === "inventaire") : recenses !== total)) return null;
  const statut = recenses !== null && completes === recenses ? "complete" : exploitables ? "partielle" : "indisponible";
  if (statut !== resultat.statut) return null;

  const macs = new Set<string>();
  const references = new Map<string, string>();
  const invites = new Map<number, string>();
  const indices = new Set<number>();
  const groupesValides: {
    mac: string;
    constat: "doublon_declare" | "indice_a_confirmer";
    membres: Objet[];
    paires: Objet[];
    nombre: number;
  }[] = [];
  let occurrences = 0;
  let evaluations = 0;
  let confirmes = 0;
  let pairesTotal = 0;
  for (const groupe of groupes) {
    const { mac, constat: preuve, membres, evaluations: paires, nombre_paires: nombre } = groupe;
    if (typeof mac !== "string" || mac.length !== 17 || !/^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$/u.test(mac) ||
        (preuve !== "doublon_declare" && preuve !== "indice_a_confirmer") ||
        !objets(membres) || !objets(paires) || !compteur(nombre)) {
      return null;
    }
    if (macs.has(mac) || mac === "00:00:00:00:00:00" || (parseInt(mac.slice(0, 2), 16) & 1) ||
        membres.length < 2 || nombre !== membres.length * (membres.length - 1) / 2 ||
        groupe.evaluations_tronquees !== (paires.length < nombre)) return null;
    macs.add(mac);
    const membresVus = new Set<string>();
    let valides = 0;
    for (const membre of membres) {
      if (!compteur(membre.vmid) || membre.vmid === 0 || !identifiant(membre.noeud) ||
          !cleInvite(membre.interface) || membre.interface !== `net${Number(membre.interface.slice(3))}` ||
          (membre.type !== "qemu" && membre.type !== "lxc") ||
          (membre.qualite !== "validee" && membre.qualite !== "indice_ligne_rejetee")) {
        return null;
      }
      const reference = `${membre.vmid}/${membre.interface}`;
      const identite = `${membre.type}/${membre.noeud}`;
      if (membresVus.has(reference) ||
          (invites.has(membre.vmid) && invites.get(membre.vmid) !== identite) ||
          (references.has(reference) &&
            (references.get(reference) === "validee" || membre.qualite === "validee"))) return null;
      membresVus.add(reference);
      invites.set(membre.vmid, identite);
      references.set(reference, membre.qualite);
      if (membre.qualite === "validee") valides++;
      else indices.add(membre.vmid);
    }
    if (preuve !== (valides >= 2 ? "doublon_declare" : "indice_a_confirmer")) return null;
    const pairesVues = new Set<string>();
    for (const evaluation of paires) {
      const paire = evaluation.paire;
      if (!Array.isArray(paire) || paire.length !== 2 ||
          !compteur(paire[0]) || !compteur(paire[1]) || paire[0] >= paire[1] ||
          paire[1] >= membres.length || evaluation.risque !== "indetermine" ||
          (evaluation.constat !== "doublon_declare" && evaluation.constat !== "indice_a_confirmer") ||
          !Array.isArray(evaluation.preuves) || !evaluation.preuves.every(code)) {
        return null;
      }
      const paireId = `${paire[0]}/${paire[1]}`;
      const validee = membres[paire[0]]?.qualite === "validee" && membres[paire[1]]?.qualite === "validee";
      if (pairesVues.has(paireId) ||
          evaluation.constat !== (validee ? "doublon_declare" : "indice_a_confirmer")) return null;
      pairesVues.add(paireId);
    }
    occurrences += membres.length;
    evaluations += paires.length;
    pairesTotal += nombre;
    confirmes += Number(preuve === "doublon_declare");
    groupesValides.push({ mac, constat: preuve, membres, paires, nombre });
  }
  const constatAttendu = statut === "indisponible" ? "indeterminable" : confirmes
    ? "doublons_declares_detectes" : groupes.length ? "indices_a_confirmer" : "aucun_doublon_detecte";
  if (invites.size > exploitables || indices.size > partielles || constat !== constatAttendu ||
      pairesTotal !== nombre_paires || evaluations > 200 || evaluations > nombre_paires ||
      evaluations_tronquees !== (evaluations < nombre_paires)) {
    return null;
  }
  const omis: Comptes = { groupes: groupes.length, occurrences_dans_groupes: occurrences, evaluations };
  return {
    vue: {
      projection: "reduite", success: true,
      result: {
        perimetre: { visibilite: perimetre.visibilite, configuration: perimetre.configuration },
        couverture: Object.fromEntries(comptesCouverture.map((nom) => [nom, couverture[nom]])),
        constat, nombre_paires, evaluations_tronquees,
        totaux_derives: {
          groupes: groupes.length, occurrences_dans_groupes: occurrences, evaluations,
          doublon_declare: confirmes, indice_a_confirmer: groupes.length - confirmes,
        },
        risque_l2: groupes.length ? "indetermine" : undefined, omis_du_contexte: omis,
      },
    },
    *details() {
      for (const groupe of groupesValides) {
        const { mac, constat, nombre } = groupe;
        yield { donnees: { mac, constat, nombre_paires: nombre }, compteur: omis, cle: "groupes" };
        for (const [index, membre] of groupe.membres.entries()) {
          const { vmid, type, noeud, interface: cle, qualite } = membre;
          yield {
            donnees: { mac, index, vmid, type, noeud, interface: cle, qualite },
            compteur: omis, cle: "occurrences_dans_groupes",
          };
        }
        // Les évaluations référencent les indices originaux. Tous les membres du groupe précèdent les paires.
        for (const evaluation of groupe.paires) {
          const { paire, constat, risque, preuves } = evaluation;
          yield { donnees: { mac, paire, constat, risque, preuves }, compteur: omis, cle: "evaluations" };
        }
      }
    },
  };
}

function construireVue(message: MessageTool): { minimum: string; projection?: Projection; reconnu: boolean } {
  const nonReconnu = {
    reconnu: false,
    minimum: JSON.stringify({
      projection: "non_reconnue", message: "Résultat réseau historique non interprétable. Détails indisponibles dans ce contexte.",
    }),
  };
  let enveloppe: unknown;
  try {
    enveloppe = JSON.parse(message.content);
  } catch {
    return nonReconnu;
  }
  if (!objet(enveloppe)) {
    return nonReconnu;
  }
  if (enveloppe.success === false && objet(enveloppe.error) &&
      Object.keys(enveloppe).length === 2 && Object.keys(enveloppe.error).length === 2 &&
      typeof enveloppe.error.type === "string" && typeof enveloppe.error.message === "string") {
    const { type, message: explication } = enveloppe.error;
    return {
      reconnu: true,
      minimum: JSON.stringify({ success: false, error: { type, message: explication } }),
    };
  }
  const resultat = enveloppe.result;
  if (enveloppe.success !== true || Object.keys(enveloppe).length !== 2 || !Object.hasOwn(enveloppe, "result") ||
      !objet(resultat) ||
      (resultat.statut !== "complete" && resultat.statut !== "partielle" && resultat.statut !== "indisponible")) {
    return nonReconnu;
  }
  const codes = diagnostics(resultat.diagnostics);
  if (!codes) return nonReconnu;
  const projection = message.tool_name === audit
    ? projeterAudit(resultat, codes) : projeterInventaire(resultat, message.tool_name, codes);
  if (!projection) {
    return nonReconnu;
  }

  projection.vue.result = { statut: resultat.statut, ...projection.vue.result, diagnostics: codes };
  const minimum = JSON.stringify(projection.vue);
  if (octets(minimum) >= octets(message.content)) {
    return { minimum: message.content, reconnu: true };
  }
  return { minimum, projection, reconnu: true };
}

const octets = (contenu: string): number => Buffer.byteLength(contenu, "utf8");

function ajouterDetails(projection: Projection, plafond: number, contenu: string): string {
  projection.vue.details = [];
  for (const { donnees, compteur, cle } of projection.details()) {
    const avant = compteur[cle] ?? 0;
    compteur[cle] = avant - 1;
    projection.vue.details.push(donnees);
    const candidat = JSON.stringify(projection.vue);
    if (octets(candidat) > plafond) {
      // La dernière version validée reste cohérente, y compris ses compteurs d’omission.
      break;
    }
    contenu = candidat;
  }
  return contenu;
}

export function preparerMessagesOllama(messages: readonly Message[], budget: number): Message[] {
  if (!Number.isSafeInteger(budget) || budget <= 0) {
    throw new Error("Budget des résultats réseau invalide.");
  }
  const resultats = messages.flatMap((message, index) =>
    message.role === "tool" && (message.tool_name === audit || Object.hasOwn(sectionsParOutil, message.tool_name))
      ? [{ index, message, ...construireVue(message) }] : [],
  );
  const taille = resultats.reduce(
    (total, resultat) => total + octets(resultat.reconnu ? resultat.message.content : resultat.minimum), 0,
  );
  const vus = [...messages];
  if (taille <= budget) {
    for (const { index, message, minimum, reconnu } of resultats) {
      if (!reconnu) {
        vus[index] = { ...message, content: minimum };
      }
    }
    return vus;
  }

  let restant = budget - resultats.reduce((total, { minimum }) => total + octets(minimum), 0);
  if (restant < 0) {
    throw new Error("Budget des résultats réseau insuffisant pour transmettre les informations essentielles à Ollama.");
  }
  for (const { index, message, minimum, projection, reconnu } of resultats.reverse()) {
    const coutMinimum = octets(minimum);
    const plafond = coutMinimum + restant;
    const content = reconnu && octets(message.content) <= plafond ? message.content :
      projection ? ajouterDetails(projection, plafond, minimum) : minimum;
    restant -= octets(content) - coutMinimum;
    vus[index] = content === message.content ? message : { ...message, content };
  }
  return vus;
}
