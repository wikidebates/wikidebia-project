# Revue de pertinence FR→EN — aperçu expérimental (#257)

Le moteur de pertinence ne fait aucune traduction, recherche documentaire ou
écriture wiki. Un raccordement expérimental au workflow prépare et scelle le
périmètre avant les travaux anglais. Sans activation, les anciens Works
conservent le comportement normal. La norme, les contrôles bilingues et le
plan de publication restent inchangés à ce stade.

## Critères éditoriaux

Examiner indépendamment le débat, le raisonnement porté par une page et chaque
occurrence de ce raisonnement dans le graphe. Le caractère national ne suffit
pas pour exclure : considérer l'intérêt international ou comparatif,
l'universalité, la transférabilité, la fonction logique et la valeur ajoutée.
Le doute conduit à conserver. Ne pas imposer de quota ou de symétrie numérique.

Les exceptions sont explicites, motivées et réversibles. L'exclusion d'une
occurrence ne décide pas du sort de la page dans d'autres débats. Ne jamais
éliminer automatiquement ses descendants. Une relation écrite dans le wikicode
d'un argument appartient à la page, et non à un seul chemin d'affichage :
les effets sur toutes ses réutilisations doivent être examinés.

## Essai local, sans écriture de corpus

Sur un Work existant, la commande de prévisualisation réutilise les gardes
d'identité et d'intégrité de la source française de la vraie phase de traduction :

```sh
./wikidebia corpus-workspace-translation-relevance DEBAT --work-id WORK
./wikidebia corpus-workspace-translation-relevance DEBAT --work-id WORK --page-id A0001
./wikidebia corpus-workspace-translation-relevance DEBAT --work-id WORK --page-ids A0001 A0002
./wikidebia corpus-workspace-translation-relevance DEBAT --work-id WORK --occurrence-id O00042
./wikidebia corpus-workspace-translation-relevance DEBAT --work-id WORK --review REVIEW.json
```

Le mode groupe lit une seule fois les verrous, puis développe uniquement les
pages demandées. Le mode occurrence présente le raisonnement, son parent,
la relation, les arguments voisins et les autres placements de cette même
page. Il ne confond pas l'intérêt autonome et la pertinence locale.

Sans confirmation, elle ne produit ni reçu de périmètre ni reçu de publication
et ne déclenche pas de recherche de citations. L'essai hors workspace suivant
est réservé au développement et ne bénéficie pas des gardes d'intégrité du Work.

Depuis la racine du dépôt, sur une copie de travail française déjà verrouillée
(`content-reviewed-copy` contenant le registre et les deux verrous français) :

```sh
python kit/scripts/wikidebia_translation_relevance.py --source CHEMIN prepare
python kit/scripts/wikidebia_translation_relevance.py --source CHEMIN context A0001
python kit/scripts/wikidebia_translation_relevance.py --source CHEMIN preview REVIEW.json
```

La commande prepare produit sur stdout une enveloppe comprenant le contexte
compact (titres, relations, identifiants, indices sur l'état cible) et l'objet
review à éditer séparément. Conserver ces données localement et hors de Git.
context développe uniquement la page demandée et ses placements.

La revue contient les clés schema, debate_id, source_sha256, reviewed_all,
debate, pages, occurrences. Les trois derniers champs portent des décisions
include, exclude ou uncertain. Toute exclusion et incertitude exige une raison
non vide. Les identifiants non mentionnés sont inclus par défaut. Ne passer
reviewed_all à true qu'après examen de tous les titres, relations et cas
ambigus. Une décision uncertain conserve l'entité.

Exemple de modifications de l'objet review (les identifiants réels sont ceux
du contexte fourni) :

```json
{
  "debate": {"decision": "include"},
  "pages": {"A0042": {"decision": "exclude", "reason": "Détail administratif strictement local"}},
  "occurrences": {"O00042": {"decision": "exclude", "reason": "Détail administratif strictement local"}}
}
```

Le fichier REVIEW.json est l'objet review complet, avec les clés d'identité,
pas cette illustration partielle. Pour différer le débat entier, utiliser
debate.decision=exclude avec une raison et laisser pages et occurrences vides.

preview recalcule la couverture et l'empreinte de la source, contrôle les
identifiants, donne les listes de pages, occurrences et relations retenues
ou omises, ainsi que les blocages et avertissements. Le résultat est
candidate, blocked ou deferred. blocked produit un code de sortie 2.
Il ne constitue ni une validation canonique du graphe ni un consentement
propriétaire ; les deux drapeaux d'autorisation restent faux.

Un descendant conservé sous un parent omis bloque, sauf déplacement
explicitement motivé dans `relocations`. La nouvelle cible doit être une
occurrence conservée. Le type justification/objection reste identique ; les
changements de polarité et promotions de racines ne font pas partie de cette
primitive. Une occurrence secondaire conservée après retrait de la primaire
bloque jusqu'à sélection nominative de la nouvelle primaire dans
`primary_overrides`. Ces deux cartes sont facultatives pour les anciennes
revues expérimentales.

Exemple : `relocations.O00042 = {"parent_occurrence_id":"O00010","reason":"..."}`
et `primary_overrides.A0042 = {"occurrence_id":"O00042","reason":"..."}`.
Le graphe cible est calculé dans target_graph avec ses propres relations,
ses profondeurs, branches, ordre et primaires. Les relations nouvelles
reçoivent un identifiant EN- déterministe ; aucun identifiant source n'est
modifié. Les cycles, placements dupliqués et parents secondaires bloquent.
Aucun rattachement ou changement de polarité n'est inventé.
La disparition complète d'une orientation bloque ; une décision sur un
débat entier peut différer toutes ses occurrences sans impliquer leur retrait
du wiki. Les suppressions de relations d'un parent réutilisé sont signalées.
Aucune opération distante n'est produite, même pour une page déjà traduite.

## Point d'arrêt expérimental dans le workflow

```sh
./wikidebia workflow "Titre du débat" --review-relevance
```

Cette option est conservée à la reprise du même Work. Elle doit être demandée
avant le démarrage des travaux anglais ; elle ne remplace ni ne régénère une
revue anglaise déjà ouverte. Elle ne modifie pas les deux checkpoints français
ni le consentement final de publication.

Après les deux checkpoints et la vérification de normalisation française
existante, le workflow produit un contexte compact en lecture seule et un
fichier de décisions local. Il affiche leurs chemins, la commande de
prévisualisation et la commande de confirmation. Le relecteur examine
l'inventaire, développe uniquement les cas ambigus, complète les décisions
et remet une revue globale (reviewed_all=true). L'approbation du périmètre
est distincte de cette attestation du relecteur. Confirmer l'empreinte exacte
du résultat après examen :

```sh
./wikidebia corpus-workspace-translation-relevance DEBAT --work-id WORK --review REVIEW.json --confirm-preview-sha256 EMPREINTE
```

Le reçu local `reviews/en/translation_scope_receipt.json` contient le graphe
cible, les décisions, la preuve de normalisation, l'identité de la source
française et un plan des pages à traduire, réutiliser ou exclure de la
recherche documentaire. Il est lié à workspace.json. Un reçu altéré ou
disparu, ou une revue obligatoire non scellée, bloquent la préparation,
la finalisation et l'application de la traduction existante. Les reprises
du handoff conservent les décisions déjà saisies.

