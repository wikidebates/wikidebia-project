# Guide de comparaison distante en lecture seule — Kit 2.15.21

## Commande

```bash
./wikidebia corpus-workspace-remote-compare <debate_id> \
  --work-id <work_id> \
  --confirm-release-sha256 <empreinte_de_release-copy> \
  --scope all
```

La commande ouvre les wikis uniquement en lecture. Elle ne vérifie pas les droits d’écriture, ne demande aucune confirmation d’exécution et n’appelle aucune méthode de création, modification, déplacement ou suppression.

## Base historique

Pour chaque langue, l’état publié signé est prioritaire. À défaut, le français est reconstruit depuis `data/import_provenance.json` et les fichiers `imports/fr/`; l’anglais reçoit une base vide explicite lorsqu’il s’agit d’une traduction nouvelle.

## Sorties

Les fichiers sont écrits sous `.state/remote-comparisons/<debate_id>/<work_id>/<comparison_id>/` :

- `baseline/fr.json` et `baseline/en.json` ;
- `read-checkpoint.json`, checkpoint signé après chaque lot de 50 lectures ;
- `remote-inventory.json` ;
- `read-only-events.jsonl` ;
- `update-plan.json` ;
- `plan-validation.json` et `plan-validation.txt` ;
- `comparison-receipt.json`.

Un plan contenant `manual_review` ou `blocked` reste un résultat de comparaison valable mais n’est pas exécutable.

## Reprise après une coupure

Chaque lot MediaWiki terminé est enregistré atomiquement avec les contenus,
révisions, titres, langue, portée et empreinte exacte de `release-copy`. En cas
de coupure, le message d’erreur donne une commande `corpus-workspace-finalize`
exacte contenant le même `comparison_id`. Cette commande vérifie le checkpoint,
réutilise les pages déjà scellées et ne relit que les lots manquants.

Un checkpoint modifié, associé à une autre release, à une autre portée ou à un
autre jeu de titres est refusé. Le reçu final lie l’empreinte du checkpoint et
indique séparément `checkpoint_pages_reused` et `network_pages_read`.

## Cache de validation locale

La validation complète de `release-copy` est mise en cache sous
`.state/validation-cache/remote-update/`, en commun avec la publication.
La clé couvre le corpus et les sources du validateur (hors caches d'exécution),
la commande effective, les chemins de travail et les véritables frontières
de validité des attestations documentaires. Une version de provenance du kit
ou du planificateur ne change pas cette clé. Les politiques d'avertissements
et de métriques propres à la publication restent appliquées à chaque usage.

Le reçu indique `validation_cache_status` et `validation_cache_key`. Un cache
illisible ou incohérent est ignoré et recalculé (`invalid_recomputed`) ; un cache
inaccessible ne bloque pas la validation (`unavailable`). Le rapport positif
doit toujours provenir d'une validation réelle et compatible. Un lien symbolique
ou répertoire inattendu n'est jamais suivi, supprimé ou remplacé. L'ancienne
clé de cache est abandonnée une seule fois lors de cette migration.

## Portée française différée

La comparaison distante ignore les pages anglaises absentes lorsqu’un manifeste 1.2.x pris en charge déclare explicitement `translation_status.en=deferred`. Elle ne doit ni créer d'opération anglaise ni interpréter l'absence de lien français comme un retrait.


Les plans français exclusivement interlangues, composés d'ajouts purs signés et de pages déjà conformes, acceptent un checkpoint contenant un sous-ensemble ordonné exact des opérations. Le kit reprend uniquement les mutations restantes après un refus local d'Argument. Il ne valide pas un état publié partiel et n'étend pas ce comportement aux plans comportant des modifications du graphe ou des opérations destructrices. Le contrôle final des révisions et des balises reste obligatoire.

### Contrôles locaux différentiels

Lorsque le corpus a changé et que la validation complète doit être relancée, la comparaison et la publication transmettent automatiquement au validateur un cache local facultatif, dans le répertoire de cache privé existant. Il mémorise uniquement les empreintes des contrôles indépendants sans constat : ligatures des titres français, langue et typographie des références, et conformité des modèles de liens Wikipédia. La clé tient compte du texte réel, des paramètres contextuels utilisés par le contrôle et des sources effectives du validateur. Un texte modifié, un paramètre pertinent changé ou une modification du code impose le recalcul du contrôle. Tout constat est recalculé ; les contrôles de relations, de cohérence, de conservation historique, de citations, de sources et de graphe restent exécutés. Le rapport est identique avec ou sans cache. Aucune page ni attestation n'est enregistrée dans ce cache. Un cache indisponible, illisible ou désactivé ne bloque jamais la validation ; aucun nouveau geste ni certificat n'est requis.
