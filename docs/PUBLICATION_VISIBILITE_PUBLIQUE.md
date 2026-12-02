# Attestation indépendante de visibilité publique — publication bilingue

Le statut « publié et vérifié » n'est autorisé qu'après une vérification publique, anonyme et exhaustive, distincte des reçus d'écriture.

## Parcours et preuves

Après les écritures anglaises et françaises, mais avant l'installation locale et le reçu final :

1. Le kit ouvre l'URL publique du débat anglais par une connexion HTTPS indépendante, sans cookie, session bot ou jeton.
2. Il vérifie toutes les pages anglaises du plan (créées, ignorées, mises à jour ou réutilisées) au bon titre, avec le modèle attendu et le contenu attesté, dans l'API publique et le HTML public.
3. Il vérifie chaque page française du plan : le paramètre interlangue du wikitexte public doit pointer vers la bonne page anglaise et le HTML public doit contenir ce lien.
4. Il conserve un rapport local signé dans .state/final-publication/<débat>/<Work>/public-visibility-report.json, indiquant l'URL contrôlée, les nombres de pages et liens vérifiés et les écarts exacts.

Les pages anglaises réutilisées tardivement sont comprises lorsqu'elles figurent dans le reçu de réutilisation. Les descendants exclus du plan ne sont pas inventés comme des publications.

Les observations positives sont conservées sans expiration temporelle, tant que leur titre, révision, empreinte et date sont valides et que le Work, le plan, le manifeste et l'inventaire attendu n'ont pas changé. Une reprise ne relit que les observations manquantes ou invalides. Le rapport indique les dates extrêmes des observations et le nombre réutilisé : il atteste la visibilité aux dates observées, non l'état instantané de toutes les pages. Un contrôle initial réussi reste conservé à l'identique.

## Bilan obligatoire

- « publié et vérifié » : la totalité des pages anglaises et des liens français sont vérifiés par lecture publique.
- « publication partielle » : une page manque, une cible diffère, une page est redirigée, le contenu attendu ne correspond pas, ou le HTML public n'affiche pas le lien.
- « visibilité publique non confirmée » : panne réseau ou API, réponse publique incomplète, accès bloqué, ou vérification impossible.

Une anomalie concrète (« publication partielle ») reste bloquante et donne lieu à une correction ciblée. Une indisponibilité de la lecture publique (« visibilité publique non confirmée ») ne bloque plus la clôture ni l'installation locale si les deux reçus d'écriture sont valides et liés aux plans. Le statut technique `published` signifie alors que les écritures sont attestées, et non que leur visibilité a été vérifiée. Le programme conserve les observations et reçus déjà acquis sans rééditer les wikis.

Le reçu final lie l'URL publique, le statut effectif de visibilité et l'empreinte du rapport initial. Une reprise d'une publication déjà clôturée conserve la preuve initiale sans nouvel accès réseau. Un audit autonome ultérieur utilise public-visibility-recheck.json ; la première reprise d'un audit incomplet récupère les observations acquises, sauf demande explicite `--fresh`.

## Audit autonome (strictement en lecture publique)

    ./.venv/bin/python kit/scripts/wikidebia_public_visibility.py mon_debat --work-id EDIT-20261121-001 --project-root .

Cette commande requiert les plans définitifs et l'accès HTTPS public. Elle ne publie rien et retourne un statut d'échec si toutes les vérifications ne réussissent pas. Après un contrôle initial réussi, elle utilise un rapport de recontrôle distinct. L'option `--fresh` recommence volontairement un audit indépendant, même si un audit précédent n'était pas terminé.

## Limites

L'attestation publique contrôle le contenu, les titres, le rendu HTML et les destinations, mais ne remplace pas une revue éditoriale du fond. Les débats historiques déjà clôturés ne sont ni republiés ni rétroactivement transformés en nouveaux reçus vérifiés.

## Disponibilité réseau

L'audit indépendant est facultatif pour la clôture attestée. Son lecteur utilise un délai de connexion/lecture de 10 secondes. En cas de limitation HTTP 429, de panne de transport ou de serveur, ou de refus d'accès HTML/REST, il diffère les requêtes suivantes pour ce wiki au lieu d'attendre et de répéter la panne sur toutes les pages. Le motif, dont l'éventuel Retry-After, apparaît dans `network_deferred`. L'autre wiki peut être contrôlé ; une reprise ultérieure conserve les observations valides. Une erreur 403 de l'API peut toujours basculer vers REST. Aucun contournement de TLS ni de l'identité des sites n'est autorisé.
