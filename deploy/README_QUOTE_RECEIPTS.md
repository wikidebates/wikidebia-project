# Raccordement privé de la campagne de citations à Codex

Ce relais documentaire ne publie rien sur les wikis. Il est distinct du déployeur et du relais de publication. Le serveur de campagne conserve la base SQLite d'origine; seuls les reçus déjà enregistrés sont exportés par le résolveur épinglé. Aucun reçu ne doit être committé dans un dépôt, même privé. La confidentialité du transport exige HTTPS; l'authentification utilise une clé dédiée à cette seule fonction. Le serveur écoute uniquement sur 127.0.0.1.

## Activation unique (administrateur du serveur de campagne)

Après fusion et récupération du code, identifier le répertoire **réel** contenant works.sqlite3 et le checkout du résolveur contenant le commit épinglé par le kit. Le lanceur historique de la campagne MIA utilise par défaut $HOME/.local/share/wikidebia-mia avec state/, resolver/ et venv/ : vérifier que ce sont bien les chemins effectifs de la campagne actuelle. Ne pas créer de base de campagne de remplacement. Utiliser l'interpréteur Python de la campagne, avec les dépendances du résolveur et du kit disponibles. Préparer, hors Git, un fichier privé (permissions 0600, dossier 0700) contenant une clé hexadécimale aléatoire de 32 octets. Par exemple, une seule fois, en remplaçant le chemin par un chemin privé existant et en refusant d'écraser une clé existante :

    umask 077
    ( set -C; python -c 'import secrets; print(secrets.token_hex(32))' > /CHEMIN_PRIVE/quote-receipts.key )

Transmettre cette clé directement au gestionnaire de secrets Codex par un canal privé. Ne jamais la copier dans le chat, une issue, un commit, une commande avec la valeur en clair, les paramètres d'une URL ou les journaux.

Sous le compte propriétaire de la campagne, lancer le service (chemins à adapter, pas de sudo, pas de nouvelle base) :

    /CHEMIN_VENV/bin/python /CHEMIN_PROJET/kit/scripts/wikidebia_quote_receipt_relay.py \
      --project-root /CHEMIN_PROJET \
      --resolver-root /CHEMIN_RESOLVEUR \
      --state /CHEMIN_ETAT_CAMPAGNE \
      --key-file /CHEMIN_PRIVE/quote-receipts.key

Le démarrage vérifie l'export réel, le commit épinglé, les droits sur l'état et les dépendances. Installer ce processus comme service utilisateur persistant avec la commande exacte ci-dessus, Restart=on-failure, UMask=0077; le port local par défaut est 8769. Ne pas ouvrir ce port sur Internet. Si le verrou de campagne est temporairement pris, une requête reçoit 503; reprendre plus tard, sans vider la base.

Configurer ensuite le reverse proxy HTTPS existant pour **un seul chemin** externe dédié, redirigé vers http://127.0.0.1:8769/receipts. Transmettre Authorization et X-Wikidebia-Receipt-Nonce au service, ainsi que les en-têtes de réponse et Content-Length sans les modifier. Désactiver cache, compression, redirections, journalisation des en-têtes sensibles et du corps pour cette route; ne jamais servir de fichier de campagne depuis la racine web. Le délai du proxy doit être compatible avec la limite de 90 secondes du producteur. Une requête sans authentification doit renvoyer 403 et un corps vide. Adapter cette configuration au serveur web réellement utilisé; le kit ne modifie pas nginx, Apache, Cloudflare ou les pare-feu à l'aveugle.

Le jeton d'authentification transmis est dérivé de la clé dédiée; la réponse est authentifiée séparément par HMAC-SHA-256 sur le contenu, son empreinte et un nonce frais du client. Le HTTPS validé, l'absence de redirections et l'isolation des chemins restent nécessaires. Le relais n'écoute pas en public et ne reçoit aucune instruction de recherche, traduction ou publication.

## Configuration unique de Codex

Ajouter au gestionnaire d'environnement :

- WIKIDEBIA_QUOTE_RESOLVER_ROOT : chemin local du checkout contenant le commit épinglé, avec les dépendances installées;
- WIKIDEBIA_QUOTE_RECEIPTS_URL : URL HTTPS exacte du chemin dédié;
- WIKIDEBIA_QUOTE_RECEIPTS_KEY : clé privée créée précédemment (secret géré).

Pour le script d'installation de l'environnement Codex, depuis la racine du projet, créer une fois le checkout avec le pin du kit et ses dépendances (ne pas écraser un checkout existant) :

    git clone https://github.com/wikinuma/wikidebia-quote-resolver.git .state/quote-resolver-code
    git -C .state/quote-resolver-code checkout --detach 488f05ac1d787a4abd9d9630b3b25eb75648eb53
    python -m pip install -r .state/quote-resolver-code/requirements-navigation.txt

Configurer alors WIKIDEBIA_QUOTE_RESOLVER_ROOT vers ce checkout (chemin absolu dans l'environnement si le répertoire de travail varie). Le pin doit rester celui de wikidebia_quote_index_collect.py lors de toute mise à jour. Le checkout du résolveur n'est pas téléchargé par le kit. Le cache local est créé si nécessaire; un nouvel environnement Cloud importe de nouveau les reçus depuis la base réelle. Un environnement persistant ajoute les reçus de façon idempotente. Le serveur exporte l'état actuel à chaque consultation, sans timer supplémentaire, sans déposer d'export dans Git et sans intervention à chaque nouveau reçu. Ce service doit être activé explicitement; le code seul ne prouve pas sa disponibilité.

## Recette sur un vrai Work (aucune publication)

Sur un débat avec citations MIA et source française verrouillée, lancer la préparation avec WIKIDEBIA_QUOTE_RESOLVER_MODE=prepared :

    python kit/scripts/wikidebia_quote_auto.py DEBAT --work-id WORK

Vérifier dans le bilan privé le nombre de reçus importés et les états des occurrences, notamment reviewed_receipt_rights_unreviewed / retry_documentary / insufficient_evidence selon le contrat du handoff. Le mode prepared doit donner retrieval_requests=0. Vérifier que le bilan représente le Work entier et qu'il n'autorise aucune publication. Une absence de reçu ne prouve pas une absence de traduction publiée. Le rapport de la campagne peut comporter plus de correspondances potentielles que de reçus réellement exploitables; ne pas confondre les compteurs. Refaire l'essai après un nouvel ajout au registre pour confirmer la synchronisation, sans relancer la campagne ni transmettre de texte au chat.

Si le test réussit, le mode integrated (par défaut) ne lance la recherche que sur les absences explicites du premier passage. La sélection et la revue des droits restent séparées. Un service inaccessible ou une réponse altérée doit bloquer avant le lookup; ne pas réutiliser silencieusement un export périmé. La procédure ne nécessite aucun accès SSH depuis Codex, mais elle exige une configuration initiale du serveur et des secrets par son administrateur.
