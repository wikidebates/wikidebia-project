# Registre des citations : transfert statique chiffré (recommandé)

Le serveur de campagne conserve sa base privée. Le kit exporte uniquement les reçus canoniques du résolveur épinglé, puis les chiffre avec AES-256-GCM et HKDF-SHA-256 (clé dédiée aléatoire de 32 octets, nonce aléatoire par export). Aucun texte de citation, SQLite, clé ou export en clair n'est placé sur le web ou dans Git. La date et la taille du ciphertext sont publiques. La clé doit rester privée; les anciennes copies téléchargées ne peuvent pas être rappelées en cas de fuite ultérieure de la clé. L'intégrité et la date de production sont authentifiées. Le client refuse les copies âgées de plus de 30 minutes ou datées de plus d'une minute dans le futur; un rejeu dans cette fenêtre reste possible. Aucune publication wiki.

## Une seule installation sur Debian

Après déploiement du commit validé, sous le compte propriétaire de la campagne, identifier le DocumentRoot **existant** du vhost HTTPS fr.wikidebates.org (sans modifier KeyHelp). Utiliser le répertoire effectivement servi, accessible en écriture à ce compte, jamais la racine d'un dépôt, le dossier de campagne ou un répertoire de secrets. Le script refuse les chevauchements et les fichiers cibles étrangers. Les valeurs ci-dessous reprennent les chemins par défaut de la campagne historique; vérifier leur concordance avec le serveur. L'URL publique finale doit servir le fichier chiffré comme un fichier statique, sans redirection ni réécriture vers MediaWiki.

    cd "$HOME/files/Wikidéb'IA"
    "$HOME/.local/share/wikidebia-mia/venv/bin/python" -m pip install -r kit/requirements-quote-receipts.txt
    bash deploy/install-quote-snapshot.sh /DOCUMENTROOT/EXISTANT

Le script utilise la clé privée déjà créée, ou en crée une en mode 0600 si elle est absente, vérifie l'export et écrit un premier fichier chiffré. Il installe ensuite un timer utilisateur toutes les cinq minutes. Le timer n'est ni un serveur web ni le déployeur existant. Il n'ouvre aucun port et ne modifie aucune directive Apache ou Cloudflare. Le relais historique peut être arrêté séparément avec `systemctl --user disable --now wikidebia-quote-receipts.service`. Le timer doit être explicitement activé; la fusion Git ne rend aucun registre public.

Si un autre outil possède le verrou de la campagne ou si l'export échoue, le fichier précédent reste intact. Si les échecs durent plus de 30 minutes, le client bloque. Les requêtes de lecture HTTPS utilisent un paramètre aléatoire sans secret pour éviter les caches usuels; un cache mal configuré ne peut pas faire accepter un fichier au-delà de la limite authentifiée. L'échec ne déclenche pas une recherche documentaire de remplacement.

Vérifier l'accès depuis le serveur sans afficher la clé :

    cd "$HOME/files/Wikidéb'IA"
    (
      export WIKIDEBIA_QUOTE_RECEIPTS_KEY="$(cat "$HOME/.local/share/wikidebia-mia/quote-receipts.key")"
      "$HOME/.local/share/wikidebia-mia/venv/bin/python" -B kit/scripts/wikidebia_quote_receipt_snapshot.py check
    )

Le résumé ne contient que des compteurs et une empreinte. Si l'accès échoue, contrôler que le vhost sert bien ce fichier et que le timer a réussi; ne pas ouvrir de nouveau port ou désactiver TLS.

## Configuration Codex

Exécuter dans le script de setup existant (dépendances déjà installées si présentes) :

    bash deploy/setup-quote-resolver.sh

Configurer la clé privée dédiée en variable gérée utilisable à l'exécution, `WIKIDEBIA_QUOTE_RECEIPTS_KEY`. Elle est accessible aux programmes autorisés de cet environnement; ne pas l'imprimer ni l'enregistrer dans Git. Si l'environnement ne peut pas fournir une clé à l'exécution, utiliser le transfert local privé déjà disponible plutôt que de contourner les protections du fournisseur. Supprimer une ancienne configuration de l'URL du relais dynamique si elle n'est plus utilisée. Pas besoin d'autre variable : le kit connaît l'URL et le chemin du checkout par défaut. Le réseau de l'environnement doit permettre les accès HTTPS documentaires autorisés. Les autres paramètres et secrets wiki restent inchangés.

Lancer dans Codex `python kit/scripts/wikidebia_quote_receipt_snapshot.py sync` (téléchargement, vérification et import sans Work ni recherche), puis un vrai Work sans publication, en mode `WIKIDEBIA_QUOTE_RESOLVER_MODE=prepared`. Vérifier la disponibilité des reçus, leur import et leurs revalidations; retrieval_requests doit rester à zéro. Le mode normal recherche uniquement les absences explicites du registre. Aucune économie de quota n'est déclarée sans mesure.

## Arrêt ou rotation de clé

Arrêter le timer utilisateur `wikidebia-quote-snapshot.timer` puis son service si nécessaire. Le fichier web reste chiffré et sera refusé après expiration. Pour retirer la distribution, supprimer uniquement le fichier `wikidebia-quote-receipts.enc` du DocumentRoot confirmé. Ne jamais supprimer la base. Une rotation de clé nécessite de retirer l'ancien ciphertext et de reconfigurer la clé des clients; elle ne retire pas les copies historiques déjà téléchargées.

---

## Ancien relais dynamique (compatibilité, pas nécessaire pour la nouvelle installation)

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

## Préparation du format enrichi v2 (non activé)

Le client accepte le même fichier AES-GCM contenant une enveloppe v1 ou v2 ;
aucune nouvelle clé, URL, base ou service n'est requis. L'option
`publish --include-attestations` est destinée à la migration coordonnée
avec un résolveur et des clients compatibles. Elle ne doit pas être ajoutée
au timer actuellement installé. Le pin de production reste inchangé et
le test de bout en bout utilise un producteur expérimental dans un processus
isolé. Le producteur refuse de remplacer un fichier v2 par un v1 involontaire.
Le relais HTTPS historique reste v1. Les droits et la sélection des citations
ne sont pas décidés par le transfert. Ne transférer les attestations privées
que si leur conservation et leur transmission sont autorisées ; aucune note
ne doit contenir de secret ou de texte de citation.

## Préparation du format V3 avec fragments autorisés (non activé)

Le client candidat accepte également le format V3 sur le même instantané
AES-GCM. Ne pas modifier le timer existant tant que le résolveur et tous
les clients n'ont pas été mis à jour. L'option producteur
`publish --include-retained-passages` inclut les attestations V2 et
seulement les fragments pour lesquels la conservation durable et le
transfert chiffré sont explicitement autorisés. Le producteur refuse de
rétrograder accidentellement un instantané V3 ; le relais HTTPS historique
ne sert pas V3. Ne jamais déposer le JSON déchiffré dans le document root,
Git, un ZIP de revue ou des logs. La permission de transférer doit être
établie pour les environnements privés concernés ; le chiffrement ne
constitue pas cette permission. La révocation logique dans les registres
et le remplacement de l'instantané ne garantissent pas l'effacement de
toutes les anciennes copies et sauvegardes. Le format de production, le
pin et la configuration existants restent inchangés.
