# Procédures détaillées pour les agents Wikidéb’IA

Ce document conserve les instructions opérationnelles détaillées de l’ancien `AGENTS.md`. Lire seulement les sections utiles à la tâche ; les règles de sécurité permanentes figurent dans [`AGENTS.md`](../AGENTS.md) et prévalent en cas de divergence. Exécuter les exemples depuis la racine du dépôt.

---

# Consignes d’accès Wikidébates dans l’environnement géré

- Dans Codex Cloud, chercher d’abord les accès dans les variables d’environnement. Les noms attendus sont `WIKIDEBIA_API_TOKEN`, `WIKIDEBIA_FR_BOT_USERNAME`, `WIKIDEBIA_FR_BOT_PASSWORD`, `WIKIDEBIA_EN_BOT_USERNAME` et `WIKIDEBIA_EN_BOT_PASSWORD`. Vérifier leur présence ou leur état sans afficher leur valeur.
- `WIKIDEBIA_API_TOKEN` doit être transmis uniquement aux API `fr.wikidebates.org` et `en.wikidebates.org` sous l’en-tête `x-wikidebia-access`. Les adaptateurs du dépôt le font automatiquement.
- Les identifiants Pywikibot gérés sont lus directement depuis ces variables. Ne pas se connecter au serveur Debian pour les chercher et ne pas demander au propriétaire de les recopier lorsque les variables sont configurées.
- Le serveur Debian constitue un contexte distinct : ses services utilisent `private/pywikibot/`, qui reste local, ignoré par Git et ne doit jamais être copié dans l’environnement géré.
- Ne jamais écrire une valeur secrète dans le dépôt, un journal, une commande affichée, un rapport ou un fichier de corpus.

Pour les pages françaises préexistantes, conserver chaque `titre-affiché` contextuel. Un renommage canonique peut changer `page=`, mais ne change jamais automatiquement `titre-affiché`. Les paramètres relationnels facultatifs sans valeur doivent être omis : ne jamais produire `|justifications=` ou `|objections=`.

## Continuité entre sessions IA (issue #81)

