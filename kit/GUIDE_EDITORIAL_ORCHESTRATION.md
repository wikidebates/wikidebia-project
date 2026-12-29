# Orchestration des revues éditoriales ChatGPT — Kit 2.16.7

## Usage normal

Pour lancer ou reprendre la préparation bilingue d'un débat existant :

```bash
./wikidebia workflow "Un revenu de base doit-il être instauré ?"
```

La commande réutilise un snapshot `graph-extract` compatible déjà présent lorsque c'est possible ; sinon elle effectue l'extraction en lecture seule. Elle initialise le corpus, lance les validations mécaniques et s'arrête au premier point où une décision éditoriale externe est requise. Le parcours de traduction intégrale est le défaut ; `--review-relevance` n'est utilisé que sur demande explicite avant les travaux anglais. Pour une présentation distincte du périmètre sélectif et des demandes autonomes, voir [le guide de pertinence](GUIDE_TRANSLATION_RELEVANCE.md).

## Nouvelle intervention éditoriale

Une traduction initiale conserve son comportement historique : si le débat
est déjà traduit, elle ne relance pas le chantier. Pour demander explicitement
une nouvelle intervention sur les pages existantes :

```bash
./wikidebia workflow "Titre exact du débat" --edit fr
```

Cette option ouvre un nouveau Work de correction française, sans modifier
les anciens reçus ni réutiliser leurs autorisations. Un Work local encore
exploitable doit être repris en priorité. Si le Work précédent est terminal
ou si sa base de revue a disparu, les fichiers de workflow et l'ancien build
sont archivés dans `archives/debates/`. L'ancien corpus est conservé pendant
l'initialisation pour réconcilier ses identifiants, puis archivé lorsque la
nouvelle revue de graphe est préparée.

L'extraction intégrale est isolée dans le dossier du nouveau Work ; une
relance ordinaire conserve le cache et le paquet en cours. Les revues
françaises et leurs checkpoints habituels restent applicables. Le premier
checkpoint compare les pages au snapshot courant, sans retrait implicite.
La clôture française n'atteste aucune nouvelle publication anglaise.

`--edit` (ou `--edit both`) prépare
également, après le checkpoint français de contenu, un différentiel des
pages anglaises : champs français modifiés, classifications anglaises
manquantes, traductions absentes et correspondances à examiner. Les
traductions sans delta détecté ne sont pas remises en traduction initiale.
Lorsque le débat lui-même n'a pas encore de traduction anglaise et que
les seules tâches restantes sont des premières traductions, le même
Work enchaîne directement sur la revue de traduction ordinaire et ses
lots progressifs. Les arguments anglais déjà vérifiés et sans correction
sont réutilisés si leur identité et leur révision correspondent au
registre du corpus. Les checkpoints français acquis ne sont pas répétés.
Une page anglaise du débat déjà publiée, une correspondance incertaine
ou une autre correction anglaise encore nécessaire exclut cette
réorientation automatique : le différentiel reste ouvert.

