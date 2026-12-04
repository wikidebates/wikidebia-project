# Résolution des citations anglaises publiées

Ce raccordement est une interface documentaire **en lecture seule**, et non une
nouvelle procédure de publication. Il est testé contre le commit
`516309f66bf83576bd1f74b6f3e182871f2eacf1` du dépôt
[wikidebia-quote-resolver](https://github.com/wikinuma/wikidebia-quote-resolver).

Les améliorations consolidées du résolveur (routages de chapitres, preuves
documentaires et préparation anticipée) conservent le contrat de reçus
existant. Une base préparée antérieurement peut être réutilisée sans migration
de schéma ; le transfert sélectif est nécessaire entre bases distinctes,
et la revalidation documentaire reste obligatoire avant de retenir un passage. Le producteur et le pont utilisent
le même objet Git épinglé ; un ancien état ne doit pas être vidé pour cette
seule mise à jour. Le contrôle des droits, les doublons et le verrou de
traduction ne sont pas assouplis.

## Produire les requêtes à partir du Work

Après verrouillage du français (revue de contenu appliquée ou source historique
gelée), utiliser l'interpréteur Python du kit :

```bash
python kit/scripts/wikidebia_quote_bridge.py DEBAT --work-id WORK export
```

L'export vérifie le workspace, le corpus et l'arbre du contenu français, puis
reprend les paramètres littéraux de chaque Citation verrouillée des arguments
actifs à traduire. Les pages anglaises réutilisées sont exclues. Le titre et la
révision viennent de la provenance d'import; l'empreinte du fichier importé est
contrôlée. Une révision absente reste nulle. Aucun nouveau numéro de révision
n'est déduit d'un titre. Le résolveur devra rattacher les paramètres à une
occurrence unique de la révision réelle.

Les requêtes, de 200 occurrences au maximum, sont écrites dans
`.state/editorial-workspaces/DEBAT/WORK/audits/quote-resolver/requests/`, sous
leur empreinte, avec un fichier privé (0600). La sortie standard donne seulement
les compteurs, empreintes et chemins. L'option répétable `--page-id` sélectionne
les arguments souhaités; `--batch-size` réduit la taille des lots. Les citations
sans lien MIA sont transmises au classificateur local du résolveur et ne
déclenchent aucune recherche distante.

## Résoudre à la demande ou réutiliser les travaux anticipés

Depuis le checkout du résolveur, avec la même base d'état privée que la
campagne anticipée :

```bash
python translation_handoff.py --state "$STATE" prepare --request "$REQUEST"
python translation_handoff.py --state "$STATE" prepare --request "$REQUEST" --lookup-only
```

Le premier mode correspond à la récupération intégrée : il revalide les
reçus disponibles et recherche les passages manquants. Le second correspond
à la récupération anticipée : il réemploie les reçus de la campagne déjà
effectuée (dans la même base, ou importés dans une autre base privée), sans
relancer de recherche de correspondance. Les deux modes revalident les
sources épinglées et documents cibles. Les paquets privés nécessitant une
décision de revue sont traités par le protocole existant du résolveur.

Le mode anticipé sans reçu renvoie `insufficient_evidence` avec le motif
`prepared_receipt_not_found_search_not_run`. Un reçu non revalidé renvoie
`retry_documentary`. Aucun de ces états ne prouve l'absence de traduction
publiée et aucun ne préremplit de citation. Le mode intégré peut alors être
demandé explicitement. Les citations non-MIA suivent le routage IA.
Le test inter-dépôts compare les deux modes sur des bases distinctes :
même occurrence, même reçu, même passage exact, et aucune recherche
supplémentaire dans le mode anticipé.


### Commande de préparation intégrée au kit

Dans un environnement disposant du dépôt résolveur, de son commit épinglé et
des dépendances déjà installées, il est possible d'enchaîner export,
préparation et inspection de tous les lots du Work :

    python kit/scripts/wikidebia_quote_prepare.py DEBAT --work-id WORK \
      --resolver-root /chemin/vers/resolver --state /chemin/prive/etat \
      --mode prepared

Utiliser `--mode integrated` pour réutiliser les reçus existants et rechercher
les passages manquants. Le mode `prepared` exige une base privée existante
(éventuellement alimentée par un transfert sélectif) et ne recherche pas
les correspondances absentes. Le répertoire d'état doit être privé (0700),
hors des dépôts, ou dans `.state/quote-resolver` du projet / `.cache` du
résolveur ; il ne peut pas se trouver dans un Work ou un verrou éditorial. Les deux modes interrogent encore les sources
épinglées pour revalider les preuves. Les plafonds `--audit-budget` et
`--retrieval-budget` sont communs à tous les lots. Les temporisations de
connexion et de lecture du producteur restent actives. Aucun délai global
de 10 ou 30 minutes ne s'applique par défaut, y compris à la vague automatique
du Work. L'option facultative `--timeout SECONDES` impose une échéance positive
par processus, sans plafond arbitraire de 1 800 secondes. `--page-id` et
`--batch-size` limitent le périmètre.

La commande exécute les modules Python et, en mode intégré, les catalogues
et l'index bibliographique issus de l'objet Git épinglé, dans un répertoire
temporaire privé. Aucun fichier Python non suivi, aucune modification locale,
aucune variable d'environnement secrète du kit n'est transmis. Les résultats
restent dans la base privée et les répertoires de handoff existants; le bilan
contient les chemins et empreintes vérifiés, pas les passages. En cas d'échec
partiel, les retours déjà écrits restent privés; aucune préparation globale
réussie n'est annoncée. L'opérateur doit encore traiter les paquets de revue
et les contrôles des droits. La commande explicite ne sélectionne et ne publie aucune citation. Le parcours normal configuré est décrit ci-dessous.

## Inspecter le retour contre le verrou courant

```bash
python kit/scripts/wikidebia_quote_bridge.py DEBAT --work-id WORK inspect \
  --request "$REQUEST" --handoff "$HANDOFF" --handoff-sha "$SHA"
```

L'empreinte SHA est celle fournie par le résolveur à la préparation. La
commande relit le verrou français courant, reconstitue les identités attendues,
contrôle la couverture exacte du retour, les empreintes de requête, paquet,
reçu et fragments, ainsi que leur rattachement aux paramètres source.
Elle donne un bilan agrégé sans recopier les citations. Elle ne crée aucun
nouveau reçu de revue linguistique, n'approuve aucun droit et ne préremplit
aucune citation anglaise. Un digest est un contrôle d'intégrité, pas une
preuve indépendante de la véracité d'une décision éditoriale.

Les citations identiques présentes sur plusieurs pages françaises actives
sont signalées à l'export; les passages anglais identiques retrouvés dans
un même lot sont signalés à l'inspection. Aucun doublon n'est supprimé
automatiquement. Le contrôle inter-lots décrit ci-dessous doit précéder
utilisation éditoriale de ces passages.

## Limites et prérequis

- Le transfert sélectif privé des reçus entre environnements utilise
  registry_transfer.py du résolveur. Il reste une opération explicite.
- Les citations sans révision française, modifiées ou ambiguës ne sont pas
  automatiquement rattachées. Il ne faut pas inventer de révision.
- Une traduction publiée ne peut être retenue qu'après les revues distinctes
  et les contrôles de fidélité prévus par le § 7.4 de la norme.
- Les commandes documentaires n'écrivent ni dans les verrous français ni
  sur les wikis. La sélection locale ne modifie qu'une revue ouverte.
  Un retour du résolveur n'est pas une autorisation de publication.

Les tests ciblés emploient les fixtures de workspace du kit. Le test
inter-dépôts utilise les vrais parseurs et registres avec des documents,
révisions et décisions synthétiques, sans appel wiki ni modèle. Le replay
documentaire sur les sources publiques reste un test du dépôt résolveur.


## Transfert sélectif et doublons entre lots

Le résolveur accepte les fichiers de requête privés du kit. Sa commande
registry_transfer.py select calcule un sélecteur à partir des lots (options
--request répétables), constitué uniquement d'empreintes. Il permet
d'exporter les reçus utiles depuis la base de campagne. Voir
experiments/REGISTRY-TRANSFER.md. Les lots de plusieurs verrous ou ayant des
occurrences communes sont refusés. Le test inter-dépôts utilise les vrais
fichiers, transfère vers une seconde base et résout sans nouvelle recherche.

Contrôler ensemble les retours du débat:

    python kit/scripts/wikidebia_quote_duplicates.py DEBAT --work-id WORK \
      --batch REQUEST_1 HANDOFF_1 SHA_1 \
      --batch REQUEST_2 HANDOFF_2 SHA_2

Chaque lot est revérifié contre le verrou; une occurrence répétée ou manquante
bloque le bilan complet. --allow-partial permet un diagnostic explicitement
incomplet. Le rapport sépare les textes exacts après normalisation Unicode
NFC et des espaces, les mêmes mots avec ponctuation/casse différente, les
chevauchements de coordonnées du même document, les similitudes lexicales
élevées et les chevauchements partiels. Une référence à la même œuvre ne
suffit pas. Seuls identifiants, empreintes et mesures sont émis; aucune
suppression ou correction. Les comparaisons lexicales sont bornées et ne
détectent pas toutes les paraphrases; les limites de longueur, de paires et
de calcul sont signalées sans affecter les groupes exacts. Les ellipses
explicites et les fragments discontinus ne sont jamais réunis en un
prétendu passage contigu.

Le périmètre FR comprend toutes les Citation du verrou des arguments actifs,
même sur les pages EN réutilisées. Le périmètre EN ne couvre que les passages
publiés reconstruits dans les handoffs fournis, et non les citations traduites
par IA, les pages EN réutilisées ou le wiki public entier. Diagnostic
éditorial uniquement, pas verrou de publication.


## Comparaison avec les citations publiques des deux wikis

Le module public_quote_index.py du résolveur produit un instantané privé
des modèles Citation (FR) et Quote (EN), tous fournisseurs confondus.
Il peut être rafraîchi par révision; voir experiments/PUBLIC-QUOTE-INDEX.md.
La comparaison est facultative et indépendante de la résolution MIA:

    python kit/scripts/wikidebia_quote_duplicates.py DEBAT --work-id WORK \
      --batch REQUEST_1 HANDOFF_1 SHA_1 \
      --public-index fr FR_INDEX FR_SHA --public-index en EN_INDEX EN_SHA

Le kit vérifie l'empreinte, le contrat de normalisation, la langue, la
couverture et les révisions enregistrées dans l'instantané. Il compare les
citations FR actives et les fragments EN déjà inspectés aux empreintes
publiques. Seule la révision FR importée elle-même est exclue : une page
de même titre à une autre révision reste à examiner, car le titre peut être
réutilisé. Une citation non épinglée ne bénéficie pas de cette exclusion. En anglais, tous les résultats sont signalés si la cible
n'est pas encore déterminée. Les doublons historiques restent des anomalies.

Par défaut, un index incomplet ou âgé de plus de 24 heures est refusé.
--max-index-age-hours permet de définir un seuil (au plus sept jours);
--allow-partial-public-index permet uniquement un diagnostic limité, dont
la couverture est explicitement qualifiée. Une empreinte confirme
l'intégrité de l'index transmis, non l'état actuel du wiki. Les résultats
sont des identités et des mesures, sans texte. L'index global repère
l'égalité du wikicode normalisé et les mêmes mots; il ne garantit pas
l'équivalence du rendu ni le repérage des chevauchements partiels et
paraphrases sur tout le wiki. Le contrôle lexical inter-lots reste distinct.
Aucune publication n'est autorisée sur la seule base de ce rapport.

## Préparer les preuves des citations publiées

La norme distingue les passages publiés vérifiés des traductions IA.
Le module wikidebia_published_quote_review.py prépare les propositions et
leurs revues sans modifier la traduction. Aucune proposition n'est une
citation anglaise verrouillée ni un droit de publication.


Produire les candidats et fiches de revue privées :

    python kit/scripts/wikidebia_published_quote_review.py DEBAT --work-id WORK \
      --request REQUEST --handoff HANDOFF --handoff-sha SHA

Les fichiers immuables sont placés dans audits/quote-resolver/published-quotes
du workspace. Copier la fiche de revue vierge vers un nouveau fichier privé
avant de la renseigner à partir des preuves effectivement consultées. Ne pas
inventer d'autorisation ou compléter une fiche sans revue.

Vérifier une fiche renseignée contre le retour et le verrou courants :

    python kit/scripts/wikidebia_published_quote_review.py DEBAT --work-id WORK \
      --request REQUEST --handoff HANDOFF --handoff-sha SHA \
      --candidate-sha CANDIDATE_SHA --review REVIEW_FILE

Le résultat est une proposition privée et non un verrou de traduction.
L'échappement du wikicode qui exigerait une preuve de rendu est pour
l'instant refusé, sans réécrire le passage. L'empreinte de la fiche reste
liée à l'occurrence et au retour inspectés.

## Contrôle final des doublons avant verrouillage anglais

Après production de l'index EN avec public_quote_index.py, importer son
instantané privé et son empreinte de confiance :

    python kit/scripts/wikidebia_quote_index_stage.py DEBAT --work-id WORK \
      --index EN_INDEX --sha256 EN_SHA

La revue utilise l'index local sélectionné, même sans recopier son SHA
dans le brouillon. Toute nouvelle finalisation avec des citations
exige un index complet et frais, même pour un parcours entièrement IA.
Les revues historiques déjà scellées restent lisibles. La finalisation
contrôle les textes réellement sélectionnés et écrit un diagnostic sans
texte dans reports/en_quote_duplicate_audit.json. Un nouveau doublon exact bloque; les répétitions françaises verrouillées vérifiées sont signalées sans bloquer;
les mêmes mots avec une forme différente demandent examen. Le validateur
recalcule le reçu avec l'index embarqué dans le dossier privé de preuves.
Le contrôle ne se substitue pas aux preuves de droits, de complétude, ni
à la vérification du wiki public avant publication. Un instantané périmé
avant application ou rendu doit être actualisé, sans refaire pour cette
seule raison la revue sémantique.

### Actualiser l'index sans rouvrir la revue

La commande précédente accepte `--refresh` après production d'un index EN
actualisé par le résolveur. Elle sélectionne cet instantané privé pour le
Work sans modifier la revue, ses empreintes ni les copies verrouillées.
Avant application, rendu et première autorisation de publication, le kit
recalcule le contrôle sur les mêmes citations avec l'instantané choisi le
plus récent (ou l'original s'il est encore frais). Un doublon nouveau
bloque; un retour à un index plus ancien est refusé. Les diagnostics sont
conservés dans les audits privés. L'autorisation initiale enregistre le
contrôle de prépublication. Une reprise d'écritures anglaises partielles
exige le contrôle frais décrit ci-dessous. La collecte et la sélection
de l'index restent distinctes des validations hors ligne.

## Sélection des propositions dans la revue anglaise ouverte

Après la préparation normale de la revue anglaise, sélectionner les dossiers
`evidence` issus de fiches réellement relues, sans recopier leurs citations ni
leurs références manuellement :

    python kit/scripts/wikidebia_published_quote_selection.py DEBAT --work-id WORK \\
      --evidence EVIDENCE_1.json --evidence EVIDENCE_2.json \\
      --index-sha256 EN_INDEX_SHA

Les fichiers doivent être ceux du répertoire privé content-addressed du Work.
Le SHA de l'index est celui déjà placé dans le workspace par le module de
staging. L'index peut être ajouté plus tard, mais la finalisation du profil
publié exige toujours un index complet et intègre, dont la date d'observation reste explicite. La sélection est atomique,
idempotente, et ne choisit pas entre propositions concurrentes. Elle refuse
une citation déjà travaillée ou approuvée, sauf répétition strictement
identique de la même sélection. Elle ne renseigne aucune attestation de
complétude supplémentaire et ne change pas les statuts de revue ; il faut
achever les contrôles éditoriaux habituels avant de finaliser. Aucun verrou
FR, aucune revue scellée, aucune page wiki n'est modifié.


## Collecte et actualisation en une commande

Dans un environnement qui possède déjà le dépôt du résolveur et les
dépendances Python du résolveur :

    python kit/scripts/wikidebia_quote_index_collect.py DEBAT --work-id WORK \
      --resolver-root /chemin/vers/wikidebia-quote-resolver

La commande exécute le producteur public existant, au commit épinglé dans
le kit et la CI. Elle n'effectue ni clone ni installation, ne lit pas les
fichiers Python modifiés du checkout et ne transmet pas les identifiants
de publication ou les secrets de l'environnement. Elle réutilise un
index déjà sélectionné et frais, sauf avec --force; sinon elle collecte
les révisions courantes et télécharge seulement le contenu nécessaire.
--previous-sha256 permet de désigner un index préalablement placé dans le
Work; le budget de requêtes et les temporisations réseau du producteur
restent bornés. Aucun délai global n'est imposé par défaut ; l'opérateur
peut choisir `--timeout SECONDES` pour limiter explicitement le processus.
Un échec ou une interruption après le début de la collecte laisse un
marqueur de tentative, mais ne rend pas inutilisable le dernier index
complet. Seul un nouvel instantané complet, intègre et postérieur au
début de cette tentative efface ce marqueur. La sélection, la finalisation
et les contrôles de publication utilisent le plus récent index complet
disponible et signalent son ancienneté (plus de 24 h) ou une actualisation
inachevée. La préparation du plan final ne répète pas ce contrôle :
il est exécuté lors de la première autorisation avant les écritures.
Un doublon effectivement connu reste bloquant avant ces écritures.
Aucun appel réseau n'est ajouté aux étapes hors ligne. Une actualisation
explicite reste possible avant publication.


## Reprendre une publication anglaise partielle

Pour les Works ayant opté pour le contrôle global, la reprise des écritures
EN sans reçu anglais final reproduit le reçu documentaire historique.
En l'absence d'un index complet plus récent, elle réutilise cette décision
sans renouveler son horodatage ni exiger une nouvelle collecte du wiki.
Si un index complet plus récent a été sélectionné, elle l'utilise, même
s'il a plus de 24 h. Pour chaque destination déjà présente dans ce nouvel
index, elle relit sa révision courante, son contenu
et, si elle a été écrite, les preuves MediaWiki (identité de page/révision,
parent, auteur, résumé, balises, date). Seule une révision conforme au
plan autorisé peut être exclue pour son propre argument. Un doublon sur
une autre page reste bloquant, même si cette page appartient aussi au plan.
Une révision changée depuis l'index impose un nouvel examen. Le reçu
historique et la release restent immuables. Les diagnostics de reprise
sont privés et n'autorisent pas de nouvelle écriture par eux-mêmes.

Le contrôle est non atomique; il ne garantit pas l'absence de modifications
concurrentes après la lecture ni ne distingue deux écritures strictement
identiques du même compte. Il ne s'applique pas aux reprises en lecture
seule, aux publications EN déjà accompagnées de leur reçu final, ni aux
Works historiques sans contrôle global.


## Unicité obligatoire, même sans citation publiée

Le contrôle des doublons ne dépend pas de la réussite de la recherche MIA.
Lors d'une nouvelle finalisation avec des citations, le profil actif
exige un index public complet et intègre, y compris pour un Work entièrement
traduit par IA. Un index local déjà sélectionné est utilisé même si son SHA
n'a pas été recopié dans le brouillon. Le reçu et le contrat d'unicité sont
liés aux deux verrous EN et vérifiés par le validateur indépendant.
Les revues historiques déjà scellées restent lisibles sans preuve inventée.
Les preuves historiques ne sont pas réécrites par la migration.


### Conservation des preuves dans les ZIP de revue

Le réimport compare les marqueurs de contrat et d'index ainsi que la
provenance, la preuve et le texte/date publiés à la version locale qui
a servi à préparer le ZIP. Il refuse leur suppression, leur remplacement
ou l'ajout de nouvelles preuves par le relecteur externe. Les attestations
de complétude restent éditables. Une preuve contestée doit être signalée,
sans conversion silencieuse en traduction IA ; toute sélection nouvelle
doit passer par le mécanisme local de sélection. Lors d'une réouverture
après convergence, le contrôle de doublons dérivé est invalidé et sera
recalculé, mais les preuves sélectionnées restent intactes.


### Sélection locale après génération du ZIP anglais

Le workflow de haut niveau peut avoir déjà préparé son ZIP de revue
anglaise quand les preuves du résolveur deviennent disponibles. Une
sélection qui modifierait ce brouillon est alors refusée par défaut.
Si le relecteur n'a pas commencé son travail (ou accepte de repartir du
nouveau paquet), relancer la commande de sélection avec
`--replace-pending-package`. Le kit vérifie les empreintes du ZIP initial
et de tous ses fichiers locaux, remplace le brouillon et régénère le ZIP
avec le même périmètre mais un nouvel identifiant. L'ancien retour ZIP
ne sera plus accepté. Toute erreur locale de régénération restaure les
trois fichiers affectés. Cette option ne réalise aucune publication.


