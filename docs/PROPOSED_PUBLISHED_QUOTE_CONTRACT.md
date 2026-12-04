# Proposition expérimentale : provenance des citations anglaises publiées

**Historique de conception expérimentale, conservé pour la traçabilité.** Le candidat 1.2.89 / 0.4.106 / 2.16.48 active le contrat dans les deux composants sur la PR de migration ; il ne peut être fusionné ou déployé avant validation complète et export vérifié de ce candidat. Les procédures courantes sont dans le § 7.4 de la norme et `kit/GUIDE_QUOTE_RESOLVER_BRIDGE.md`. Les descriptions de phases inactives ci-dessous retracent les étapes antérieures, pas l'état du nouveau candidat.

## Deux provenances, une seule occurrence source

- Traduction IA : conserver le contrat Citation→Quote existant, y compris
  les métadonnées documentaires françaises conservées et la mention unique
  AI-translated quote. Ne pas modifier les anciens Works ni leurs reçus.
- Traduction publiée : donner la priorité à un passage anglais réellement
  publié, correspondant intégralement à la citation française. La source
  demeure verrouillée ; l'édition anglaise est citée pour elle-même. Aucun
  titre, auteur, pagination, éditeur ou date d'édition ne doit être inventé
  ni transféré mécaniquement de la notice française.
- Le routage MIA reste déterminé par le lien littéral de la Citation.
  Une recherche infructueuse, une panne, une ambiguïté et un reçu absent
  sont des situations distinctes. La modalité anticipée et la modalité
  intégrée réemploient les mêmes reçus. Une traduction IA reste possible
  avec son avertissement si aucune version publiable n'est retenue ;
  un échec technique ne devient jamais une preuve d'absence de traduction.
- Les arguments anglais réutilisés ne sont pas retraduits automatiquement.

## Preuves et décisions distinctes

1. Vérifier le retour du résolveur contre le verrou FR courant, l'empreinte
   de la requête et celle du retour. L'empreinte attendue doit provenir de
   l'exécution de confiance. Le reçu conserve la source stable, la preuve
   de l'occurrence actuelle et historique, le document EN (URL, révision,
   corps et blocs), les coordonnées exactes, les empreintes des fragments
   et la décision linguistique. Ne jamais substituer une autre édition
   ou un extrait raccourci sans nouvelle preuve. Un reçu importé ne
   confère aucun droit et une empreinte ne prouve pas la vérité d'une revue.
2. Reconstituer le texte exact ; conserver les omissions attestées et
   signaler les fragments discontinus par une ellipse explicite […]. Une
   mise en forme nécessaire doit être vérifiée au rendu, sans altérer
   le texte publié. La proposition expérimentale refuse pour l'instant
   les valeurs qui demandent un échappement wikicode.
3. Revue distincte de l'édition : vérifier auteur, titre publié, référence,
   lien EN, date, volume, page, etc. selon disponibilité. Une valeur
   inconnue reste absente après examen. Vérifier les crédits du traducteur
   et conditions d'attribution. Si le modèle ne permet pas de représenter
   une attribution nécessaire, la proposition reste bloquée.
4. Examen distinct des droits de réutilisation du passage exact pour le
   site cible : documenter le fondement (domaine public, licence compatible,
   permission explicite, ou exception de citation examinée), les preuves,
   la date, le responsable et les conditions. Aucun signal automatique
   du site source ne suffit. Ces catégories servent à structurer une
   revue, pas à présumer qu'une exception ou licence s'applique.
5. Contrôler les doublons dans tous les lots et par rapport aux pages
   publiques, pour toutes les citations, y compris les traductions IA.
   Ne pas créer de doublon entre pages distinctes. Un argument partagé
   ne constitue qu'une page. Les doublons historiques ou les conflits
   exigent un choix éditorial explicite ; ni suppression ni réécriture
   automatique de la citation française. Les diagnostics incomplets ne
   garantissent pas l'absence de doublon.
6. Revue de complétude indépendante, contrôles de ratio et de rendu,
   puis convergence sémantique et verrouillage existants. Ne pas confondre
   le statut d'une proposition ou un accord de réutilisation avec une
   autorisation de publication wiki.

## Modification normative et contrôles à activer ensemble

