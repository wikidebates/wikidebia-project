# Guide d'extraction récursive des graphes

## Objet

`./wikidebia graph-extract` lit un débat déjà présent sur un wiki MediaWiki et produit une photographie locale de son graphe argumentatif. La commande ne crée, ne modifie, ne déplace et ne supprime aucune page.

Elle suit uniquement :

1. les `arguments-pour` et `arguments-contre` de la page `Débat` ;
2. les `justifications` et `objections` de chaque page `Argument` ;
3. les redirections nécessaires pour retrouver les titres canoniques.

Une page portant un paramètre `débat détaillé` reste dans le graphe, mais constitue par défaut une frontière. Le débat sous-jacent n'est jamais ouvert automatiquement.

Avant le parcours, la page Débat elle-même est contrôlée. Si sa cible anglaise
déclarée existe, l'extraction s'arrête immédiatement et produit la preuve
`traduction_du_débat_requise=false` ; le workflow éditorial termine alors sans
créer de corpus ni retraduire le débat.

De même, toute page Argument française qui déclare une cible anglaise au moyen de
`interlangue={{Lien interlangue|langue=en|page=…}}` est considérée comme déjà
traduite. L'arête entrante et le titre anglais sont conservés, mais les
justifications et objections de ce nœud ne sont plus parcourues : cette branche
est déjà prise en charge par la page anglaise existante.

## Commande minimale

```bash
./wikidebia graph-extract "Dieu existe-t-il ?"
```

Le dossier par défaut est :

```text
.state/graph-extract/dieu_existe_t_il/
```

## Reprise après interruption

Chaque page lue est enregistrée immédiatement dans `.cache_pages/`. Une nouvelle exécution avec le même titre et le même dossier réutilise ce cache. Le parcours logique est recalculé, mais les pages déjà acquises ne sont pas relues à distance.

Depuis l’extracteur 1.3.0, les pages absentes du cache qui appartiennent à une
même profondeur sont préchargées par groupes MediaWiki. Cela réduit fortement le
nombre d’allers-retours sans changer l’ordre en largeur, les limites de profondeur
ni la résolution des redirections.

```bash
./wikidebia graph-extract "Dieu existe-t-il ?"
```

Pour invalider le cache :

```bash
./wikidebia graph-extract "Dieu existe-t-il ?" --force-refresh
```

## Sorties

La commande produit :

- un registre JSON du graphe ;
- un CSV des pages uniques ;
- un CSV des relations ;
- un rapport Markdown ;
- un audit Markdown ;
- un manifeste SHA-256 ;
- un ZIP audité ;
- un snapshot du wikicode de la page Débat et de toutes les pages Argument ;
- un `snapshot_manifest.json` associant les fichiers locaux aux titres, URL, révisions, horodatages et chaînes de redirection.

Le snapshot est l'entrée de `./wikidebia corpus-init-from-snapshot`. L'extracteur lui-même reste strictement en lecture seule et ne crée aucun corpus.

## Options principales

```text
--output-dir CHEMIN       choisir un dossier de sortie situé dans l'installation
--cache-dir CHEMIN        séparer le cache des résultats
--slug TEXTE              imposer le préfixe stable des fichiers
--date AAAA-MM-JJ         fixer la date portée par les noms et manifestes
--max-pages N             arrêter avant une expansion accidentelle
--progress-every N        afficher un état toutes les N pages
--retries N               régler les nouvelles tentatives réseau
--retry-delay SECONDES    régler le délai initial de reprise
--allow-missing           exporter malgré des pages liées inexistantes
--login                   utiliser le compte Pywikibot configuré
--force-refresh           ignorer les pages déjà mises en cache
--max-depth N             limiter la profondeur en arêtes (niveau 1 = profondeur 0)
```

Avec `--allow-missing`, le JSON et le rapport ne conservent pas seulement le titre
absent : `provenance_pages_manquantes` indique pour chaque occurrence son parent,
le type de relation et sa profondeur en arêtes. L’audit reste en échec tant qu’une
page manque, mais le diagnostic permet de la créer puis de reprendre sans enquête
manuelle dans tout le graphe.

Sans `--max-depth`, le parcours récursif reste illimité. Avec
`--max-depth 4`, les arguments principaux et les quatre générations de relations
suivantes sont conservés ; les relations qui partiraient vers la profondeur 5
sont comptées mais ne sont ni suivies ni ajoutées au graphe extrait.

L'option suivante suit les relations locales d'une page frontière, sans ouvrir le débat sous-jacent :