### Retrait explicite d'une preuve publiée contestée

Si la revue met en cause le passage, sa référence ou les droits, ne
transformez pas directement cette sélection en traduction IA. Dans un
brouillon ouvert (rouvrir d'abord toute revue finalisée), utilisez le même
script de sélection avec :

```sh
python kit/scripts/wikidebia_published_quote_selection.py DEBAT --work-id WORK \
  --withdraw CITATION_ID EVIDENCE_SHA256 --reviewer "Nom du relecteur" \
  --reason "Motif explicite et documenté du retrait"
```

Utilisez aussi `--replace-pending-package` si un ZIP est déjà en attente,
en acceptant que le paquet précédent ne soit plus importable. Le retrait
archive le dossier complet précédent dans le registre privé de revue,
avec son motif, son empreinte et l'occurrence française. Le champ revient
à son état initial ; les validations de l'argument et de l'unité concernés
ainsi que la revue globale doivent être renouvelées. Les autres valeurs
ne sont pas réinitialisées. Une preuve identique déjà retirée ne peut
pas être sélectionnée à nouveau : il faut une nouvelle preuve vérifiée,
ou une traduction IA complète. L'index global reste obligatoire, même
après retrait du dernier passage publié. La régénération intégrale d'un
brouillon contenant ces preuves ou décisions est interdite.


### Reprise du workflow normal

Le workflow de haut niveau contrôle l'index public avant le réimport de
la revue anglaise puis avant l'application et le rendu. Si la variable
locale `WIKIDEBIA_QUOTE_RESOLVER_ROOT` désigne un checkout du résolveur
contenant le commit épinglé, il réutilise ou renouvelle automatiquement
l'index par le collecteur existant. Aucun téléchargement de code ni
installation de dépendances ne sont réalisés. Sans cette configuration,
collecter explicitement l'index avec la commande documentée plus haut.
Un défaut d'intégrité ne déclenche jamais une réparation automatique.

Un premier index complet manquant ne consomme pas le ZIP retourné ; une
collecte incomplète ne peut établir une nouvelle preuve de couverture.
Après convergence, un arrêt documentaire `quote_index_required` conserve
les deux passes et se reprend au même point. Dès qu'un index complet est
disponible, son ancienneté ou une actualisation inachevée ne bloquent
plus les étapes ultérieures. Un contrôle renouvelé est facultatif et
n'est jamais remplacé par un ancien résultat si un conflit a été trouvé.
Le kit ne doit pas relancer une traduction ni sa convergence pour cette
seule raison. Les primitives de validation et de rendu restent hors ligne.


## Consultation automatique du registre privé avant la traduction

Pour un nouveau Work, le workflow de haut niveau déclenche la préparation avant le ZIP anglais; la commande de préparation de traduction directe la déclenche aussi après création du brouillon. Configurer une seule fois le chemin du checkout épinglé avec `WIKIDEBIA_QUOTE_RESOLVER_ROOT` et le répertoire privé existant (0700) avec `WIKIDEBIA_QUOTE_RESOLVER_STATE` (par défaut `.state/quote-resolver` si sa base existe). Le registre doit contenir les reçus de la campagne; une base vide ne prouve pas leur absence dans la campagne.

Dans un autre environnement, déposer un export canonique du registre par un canal privé de confiance, mode 0600, et configurer `WIKIDEBIA_QUOTE_RECEIPTS_BUNDLE` (chemin local) et `WIKIDEBIA_QUOTE_RECEIPTS_SHA256` (empreinte canonique obtenue indépendamment). L'import au commit épinglé est transactionnel et idempotent. Les deux variables doivent être renseignées ensemble; le répertoire d'état doit exister. Un export plus récent ou un delta peut être utilisé au Work suivant sans supprimer les reçus importés. Ces chemins et empreintes ne sont pas un service de transport : la campagne et Codex doivent disposer d'un canal privé autorisé; aucun transfert, dépôt Git de reçus ou stockage persistant Cloud n'est fourni implicitement.

Avant tout contrôle de la configuration privée, transfert ou consultation du registre, la préparation automatique examine les seuls paramètres `lien=` des citations françaises verrouillées encore à traduire. Seuls les liens littéraux vers `marxists.org` ou `www.marxists.org` sont des candidats ; le résolveur épinglé reste seul compétent pour l'admissibilité exacte et la revalidation. En l'absence de candidat, la préparation est ignorée, même si le registre est absent, inaccessible ou mal configuré. Dans un débat mixte, seules les occurrences candidates sont transmises au résolveur et les autres restent comptées comme `ai_translation_required` pour ce seul résolveur ; cette étiquette ne prescrit pas une traduction IA si une édition anglaise est vérifiée directement. Cette optimisation ne désactive pas l'index public d'unicité des citations, indépendant du registre privé.

Le mode par défaut (`WIKIDEBIA_QUOTE_RESOLVER_MODE=integrated`) consulte **d'abord** le registre en mode lookup-only. Il ne recherche ensuite que les occurrences dont le motif est `prepared_receipt_not_found_search_not_run`, sous budget commun. Un conflit, une ambiguïté ou une revalidation échouée ne déclenche pas une recherche de remplacement. Le mode `prepared` ne lance aucune recherche de correspondance. Les autres fournisseurs restent sur le routage existant. Sans configuration privée, les commandes explicites historiques restent disponibles; cela ne démontre pas que le registre a été consulté.

Les handoffs, candidats et fiches de revue restent sous les audits privés du Work. Le bilan `quote_preparation` du workflow (ou de la préparation CLI directe) indique le rapport par empreinte, les états, compteurs et candidats, sans exposer leurs passages dans le ZIP. Le rapport distingue les lots de consultation et les lots de recherche ciblée; ne pas présenter leurs occurrences communes comme deux citations différentes. Avant le premier ZIP anglais, le kit récupère automatiquement les preuves locales complètes dont le candidat correspond exactement au résultat revalidé du Work. Il reprend la décision de complétude, le relecteur et sa date, sans inventer une attestation ou approuver l'argument entier. La seconde revue motivée des faibles ratios reste requise. Consulter `quote_preparation.attested_reuse` : ne refaire aucune recherche, revue bibliographique, de droits ou de complétude pour les occurrences déjà intégralement attestées. Distinguer les correspondances seules (droits encore `unreviewed`) des preuves complètes. Les cas réellement incomplets, contestés ou incohérents restent isolés et en attente ; avancer sur les autres champs. Une preuve locale lisible dont l'identité est vérifiable mais dont la validation échoue ne diffère que son occurrence ; les autres preuves admissibles sont intégrées. Un fichier endommagé dont l'occurrence ne peut pas être établie reste à diagnostiquer, car il pourrait masquer une revue concurrente. Ne pas étendre spontanément le mandat de traduction Codex à des recherches de droits, ni finaliser une citation dont les preuves nécessaires manquent. Les nouvelles sélections explicites utilisent le même sélecteur et reprennent également les attestations complètes sans les refaire, **avant** la mémoire générique et la traduction IA des autres citations. Un ZIP déjà en attente exige le remplacement contrôlé décrit plus haut. Aucun reçu ne vaut approbation automatique. Pour reprendre une préparation bloquée ou préparer explicitement un Work déjà ouvert, utiliser :

    python kit/scripts/wikidebia_quote_auto.py DEBAT --work-id WORK

Ne pas modifier les fichiers d'un ZIP déjà commencé sans suivre le protocole de remplacement. Le contrôle global d'unicité reste obligatoire, et aucune publication n'est autorisée par cette préparation.


## Synchronisation privée du registre depuis Codex Cloud

Le mode recommandé est le fichier statique chiffré et authentifié (AES-256-GCM avec clé dérivée par HKDF). Un timer Debian publie atomiquement, toutes les cinq minutes, uniquement le ciphertext du bundle de reçus. Aucun hôte virtuel supplémentaire, reverse proxy, serveur Python permanent, SQLite public, dépôt Git de reçus ou texte de citation en clair. Le client HTTPS vérifie toujours l'authenticité, l'intégrité et l'horloge future (tolérance 60 secondes). La préparation et la reprise documentaire acceptent un instantané authentifié sans limite d'âge ; le rapport expose son âge et sa provenance. Un cache chiffré privé, isolé par URL et clé, permet de reprendre en cas d'indisponibilité réseau ou de retour d'un fichier plus ancien. Une erreur d'authentification, de format, de TLS ou une rétrogradation ne déclenche aucun repli silencieux. En l'absence de vue distante récente, le mode prepared est imposé : une absence de reçu n'est pas une absence de traduction publiée. Le seuil de 30 minutes est un indicateur de fraîcheur et un contrôle strict seulement sur demande explicite (`check --require-fresh` ou `sync --require-fresh`). Avant les écritures anglaises et leur reprise, la synchronisation reste tentée et les décisions utilisées sont comparées au registre authentifié disponible. Un instantané ancien ou le dernier cache authentifié en cas de panne ne bloque plus à lui seul la publication ; son âge, sa provenance et l'impossibilité de confirmer les révocations ultérieures sont signalés. Une décision effectivement absente, révoquée, expirée, modifiée ou concurrente reste bloquante. Le timer reste utile pour actualiser les décisions. Une copie récente ne prouve pas l'absence de toute décision postérieure à sa génération. La taille et la date du ciphertext restent publiques.

Une fois le timer et l'espace web configurés (voir [installation](../deploy/README_QUOTE_RECEIPTS.md)), configurer seulement `WIKIDEBIA_QUOTE_RECEIPTS_KEY` dans l'environnement autorisé de Codex et exécuter le script d'installation du checkout épinglé. Le chemin par défaut est `.state/quote-resolver-code`, l'adresse par défaut `https://fr.wikidebates.org/wikidebia-quote-receipts.enc`, le cache privé `.state/quote-resolver`. Une URL personnalisée se termine par `/wikidebia-quote-receipts.enc`; utiliser `WIKIDEBIA_QUOTE_RECEIPTS_TRANSPORT=encrypted_snapshot` si nécessaire. Les installations historiques du relais dynamique avec URL explicite sans extension .enc restent compatibles (transport private_https). Ne pas combiner les transports. La clé ne doit jamais être affichée ni transmise au serveur HTTP.

Pour un essai réel sans recherche supplémentaire ni publication, choisir `WIKIDEBIA_QUOTE_RESOLVER_MODE=prepared` et exécuter le script de préparation automatique sur un Work dont le français est verrouillé. Le rapport privé distingue les reçus importés, les passages revalidés, les absences, conflits, échecs et autres fournisseurs; les compteurs réseau n'impliquent aucune économie de crédits non mesurée. Ne pas considérer la disponibilité effective comme vérifiée avant cet essai avec le vrai registre.

### Mutualisation locale de l’index public

Le workflow et la commande explicite de collecte utilisent un cache commun privé dans `.state/public-quote-index-cache/<commit-du-résolveur>/`. Un nouvel index complet, vérifié et sélectionné dans un Work peut être réutilisé dans un autre Work du même projet sans requête réseau tant qu’il reste frais. La sélection et le fichier immuable d’empreinte restent propres à chaque Work. Un index ancien peut aussi être utilisé par les étapes normales du Work, sans prétendre qu'il est à jour. Pour la commande de collecte explicite, `--force` et les tentatives en attente exigent toujours une nouvelle collecte ; une erreur de collecte ne peut être effacée par un cache antérieur. Un verrou local sérialise les collectes communes. Un cache illisible n’est pas une preuve et ne remplace pas les contrôles locaux. L’index public d’unicité reste distinct du registre privé des citations publiées.

### Import conditionnel d'un registre identique

L'authentification du transfert reste obligatoire ; l'âge de l'instantané est informatif dans le workflow normal, y compris à la frontière des écritures anglaises. Après un import épinglé réussi sans conflit, un reçu local privé peut éviter de rejouer cet import si les octets canoniques du bundle ont exactement la même empreinte, si le commit du résolveur est identique et si toutes les lignes SQLite des sources concernées correspondent exactement au bundle, sous le verrou de campagne. Une ligne manquante, modifiée, supplémentaire pour une source concernée, un cache invalide ou un changement de commit déclenche l'import transactionnel habituel. Le contrôle rapide ne valide aucune nouvelle citation et ne dispense jamais de revalider les passages utilisés. Les reçus de transport restent non publiables et non revus pour les droits.

Pendant la campagne anticipée, privilégier la configuration explicite `WIKIDEBIA_QUOTE_RESOLVER_MODE=prepared` pour éviter toute recherche nouvelle de correspondance dans Codex. Le défaut général `integrated` reste inchangé pour les installations qui souhaitent la recherche ciblée. Ce choix ne dispense pas des revalidations mécaniques ni des attestations manquantes. Voir la feuille de route consolidée dans `docs/PROPOSED_PUBLISHED_QUOTE_CONTRACT.md`.

Les compteurs du rapport distinguent les occurrences MIA admissibles au parcours, les consultations de reçus, les occurrences confiées à la recherche intégrée (`correspondence_search_requested_occurrences`), les candidats revalidés, les requêtes mécaniques et les preuves complètes reprises. Un dispatch de recherche n'est pas une mesure du nombre de recherches effectivement nécessaires à l'intérieur du résolveur. Les compteurs ne mesurent pas les appels ou crédits de Codex.

### Transport enrichi V2

Le fichier statique chiffré, la clé et le contrat d'authentification
restent les mêmes. La fraîcheur du transport est un indicateur, non une condition de publication ; la validité des décisions documentaires reste obligatoire. Le client distingue les enveloppes canoniques V1, V2 et V3 et
rapporte séparément les nombres de reçus et d'attestations. Pour v2, un import
identique peut être évité uniquement si les deux tables complètes concordent
exactement sous le verrou de campagne ; toute absence, modification ou
attestation locale supplémentaire fait repasser par l'import épinglé. Cette
égalité n'est ni une nouvelle revue documentaire ni une preuve de droits.

L'émission v2 est optionnelle (`publish --include-attestations`) et exige
un résolveur épinglé compatible, les clients mis à jour et une décision
autorisant ce transfert privé. Le pin du client est mis à jour ; le timer
V1 existant n'est pas modifié automatiquement. Son export sans texte peut
continuer avec l'ancien objet épinglé, si le nouveau manque. N'activer
V2 ou V3 qu'après mise à jour de tous les clients et du producteur. Le relais HTTP historique reste v1. Les
reçus v1 et le contrat de recherche restent inchangés. Un instantané v2
déjà publié ne peut pas être écrasé par une émission v1 involontaire.
Aucun passage textuel supplémentaire ni droit de publication n'est transféré
par cette évolution ; les notes doivent respecter la confidentialité et ne
pas contenir de citations. Un registre distant déjà enrichi ne peut pas
être remplacé par un V1 pour la préparation portable.

### Projection portable avec registre enrichi

Le consommateur construit une seule requête privée par lot de candidats
revalidés, sans texte de citation. Le résolveur épinglé renvoie
les preuves dédupliquées et les reçus d'origine. Le kit vérifie les
empreintes et la couverture du lot puis recalcule le dossier de revue à
partir des attestations originales ; le validateur peut refaire ce calcul
sans importer le kit ou le résolveur. La projection bibliographique
annoncée par le producteur n'est pas autoritative. Les données propres au
passage (page et localisation) restent distinctes.

Ce contrat exige l'empreinte de la politique du site cible
fournie par le consommateur de confiance, et la date UTC de vérification.
La première projection automatique est limitée aux droits documentaires
explicitement applicables à tous les passages et dont les conditions sont
représentables ; elle ne couvre pas les exceptions contextuelles. Le
contexte de consultation est lié au verrou français et ne constitue pas
le contexte final du texte anglais. L'enveloppe portable conserve les
attestations et leurs reçus d'origine ; ne pas extraire la seule revue v1
pour contourner cette conservation. Une preuve absente, concurrente,
expirée, incompatible ou non représentable reste en attente.

La projection est disponible dans le parcours courant. Elle est déclenchée
avant le premier ZIP uniquement avec une base locale enrichie ou un import
V2/V3 vérifié. Le bilan `documentary_registry_status` vaut `available` ou
`legacy_receipts_only`. Un V1 seul laisse le parcours historique de preuve
locale, sans prétendre fournir les droits ni déclencher de nouvelle revue
spontanée. L'empreinte de politique est calculée à partir
du périmètre versionné du site anglais (CC BY-SA 4.0, page publique
https://en.wikidebates.org/wiki/Wikidebates:Copyrights ; compatibilité,
attribution et conditions requises), et non choisie par la preuve.
Un dossier portable complet évite la création d'une fiche de revue
supplémentaire ; il conserve `documentary_proof` dans la preuve de citation
existante. Le sélecteur exige l'empreinte issue de la consultation courante
et ne réutilise pas un ancien dossier portable à la place de celle-ci.
Une décision contraire, expirée ou concurrente du registre bloque aussi
la récupération automatique d'une preuve locale ; l'absence seule ne
l'invalide pas. Les travaux existants, retraits et secondes revues de
faible ratio restent intacts.

Le validateur recalcule la projection depuis les attestations conservées,
leur portée et la politique épinglée ; la validité temporelle est
contrôlée à la date UTC courante. Une consultation groupée du registre local compare les preuves retenues
à son état courant avant la finalisation. L'application locale réutilise cette
finalisation si la revue et la base française correspondent exactement à
l'état déjà enregistré ; à défaut, le contrôle du registre demeure. La
préparation ordinaire du plan final ne répète pas cette consultation.
Avant les écritures anglaises finales ou leur reprise, le contrôle porte
sur les pages à créer ou à modifier et une synchronisation est tentée par le transport privé
configuré (si distant, registre enrichi exigé). Un instantané authentifié ancien
ou le dernier cache authentifié après une panne suffit si les décisions utilisées
restent admissibles et identiques. Le reçu anglais puis le reçu final conservent
le bilan de consultation (`portable_registry_check`) et, lorsqu'elle est connue,
la provenance et la fraîcheur du registre. Une décision absente, différente ou
concurrente interdit de poursuivre ; un changement du seul jour de consultation ne
modifie pas les verrous. Les revues historiques sans preuve portable et
les reprises strictement en lecture seule restent hors de ce contrôle.
Aucune recherche de passage, nouvelle attestation ni réécriture des
preuves signées n'est déclenchée. Un refus doit être traité hors Codex. Le test inter-dépôts utilise la politique épinglée
mais uniquement des attestations fictives. Le timer de distribution
reste V1 tant que sa migration explicite n'a pas été effectuée.
Aucune décision réelle de droits ni
autorisation de publication n'en résulte.

### Brouillon anglais en attente documentaire

Lorsque des correspondances ont été revalidées mais ne peuvent pas encore
être sélectionnées, le contexte en lecture seule
`reports/en_quote_documentary_pending.json` indique les identifiants et
empreintes de ces candidats. Codex traduit les autres champs sans toucher
aux lignes de citations déclarées. Le réimport conserve les deux fichiers
éditables en brouillon, avec le statut `quote_documentary_required` ; il
ne finalise pas la revue et n'avance pas les écritures. La couverture des
citations, les sources françaises et les preuves déjà sélectionnées restent
contrôlées. Il ne faut pas déclarer prématurément les attestations globales.

La reprise du même workflow vérifie le reçu local, les empreintes du
brouillon et des sources, le contexte et le verrou français. Elle consulte
uniquement les candidats conservés et les correspondances réservées, sans
nouvelle recherche répétée. Chaque preuve admissible est intégrée
immédiatement, même lorsqu'une autre occurrence reste en attente. Le
checkpoint existant est actualisé avec le périmètre résiduel, sans nouveau
ZIP intermédiaire. Les preuves locales v1 explicitement revues et liées
au candidat exact peuvent être sélectionnées lorsque la consultation du
registre signale seulement des attestations manquantes ; un refus, une
révocation ou une concurrence connue reste bloquant pour l'occurrence.
Le producteur externe n'est donc pas le seul moyen de terminer la revue
d'un candidat déjà revalidé. Utiliser les fiches de revue existantes :
édition, droits et complétude doivent être effectivement vérifiés, jamais
déduits de la présence d'un reçu ou d'un URL. Si le passage lui-même manque,
la réservation reste distincte d'une preuve de citation.

Lorsque le périmètre résiduel est vide, le rapport existant
`reports/en_quote_documentary_resume.json` conserve la liste cumulée des
occurrences sélectionnées. Le workflow enchaîne directement les contrôles
ordinaires de finalisation sur le brouillon conservé, sans nouveau ZIP.
Un paquet de continuation n'est préparé que si des secondes revues de
complétude ou des constats sémantiques nécessitent encore une décision.
Les autres corrections éventuellement détectées suivent leur parcours
ciblé habituel. Aucun contrôle de finalisation n'est supprimé.
Un résultat sans progrès ne déclenche pas une nouvelle campagne de
recherche ni une réédition du paquet. Ne pas recommencer la traduction,
ni convertir un refus documentaire en traduction IA implicite.
Ce parcours suppose encore un registre enrichi disponible pour examiner
les preuves portables ; les anciens Works et le V1 seul conservent leur contrat.

### Fragments autorisés au transfert : V3

Le format V3 ajoute uniquement les fragments anglais sélectionnés dont
une attestation de rétention en vigueur autorise explicitement la
conservation durable et le transfert chiffré. Les droits de publication
ne suffisent pas. V1 et V2 ne contiennent toujours pas ces textes.
L'option producteur `publish --include-retained-passages` réutilise
l'instantané AES-GCM, la clé, l'URL et la même base SQLite ; elle implique
les attestations V2 et ne doit pas être activée avant la migration
coordonnée. Le relais HTTPS historique ne sert pas V3.

La synchronisation de l'instantané authentifié peut importer ces fragments
via le producteur épinglé compatible. Une importation locale générique
ne les accepte pas implicitement. Une décision de rétention contraire
dans le registre de destination empêche de stocker le texte correspondant ;
elle est conservée. Les compteurs de transfert ne comportent aucun texte.
Le cache d'import exige l'égalité des reçus, attestations et fragments
transférés avant de sauter une importation identique. Une nouvelle
attestation contraire retire le passage de la table logique ; la
suppression de toutes les anciennes copies et sauvegardes n'est pas
garantie.

Le cache permet la réutilisation des fragments exacts dans le handoff ;
il ne remplace pas la revalidation fraîche du document anglais ni la
vérification du verrou français. Le nouveau pin est compatible V3 ; le
timer n'émet V3 que sur décision explicite après migration des clients.
Aucune donnée réelle n'est transférée par les tests.

### Préparation groupée d'un Work

L'option interne `SHARED_WAVE_ACTIVE` raccorde l'automatisation au
nouveau `prepare-wave` du résolveur. Le kit conserve les demandes de
200 occurrences au maximum et leurs handoffs individuels. Une seule
invocation partage l'auditeur frais et le chargeur des révisions épinglées
pendant ce Work : toutes les consultations des reçus précèdent les
recherches intégrées, réservées aux manques exacts. L'index de recherche
n'est ouvert que s'il existe des manques dans le mode intégré. La
matérialisation des modules et, en mode intégré, des données de recherche
ne se fait qu'une fois ; même si tout est déjà disponible, les données
de recherche sont extraites du pin mais l'index n'est pas ouvert.

Le kit contrôle le résumé privé, les empreintes de tous les handoffs,
les budgets cumulatifs, le sous-ensemble autorisé et le verrou français.
Le délai maximal de cette invocation groupée est 1 800 secondes.
Aucune conservation de fraîcheur entre invocations ou Works, aucune
nouvelle recherche sur un reçu non revalidé, aucune attestation implicite.
Le parcours de préparation explicite par lots reste disponible. Le
parcours automatique utilise le nouveau pin ; exécuter le setup existant
pour disposer de cet objet Git si nécessaire.

### Correspondances préparées : V4

Le format V4 ajoute des métadonnées de correspondance au même registre SQLite et au même instantané AES-GCM. Les reçus V1 à V3 restent lisibles. V4 exige le canal chiffré et une migration explicite du producteur après mise à jour des clients ; le timer conserve ensuite le format. Les décisions documentaires et droits ne sont jamais déduits de l'index.

Après un échec de consultation d'un reçu, une correspondance déjà connue reste réservée : le résolveur conserve l'identité française et la source anglaise sélectionnée, reconstruit seulement les fragments déjà délimités dont les empreintes concordent, et ne recherche aucune autre édition. Un localisateur seul ne permet pas de reconstruire le texte ; un conflit ou un dossier non résolu reste en attente.

Le bilan privé `quote_preparation` distingue les reçus revalidés et les `known_correspondence_hashes`. Le rapport automatique privé référence le handoff et le motif précis. Si le rapport de contexte `reports/en_quote_documentary_pending.json` contient `candidate_hashes` ou `known_correspondence_hashes`, conserver toutes les lignes réservées vierges ; traduire les autres champs sans attendre une nouvelle recherche. La reprise ne consulte que les réservations antérieures en mode `prepared`, et ne sélectionne un nouveau passage qu'après production d'un véritable reçu et des preuves nécessaires. Les fragments d'une correspondance ne sont jamais une preuve de publication.

Pour la campagne de novembre 2026, le dépôt privé conserve l'index de 206 dossiers et un transfert vérifié de 74 reçus supplémentaires. Importer celui-ci dans le registre principal sans écraser les reçus historiques, puis utiliser `publish --include-correspondences` sur le fichier chiffré existant. Les contrôles de droits et l'unicité restent indépendants.


### Citations publiées vérifiées directement, y compris les archives

Le résolveur MIA reste un accélérateur de récupération. Une citation d'un
autre fournisseur, ou un original anglais retrouvé directement, peut
utiliser le même contrat de rendu publié sans reçu MIA ni attestation du
producteur. Le candidat direct conserve le verrou français, l'occurrence
exacte, le passage littéral, l'URL de l'édition anglaise (y compris une
archive HTTPS) et son emplacement. La revue existante d'édition, de droits
et de complétude reste explicite : expliquer notamment pourquoi l'archive
ou l'autre adresse correspond au passage source. Le kit ne prétend pas
avoir lu ou juridiquement vérifié une page à partir du seul URL fourni.

Une seule commande traite tout un lot local :

    python kit/scripts/wikidebia_published_quote_review.py DEBAT --work-id WORK --local-batch LOT.json

LOT.json est une liste d'objets. Pour un passage direct, fournir
`citation_id`, `target_url`, `quote` (texte littéral), `locator`
(page, section, paragraphe ou capture) et, si elle est complète, la
`review` conforme à la fiche existante. Sans revue, le kit produit la
fiche vierge et le candidat. Pour terminer une revue d'un candidat déjà
conservé (direct ou résolveur), fournir seulement `candidate_sha256` et
`review` ; aucun nouveau handoff, accès au producteur ou téléchargement
du passage n'est exigé. L'empreinte du candidat dans la revue peut être
omise : le kit la lie mécaniquement, sans inventer d'attestation. Plusieurs
revues effectivement documentées peuvent être traitées en un lot.

**Ouvrage réparti entre plusieurs chapitres ou URL.** La même commande accepte également un objet contenant `shared_reviews` (groupes nommés) et `rows` (les lignes habituelles). Déclarer une seule fois par édition les champs communs, la revue bibliographique et, lorsque les preuves le permettent, les droits couvrant tous les passages du groupe. Chaque ligne conserve le texte exact, sa localisation, l'URL constatée et sa revue de complétude propre. Le kit développe mécaniquement ces décisions dans les preuves ordinaires, qui restent compatibles avec la sélection et la reprise existantes.

Chaque groupe de `shared_reviews` contient :
- `target_urls` : liste explicite des URL de chapitres couvertes, sans déduction par préfixe ou par domaine ;
- `edition` : champs communs de la fiche existante, dont `authors` et `work`, sans `link`, `page` ni `location` ;
- `edition_review` : revue commune complète, avec ses preuves et les crédits de traduction réellement vérifiés ;
- `applies_to_all_members: true` : attestation explicite que la décision couvre toutes les lignes rattachées au groupe ;
- `rights_review` (facultatif) : revue commune uniquement si les droits documentés couvrent effectivement toutes ces occurrences. Une exception de citation contextuelle reste individuelle.

Dans une ligne, remplacer `review` par `shared_review`, contenant `group` (nom du groupe), `edition` (champs spécifiques : `article`, `volume`, `issue`, `location`, `page`, sans écraser un champ commun), `evidence_urls` (incluant l'URL exacte du passage), `note` (preuve de rattachement du chapitre à l'édition), `completeness_review` (fiche existante). Fournir aussi `rights_review` dans la ligne si le groupe n'en contient pas. Les lignes indépendantes peuvent garder la fiche `review` classique. Les groupes de plusieurs chapitres sont des décisions explicites du relecteur, pas des rapprochements automatiques d'éditions ; une traduction ou édition différente exige un autre groupe. Une ligne invalide empêche les écritures du lot avant production des preuves. Aucun nouveau certificat, aucune commande supplémentaire, aucun changement des formats de preuve ni de l'autorisation de publication.

Les chemins `evidence_path` obtenus se transmettent ensemble à la
commande existante de sélection (`--evidence` répété). Pour un workflow
documentaire en attente, une preuve directe peut remplir une occurrence
réservée sans candidat résolveur revalidé, ou une ligne encore vierge
hors réservation ; le checkpoint est actualisé atomiquement. Une preuve
directe ne remplace jamais un candidat résolveur déjà réservé ni une
décision contraire connue. Les preuves locales des candidats résolveur
sont intégrées par la reprise incrémentale habituelle. Les traductions
déjà remplies ne sont pas écrasées. Toutes les protections de source,
de complétude, d'unicité et de publication restent applicables.

### Répétitions déjà présentes dans le débat français

Ne pas retraduire, reformuler, déplacer ni supprimer une citation uniquement pour éviter un doublon hérité. Le contrôle final reconnaît les répétitions si chaque occurrence est liée à sa source exacte dans le verrou français autoritatif et si leurs textes français littéraux normalisés sont identiques. Il indique `inherited_local_exact` et, pour une page sœur dont la révision est attestée dans le même périmètre, `inherited_public_exact`. Une page publique étrangère, une nouvelle occurrence ou une source française distincte reste soumise au contrôle ordinaire. Le validateur reproduit le constat à partir des octets du verrou, sans nouveau certificat éditorial. Les anciens audits réussis restent lisibles.

### Diagnostic groupé de la revue anglaise

La finalisation examine tous les arguments lorsque les dépendances communes (sources et vocabulaire) sont valides. Si des pages restent incomplètes, `reports/en_translation_page_preflight.json` indique les arguments localement prêts, le premier défaut constaté pour chaque argument bloqué et les citations individuellement invalides. Ce rapport est un diagnostic facultatif et non un reçu de publication. Corriger le lot signalé sans refaire les autres traductions. Le workflow conserve le retour importé et prépare directement un paquet de correction avec ce rapport ; il ne revient pas au brouillon antérieur à cause de ces défauts éditoriaux. Les contrôles collectifs et l'autorisation de publication demeurent nécessaires.

### Correction des seuls arguments encore bloqués

Après un diagnostic par page, si certains arguments sont localement prêts et d'autres bloqués, le paquet de correction contient `reviews/en/translation_correction_working.json` au lieu du brouillon anglais entier. Ce fichier éditable ne contient que les arguments à reprendre ; le brouillon complet reste local. Conserver `correction_base_sha256` et exactement les identifiants fournis. Le réimport réintègre ces lignes à leur emplacement original sans réécrire les arguments omis, puis exécute la finalisation ordinaire et les contrôles globaux. Les sources partagées et les métadonnées globales restent contrôlées. Aucun nouveau certificat ni commande supplémentaire n'est nécessaire. Cette projection ne constitue pas un verrou ni une autorisation de publication partielle. Les anciens paquets complets restent importables.

La sélection locale d'une citation avec `--replace-pending-package` réédite aussi les paquets ciblés : les arguments auparavant prêts dont la sélection a effectivement changé rejoignent le périmètre à contrôler, tandis que les autres restent conservés. Une erreur de réédition restaure le brouillon, le diagnostic et le paquet précédents.

Les nouveaux doublons exacts repérés par l'audit global rejoignent le même diagnostic ciblé, avec les identifiants de toutes les pages et occurrences en conflit ; les répétitions héritées restent admises. L'audit est fourni en contexte. Ne pas supprimer ni reformuler une citation pour masquer un conflit : corriger uniquement une erreur attestée, ou documenter le conflit. Un retour strictement inchangé qui laisse les mêmes blocages ne déclenche pas un nouveau paquet ; le précédent reste disponible. Une correction réelle ou un changement du diagnostic reste traité normalement.
