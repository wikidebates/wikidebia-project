# Registre des citations : transfert statique chiffré (recommandé)

Le serveur de campagne conserve sa base privée. Le kit exporte uniquement les reçus canoniques du résolveur épinglé, puis les chiffre avec AES-256-GCM et HKDF-SHA-256 (clé dédiée aléatoire de 32 octets, nonce aléatoire par export). Aucun texte de citation en clair, SQLite, clé ou export déchiffré n'est placé sur le web ou dans Git. La date et la taille du ciphertext sont publiques. La clé doit rester privée; les anciennes copies téléchargées ne peuvent pas être rappelées en cas de fuite ultérieure de la clé. L'intégrité et la date de production sont authentifiées. Le client refuse les dates de plus d'une minute dans le futur. La préparation et les nouvelles écritures anglaises utilisant des preuves portables acceptent les copies authentifiées anciennes et signalent leur âge. Le seuil de 30 minutes est informatif dans le workflow normal ; seules les commandes explicites `--require-fresh` l'imposent. La publication compare les décisions utilisées au registre disponible, sans prétendre confirmer les révocations postérieures au dernier instantané. Aucune publication wiki.

## Une seule installation sur Debian

Après déploiement du commit validé, sous le compte propriétaire de la campagne, identifier le DocumentRoot **existant** du vhost HTTPS fr.wikidebates.org (sans modifier KeyHelp). Utiliser le répertoire effectivement servi, accessible en écriture à ce compte, jamais la racine d'un dépôt, le dossier de campagne ou un répertoire de secrets. Le script refuse les chevauchements et les fichiers cibles étrangers. Les valeurs ci-dessous reprennent les chemins par défaut de la campagne historique; vérifier leur concordance avec le serveur. L'URL publique finale doit servir le fichier chiffré comme un fichier statique, sans redirection ni réécriture vers MediaWiki.

    cd "$HOME/files/Wikidéb'IA"
    "$HOME/.local/share/wikidebia-mia/venv/bin/python" -m pip install -r kit/requirements-quote-receipts.txt
    bash deploy/install-quote-snapshot.sh /DOCUMENTROOT/EXISTANT

Le script utilise la clé privée déjà créée, ou en crée une en mode 0600 si elle est absente, vérifie l'export et écrit un premier fichier chiffré. Il installe ensuite un timer utilisateur toutes les cinq minutes. Le timer n'est ni un serveur web ni le déployeur existant. Il n'ouvre aucun port et ne modifie aucune directive Apache ou Cloudflare. Le relais historique peut être arrêté séparément avec `systemctl --user disable --now wikidebia-quote-receipts.service`. Le timer doit être explicitement activé; la fusion Git ne rend aucun registre public.

Si un autre outil possède le verrou de la campagne ou si l'export échoue, le fichier précédent reste intact. Même après 30 minutes, la préparation et la vérification documentaire avant publication peuvent exploiter le fichier précédent ou le dernier instantané authentifié conservé chiffré dans l'état privé du client en cas d'indisponibilité réseau. Les requêtes HTTPS évitent les caches usuels ; un retour plus ancien que le cache connu n'est jamais importé. Une erreur d'authentification, de TLS ou de format ne permet pas ce repli. En l'absence de vue distante récente, le kit reste en mode prepared, sans recherche automatique sur des absences potentiellement périmées. La publication tente toujours la synchronisation distante et exige le contrôle ciblé des décisions effectivement utilisées ; l'ancienneté seule n'est plus bloquante. Une décision connue contraire ou une preuve inadmissible reste bloquante.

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

Lancer dans Codex `python kit/scripts/wikidebia_quote_receipt_snapshot.py sync` (téléchargement, vérification et import sans Work ni recherche ; la commande affiche notamment `age_seconds`, `source` et `authenticated_and_fresh`). `check --require-fresh` ou `sync --require-fresh` teste explicitement la disponibilité d'une copie distante récente, sans repli local. Puis lancer, un vrai Work sans publication, en mode `WIKIDEBIA_QUOTE_RESOLVER_MODE=prepared`. Vérifier la disponibilité des reçus, leur import et leurs revalidations; retrieval_requests doit rester à zéro. Le mode normal recherche uniquement les absences explicites du registre. Aucune économie de quota n'est déclarée sans mesure.

## Arrêt ou rotation de clé