- Avant une nouvelle enquête sur un Work, privilégier `./wikidebia resume` et les preuves signées existantes. Pour les travaux de développement, consulter en priorité la dernière passation concise de l'issue ou de la PR, si elle existe, et vérifier son commit de référence.
- Ne pas relire mécaniquement tous les fichiers déjà parcourus : vérifier seulement les conclusions susceptibles d'être périmées et les fichiers nécessaires à la tâche courante. Une note narrative n'est jamais une autorisation de publication, ni un substitut aux contrôles du kit.
- Si une investigation substantielle doit être reprise, transmettre les décisions, fichiers publics lus, hypothèses écartées, preuves, commit et prochaine étape dans un commentaire court sur l'issue ou la PR. Aucun secret, log brut, fichier privé ou contenu de corpus dans la passation.
- Voir [le protocole de passation et l'audit optionnel](../docs/SESSION_HANDOFF.md). L'audit de relectures distingue répétitions intra-session et intersessions sans prétendre mesurer les tokens facturés.
- Pour une **expérience de mesure explicitement demandée seulement**, utiliser le lecteur instrumenté `tools/session_read_capture.py` sur les fichiers publics suivis par Git. Ne pas l'imposer aux usages ordinaires, à la traduction ou à la publication.

## Livraison des revues et vérification sur le wiki français

- Pour un document à relire, vérifier dès la remise que le destinataire peut ouvrir le lien. Si la session ne peut pas rendre le document accessible, inclure les décisions à revoir et les passages concernés dans la conversation. Les fichiers privés restent dans les zones de travail prévues.
- Présenter le delta du plan français avant la revue, avec les pages et les relations concernées. Une fois le delta approuvé et sa publication française explicitement demandée, appliquer le checkpoint graphe/titres et les contrôles du [guide de publication](../kit/GUIDE_PUBLICATION.md) et du [guide d'exécution distante](../kit/GUIDE_REMOTE_EXECUTION.md).
- Faire la vérification visuelle du graphe sur le wiki français après ce checkpoint et avant de poursuivre avec le contenu ou l'anglais. Relire la page Débat et chaque page mère concernée. Comparer au plan les liens, les libellés, l'ordre et les positions pour, contre, justification ou objection. Transmettre les liens publics vers les révisions vérifiées pour que le destinataire puisse constater le résultat. Conserver cette preuve pour le [contrôle final de la source française](../kit/GUIDE_TRANSLATION_REVIEW.md#revue-de-normalisation-sur-le-wiki-français) ; ne pas répéter la revue du graphe lorsque les relations et libellés n’ont pas changé.
- Si le delta est vide, relire le graphe déjà publié et transmettre ses liens. En cas d'écart avec le plan, relever la révision observée et la différence précise avant toute nouvelle écriture.

## Création française : contexte ciblé

- Pour créer un débat nouveau, commencer l'étape par `./wikidebia creation-context --stage cadrage|graphe|debat-fr|arguments-fr|validation-fr` (choisir une seule valeur). Lire les fichiers indiqués, plutôt que la source unifiée et ses historiques en entier.
- Un corpus nouveau explicitement identifié peut fournir le contexte d'un lot avec `--corpus corpus/<id> --batch-id FR-A-001`, ou d'un argument avec `--node-id A0001`, au stade `arguments-fr`. Ne pas appliquer ce profil à un corpus historique importé.
- Ce contexte ne vaut ni recherche exhaustive, ni validation, ni autorisation de publication. Garder les recherches, les revues globales et les garde-fous existants. Aucun gain de quota ne se déduit des seuls octets. Voir `kit/GUIDE_CREATION_CONTEXT.md`.

## Reprise d'une création en cours

- Pour un corpus français nouveau déjà constitué (graphe/titres verrouillés, anglais différé), commencer par `./wikidebia creation-next --corpus corpus/<id>`. La commande retrouve les pages restantes dans les états canoniques ; `creation-status` inspecte sans écrire.
- Lire `read_first` et le contexte indiqué, pas l'inventaire exhaustif `QUEUE.json` ni les textes déjà produits sans rapport avec la tâche. Ne jamais éditer la file dérivée pour déclarer une page terminée. Un fichier non enregistré ou divergent doit être préservé et réconcilié, pas régénéré.
- `generated` attend encore sa revue. `recorded_validated` est un état relu, pas une nouvelle preuve de validation. Ces commandes ne publient rien ; voir `kit/GUIDE_CREATION_RESUME.md`. Pour enregistrer des brouillons, utiliser `creation-package` puis `creation-import` selon `kit/GUIDE_CREATION_IMPORT.md`, sans modifier manuellement les empreintes. Un journal d'import interrompu se reprend par `creation-import --corpus corpus/<id> --recover`, jamais en supprimant l'état.

## Recherches documentaires de création

- Conserver les recherches effectivement réalisées dans `editable/RESEARCH.json` du paquet `creation-package`, puis importer avec `creation-import`. Lire `context/RESEARCH_HELP.md` pour le format ; un fichier vide reste sans effet.
- Réutiliser les notes ciblées de `CORPUS_CONTEXT.json` sans relire le carnet entier. Vérifier leur date, les variantes et les drapeaux de changement ; une recherche négative ne prouve jamais l'absence de source. Ne jamais fabriquer des recherches, consultations ou preuves historiques.
- `--research-only [--page-id IDENTIFIANT]` conserve tous les textes et statuts `unchanged`. Les notes ne valident ni source ni page et ne modifient pas `sources.json`. Les références retenues doivent encore suivre le workflow documentaire ordinaire. Voir `kit/GUIDE_CREATION_RESEARCH.md`.

## Sélection documentaire de création

- Après avoir enregistré réellement les recherches, préparer `creation-package --corpus corpus/<id> --research-only --page-id A0001`. Ce paquet contient facultativement `editable/SOURCES.json` et `context/SOURCES_HELP.md` pour choisir des notices sauvegardées et leurs observations propres à chaque argument ; lire `kit/GUIDE_CREATION_SOURCES.md`.
- Ne jamais préremplir les attestations de vérification ou inventer l'identité d'un relecteur. Un choix explicite ne remplace pas un contrôle réel de la ressource ; la machine ne certifie pas l'identité ni l'existence de la consultation. Aucune promotion automatique depuis `RESEARCH.json` ; sauvegarder les notes et leur sélection dans deux retours distincts.
- Ce parcours local ne traite que des sources réellement francophones. Les variantes ou conflits doivent être examinés, les sources étrangères suivre le parcours ordinaire. Ne modifier ni wikicode ni statut validé ; passer tous les contrôles documentaires et éditoriaux avant publication.

## Initialisation d'une création française

- Pour un débat nouveau sans corpus, utiliser `creation-prepare --plan incoming/plan.json`, puis rendre la revue complète avec `creation-init --archive incoming/plan_revu.zip`. Voir `kit/GUIDE_CREATION_INIT.md` et le plan fictif non approuvé dans `kit/examples/creation_plan.example.json`.
- Le plan ne constitue pas une approbation. Examiner réellement cadrage, omissions, titres, occurrences et lots ; ne jamais cocher les attestations automatiquement. Un rejet demande une correction du plan puis une nouvelle revue complète.
- L'installation enregistre le graphe approuvé, pas des pages validées. Elle prépare le premier paquet de rédaction sans publier. Ne pas fabriquer de snapshot wiki, de date de page ou de recherche pour satisfaire un contrôle ; ne pas initialiser par-dessus un corpus existant. Une relance du même retour préserve toute progression ultérieure.

## Réemploi prudent de recherches entre débats

- Par choix explicite seulement, construire `./wikidebia creation-library-build --corpus corpus/<ancien> [--corpus corpus/<autre>]` puis ajouter `--reuse-library` (et facultativement `--reuse-query 'notion'`) à `creation-package`. Voir `kit/GUIDE_CREATION_LIBRARY.md`.
- Le fichier `private/creation_library.json` reste strictement local et ignoré par Git. Les seuls candidats lexicaux utiles sont placés sous `context/REUSE_CANDIDATES.json`, jamais comme preuves, attestations ou références approuvées. Les liens, observations, requêtes et relecteurs historiques ne sont pas transférables à une nouvelle page.
- Un résultat de cette bibliothèque exige une **nouvelle consultation réelle et pertinente pour l'argument**, son enregistrement `RESEARCH.json`, puis une décision distincte dans `SOURCES.json` avant toute sélection canonique. Les revues, validations, traductions et publications gardent leurs protections ordinaires. Ne pas annoncer d'économies de quota non mesurées.
- Les références canoniques historiques sans URL et sans auteur/date/éditeur suffisants sont conservées dans leur corpus mais omises de la bibliothèque. Lire `omitted_unidentifiable_sources`, `omissions_by_corpus` et la liste `omissions` dans le fichier privé avant de conclure à une absence de sources ; ne pas réparer des notices en inventant les renseignements manquants. Les URL dangereuses et les incohérences restent bloquantes.

## Mesure ponctuelle des optimisations de creation

- Pour une experience explicitement demandee seulement, preparer pour les memes pages et le meme snapshot deux paquets `creation-package`, le premier standard et le second avec `--reuse-library`. Ne modifier ni leur contenu ni le corpus entre les deux preparations.
- Utiliser `./wikidebia creation-measure --pair outgoing/<standard>.zip outgoing/<reutilisation>.zip` (option repetable). Le rapport mesure les octets disponibles, y compris le **surcout** des suggestions, et les doublons bibliographiques evites dans le contexte. Il ne deduit aucun token facture ni aucune recherche reelle evitee. Voir `kit/GUIDE_CREATION_MEASURE.md`.
- La mesure ne fait pas partie du parcours standard, et ne vaut ni controle de qualite ni validation d'une reference. Un gain de quota exige les vrais compteurs du fournisseur et une revue editoriale independante sur des taches comparables.


## Citations lors d'une traduction anglaise

- Lire `kit/GUIDE_QUOTE_RESOLVER_BRIDGE.md` avant de traiter les citations, dès que le verrou français est disponible. Ne pas confondre la récupération documentaire avec une autorisation de publication.
- Le registre privé est consulté uniquement pour les citations dont le paramètre `lien=` pointe littéralement vers Marxists.org. Sans candidat MIA, ignorer sa configuration et son transport ; les autres citations peuvent suivre le parcours de preuve directe locale ou la traduction IA lorsqu'aucune édition publiée vérifiée n'est retenue. Le contrôle public d'unicité reste indépendant.
- Pour les liens littéraux pris en charge (MIA), configurer le registre privé et le checkout épinglé selon la section « Consultation automatique » du guide. Le workflow ouvre la préparation en consultant les reçus, puis ne recherche que les absences attestées; le mode `prepared` ne recherche rien. Les correspondances connues sans reçu sont reconnues et réservées ; ne jamais les traiter comme des absences de traduction. Le transport V4 utilise la même clé et le même instantané chiffré. Consulter le bilan `quote_preparation` avant la mémoire et la traduction, et reprendre les éventuels paquets documentaires. Si le registre n'est pas configuré, ne pas prétendre que la campagne a été consultée : utiliser le transfert privé et la commande explicite. Ne jamais relancer une recherche intégrée pour un simple échec technique sans diagnostic.
- Ne pas refaire les recherches ni les revues acquises. L'application locale d'une revue anglaise finalisée réutilise le contrôle documentaire de finalisation si les empreintes existantes de la revue et de la base française concordent ; ne pas créer de reçu supplémentaire ni redemander les attestations. À défaut de correspondance, le contrôle ordinaire demeure. Les contrôles de publication restent distincts. Compléter localement les décisions documentaires manquantes avec le lot `--local-batch` du guide (preuves directes ou candidats conservés), réutiliser le registre quand il apporte une preuve admissible et reprendre progressivement le Work. Une preuve directe peut lever une réservation sans candidat revalidé ; un candidat résolveur réservé ou une décision contraire connue reste protégé. Ne pas remplacer une citation préparée par une traduction IA silencieuse, ni inventer d'attestation. Les secondes revues et l'autorisation de publication restent distinctes.
- Configurer le chemin local du checkout épinglé avec `WIKIDEBIA_QUOTE_RESOLVER_ROOT` pour que le workflow renouvelle l'index avant le réimport et le rendu. À défaut, utiliser la commande explicite de collecte ; avant publication/reprise, suivre les contrôles frais du guide. Ne jamais contourner un blocage d'unicité en supprimant une preuve ou une citation.

- Pour le transport statique chiffré vérifié, utiliser la configuration dédiée de `WIKIDEBIA_QUOTE_RECEIPTS_KEY` et le checkout épinglé par défaut (voir [installation](../deploy/README_QUOTE_RECEIPTS.md)). Ne jamais afficher la clé, importer un fichier non authentifié ou contourner une panne/expiration en repartant d'une base vide. Les anciennes configurations explicites du relais HTTPS restent prises en charge.

- Conserver les répétitions de citations déjà présentes sur des pages françaises distinctes. Ne pas modifier le passage pour rendre artificiellement uniques ses traductions ; le kit signale les répétitions liées au verrou sans les bloquer. Les nouveaux doublons et collisions publiques non liées restent à résoudre.

## Publication progressive

- L'application du contenu français, de la traduction anglaise et le rendu bilingue exécutent chacun un seul passage du validateur couvrant toutes les portées requises ; ne pas recréer leurs anciens préflights redondants. Le rapport final de chaque étape reste la référence ; les anciens rapports restent lisibles.
- Utiliser `workflow-publish` pour préparer et enchaîner les lots convergés, sans attendre la release globale. Présenter le périmètre et ne passer `--authorize-remaining-lots` qu'en présence du consentement explicite de l'utilisateur aux lots successifs du même Work. Réutiliser ensuite cette autorisation sans redemander les empreintes. Après les lots terminés, la reprise ordinaire du workflow poursuit la finalisation éditoriale ou documentaire déjà ouverte si aucune revue humaine ni nouvelle confirmation n'est attendue ; ne pas relancer une commande uniquement pour franchir cette transition. Voir `kit/GUIDE_PUBLICATION.md`.
- Créations anglaises et équivalences exactes : utiliser les deux plans EN/FR ordinaires, sans troisième comparaison. Les modifications anglaises préexistantes autorisées et les anciens lots préparés conservent leurs contrôles spécifiques. Ne pas étendre le consentement aux modifications non couvertes. Une mise à jour des seuls fichiers du kit ou du validateur ne demande pas de migration du plan anglais final ordinaire create/skip lorsque le manifeste, la configuration, les pages, les titres, le contenu, les résumés et les balises sont identiques. Réutiliser le plan et le préflight existants ; le validateur courant et les gardes d'écriture restent actifs. Les changements réels et les remplacements complexes gardent leur parcours de migration.
- Conflit local de création anglaise ou de lien français : conserver les écritures et le consentement acquis, archiver la tentative si nécessaire et poursuivre le sous-lot admissible. Une paire dont le lien français reste à faire n'est pas terminée. Ne pas recommencer les validations éditoriales ni inventer d'attestation.
- Le contrôle public progressif utilise l'API anonyme groupée, non le rendu HTML. Un écart après écritures attestées reste un diagnostic explicite, sans bloquer les lots indépendants. Si la release finale couvre exactement les paires déjà publiées du même Work, sans modification à exécuter, réutiliser le consentement aux lots restants pour clôturer sans nouvelle confirmation ni nouveau contrôle documentaire. Les autres clôtures conservent leur parcours ordinaire. Lors de la publication finale, ne pas interroger le registre documentaire portable pendant la simple préparation du plan : le contrôle est effectué avant les écritures anglaises et limité aux pages create/update du plan. Les pages skip ne rouvrent pas les décisions documentaires. Le contrôle public des doublons et les contrôles des contenus restent distincts.
- Les enveloppes d'écriture EN/FR séparées sont nécessaires à la reprise d'un lot ouvert ; leurs résultats sont intégrés au reçu de clôture existant. Les anciens formats séparés restent lisibles. Réutiliser les empreintes de l'inventaire, les résultats historiques et les écritures déjà reconnues. Le suivi des opérations est enregistré aux étapes de compte rendu, aux conflits, aux interruptions ordinaires et en fin d'exécution. Après un arrêt brutal, relire les dernières opérations non enregistrées sans répéter une écriture reconnue comme équivalente.