RND-003 : préserver le contrat historique pour IA ; pour une traduction
publiée, permettre la notice EN vérifiée et lier chaque valeur documentaire
modifiée au dossier d'édition et à la source française d'origine.

RND-004 : ajouter AI-translated quote uniquement pour les traductions IA.
Préserver les autres avertissements et ne pas retirer un avertissement
historique ambigu sans examen. Pas d'étiquette IA sur un passage publié
effectivement attesté.

RND-006 : maintenir la distinction entre adaptation documentaire ordinaire
et citation textuelle. Une citation publiée n'est pas une nouvelle traduction
libre d'une notice ou d'un extrait.

WDV-MWK-021 : deux branches explicites ; comparer les valeurs rendues au
verrou et contrôler séparément la provenance, le lien vers l'édition,
l'empreinte du passage et la présence/absence de l'avertissement. Refuser
une preuve inconnue, absente, altérée ou rattachée à une autre occurrence.
WDV-MWK-024 : conserver les revues de complétude, y compris pour les
passages publiés ; le faible ratio demeure un déclencheur de revue.

La compatibilité doit être fondée sur le schéma et les capacités, pas sur
le numéro du kit. Une absence de provenance nouvelle dans un ancien
verrou signifie l'ancien contrat IA, jamais une approbation publiée.
La migration doit mettre à jour simultanément les copies normatives,
catalogues, schémas, exemples, tests, métadonnées de livraison, mémoires
de traduction et gardes de rendu/publication pertinentes. Le validateur
doit vérifier lui-même les preuves structurées, et non seulement faire
confiance à des booléens générés par le kit.

## Portée de la première implémentation

Le module expérimental construit des candidats depuis des handoffs
inspectés et rejette les incohérences d'identité, de fragments, de décision
et de document. Une proposition exige des revues distinctes de l'édition,
des droits et de la complétude. Elle conserve la provenance, propose les
champs de la notice anglaise et n'ajoute pas l'avertissement IA. Elle ne
modifie aucun verrou ni modèle wiki. Les preuves déclaratives doivent être
vérifiées par les relecteurs ; aucun accès juridique automatique, aucune
approbation de publication, aucune règle normative active n'est introduite.

## Preuve autonome et contrôle indépendant

Le contrat pur `wikidebia_published_quote_contract.py` est également embarqué
à l'identique dans le validateur, sous `published_quote_contract.py`.
Le test inter-dépôts vérifie la parité des deux fichiers et leur compatibilité
avec un vrai retour synthétique du résolveur. Le dossier evidence-1 conserve
le candidat complet, la fiche de revue, la projection et les empreintes.
La vérification autonome recalcule la projection, contrôle le lien source
MIA, et exige le verrou FR, la page et l'occurrence reconstruite depuis la
provenance d'import comme entrées indépendantes. Une preuve importée de
l'autre occurrence ou modifiée n'est pas acceptée.
Ce contrat vérifie l'intégrité et les déclarations, non leur véracité. Il
reste expérimental jusqu'au raccordement complet aux verrous, au validateur
MediaWiki et aux contrôles globaux. Aucun changement de norme active ici.

## Intégration du verrou en brouillon

La revue anglaise peut maintenant porter `published_quote_contract` (valeur
`wikidebia-published-quote-evidence-1`) et une citation explicitement marquée
`translation_origin=published_translation` avec son dossier
`published_quote_evidence`. Sans marqueur, le chemin historique IA reste
strictement inchangé; une provenance inconnue ou contradictoire est refusée.
La finalisation reconstitue la projection à partir du verrou FR, de la
provenance d'import et des octets vérifiés de la page. Elle garde les
attestations de complétude et le seuil de seconde revue; la référence et le
texte anglais doivent correspondre exactement à la proposition. Les
champs source sans représentation ne sont pas supprimés silencieusement.
Un doublon exact entre deux arguments du même débat bloque la sélection
si l'un des passages est publié. Le profil est propagé aux verrous EN et
le validateur peut vérifier indépendamment le rendu attendu. Le contrôle
est testé sans accès distant. Le garde-fou ACTIVE=False dans le contrat
commun interdit le rendu canonique et l'acceptation normative de ce profil
jusqu'à la migration active des normes et des contrôles globaux. Ne pas
fusionner la PR dans cet état. Aucune autorisation juridique ou wiki n'est
déduite de ces tests.

