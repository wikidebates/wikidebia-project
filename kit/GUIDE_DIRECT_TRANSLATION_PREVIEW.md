# Demandes directes, liens interlangues et insertions ciblées

Ces trois commandes sont des entrées explicites indépendantes d'un débat et d'un Work. Elles ne changent ni la norme ni la traduction intégrale ordinaire. Elles reprennent les opérations de lecture et de revue de la PR #258, pas ses mécanismes de traduction sélective ni ses auteurs d'écriture distante.

## Demander une traduction autonome

```sh
./wikidebia translation-request --page-titles "Argument FR" --output outgoing/demande.json
./wikidebia translation-request --verify-request outgoing/demande.json
```

La commande lit les pages publiques demandées et les cibles EN déclarées ou proposées avec `--candidate-en "Argument FR" "Argument EN"`. Elle ne suit pas les descendants, ne crée aucun corpus ni Work, ne recherche aucune citation. Une cible absente ne démontre pas l'absence de traduction ; une cible présente exige une revue d'équivalence. Le résultat ne constitue ni une traduction ni une autorisation de la préparer ou de la publier.

## Revoir uniquement des liens interlangues

```sh
./wikidebia translation-request --link-titles "Page FR" "Page EN" --output outgoing/liens.json
./wikidebia translation-link-review --request outgoing/liens.json --output outgoing/revue-liens.json
# Après revue effective, renseigner l'équivalence, le motif et le relecteur.
./wikidebia translation-link-review --request outgoing/liens.json --review incoming/revue-liens-validee.json --output outgoing/apercu-liens.json
```

Les paires peuvent être groupées en répétant `--link-titles`. Les aperçus vérifient les révisions et le HTML EN public, et démontrent un ajout FR interlangue sans changement des autres octets. Un lien correct est inchangé ; un retargeting est refusé.

## Revoir une insertion d'argument dans une page anglaise existante

```sh
./wikidebia translation-request --occurrence-titles "Parent FR" "Argument FR" --candidate-en "Argument FR" "Argument EN" --output outgoing/insertion.json
./wikidebia translation-insertion-review --request outgoing/insertion.json --output outgoing/revue-insertion.json
# Après revue effective des deux équivalences et du contexte logique :
./wikidebia translation-insertion-review --request outgoing/insertion.json --review incoming/revue-insertion-validee.json --output outgoing/apercu-insertion.json
```

Les deux équivalents EN doivent exister. L'aperçu examine les liens entrants directs au parent (100 au maximum) et la descendance de l'argument (250 pages au maximum), contrôle les révisions, la polarité, le contexte et l'absence de cycle, et conserve les autres octets. Un inventaire incomplet, une structure opaque ou un conflit bloque le candidat ; une revue manuelle ne constitue pas un contournement. Le contrôle des liens entrants ne prétend pas énumérer toutes les transclusions indirectes.

## Reprise et limites

Les deux commandes de revue acceptent `--verify-preview` en lieu et place de `--review` pour reconstruire le candidat depuis les observations publiques. `--output` écrit un nouveau fichier JSON, jamais un fichier existant ; sans cette option le JSON est affiché sur stdout. Via MCP, utiliser un chemin sous `outgoing/`, puis lire le fichier par pages si volumineux. Les commandes de revue n'ouvrent aucun adaptateur d'écriture wiki.

Cette livraison n'exécute pas la traduction autonome, l'insertion ni la publication coordonnée sur les wikis. Elle fournit les entrées et les preuves de préparation nécessaires à la reprise de ces parcours. Ne pas appliquer manuellement les aperçus en contournant les gardes ordinaires de publication. Les travaux encore en attente dans #258, dont le mode optionnel `workflow --review-relevance`, devront être réconciliés avec le parcours actuel et le validateur avant livraison.
