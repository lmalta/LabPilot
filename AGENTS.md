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

## Sécurité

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
- Ne pas déclarer une phase terminée sans validation de l'utilisateur.

## Rapport de fin de tâche

Présenter systématiquement :

1. Les modifications réalisées.
2. Les fichiers concernés.
3. Les tests exécutés et leurs résultats.
4. Les risques et limitations identifiés.
5. Les décisions nécessitant une validation humaine.
