# Guide de traduction anglaise contrôlée — Kit 2.16.32

Pour les noms de pages français et anglais, appliquer aussi la
[revue des titres canoniques](GUIDE_CANONICAL_TITLE_REVIEW.md) : une phrase par
nom, avec contrôle avant finalisation et publication. La fidélité à la source
ne dispense pas de cette revue ; les citations et résumés restent inchangés.

> Les règles ci-dessous sont cumulatives et ne dépendent pas d’un numéro `*_revision`. Cette architecture cumulative a été formalisée par la révision 1.2.54.

Dans un Work de débat, la traduction anglaise commence après le verrouillage complet des métadonnées et du contenu français et la revue de la version publiée sur le wiki français. Le travail de traduction se fait dans le même workspace éditorial, à partir de `content-reviewed-copy/`. Le mode intégral reste le défaut. Une [projection sélective](GUIDE_TRANSLATION_RELEVANCE.md) n'est admise qu'après demande explicite et scellement du périmètre avant les travaux EN ; elle ne réduit pas la revue française. Pour une [traduction autonome](GUIDE_DIRECT_TRANSLATION.md) d'arguments demandés sans Work, employer le dossier source spécifique et ses preuves ; ne pas fabriquer de normalisation de débat.

Pour la reprise d'un import français publié à conserver intégralement, voir
[le gel de source pour traduction](GUIDE_TRANSLATION_SOURCE_PRESERVATION.md).
Ce gel n'est pas une nouvelle validation documentaire du contenu français.

## Revue de normalisation sur le wiki français

Après publication du contenu français, le workflow prépare la revue et s'arrête à `french_normalization_required`. Dans le parcours direct, ou après un gel de source publiée, utiliser la commande suivante.

```text
./wikidebia corpus-workspace-translation <débat> --work-id <work> --prepare-normalization
```

Le registre de revue fournit le titre et l’adresse publique de chaque page du wiki français, ainsi qu’un lien vers le rendu de la révision à relire. Le relecteur consigne son identité et le résultat de chaque contrôle de la [norme active](../norms/normative_reference/01_normes/WIKIDEBIA_NORME_ACTIVE.md). Le registre couvre le graphe et ses cibles directes, les titres canoniques et affichés, les résumés, les rubriques, les mots-clés, l’introduction, la documentation, la structure MediaWiki, les protections historiques et les règles propres au débat. Ce contrôle ne constitue pas une troisième revue éditoriale complète. Pour les rubriques et les mots-clés, le registre réutilise automatiquement les décisions individuelles du verrou de classification et du vocabulaire approuvé lorsqu’elles couvrent exactement les pages publiées : statut `reused`, empreintes et identifiants dans `prior_review_evidence`. Un verrou incomplet ou un import préservé ne donne pas cette attestation. Pour le graphe, consigner la vérification visuelle déjà faite après le premier checkpoint et les éventuels changements depuis ; ne pas recommencer une revue sans changement. Remettre au destinataire des liens publics ou le contenu utile de la revue, jamais seulement un chemin local.

Pour chaque critère, renseigner `status` et `note`. Conserver `reused` pour les seuls critères dont la preuve est calculée par le kit. Employer `checked` pour un contrôle effectué, `exception` pour une exception éditoriale motivée ou `not_applicable` lorsque la règle ne s’applique pas à ce corpus. La note précise le résultat ou la décision et les pages ou preuves concernées. Si une anomalie demande une correction, consigner `requires_changes`, publier la correction selon le parcours français puis reprendre la revue sur la nouvelle base. La conservation autorisée d’un texte historique peut justifier une exception. Une vérification documentaire ne peut être attestée que si elle a été faite.

Relancer `workflow` ou `corpus-workspace-translation --prepare` sur le même Work. Le kit vérifie en lecture seule que les révisions courantes du wiki correspondent à celles de la revue et scelle le reçu avec l’empreinte de la source locale. Une page manquante, une révision divergente, un critère oublié ou une exception sans motif bloque la préparation. Un brouillon anglais existant sur la même source peut recevoir ce reçu sans écraser la traduction déjà saisie. Pour un ancien ZIP de revue encore attendu, préparer et compléter seulement le registre français, puis réimporter le ZIP original : le rattachement se fait dans la transaction, sans changer les fichiers de base avant la vérification de leurs empreintes. Une revue anglaise déjà finalisée et scellée avant cette évolution ne doit pas être réécrite ni recevoir une attestation rétroactive fictive ; son application conserve son empreinte et reste soumise aux contrôles existants de convergence et de publication. Toute nouvelle revue ou réouverture exige le reçu français. Si la source française elle-même a changé, l’intégrer au parcours français avant de préparer la nouvelle revue.