## Contrôle des citations anglaises effectivement sélectionnées

Le contrat de l'index public est partagé à l'identique par le kit et le
validateur. Le contrôle final porte sur **toutes** les valeurs Quote du
verrou anglais, traductions IA comprises, et non sur les seuls passages
reconstitués dans les handoffs. Un index EN complet pour le périmètre
littéral, intègre et âgé au plus de 24 h est requis pour le profil publié;
les anciens parcours IA restent compatibles (contrôle sur option).
Le rapport est recalculé à la finalisation, lié aux identités de pages,
aux empreintes des citations, au verrou FR et à l'index, puis vérifié de
nouveau avant application et rendu. L'index sans texte est embarqué une
fois dans le dossier privé de preuves afin que le validateur puisse
recalculer lui-même le résultat, sans accès réseau. Il ne constitue pas
une bibliothèque de textes. Les contrôles d'anciens Works vérifient le
reçu à sa date, sans prétendre que le wiki actuel est identique.
Les doublons exacts entre deux pages du débat ou avec une page publique
bloquent; les variantes aux mêmes mots restent des signaux éditoriaux.
Seule une mise à jour autorisée avec titre et révision exacte permet
l'exclusion de sa propre page; un même titre seul ne suffit pas.
Les doublons historiques sans rapport avec la sélection et les 12 modèles
FR invalides ne bloquent pas arbitrairement une nouvelle page EN.
Aucune garantie concernant le rendu développé ou les chevauchements
partiels sur tout le wiki. Une actualisation avant publication reste à
intégrer; aucun droit ni autorisation de publication n'est accordé.
La migration normative et ACTIVE=False restent inchangés.

Le renouvellement documentaire est indépendant de la convergence sémantique :
le reçu original reste immuable, un nouvel index frais est sélectionné dans
le workspace et le contrôle est recalculé sur la même empreinte de périmètre
avant application, rendu et première autorisation de publication. Un échec
sur un index plus récent ne revient pas à un ancien succès. L'autorisation
conserve le résultat de ce contrôle, y compris lors de ses migrations.
Ce mécanisme ne résout pas encore les reprises après écritures partielles
ni la collecte automatique de l'index ; le profil reste inactif.

## Sélection dans le registre de travail

La commande `wikidebia_published_quote_selection.py` relie désormais les
preuves déjà relues au brouillon anglais existant. Elle ne remplace ni les
revues ni l'autorisation : les occurrences restent pending. Le verrou FR,
l'identité de page et de citation, le fichier de preuve privé et son contenu
sont contrôlés avant l'écriture atomique. La commande ne choisit pas entre
deux preuves et ne remplace jamais une autre traduction en cours. Les
répétitions de la même sélection ne modifient pas les décisions prises depuis.
L'index peut être sélectionné en même temps par son empreinte, mais il est
recontrôlé à la finalisation. La reprise des autorisations historiques sans
preuve nouvelle conserve leur format antérieur.

## Test d'intégration Work mixte

Un test synthétique traverse l'extraction/import du corpus, le verrou FR,
la préparation de revue EN, la sélection de preuve, le blocage d'un doublon
IA avec une page publique, la sélection d'un index plus récent, la convergence,
l'application et le rendu. Une page EN réutilisée reste hors des requêtes.
Le test vérifie le garde-fou inactif puis simule l'activation uniquement dans
le processus de test. Les revues et réponses du validateur générique dans la
fixture sont simulées; les tests spécifiques du validateur indépendant restent
nécessaires. Aucun droit, contenu wiki réel ou publication n'est attesté.

## Reprise d'une autorisation existante

Le contrôle de reprise reproduit la décision historique exacte à partir du
verrou et de l'index effectivement utilisés (original ou rafraîchi). Il
refuse un reçu absent, altéré, sans son index, rattaché à une autre release
ou temporellement incohérent. Les migrations de plan préservent la date de
l'autorisation documentaire initiale. Les anciens Works n'ont pas besoin
ni d'index ni d'espace de travail pour ce contrôle. Ce contrôle est local
et ne traite pas les pages déjà créées par le plan comme de nouveaux
conflits. Il ne prouve toutefois pas l'absence de nouveaux doublons sur
le wiki depuis la première autorisation. Une réévaluation fraîche avec
exclusion des seules créations attribuables au plan reste nécessaire pour
imposer une nouvelle décision documentaire à une reprise tardive.