Dans cet incrément, un périmètre intégral confirmé continue par le chemin
anglais ordinaire. Un périmètre différé s'arrête avant le brouillon et les
recherches anglaises. Un périmètre sélectif confirmé prépare désormais un
brouillon anglais local avec les seuls arguments à traduire, les concepts
effectivement utilisés par ces pages et le débat, les labels du graphe cible
et les unités correspondantes. Les pages anglaises attestées réutilisables
ne génèrent pas de nouvelle traduction du corps de page. La préparation
documentaire et les instantanés du résolveur de citations utilisent le même
périmètre ; l'empreinte du verrou français complet reste inchangée.

Après la confirmation, reprendre le workflow. Il produit le brouillon
sélectif et récupère les correspondances configurées, sans émettre le ZIP
intégral historique. La reprise conserve les travaux préparés. Le Work peut
utiliser les commandes locales existantes :

```sh
./wikidebia corpus-workspace-translation-worklist DEBAT --work-id WORK
./wikidebia corpus-workspace-translation-next DEBAT --work-id WORK
```

Les unités, la mémoire et les paquets vérifient la couverture du périmètre
scellé ; ne pas réintroduire manuellement un argument exclu. Les correspondances
documentaires déjà repérées doivent rester réservées à leur traitement
documentaire : ne pas les remplacer par une traduction IA. Les vérifications
des révisions françaises restent intégrales, indépendamment de la sélection
anglaise.

La finalisation locale du contenu sélectif est maintenant disponible par
la commande de finalisation existante, après clôture des unités et revue
globale. Elle conserve les contrôles de traduction des résumés, titres,
citations, sources et mots-clés. La nouvelle attestation
`selected_relations_and_occurrences_reviewed` remplace la déclaration
d'identité intégrale des graphes uniquement pour ce périmètre.

La revue scellée contient les empreintes du reçu de périmètre et du graphe
cible, ainsi que l'ensemble des labels contextuels approuvés (y compris les
relations portées par des pages anglaises réutilisées). Deux passes distinctes
de convergence sont possibles sur cette même empreinte sémantique. Toute
modification du périmètre ou des relations impose une nouvelle revue.

```sh
./wikidebia corpus-workspace-translation DEBAT --work-id WORK --finalize
```

Après les deux passes de convergence, l'application du contenu anglais
sélectif est disponible avec la commande habituelle et l'empreinte exacte
de la revue. Le workflow peut également reprendre cette étape mécanique.

```sh
./wikidebia corpus-workspace-translation DEBAT --work-id WORK --apply --confirm-review-sha256 EMPREINTE
```

La copie `translated-copy` conserve le registre français intégral, les
relations et occurrences françaises, les imports, les verrous français et
le vocabulaire français. Les pages exclues restent inchangées, y compris
leurs éventuels titres et liens anglais historiques. Les pages anglaises
réutilisées ne sont pas réécrites. Pour une page retenue, un lien
interlangue existant différent bloque l'application ; un lien déjà inséré
ou vérifié vers le bon titre est conservé.

Le reçu de périmètre et le registre source sont conservés comme preuves.
`data/en_argument_graph.json` contient la projection anglaise exacte ;
`data/en_scope_application.json` lie cette projection aux verrous anglais,
à la revue, aux pages retenues et à la réconciliation documentaire.
La portée bilingue du validateur contrôle indépendamment ces éléments,
les verrous de contenu et de métadonnées, les deux passes de convergence,
la normalisation française, les omissions et les liens préservés.

Le manifeste déclare explicitement cette capacité et conserve
translation_status.en=pending jusqu'au rendu. Une copie de contenu
sélectif verrouillée n'est pas un corpus bilingue prêt à publier.

## Rendu local du périmètre sélectionné

Après application, le générateur déterministe peut produire un aperçu facultatif :

```sh
./wikidebia corpus-workspace-render DEBAT --work-id WORK --preview-selection --confirm-translation-sha256 EMPREINTE
```

