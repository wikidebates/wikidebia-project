# Wikidéb’IA — instructions essentielles pour les agents

Ces règles s’appliquent à toutes les sessions. Les procédures spécifiques restent disponibles dans [le guide détaillé](docs/AGENT_PROCEDURES.md) : **lire uniquement la section correspondant à la tâche**, en plus du guide fonctionnel concerné. Ne pas charger par défaut les longues sources unifiées, historiques, corpus ou journaux.

## Secrets et accès

- Dans Codex Cloud, utiliser les variables gérées `WIKIDEBIA_API_TOKEN`, `WIKIDEBIA_FR_BOT_USERNAME`, `WIKIDEBIA_FR_BOT_PASSWORD`, `WIKIDEBIA_EN_BOT_USERNAME` et `WIKIDEBIA_EN_BOT_PASSWORD`. Vérifier leur présence, jamais afficher leurs valeurs.
- Le jeton `WIKIDEBIA_API_TOKEN` ne doit être envoyé **qu’aux API** `fr.wikidebates.org` et `en.wikidebates.org`, dans l’en-tête `x-wikidebia-access`, via les adaptateurs du projet.
- Ne pas chercher les secrets sur le serveur Debian : `private/pywikibot/` y est local, ignoré par Git et ne doit pas être copié dans l’environnement géré.
- Aucun secret, jeton, identifiant sensible, fichier privé, journal brut ou contenu de corpus privé dans Git, les issues/PR, les commandes affichées et les rapports.

## Frontières éditoriales et de publication