La publication anglaise requiert ensuite la confirmation explicite du propriétaire sur le préflight de publication.

## 0. Protocole de lots pour la traduction

La traduction est une adaptation idiomatique et documentaire, pas une substitution mot à mot. Elle est effectuée dans l'ordre suivant :

1. **Lot Debate** : la page `Debate` complète constitue un lot autonome, avec son introduction, ses titres, ses sections, ses keywords, ses liens Wikipédia anglais et toute sa documentation anglaise.
2. **Unités de travail Argument** : le kit estime le volume à partir du texte français, des citations, de la documentation et de la complexité. Un objectif indicatif de 8 000 mots pondérés sert à regrouper les pages sans plafond de nombre de pages. Les arguments simples peuvent être traités par dizaines ou centaines. Le score n’est pas une note de qualité ; les unités déjà préparées dans un Work sont conservées.
3. Une page Argument est entièrement achevée dans le même lot : canonical title, displayed title, summary, sections, keywords, `established-name=` éventuel, citations et références.
4. Vérifier le sens et l'orientation de chaque argument pendant sa traduction, à partir du résumé français, des citations, justifications et objections disponibles. Poursuivre les autres unités sans attendre une clôture séparée.
5. Harmoniser terminologie, titres, vocabulaire, noms consacrés, références et citations au fil du travail. La finalisation contrôle le corpus et ses dépendances ; seules les anomalies réelles demandent une correction. Aucune attestation globale générique supplémentaire n’est requise.

Le volume est un repère de planification non bloquant. Il ne limite ni la taille d'un lot de publication, ni celle d'une page particulièrement longue.

## 0.1 Règle source-authoritative et métadonnées FR→EN

Avant de constituer le corpus à traduire, `graph-extract` contrôle d'abord le
paramètre `interlangue` de la page Débat française. Si la page anglaise existe,
le workflow s'arrête avant la création du corpus. Il contrôle ensuite chaque
page Argument française. Une cible déclarée avec
`{{Lien interlangue|langue=en|page=…}}` devient une frontière : le lien est
conservé et le travail s'arrête à ce nœud, sans retraduire la page ni parcourir
ses relations locales. Le rapport d'extraction inventorie ces frontières et
leurs titres anglais.

Ces décisions sont consommées automatiquement par toute la chaîne : les
arguments marqués `reuse_existing` sont absents de la revue de traduction, du
verrou de contenu anglais, du rendu anglais et des lots de publication. Leur
page française conserve cependant son lien interlangue vers le titre anglais
canonique vérifié.

Pour les pages qui restent réellement à traduire, le corpus français validé est
la source éditoriale. Une autre page anglaise éventuellement trouvée pendant la
recherche ne sert pas de source pour le texte, les titres, le plan, `progress`,
les avertissements, les références ou les relations. Les contrôles techniques
distants nécessaires à une future publication restent séparés de cette règle.

Lorsqu’un résumé français est marqué `historical_existing` avec décision `preserved`, sa forme historique préservée reste autoritative même si elle ne satisfait pas les règles de rédaction d’un nouveau résumé. Avec `authorized_change`, la valeur française finale autorisée dans `fr_content_lock.json` devient au contraire la source autoritative de la traduction, sans que cette autorisation ne requalifie les autres textes historiques. La traduction anglaise doit rester fidèle à ce texte et les exigences de création ne doivent pas être utilisées pour l’allonger ou le réécrire silencieusement. Lorsqu’il est `historical_absent`, `summary=` reste absent en anglais.

Traduire les métadonnées réellement présentes, sans appliquer les valeurs de création par défaut :

- `avancement` : `Ébauche`→`Draft` ; `Débat en construction`→`Debate under construction` ; `Débat construit`→`Constructed debate` ;
- `avertissements-titre` du Débat : `Titre non standard`→`Non-standard title` ; `Titre à simplifier`→`Title to simplify` ; `Titre à expliciter`→`Title to be explained` ;
- `avertissements-débat` : `Débat sensible`→`Sensitive debate` ; `Débat saugrenu`→`Fanciful debate` ; `Débat redondant`→`Redundant debate` ; `Débat déséquilibré`→`Unbalanced debate` ; `Plan à améliorer`→`Plan to improve` ; `Débat généré par IA`→`Debate generated by AI` ;
- `avertissements-titre` de l'Argument : `Titre désavantageux`→`Disadvantageous title` ; `Titre peu clair`→`Unclear title` ; `Titre incomplet`→`Incomplete title` ; `Titre trop long`→`Too long title` ;
- `avertissements-argument` : `Argument sensible`→`Sensitive argument` ; `Argument saugrenu`→`Fanciful argument` ; `Argument potentiellement illégal`→`Potentially illegal argument` ; `Argument généré par IA`→`Argument generated by AI`.