## Collecte intégrée, séparée des étapes hors ligne

Le kit appelle désormais le producteur d'index public existant via un
commit Git explicitement épinglé; le code est extrait et contrôlé depuis
les objets Git, et non exécuté depuis un checkout mutable. Pas de
téléchargement de code, de dépendances ou de secrets par le kit. La
commande réutilise un instantané frais, ou collecte les révisions pour
un renouvellement incrémental. Une collecte entamée mais incomplète
interdit la réutilisation implicite de l'ancien instantané. La preuve
de fin de collecte, la couverture, les compteurs et les empreintes sont
vérifiés avant sélection. La préparation des revues et le rendu restent
hors ligne; le renouvellement technique ne modifie pas les verrous.


## Contrôle frais avant reprise des écritures anglaises

Le contrôle historique ne suffit plus à autoriser la reprise d'un plan
anglais inachevé ayant opté pour l'index global. Une sélection complète
et fraîche, collectée après l'autorisation initiale, est obligatoire.
Le kit vérifie le plan courant, puis recoupe les destinations indexées
avec les révisions courantes, le contenu autorisé, le parent, l'auteur,
le résumé, les balises et la date. Les mises à jour explicites encore
à la révision source autorisée sont distinguées des écritures déjà
effectuées; les transitions create->skip gardent la preuve d'origine.
Le contrôle n'exclut qu'une page pour sa propre occurrence et laisse
les autres correspondances intactes, y compris sur une autre page du
plan. Une discordance bloque avant les écritures. Le reçu de reprise
est distinct, non publiant, lié au plan, à l'autorisation et à l'index.
Aucun verrou sémantique n'est réécrit. Les reprises en lecture seule
et celles après réception du reçu EN final restent inchangées.
La preuve est non atomique et ne distingue pas les écritures concurrentes
strictement identiques du même compte. La collecte préalable reste une
commande explicite. Aucune règle normative active n'est modifiée ici.


## Précondition de compatibilité : mémoire de traduction

Un passage publié ne devient jamais un champ de traduction générique.
La preuve est liée au Work, au verrou et à l'occurrence ; remapper ses
identifiants ou exporter uniquement son texte perdrait cette provenance.
Le kit exclut désormais de la mémoire par page toute traduction contenant
une citation à preuve d'occurrence, et de la mémoire par champ cette
citation seule. Les autres champs restent portables. Les anciennes entrées
IA ne peuvent pas écraser une sélection publiée dans un brouillon.
Le transfert sélectif des reçus du résolveur reste le mécanisme approprié,
avec revalidation puis revue dans le Work cible.

## Préconditions restantes avant activation

- La condition d'activation a été raccordée à la finalisation : même un Work sans passage publié exige un index si le profil est actif. Le marqueur d'unicité est lié aux deux verrous EN, et le test de la future activation doit réussir sans modifier la constante de production.
- Vérifier la conservation des preuves dans les échanges de revue et les contrôles indépendants du validateur, y compris les refus sur provenance ou index absents.
- Actualiser les capacités déclarées et les rapports/manifeste/reçus des trois composants ; générer la source unifiée à partir des archives réellement produites. Aucune activation ni fusion avant CI complète verte.


## Migration d'activation proposée

La révision normative 1.2.88 de main est archivée à l'identique. Le candidat 1.2.89 associe le kit 2.16.48 et le validateur 0.4.106 ; les deux exemplaires du contrat sont activés ensemble. Les tests de la politique inactive restent explicites pour les anciens cas, et les nouveaux contrôles doivent réussir avec le défaut actif. La CI et les exports du candidat sont des préconditions de fusion, pas des preuves anticipées. L'installation du résolveur épinglé et la configuration du chemin local doivent être vérifiées avant une traduction réelle.

## Feuille de route consolidée — 30 novembre 2026

