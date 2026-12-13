# AGENTS.md — LabPilot

## Objectif du projet

LabPilot est un agent IA destiné à la supervision, à l'analyse et à l'automatisation contrôlée d'un Homelab.

## Architecture

- TypeScript et Node.js : orchestration de l'agent, API et interfaces.
- Python : services techniques, connecteurs, outils et traitements spécialisés.
- SQLite : persistance des conversations.
- Ollama : inférence locale.
- Respecter la séparation des responsabilités existantes.
- Ne jamais modifier le projet indépendant `ai-chat`.

### Organisation par domaine

- Regrouper les modules Python dans `labpilot/` et TypeScript dans `src/` par domaine. Conserver `src/index.ts`, `src/labpilot.ts` et le lancement `python -m labpilot.bridge`.
- Placer les tests dans le domaine correspondant de `tests/` ou `tests-ts/`. Conserver `tests/conftest.py` et les répertoires partagés `tests/fixtures/` et `tests-ts/fixtures/`.
- Cibler dans les mocks le module qui utilise la dépendance. Pour le stockage, distinguer les modules communs de `labpilot/stockage/` et les sous-packages `linux`, `smart` et `zfs`. SMART reste exclusivement simulé.

## Méthode de développement

- Travailler en français.
- Respecter les conventions du code existant.
- Privilégier les solutions simples, maintenables et testables.
- Ne traiter qu'une fonctionnalité à la fois.
- Respecter l'ordre des phases de la roadmap.
- Analyser le code existant avant de proposer une modification.
- Présenter un plan avant toute modification significative.
- Expliquer les modifications pour favoriser l'apprentissage de Python et TypeScript.
- Ne pas effectuer de refactorisation hors du périmètre demandé.
- Ne pas ajouter de dépendance sans justification et validation.

### Concision des échanges et maîtrise des tokens

- Ne pas répéter l'analyse architecturale déjà validée.
- Fournir une synthèse technique concise.
- Ne pas répéter les décisions, contraintes et résultats précédemment validés.
- Concentrer les rapports sur les modifications réalisées, les résultats des tests, les anomalies, les risques et les nouvelles décisions nécessitant une validation humaine.
- Ne pas sacrifier la rigueur technique, les contrôles de sécurité ou la qualité des tests au profit de la concision.
- Fournir les diffs nécessaires à la revue humaine sans commentaire redondant.

## Gestion Git

- Ne jamais modifier directement la branche `main`.
- Utiliser une branche dédiée pour chaque fonctionnalité.
- Ne jamais effectuer de commit, push, merge ou suppression de branche sans autorisation explicite.
- Ne jamais annuler des modifications existantes de l'utilisateur.
- Présenter les modifications avant leur validation.

## Tests

- Utiliser l'environnement Python `.venv`.
- Ajouter des tests pour chaque nouvelle fonctionnalité.
- Ajouter des tests de non-régression pour chaque correction.
- Exécuter les tests pertinents après modification.
- Exécuter la suite complète avant de proposer une fusion.
- Ne jamais masquer un échec de test.
- Ne jamais supprimer ou affaiblir un test uniquement pour obtenir un résultat positif.

### Périmètre d'exécution des tests

- Utiliser exclusivement les commandes de validation explicitement autorisées. Pour la référence TypeScript, utiliser `npm test`.
- Ne jamais élargir automatiquement une suite ni sélectionner les tests compilés avec un motif générique susceptible d'inclure des suites non autorisées.
- Maintenir la liste explicite des fichiers autorisés dans le script `test:ts` de `package.json`. Exclure `tests-ts/ollama/ollama.test.ts` de toute validation automatique.
- Analyser d'abord statiquement tout écart entre les nombres de tests attendus et affichés. Une différence de présentation n'autorise aucun test supplémentaire.
- Obtenir une autorisation humaine préalable pour toute commande de validation complémentaire hors du périmètre approuvé.

### Tests d'intégration et équipements réels

