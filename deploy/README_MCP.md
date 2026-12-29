# Accès MCP générique à Wikidéb’IA sur Debian

Cette interface ne remplace ni le kit Python, ni Pywikibot, ni les procédures
de publication. Le collecteur MCP existant appelle le kit installé sous le
compte propriétaire `webmaster`. Aucun identifiant Pywikibot, token, fichier
privé ou compte root ne doit être transmis à ChatGPT.

## Une autorisation durable

Le service MCP doit accorder une seule capacité fonctionnelle
`wikidebates:wikidebia:operate`, qui couvre le travail éditorial local et
les commandes Pywikibot exposées par la CLI du kit sur FR/EN.
Elle est distincte de l'autorisation de diagnostic et de l'administration
GitHub. Ajouter une commande métier au catalogue d'une livraison revue ne
nécessite ni nouveau scope OAuth, ni nouvelle installation du connecteur.

Cette capacité est une autorisation technique durable, pas une autorisation
de publier n'importe quel contenu : les demandes éditoriales et contrôles
de publication du kit restent applicables. Ne pas introduire de reçus,
certificats ou confirmations supplémentaires propres à MCP.

## Invocation locale par le collecteur existant

Le collecteur authentifie le demandeur, contrôle le scope, puis transmet
un objet JSON sur stdin à cette commande fixe, sans shell intermédiaire,
depuis le compte propriétaire du checkout :

    /home/users/webmaster/files/Wikidéb'IA/.venv/bin/python /home/users/webmaster/files/Wikidéb'IA/deploy/mcp_kit.py

Les deux chemins doivent être des arguments littéraux distincts ; l'espace
ou l'apostrophe dans le nom du dossier ne doit jamais être interprété par
un shell. Le programme déduit la racine de son propre emplacement.
Il utilise le même environnement Python et le même point d'entrée
`kit/scripts/wikidebia_manage.py` que `./wikidebia`, sans déclencher
une réinstallation des dépendances en cours de travail.

Exemples de requêtes (sans écriture distante) :

    {"operation":"catalog"}
    {"operation":"command.help","command":"graph-extract"}
    {"operation":"command.run","argv":["doctor","--check-api","--check-auth"]}
    {"operation":"command.run","argv":["resume"]}
    {"operation":"command.run","argv":["graph-extract","TITRE DU DÉBAT","--lang","fr"]}
    {"operation":"file.list","path":"outgoing"}
    {"operation":"file.read","path":"outgoing/exemple.json","offset":0}
    {"operation":"file.put","path":"incoming/exemple.json","content_text":"{}"}

Le résultat local est une enveloppe JSON `{"ok":true,"result":...}` ou
`{"ok":false,"error":...}`. Pour `command.run`, le résultat contient
le code de retour du kit et les sorties standard/erreur bornées à 128 Kio
chacune, avec indication explicite de troncature. Le code de retour
non nul du kit n'est pas un succès éditorial.

Les données sont accessibles par chemins de travail relatifs, sans accès
aux identifiants, fichiers de configuration, code source ou répertoire
Git. Les lectures de fichiers sont paginées (64 Kio par appel) ; la première
lecture renvoie l'empreinte du contenu. L'écriture d'un fichier existant
demande son empreinte précédente pour éviter un écrasement accidentel.
Le transfert en une requête est limité à 8 Mio ; le raccordement MCP pourra
ajouter un transfert en flux pour les archives plus volumineuses, sans
nouveau scope. Les fichiers d'état ou de réception ne doivent pas être
fabriqués ou modifiés pour déclarer une étape acquise.

Les commandes et l'accès aux fichiers coopèrent avec le verrou de
déploiement et du relais existant. L'adaptateur n'introduit pas de durée
maximale pour une commande du kit. Le collecteur doit conserver son
mécanisme de tâches asynchrones et de consultation du statut, et distinguer
une interruption d'une fin de commande. Il ne faut pas réexécuter une
publication parce qu'une réponse est arrivée tardivement : reprendre par
la commande de statut/reprise prévue par le kit.

## Outils MCP à raccorder

Le service et son collecteur ne sont pas dans ce dépôt. Réutiliser leur
authentification OAuth et leur file de tâches existantes, en ajoutant :

- `wikidebia_discover` : opération catalog ou command.help ;
- `wikidebia_execute` : soumettre command.run, renvoyer un identifiant
  de tâche et conserver le résultat réel ;
- `wikidebia_process` : statut/résultat d'une tâche, pagination si besoin ;
- `wikidebia_files` : file.list, file.read et file.put.