Cette section est le plan de coordination courant, à lire avec les décisions historiques ci-dessus, et non un second registre ni une nouvelle règle active. Elle remplace les anciennes listes de travaux restants pour la récupération économique des citations. Base du kit : 3a979c28d853b3e67badedab6636cdf0fe58379d ; résolveur épinglé : 488f05ac1d787a4abd9d9630b3b25eb75648eb53. Le dépôt expérimental possède déjà une branche pilote et des travaux de récupération ouverts : ne pas modifier ces branches en parallèle, ne pas changer le pin avant intégration et validation conjointes. La campagne de correspondances et ses reçus restent intacts.

### Acquis et lacunes

Les PR #246 à #251 ont apporté filtrage MIA avant transport, mémoire sélective (qui exclut les preuves publiées non portables), index public mutualisé, vérification différentielle des révisions FR, import privé conditionnel et reprises locales. Le parcours receipt-first existe déjà : prepared ne recherche aucune correspondance, integrated recherche uniquement les absences attestées, pas les conflits ni les échecs. Le registre et le transport actuels portent des correspondances et des empreintes, pas des décisions de droits ni des passages autorisés au transfert. Le § 7.4 et les contrats en vigueur exigent encore une preuve complète par occurrence. Ne pas confondre revalidation d'un passage, revue d'équivalence et droit de réutilisation.

### Lots ordonnés, sans duplication

1. Réutilisation immédiate dans le kit : avant le premier ZIP, récupérer les preuves locales complètes exactement liées aux candidats revalidés ; projeter les valeurs et la décision de complétude existante par le sélecteur actuel. Ne pas sélectionner des preuves concurrentes, retirées ou altérées. La seconde revue motivée des faibles ratios, la convergence et l'unicité subsistent. Cette étape ne porte pas encore une preuve entre Works.
2. Portée des attestations documentaires : ne pas entreprendre de collecte, d'audit ou de récupération rétrospective des anciens Works Codex (décision du propriétaire). Conserver les reçus et preuves existants sans les réexaminer ; capitaliser les nouvelles attestations au fil des préparations documentaires hors Codex. La réutilisation locale des preuves déjà disponibles dans le Work courant (lot 1) reste acquise. Définir une attestation canonique d'édition/traduction/document avec identité discriminante, métadonnées vérifiées, sources et dates de revue ; distinguer la portée réelle des droits (document, édition/traduction, passage, site cible, conditions et durée). Un droit applicable à une édition n'est pas automatiquement applicable à toute citation ou traduction. Une revue spécifique à un passage ne devient pas générale par regroupement. Préserver les preuves et décisions négatives ; contrôler les changements d'identité, de portée, d'expiration ou de conditions. Prévoir une preuve d'applicabilité mécanique à chaque occurrence et une référence au dossier d'origine.
3. Adapter le registre SQLite et son transfert existants sur la branche coordonnée du résolveur : conserver tous les reçus v1 et leur identité ; enrichir progressivement les seules informations manquantes. Pas de base parallèle. Versionner les ajouts et leur compatibilité, migrer sans réécriture des preuves historiques, conserver les conflits. Stocker/transférer des passages ou extraits uniquement lorsque la conservation et le transfert sont autorisés ; sinon reconstruire mécaniquement à partir du document vérifié et mutualiser sa récupération par identité. Le cache privé ne dispense jamais des règles de droits. Utiliser le transport authentifié existant, et adapter son contrôle des imports identiques au nouveau contrat. Examiner les possibilités de transfert sélectif déjà présentes avant d'ajouter un protocole différentiel.
4. Adapter conjointement § 7.4, AGENTS, guides, prompts, projection et validation indépendante : la preuve d'une édition et celle des droits applicables peuvent être référencées et réutilisées, sans nouvelle revue si leurs conditions restent vérifiées. Le passage français et ses fragments anglais restent liés à l'occurrence. Faire produire la preuve complète par Python puis alimenter le sélecteur avant la mémoire et le ZIP. Les données intégralement attestées deviennent non éditables pour la traduction ; les anomalies et droits non résolus sont isolés et ne déclenchent pas de recherche automatique par Codex. Prévoir une reprise documentaire ciblée hors Codex et un blocage de la seule frontière de finalisation/publication concernée ; ne jamais contourner une obligation de droits par un basculement silencieux vers l'IA. Aucun nouveau paramètre MediaWiki.
5. Optimisation mécanique et non-régression : réutiliser les compteurs de handoff, de collecte et de transfert ; compléter seulement les diagnostics techniques nécessaires (recherches de correspondance, documents téléchargés/reconstruits, attestations réutilisées, citations présélectionnées et cas en attente). Distinguer les opérations Python, les requêtes mécaniques et les interventions IA lorsque celles-ci sont observables. Aucune API de consommation Codex ne sera disponible : exclure toute intégration de consommation, télémétrie dédiée, tableau de bord ou estimation de crédits économisés. Les tests de non-régression et la suppression des opérations inutiles sont les critères d'acceptation. Test synthétique de 30 citations intégralement préparées/admissibles : 30 intégrées, zéro recherche de correspondance, retraduction ou nouvelle revue documentaire ; seconde revue des faibles ratios exclue de la population intégralement admissible si absente. Tester aussi reprise, autre Work, import interrompu, registre partiel, droits manquants, document changé, preuve altérée et doublons. Ne pas déduire des économies de crédits réels des seuls compteurs techniques.