- Aucune publication, modification ou suppression wiki sans demande explicite et **contrôles prévus par le kit** (provenance, identité, droits, plan accepté, empreintes, revue humaine et préflight applicables). Un reçu narratif ou un test local ne remplace jamais une preuve scellée. Ne jamais fabriquer recherches, consultations ou attestations.
- Pour les citations anglaises MIA, consulter d'abord `quote_preparation` : réutiliser les preuves complètes déjà sélectionnées, sans rouvrir les recherches de correspondance, l'édition, l'attribution, les droits ou la complétude attestés. Une correspondance `rights=unreviewed` n'est pas une preuve de droits. Isoler les seuls manques ou anomalies, poursuivre les autres champs, ne pas étendre spontanément la mission Codex aux recherches de droits ; ne jamais inventer d'attestation ni contourner la finalisation ou le contrôle des doublons. Pendant la campagne anticipée, préférer le mode `prepared` configuré explicitement.
- Conserver les citations, sources, attributions et résumés existants, sauf demande spécifique de leur modification. Une source introuvable ou non vérifiée ne justifie pas une suppression.
- Dans les créations et corrections documentaires FR/EN, `auteurs=` / `authors=` contient uniquement des noms vérifiés de personnes ou organismes, séparés par `, ` ; un élément de `metadata.authors` correspond à un seul nom. Ne pas y insérer de mention de rôle (`(dir.)`, `(éd.)`, `(ed.)`, `avec`, `with`) ni de coordination entre personnes distinctes. Préserver les conjonctions appartenant réellement à un nom propre et vérifier les rôles avant toute modification ; ne jamais transformer un collaborateur ou directeur en auteur par simple nettoyage de chaîne. Les citations historiques et métadonnées verrouillées restent soumises à leurs contrats de préservation.
- Tout résumé d’argument nouvellement rédigé ou substantiellement réécrit expose directement le raisonnement, dans une voix impersonnelle, plutôt que de rapporter les opinions de ses défenseurs. Relire spécialement les tournures `selon X`, `X estime que`, `X y voit`, `according to X`, `X argues that` : supprimer l’attribution lorsque le raisonnement conserve exactement son sens et sa portée. Les noms d’auteurs restent dans les citations et références, sauf si leur identité est indispensable à la proposition (doctrine précisément attribuée, témoignage, fait historique, résultat dont l’attribution est nécessaire). Ne pas effacer une attribution nécessaire ni transformer une hypothèse en fait établi. Conserver les résumés historiques et la fidélité de leurs traductions. Lors de la revue, vérifier ces deux règles avant scellement.
- Pour les pages françaises existantes, préserver le `titre-affiché` de chaque occurrence même si `page=` change. Omettre les paramètres relationnels facultatifs vides, notamment `|justifications=` et `|objections=`.
- Dans les historiques MediaWiki FR/EN, tout retrait d’une relation argumentative doit être annoncé comme une suppression du type exact (justification, objection, argument pour/contre), avec le motif éditorial réel entre parenthèses, jamais par un simple « Mise à jour des … ». Conserver le lien vers la page retenue en cas de doublon ; ne pas inventer de motif si la décision historique n’en contient pas.
- Séparer strictement brouillon, validation, traduction et publication ; ne jamais déclarer une étape terminée à partir d’un simple paquet, contexte ou candidat documentaire.
- Pour une revue utilisateur, fournir un lien que le destinataire peut ouvrir ou inclure le contenu dans la conversation. Les chemins du workspace, de `work/`, de `outgoing/` ou de `.state/` ne constituent pas une livraison. Voir [Livraison des revues et vérification sur le wiki français](docs/AGENT_PROCEDURES.md#livraison-des-revues-et-vérification-sur-le-wiki-français).

## Vérifications proportionnées pour économiser les crédits

- **Développement local :** commencer par le diff Git et les seuls fichiers concernés ; utiliser `./wikidebia test-changed --base origin/main` pour proposer les tests, puis `--execute` lorsque les chemins proposés existent. Si un chemin de test est absent, corriger la sélection ou exécuter la suite concernée : ne pas relancer en boucle une commande vouée à échouer.
- `git diff --check` reste systématique. Exécuter les tests locaux ciblés après stabilisation des changements, pas après chaque lecture. Les changements transversaux ou sensibles (authentification, secrets, publication, schémas, vérification des signatures) exigent une couverture élargie. **La CI complète des PR et les contrôles de livraison restent obligatoires.**
- Ne pas lancer `doctor --check-api` ou `--check-auth` pour une modification purement hors ligne : ces diagnostics distants se justifient par une opération ou un problème d’accès. Ils ne remplacent jamais les vérifications au moment d’une écriture wiki.
- Réutiliser une preuve de test **uniquement** lorsque le commit, l’arbre Git, les entrées et les conditions de validité correspondent. Ne pas régénérer les reçus de paquet à chaque modification intermédiaire ; les actualiser et les vérifier après les changements définitifs, selon la procédure de livraison.
- Préférer résumés d’échecs, chemins et empreintes aux logs complets. Ne jamais annoncer des crédits/tokens économisés sans mesure réelle du fournisseur.

## Entrée par type de tâche

- **Reprise d’un Work :** `./wikidebia resume` puis passation concise de l’issue/PR, avec commit vérifié. Voir [SESSION_HANDOFF](docs/SESSION_HANDOFF.md).
- **Création française :** `creation-context --stage …` ; pour la suite, `creation-next --corpus …`, puis les guides `kit/GUIDE_CREATION_*.md`. Les recherches, sources, revues et imports restent séparés et vérifiés.
- **Traduction / édition :** sélectionner uniquement les unités et guides pertinents ; appliquer les validations linguistiques et éditoriales prévues.
- **Publication ou mise à jour distante :** lire les guides `kit/GUIDE_PUBLICATION.md`, `kit/GUIDE_REMOTE_EXECUTION.md` et les consignes détaillées applicables **avant** toute action.
- **Mesure expérimentale :** utiliser les protocoles ponctuels dédiés, sans imposer l’instrumentation aux travaux ordinaires ni inférer des économies de crédits à partir des octets.

Pour toute règle spécialisée non détaillée ici, consulter **avant l’action** la section correspondante de [docs/AGENT_PROCEDURES.md](docs/AGENT_PROCEDURES.md). Le présent fichier conserve les interdits et frontières permanents ; le guide détaille les procédures par métier.