Un paramètre absent en français reste absent en anglais. Une valeur non reconnue déclenche une revue ; elle n'est pas traduite par approximation. Pour un champ multiple, traduire chaque valeur présente dans le même ordre.

Pour `related-debates`, partir uniquement des débats connexes français et vérifier l'existence de chaque page anglaise correspondante. Ajouter seulement les cibles anglaises vérifiées comme existantes ; ne rien inventer et omettre le paramètre si aucune cible anglaise n'existe.

Avant de clore le lot, refaire une passe distincte de vérification FR→EN : métadonnées exactes, absence de défauts ajoutés, débats connexes vérifiés, sens et polarité conservés, anglais idiomatique, aucun wikicode français résiduel, références anglaises réelles et contrat `Citation`→`Quote` respecté.

## 1. Préparation

```bash
./wikidebia corpus-workspace-translation <debate_id> --work-id <work_id> --prepare
```

La commande exige un workspace au statut `fr_content_applied` et une préparation anglaise `ready_for_translation`. Elle produit :

- `reviews/en/translation_review.json` ;
- `data/sources_en_working.json` ;
- `audits/en_translation_inventory.json` ;
- `audits/en_translation_inventory.md`.

Le registre couvre la page Debate, chaque argument actif, le vocabulaire contrôlé français–anglais et les sources anglaises. Aucune traduction automatique n’est appliquée.

### Contraintes, pas patron mécanique

Les exemples, lots déjà validés et champs de revue sont des garde-fous. Ils ne doivent jamais servir de modèle lexical ou rhétorique à reproduire automatiquement. Chaque argument est interprété à partir de sa page française et des sources pertinentes.

### Résumé historiquement absent

Si le résumé français est absent et cette absence est attestée par la source verrouillée, laisser `summary` vide dans la fiche de travail. La finalisation conserve `summary=None`, omet le paramètre dans le rendu et n’exige ni ratio, ni expression de force, ni attestations stylistiques de résumé.

## 2. Revue à compléter

La page Debate reçoit un titre canonique, `topic`, `expanded-topic`, des sections, des keywords, une introduction structurée, des articles Wikipédia anglais vérifiés et une documentation classée selon sa contribution réelle, sans quota par paramètre. Une source couvrant les deux positions est placée dans la rubrique neutre.

Chaque argument reçoit un titre canonique et un displayed title idiomatiques, des sections exactement équivalentes aux rubriques françaises, des keywords issus du vocabulaire bilingue et une documentation anglaise adaptée. Lorsqu’un summary français existe, son équivalent anglais doit être substantiellement équivalent. Un ratio de longueur anglais/français hors 0,60–1,45 invite à vérifier l'équivalence dans la revue ordinaire, sans blocage numérique ni demande de dérogation. Lorsqu’il est historiquement absent et attesté comme tel, aucun summary anglais n’est créé et aucun ratio n’est calculé. La traduction vérifie explicitement la polarité du raisonnement : le titre seul ne suffit pas lorsqu'il peut être ambigu ; le summary français lorsqu’il existe, les citations, justifications et objections disponibles servent à confirmer si l'argument soutient ou combat la thèse parente.

Les relations, occurrences, orientations et profondeurs sont linguistiquement neutres : elles ne peuvent pas être modifiées pendant cette phase.

Pour le `summary`, traduire le raisonnement directement lorsque le français l’expose directement, sans ajouter de tournure `according to X` ou `X argues that`. Ne pas supprimer une attribution nécessaire ou historiquement présente dans la source verrouillée ; la traduction reste fidèle. Dans la revue sémantique, justifier toute attribution qui serait indispensable au sens.

### Références anglaises

Pour les nouvelles notices anglaises, `metadata.authors` contient un nom vérifié par élément, sans annotation de rôle (`(ed.)`, `(eds.)`, `with`, etc.) ni coordination de plusieurs personnes. Les conjonctions faisant partie du véritable nom d’un organisme sont conservées. Le rendu `authors=` sépare les noms par `, `. Ne pas modifier une attribution historique verrouillée sans autorisation ni déduire automatiquement un auteur de la mention d’un collaborateur.

Une référence française n'est **jamais traduite comme notice anglaise**. Pour chaque référence française pertinente, rechercher si une version anglaise réelle existe : édition ou traduction anglaise publiée, publication originale anglaise, version anglaise officielle d'une page ou d'un rapport, version audiovisuelle anglaise officielle, ou autre équivalent documentaire vérifiable.

Si cet équivalent existe, enregistrer et citer **la version anglaise elle-même**, avec son titre publié, son éditeur/diffuseur, sa date, son lien et ses autres métadonnées vérifiées. Ne jamais traduire librement le titre ou recopier les métadonnées françaises comme si elles appartenaient à une édition anglaise. Si aucune version anglaise n'existe, ne pas transférer cette référence au seul motif qu'elle existe en français.