Pendant la campagne, choisir explicitement prepared ; integrated reste un parcours supporté avec le même registre, pour les seules absences MIA. Les autres liens restent sur le parcours IA. Une édition cible vérifiée peut provenir d'un autre fournisseur pris en charge ; l'accès à ce fournisseur n'autorise pas les citations FR non MIA à entrer dans le registre.

Ordre de livraison : lot 1 dans le kit, puis conception et migration coordonnées du registre et du contrat de preuve, validation croisée des deux dépôts, puis pin/activation du kit et de la norme/du validateur, enfin vérification fonctionnelle en conditions réelles, sans mesure directe ni estimation des crédits Codex. Aucun accès serveur, transport de données privées réelles, changement de droits ni publication nécessaire pour les tests synthétiques. Les attestations non disponibles ne peuvent pas être déclarées réalisées.

Précision issue de l'inspection du résolveur épinglé : `Auditor.docs` et `grouped_review.pinned_loader` mutualisent déjà les documents et révisions à l'intérieur d'un processus de handoff. Le kit limite les lots à 200 occurrences ; chaque lot et le passage lookup-only → integrated recréent le processus et ses caches de revalidation. Réutiliser ces mécanismes plutôt que créer un troisième cache. Mesurer d'abord les documents distincts et les redondances entre lots/Works ; la revalidation fraîche et ses budgets ne doivent jamais être assimilés à une nouvelle recherche sémantique. `publication_metadata` extrait déjà des champs bibliographiques et signaux de licence : les exploiter comme données mécaniques à vérifier, jamais comme droits établis.

### Avancement du contrat portable

Le registre et le transport v2 font l'objet des PR résolveur #53 et kit
#253, sans activation du pin ni du timer. Les preuves de passage sont
distinctes des preuves d'édition et de droits. La consultation groupée
déduplique les attestations ; le consommateur dispose désormais d'un
contrat expérimental de projection et de vérification indépendante.
La preuve doit rester liée à l'occurrence revalidée et conserver les
attestations originales et leurs reçus d'origine. La première projection
est volontairement limitée aux droits documentaires explicitement
applicables à tous les passages ; les droits contextuels ne sont pas
généralisés à partir du seul verrou français.

Le raccordement avant le premier ZIP est préparé sous profil inactif.
La politique cible est identifiée par le périmètre versionné de la page
publique Wikidebates:Copyrights (CC BY-SA 4.0). L'enveloppe de preuve
existante conserve les attestations originales ; le kit et le validateur
recalculent la projection indépendamment. La consultation du registre
courant est obligatoire pour une présélection portable ; les preuves
contraires, concurrentes ou expirées bloquent cette récupération.
Les fiches de revue redondantes sont évitées pour les preuves complètes.
Le contrôle des décisions apparues après la consultation initiale est
raccordé à la finalisation. L'application locale réutilise la finalisation
exactement correspondante, sans nouvelle consultation ; à défaut de
correspondance le contrôle ordinaire demeure. La préparation du plan final
ne répète pas ce contrôle. La synchronisation du transport privé configuré
est tentée avant les écritures anglaises finales initiales ou reprises pour
les pages à créer ou à modifier. Aucune nouvelle recherche ni
réécriture des preuves scellées. Le traitement séparé des dossiers
incomplets est préparé sous profil inactif : le premier ZIP réserve leurs
lignes vierges, le réimport conserve le reste du brouillon sans finaliser,
et la reprise consulte seulement ces candidats. Quand tous les dossiers
sont admissibles, un ZIP de continuation conserve le travail effectué et
ne demande que les attestations encore manquantes. Les cas non admissibles
restent bloqués. La conservation locale autorisée des seuls fragments retenus est
validée dans la PR résolveur #53 :
autorisation explicite de rétention distincte de celle de publication,
cache dans la même base, empreintes et révocation logique contrôlées.
La revalidation du document courant reste obligatoire. Les exports v1/v2
restent sans texte. Le format V3 optionnel est implémenté dans les deux
PR : même transport chiffré, transfert limité aux fragments explicitement
autorisés, import transactionnel et comparaison des trois tables. Les
trois workflows du kit et les quatre workflows du résolveur ont réussi
sur le lot V3 (kit 848146fa1f7f229678bee1e919cea7fbb0efe2cc ;
résolveur 44b5f987b90d70339fa7783fc01dea7aa4a6216a).