Toutes ces opérations utilisent le même scope. Le service doit contrôler
la propriété des tâches et des résultats, fixer lui-même l'installation
appelée et ne pas accepter de commande shell, code Python arbitraire,
variable d'environnement, racine ou endpoint distant fournis par le client.
Le catalogue éditorial peut évoluer avec les releases du kit : les
commandes nouvelles sont examinées en même temps que leur contrat
d'arguments, sans nouvelle autorisation OAuth. Les opérations Git,
la sélection d'une version à déployer, la mise à niveau du programme et
l'administration générique du serveur ne passent pas par cette interface.
L'unique exception d'exploitation est `deployment-mailbox-wake` : cette
commande n'accepte **aucun argument de cible**, vérifie les empreintes exactes
du worker de déploiement Farm déjà installé et de son ordonnanceur, rétablit
uniquement leur entrée cron dédiée puis exécute une passe du worker. La cible,
la PR et les révisions restent exclusivement celles de la requête GitHub
data-only ; le worker indépendant refait ses contrôles de protection, CI,
pins et état local avant toute mutation. Cette commande ne constitue donc ni
un shell distant, ni un sélecteur de release, ni un contournement du protocole
de déploiement.
Il ne s'agit pas d'un bac à sable pour du code ou des archives de provenance
non fiable : exécuter uniquement le kit revu, déployé par le circuit Git
existant, sur les données du propriétaire.

## Validation et activation

Les tests hors réseau sont dans `deploy/tests/test_mcp_kit.py`.
Le déploiement Debian normal récupère les fichiers après fusion et
validation du projet. Cela ne modifie **pas** le service MCP en place :
le raccordement et l'ajout du scope doivent être livrés dans son propre
code source, puis l'autorisation accordée par le propriétaire dans ChatGPT.

Vérifier alors catalog, command.help, doctor (sans publication), resume,
un aller-retour d'un fichier de brouillon, puis une lecture Pywikibot.
Ne publier une page qu'après une demande éditoriale réelle et les contrôles
prévus par le kit. L'adaptateur n'accorde aucun droit à lui seul.

## Scripts opérationnels directs

Le catalogue distingue les entrées `cli` et `script`. Pour déclarer un script direct, exposer son propre `build_parser()` et l'ajouter au registre `DIRECT_COMMANDS` de `deploy/mcp_kit.py`. Le kit valide les arguments avec le parseur original et injecte le chemin du projet, qui ne peut pas être redéfini. Les entrées directes comprennent `public-visibility`, `quote-index-stage`, `quote-auto`, `quote-bridge`, `quote-duplicates`, `published-quote-review` et `published-quote-selection`. Les scripts de résolution nécessitant un exécutable ou une racine de résolveur choisis par le client ne sont pas exposés ; employer `quote-auto` avec la configuration locale de confiance. Les revues et sélections passent par les preuves et contrôles déjà prévus par le kit. Aucune commande de gestion Git, de mise à niveau ou de développement n’est ajoutée au catalogue éditorial. Aucun chemin de script n'est accepté du client et aucun nouveau scope OAuth n'est nécessaire.

## Réconciliation bornée de la boîte de déploiement

`deployment-mailbox-reconcile` est une exception d'infrastructure volontairement
étroite au catalogue éditorial. Elle n'accepte **aucun argument de release, SHA,
chemin, commande ou action** du client. Elle est utilisable seulement lorsque le
reçu local terminal est exactement `blocked/updater_not_complete`, qu'aucun
`pending.json` n'existe et que le worker privé installé expose déjà son mode
`--reconcile-blocked`. Les révisions Farm/Core sont observées localement puis
transmises littéralement à ce mode fixe. Le worker refait ses propres contrôles
d'ascendance, de pins, de propreté, de verrou et du reçu original.

Cette commande **ne lance pas le déploiement** et n'altère ni le reçu original ni
son journal. Elle permet seulement d'enregistrer la supersession requise par la
protection anti-rejeu. La demande data-only distincte reste ensuite l'unique
autorisation de déploiement et le worker de boîte aux lettres conserve l'ensemble
de ses vérifications. Aucun shell générique ou exécutable choisi par le client
n'est exposé.

## Sorties progressives et transferts reprenables

Le mode `--stream` conserve le protocole JSON historique pour les appels sans ce drapeau. Avec lui, le kit émet des événements NDJSON de sortie puis une enveloppe finale. Le filtrage est effectué sur des lignes complètes, avant publication ; les valeurs d'identification connues restent en mémoire locale et les lignes susceptibles de contenir des identifiants sont masquées. Si la configuration locale est dynamique ou non analysable statiquement, la sortie brute est retenue et remplacée par des compteurs d'octets. Les résultats restent bornés et le code de retour est conservé. Aucune durée maximale ne s'applique aux commandes.

