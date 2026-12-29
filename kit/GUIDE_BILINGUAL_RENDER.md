# Rendu bilingue déterministe

```bash
./wikidebia corpus-workspace-render <debate_id> --work-id <work_id> --confirm-translation-sha256 <sha256>
```

La commande crée `rendered-copy/`, rend les pages et les citations verrouillées, verrouille le graphe et exécute la validation. En mode intégral (par défaut), le rendu bilingue couvre toutes les pages. En mode sélectif explicitement approuvé, la population et les liens proposés sont limités à la projection scellée, avec vérification indépendante des valeurs françaises conservées et des obligations des pages EN réutilisées. Les liens préexistants hors sélection ne sont ni retirés ni réécrits. Voir le [guide du périmètre](GUIDE_TRANSLATION_RELEVANCE.md). Le rendu local ne constitue jamais une écriture sur les wikis ni une autorisation de publication.

Les pages anglaises ne contiennent aucun nom de modèle ou de paramètre français. `Quote` est rendu avec ses paramètres anglais. Dans le parcours IA, `quote`, `date` et `place` peuvent être localisés. Pour une traduction publiée vérifiée, les valeurs documentaires proviennent de l’édition anglaise attestée.