Arrêter le timer utilisateur `wikidebia-quote-snapshot.timer` puis son service si nécessaire. Le fichier web reste chiffré et reste utilisable tant qu'il est disponible, même après l'arrêt du timer. La fraîcheur n'est plus un moyen de bloquer automatiquement une publication ; pour empêcher la réutilisation d'une décision, enregistrer sa révocation et diffuser l'état authentifié actualisé. Retirer le fichier web et les caches clients concernés pour arrêter la distribution, sans prétendre rappeler les copies déjà téléchargées. Pour retirer la distribution, supprimer uniquement le fichier `wikidebia-quote-receipts.enc` du DocumentRoot confirmé. Ne jamais supprimer la base. Une rotation de clé nécessite de retirer l'ancien ciphertext et de reconfigurer la clé des clients; elle ne retire pas les copies historiques déjà téléchargées.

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
    git -C .state/quote-resolver-code checkout --detach 516309f66bf83576bd1f74b6f3e182871f2eacf1
    python -m pip install -r .state/quote-resolver-code/requirements-navigation.txt

Configurer alors WIKIDEBIA_QUOTE_RESOLVER_ROOT vers ce checkout (chemin absolu dans l'environnement si le répertoire de travail varie). Le pin doit rester celui de wikidebia_quote_index_collect.py lors de toute mise à jour. Le checkout du résolveur n'est pas téléchargé par le kit. Le cache local est créé si nécessaire; un nouvel environnement Cloud importe de nouveau les reçus depuis la base réelle. Un environnement persistant ajoute les reçus de façon idempotente. Le serveur exporte l'état actuel à chaque consultation, sans timer supplémentaire, sans déposer d'export dans Git et sans intervention à chaque nouveau reçu. Ce service doit être activé explicitement; le code seul ne prouve pas sa disponibilité.

## Recette sur un vrai Work (aucune publication)

Sur un débat avec citations MIA et source française verrouillée, lancer la préparation avec WIKIDEBIA_QUOTE_RESOLVER_MODE=prepared :

    python kit/scripts/wikidebia_quote_auto.py DEBAT --work-id WORK

Vérifier dans le bilan privé le nombre de reçus importés et les états des occurrences, notamment reviewed_receipt_rights_unreviewed / retry_documentary / insufficient_evidence selon le contrat du handoff. Le mode prepared doit donner retrieval_requests=0. Vérifier que le bilan représente le Work entier et qu'il n'autorise aucune publication. Une absence de reçu ne prouve pas une absence de traduction publiée. Le rapport de la campagne peut comporter plus de correspondances potentielles que de reçus réellement exploitables; ne pas confondre les compteurs. Refaire l'essai après un nouvel ajout au registre pour confirmer la synchronisation, sans relancer la campagne ni transmettre de texte au chat.

Si le test réussit, le mode integrated (par défaut) ne lance la recherche que sur les absences explicites du premier passage. La sélection et la revue des droits restent séparées. Pour le relais dynamique historique, un service inaccessible ou une réponse altérée doit bloquer avant le lookup. Le transport statique chiffré distingue désormais préparation sur snapshot authentifié et contrôle distant de publication. La procédure ne nécessite aucun accès SSH depuis Codex, mais elle exige une configuration initiale du serveur et des secrets par son administrateur.

## Revues groupées de chapitres, sans migration des clients

Pour le producteur qui enregistre les revues documentaires, le commit
`9ed5f53ddf1fae77533213035068bc28e2925231` du résolveur ajoute les groupes de tâches
`task_sha256s` et leurs `reviewed_target_urls` dans les réponses compactes
à `record-attestations`. Voir le guide du producteur
`experiments/REGISTRY-TRANSFER.md`. Cette extension produit uniquement
les attestations ordinaires déjà compatibles avec V2/V3/V4 : un client
Codex n'a pas à changer son pin, ni à réimporter ou recréer son registre
pour cette seule évolution. Le producteur peut employer le nouvel objet
Git pour enregistrer ces revues, sans modifier la branche de sa campagne
ni le service de transfert. La consultation habituelle reprend ensuite
les attestations des chapitres déjà revus. Un nouveau chapitre demande
un rattachement explicite et les décisions d'édition/droits qui le
couvrent ; un nouveau passage conserve sa revue individuelle.
Le transfert et le stockage des fragments ne sont pas modifiés.

## Migration coordonnée vers V2, V3 ou V4

La nouvelle version du kit et du validateur lit V1, V2, V3 et V4. Le nouveau
pin de consultation et de validation est
516309f66bf83576bd1f74b6f3e182871f2eacf1. Le timer V1 installé reste
compatible : si son checkout ne possède pas encore ce commit, son seul
export V1 sans texte peut utiliser l'ancien objet immuable vérifié
488f05ac1d787a4abd9d9630b3b25eb75648eb53. Aucun autre parcours ni export
enrichi ne peut employer ce repli. Aucun fetch ou changement de checkout
n'est lancé par cette compatibilité.

Avant de passer la distribution au format enrichi, mettre à jour tous les
clients, y compris leurs composants installés et le setup du résolveur.
Vérifier une synchronisation V1 réussie avec le nouveau client. Un V1
seul laisse le parcours historique : il ne fournit pas les attestations
portables. Après une première importation enrichie, une distribution V1
ne peut remplacer ce registre dans la préparation automatique.

Sous le compte propriétaire de la campagne, une fois les clients mis à
jour, récupérer uniquement le nouvel objet dans le checkout de campagne
existant (sans modifier sa branche ni ses fichiers locaux) :

    git -C "$HOME/.local/share/wikidebia-mia/resolver" fetch --depth=1 --no-tags \
      https://github.com/wikinuma/wikidebia-quote-resolver.git \
      516309f66bf83576bd1f74b6f3e182871f2eacf1

Une seule émission explicite V2 suffit ; utiliser le DocumentRoot existant
confirmé lors de l'installation et la clé existante :

    cd "$HOME/files/Wikidéb'IA"
    campaign="$HOME/.local/share/wikidebia-mia"
    "$campaign/venv/bin/python" -B kit/scripts/wikidebia_quote_receipt_snapshot.py publish \
      --project-root "$PWD" --resolver-root "$campaign/resolver" --state "$campaign/state" \
      --key-file "$campaign/quote-receipts.key" --docroot /DOCUMENTROOT/EXISTANT \
      --include-attestations

V3 est une option distincte : remplacer la dernière option par
`--include-retained-passages`, seulement si la conservation et le
transfert chiffré des fragments sont explicitement autorisés. V1 et V2
demeurent sans texte. Le relais HTTPS historique reste V1. Ne jamais
déposer le JSON déchiffré dans le DocumentRoot, Git, un ZIP de revue
ou des logs. Les notes des attestations ne doivent contenir ni secret
ni texte de citation.

Le timer existant, sans option de format, conserve désormais le format
du dernier instantané authentifié : il ne passe jamais seul de V1 à V2
ou V3. Une émission explicite plus ancienne que le format courant est
refusée. Aucune nouvelle unité, clé, URL ni configuration serveur
n'est nécessaire. Vérifier le succès du prochain timer et exécuter
le contrôle puis la synchronisation depuis le client. En cas d'échec,
diagnostiquer le verrou, le pin ou l'intégrité ; ne pas supprimer la base
ni remplacer un instantané enrichi par un V1.

La révocation logique dans les registres ne garantit pas l'effacement
des anciennes copies ou sauvegardes. Le transfert ne décide jamais de la
publication des citations. Les tests synthétiques ne démontrent ni la
disponibilité du vrai serveur ni l'existence de droits réels.

### Intégration de la campagne préparée (V4)

Après mise à jour du kit et du checkout du résolveur à 516309f66bf83576bd1f74b6f3e182871f2eacf1, utiliser le paquet privé vérifié de la campagne (PR #2 de wikidebia-mia-exchange, artefact 15384997030). Son fichier canonique `campaign-transfer-v4.json` contient 74 reçus et 206 correspondances ; empreinte canonique (sans le saut de ligne final) :

`fefc5938c537636461e6b00e4fa4ac7706172e2974b4dda499b30a70f19ebed7`

Ne pas committer cet export, ne pas remplacer le registre existant. Sauvegarder la base avec SQLite sous le verrou de campagne et arrêter les tâches de préparation concurrentes. Importer depuis un répertoire privé (0700, fichier 0600) avec le résolveur épinglé et les chemins réels de l'installation :

```sh
python registry_transfer.py --state /ETAT/PRIVE import \
  --bundle /TRANSFERT/PRIVE/campaign-transfer-v4.json \
  --sha256 fefc5938c537636461e6b00e4fa4ac7706172e2974b4dda499b30a70f19ebed7 \
  --allow-retained-passages
```

Le transfert de campagne ne contient aucun fragment retenu ni attestation nouvelle. Contrôler les comptes d'import, les conflits et la conservation des entrées antérieures ; ne pas imposer un total de 722 si des entrées ont déjà été importées. Ne pas publier de nouveau snapshot si un conflit imprévu doit être examiné. Ensuite, reprendre la commande de publication du snapshot existant avec `--include-correspondences`, qui inclut les attestations et fragments transférables déjà présents, sans changer la clé ni l'URL. Le timer préserve V4 et refuse une rétrogradation. L'archive GitHub Actions expire le 28 février 2027 : conserver une copie privée vérifiée jusqu'à intégration.

Dans Codex, `sync` doit rapporter les correspondances et les reçus importés. Le mode `prepared` doit continuer à donner zéro recherche de correspondance ; contrôler le bilan privé et conserver les dossiers incomplets réservés. Aucune publication wiki n'est autorisée par cette migration.