Les opérations `file.upload.begin`, `file.upload.append`, `file.upload.status`, `file.upload.commit` et `file.upload.abort` permettent d'envoyer une archive jusqu'à 1 Gio par segments de 512 Kio maximum. Choisir un identifiant hexadécimal stable de 32 caractères ; déclarer le chemin éditorial, la taille et le SHA-256 final. Chaque segment a un offset explicite. Un segment identique est reprenable sans réécriture, y compris si un préfixe a déjà été persisté. Les octets temporaires sont privés et ne deviennent visibles dans le répertoire éditorial qu'après vérification de la taille, du SHA-256 et de la précondition du fichier cible. Les opérations utilisent le verrou existant du kit ; une archive transférée n'est jamais publiée automatiquement. Les limites de taille sont indépendantes de la durée des traitements.

Pour le téléchargement, `file.read` renvoie également une version opaque fondée sur l'identité et les métadonnées du fichier ouvert. Réutiliser cette version avec `next_offset` pour refuser une modification concurrente. Le premier segment donne le SHA-256 complet ; vérifier l'empreinte après reconstitution de l'archive.

Les commandes de lecture et revue ciblées `translation-request`, `translation-link-review` et `translation-insertion-review` sont des entrées CLI explicites. Elles ne déclenchent ni traduction, ni publication. Pour éviter la troncature des observations, utiliser `--output outgoing/nouveau-fichier.json`, puis `file.read`. L'adaptateur refuse tout autre répertoire de sortie et les fichiers existants ne sont pas écrasés par le kit. Aucun nouveau scope.


## Traduction sélective et demandes autonomes

La traduction intégrale reste le comportement de `workflow` sans option. La sélection exige `workflow --review-relevance` ou une demande explicite de périmètre ; aucune migration implicite des Works. Le catalogue installé expose en plus :

| Commande CLI | Rôle |
|---|---|
| `corpus-workspace-translation-relevance` | Contexte, revue, scellement et révision différentielle du périmètre |
| `corpus-workspace-remote-compare-selection` | Comparaison en lecture seule de l'aperçu exact |
| `corpus-workspace-occurrence-insertion` | Revue et paquet d'insertion ; préflight puis publication exacte confirmée |
| `translation-continue` | Raccordement à un Work normalisé ou actualisation de la demande d'insertion |
| `translation-direct-source` | Source scellée, brouillon et reprise de préparation des citations |
| `translation-direct-review` | Revue finalisée, convergence, rendu, validation indépendante et sélection de preuves |
| `translation-direct-publish` | Préflight exact, confirmation et reprise EN puis FR |
| `translation-link-publication` | Préflight puis ajout strict de liens FR confirmés |
| `translation-insertion-publication` | Préflight puis insertion additive EN confirmée |

Appeler `wikidebia_discover` pour l'aide installée ; `wikidebia_execute` reçoit un tableau littéral, sans shell, et un identifiant de requête stable. Pour les résultats volumineux utiliser `--output outgoing/nouveau.json`, si disponible, et `wikidebia_files`. La reprise n'est jamais un nouveau consentement : conserver le même Work/dossier, le reçu et la confirmation applicable. Écriture wiki uniquement sur demande éditoriale réelle et confirmation exacte du préflight, jamais pour un test.

Les dossiers `.state/direct-translation`, `.state/direct-link-publication` et `.state/direct-insertion-publication` sont consultables via le mécanisme de fichiers (hors configuration privée, journaux et liens symboliques). Dans un dossier autonome existant identifié par son SHA-256, seuls `reviews/en/translation_review.json` et `data/sources_en_working.json` sont modifiables avec l'empreinte actuelle. Les verrous, sources scellées, rendus, plans et reçus ne sont pas modifiables par transfert. La sélection explicite d'une preuve de citation autonome accepte uniquement une preuve JSON produite par le kit, sous le répertoire `audits/quote-resolver/published-quotes/evidence/` du même dossier SHA-256 ; ses empreintes et ses permissions restent vérifiées par le kit. Le suivi des preuves se fait dans le kit, avec ses contrôles de révision et son validateur indépendant. Les entrées `--collect-quote-index configured` et `--refresh-quote-index configured` utilisent uniquement la racine du résolveur de confiance configurée sur le serveur ; aucun chemin de programme fourni par le client.

Voir les [guides de pertinence](../kit/GUIDE_TRANSLATION_RELEVANCE.md) et [de traduction autonome](../kit/GUIDE_DIRECT_TRANSLATION.md). Le scope technique existant n'est ni élargi ni assimilé à une approbation éditoriale.