Lorsqu'un débat anglais est déjà publié et que des arguments manquent,
le même rapport contient maintenant `missing_translation_scope` :
l'ancrage du débat anglais importé, les arguments à traduire, leurs
placements français exacts, les parents anglais réutilisables et les
titres des enfants déjà traduits. Un parent lui-même à traduire est une
dépendance de traduction, non une correction d'une page existante.
Les correspondances ambiguës ou les imports divergents sont différés
localement ; ils ne changent pas les autres candidats. Ce contexte ne
constitue pas une autorisation de publication. Les arguments manquants
sont préparés avec les contrôles de traduction ordinaires, à partir de
la source française verrouillée. Le brouillon de traduction est conservé
dans le même rapport différentiel. Le débat anglais et les arguments
déjà publiés ne sont pas remis en traduction. Les candidats prêts
peuvent être rendus et publiés par les lots progressifs ordinaires,
puis reliés aux parents anglais existants par le plan différentiel.
Les titres, libellés, citations et constats sémantiques non résolus
restent examinés au périmètre des pages concernées.
Le rapport dérivé est dans `audits/en_editorial_delta.json` du Work.
Pour les pages anglaises existantes, les rubriques et les mots-clés
manquants ou divergents sont traités à partir du texte publié. Compléter
uniquement `classification.review` (décision `approved`, équivalents des
mots-clés dans l'ordre français, note de revue motivée). Les sections
anglaises sont dérivées des rubriques françaises. La préparation conserve
les autres paramètres et écarte les revues invalides ou ambiguës.

Si un résumé français ou une introduction française a effectivement été
corrigé au checkpoint français, le rapport propose aussi, lorsque les trois
valeurs de départ et d'arrivée sont de la prose sans balisage, une entrée
`text_corrections.summary.review` ou `text_corrections.introduction.review`.
Choisir `approved`, fournir les substitutions littérales `old` / `new`
(chacune doit viser un passage unique) et expliquer l'équivalence dans
`note`. Si le texte anglais est déjà adéquat, choisir `keep` avec une
justification et aucune substitution. Le plan de publication couvre
uniquement les substitutions revues. Cette voie ne permet ni de contourner
les décisions propriétaires relatives aux textes français historiques, ni
de créer un résumé absent, ni d'introduire du wikicode documentaire.
Les textes structurés et les sources sont différés pour leur revue propre.
Une correction de prose prête peut avancer même si la classification de
la même page reste à examiner.

Pour une intervention exclusivement anglaise :

```bash
./wikidebia workflow "Titre exact du débat" --edit en
```

Le snapshot bilingue est importé en lecture seule, sans ouvrir de revue
du graphe français, sans promotion du corpus français et sans checkpoint
français. Le rapport `en_editorial_delta.json` est préparé dans le dossier
du workflow et peut être retrouvé par `resume`. Il propose les classifications
et corrections de prose anglaise simple en regard de la source française
inchangée ; une décision explicite demeure nécessaire pour chaque correction.
Les mots-clés anglais de même nombre peuvent aussi être revus dans ce mode.
Le moteur de publication reste celui des corrections différentielles, limité
aux pages anglaises existantes. Les traductions absentes, les réorganisations de relations
à corriger uniquement en anglais et documents structurés restent à traiter
par les extensions correspondantes ; la préparation ne clôt pas le Work.

Les corrections de liens des références bibliographiques, sitographiques
et vidéographiques existantes sont proposées dans
`reference_corrections.<champ-anglais>.review`. En mode bilingue, seules
les substitutions littérales d'URL françaises ayant une correspondance
anglaise unique sont proposées ; les références indépendantes sont
conservées. En mode `--edit en`, les liens anglais existants peuvent
être examinés directement. Renseigner `decision: approved`,
`replacements: [{"old": "...", "new": "..."}]` et une note documentaire
précisant pourquoi l'URL corrigée est bien celle de la ressource examinée.
Ne renseigner aucune preuve non consultée. Choisir `keep` avec une note
et aucune substitution lorsque le lien est déjà adéquat (en bilingue,
seulement lorsqu'aucune substitution n'est nécessaire).
Le validateur indépendant vérifie la portée et la reconstruction exacte
des références ; il ne prétend pas avoir consulté la ressource. Le
nouveau lien doit être une URL publique HTTP(S). La même revue peut
corriger les métadonnées simples de références existantes identifiées
par une URL publique unique et inchangée. Les candidats
`metadata_candidates` indiquent le champ anglais et sa valeur de départ.
Pour les champs retenus, renseigner dans `review.metadata_replacements`
des objets `{"link":"...","parameter":"authors","old":"...","new":"..."}`,
avec la décision `approved`, la note documentaire et `replacements: []`.
Les champs pris en charge sont authors, date, place, article, work, site,
page et issue. Dans le parcours bilingue, examiner chaque changement
français proposé ; old = new est possible lorsque la valeur anglaise
est déjà adéquate. Une correction d'auteur doit reposer sur les crédits
réellement examinés, jamais sur une suppression mécanique d'une mention
de rôle. Les ajouts ou retraits simples de références ordinaires sont
également examinables. En bilingue, `membership` présente les différences
de liste françaises identifiées par des URL publiques uniques, ainsi que
les références déjà présentes ou absentes en anglais. Dans la revue
approuvée, `additions` contient les paramètres anglais vérifiés d'une
nouvelle référence (dont `link`), et `removals` contient des objets
`{"link":"...","instruction":"..."}` reproduisant la demande utilisateur
spécifique et réelle de retrait. La note explique le changement ; aucune
demande ni consultation ne doit être inventée. Les ajouts sont accolés
aux références conservées, les retraits ne touchent que l'occurrence
désignée et le champ facultatif est omis s'il devient vide. En anglais
seul, cette décision peut être renseignée dans une revue de références
existantes. Les citations, réorganisations, références sans URL unique,
changements mixtes et métadonnées absentes restent hors de ce parcours.
Une correction de lien de citation historique peut être incluse
dans `reference_corrections.quotes.review` uniquement après une demande
utilisateur explicite et spécifique. Recopier l'instruction réelle dans
`citation_change_authorization: {"decision":"explicit_user_request",
"action":"edit","instruction":"..."}` et consigner le motif documentaire
établi après consultation de la ressource. Cette voie ne change que des
URL publiques HTTP(S) existantes et non ambiguës : le texte cité, son
attribution, ses avertissements et les autres métadonnées sont conservés.
En mode anglais seul, cette revue est facultative (`not_requested`) ;
elle ne retient pas les autres corrections. Les remplacements de fichiers
locaux, les changements de passage ou de métadonnées et les nouvelles
citations gardent le parcours documentaire dédié. Aucune instruction
utilisateur ni vérification documentaire ne doit être inventée.

Un changement du titre canonique français ouvre une revue du titre anglais
(`title_correction`). En mode `--edit en`, cette revue est facultative :
ne pas renseigner de décision si le titre n'est pas concerné. Pour un
renommage, choisir `decision: approved`, `new_title` et une note
éditoriale précise. Pour conserver le titre après examen, choisir
`decision: keep` et une note. Le plan différentiel ordinaire contient
le déplacement de la page existante, éventuellement suivi des corrections
de contenu déjà examinées. Aucun nouveau circuit d'autorisation n'est
nécessaire. La redirection directe conservée à l'ancien titre maintient
les liens entrants fonctionnels, y compris les liens français en
intervention anglaise seule. Les liens argumentatifs directs des parents
anglais importés sont actualisés dans le même plan, y compris sur les
parents qui n'ont pas d'autre correction à publier. Les libellés, les
avertissements et les citations restent intacts. Le déplacement (ou sa
réutilisation vérifiée) précède les mises à jour dépendantes ; un refus
de déplacement diffère uniquement les pages qui en dépendent. Les
parents simultanément renommés ou soumis à une autre réorganisation
relationnelle, les occurrences ambiguës et les liens extérieurs au
graphe importé ne sont pas automatiquement réécrits ; les redirections
assurent la continuité. Avec `--edit both`, le même plan actualise
aussi les liens interlangues français existants dont l'ancienne cible
correspond au titre anglais renommé. Il conserve tous les autres
champs français tels qu'ils existent au moment du plan, y compris les
corrections du checkpoint français. Un lien absent n'est pas ajouté
et une cible indépendante n'est pas écrasée. Les renommages anglais
sont exécutés avant les écritures françaises qui en dépendent ; les
conflits anglais indépendants n'empêchent pas les liens déjà prêts
d'avancer. Avec `--edit en`, aucune actualisation française n'est
préparée ni autorisée. Une collision de titre ou un conflit local est différé, sans
suppression ni recréation de la page. Pour le moment, les titres de
destination contenant un séparateur d'espace de noms (deux-points)
sont différés par prudence.

Lorsque la revue française change une relation, `relation_corrections`
propose les ajouts, retraits et changements de titres affichés dont les
cibles anglaises ont été retrouvées sans ambiguïté dans le snapshot.
Compléter `relation_corrections.review` avec `decision: approved`,
`note` (motif éditorial, en anglais pour le résumé de modification) et
`labels`, un dictionnaire indexé par champ anglais puis titre anglais.
Par exemple : `{"justifications":{"Existing argument":"Corrected label"}}`.
Les retraits n'exigent pas de libellé. Une relation déplacée d'une famille
à une autre conserve ses avertissements existants ; les deux côtés du
placement sont préparés ensemble. Les liens indépendants déjà présents
en anglais sont conservés. Une cible non résolue, une occurrence ambiguë,
une relation historique non canonique ou un réordonnancement des liens
retient le différentiel relationnel du seul parent concerné, sans retenir
ses autres corrections prêtes. Aucun renommage de page ni création de
page anglaise n'est déclenché par cette revue.

```bash
./wikidebia workflow-publish DEBAT
./wikidebia workflow-publish DEBAT --confirm-preflight-sha256 EMPREINTE_DU_PLAN
```

Sans plan déjà autorisé, la première commande prépare le plan de
publication ordinaire sans écrire sur le wiki. La seconde confirme une
seule fois les corrections du lot. Une relance sans nouvelle empreinte
réutilise une autorisation applicable déjà acquise. Le moteur existant reprend les champs déjà équivalents, conserve les
modifications indépendantes présentes sur le wiki et diffère les pages
absentes ou dont un champ sélectionné a divergé. Il ne les recrée pas.
Le résumé de modification décrit uniquement le delta restant. La révision
courante est vérifiée à l'écriture. Le même Work conserve le plan et ses
journaux ; une interruption d'un plan autorisé ou partiellement exécuté
n'exige pas une nouvelle autorisation lorsque le plan reste identique.
Une nouvelle revue ou un nouveau périmètre d'écriture exige le plan
ordinaire correspondant. Les champs différés restent dans le plan.
En mode bilingue, les corrections différentielles et les créations
d'arguments manquants peuvent coexister. Les plans différentiels déjà
préparés ou autorisés restent prioritaires. Après la vérification d'un
lot de créations anglaises et des liens interlangues français, le
parcours prépare automatiquement les insertions dans les parents
anglais existants, sans transférer l'autorisation de création aux
écritures sur ces parents. Une reprise conserve les créations et
corrections déjà exécutées. Les relations mixtes permettent de traiter
les cibles connues indépendamment des nouvelles occurrences à traduire ;
les retraits, déplacements et correspondances ambigus restent différés.
Lorsque toutes les corrections examinées et les insertions nécessaires
sont résolues, le Work se clôt sans créer de release bilingue fictive ;
une revue sans changement à publier n'exige pas d'autorisation d'écriture.
Restent hors de cette portée les liens extérieurs au graphe importé,
certaines corrections combinant renommage et réorganisation d'un parent,
les réorganisations complexes, la prose structurée, les modifications
de passages cités historiques et les opérations documentaires non
prises en charge ci-dessus. Ne pas assimiler le plan différentiel à une
release bilingue complète.

## Continuité proportionnée et sauvegarde privée

Une production longue doit rester reprenable sans dépendre de la conversation.
Les défauts reproductibles du kit sont corrigés dans le code générique et
validés sur une branche de développement. Les données éditoriales d'un Work
ne sont pas des correctifs du dépôt public.

1. Reprendre en priorité le Work local avec `./wikidebia resume`.
2. Si le Work manque, rechercher les sauvegardes disponibles. Ne pas restaurer
   une sauvegarde ancienne par-dessus des données locales divergentes.
3. En l'absence de données éditoriales récupérables, repartir des pages
   publiques. Les anciens reçus manquants ne constituent pas une obligation de
   reconstitution historique.

Pour un Work possédant déjà son workspace, ou pour une intervention
`--edit en` ayant importé le snapshot bilingue et ouvert sa revue,
une sauvegarde facultative peut être conservée sur un stockage privé
explicitement choisi, hors du dépôt :

```bash
./wikidebia continuity-sync DEBAT --save --snapshot-root /stockage-prive/WORK/latest
```

Le répertoire parent doit exister. Le stockage doit réellement être persistant
et accessible depuis les sessions de reprise (volume monté ou dossier privé
géré par le propriétaire). La commande ne fournit pas elle-même ce stockage
et n'effectue aucun transfert GitHub. Elle conserve le workflow, le workspace,
les décisions et copies de corpus utiles, les plans et preuves disponibles, et
le paquet de revue en attente lorsqu'il correspond. Les copies transactionnelles
obsolètes et les répertoires privés de configuration sont exclus. Les copies
de corpus scellées restent intactes. Pour `--edit en`, la sauvegarde
conserve le build bilingue et la revue différentielle, sans créer de
workspace français. Lors de la reprise dans un autre répertoire, les
chemins locaux standards du plan différentiel sont rebasés en mémoire,
sans modifier la configuration conservée ni son empreinte. Les contrôles
ordinaires du plan restent applicables.
Le manifeste SHA256SUMS existant couvre
les fichiers sauvegardés ; aucun certificat supplémentaire n'est créé.

Pour récupérer les fichiers dans un nouvel environnement :

```bash
./wikidebia continuity-sync DEBAT --restore --work-id WORK --snapshot-root /stockage-prive/WORK/latest
./wikidebia resume --debate-id DEBAT --work-id WORK
```

Sans chemin explicite, la restauration examine `continuity/DEBAT/latest/`.
Elle vérifie l'intégrité de la copie et son identité, sans exiger de rejouer
la succession des anciennes publications. Elle n'écrase aucun fichier local
divergent et n'effectue aucune écriture wiki. La présence de fichiers restaurés
ne constitue pas une attestation d'achèvement du Work ; les contrôles du
workflow repris et les révisions distantes actuelles demeurent applicables.
Une projection ne contenant que les preuves de publication n'est pas un
workspace exploitable. Les snapshots historiques non reconnus doivent être
examinés comme sources de données, pas adoptés comme états courants.

La sauvegarde est recommandée aux moments où des décisions coûteuses viennent
d'être acquises, mais n'est pas obligatoire pour poursuivre le chantier. Ne pas
imposer un commit public après chaque phase, ni arrêter un Work simplement
parce qu'aucun stockage durable n'est configuré. Ne jamais pousser les dossiers
d'exécution, les secrets ou les données éditoriales privées dans le dépôt
principal.

Le parcours historique `continuity-sync DEBAT` et son option `--check`
restent disponibles pour projeter et vérifier une succession de publications
signées lorsqu'un audit ou une sauvegarde historique complète est explicitement
nécessaire. Ils ne sont pas un préalable à la reprise ordinaire ni à la
reconstruction depuis les wikis.

Exemple :

```text
Revue du graphe préparée.
191 placements doivent être analysés par ChatGPT.

Envoyez ce fichier à ChatGPT :
outgoing/revenu_de_base_graph_review.zip

Après correction, placez le ZIP rendu dans `incoming/`, puis lancez :
./wikidebia review-import
```

Après le retour de ChatGPT, placer le ZIP corrigé dans `incoming/` puis lancer :

```bash
./wikidebia review-import
```

Si plusieurs paquets de revue valides sont présents, la commande indique les identifiants disponibles ; utiliser alors `./wikidebia review-import <debate_id>`.

Le kit vérifie le paquet, installe uniquement les fichiers autorisés, finalise et applique la revue, puis poursuit automatiquement jusqu'au prochain point éditorial. Aucun SHA-256 n'est à recopier manuellement.

L'état courant est consultable avec :

```bash
./wikidebia workflow-status revenu_de_base
```

## Contrat des paquets

Un paquet de revue contient uniquement :

- `REVIEW_PACKAGE.json` : provenance et empreintes ;
- `INSTRUCTIONS.md` : consignes de la revue ;
- `editable/` : seuls fichiers que ChatGPT peut modifier ;
- `context/` : sources nécessaires en lecture seule.

Le retour doit conserver exactement cette structure. Les fichiers de contexte, le manifeste et les instructions ne peuvent pas être modifiés. Les fichiers supplémentaires sont refusés. Les chemins dangereux, liens symboliques et paquets provenant d'un autre débat, d'un autre Work ou d'une ancienne revue sont refusés.

La création du ZIP utilise un remplacement atomique : une interruption ne peut
pas substituer une archive partielle à la dernière archive complète. Si le ZIP
complet a été écrit mais que l’enregistrement suivant de `workflow.json` a été
interrompu, la reprise le réadopte uniquement lorsque l’identité du débat et du
Work, les versions, l’empreinte complète de la base, chaque fichier éditable,
chaque contexte et les compteurs correspondent exactement. Sinon le ZIP
orphelin est ignoré et reconstruit depuis la base courante.

`outgoing/` est une zone privée exclue de Git. Aucun secret, cookie, fichier Pywikibot privé, configuration locale ou état de publication n'est inclus par les listes blanches de revue.

## Points éditoriaux orchestrés

Le cycle courant couvre successivement :

1. **revue combinée graphe + titres** : placements/relations, suppressions/fusions/déplacements, titres canoniques et titres affichés ; son réimport déclenche immédiatement le **checkpoint 1 graphe/titres** ;
2. **revue de contenu** : rubriques, mots-clés et documentation française ; l’introduction et les résumés des pages `preexisting` sont préservés par défaut, mais un delta explicitement autorisé sélectionne la valeur finale correspondante ; son réimport déclenche le **checkpoint 2 contenu** ;
3. **contrôle final de la source française publiée** (réutilisation des décisions de classification, vérification des écarts et des preuves) sur les [révisions publiées du wiki français](GUIDE_TRANSLATION_REVIEW.md#revue-de-normalisation-sur-le-wiki-français) ;
4. traduction et documentation anglaises, avec revue de fidélité intégrée et recherche d'`established-name=` lorsqu'elle s'applique. Les passes sémantiques séparées sont facultatives, réservées aux difficultés réelles (TRN-024, TRN-034).

Si une revue intégrée ou une passe sémantique facultative trouve une erreur certaine, corriger seulement son périmètre. Avec le registre historique 1.2, chaque constat certain comporte `page_id` (`debate` pour la page principale), `field` et `issue`. Le contexte `reviews/en/semantic_scope.json` reste disponible pour les audits facultatifs par page ; les passes acquises des charges sémantiques inchangées restent conservées. Ne pas programmer automatiquement une nouvelle passe ni exiger un reçu distinct. Les corrections localisées et la préparation des pages indépendantes peuvent avancer pendant une attente documentaire. `semantic_ready_working.json` est une projection locale de travail, non une approbation du corpus. Les anciens paquets, reçus et constats restent lisibles. Un défaut de titre, un doublon connu ou une lacune documentaire ne doit différer que les pages concernées lorsque leurs dépendances le permettent ; les règles de citations différées s'appliquent aux nouveaux arguments admissibles. La publication progressive conserve ses propres validations et le consentement explicite au périmètre.

La commande existante `workflow-status` expose aussi un aperçu local progressif calculé à la demande à partir de la projection et du registre sémantique existants : les pages localement validées après revue intégrée sont rendues en mémoire par le générateur canonique lorsque tous leurs titres liés sont localement validés. Un titre validé peut être utilisé même si le contenu de son argument attend encore une citation ; aucun lien ni occurrence n'est retiré. Un titre non validé ou en collision diffère uniquement les pages qui en dépendent. Les pages anglaises existantes restent des obligations de réutilisation, sans réécriture. La liste du premier lot éventuel respecte Debate-first. L'aperçu ne crée ni fichier de rendu final, ni reçu, ni autorisation et n'effectue aucune requête réseau. Le même aperçu distingue maintenant les pages rendables et les pages dont les citations passent le contrôle littéral sur le dernier index public complet disponible. Une absence d'index ne diffère que les pages comportant des citations ; un doublon exact diffère les pages concernées. Le périmètre de comparaison reste la projection locale disponible, et non le corpus complet. Le premier lot local peut être assemblé en mémoire avec les octets du rendu et les empreintes sémantiques recalculées par le validateur indépendant. Aucun reçu supplémentaire n'est créé. Les revues portables à revérifier sont signalées ; la validation finale du wikicode, l'état distant, les liens français et l'autorisation de publication restent à traiter.


Si un ancien Work arrive après convergence avec un registre documentaire anglais incomplet au regard du contrat final, l'orchestrateur n'attend plus l'échec de `translated-copy` : il rassemble toutes les lacunes dans un paquet `en_documentation_correction` où seul `sources_en_working.json` est modifiable. Il conserve le reçu 1.1 valide, puis réutilise automatiquement les deux passes acquises si la revue refinalisée du même Work porte exactement la même charge sémantique. Les contrôles documentaires et de publication restent applicables. Cette reprise est également préventive pour les nouvelles revues : les mêmes champs sont contrôlés avant l'application de la revue intégrée.

Après validation du paquet combiné graphe/titres, le workflow publie le premier checkpoint avec des résumés personnalisés. Après validation de la revue française de contenu, il publie le second checkpoint, également avec des résumés personnalisés, avant toute traduction anglaise. Après finalisation de la revue anglaise intégrée sans constat bloquant, l'application, le rendu et la construction `release_ready` restent automatiques. Le parcours final s'arrête désormais à `publication_prepared` : le Work scelle sa baseline bilingue, construit les plans signés, préflight les pages en lecture seule et conserve l'aperçu. Aucune publication finale n'est autorisée à cette étape. Après vérification humaine du préflight, la commande `./wikidebia workflow-publish <debate_id> --confirm-preflight-sha256 <sha256>` recharge les plans exacts, relit les cibles, puis publie les créations anglaises et les seuls ajouts interlangues français ; le `release-copy` n'est installé qu'après succès. Une collision définitive et localisée sur un Argument anglais apparue après l'approbation du préflight est enregistrée dans l'autorisation existante sans modifier le plan approuvé ; le moteur indépendant vérifie à nouveau la page avant toute écriture et diffère le conflit s'il persiste. Les autres pages peuvent avancer. Les conflits sur le Débat, les changements français avant autorisation, les contrôles généraux et les observations incertaines restent bloquants, sans rouvrir la traduction ni les convergences déjà scellées. Les autres écritures pré-W11 restent limitées aux actions structurelles explicitement demandées.

## Commandes avancées

Toutes les primitives existantes restent disponibles (`corpus-review-graph --prepare/--finalize`, `corpus-promote`, `corpus-workspace-review`, `corpus-workspace-content-review`, `corpus-workspace-translation`, `corpus-workspace-semantic-convergence`, etc.). Elles constituent la couche d'audit/debug et restent autoritatives ; l'orchestrateur ne fait que les enchaîner et résoudre automatiquement leurs confirmations mécaniques.
## Blocage technique avant une revue

La validation initiale distingue désormais les anomalies éditoriales différables des erreurs structurelles. Un titre importé à reformuler n’empêche pas la création du paquet de revue des métadonnées. En revanche, un cycle, une relation invalide ou une incohérence d’occurrence reste bloquant.

Dans ce cas, l’utilisateur n’a pas à rechercher un rapport sous `.state/`. Le programme affiche les principaux diagnostics et crée automatiquement :

```text
outgoing/<debate_id>_initial_validation_diagnostic.zip
```

Ce fichier peut être envoyé tel quel à ChatGPT pour diagnostic. Après correction du kit ou des données, relancer exactement la même commande `./wikidebia workflow ...` : la validation bloquée est réessayée et le workflow reprend automatiquement.
## Appliquer une revue du graphe avec actions distantes

Lorsqu’un ZIP de revue rejetée contient des décisions structurelles explicites, utilisez :

```bash
./wikidebia review-import <debate_id> --execute-graph-actions
```

Cette commande valide d’abord la projection locale complète, préflight toutes les pages distantes concernées, puis applique dans l’ordre les modifications des pages mères, les redirections des doublons et les suppressions non fusionnées. Les actions possibles sont `remove`, `merge_redirect`, `move` et `relation_change`. Un doublon est remplacé par `#REDIRECTION [[Destination]]` et le résumé de la page mère mentionne `[[Destination]]`. Les résumés génériques `Corrections` ne sont pas utilisés. Après succès, une nouvelle revue complète du graphe est automatiquement préparée.


## Transaction de réimport et reprise

À partir du kit 2.16.8, un `review-import` reste transactionnel jusqu’à une frontière distante. En 2.16.13, la publication française après `fr_content_review` constitue elle aussi une frontière distante irréversible attestée. La revue n’est donc pas considérée comme définitivement consommée tant que l’avancement mécanique suivant n’a pas réussi. En cas d’échec, le workflow, la base revue et les artefacts mécaniques créés pendant la tentative sont restaurés ; le même ZIP peut être réimporté.

Les actions de graphe exécutées explicitement avec `--execute-graph-actions` constituent une frontière irréversible : si les écritures distantes ont réussi, leurs plans et reçus restent autoritatifs et le workflow reprend depuis l’état post-action au lieu de prétendre revenir avant les écritures.

## Compatibilité des composants lors de `upgrade`

À partir du gestionnaire 2.16.8, chaque composant est autoritatif pour sa propre version : `wikidebia-normes` pour `norm`, `wikidebia-validator` pour `validator`, et `wikidebia-kit` pour `kit`. Les autres numéros répétés dans leur `VERSIONS.json` sont des informations de provenance et ne doivent plus forcer le reconditionnement d’un composant inchangé. Les garde-fous portent sur la version propre du composant, l’anti-rétrogradation, la révision normative effectivement implémentée et les schémas/capacités déclarés.


### Protection des textes historiques dans `fr_content_review`

Lors d’une reprise de pages existantes, l’introduction et les résumés historiques sont préservés par défaut. Le paquet peut enregistrer des suggestions sans les appliquer. Après consentement valide, le texte final autorisé devient la valeur éditoriale sélectionnée pour tous les contrôles structurels, le verrou, le changeset, le rendu, le checkpoint 2 et la traduction ; l’historique demeure la provenance. Une portée structurée d’introduction peut limiter précisément les sous-parties ajoutées/modifiées/supprimées/réordonnées et les règles de création ne s’appliquent qu’aux portions réellement ajoutées ou substantiellement réécrites. Lorsqu’un delta historique est précisément demandé dans le ZIP, `review-import` exige une action propriétaire explicite : relancer le même paquet avec `--authorize-historical-changes` crée hors du ZIP une preuve scoped et permet la modification dans la même `fr_content_review`. L’absence historique d’un résumé demeure une absence sauf création nominativement autorisée. Le delta autorisé est publié au checkpoint français n°2, sans troisième publication.

## Publication française après la revue de contenu

La réussite du paquet `fr_content_review` déclenche automatiquement le rendu d’un checkpoint français sans `interlangue`, son préflight distant et son exécution avec les résumés MediaWiki individualisés. Après succès ou attestation `no_changes`, la revue de normalisation se fait sur les révisions publiées. Son reçu est requis avant la création du paquet `en_translation_review`. Pour un ancien Work dont le brouillon anglais est déjà ouvert, utiliser la reprise décrite dans le [guide de traduction](GUIDE_TRANSLATION_REVIEW.md#revue-de-normalisation-sur-le-wiki-français).

## Diagnostic automatique des validations bloquées

Tout échec du validateur lancé par le workflow produit automatiquement dans `outgoing/` un paquet `<debate_id>_<rapport>_diagnostic.zip`. Le terminal peut rester volontairement concis, mais ce ZIP contient l'inventaire **exhaustif** des erreurs (`ERRORS.json`, `ERRORS.txt`), le rapport complet et les fichiers de contexte directement référencés par les diagnostics. Il peut être transmis tel quel à ChatGPT ; aucune recherche manuelle sous `.state/` n'est requise.



### Préflight documentaire pendant la revue anglaise

Avant de sceller la revue anglaise, le kit applique aux sources de `data/sources_en_working.json` les contrôles de métadonnées correspondant aux règles de rendu `WDV-DOC-002`, `WDV-DOC-003`, `WDV-DOC-005` et `WDV-DOC-009`. Le rapport `reports/en_documentary_review_preflight.json` identifie l'ID de la source, le champ, la valeur et la correction attendue. Les anomalies certaines de format (pagination ou date machine) sont distinguées des arbitrages de fond (date de consultation, identité contradictoire, vraie nature d'une édition ou numéro de collection). Un numéro de collection suspect dans `issue` est un avertissement, pas une conversion automatique. La vérification intervient avant la convergence sémantique et ne modifie jamais une citation historique ni un titre anglais validé. Le rapport est inclus comme contexte facultatif dans les paquets de reprise de traduction.

### Attente documentaire des citations anglaises

Si le premier ZIP contient `reports/en_quote_documentary_pending.json`, ses lignes de citations doivent rester vierges et inchangées. Le retour des autres traductions est enregistré comme brouillon `quote_documentary_required`, sans finalisation. Après complément documentaire hors Codex, reprendre le même workflow ; le nouveau ZIP conserve les valeurs déjà traitées et précise les secondes revues nécessaires. Une consultation courante des attestations est requise avant finalisation et avant les écritures. Le guide du résolveur détaille la compatibilité V1 et la synchronisation enrichie.

### Accès à la demande et reprise locale

`workflow-status` reste une lecture locale. Le workflow normal n'exécute plus de diagnostic d'accès bilingue préalable : une opération locale n'a pas besoin de comptes bot valides. Une extraction distante, un préflight de publication ou une écriture utilisent leurs propres contrôles d'accès, d'identité et de droits. Le diagnostic explicite `./wikidebia doctor --check-auth` reste disponible ; son résultat n'est ni une autorisation, ni un prérequis pour avancer.

Un ancien statut `blocked_access_preflight` est réconcilié localement vers la phase effective, sans fabriquer ni renouveler de reçu. Les anciens diagnostics sont conservés comme observations historiques. Les checkpoints français, l'autorisation finale et les gardes de révision restent obligatoires lorsque leurs opérations sont réellement exécutées. Une revue déjà préparée est retournée sans nouvel accès distant si aucun checkpoint ni transition n'est à reprendre.

### Reprise d'une publication déjà autorisée

Après la première confirmation explicite, relancer le même `workflow` ou `./wikidebia workflow-publish DEBAT` suffit. Le kit retrouve l'autorisation existante, y compris dans le journal d'une migration interrompue, sans demander à l'agent de recopier son empreinte. Il vérifie la liaison au Work, à la release inchangée et aux plans autorisés. Avec les deux reçus d'écriture valides, la reprise n'effectue plus d'écriture distante. Sans autorisation existante, une préparation reste en attente de la première confirmation. Une empreinte explicitement fournie conserve son sens et doit toujours correspondre.

En publication finale anglaise, une erreur de révision strictement locale sur un Argument est enregistrée comme page différée dans le journal de progression ; le kit traite les autres Arguments autorisés au lieu de demander une intervention immédiate. La reprise conserve les créations réalisées. Ne pas traiter chaque collision en relançant manuellement une publication par page. Les conflits restant à résoudre empêchent seulement l'attestation complète du lot et l'ajout final des liens français. Les erreurs générales et le débat principal conservent leurs gardes.