```text
--follow-local-relations-at-dedicated-debate
```

Le contrôle des traductions existantes est actif par défaut. Pour reconstruire
un débat déjà publié, l'option suivante poursuit le parcours français au-delà
de ces frontières tout en vérifiant les cibles anglaises déclarées :

```text
--follow-local-relations-at-existing-english-translation
```

Exemple de reprise depuis les pages publiques :

```bash
./wikidebia graph-extract "Titre exact du débat" --follow-local-relations-at-existing-english-translation --force-refresh
```

Le dossier par défaut est alors `.state/graph-extract-bilingual/<slug>/`.
Le snapshot conserve les pages françaises et, dans `snapshot/pages/english/`,
le wikicode et la révision des pages anglaises liées et vérifiées. La liste
`existing_english_pages` du manifeste associe ces pages à leur titre français
canonique. Les cibles anglaises inexistantes restent des traductions manquantes ;
une cible existante ne certifie pas l'achèvement de sa revue éditoriale.
Les frontières des débats dédiés restent inchangées. Ce mode est en lecture
seule ; il ne valide ni ne publie de corrections. Ne pas le confondre avec
le snapshot ordinaire utilisé pour une première traduction.

Pour préparer le contexte local à partir de cette extraction, utiliser le
constructeur de corpus existant, sans écraser un build récupérable :

```bash
./wikidebia corpus-init-from-snapshot .state/graph-extract-bilingual/<slug>/ --debate-id <debate_id>
```

Le corpus est un `graph_draft`. Les sources FR et EN sont copiées dans
`imports/fr/` et `imports/en/` avec le même identifiant de nœud lorsque
les pages se correspondent. Le rapport `reports/import_report.md` relève les
classifications absentes et les correspondances anglaises ambiguës ; il ne
constitue pas une revue éditoriale complète. La provenance existante porte
les révisions et les empreintes des imports, sans inventer d'ancien Work.
Les sources restent des références historiques : ne pas les éditer comme
des sorties ni assimiler cet import à une autorisation de publication.
Si des identifiants historiques sont encore disponibles dans le registre du
corpus installé ou les états publiés, le constructeur conserve ceux qui
correspondent sans ambiguïté aux titres et redirections observés. Il réserve
les anciens identifiants, même pour les pages hors du graphe reconstruit.
Les correspondances contradictoires sont signalées dans le rapport d'import ;
un nouvel identifiant est alors attribué. L'absence d'inventaire historique
n'interdit pas la reconstruction. Un ancien état illisible ou dont
l'empreinte est divergente ne constitue pas une preuve d'identité.

Le moteur de comparaison d'une release validée exploite les imports
reconstruits des pages sélectionnées. Dans ce cas, il utilise les révisions
du snapshot courant plutôt que de rattacher les nouveaux identifiants à
d'anciens reçus par leur seul numéro. Il ne planifie aucun retrait implicite ;
les fichiers historiques ne sont pas modifiés par la comparaison. Les
modifications humaines postérieures au snapshot restent examinées par
les contrôles ordinaires du moteur de mise à jour.

Pour limiter une reconstruction à des pages déjà identifiées, ajouter
`--editorial-scope-file titres-fr.json` au workflow `--edit`, avec
`--snapshot` pour réutiliser une extraction locale. Le fichier contient une
liste JSON de titres canoniques français, dont celui du débat. Le périmètre
est enregistré dans le Work lors de l'initialisation. Les reprises
réutilisent cette sélection.

Le kit vérifie les empreintes de l'extraction complète et contrôle les
relations entre les seules pages retenues. Un cycle interne bloque le Work.
Un cycle du parcours extérieur est signalé dans le rapport d'import.
Une page retenue accessible uniquement par des liens extérieurs reste
disponible pour la revue des titres et du contenu. Aucun argument principal
n'est ajouté au débat pour la rattacher. Les liens extérieurs sont conservés
dans le wikicode historique, avec leur cible et leur libellé. Les pages
extérieures ne figurent pas dans le plan de mise à jour.

Dans la revue combinée du graphe et des titres, les libellés historiques
restent inchangés par défaut. Une correction explicite d'une occurrence
interne portant déjà un libellé littéral peut être renseignée dans
`relation_label_changes` du registre des titres : `id` (`root:<occurrence_id>`
ou `edge:<edge_id>`), `source_text`, `proposed_text`, `rationale`. Le premier
checkpoint applique uniquement les corrections non ambiguës ainsi revues,
y compris en cas de renommage de la cible. Aucun nouveau reçu ou point de
validation n'est demandé. Les relations extérieures restent hors correction.

