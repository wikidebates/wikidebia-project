# Installation Wikidéb’IA

- `./wikidebia graph-extract "TITRE DU DÉBAT"` : extraction récursive en lecture seule ;
- `./wikidebia corpus-init-from-snapshot SNAPSHOT --debate-id IDENTIFIANT` : construction d’un corpus local `graph_draft` ;
- `./wikidebia corpus-review-graph IDENTIFIANT --prepare|--finalize` : revue formelle du graphe ;
- `./wikidebia corpus-promote IDENTIFIANT --confirm-review-sha256 EMPREINTE` : promotion atomique vers `corpus/` ;
- `./wikidebia corpus-workspace-init IDENTIFIANT` : ouverture du workspace éditorial ;
- `./wikidebia corpus-workspace-review IDENTIFIANT --work-id WORK --finalize|--apply` : validation et application contrôlée des métadonnées françaises ;
- `./wikidebia publish [SÉLECTEUR]` : publication initiale ;
- `./wikidebia update IDENTIFIANT [--dry-run|--no-delete|--only-delete]` : reprise distante contrôlée ;
- `./wikidebia upgrade` : mise à niveau des composants depuis un ZIP complet unique de préférence ;
- `./wikidebia doctor` : diagnostic local ; ajouter `--check-api` pour tester
  explicitement les API française et anglaise avec `x-wikidebia-access`, et
  `--check-auth` pour authentifier les deux comptes d’écriture sans modifier le wiki.
  Ce diagnostic est facultatif : le workflow vérifie les accès au moment des opérations distantes, sans exiger de reçu pour les étapes locales.

Sur le serveur Debian, les secrets Pywikibot résident dans `private/pywikibot/`.
Dans un environnement Codex géré, ils sont injectés sous forme de variables
`WIKIDEBIA_FR_BOT_USERNAME`, `WIKIDEBIA_FR_BOT_PASSWORD`,
`WIKIDEBIA_EN_BOT_USERNAME` et `WIKIDEBIA_EN_BOT_PASSWORD` ; les outils les
lisent directement en mémoire et il ne faut pas se connecter au serveur pour les
retrouver. L’accès aux API protégées par Cloudflare utilise
`WIKIDEBIA_API_TOKEN`, automatiquement transmis sous l’en-tête
`x-wikidebia-access`. Seuls les noms des variables sont documentés : leurs
valeurs ne doivent jamais entrer dans le dépôt ou les journaux. Voir aussi
[`AGENTS.md`](AGENTS.md).

Les commandes opérationnelles (`publish`, `update`, `tag-translated-fr` et les
actions de graphe) acceptent ces identifiants gérés sans exiger
`private/pywikibot/user-config.py`. En mode géré, le jeton d’accès API et la
paire BotPassword de chaque langue réellement concernée doivent être complets ;
une configuration partielle est refusée avant toute écriture distante. La
configuration locale continue de prévaloir sur le serveur Debian.

Les corpus, plans, reçus, états, journaux et archives ne sont pas versionnés.

Pour mettre à jour automatiquement une installation Debian après fusion sur GitHub,
voir [le déploiement depuis Codex Web](deploy/README.md).

Pour publier des corrections françaises explicitement demandées depuis Codex,
sans SSH, voir [le relais de publication Debian](deploy/README_PUBLICATION_FR.md).

La correction de pages existantes préserve leurs résumés d’arguments : ne pas en
ajouter, réécrire ou retirer sans demande utilisateur spécifique. Les permissions
par page et les commentaires d’édition calculés à partir du contenu sont décrits
dans [le périmètre éditorial du relais](deploy/README_PUBLICATION_FR.md#périmètre-des-résumés-et-commentaires-dédition).

Les citations existantes, leurs attributions et leurs références doivent également
être conservées. Une source introuvable, ancienne ou non vérifiée ne permet pas de
supprimer une citation ni de la remplacer par une paraphrase. Signaler le problème
à l’utilisateur et obtenir une demande spécifique avant toute suppression ou
réécriture, y compris pour un doublon.

## Mise à niveau par bundle unique

Vider les anciens ZIP de `updates/`, y déposer uniquement le bundle complet reçu, puis lancer `./wikidebia upgrade`. Le bundle contient les trois composants et le gestionnaire les extrait automatiquement.

Installer uniquement des archives issues d'une source de confiance. La commande vérifie l'inventaire, les empreintes, les reçus présents, les versions compatibles et la concordance des normes, puis sauvegarde les composants précédents. Elle ne relance pas les suites de développement déjà exécutées en CI. Pour un diagnostic approfondi et une réexécution des tests avant installation, utiliser `./wikidebia upgrade --full-tests`.
- En cas de validation bloquée, `outgoing/<debate_id>_<rapport>_diagnostic.zip` contient automatiquement la liste exhaustive des erreurs et le contexte minimal à transmettre à ChatGPT.

## Créer un débat avec un contexte ciblé

`./wikidebia creation-context --stage graphe` prépare les extraits normatifs
exacts utiles à cette étape, sans traduction ni publication. Pour un lot d'un
corpus nouveau : `./wikidebia creation-context --stage arguments-fr --corpus
corpus/<id> --batch-id FR-A-001`. Les dépendances et la vue globale du graphe
sont conservées ; aucun argument n'est automatiquement déclaré terminé. Voir
[le guide et les limites de reprise](kit/GUIDE_CREATION_CONTEXT.md).

## Mesurer les effets de la reutilisation documentaire

`./wikidebia creation-measure --pair outgoing/<sans>.zip outgoing/<avec>.zip`
compare deux paquets prepares sur le meme snapshot, avec et sans la bibliotheque
documentaire privee. Il mesure les octets ajoutes ou retranches et la
deduplication des notices proposees, **sans les confondre avec des tokens ou
credits factures**. Voir [le protocole de mesure](kit/GUIDE_CREATION_MEASURE.md).
