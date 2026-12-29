# Traduire des arguments publics autonomes

Ce guide concerne les demandes ponctuelles, et non la sélection d'un graphe
de débat. Le workflow bilingue intégral reste le défaut. Aucun exemple ne
doit être exécuté sur le wiki réel sans confirmation exacte du préflight.
Les traductions sont rédigées et revues par l'agent éditorial, pas inventées
par le renderer. Le validateur et le préflight vérifient les paquets distincts.

## Utilisation depuis ChatGPT

Les commandes ci-dessous sont accessibles via le catalogue dynamique MCP : transmettre uniquement le tableau d'arguments après `./wikidebia` à `wikidebia_execute`, puis consulter le résultat avec `wikidebia_process`. Remplacer les redirections shell d'exemple par `--output outgoing/nom-nouveau.json` lorsque la commande le propose (notamment `translation-request`, les revues de lien/insertion, `translation-continue` et `translation-direct-source`). Lire le JSON avec `wikidebia_files` et placer les revues éditées dans `incoming/`. Pour le brouillon autonome scellé, seules les deux données de travail existantes `reviews/en/translation_review.json` et `data/sources_en_working.json` sont modifiables par transfert, avec leur empreinte précédente. Les autres preuves restent en lecture seule. Pour `--collect-quote-index` ou `--refresh-quote-index`, passer littéralement `configured` via MCP ; la racine du résolveur est décidée par l'installation. Aucun nouveau scope ni nouveau droit de publication. Voir le [guide MCP](../deploy/README_MCP.md).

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
créé et aucune page n'est modifiée. Le raccordement aux opérations de traduction, d'insertion et de lien autonome est décrit ci-dessous ; chaque parcours conserve ses preuves et validations propres.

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

## Reprise d’une insertion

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
ne passent pas dans la population de traduction. La finalisation, la convergence, la validation indépendante et la
publication de ce dossier suivent les commandes ci-dessous. Le brouillon
seul n'est pas publiable.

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