- Vérifier les effets potentiels des tests avant leur exécution.
- Obtenir une autorisation humaine explicite pour toute suite utilisant Ollama réel, Proxmox, Home Assistant, TrueNAS, PBS ou tout autre service ou équipement réel.
- Cette règle couvre aussi les tests utilisant indirectement un véritable pont Python ou un catalogue d'outils capable de contacter des équipements. Un client LLM simulé ne garantit pas la simulation des outils.
- Ne jamais considérer le sandbox comme un substitut à l'autorisation humaine.

### Contrôles manuels de l'environnement

- Réserver `tests-env/` aux contrôles manuels sous `ubuntu`. Vérifier les UID réel et effectif et exiger une confirmation humaine interactive avant toute lecture de configuration ou import susceptible de charger `.env`.
- Interdire toute exécution réelle par Codex, sous `labpilot-dev`, depuis le catalogue, la CI, pytest ou npm. Placer les tests automatisés dans `tests/` avec fichiers fictifs, identité et transports simulés, sans chargement du véritable `.env`.
- Réutiliser les transports LabPilot, sans proxy implicite ni redirection, avec vérification TLS obligatoire en HTTPS. Limiter chaque contrôle distant à un GET. En HTTP Home Assistant, avertir de l'envoi en clair et exiger un second accord.
- Limiter la sortie aux statuts et codes documentés dans `tests-env/README.md`. Ne jamais restituer les en-têtes, réponses brutes ou exceptions internes.

### Conservation des preuves de validation

- Conserver les résultats, codes de sortie et diagnostics nécessaires à l'analyse des échecs. Ne jamais masquer, ignorer ou supprimer un échec.
- Ne jamais utiliser de filtrage destructif susceptible de masquer les noms des tests en échec ou leurs erreurs. Une synthèse est permise si les preuves nécessaires restent disponibles.
- Assainir les diagnostics avant restitution pour protéger les secrets et les données sensibles.

### Gestion des incidents

En cas d'exécution accidentelle hors périmètre, appliquer immédiatement les mesures suivantes.

- Interrompre les opérations concernées dès la détection et informer immédiatement Louis.
- Fournir la commande exécutée et identifier les actions et accès potentiels en distinguant faits établis, hypothèses et événements indéterminés.
- Ne pas relancer une opération non autorisée pour reproduire l'incident.
- Attendre la validation humaine avant de reprendre les opérations concernées.

## Sécurité

- Tous les secrets réels de LabPilot doivent être stockés exclusivement dans le fichier `.env` protégé, jamais dans les sources, tests, fichiers versionnés, logs, diagnostics, SQLite ou données transmises au LLM. Aucun secret réel dans l’environnement de développement Codex.

- Appliquer le principe du moindre privilège.
- Ne jamais lire ou transmettre de secrets, jetons, clés privées ou identifiants.
- Ne pas inspecter les fichiers `.env`, les certificats privés ou les données sensibles.
- Ne jamais modifier la configuration système sans autorisation explicite.
- Ne jamais utiliser sudo sans autorisation explicite.
- Ne jamais déclencher d'action réelle sur Proxmox, Home Assistant ou d'autres services du Homelab sans autorisation explicite.
- Utiliser des mocks pour les tests des connecteurs externes.
- Ne jamais contourner les restrictions du sandbox.

## Sécurité des analyses CVE

- Distinguer une CVE candidate d'une vulnérabilité confirmée.
- Ne jamais confirmer une vulnérabilité sans preuve suffisante.
- Conserver les preuves structurées et les références aux sources.
- Signaler explicitement les incertitudes.
- Respecter les contrats de sécurité existants.

## Documentation

- Maintenir le README cohérent avec les fonctionnalités développées.
- Documenter les décisions techniques importantes.
- Signaler les limitations connues.
- La roadmap de `README.md` est la référence officielle de l'avancement du projet.
- Y détailler tout chantier décomposé en sous-étapes validées, sans dupliquer la documentation technique.
- Distinguer le développement, les tests automatisés et la qualification sur les équipements réels.
- À chaque clôture de phase ou de sous-étape, mettre à jour les cases d'avancement après validation humaine.

## Rapport de fin de tâche

Présenter systématiquement :

1. Les modifications réalisées.
2. Les fichiers concernés.
3. Les tests exécutés et leurs résultats.
4. Les risques et limitations identifiés.
5. Les décisions nécessitant une validation humaine.