Le répertoire `selective-render-preview/` est distinct de `rendered-copy/`.
Il contient les pages françaises du checkpoint effectivement publié (ou
de l'import historique préservé), les seules nouvelles pages anglaises,
les baselines françaises et un inventaire scellé. Une page française
omise est reproduite octet pour octet ; pour les pages retenues, seul
un ajout de lien interlangue est possible. Aucun lien existant n'est
remplacé. Un parent anglais réutilisé apparaît dans les obligations de
vérification distante de ses relations retenues, sans proposition
de remplacement ou de suppression de ses autres relations.

Les fonctions de rendu existantes utilisent la vue anglaise du graphe
pour générer les listes d'arguments, de justifications et d'objections.
Une relation retenue ne peut pas disparaître silencieusement derrière
un paramètre de débat dédié. Le validateur indépendant contrôle le
périmètre, le lien aux verrous, les fichiers et leurs empreintes, les
titres et relations anglaises, les citations et les deltas français.
Il est exécuté automatiquement depuis le composant installé, avant
installation atomique de l'aperçu. Il peut aussi être appelé séparément :

```sh
PYTHONPATH=validator/src python -m wikidebia_validator.selected_render \
  --applied CHEMIN_TRANSLATED_COPY --preview CHEMIN_APERCU
```

Cet aperçu ne crée pas de manifeste publiable, de lots canoniques ou de
plan distant. Il n'est pas nécessaire de le produire avant le rendu canonique.

## Rendu canonique local

La commande habituelle utilise désormais le même plan de pages sélectionnées :

```sh
./wikidebia corpus-workspace-render DEBAT --work-id WORK --confirm-translation-sha256 EMPREINTE
```

Elle construit `rendered-copy/` par le générateur habituel, sans modifier
`translated-copy/`. Les manifestes, fichiers individuels, agrégats et lots
français couvrent toujours le corpus français intégral. Les lots anglais
possèdent uniquement les pages à générer ; leurs racines et leur empreinte
proviennent du graphe anglais approuvé. Si toutes les pages d'arguments
retenues sont réutilisées, aucun lot anglais vide n'est créé.

Le fichier `data/en_selected_render.json` lie le plan de pages, le verrou
de rendu, les deux graphes et les obligations des parents réutilisés.
Les baselines françaises sont conservées sous `provenance/fr-selected-render/`.
Seuls les états mécaniques de génération des pages françaises peuvent changer
dans le registre ; le contenu et les liens historiques exclus restent intacts.
Les contrôles des fichiers, lots, titres, métadonnées et revues éditoriales
utilisent la population anglaise vérifiée par le validateur indépendant,
sans considérer les pages absentes comme des exclusions implicites.

Le statut local bilingue validé est réservé à une réussite des contrôles
canoniques habituels. Le validateur peut aussi vérifier séparément ce rendu :

```sh
PYTHONPATH=validator/src python -m wikidebia_validator.selected_render \
  --canonical --applied CHEMIN_RENDERED_COPY --preview CHEMIN_RENDERED_COPY
```

## Libération locale et plan standard de comparaison

La libération locale utilise désormais le circuit standard, y compris les
validations de la copie puis de l'archive réextraite :

```sh
./wikidebia corpus-workspace-release DEBAT --work-id WORK --confirm-render-sha256 EMPREINTE_RENDU
```

L'archive conserve toutes les pages françaises et les seules pages anglaises
à générer. Le fichier `release/remote_comparison_input.json` contient
uniquement les candidats retenus, liés au reçu de périmètre et au graphe
anglais. Le validateur indépendant recalcule cette population et refuse
tout candidat omis, dupliqué ou non attesté.

La comparaison distante standard peut ensuite être utilisée :

```sh
./wikidebia corpus-workspace-remote-compare DEBAT --work-id WORK --confirm-release-sha256 EMPREINTE_RELEASE --scope all
```

Le planificateur existant filtre la population avant toute consultation.
Même en mode all, les anciennes pages omises ne deviennent jamais
des candidats à une suppression, un déplacement ou une redirection.
Les obligations des parents anglais réutilisés sont vérifiées dans la
même lecture groupée et conservées dans le plan signé. Les modifications
françaises sont limitées à l'ajout du lien sur la révision normalisée.
Les campagnes externes de suppression ne sont pas rattachées à ce plan.
Une mise à jour anglaise existante nécessite une autorisation distincte.

Les exécuteurs et clôtures génériques ne permettent jamais de publier
ce profil à partir d'une simple comparaison. Le plan du reçu conserve
execute=false : la release et la comparaison ne sont pas une autorisation
de publication complète. La comparaison autonome est facultative avant
le préflight final.

## Transaction finale bilingue

La branche expérimentale raccorde le périmètre au circuit normal, sans
nouveau mécanisme d'écriture. Après les deux passes sémantiques, le workflow
reprend par le rendu, la release, puis le préflight final. Pour les sources
préservées, la commande publish-preserved reste la voie habituelle.
L'autorisation doit toujours désigner l'empreinte du préflight :

```sh
./wikidebia workflow-publish DEBAT --confirm-preflight-sha256 EMPREINTE
```

Le préflight lie les trois plans ordinaires au périmètre, aux contenus
rendus et aux révisions de réutilisation. La population des plans français
est limitée aux correspondances retenues ; celle du plan anglais ne contient
que les pages à créer ou à conserver à l'identique. Les relations des parents
réutilisés sont attestées sur une révision et une empreinte exactes. L'élagage
tardif automatique est désactivé pour ce profil.

Après l'exécution anglaise et avant tout ajout de lien français, le lecteur
public indépendant vérifie fraîchement l'existence, le contenu, le titre
direct et le HTML des pages anglaises, y compris les pages réutilisées.
Une révision réutilisée différente bloque même si son texte reste identique.
Le diagnostic distinct public-english-before-french.json ne constitue pas un
reçu de publication bilingue. Le contrôle final des liens français et des
pages anglaises demeure nécessaire. Les exécuteurs refusent les configurations
génériques ou les filtres de pages qui contourneraient la paire signée.

L'inventaire de publication conserve les anciennes lignes signées hors
périmètre à l'identique, sans les reconsulter ni leur attribuer une nouvelle
révision. Toute collision entre identités bloque. Une décision d'omission
n'autorise ni suppression ni retrait d'un lien existant.

Limites actuelles : seules les créations ou réutilisations anglaises exactes
sont admises ; les mises à jour anglaises et migrations de plan après
changement de kit exigent une procédure distincte. L'intégration et les
tests de bout en bout doivent être confirmés avant fusion. Ne pas déployer
ce profil expérimental en production avant cette validation.

## Comparaison distante du rendu sélectif

```sh
./wikidebia corpus-workspace-remote-compare-selection DEBAT --work-id WORK --confirm-preview-sha256 EMPREINTE_APERCU
```

La commande accepte aussi le rendu canonique avec l'empreinte preview_sha256
de data/en_selected_render.json, sans refaire un aperçu. Elle vérifie le rendu
et les verrous, puis consulte exclusivement
les titres anglais retenus (y compris les pages réutilisées) et les pages
françaises correspondantes. Elle emploie le lecteur public anonyme existant,
par lots de 50 titres maximum. Elle n'interroge pas les pages exclues et
n'utilise ni connexion d'écriture ni plan de publication.

Les pages anglaises directement absentes deviennent candidates à la création,
les pages identiques sont conservées et les collisions sont bloquées. Un
parent anglais réutilisé doit correspondre à la révision attestée dans le
registre et contenir exactement une occurrence de chaque relation requise
avec son titre affiché approuvé. Les autres relations du parent, y compris
celles propres à d'autres débats, sont inventoriées mais jamais transformées
en opérations de suppression. Les ambiguïtés de structure, redirections,
révisions divergentes et relations requises absentes nécessitent une revue.

Une page française ne devient candidate à un ajout de lien interlangue
qu'à partir de sa révision normalisée exacte. L'écriture effective doit
attendre une vérification publique de la cible anglaise. Une réponse
indisponible ou incomplète bloque la décision pour les titres concernés.

Le reçu `audits/en-selected-remote-comparison.json` contient les empreintes
du périmètre, de l'aperçu et des observations, ainsi que les opérations
candidates et les blocages. Il ne contient pas de plan signé exécutable.
Une nouvelle comparaison est nécessaire si une révision change ; une
observation de lecture ne vaut ni équivalence sémantique nouvelle ni
autorisation de publication.

## Vérification indépendante

Le validateur dispose d'une commande expérimentale distincte :

```sh
PYTHONPATH=validator/src python -m wikidebia_validator.translation_relevance \
  --source CHEMIN --review REVIEW.json --preview PREVIEW.json
```

Elle ne charge pas le code du kit. Elle recalcule les empreintes, la couverture
des décisions et les invariants du graphe cible, puis refuse les modifications
non autorisées même si le fichier a été recalculé avec une nouvelle empreinte.
Elle ne vérifie pas la qualité sémantique du jugement éditorial, ne confère
aucun consentement propriétaire et n'active pas la validation bilingue partielle.

La même commande peut auditer une revue de traduction scellée :

```sh
PYTHONPATH=validator/src python -m wikidebia_validator.translation_relevance \\
  --source CHEMIN --scope-receipt SCOPE.json --final-review TRANSLATION.json
```

Elle vérifie indépendamment les identités de pages, la couverture du graphe,
les libellés, les collisions de titres, les usages documentaires et les
empreintes du périmètre. Elle ne remplace pas les contrôles de fidélité du
contenu ou les deux passes sémantiques.

## Mémoire de pertinence entre chantiers

Le scellement du périmètre enregistre localement les décisions explicites,
ainsi que l'inclusion par défaut des pages et occurrences retenues.
Une exclusion d'occurrence ou de débat ne fabrique jamais une exclusion
intrinsèque de page. Les empreintes de page ne dépendent pas des identifiants
locaux de noeud ou de Work ; celles des occurrences lient aussi le débat,
le chemin des parents, les relations, la fratrie, les enfants et les autres
placements de la même page. Un changement des valeurs françaises pertinentes
ou du contexte fait manquer la correspondance. Les empreintes documentaires
sont volontairement conservatrices.

La mémoire reste dans `.state/translation-relevance-memory/v1/`, hors Git
et hors corpus publiable. Les décisions sont conservées sous forme d'objets
immuables adressés par empreinte, sans écrasement par une décision ultérieure.
Une divergence entre décisions retrouvées est signalée et ne donne lieu à
aucune présélection automatique. Une mémoire endommagée ne dispense d'aucune
revue et ne bloque pas une sélection autrement valide.

Le handoff ordinaire indique `memory_hints_path`, qui pointe sur
`audits/en_relevance_memory.json`. Les correspondances exactes peuvent
préremplir un nouveau brouillon si leur combinaison respecte les invariants
du graphe. En cas d'incompatibilité, les propositions restent consultables
dans ce rapport, sans modifier le brouillon. Une reprise ne relit pas la
mémoire et n'écrase pas les choix déjà saisis. `reviewed_all` reste faux
jusqu'à la revue explicite ; l'empreinte du nouvel aperçu doit toujours
être confirmée. Aucune mémoire n'autorise une traduction, un déplacement,
une suppression, un lien interlangue ou une publication.

## Révision explicite d'un périmètre scellé (avant préparation anglaise)

Un périmètre différé, sélectif ou exhaustif peut être révisé sans refaire
les revues françaises. Partir de la revue courante dans
`reviews/en/translation_scope_receipt.json` (champ `review`), la copier
dans un fichier indépendant et modifier les décisions nécessaires.
La commande suivante produit le différentiel et son empreinte, sans
modifier le Work ni solliciter les wikis :

```sh
./wikidebia corpus-workspace-translation-relevance DEBAT --work-id WORK \
  --review NOUVELLE_REVUE.json --previous-scope-sha256 EMPREINTE_SCOPE_ACTIF \
  --revision-reason "Intérêt comparatif réévalué"
```

Le résultat distingue les pages, occurrences, relations et unités à
traduire ajoutées, retirées ou conservées. Pour appliquer, reprendre
exactement cette commande en ajoutant
`--confirm-revision-sha256 EMPREINTE_REVISION`. Un changement de revue,
de motif ou de périmètre actif invalide la confirmation.

L'ancien et le nouveau reçu sont conservés dans
`reviews/en/history/scope-revision.<empreinte>.json`. La chaîne complète
est vérifiée lors de la reprise du périmètre. Une interruption après
l'installation du marqueur de révision en cours interdit toute préparation
anglaise ; rejouer la même commande confirmée pour achever l'opération.
Aucune révision ne retire des pages ou liens distants. La mémoire de
pertinence conserve les décisions successives comme observations, avec
signalement des divergences.

## Élargissement différentiel d'un brouillon anglais ouvert

La même commande peut proposer et confirmer un élargissement d'un
périmètre sélectif déjà en cours de traduction. Elle conserve les lignes
d'arguments, les identifiants et les attestations des unités existantes,
les libellés contextualisés inchangés, les citations et leurs preuves,
ainsi que le registre documentaire anglais à l'identique. Seuls les
arguments à traduire nouvellement retenus reçoivent des unités
supplémentaires. Les nouveaux concepts et libellés sont ajoutés ; une
nouvelle utilisation d'un concept conserve son texte anglais mais demande
une revue ciblée. Les attestations globales de couverture doivent être
renouvelées, puis les deux passes sémantiques ordinaires réalisées.

L'aperçu différentiel comprend les empreintes des brouillons avant/après,
du registre documentaire et les nouvelles unités, concepts et libellés.
Toute édition intermédiaire invalide la confirmation. Le journal conserve
les brouillons exacts séparément, sous
`reviews/en/history/scope-draft-expansion.<empreinte>.json`.
Une interruption reste bloquante jusqu'au rejeu exact de la confirmation.

Au prochain passage par le workflow qui avait préparé le brouillon
sélectif, le kit calcule les pages ajoutées depuis son dernier périmètre,
y compris après plusieurs élargissements successifs. Le résolveur ne
reçoit que les citations de ces pages. Les rapports des vagues antérieures
restent conservés et les candidats documentaires sont cumulés sans
réécrire les preuves déjà intégrées. Les vérifications ordinaires des
preuves et de la publication restent obligatoires.

Limites : après ouverture du brouillon, seul un élargissement de sélectif
à sélectif est accepté à ce stade. Aucun retrait, déplacement d'une
occurrence existante, changement de rôle primaire, passage au mode
exhaustif historique ou écrasement de revue déjà finalisée n'est implicite.
Un paquet de revue externe en attente, une convergence déjà engagée ou une
copie appliquée bloque cette procédure. Les mises à jour de pages déjà
publiées et les autres révisions différentielles exigent un traitement
distinct.

## Traduction autonome d'une ou plusieurs pages Argument

Pour demander des traductions de pages sans traduction du débat source
ni insertion de leurs occurrences, utiliser les identifiants des pages
dans un Work français déjà verrouillé et normalisé :

```sh
./wikidebia corpus-workspace-translation-relevance DEBAT --work-id WORK \
  --standalone-page-ids A0003 A0017
```

Le débat est ici une identité de provenance, non un objet à traduire.
L'aperçu liste les pages à traduire et les équivalences déjà connues,
les occurrences françaises et les relations sortantes non reprises.
Il ne crée ni racine artificielle, ni relation anglaise, ni décision
d'exclusion éditoriale des autres pages. Copier le champ `review` dans
un fichier JSON, passer `reviewed_all` à vrai après vérification de la
sélection, puis utiliser le même circuit `--review` et
`--confirm-preview-sha256` que pour la sélection d'un débat.

Le reçu est lié aux mêmes verrous français et preuves de normalisation.
Les pages anglaises attestées équivalentes restent en réutilisation
seule ; une identité anglaise connue mais insuffisamment attestée est
bloquante. Aucune réécriture de page déjà publiée n'est autorisée.

La préparation ordinaire (`corpus-workspace-translation --prepare`)
vérifie publiquement les seules révisions françaises demandées, avec
un cache distinct de celui du débat entier. Le brouillon ne comporte
aucun objet Debate ; ses unités, termes et recherches documentaires
portent seulement sur les arguments à traduire. La mémoire de traduction
et les preuves de citations sont réutilisables par les mécanismes
ordinaires. Les demandes autonomes ne fabriquent pas de décisions de
pertinence dans la mémoire inter-chantiers.

Les validations ordinaires des arguments, du vocabulaire et des sources,
de même que les deux passes sémantiques, sont réutilisées. Le contrôle
statistique portant sur les jeux de mots-clés d'un débat entier n'est
pas calculé sur un lot autonome. Les contrôles par page restent requis.

Après les deux passes convergentes, appliquer la revue avec la commande
ordinaire `corpus-workspace-translation --apply --confirm-review-sha256`.
Les verrous anglais ne comportent pas de Debate ; le registre du débat
français et ses relations restent inchangés. Le validateur indépendant
reconstruit l'autorisation de sélection et les populations exactes, puis
contrôle les verrous, les références et la convergence.

Pour obtenir un aperçu local non publiable :

```sh
./wikidebia corpus-workspace-render DEBAT --work-id WORK \
  --preview-selection --confirm-translation-sha256 EMPREINTE_REVUE
```

Le rendu couvre uniquement les pages françaises sélectionnées, avec le
lien interlangue proposé, et les nouvelles pages Argument anglaises.
Les pages anglaises réutilisées ne sont pas rendues : elles donnent lieu
à des obligations de vérification. La comparaison en lecture seule
`corpus-workspace-remote-compare-selection --confirm-preview-sha256`
vérifie ces seules identités et révisions. Une page anglaise absente
peut être candidate à la création ; une page divergente ou une révision
française modifiée nécessite une revue. Une page anglaise réutilisée
doit toujours correspondre à son identité et sa révision attestées.

**Paquet canonique et publication :** le rendu sans `--preview-selection`
et la release ordinaires sont raccordés lorsqu'au moins un argument
anglais doit être créé. L'archive conserve le corpus français complet
comme preuve de référence, sans créer de débat anglais. Seules les pages
françaises sélectionnées et les nouvelles pages anglaises constituent
la population des plans distants. La transaction bilingue signée
existante est requise ; les pages anglaises réutilisées sont contrôlées
sans réécriture, et toutes les pages anglaises doivent être vérifiées
publiquement avant les ajouts interlangues français. Le reçu final
répertorie les URL des arguments plutôt qu'une URL de débat fictive.

Une sélection composée uniquement de pages déjà traduites reste limitée
à l'aperçu et à la comparaison : une décision distincte d'ajout de liens
seuls est nécessaire. Une reprise orchestrée exige des checkpoints
français déjà enregistrés ; elle ne doit pas republier le débat.
Les insertions dans un débat anglais et les changements de relations
restent soumis à une revue distincte. La validation CI de ce parcours
et un essai de publication intégral simulé restent à confirmer.

Ce premier mode requiert un Work source français existant, même si
aucune autre page de ce Work n'est traduite. L'entrée directe à partir
de titres de pages françaises hors Work reste à raccorder.

## Insertion indépendante d'une occurrence dans une page anglaise existante

Pour ajouter une occurrence française déterminée à un débat anglais
existant, ou une justification/objection à un argument anglais existant,
utiliser un Work français verrouillé et normalisé. Les deux identités
anglaises doivent déjà être attestées comme équivalences réutilisables,
avec titre verrouillé et révision distante connue.

```sh
./wikidebia corpus-workspace-occurrence-insertion DEBAT --work-id WORK \
  --occurrence-id O0007
```

La commande lit la relation exacte et son titre affiché dans les deux
révisions françaises normalisées. Elle recense aussi les backlinks
directs publics du parent anglais dans l'espace principal et leurs
révisions, sans inventer des utilisations à partir des liens ordinaires.
Les relations directes identifiables sont distinguées des autres liens
ou structures non interprétées. Ce relevé n'est pas une garantie de
couverture des transclusions indirectes.

Copier le champ `review` dans un fichier JSON. Renseigner
`translated_label`, `reviewer` et `reason`, attester
`same_argumentative_function` puis `reviewed_all` après revue.
Pour un parent Argument ou une page avec backlinks, confirmer également
`page_wide_impact_reviewed` après examen des utilisations : modifier
une justification ou objection est une modification globale de la page,
pas seulement de son occurrence dans le débat source.

```sh
./wikidebia corpus-workspace-occurrence-insertion DEBAT --work-id WORK \
  --review REVUE.json
```

L'aperçu lit les deux pages anglaises attestées, conserve tous les
octets du parent et propose un unique ajout de modèle relationnel.
Il refuse un changement de polarité, de titre affiché ou de relation
existante. Une relation exactement identique est un no-op. Le contrôle
du graphe parcourt les descendants anglais accessibles depuis l'argument
ajouté ; une page manquante, redirigée, un cycle, un débat dédié non
résolu ou une structure ambiguë est bloquant. Les plafonds (100 backlinks,
250 descendants, lots de 50) bloquent la revue plutôt que d'accepter un
inventaire tronqué. Un changement des backlinks ou de leurs révisions
invalide le contexte de revue.

Reprendre la même commande avec `--confirm-preview-sha256 EMPREINTE`
pour sceller localement l'aperçu exact. Les lectures publiques sont
refaites ; toute variation de révision, de contenu ou de graphe empêche
de confirmer un ancien aperçu. Le reçu adressé par empreinte se trouve
dans `reviews/en/occurrence-insertions/`. Il conserve les textes
avant/après, les empreintes et les observations. Il n'autorise aucune
écriture distante et ne modifie ni les verrous, ni le graphe du Work,
ni la mémoire de pertinence.

Pour une addition effective, le résultat de scellement fournit
`adoption_candidate` : identité du parent, révision et empreinte
initiales, empreinte du texte proposé et référence `occurrence_insertion`.
Cette référence complète la décision `existing_english_update` du
contrat de publication finale existant. Elle ne contient aucune
autorisation propriétaire. Une approbation explicite distincte,
liée à la révision initiale, reste obligatoire.

Le paquet doit conserver le reçu exact sous
`reviews/en/occurrence-insertions/<preview_sha256>.json` et le fichier
anglais égal octet pour octet au résultat de l'insertion revue. Le
validateur de la décision et le moteur de publication ordinaire
refusent une référence altérée, un autre parent ou Work, une
création, un changement de polarité, une substitution de contenu
ou une révision successeure non revue. Lors de la préparation
du plan puis avant l'écriture, les contrôles du Work, des révisions,
des backlinks et du graphe descendant sont rejoués. La reprise
d'une écriture déjà effectuée exige la preuve de son prédécesseur,
auteur, résumé, balises et contenu exact, et n'écrit pas deux fois.
La vérification distribuée des dépendances n'est pas atomique avec
l'édition distante ; la révision de base du parent reste obligatoire.

### Matérialisation du paquet d'insertion

Une fois l'aperçu scellé, produire son paquet local sans régénérer les
autres pages :

```sh
./wikidebia corpus-workspace-occurrence-insertion DEBAT --work-id WORK \
  --packet-from-preview-sha256 EMPREINTE_APERCU
```

La commande recharge le reçu exact, vérifie le Work français et refait
les observations publiques nécessaires. Elle crée atomiquement un dossier
`occurrence-insertion-packets/<preview_sha256>/` dans le workspace.
Il contient uniquement les deux versions de la page anglaise concernée,
les données françaises verrouillées et le reçu de normalisation comme
preuves de provenance, le reçu d'insertion et un inventaire signé
`insertion-packet.json`. Le champ `adoption_candidate` est une
proposition de mise à jour, pas une approbation propriétaire.

Le validateur indépendant `wikidebia_validator.occurrence_packet`
contrôle le paquet hors ligne : empreintes, identité et polarité de
l'occurrence dans le graphe français, révisions attestées, inventaire,
graphe descendant déclaré et unique ajout de modèle sans modification
des octets d'origine. Le kit refuse un résultat divergent, ne remplace
pas un paquet déjà matérialisé et ne produit aucun fichier français à
publier. Ce contrôle hors ligne vérifie la cohérence des preuves
archivées, non leur authenticité distante actuelle.

### Publication sur un état anglais déjà attesté

Le paquet d'insertion ne constitue toujours pas un corpus installable.
Il est pris en charge par une transaction de mise à jour ciblée qui
réutilise le moteur `GenericPublisher`, son plan, ses contrôles
d'identité, de révision et de balises, son journal et sa reprise.
Les gardes du premier parcours bilingue et l'interdiction des
mutations anglaises par reprise générique restent inchangées.

Préparer d'abord le préflight en lecture seule :

```sh
./wikidebia corpus-workspace-occurrence-insertion DEBAT --work-id WORK \
  --publication-from-preview-sha256 EMPREINTE_APERCU
```

La commande exige un état anglais publié et scellé dans
`.state/published/DEBAT/en/latest.json`. Si le parent est déjà
inventorié, son identité, sa révision et son empreinte doivent être
strictement celles de la revue. Un parent anglais réutilisé qui manque
dans cet inventaire peut être adopté à partir de son équivalence
verrouillée et de sa révision publique, déjà vérifiées dans le paquet.
Le préflight expose alors explicitement `parent_adoption`. Aucune
entrée n'est ajoutée à l'inventaire avant la vérification publique de
l'insertion publiée ; un conflit d'identifiant, de titre ou de révision
est bloquant. La commande vérifie à nouveau le paquet, les dépendances
publiques, la révision du parent,
l'identité MediaWiki, les droits et la balise. Elle prépare un unique
plan de mise à jour (pas de création, de suppression ou d'écriture
française) et restitue un `preflight_sha256`.

Après approbation explicite de cette modification précise par le
propriétaire, exécuter :

```sh
./wikidebia corpus-workspace-occurrence-insertion DEBAT --work-id WORK \
  --publication-from-preview-sha256 EMPREINTE_APERCU \
  --confirm-preflight-sha256 EMPREINTE_PREFLIGHT
```

L'approbation du premier aperçu n'est pas une autorisation d'écriture.
La seconde confirmation porte sur le plan exact et l'état anglais
initial ; la commande ne fabrique pas d'autorisation avant celle-ci.
La transaction conserve ses preuves dans
`.state/occurrence-publication/DEBAT/WORK/EMPREINTE_APERCU/`.
Le moteur existant vérifie les empreintes, refait les contrôles du
graphe et écrit avec la révision de base du parent. Le résumé précise
l'addition effectuée ; seule la balise `chatgpt` est appliquée, la
page n'étant pas une nouvelle traduction.

Le reçu final est produit après vérification de la révision et
de son prédécesseur, de l'auteur, du résumé et de la balise, puis
observation anonyme de la page (API et HTML). L'état anglais est
avancé pour ce seul parent, en préservant les anciennes attestations
hors périmètre et leur provenance ; l'état français et le corpus
installé restent inchangés. Reprendre avec la même confirmation en cas
d'interruption : une écriture déjà effectuée doit être attestée et
n'est pas répétée.

**Reprise après actualisation du kit :** le plan, son préflight, la
configuration opérationnelle et l'autorisation restent inchangés.
Le validateur indépendant courant contrôle de nouveau le paquet ; le
moteur reconstruit l'action historique à partir du texte original et
de la révision scellée, puis exige l'égalité de l'action, des compteurs,
du résumé, des balises et du contrat de validation. Les seules
empreintes susceptibles de différer sont celles des implémentations
du kit et du validateur. La version productrice de la configuration
est conservée comme provenance. Un changement de contenu, d'identité,
de configuration opérationnelle, de contrat ou de résultat calculé
reste bloquant. Les gardes du parcours de première publication ne
sont pas modifiées.

**Frontière actuelle :** le parcours exige encore un inventaire anglais
publié et un Work français verrouillé. Il accepte l'adoption d'une page
absente d'un inventaire existant, mais ne fabrique pas un inventaire
complet lorsque tout état publié local manque. Restent les transclusions
indirectes, l'entrée hors Work et l'insertion d'un argument pas encore
traduit. Les révisions des dépendances distantes ne peuvent pas être
vérifiées atomiquement avec l'édition MediaWiki. Les nouveaux tests
de reprise et d'adoption restent à confirmer par la CI.

## Raccordements restant à réaliser avant activation

- Le chemin CLI expérimental réutilise les vérifications existantes du
  workspace (`_assert_source_unchanged`, `_assert_content_copy`, `_source_snapshot`).
  Le reçu scellé réutilise la preuve de normalisation et sa liaison aux
  révisions françaises publiées (ou à leur préservation historique).
- Le handoff local optionnel et son reçu de confirmation précèdent
  `prepare_review` et les recherches de citations. Le plan sélectif alimente
  maintenant le brouillon local, les unités, le vocabulaire, la mémoire et
  les instantanés du résolveur. Raccorder les autres modes de revue et
  compléter les révisions non additives après préparation anglaise ; la révision avant préparation et l'élargissement additif du brouillon sélectif sont raccordés.
  Les déplacements et re-sélections primaires sont déjà représentés et
  vérifiés dans la projection expérimentale.
- Revoir le contrat des relations de page réutilisée et la protection des
  pages déjà publiées. La traduction autonome est raccordée au rendu canonique, à la release et aux contrôles de publication signée pour les sélections comportant de nouvelles traductions ; confirmer un essai de publication intégral simulé ; l'aperçu et le scellement locaux d'une insertion indépendante sont raccordés, le paquet d'insertion et la transaction de mise à jour sur état anglais déjà publié sont raccordés au moteur existant ; confirmer les tests et compléter les autres modes d'entrée.
- La finalisation locale, les passes de convergence et les verrous appliqués
  sont liés au graphe approuvé. La capacité de manifeste et la vérification
  bilingue pré-rendu sont déclarées. Le même moteur de pages alimente
  désormais le rendu canonique, les lots et les manifestes. Confirmer la
  validation intégrale des corpus représentatifs. La comparaison en lecture
  seule contrôle les obligations des parents réutilisés ; les mêmes preuves
  sont liées au préflight final signé.
- La transaction finale, les contrôles publics EN avant les liens FR et
  la préservation des inventaires sont raccordés dans la branche de travail.
  Confirmer la réussite des tests d'intégration et de reprise, notamment
  après interruption entre la publication EN et les liens FR. La reprise
  après changement de kit et l'extension d'un corpus anglais déjà publié
  nécessitent encore un traitement explicite.
- Aligner les normes et métadonnées de release, puis exécuter les tests
  d'intégration et de non-régression avant toute fusion activant la capacité.

Le module est volontairement non raccordé à la production tant que ces
conditions ne sont pas remplies.

## Entrée par titres canoniques français

Sur un Work français déjà vérifié, les mêmes primitives acceptent maintenant
les titres de pages (entre guillemets) au lieu des identifiants internes :

```sh
./wikidebia corpus-workspace-translation-relevance DEBAT --work-id WORK --page-titles "Argument A" "Argument B"
./wikidebia corpus-workspace-translation-relevance DEBAT --work-id WORK --standalone-page-titles "Argument A"
./wikidebia corpus-workspace-translation-relevance DEBAT --work-id WORK --occurrence-titles "Parent" "Argument A"
./wikidebia corpus-workspace-occurrence-insertion DEBAT --work-id WORK --occurrence-titles "Parent" "Argument A"
```

La résolution utilise le registre français verrouillé, sans recherche floue,
ni titre affiché, ni nouvelle identité. Les espaces et underscores MediaWiki
et les formes Unicode canoniquement équivalentes sont acceptés ; la casse
n'est pas modifiée. Une collision, un titre absent ou plusieurs occurrences
entre les mêmes pages bloquent. Le parent peut être le débat français ou un
argument français. La dernière commande prépare la même revue d'insertion
que l'identifiant d'occurrence, sous les mêmes gardes de révision et sans
publication. Les fichiers de revue et les autorisations restent inchangés.
Ce raccordement ne crée pas de Work ni de verrou à partir d'une simple page
publique ; le parcours sans Work préexistant reste distinct.

## Insertion sans inventaire anglais local

Une insertion indépendante d'un argument anglais déjà publié n'exige plus
un inventaire local complet du débat. La preuve reste le paquet d'insertion
vérifié indépendamment, l'équivalence revue et les révisions effectivement
observées. Le préflight indique `inventory_mode=no_prior_local_inventory`
et `complete_inventory=false` lorsque le pointeur anglais est réellement
absent et qu'aucun historique ne subsiste à son emplacement.

Ce mode réutilise la même autorisation explicite, le même plan de mise à jour
d'une page et les mêmes contrôles publics avant/après écriture. Il conserve
l'absence d'inventaire général : après réussite il écrit seulement
`scoped-published-state.json` et le reçu associé dans le dossier privé de
cette transaction. Aucun `.state/published/DEBAT/en/latest.json` fictif
ni reçu d'un corpus complet n'est créé. Une apparition d'inventaire après
le préflight, un pointeur altéré ou un historique orphelin bloquent ; la
reprise exige les mêmes preuves et ne réexécute pas une écriture attestée.
Les autres pages et l'état français restent inchangés.

## Demande ponctuelle sans Work préalable

La commande `translation-request` prépare une entrée indépendante à partir
des seuls titres publics explicitement demandés. Elle n'exige ni identifiant
de débat, ni inventaire, ni Work :

```sh
./wikidebia translation-request --page-titles "Argument A" "Argument B"
./wikidebia translation-request --occurrence-titles "Parent FR" "Argument A"
./wikidebia translation-request --link-titles "Argument A" "Argument EN"
./wikidebia translation-request --page-titles "Argument A" --candidate-en "Argument A" "Candidate EN"
./wikidebia translation-request --verify-request DEMANDE.json
```

Enregistrer la sortie JSON localement, hors de Git. La lecture anonyme groupe
les pages françaises et les cibles anglaises explicites ou déclarées, sans
exploration du corpus, ni consultation des descendants, ni recherche de
citations. Le résultat lie le texte intégral et les empreintes exactes aux
révisions publiques. En mode insertion, le parent français peut être un
débat ou un argument ; sa relation directe et son libellé sont lus dans le
wikicode, sans choix arbitraire de polarité. Un candidat explicite ne peut
pas remplacer un lien déclaré différent. Une cible absente n'atteste jamais
l'absence d'une traduction à un autre titre.

La commande de vérification relit exactement les mêmes identités et refuse
une différence, même si seul le numéro de révision a changé. Les résultats
restent des demandes de revue, et non des verrous français, des équivalences
attestées, des plans de publication ou des autorisations. Aucun corpus n'est
créé et aucune page n'est modifiée. Le raccordement des opérations de
traduction, d'insertion et de lien autonome à cette preuve d'entrée reste
une étape séparée ; les parcours d'exécution existants continuent d'exiger
leurs propres preuves et validations.

## Revue autonome des seuls liens interlangues

Pour des pages déjà publiées dans les deux langues, la demande directe en
mode liens permet de préparer une unique revue groupée des équivalences :

```sh
./wikidebia translation-request --link-titles "Argument FR" "Argument EN" > DEMANDE.json
./wikidebia translation-link-review --request DEMANDE.json > REVUE.json
./wikidebia translation-link-review --request DEMANDE.json --review REVUE.json > APERCU.json
./wikidebia translation-link-review --request DEMANDE.json --verify-preview APERCU.json
```

Le relecteur compare les contenus réellement observés, renseigne le motif
et la décision `equivalent=true` pour chaque paire, son identité et
`reviewed_all=true` seulement après la revue. Les identités et empreintes
du brouillon ne sont pas modifiées. L'aperçu relit les révisions françaises
et anglaises et vérifie aussi l'accessibilité du HTML anglais. Il ne propose
que l'insertion exacte d'un lien FR, ou un non-changement si le lien est déjà
correct. L'éditeur de paramètres ordinaire est réutilisé et chaque delta
doit restituer exactement les octets français initiaux après retrait de
la seule insertion. Un lien différent, un commentaire qui serait perdu ou
une révision modifiée bloque. Aucune page anglaise n'est proposée à l'écriture.

Cet aperçu reste non exécutable à lui seul. Il ne constitue pas un préflight
autorisé, un corpus bilingue ni une attestation de publication. Utiliser le
parcours distinct de publication ci-dessous.

## Publication autonome des seuls liens interlangues

Après revue des équivalences et génération d'un aperçu exact, préparer le
préflight de publication avec le même moteur de plans et d'écritures que
les autres opérations :

```sh
./wikidebia translation-link-publication --request DEMANDE.json --preview APERCU.json
./wikidebia translation-link-publication --request DEMANDE.json --preview APERCU.json --confirm-preflight-sha256 SHA_APPROUVE
```

La première commande ne modifie aucune page. La seconde exige l'autorisation
explicite du propriétaire portant sur cette empreinte, et vérifie à nouveau
les révisions avant de la sceller. Le plan ne contient que des pages françaises
existantes (ajout ou absence de changement) ; le profil ne peut ni créer une
page, ni écrire en anglais, ni être exécuté par le publieur générique seul.
Les révisions anglaises et l'accessibilité publique sont contrôlées avant
chaque opération. La reprise reconnaît une écriture uniquement si son texte,
sa révision parente, son auteur, son résumé et sa balise correspondent à
l'action approuvée. Le reçu final exige les révisions authentifiées et publiques
ainsi que la visibilité du lien dans le HTML français. Il reste dans
`.state/direct-link-publication/<preview_sha256>/final-receipt.json` : aucun
inventaire de débat ou état global de corpus n'est créé ou remplacé.

## Insertion autonome entre deux pages anglaises déjà publiées

Le parcours suivant n'exige aucun Work ni inventaire local préalable :

```sh
./wikidebia translation-request --occurrence-titles "Parent FR" "Argument FR" > DEMANDE.json
./wikidebia translation-insertion-review --request DEMANDE.json > REVUE.json
./wikidebia translation-insertion-review --request DEMANDE.json --review REVUE.json > APERCU.json
./wikidebia translation-insertion-publication --request DEMANDE.json --preview APERCU.json
./wikidebia translation-insertion-publication --request DEMANDE.json --preview APERCU.json --confirm-preflight-sha256 SHA_APPROUVE
```

La revue porte sur les deux équivalences réelles, la fonction argumentative
exacte, le libellé traduit et l'effet sur les autres usages du parent anglais.
Les révisions publiques, les liens entrants directs et le graphe accessible
depuis l'enfant sont vérifiés avec les mêmes contrôles que l'insertion dans
un Work. Les ambiguïtés et cycles bloquent. Le delta est une insertion
additive exacte et fait l'objet du contrôle indépendant existant du validateur.
L'unique opération possible est la modification du parent anglais existant ;
les deux pages françaises et l'enfant anglais ne sont jamais modifiés.
La publication réutilise le moteur partagé, l'autorisation de préflight et
les mêmes vérifications de reprise et de visibilité publique. Le reçu privé
ne représente pas un inventaire de débat. Un rattachement déjà identique
ne déclenche aucune écriture. Si l'enfant n'a pas encore d'équivalent anglais
publié, ce parcours bloque : la traduction doit d'abord être préparée et
validée, et la demande être actualisée avec les révisions correspondantes.

## Raccordement d'une demande directe à la traduction canonique

Lorsqu'un Work français réellement normalisé est disponible, une demande
ponctuelle dont une ou plusieurs pages restent à traduire peut être reliée
au parcours autonome sans recréer un graphe ni relire les documents hors
périmètre :

```sh
./wikidebia translation-continue --request DEMANDE.json --work DEBAT WORK
./wikidebia translation-continue --request DEMANDE.json --work DEBAT WORK --confirm-handoff-sha256 SHA_APPROUVE
```

La première commande compare les révisions et empreintes des pages demandées
aux preuves françaises du Work et propose exclusivement les pages encore à
traduire. Pour une insertion, seul l'enfant entre dans ce périmètre ; le
parent et les pages déjà traduites restent hors travail documentaire. La
seconde commande vérifie l'empreinte complète, scelle le périmètre canonique
et appelle la préparation ordinaire de traduction, y compris les mécanismes
de réutilisation configurés pour les citations anglaises. Une divergence de
source ou un autre périmètre déjà scellé bloque. Aucun document ni lien n'est
recherché avant la confirmation du périmètre, aucune publication n'est
accordée. Poursuivre les revues, la convergence, le rendu et la publication
canonique existants. Un Work normalisé réel demeure nécessaire pour cette
étape : ne pas fabriquer de débat ou de verrou de source pour la contourner.

Après publication de la traduction de l'enfant, reprendre la demande initiale
sans réextraire le débat :

```sh
./wikidebia translation-continue --request DEMANDE.json --resume-insertion > DEMANDE_ACTUALISEE.json
./wikidebia translation-insertion-review --request DEMANDE_ACTUALISEE.json
```

Si le lien interlangue français n'existe pas, préciser éventuellement
`--translated-child "Titre EN"`. La reprise n'accepte que le parent et la
relation d'origine inchangés, un enfant anglais direct publiquement présent
et une source française de l'enfant inchangée ou enrichie du seul lien
interlangue exact. Elle ne déduit pas d'équivalence de la seule présence de
la page : la revue contextuelle ordinaire et le préflight de l'insertion
restent nécessaires. Aucun ajout n'est publié par la reprise elle-même.

## Source de traduction autonome sans Work

Pour une demande ponctuelle contenant des arguments encore non traduits, la
commande `translation-direct-source` propose un dossier de source distinct :

```sh
./wikidebia translation-direct-source --request DEMANDE.json > SOURCE_A_REVOIR.json
# Extraire le champ review et compléter la revue groupée dans REVUE.json.
./wikidebia translation-direct-source --request DEMANDE.json --review REVUE.json
./wikidebia translation-direct-source --request DEMANDE.json --review REVUE.json --confirm-source-sha256 SHA_APPROUVE
```

La source ne comporte que les arguments demandés encore à traduire ; pour une
insertion, elle ne comporte que l'enfant. Aucune page de débat, aucun corpus
ni faux reçu de normalisation n'est fabriqué. Les octets de chaque import,
son titre canonique et sa révision publique sont conservés. Les résumés,
citations, passages intercalaires, paramètres historiques, rubriques,
mots-clés et références brutes sont recensés. La revue de préservation ne
prétend pas que ces références ont été revérifiées. Les relations sortantes
hors traduction autonome sont recensées avec une décision motivée pour
chacune, sans les supprimer du wiki français. Les formes lexicales des mots-clés
sont revues ensemble. Les paramètres non pris en charge et les débats dédiés
exigent le parcours canonique adapté.

Après confirmation, le dossier privé `.state/direct-translation/REQUEST_SHA256/`
contient la source scellée et une revue anglaise préparée par les mêmes
fonctions de champs, de citations et de risque que le Work classique. Le
résolveur de citations utilise les véritables occurrences et révisions, son
registre privé habituel et la recherche uniquement après échec exact du
lookup. Il peut être repris explicitement avec
`translation-direct-source --prepare-quotes REQUEST_SHA256` ; aucun brouillon
édité n'est écrasé par la reprise du dossier source. Les preuves anciennes
restent distinctes et ne sont pas modifiées. Les équivalences déjà présentes
ne passent pas dans la population de traduction. La finalisation, la
convergence, le rendu et la publication de ce nouveau dossier indépendant
nécessitent encore leur raccordement ; ce brouillon n'est pas publiable.

## Finalisation, convergence et aperçu du rendu autonome

Compléter la revue anglaise ordinaire des champs, les unités de revue, le
registre des sources anglaises et la découverte explicite de l'identité
anglaise de chaque argument (`target_discovery`). La seule absence d'une
page au titre envisagé n'est pas une preuve d'absence d'équivalent.
Documenter les requêtes réellement utilisées, les titres examinés et la
justification. Une page déjà présente reste hors du parcours de création.
Les citations préparées et preuves portables courantes sont récupérées par
le sélecteur commun, uniquement sur les lignes intactes ; une preuve non
portable explicitement revue peut être sélectionnée avec
`--select-quote-evidence PREUVE.json`. Utiliser
`--collect-quote-index CHEMIN_RESOLVEUR` si nécessaire : le cache partagé et
les exigences ordinaires d'index complet et frais sont conservés.

```sh
./wikidebia translation-direct-review REQUEST_SHA256 --finalize
./wikidebia translation-direct-review REQUEST_SHA256 --convergence FINALIZATION_ID --method-family proposition_by_proposition --method "Comparaison proposition par proposition" --reviewer "Relecteur" --note "Observations réelles de la première passe"
./wikidebia translation-direct-review REQUEST_SHA256 --convergence FINALIZATION_ID --method-family risk_marker_review --method "Contrôle des marqueurs de risque" --reviewer "Relecteur" --note "Observations réelles de la seconde passe"
./wikidebia translation-direct-review REQUEST_SHA256 --render FINALIZATION_ID
```

Les deux passes doivent réellement être effectuées sur la revue finalisée ;
les notes sont des exemples de syntaxe et non des attestations à copier.
Toute erreur certaine impose une correction et une nouvelle finalisation.
Les valeurs sont dérivées des validateurs canoniques des arguments, sources,
mots-clés et citations ; les revues portables et les doublons conservent leurs
contrôles. Chaque finalisation est liée au brouillon et au registre exacts.
Modifier un brouillon invalide la reprise de son ancienne finalisation.
Le rendu utilise le même générateur Argument, avec un périmètre sans
occurrence sortante. Seules des créations anglaises et des ajouts exacts de
liens français sont proposés. L'aperçu reste privé, sans autorité de
publication. L'étape suivante doit faire vérifier le rendu par le validateur
indépendant et publier EN puis FR sous une autorisation du plan exact.

## Validation indépendante du rendu autonome

```sh
./wikidebia translation-direct-review REQUEST_SHA256 --validate-render PREVIEW_SHA256
```

Cette commande reconstitue le rendu canonique depuis la revue finalisée et
sa convergence, puis soumet un paquet borné au validateur indépendant, dans
un processus isolé. Le paquet conserve les octets exacts de la source, du
brouillon, de la revue, du rendu et, le cas échéant, de l'index historique
de citations. Le validateur ne charge aucun code du kit. Il contrôle la
population, les imports et leurs révisions, la conservation française hors
lien interlangue, les valeurs anglaises approuvées, les citations et leurs
preuves, l'audit d'unicité et les deux passes sémantiques. Il ne prétend pas
revérifier les sources historiques ni établir la visibilité publique.
Le paquet reste local, non installable comme corpus, et sans autorité de
publication. Les contrôles distants frais restent obligatoires avant toute
écriture sur le wiki.

## Publication bilingue autonome

```sh
./wikidebia translation-direct-publish REQUEST_SHA256 PREVIEW_SHA256
./wikidebia translation-direct-publish REQUEST_SHA256 PREVIEW_SHA256 --confirm-preflight-sha256 SHA_APPROUVE
```

La première commande prépare un plan commun EN+FR, sans écriture sur les
wikis. La seconde exige l'autorisation du périmètre et du plan exacts. Le
moteur de publication existant crée les seuls arguments anglais absents,
avec `chatgpt` et `translated-fr` et un résumé identifiant la source française.
Après attestation de toutes les créations et vérification publique, il
ajoute les seuls liens interlangues français, sur la révision originale.
Il vérifie de nouveau le contenu anglais avant chaque lien français, puis
les révisions et le HTML publics des deux langues. Les pages anglaises
réutilisées et les parents d'insertion ne sont jamais réécrits dans ce plan.
Le reçu final est borné aux arguments effectivement traduits et ne remplace
aucun inventaire publié de débat.

Après interruption, reprendre avec la même confirmation. Les révisions déjà
créées ou modifiées doivent correspondre à leur parent, compte, résumé,
balises et horodatage autorisés ; une modification ultérieure bloque la
reprise. Un changement de version seul n'impose pas de nouvelle autorisation
si le paquet et les actions revalidées restent identiques. Si des écritures
anglaises restent à effectuer et que le plan contient des citations, fournir
un index public complet postérieur à l'autorisation, au besoin par
`--refresh-quote-index CHEMIN_RESOLVEUR`. L'audit ordinaire de reprise
n'exempte que les créations de ce plan attestées sur leur révision exacte.
Aucun index périmé n'est réutilisé pour autoriser une nouvelle écriture.
Une insertion demandée à l'origine reste soumise à la revue contextuelle
et à l'autorisation du plan d'insertion, via la reprise déjà existante.