L'alimentation des nouveaux dossiers hors Codex est raccordée au résultat
des revues linguistiques : `plan-attestations` ne prend que les reçus
explicitement sélectionnés, mutualise les tâches d'édition et de droits
par identité documentaire exacte et conserve les tâches de passage
distinctes. Seules les attestations manquantes sont à préparer ; une
preuve contraire, expirée ou concurrente n'est pas une invitation à
la réexaminer automatiquement. Une réponse compacte fournit les
décisions explicites ; Python dérive les identités et empreintes depuis
le plan, contrôle la concurrence et enregistre dans les tables
existantes. Aucun nouveau dossier n'est déduit d'un reçu linguistique.
Le test inter-dépôts utilise cette alimentation avant le transfert
chiffré et la projection indépendante, avec la politique cible du kit.
La CI du lot a réussi dans les deux dépôts.

Le raccordement optionnel aux nouveaux lots est implémenté : avec
`--documentary-policy-sha256`, les commandes d'application de revues
linguistiques produisent directement le plan privé. La campagne
`apply-many` mutualise les tâches sur l'ensemble des paquets acceptés.
Une reprise de la même réponse déjà appliquée peut régénérer son plan
depuis les reçus exacts, sans nouvelle lecture des documents. La CI
inter-dépôts vérifie désormais la sortie du même écrivain de plan privé.
Sans l'option explicite, les parcours historiques et Codex sont inchangés.
La mutualisation des accès entre lots et phases est implémentée sous
profil inactif `SHARED_WAVE_ACTIVE`. Une invocation par Work partage
l'auditeur frais et le chargeur des révisions ; les handoffs individuels
et les budgets restent contrôlés indépendamment. Tous les reçus sont
consultés avant l'ouverture de l'index intégré, limitée aux manques
exacts. Aucune durée de fraîcheur entre Works ou invocations.
La CI finale de ce lot reste requise. Restent l'harmonisation normative,
la migration du pin et l'activation coordonnée.
Aucune recherche rétrospective des anciens Works. Les tests actuels ne
constituent pas une attestation juridique réelle.

### Livraison coordonnée 1.2.94 / 0.4.111 / 2.16.53

Le lot de mutualisation mécanique a passé les sept workflows. La PR résolveur #53 est fusionnée dans experiment/pilot-v04 au commit 8cdad17e6510e8c2a608de25d8954b8abc6a7f34, sans différence de fichiers par rapport à sa tête testée. Le candidat kit et validateur active la vérification portable et la préparation groupée au nouveau pin. La préparation portable est conditionnée par la disponibilité d'un registre enrichi ; un transport distant V1 ne peut pas remplacer un registre déjà enrichi. Le timer V1 installé peut continuer son seul export text-free depuis l'ancien objet épinglé si le nouveau manque. Après une émission V2/V3 explicitement autorisée, le timer préserve le format authentifié sans réinstallation. La norme, les instructions et les guides sont alignés ; les versions précédentes et les preuves historiques restent préservées.

Restent la CI du candidat final et, seulement après livraison des clients, la migration explicite de la distribution privée selon deploy/README_QUOTE_RECEIPTS.md. Aucun accès serveur, import réel, attestation de droits réelle ni publication n'a été effectué. La campagne historique des correspondances n'est pas réinventoriée.