Chaque page anglaise fait en outre l'objet d'une **recherche indépendante de nouvelles références anglophones**. La documentation anglaise doit refléter la littérature réellement disponible en anglais et peut donc différer de la sélection française tout en conservant une profondeur et une qualité comparables. Pour la page Debate, toutes les références doivent être réellement disponibles en anglais. Pour les pages Argument, la politique linguistique générale demeure symétrique à celle du français ; une éventuelle source non anglaise est sélectionnée indépendamment selon cette politique, jamais produite par traduction artificielle d'une notice française.

Pour toute source nouvellement enregistrée, `verification` utilise directement le format canonique du registre documentaire : `status`, `verified_at`, `primary_source`, `notes`, puis les attestations applicables (`language_verified`, `authorship_checked`, etc.). `primary_source` est une décision documentaire explicite et ne doit pas être inventé. Les anciens paquets déjà préparés qui utilisent `checked_at`, `method` et `note` restent lisibles ; au moment de la projection finale ces clés sont normalisées vers `verified_at` et `notes`, et l'absence historique de classification `primary_source` devient explicitement `null` au lieu d'être transformée arbitrairement en `true` ou `false`. Un nouveau paquet ne doit plus émettre ce format historique.

La finalisation anglaise contrôle désormais directement les métadonnées qui seront exigées dans le registre final, avant toute convergence sémantique. Toute bibliographie utilisée sur la page Debate renseigne `document_kind` et classe son usage comme `foundational_work` ou `broad_synthesis`; une source trop étroite est retirée de la bibliographie générale au lieu d'être requalifiée artificiellement. Pour les sources Web et vidéo, tout auteur conservé doit avoir `authorship_verified=true`. Une égalité auteur/site est revue explicitement : le nom du site n'est pas recopié comme auteur en l'absence d'une responsabilité distinctement créditée.

Pour compatibilité avec un Work déjà convergé sous une version plus ancienne, la garde pré-application inventorie toutes les lacunes documentaires en une seule fois et ouvre `en_documentation_correction`. Ce paquet rend uniquement `data/sources_en_working.json` éditable ; les textes et preuves sémantiques restent en lecture seule. Après correction, la revue est refinalisée. Les deux passes 1.1 sont réutilisées si le kit recalcule une charge sémantique strictement identique dans le même débat et Work, avec un reçu et une nouvelle revue intègres. Le reçu original et ses empreintes ne changent pas. Une modification sémantique ou un reçu non réutilisable impose deux nouvelles passes.

### Citations importées

Chaque modèle `{{Citation}}` français importé est inventorié avec un identifiant stable. Si la citation contient des artefacts de l'éditeur visuel qui peuvent être supprimés mécaniquement, la fiche anglaise présente `text_for_translation`, un texte de lecture dérivé du champ original. Traduire ce texte nettoyé, sans recopier les balises inutiles. Le champ `source` reste exactement identique pour la provenance et les preuves documentaires ; ne modifier ni les mots cités ni les protections de syntaxe utiles. Le seul paramètre d'avertissement canonique du modèle français est `avertissements`. L'ancien nom erroné `avertissements-citation` est un alias d'entrée historique uniquement : il est corrigé au rendu français sans modifier les valeurs ni les imports/verrous ; les deux noms simultanés requièrent une revue. La projection anglaise utilise `{{Quote}}` et traduit obligatoirement tous les noms de paramètres selon le contrat du wiki anglais : `citation→quote`, `auteurs→authors`, `ouvrage→work`, `numéro→issue`, `localisation→location`, `édition→publisher`, `lieu→place`, `lien→link` et `avertissements→warnings`; les noms `article`, `volume`, `page` et `date` sont identiques dans les deux langues.

Dans le parcours IA, `quote`, `date` et `place` peuvent être localisés. Le lieu d’édition emploie la forme anglaise établie lorsqu’elle existe (`Genève` → `Geneva`) et conserve la forme linguistiquement neutre (`Paris`). Le lexique des formes usuelles est indicatif et non exhaustif. Toute nouvelle finalisation avec un lieu non vide exige `translated_place` et `place_translated_or_language_neutral=true` ; pour une modification hors lexique, ajouter `place_review_note` expliquant l’équivalence géographique. Les anciens brouillons doivent compléter cette revue, sans refaire les autres champs ni perdre les preuves publiées ; les revues déjà scellées restent inchangées. Les autres valeurs documentaires et leur ordre restent inchangés, sauf exceptions documentaires déjà contrôlées ; `warnings` reçoit une seule fois `AI-translated quote`, après un avertissement préexistant avec le séparateur exact `, `. La date traduite désigne la même date. Un paramètre français sans équivalent anglais déclaré bloque la finalisation.

