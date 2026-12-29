# Traduction FR → EN : périmètre de pertinence explicite

**Par défaut, rien ne change :** `./wikidebia workflow "Titre du débat"` traduit le graphe complet avec les contrôles ordinaires. Pour choisir un périmètre anglais différent, demander avant les travaux anglais :

```sh
./wikidebia workflow "Titre du débat" --review-relevance
```

Le choix est enregistré pour le même Work. Il n'est ni une option globale ni une autorisation de publication. Il ne modifie pas les deux checkpoints français. Ne pas le combiner avec une reconstruction éditoriale `--edit`, ni l'activer rétroactivement sur un brouillon anglais existant.

## Utilisation depuis ChatGPT

Utiliser `wikidebia_discover` (catalogue et aide), `wikidebia_execute` avec les arguments littéraux de la commande, puis `wikidebia_process`. Les fichiers de revue se lisent et se transmettent par `wikidebia_files` dans les racines éditoriales déjà prévues. Exemples : `["workflow","Titre du débat","--review-relevance"]` uniquement sur demande explicite ; `["corpus-workspace-translation-relevance","DEBAT","--work-id","WORK","--review","incoming/review.json"]` pour préparer l'aperçu avant sa confirmation. Ne jamais fabriquer le reçu, utiliser le SHA de l'aperçu réellement revu.

`corpus-workspace-remote-compare-selection` contrôle l'aperçu confirmé à distance en lecture seule ; `corpus-workspace-occurrence-insertion` prépare et valide un paquet additif, puis exige le préflight exact pour toute écriture. Ni l'un ni l'autre n'est une autorisation de publication du débat complet.

## Revue et confirmation

Après les checkpoints et la normalisation française, le workflow s'arrête pour préparer le contexte et la revue locale. Examiner séparément le débat, chaque argument et ses occurrences. Un cas local français peut conserver une portée comparative ou universelle ; la difficulté de trouver une citation anglaise ne justifie pas une exclusion. En cas de doute, inclure. Aucun quota ni élimination automatique des descendants.

```sh
./wikidebia corpus-workspace-translation-relevance DEBAT --work-id WORK
./wikidebia corpus-workspace-translation-relevance DEBAT --work-id WORK --page-id A0001
./wikidebia corpus-workspace-translation-relevance DEBAT --work-id WORK --occurrence-id O00042
./wikidebia corpus-workspace-translation-relevance DEBAT --work-id WORK --review REVIEW.json
./wikidebia corpus-workspace-translation-relevance DEBAT --work-id WORK --review REVIEW.json --confirm-preview-sha256 EMPREINTE
```

Examiner les décisions, y compris les exclusions motivées, les changements de parent explicites, les implications des réutilisations et la couverture de chaque occurrence. La confirmation scelle le périmètre exact dans `reviews/en/translation_scope_receipt.json`. Un périmètre différé ne déclenche aucun travail anglais ; un périmètre exhaustif suit le contrat ordinaire.

Le reçu et la source française verrouillée doivent rester intacts. Une révision antérieure au démarrage ou un élargissement admissible du brouillon en cours passe par `--previous-scope-sha256`, `--revision-reason` et la confirmation de l'aperçu différentiel `--confirm-revision-sha256`. Les travaux acquis sont conservés ; la mémoire de pertinence ne remplace jamais la revue.

## Traduction et rendu

Reprendre le même workflow ; seules les nouvelles pages retenues sont préparées. Pour le brouillon local sélectif, utiliser les commandes :

```sh
./wikidebia corpus-workspace-translation-worklist DEBAT --work-id WORK
./wikidebia corpus-workspace-translation-next DEBAT --work-id WORK
./wikidebia corpus-workspace-translation DEBAT --work-id WORK --finalize
./wikidebia corpus-workspace-translation DEBAT --work-id WORK --apply --confirm-review-sha256 EMPREINTE
```

La relecture sémantique intégrée doit rester fidèle au français ; un audit complémentaire existant est réutilisable s'il porte sur les mêmes valeurs, mais on n'impose pas de passes redondantes. Les règles documentaires et le résolveur de citations restent inchangés ; les preuves et correspondances acquises sont conservées.

Le registre français et les pages exclues restent intacts. La projection anglaise distincte, ses libellés, les verrous et les fichiers générés sont vérifiés indépendamment par le validateur. Le rendu et la release utilisent les commandes habituelles. Pour les demandes ponctuelles hors débat et les seules insertions ou liens interlangues, voir [le guide de traduction autonome](GUIDE_DIRECT_TRANSLATION.md).

## Publication

Le reçu de pertinence et le rendu local ne permettent aucune écriture. La publication sélective utilise le plan bilingue final exact et un préflight confirmé ; elle ne réutilise pas l'autorisation de lots progressifs ordinaires. Elle vérifie les révisions, les comptes, le corpus anglais prévu, les références et les preuves de citations. Les pages anglaises nouvelles sont créées sans réécriture implicite des équivalents existants. Avant toute écriture française, une lecture publique fraîche de l'anglais par API et HTML est obligatoire. Hors périmètre, pas de suppression, retrait de lien ou mise à jour ; les preuves historiques restent conservées sans prétention de nouvelle vérification. La reprise n'autorise que les écritures prévues et attestées.

Le contrôle final exige la visibilité publique des couples sélectionnés. Une interruption se reprend sur le même Work et ses reçus, sans recommencer les pages déjà attestées. Une sélection ne représente ni une traduction exhaustive du débat ni une autorisation de modifier le français.