Le workflow `--edit fr` réutilise les revues et checkpoints français
ordinaires à partir de cette extraction. Avec `--edit both`, le checkpoint
français fournit aussi un rapport différentiel de préparation anglaise.
La publication anglaise différentielle et l'isolation des conflits
résiduels restent à raccorder. La commande de comparaison reste en lecture
seule.

## Authentification

La lecture d'un wiki public peut fonctionner sans fichier d'identification. `--login` exige en revanche `private/pywikibot/user-config.py` et la configuration privée habituelle.

## Statut des données produites

Les fichiers sont des données d'extraction et de provenance, non un corpus `release_ready`. Ils ne remplacent ni la revue sémantique du graphe, ni la génération bilingue, ni le validateur, ni le kit de publication.

## Niveaux, profondeurs et occurrences

L’extracteur 1.3.0 conserve les distinctions introduites par la version 1.2.0 :

- le **niveau**, numéroté à partir de 1 pour un argument principal ;
- la **profondeur en nombre d’arêtes**, égale au niveau moins un ;
- le niveau minimal d’une page unique ;
- le niveau maximal atteint par une occurrence réutilisée ;
- les occurrences dépliées par chemins, qui peuvent être plus nombreuses que les pages et les relations.

Les champs principaux sont :

```text
niveau_minimal_maximal_pages_uniques
niveau_maximal_occurrences
profondeur_maximale_en_aretes
occurrences_argumentatives_depliees_par_chemins
occurrences_depliees_par_niveau
arguments_par_niveau
```

Le rapport Markdown contient une table « Nombre d’arguments par niveau ».
`arguments_par_niveau` compte les pages Argument uniques selon leur niveau minimal ;
les occurrences réutilisées par plusieurs chemins restent présentées séparément.

Chaque nœud expose aussi `traduction_anglaise_requise`. Le compteur
`pages_arguments_a_traduire` exclut les frontières dont la cible anglaise a été
vérifiée. En mode ordinaire, ces nœuds servent à maintenir le lien entrant ;
en mode reconstruction, leurs relations locales sont également parcourues.

Une ligne de niveau contenant des occurrences mais aucune page unique est normale lorsque toutes ces occurrences réutilisent des pages déjà rencontrées à un niveau inférieur.

## Feuilles et frontières

Le rapport distingue :

- `pages_sans_sortie_dans_graphe_extrait` : toutes les pages sans relation conservée ;
- `pages_terminales_reelles` : les feuilles ordinaires ;
- les frontières `débat détaillé`, dont les relations locales sont volontairement non suivies.
- les frontières `traduction anglaise existante`, dont la cible anglaise est
  conservée et dont les relations locales sont volontairement non suivies.

Les relations ignorées aux frontières sont des informations de périmètre, non des avertissements. Les vrais avertissements restent réservés aux fallbacks, pages manquantes autorisées ou structures inhabituelles.

## Régénérer les rapports sans relire le wiki

Après une mise à niveau du kit, relancer la commande initiale sans `--force-refresh`. Le cache `.cache_pages/` est réutilisé et seuls le graphe analytique, les rapports, l’audit et le paquet local sont reconstruits.

## Compatibilité des champs historiques

L’extracteur 1.2.0 conserve les champs historiques avec leur valeur 1.0.0 afin de ne pas casser les scripts existants. Ces champs sont dépréciés parce que leur nom employait « profondeur » pour un niveau commençant à 1. Les nouveaux développements doivent utiliser uniquement les champs explicites `niveau_*` et `*_en_aretes`.


## Orchestration éditoriale de haut niveau

La commande `workflow` exige un graphe portant la preuve de ce contrôle. Un
cache plus ancien est réextrait automatiquement ; un snapshot fourni
explicitement mais antérieur à l'extracteur 1.2.0 est refusé, afin qu'une
traduction ne puisse pas démarrer sans ce préflight.

Pour l'usage normal d'un débat qui doit être préparé puis traduit, préférer :

```bash
./wikidebia workflow "Titre exact du débat"
```

La commande enchaîne les opérations mécaniques et produit automatiquement les paquets de revue sous `outgoing/`. Après chaque retour de ChatGPT :

```bash
./wikidebia review-import <debate_id>
```

Voir `GUIDE_EDITORIAL_ORCHESTRATION.md`. Les commandes détaillées restent disponibles pour audit/debug.