Un lien `archive.is` peut être remplacé par l’URL originale exacte incluse dans le lien. Un lien `file://` peut être remplacé par une URL HTTP(S) publique valide du même document. Dans `documentary_parameter_overrides`, renseigner `verification_url` (la cible exacte), `same_resource_verified=true`, `verification_note` (comparaison réellement effectuée) et `verification_method` : `identical_file_sha256` avec `source_file_sha256` et `target_file_sha256` identiques, ou `bibliographic_match` avec `matched_document_title` et `matched_document_detail` (auteur, édition, pagination, identifiant, etc.). La valeur française, la cible, le motif et les éléments comparés restent consignés. Les contrôles hors ligne vérifient la structure et la cohérence de cette preuve, pas la réalité de la consultation ; si l’identité est incertaine, ne pas remplacer le lien. Le validateur contrôle indépendamment la transformation autorisée.

Le parcours de traduction publiée vérifiée est décrit dans le [guide du résolveur](GUIDE_QUOTE_RESOLVER_BRIDGE.md) et le § 7.4 de la norme consolidée. Les propositions entièrement attestées et exactement récupérées par le kit avant le ZIP ne nécessitent aucune nouvelle revue documentaire ou retraduction. Conserver leurs preuves, décisions et valeurs ; ne compléter que les attestations réellement manquantes, notamment la seconde revue motivée des faibles ratios. Isoler les anomalies sans rouvrir le travail acquis ni les résoudre spontanément dans Codex. Sélectionner les autres propositions attestées avant la mémoire générique ; conserver la preuve de l'occurrence, l'édition anglaise et les revues distinctes des droits et de complétude. La notice cite l'édition anglaise vérifiée et n'ajoute pas d'avertissement IA. Contrôler les doublons sur toutes les citations finales, indépendamment du fournisseur ou de la provenance. Aucun résultat documentaire n'autorise à lui seul la publication. La règle s'applique aux nouvelles finalisations ; les revues historiques scellées conservent leur contrat. Avec un registre enrichi, respecter le plan `reports/en_quote_documentary_pending.json` : lignes réservées inchangées, autres champs traduits, retour au statut draft. Le workflow conserve ce travail sous `quote_documentary_required` et reprend les seules citations lorsque les preuves sont disponibles hors Codex. Le ZIP de continuation `reports/en_quote_documentary_resume.json` conserve les champs acquis et indique les secondes revues encore nécessaires. Les droits de conservation et de transfert sont distincts de ceux de publication. Voir les procédures du guide du résolveur ; ne pas déclencher une nouvelle recherche de droits dans le mandat de traduction.

Les dates historiques françaises numériques (`15/06/2011`, `24.08.2018`, `11/2020`) et les mois abrégés (`17 nov. 2021`) sont comparés à la date anglaise à précision égale : une date au mois ne devient pas une date au jour. Une date source non reconnue ou impossible bloque la finalisation et demande une revue, au lieu de contourner silencieusement le contrôle. Une valeur numérique historique conservée strictement à l’identique reste admise.

**Convention obligatoire pour le seul paramètre `date` du modèle anglais `{{Quote}}`** : toute date complète (jour, mois, année) exprimée sous forme traduite utilise le format britannique `D Month YYYY`, avec le mois anglais en toutes lettres et sans suffixe ordinal. Exemples : `18 novembre 2026` → `18 November 2026` ; `1er janvier 2025` → `1 January 2025` ; `14 juillet 1789` → `14 July 1789`. Ne pas utiliser `November 18, 2026`, ni conserver un mois français. Les dates incomplètes et les formes historiques numériques inchangées conservent les règles précédentes : aucune précision n'est inventée. Cette exigence ne modifie ni les dates dans le corps des pages, ni les autres paramètres.

## 3. Finalisation

Avant d’exécuter `--finalize`, contrôler au cours du travail les équivalents anglais réels des références françaises projetées, la recherche de nouvelles références anglophones et la recherche autonome de `established-name=` dans la littérature anglophone. Les contrôles inter-unités sont intégrés au travail courant et à la finalisation, sans fiche de clôture distincte. Ces opérations de recherche ne sont pas toutes déductibles automatiquement du wikicode final : elles restent des obligations éditoriales même lorsque le validateur ne peut en vérifier que les traces structurées disponibles.

```bash
./wikidebia corpus-workspace-translation <debate_id> --work-id <work_id> --finalize
```

La finalisation vérifie notamment :

