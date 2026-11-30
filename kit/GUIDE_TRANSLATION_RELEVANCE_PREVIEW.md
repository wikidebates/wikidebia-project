# Revue de pertinence FR→EN — aperçu expérimental (#257)

Ce module constitue le premier incrément technique du chantier. Il ne fait
aucune traduction, recherche documentaire, connexion réseau ou écriture wiki.
Il ne change pas le comportement du workflow normal. La norme, les contrôles
bilingues et le plan de publication restent inchangés à ce stade.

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

Elle n'ouvre pas une phase de workflow, ne produit pas de reçu de publication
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

## Raccordements restant à réaliser avant activation

- Le chemin CLI expérimental réutilise déjà les vérifications existantes du
  workspace (`_assert_source_unchanged`, `_assert_content_copy`, `_source_snapshot`).
  Avant activation, lier aussi la décision aux reçus de normalisation et des
  checkpoints français.
- Introduire le paquet de revue de pertinence à la frontière précédant
  `prepare_review` et les recherches de citations. Lier l'autorisation
  propriétaire au Work et au périmètre exact ; ne pas assimiler reviewed_all
  à un consentement. Les déplacements et re-sélections primaires sont déjà
  représentés et vérifiés dans la projection expérimentale.
- Revoir le contrat des relations de page réutilisée et la protection des
  pages déjà publiées. Prévoir la traduction autonome d'une ou plusieurs pages
  et l'insertion indépendante d'une relation dans une page anglaise existante.
- Étendre les schémas, registres, lots, worklists, mémoire, verrous, convergence,
  rendu, manifeste, liens interlangues et validation indépendante au périmètre
  approuvé. Ne pas filtrer seulement la liste de traduction : cela créerait
  des incohérences à la publication.
- Adapter la comparaison et le plan de publication pour qu'une omission
  ne puisse jamais générer de suppression, retrait de lien ou écrasement.
- Aligner les normes et métadonnées de release, puis exécuter les tests
  d'intégration et de non-régression avant toute fusion activant la capacité.

Le module est volontairement non raccordé à la production tant que ces
conditions ne sont pas remplies.
