# Reprise globale après interruption

Pour retrouver le seul Work actif sans mémoriser son débat, son identifiant ou
la dernière commande exécutée :

```text
./wikidebia resume
```

La commande examine les workflows d’orchestration encore antérieurs au
workspace, puis les workspaces locaux dès qu’ils existent, vérifie leurs preuves
et retourne l’action et la commande suivantes. Un workflow interrompu pendant
l’extraction, l’initialisation du corpus ou la préparation de la revue du graphe
est donc retrouvé avec le seul `debate_id`; il n’est plus nécessaire de recréer
un Work pour le rendre visible. Lorsqu’un `workspace.json` canonique existe, son
état plus précis devient automatiquement la source autoritative et le workflow
pré-workspace n’est pas compté une seconde fois. Pendant une traduction en cours,
une capsule de traduction valide et rattachée à la revue courante est plus
précise que le statut général : elle peut ainsi pointer directement vers le
correctif à éditer ou la commande d’application exacte. Dès que la revue est
finalisée ou appliquée, une ancienne capsule ne peut plus réouvrir le brouillon.
Pour un Work orchestré, reprendre le workflow courant à partir des checkpoints
de traduction, de rendu et de release déjà enregistrés, plutôt que d'engager
le parcours autonome de comparaison. L'absence d'une revue de convergence
distincte n'empêche pas l'application d'une revue anglaise finalisée : les
constats sémantiques connus restent contrôlés lors de l'application.

Une tentative de publication progressive encore ouverte dans le workflow
du Work sélectionné est prioritaire sur la capsule de traduction. La commande
proposée est `workflow-publish`, qui réutilise l'autorisation existante et
ses contrôles. Une clôture finale admissible sans modification utilise
également cette commande sans nouvelle confirmation.

Le workspace reste autoritatif après sa création, mais une revue française déjà
empaquetée demeure un handoff du workflow. Si son type correspond encore au
statut du workspace et si le ZIP porte exactement le SHA-256 enregistré,
`resume` restitue son chemin et `review-import`. Si le ZIP manque ou a changé,
la commande propose de reprendre l’orchestrateur afin de le reconstruire. Un
ancien handoff français ne peut pas ramener en arrière un workspace déjà passé
à la traduction, à la comparaison distante ou à la publication.

La découverte elle-même reste sans accès distant. Les champs
`next_remote_read_possible` et `next_remote_write_possible` décrivent en revanche
la commande proposée : ils signalent notamment qu’un `review-import` de graphe
peut franchir ensuite le checkpoint de publication française.
Lorsqu’une comparaison distante signée de portée `all` ne contient que des
`skip`, `resume` propose directement la clôture locale liée au SHA-256 du plan.
Cette commande ne relit pas le wiki et ne demande aucune revue vide.

Si plusieurs Works sont actifs, aucune sélection implicite n’est faite. La
sortie fournit pour chacun une commande de reprise explicite :

```text
./wikidebia resume --debate-id <debate_id> --work-id <work_id>
```

La reprise ordinaire est en lecture seule : avec les identifiants connus,
elle ne contrôle que les Works correspondants. Elle ne relit pas le journal
historique ni ne reconstruit `.state/resume/registry.json`. Un registre absent,
altéré ou inaccessible n'empêche pas la reprise.

Le registre signé et les événements de `.state/resume/events/` restent
disponibles pour l'export complet avec `--machine-readable`. Les anciens
événements ne sont ni supprimés ni modifiés.

Cette commande n’accède pas aux wikis, ne publie rien et ne copie aucun secret.

### Si le Work actif n'est plus disponible

Avec `--debate-id` (et `--work-id` si connu), en l'absence d'une sélection
active, la reprise distingue un Work terminal d'un Work local introuvable
ou inexploitable. Elle cherche d'abord les pointeurs des checkpoints
portables existants sous `.state/resume-checkpoints/`. Elle propose la
commande de restauration avec l'identité attendue ; le contrôle de l'archive
et l'installation restent confiés au mécanisme de restauration existant.
Le simple repérage d'une archive ne prouve ni son intégrité ni son actualité.

Si aucun checkpoint portable n'est repéré, elle signale le répertoire
`continuity/<debate_id>/latest/` lorsqu'il existe et propose
`continuity-sync <debate_id> --restore` avec l'identité demandée. La restauration
utilise les fichiers disponibles, sans rejouer toute la chaîne des anciennes
publications et sans remplacer un état local divergent. Un snapshot incomplet
reste une source éventuelle de données, non une preuve de reprise intégrale.

Pour une sauvegarde privée hors du dépôt, utiliser le même parcours avec
`--snapshot-root /stockage-prive/WORK/latest`. Le guide d'orchestration décrit
l'option facultative `--save` de la même commande. Le stockage externe doit
être réellement accessible dans le nouvel environnement.

Sans copie locale exploitable, la reprise indique le parcours de reconstruction
avec `./wikidebia workflow "TITRE DU DÉBAT" --edit` lorsqu'une nouvelle
intervention est explicitement demandée. Utiliser `--edit fr` pour une
correction française seule. Un ancien Work terminal n'est pas réexécuté.
Utiliser `--edit` ou `--edit both` pour une correction bilingue :
le Work reprend les checkpoints français, puis traite les corrections
anglaises différentielles et les traductions manquantes dans les
parcours existants. Un débat anglais déjà publié n'est pas retraduit
pour insérer de nouveaux arguments.
Utiliser `--edit en` pour une correction anglaise seule. Après import,
ce parcours possède une revue différentielle et un build bilingue plutôt
qu'un workspace français ; la découverte et la sauvegarde privée
reconnaissent ces fichiers.
L'extraction du graphe depuis les pages publiques est en lecture seule ;
elle ne constitue pas encore une autorisation de modification.

Un Work terminal ne doit pas être ramené à un ancien brouillon par la
restauration automatique d'un checkpoint. Une nouvelle demande éditoriale
peut viser des pages déjà publiées. L'état local ne permet pas de déduire
l'état de la connexion GitHub, du serveur Cloud ou des API wiki. Ne pas
répéter des demandes de reconnexion sur ce seul constat.

Après une publication finale, le workflow et son reçu signé ne masquent plus un
workspace resté à `release_ready`. La reprise propose alors la réconciliation locale :

```sh
./wikidebia corpus-workspace-reconcile-publication <debate_id> --work-id <WORK_ID>
```

La commande vérifie le workflow, la baseline, le reçu final, `release-copy` et le
corpus actif installé. Elle écrit un reçu local signé puis place le workspace dans
l’état terminal `published`, sans accès distant. Une coupure entre ces deux écritures
reprend le même reçu de façon idempotente.

## Sortie concise pour Codex Cloud

`./wikidebia resume` affiche par défaut le débat, le Work, l’état et la
prochaine commande, sans recopier l’intégralité du registre signé dans le
contexte de l’agent. Les filtres `--debate-id` et `--work-id` restent
inchangés. Pour une intégration qui a besoin du résultat structuré complet :

```sh
./wikidebia resume --machine-readable
```

Le mode structuré conserve le contrat historique : reconstruction du registre
global, même avec un filtre, et journalisation des nouveaux états. Pour une
reprise ordinaire, préférer la sortie concise. Les preuves du Work sélectionné
et les autorisations d'écriture distante sont contrôlées de la même façon.
Aucun gain de crédits Codex n’est inféré sans observation réelle du fournisseur.