- la couverture exacte de tous les arguments actifs ;
- l’unicité et l’autonomie des titres canoniques anglais ;
- le caractère propositionnel des displayed titles ;
- la possibilité de conserver le titre canonique comme displayed title lorsqu’il est déjà le plus clair ;
- pour tout displayed title distinct, l’équivalence sémantique et le gain réel de lisibilité ;
- la correspondance des sections avec les rubriques françaises ;
- la correspondance des keywords avec le vocabulaire contrôlé ;
- la limite de 25 % pour un même jeu exact de keywords ;
- l’équivalence substantielle des introductions et des summaries lorsqu’ils existent, ou la préservation attestée de leur absence historique ;
- la couverture exacte des citations françaises, la préservation de leurs paramètres, l’équivalence des dates et l’avertissement de traduction ;
- la langue et la vérification des sources anglaises ;
- l’absence de doublon documentaire entre orientations et l’attribution des vidéos YouTube ;
- la présence des attestations éditoriales requises ;
- les anomalies éditoriales explicitement signalées et non résolues.

La revue et le registre documentaire anglais sont scellés par SHA-256.

### 3.1 Revue sémantique intégrée et audits facultatifs

Vérifier la fidélité sémantique au cours de la traduction elle-même : sujet, thèse, polarité, portée, modalité, attribution et articulation du raisonnement. La revue individuelle validée suffit pour l'application. Réserver les relectures supplémentaires aux difficultés réelles ; aucune double passe ni aucun reçu de convergence n'est obligatoire. Un constat certain lié au contenu courant reste à corriger dans son périmètre. Les passes déjà réalisées sont conservées dans les registres existants ; les anciens ZIP de revue séparée non retournés peuvent être écartés lors de la reprise, tout en conservant leur historique.

La commande existante `workflow-status` expose aussi un aperçu local progressif calculé à la demande à partir de la projection et du registre sémantique existants : les pages localement validées et sans constat certain non corrigé sont rendues en mémoire par le générateur canonique lorsque tous leurs titres liés sont localement validés. Un titre validé peut être utilisé même si le contenu de son argument attend encore une citation ; aucun lien ni occurrence n'est retiré. Un titre non validé ou en collision diffère uniquement les pages qui en dépendent. Les pages anglaises existantes restent des obligations de réutilisation, sans réécriture. La liste du premier lot éventuel respecte Debate-first. L'aperçu ne crée ni fichier de rendu final, ni reçu, ni autorisation et n'effectue aucune requête réseau. Le contrôle littéral des citations est également calculé sur le périmètre local disponible avec le dernier index public complet, lorsqu'il existe. Les pages sans citations ne dépendent pas de cet index ; les doublons exacts diffèrent les pages concernées. Le validateur indépendant peut vérifier la projection sémantique exacte du premier lot local sans transformer la projection en revue finale. Le contrôle de l'ensemble du corpus, le wikicode final, la revérification des preuves portables, l'état distant et l'autorisation de publication restent distincts.


Exemple :

```bash
./wikidebia corpus-workspace-semantic-convergence <debate_id> --work-id <work_id> \
  --method-family proposition_by_proposition \
  --method "comparaison proposition par proposition" --reviewer "Relecteur A" \
  --note "Comparaison indépendante du sujet, du prédicat, de la force, de la portée et des relations logiques."

./wikidebia corpus-workspace-semantic-convergence <debate_id> --work-id <work_id> \
  --method-family risk_marker_review \
  --method "relecture des marqueurs de risque et des propositions limites" --reviewer "Relecteur B" \
  --note "Relecture indépendante des risques, de l'ouverture, de la conclusion, des conditions et des ancrages concrets."
```

Les commandes ci-dessus restent disponibles pour enregistrer un audit réel lorsqu'il est utile. Si l'audit est déclaré convergé, les critères historiques de deux passes propres indépendantes sur la même charge s'appliquent à cette déclaration. Un audit exact déjà convergé peut accompagner la release ; l'absence de reçu ou d'une seconde passe ne bloque pas la revue intégrée. Ne pas fabriquer de passe ni de reçu.

## 4. Application

```bash
./wikidebia corpus-workspace-translation <debate_id> --work-id <work_id> --apply --confirm-review-sha256 <empreinte>
```

L’application crée atomiquement `translated-copy/`. Cette copie contient notamment :

- `data/en_page_metadata_lock.json` ;
- `data/en_content_lock.json` ;
- `data/en_translation_lock.json` ;
- `data/keyword_vocabulary_bilingual.json` ;
- `changes/en_translation_changeset.json` ;
- les projections anglaises du registre maître ;
- les rapports de validation de la traduction.

Les verrous français et les imports de provenance doivent rester identiques octet par octet. Aucune page sous `output/` n’est créée.

## Ordre des keywords

La traduction conserve terme à terme l’ordre français de pertinence décroissante. Chaque entrée Debate et Argument atteste `keywords_order_preserved_by_relevance=true`.

## Sortie du mode différé

Une revue de traduction validée remplace `translation_status.en=deferred` par `ready`. Elle verrouille les titres anglais, prépare les pages anglaises et réactive les contrôles bilingues. Les liens français sont ajoutés ensuite par une reprise explicite ; ils ne sont jamais anticipés.



## Noms consacrés des arguments anglais

Un `established-name=` anglais n’est jamais obtenu par simple traduction d’un `nom-consacré=` français. Pour chaque page Argument anglaise nouvelle, la revue recherche séparément l’appellation réellement employée dans la littérature anglophone. Elle compare les variantes attestées et ne normalise pas leur construction (`X argument`, `Argument from X`, possessif, etc.). `same_reasoning_confirmed` signifie aussi **même portée** : un nom propre à une sous-variante, à un auteur ou à une étape du raisonnement ne convient pas à une page plus large. Le résultat par défaut reste l’absence de nom ; une valeur n’est verrouillée que si la littérature désigne exactement le raisonnement de la page sous cette appellation. L'existence d'un `nom-consacré=` français sert uniquement de piste pour les requêtes. Une traduction anglaise plausible mais non attestée ne doit jamais être inscrite dans `established-name=`.

## Révision 1.2.57 — validation différentielle FR→EN

En traduction, le français validé est la **source autoritative**. Les règles de forme de création ne sont pas réappliquées rétroactivement au contenu source. Une question, un impératif, un intitulé thématique, un groupe nominal ou une étiquette doctrinale déjà validés en français sont conservés sous une forme anglaise équivalente ; ils ne doivent pas être « réparés » silencieusement. En revanche, une proposition française ne peut devenir un fragment, une question, un impératif ou une simple étiquette en anglais.

Pour chaque `displayed-title`, la revue consigne la forme source et cible et vérifie explicitement : sujet, prédicat, polarité/négation, modalité, attribution, quantificateurs, degré/intensité, temporalité/fréquence, condition/restriction, causalité/concession/comparaison et portée du référent (notamment `a god`/`God`). Si un raccourcissement perd l'un de ces éléments, reprendre le titre canonique plutôt que forcer la concision.

Le **titre canonique** reçoit désormais son propre inventaire sémantique : sa fidélité ne peut pas être déduite de celle du `displayed-title`. Toute perte de conclusion, changement de sujet du prédicat, généralisation, restriction ou modification de modalité dans le canonique bloque la finalisation.

La page `Debate` est contrôlée de la même manière : titre canonique, `topic`, `expanded-topic`, affirmations et distinctions de l’introduction, faits historiques ou actuels, enjeux et fonction des sous-parties sont comparés à la source française. Remplacer une référence par une source anglophone réelle ne permet jamais de supprimer l’information qu’elle étayait.

Le ratio de longueur du résumé reste un **détecteur de risque**, jamais une cible rédactionnelle. Le summary anglais doit traduire tout le raisonnement français et rien de plus ; il ne doit pas ajouter de métadiscours (`the argument`, `this reasoning`, etc.) absent de la source.

`established-name=` est un sous-titre et commence donc par une majuscule ; les keywords ordinaires suivent la capitalisation lexicale contrôlée et ne reçoivent jamais automatiquement le `established-name=` comme mot-clé supplémentaire. Pour une nouvelle page anglaise, les recherches de `established-name=` doivent provenir d'un journal réel ou d'une nouvelle vérification : ne jamais reconstruire artificiellement des requêtes historiques.

## 2.15.35 — marqueurs sémantiques systématiques

Le moteur automatique compare les familles de marqueurs dans les titres canoniques, titres affichés et résumés. Toute perte signalée doit être relue contre le français; une paraphrase idiomatique équivalente peut être justifiée. Le moteur ne corrige jamais le texte.

La validation reste différentielle : une forme historique acceptée dans le français n’est pas normalisée au passage en anglais.



## Correctif 2.15.36 — provenance, Quote et inventaire final

La recherche d’`established-name=` enregistre sa provenance réelle. Une nouvelle page anglaise utilise `actual_log` ou `fresh_recheck`; `historical_reconstruction` ne sert qu'à décrire honnêtement une décision ancienne. Chaque `Quote` est relue de début à fin contre la `Citation` source ; sous un ratio lexical de 0,60, une seconde revue explicite est requise. La release calcule `release/content_inventory.json`, en lie l'empreinte au reçu, puis le recalcule sur l'extraction fraîche.


## Revue structurée et `established-name=`

Pour chaque titre traduit, confirmer explicitement le sujet, le prédicat, la portée et la modalité en plus de l’inventaire général. Pour chaque `established-name=` retenu, résumer séparément la portée du raisonnement de la page et celle de l’appellation attestée ; seule une correspondance exacte est admise. Les signaux automatiques issus des régressions connues servent à orienter la relecture et ne réécrivent jamais le texte.

## Conventions de publication réconciliées 1.2.64

La revue éditoriale reste indépendante de la publication distante. Pour une création anglaise réellement publiée :

- le résumé MediaWiki est `Translation of the French page: [[:fr:X|X]]` ;
- la révision reçoit `chatgpt` et `translated-fr` ;
- `date-création` et `creation-date` sont obsolètes et ne sont jamais générés ni ajoutés à la publication ;
- un nouvel `Argument` anglais ne transporte jamais `initialization=` depuis le wiki français ;
- le paramètre MediaWiki actuel d'appellation consacrée est `established-name=` ; `name=` n'est qu'un alias historique de préservation ;
- une `Quote` nouvellement traduite par IA utilise `AI-translated quote` ; le passage publié attesté ne reçoit pas cet avertissement.

Ces conventions ne changent pas la règle de traduction différentielle : une propriété formelle déjà validée dans la source française n'est pas « réparée » silencieusement en anglais.

### Texte éditorial autour des citations

Le champ français `citations` peut contenir du texte avant, entre ou après les
modèles `Citation`. Cet inventaire est conservé séparément sous `citation_passages`
dans le verrou français, avec un identifiant et un ancrage `before_citation_id`
(`null` pour la fin du champ). Il ne s'agit pas de résumés ni de nouvelles citations.

La revue anglaise fournit pour chaque passage la `source_text` immuable, la
traduction `text`, `equivalent_to_french=true` après relecture effective et une
`review_note` précise. Aucun passage ne peut être omis, déplacé, supprimé ou
transformé en modèle `Quote`. Ces textes entrent dans l'empreinte sémantique et
sont réinsérés à leur position dans les rendus français et anglais.

Un ancien verrou qui omettait ces textes est refusé à la préparation anglaise
ou au rendu. Reprendre les revues et les verrous concernés ; ne pas compléter
leurs empreintes ou attestations à la main. Une source historique incertaine
reste signalée séparément et n'autorise pas une correction silencieuse du passage.

### Vérification différentielle des révisions françaises

Le premier contrôle public vérifie toujours le wikitexte et son empreinte SHA-256 normalisée. Les observations exactes sont conservées dans un reçu local distinct de la revue, `audits/fr-normalization-live-pages.json`. Au contrôle suivant, une requête anonyme fraîche (`rvprop=ids|slotsha1|contentmodel`) vérifie l'identité, la révision et l'empreinte du slot principal sans récupérer le texte déjà contrôlé. Une révision différente, une disparition ou une redirection reste bloquante. Si le reçu ou l'empreinte distante ne permet pas de confirmer l'identité du contenu, le contrôle retélécharge et vérifie intégralement le texte ; l'API REST existante peut également imposer ce parcours. Ce reçu ne remplace ni les décisions éditoriales ni les vérifications de publication.

### Dépendances locales de la projection progressive

Un équivalent lexical incomplet ou ambigu n'écarte que les pages qui utilisent ce concept. Un libellé contextuel incomplet ou divergent n'écarte que sa page mère, identifiée dans la source française. Les entrées inconnues restent signalées pour la clôture globale ; les autres pages conservent leur projection locale. Le registre complet doit toujours être cohérent lors du scellement global. Ne pas modifier artificiellement les entrées en attente pour avancer sur les pages indépendantes.

### Citations différées — publication progressive

Le parcours ordinaire exige d'abord la revue et la publication du contenu français, notamment des rubriques et mots-clés absents. Préserver les textes historiques protégés ne signifie pas préserver une classification absente. La commande interne `--freeze-imported-source` exige désormais `--translation-only`, réservée à une demande explicite du propriétaire de traduction sans correction française ; elle ne peut pas remplacer une revue française dans un workflow ordinaire. Un argument anglais nouvellement traduit et localement validé peut être publié avec les seules citations admissibles déjà disponibles. Les occurrences encore `pending` restent intactes dans le brouillon documentaire, et les pages françaises ne sont pas modifiées hors liens interlangues. Le lot existant conserve les identifiants des occurrences présentes et différées. Quand les passages manquants sont retrouvés, le plan ordinaire peut compléter les pages créées par ce même Work : seul l'ajout d'occurrences différées est permis, avec préservation des citations et des autres champs. Le consentement progressif explicite couvre ces compléments ciblés ; il ne vaut pas adoption d'une page préexistante. Les constats substantiels et les conflits de révision restent traités localement. Un Work peut rester documentairement incomplet alors que ses pages sont déjà publiées. Les passages éditoriaux autour de citations manquantes nécessitent encore un examen.
