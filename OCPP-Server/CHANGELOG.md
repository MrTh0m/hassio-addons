## 0.19.48

- **Nouveau** : diagnostic des gels du serveur. Le message « Serveur gelé pendant N s » donnait la durée d'un gel mais pas sa cause. Désormais, pendant le gel lui-même (au-delà de 4 s), un thread de surveillance écrit dans les logs serveur la pile d'appels de la boucle asyncio, c'est-à-dire la ligne exacte qui la bloque, puis une seconde pile si le gel dure encore 15 s. Toute requête SQLite de plus de 1 s est aussi signalée (« Requête SQLite lente »), avec sa durée, le thread qui l'a lancée (boucle asyncio ou thread de l'API) et le début de la requête ; une attente de verrou SQLite apparaît ainsi. Ces lignes figurent dans `logs-serveur.csv` du dump de diagnostic.

## 0.19.47

- **Corrigé** : la notification « Charge terminée » n'arrivait qu'au débranchement ou à l'arrêt manuel. La borne Schneider reste en « Charging » quand le véhicule a fini (aucun `SuspendedEV` dans les logs) et la transaction ne se ferme qu'au débranchement, parfois des heures plus tard. La fin de charge est maintenant déduite des relevés : courant consommé sous 1 A pendant 10 min, alors que la borne offre au moins 6 A, sans pause programmée en cours, après au moins 100 Wh délivrés. Notification « Charge terminée » avec le bilan (énergie, coût, durée de charge effective), une seule fois : une recharge d'équilibrage de quelques minutes ne renotifie pas (il faut plus de 1 kWh de reprise), et le débranchement qui suit n'envoie plus rien. Un arrêt avant la fin envoie « Charge arrêtée ». L'heure de fin est enregistrée sur la session (`charge_completed_at`). Relevés rejoués de plus de 5 min ignorés pour cette détection.
- **Nouveau** : notification « Véhicule branché sans charge » (nouvelle catégorie, activée une fois pour les utilisateurs existants). Deux cas : véhicule branché (connecteur `Preparing`) sans charge lancée, ou charge lancée que le véhicule ne consomme pas alors que la borne offre du courant. Délai réglable dans Réglages, Avancé (10, 15, 30 ou 60 min, 15 par défaut) pour éviter les fausses alertes ; une seule alerte par branchement ; rien pendant une pause programmée ni quand la borne limite le courant.
- **Modifié** : les notifications Home Assistant sont réservées aux administrateurs (affichage, choix des services et envoi). Les services enregistrés par un non-administrateur ne sont plus utilisés.
- **Amélioré** : les services Home Assistant ont un libellé lisible : pour l'application mobile, le nom de l'appareil tel qu'affiché dans Home Assistant (par exemple le nom du téléphone), avec `notify.xxx` en dessous.
- **Amélioré** : écran Notifications réorganisé en deux étapes : « 1. Où recevoir » (application sur cet appareil, Home Assistant pour les administrateurs), puis « 2. Quoi recevoir », proposé seulement quand au moins un canal est actif. Le résumé replié indique « désactivées » ou le nombre de canaux et de types.
- Nouveaux types d'événement MQTT pour l'entité « Événements » : `charge_completed` et `plugged_idle`. Routes `GET` et `PUT /api/settings/plugged-idle`.

## 0.19.46

- **Amélioré** : le bouton « Détails » / « Réduire » de l'encart « Chiffres clés » est maintenant dans le cadre, sur la ligne de la période, et non plus à côté du titre.
- **Amélioré** : la fenêtre Réglages est condensée. Chaque zone (Mon compte, Notifications, Données, Utilisateurs, Avancé, Zone de danger) se replie ou se déplie d'un clic sur son titre. Toutes sont repliées par défaut et l'état est mémorisé sur chaque appareil. Un résumé s'affiche à côté du titre replié (compte connecté, catégories et canaux de notification, nombre de comptes). Le bouton « Ajouter » des utilisateurs reste accessible sans déplier la zone.
- **Nouveau** : plusieurs services de notification Home Assistant par utilisateur (une case par service `notify`, par exemple un par téléphone ou un groupe). Un service choisi qui a disparu de Home Assistant reste affiché, marqué « introuvable », pour pouvoir le décocher. L'API accepte `ha_services` (liste) ; l'ancien champ `ha_service` reste accepté. Les réglages existants sont repris tels quels, sans migration.

## 0.19.45

- **Nouveau** : notifications réglables par utilisateur (Réglages, section Notifications, pour tous les comptes). Quatre catégories au choix : début et fin de charge (fin avec le bilan kWh, coût et durée), charge interrompue (arrêt d'urgence, coupure de courant, redémarrage de la borne, relances après un démarrage avorté épuisées ou sans succès), problème de borne (hors ligne depuis plus de 5 min puis de nouveau en ligne, file de messages bloquée, défaut signalé par un connecteur) et charge non autorisée. Un utilisateur ne reçoit que ce qui concerne ses véhicules et ses bornes ; un administrateur reçoit tout.
- **Nouveau** : notifications push dans l'application (PWA), y compris quand elle est fermée. Bouton « Activer sur cet appareil » dans les réglages, un abonnement par appareil, bouton de test. Demande un accès HTTPS (adresse externe ou Home Assistant en HTTPS) ; sur iPhone et iPad, l'application doit être installée sur l'écran d'accueil. Les clés VAPID sont générées au premier usage et conservées en base ; les abonnements expirés sont retirés automatiquement. Nouvelle dépendance `pywebpush`.
- **Nouveau** : notifications Home Assistant. Chaque utilisateur choisit un service `notify` (par exemple `notify.mobile_app_pixel`, liste lue dans Home Assistant), appelé via l'API Supervisor. ⚠️ L'add-on demande maintenant l'accès à l'API de Home Assistant (`homeassistant_api: true`) : Home Assistant le signale à la mise à jour.
- **Nouveau** : entité « Événements » par borne dans Home Assistant (plateforme MQTT `event`), déclenchée à chaque événement (`charge_started`, `charge_ended`, `charge_interrupted`, `charger_offline`, `charger_online`, `queue_blocked`, `connector_fault`, `unauthorized_charge`) avec ses attributs (véhicule, kWh, coût, durée, message). Sert de déclencheur à vos propres automatisations, indépendamment des réglages des utilisateurs.
- Routes `GET` et `PUT /api/notifications/settings`, `POST /api/notifications/push/subscribe` et `/unsubscribe`, `GET /api/notifications/ha-services`, `POST /api/notifications/test`.
- **Amélioré** : l'encart « Chiffres clés » de l'accueil a une vue réduite : le mois en cours sur une ligne (charges, énergie, coût, écart en %) ; un clic ou le bouton « Détails » déplie la vue complète. Réduit par défaut sur téléphone, déplié sur grand écran, et le choix est mémorisé sur chaque appareil.
- Tests dédiés (`test_notifications.py`), dont un aller-retour réel de chiffrement et de signature push.

## 0.19.44

- **Corrigé** : charge qui s'arrête toute seule quelques secondes après son démarrage. Observé surtout après un long repos du véhicule : environ 4 s après le `StartTransaction`, la borne voit le véhicule comme débranché (connecteur `Available` puis `Preparing` 2 s plus tard) et clôt la transaction avec `reason: EVDisconnected`, à 0 Wh ; la tentative suivante fonctionne. Le serveur relance désormais lui-même la charge (`RemoteStartTransaction`) avec le même idTag et le même véhicule, 3 s après l'arrêt, une fois le connecteur revenu sur `Preparing`. Au plus 3 relances pour une même charge ; aucune relance si le connecteur reste libre (vrai débranchement), si l'arrêt a une autre raison (arrêt sur la borne, redémarrage...), s'il a duré plus de 30 s ou délivré plus de 20 Wh, ou pour une charge non autorisée (`freeCharge`). Chaque relance est tracée dans les logs OCPP (`RemoteStartTransaction.retry`).
- **Nouveau** : réglage administrateur (Réglages, Avancé) « Relances automatiques d'une charge coupée au démarrage » : de 0 (désactivé) à 5, 3 par défaut. Routes `GET` et `PUT /api/settings/start-retry`. Même désactivée, une relance faite à la main dans les 2 minutes reste fusionnée avec la tentative avortée.
- **Nouveau** : les tentatives avortées sont fusionnées dans la charge qui suit. L'historique, les statistiques, l'accueil et Home Assistant ne voient qu'une seule charge : début et relevé de départ de la première tentative, véhicule conservé, relevés rattachés, la ligne de la tentative avortée est supprimée. La fusion s'applique aussi quand la charge est relancée à la main (ou par Home Assistant) dans les 2 minutes. Une pastille « N essais » signale ces charges dans l'historique (nouveau champ `start_attempts` des sessions). Pendant la relance, la tentative à 0 Wh n'est pas publiée comme « dernière charge » dans Home Assistant.
- **Nouveau** : prise en charge du réglage `StopTransactionOnEVSideDisconnect = false` sur la borne (Configuration OCPP). Avec ce réglage la borne doit garder sa transaction quand le véhicule est vu débranché : le serveur ne clôt plus la session dès `Available` ou `Preparing`. Si le connecteur est toujours libre 30 s plus tard, il demande l'arrêt à la borne (`RemoteStopTransaction`) puis, sans `StopTransaction` reçu 15 s après, clôt la session lui-même (pastille « auto »). Avec le réglage d'usine (`true`), rien ne change.
- **Corrigé** : gel du serveur (borne et MQTT déconnectés plusieurs minutes, puis charge `freeCharge` démarrée par la borne hors ligne). Les logs montraient `QueuePool limit of size 5 overflow 10 reached, connection timed out, timeout 30.00` : toutes les connexions à la base étaient prises, et chaque attente d'une connexion (30 s) bloquait la boucle qui traite les messages OCPP. Réserve de connexions portée à 60 (au-delà des 40 threads de l'API) avec une attente de 5 s au plus, base SQLite passée en mode WAL (une lecture longue ne bloque plus les écritures des messages OCPP ; deux fichiers `-wal` et `-shm` apparaissent à côté de la base) avec `busy_timeout` de 5 s.
- **Amélioré** : index sur la table des relevés (`meter_values`, 145 000 lignes en novembre) par transaction et par borne, connecteur et date. Chaque `MeterValues` reçu et chaque calcul de coût ou de statistiques parcourait toute la table. Créés automatiquement au démarrage sur une base existante.
- **Nouveau** : un gel de la boucle du serveur de plus de 3 s est signalé dans les logs serveur (WARNING « Serveur gelé pendant N s »), pour ne plus le découvrir seulement par ses conséquences.
- Tests dédiés (`test_aborted_start_retry.py`).

## 0.19.43

- **Nouveau** : entité « Connecteur N véhicule » (liste de choix) dans Home Assistant, en mode local. Elle désigne le véhicule de la prochaine charge : une charge démarrée depuis l'interrupteur « autoriser la charge » de Home Assistant, ou par le démarrage automatique, lui est rattachée comme un démarrage depuis l'interface (jusqu'ici ces charges partaient sans véhicule, avec l'idTag `MQTT` ou `WEBADMIN`). Les choix proposés sont les véhicules actifs associés à la borne (à défaut, tous les véhicules actifs) et « Aucun ». Par défaut : le véhicule de la dernière charge sur ce connecteur, ou l'unique véhicule possible. Pendant une session, la liste affiche le véhicule de la session et ne peut pas être modifiée.
- **Nouveau** : quatre capteurs par véhicule pour le mois civil en cours : « Charges du mois », « Énergie du mois », « Coût du mois » et « Distance du mois ». Même règle de calcul que l'historique mensuel de la fiche véhicule ; rafraîchis à chaque fin de charge, à chaque édition d'une charge et toutes les heures (remise à zéro au changement de mois).
- ⚠️ Le choix du véhicule est gardé en mémoire : après un redémarrage du serveur, le choix par défaut est recalculé.
- Tests dédiés (`test_mqtt_vehicle_select.py`).

## 0.19.42

- **Corrigé** : côté Home Assistant, un connecteur libre affichait encore l'énergie, le coût, la durée et le début de la dernière session, en doublon de « dernière charge », jusqu'à la charge suivante. Ces valeurs repassent à zéro (début de session : inconnu) dès que le connecteur revient à `Available`. En `Finishing` (câble encore branché) le bilan de la session reste affiché. Même remise à zéro côté véhicule à la fin de la session.
- **Corrigé** : la tension résiduelle remontée par la borne hors session (quelques volts) n'est plus publiée ; la tension passe à inconnu, la puissance et le courant à 0 quand le connecteur est libre.
- **Amélioré** : les énergies (totale, session, dernière charge) s'affichent en kWh dans Home Assistant et la durée de charge est déclarée comme une durée. Les topics MQTT, les valeurs publiées (Wh) et les identifiants des entités ne changent pas : la conversion est faite par Home Assistant, aucune entité n'est recréée.
- **Nouveau** : capteur « En ligne » par borne (connexion OCPP au serveur), publié à la connexion et à la déconnexion.
- **Nouveau** : trois capteurs par véhicule, calculés sur la dernière charge : « Consommation estimée » (kWh/100 km), « Coût aux 100 km » et « Dernière charge part de batterie » (%). Les deux premiers demandent l'odomètre de la charge et de la précédente, et au moins 10 km entre les deux ; sinon ils passent à inconnu.
- **Amélioré** : « Statut borne » et « Capacité batterie » sont rangés dans les entités de diagnostic.
- ⚠️ Le tableau de bord Énergie de Home Assistant convertit de lui-même l'historique de « énergie totale » de Wh en kWh. Une carte ou une automatisation qui lisait ces capteurs en Wh doit être adaptée.
- Tests dédiés (`test_mqtt_entities.py`).

## 0.19.41

- **Amélioré** : l'export du dump de diagnostic propose des raccourcis de période (1 h, 6 h, 24 h, 3 jours, 7 jours, 30 jours, aujourd'hui, hier, tout) et une plage personnalisée avec sélecteurs date et heure, plus un résumé de la plage demandée et une liste de limites de lignes. Remplace le champ « nombre d'heures » saisi à la main.
- **Nouveau** : historique mensuel et annuel dans la fiche véhicule (bouton i). Pour chaque mois ou année : nombre de charges, énergie, coût, €/kWh, temps de charge effectif et distance, avec l'écart par rapport à la période précédente (valeur et pourcentage), un graphique au choix de la grandeur et un tableau chronologique. L'année en cours est comparée à la même période de l'année précédente. Les mois civils suivent le fuseau d'affichage ; les mois sans charge sont affichés à zéro pour que « mois précédent » soit toujours le mois calendaire précédent. Les km d'une charge sont ceux parcourus depuis la charge précédente du véhicule.
- **Nouveau** : mêmes cumuls mensuels et annuels dans la fiche borne, avec la puissance maximale observée.
- **Nouveau** : encart « Chiffres clés » en haut de l'accueil : mois en cours (écart vs mois précédent) et année en cours (écart vs même période de l'an dernier). Tant qu'aucune charge n'a eu lieu dans le mois, l'encart présente le dernier mois comportant des charges, pour éviter un « -100 % » trompeur en début de mois. Nouvelle route `GET /api/summary` (un non-admin ne voit que ses véhicules) ; `GET /api/vehicles/{id}/stats` et `GET /api/chargers/{id}/stats` renvoient en plus un champ `monthly`.
- **Amélioré** : le formulaire d'ajout de véhicule est replié par défaut ; un bouton « Ajouter une voiture » l'ouvre, et il se referme après l'ajout.
- Tests dédiés (`test_monthly_stats.py`) : agrégation et mois vides, bascule de mois selon le fuseau, charges externes et valeurs inconnues, km depuis la charge précédente, routes véhicule, borne et résumé.

## 0.19.40

- **Corrigé** : la durée de fonctionnement de la borne n'apparaissait nulle part après la mise à jour : elle n'est connue qu'avec le `BootNotification` ou le `StartupOfTheDevice` de la borne, donc seulement après son prochain redémarrage. En attendant, la page Bornes affiche « Connectée depuis ... (démarrage de la borne inconnu) », et la fiche de la borne affiche aussi la durée.

## 0.19.39

- **Nouveau** : détection d'une file de messages de borne bloquée. Après une coupure du serveur de 10 à 15 min (par exemple pendant une sauvegarde de Home Assistant qui sature la machine), une borne Schneider cesse d'envoyer ses messages de transaction (`MeterValues`, `StartTransaction`, `StopTransaction`) alors que `Heartbeat` et `StatusNotification` passent encore. Rien ne le signalait, et la charge suivante restait « prête » côté serveur sans démarrer. Le nouveau module `queue_watch.py` repère deux symptômes : plus aucun relevé pendant une charge (seuil : 4 fois l'intervalle de relevé, 2 min minimum) et démarrage à distance accepté mais jamais confirmé après 60 s. Le défaut reste affiché jusqu'à un signe de vie (redémarrage de la borne, relevé récent, `StartTransaction`, `StopTransaction`). Il est visible par **tous les utilisateurs** : bandeau sur l'accueil, pastille sur la carte de la borne, badge « File de messages de la borne bloquée » dans l'état de santé. Les administrateurs disposent d'un bouton « Redémarrer la borne ».
- **Nouveau** : réglage administrateur (Réglages, Avancé) « Redémarrage automatique d'une borne dont la file est bloquée », **désactivé par défaut**. Activé, le serveur fait un reset logiciel uniquement si aucun connecteur de la borne n'est en charge, au plus une fois toutes les 30 min par borne, avec trace `Reset.auto` dans les logs OCPP.
- **Nouveau** : durée de fonctionnement de la borne (« En marche depuis ... ») sur la page Bornes, calculée depuis `SecurityEventNotification` `StartupOfTheDevice` (ou `BootNotification` à défaut) et conservée après un redémarrage du serveur.
- **Nouveau** : export du dump de diagnostic avec choix de la période (dernières heures ou plage de dates) et du nombre maximum de lignes par fichier. Le zip contient un `LISEZMOI.txt` (plage appliquée, nombre de lignes par fichier, troncatures) et `file-borne.json` (état de la surveillance, compteurs de `MeterValues` reçus et date du dernier). Les tampons de logs en mémoire passent de 2000 à 20000 entrées.
- **Corrigé** : une session clôturée par le serveur faute de vrai `StopTransaction` prenait `meter_stop = meter_start`, effaçant l'énergie mesurée. Le dernier relevé d'énergie reçu est maintenant utilisé, la session est marquée (`close_reason`, pastille « auto » dans l'historique) et, si les relevés rejoués arrivent ensuite, ils sont rattachés à la session puis l'énergie et le coût sont recalculés. Un vrai `StopTransaction` tardif efface le marquage.
- **Corrigé** : envoi d'une réponse sur un WebSocket déjà fermé pendant une rafale de reconnexions. L'erreur remontait en ERROR avec trace complète et gonflait l'indicateur « Erreurs serveur » ; elle est maintenant traitée comme une simple déconnexion (INFO).
- **Amélioré** : les `MeterValues` rejoués en retard sont tracés (`MeterValues.replay`) même quand la capture complète est désactivée.
- ⚠️ Les sessions déjà en base gardent leurs valeurs jusqu'à réouverture ou nouvelle clôture. Un reset de la borne avec la voiture branchée fait rejouer sa file : une session `freeCharge` refusée peut apparaître puis passer en `Finishing` jusqu'au débranchement et rebranchement.
- Conseil : planifiez les sauvegardes de Home Assistant en dehors des heures de charge, une sauvegarde lourde pouvant rendre le serveur muet plusieurs minutes.
- Tests dédiés (`test_queue_watch.py` et ajouts à `test_api.py`) : détection et persistance du blocage, relevé rejoué sans effet, reset automatique désactivé par défaut, délai de garde et jamais pendant une charge, uptime, rattrapage des relevés tardifs, conversion des erreurs de socket fermé, réglage et dump.

## 0.19.38

- **Corrigé (critique)** : une panne MQTT partielle (broker injoignable sans erreur immédiate) faisait répondre le serveur aux messages de la borne avec une quarantaine de secondes de retard, au-delà de son `MessageTimeout` (30 s). Conséquence : la borne coupait sa connexion WebSocket en boucle pendant une charge, plus aucun relevé n'était enregistré, et l'énergie, le coût et le graphique de la session restaient figés. La cause : chaque `MeterValues` déclenchait une dizaine de publications MQTT attendues une à une (10 s chacune au maximum, valeur par défaut d'aiomqtt) avant de répondre à la borne. Les publications passent désormais par une file d'attente bornée (2000 messages), vidée en arrière-plan avec un délai de 5 s par message ; la connexion MQTT est recréée après 3 échecs consécutifs et la file est repartie de zéro à chaque reconnexion (l'état complet est republié). Le protocole OCPP ne dépend plus jamais du broker.
- ⚠️ La session en cours lors de l'incident garde une énergie périmée jusqu'à son `StopTransaction` (compteur réel de la borne).
- Tests dédiés (`test_mqtt_nonblocking.py`) : retour immédiat avec un broker bloqué, file bornée, vidage avec délai, abandon après échecs consécutifs.

## 0.19.37

- **Corrigé** : une session pouvait afficher le double de l'énergie réelle (et le double du coût). Par exemple 456 Wh affichés pour 228 Wh au compteur. Après un redémarrage de la borne, l'arrêt rejoué précédait dans le temps les relevés de la même session reçus ensuite ; la somme des paliers croissants recomptait alors deux fois la même énergie. Le registre d'énergie d'une borne ne faisant que croître, un relevé inférieur au maximum déjà vu est désormais ignoré (nouveau helper `_increasing_steps`, utilisé par l'énergie et par le coût par tranche tarifaire). Le comportement d'une session normale, et le cas du `meter_stop` replié sur `meter_start` corrigé en 0.19.30, restent inchangés.
- **Corrigé** : les relevés `MeterValues` rejoués par la borne étaient datés de l'heure de réception, comme l'étaient avant 0.19.35 les `StartTransaction`/`StopTransaction`. Ils reprennent maintenant le `timestamp` du message (`_ocpp_ts`), ce qui rend aussi correct le contrôle de fraîcheur de l'occupation de l'alimentation. Garde-fou : pour un relevé rattaché à la session active, une date antérieure à son début (horloge de borne déréglée) retombe sur l'heure de réception, pour que ce relevé reste dans la fenêtre de calcul d'énergie et de coût.
- ⚠️ Les sessions déjà en base gardent leurs valeurs : l'énergie d'une session doublée ne sera recalculée qu'en la rouvrant ou en la clôturant à nouveau.
- Tests dédiés (`test_meter_value_timestamps.py`) : relevé rejoué daté de la borne, relevé en direct sur session active, relevé antérieur au début de session, relevé sans date, énergie et coût non doublés, session normale inchangée, régression 0.19.30.

## 0.19.36

- **Corrigé** : une charge arrêtée à distance pendant un état `SuspendedEV` restait « active » indéfiniment. Constaté sur une borne Schneider : `RemoteStopTransaction` accepté, connecteur passé en `Finishing`, mais aucun `StopTransaction` envoyé par la borne. La transaction gardait un `stop_time` vide (« Fin » vide dans l'historique) et n'apparaissait jamais comme « dernière charge terminée ». Le serveur clôt désormais lui-même la transaction si le `StopTransaction` n'est pas arrivé 45 s après le passage en `Finishing` (nouveau helper `finalize_orphan_transaction`). `meter_stop` reprend le dernier relevé d'énergie reçu, le coût et le MQTT sont mis à jour, et un `StopTransaction` tardif de la borne écrase ensuite ces valeurs par les vraies. Le planificateur sert de filet si le serveur redémarre pendant le délai, et clôt aussi une transaction déjà orpheline au premier passage après la mise à jour.
- **Corrigé** : le taux d'occupation de l'alimentation restait figé (98,2 % pendant 9 h) sur une charge suspendue. `/api/occupancy` retenait le dernier relevé `Power.Active.Import` même quand la borne n'en envoyait plus. La puissance ne compte maintenant que si le connecteur est en `Charging` et si le relevé a moins de 15 min.
- **Amélioré** : la **charge effective** (connecteur en `Charging`) devient la durée principale partout, et la durée totale « Branché » (pauses et attente avant débranchement incluses) passe en secondaire, en gris et clairement libellée. Cartes « Charge en cours » et « Dernière charge terminée » : « Charge 3h48 » puis « Branché 12h51 ». Tableau Historique et historique de la fiche borne : la colonne « Durée » est remplacée par « Charge » et « Branché ». Les charges externes n'affichent plus de durée. Les anciennes sessions sans suivi de charge effective n'affichent que « Branché ».
- **Amélioré** : la colonne « Fin » de l'historique affiche « en cours » tant que la transaction est active, au lieu d'une cellule vide.
- ⚠️ La transaction déjà bloquée avant cette version sera clôturée avec une heure de fin approximative (dernière notification `Finishing`), modifiable depuis l'historique.

## 0.19.35

- **Corrigé** : les dates des transactions rejouées par la borne étaient fausses. Après une coupure ou un redémarrage, une borne rejoue sa file de messages (parfois plusieurs jours après l'arrêt réel), et le serveur enregistrait l'heure de réception au lieu du `timestamp` du message. Une transaction pouvait apparaître terminée des jours après son arrêt, et une charge de quelques secondes s'affichait « 00:42 → 00:42, 0h00 ». `StartTransaction` et `StopTransaction` utilisent désormais la date annoncée par la borne (nouveau helper `_ocpp_ts`) : lecture ISO 8601 avec `Z` ou décalage, repli sur l'heure de réception si le champ est absent ou illisible, résultat borné à l'heure de réception (une horloge de borne en avance ne crée jamais de date future).
- **Corrigé** : un `stop_time` rejoué ne peut plus être antérieur au `start_time` de la transaction (durée négative possible sur une transaction créée avant ce correctif), et `charging_seconds` ne peut plus devenir négatif lorsque `charging_since` est postérieur à l'arrêt rejoué.
- **Corrigé** : la borne envoie des `SecurityEventNotification` au démarrage (`StartupOfTheDevice`, `SettingSystemTime`), une action de l'extension sécurité d'OCPP 1.6 hors profil standard que le serveur rejetait en `NotImplemented` avec une erreur loguée à chaque démarrage. Un handler accuse désormais réception (réponse vide) et consigne l'événement dans les logs OCPP.
- ⚠️ Les transactions déjà en base avant cette version gardent leurs dates d'origine : seul le comportement à venir est corrigé.
- Tests dédiés (`test_replayed_timestamps.py`) : lecture de l'horodatage (suffixe `Z`, décalage, valeur naïve, valeurs illisibles, date future), début et fin rejoués conservés, absence de `timestamp`, arrêt jamais antérieur au début, `charging_seconds` jamais négatif, et accusé de réception `SecurityEventNotification` de bout en bout par la route de la bibliothèque `ocpp`.

## 0.19.34

- **Corrigé (critique)** : après un incident de file OCPP bloquée, une borne Schneider a démarré une charge locale (idTag par défaut `freeCharge`) alors que le serveur avait répondu `Blocked` à l'`Authorize`/`StartTransaction` — et a continué de charger malgré ce refus. `on_start_transaction` ne créait alors **aucune** `Transaction` dans ce cas, laissant la charge tourner (courant réel compris) sans qu'aucune trace ne le signale nulle part. Une session refusée est désormais **toujours créée et suivie** normalement (nouveau champ `Transaction.unauthorized`), avec un `transaction_id` réel (jamais 0) pour que les `MeterValues`/`StopTransaction` qui suivent s'y rattachent au lieu de rester orphelins. Le serveur continue de répondre honnêtement `Blocked` à la borne, il ne ment pas sur l'autorisation, seule la visibilité change.
- **Nouveau** : deux indicateurs État de santé dédiés à cet incident : « Charge en cours sans transaction associée (non suivie) » (filet de sécurité générique) et « Sessions démarrées avec un idTag non autorisé (24h) » (surface les sessions `unauthorized`, pour vérification : idTag à enregistrer comme véhicule, ou config de la borne à revoir).
- **Nouveau** : liste d'autorisation locale par borne (OCPP `SendLocalList`). Un véhicule peut désormais être associé à une ou plusieurs bornes (nouvelle table `vehicle_chargers`, cases à cocher « Bornes associées » dans le formulaire véhicule, création et modification) ; la borne reçoit alors la liste des idTags autorisés à charger dessus, resynchronisée automatiquement à chaque changement d'association et à chaque reconnexion (`BootNotification`). Objectif : que la borne elle-même refuse un idTag inconnu au lieu de démarrer une charge que le serveur n'a pas validée. ⚠️ Expérimental : rien ne garantit qu'un firmware donné respecte davantage cette liste qu'il ne respecte déjà un `Blocked` explicite (constaté ci-dessus), à vérifier en conditions réelles.
- Tests dédiés (`test_unauthorized_start.py`) : idTag inconnu toujours suivi, idTag de véhicule connu accepté, `auth_mode=free` inchangé, remontée dans le bandeau de santé, construction de la liste d'autorisation locale (véhicules associés/désactivés).

## 0.19.33

- **Nouveau** : bouton **Redémarrer le serveur** dans Réglages → Avancé (admin). Redémarre l'add-on via l'API Supervisor de Home Assistant, avec confirmation renforcée si une charge est en cours, puis recharge automatiquement l'application quand le serveur est de retour. Nouvel endpoint `POST /api/server/restart`. ⚠️ Nécessite la nouvelle permission `hassio_api` : la mise à jour de l'add-on la fait prendre en compte (le score de sécurité affiché par HA baisse légèrement, c'est attendu). Tests dédiés (`test_server_restart.py`).
- **Nouveau** : réglage global du **fuseau horaire** d'affichage et d'export (Réglages → Avancé, nom de zone IANA, `Europe/Paris` par défaut). S'applique aux Logs OCPP et Logs serveur (abréviation du fuseau affichée à côté de chaque heure) et à tous les exports CSV. Les données restent stockées en UTC en base.
- **Nouveau** : les fichiers exportés portent la date et l'heure réelles de l'export dans leur nom (ex. `logs-serveur_2026-09-25_14h30.csv`), dans le fuseau configuré, au lieu de dépendre du suffixe `(2)` ajouté par le navigateur.
- **Nouveau** : bouton **Exporter un dump complet** (zip) dans la barre des sous-onglets Débug : logs OCPP, logs serveur, statuts connecteurs, transactions, clés de configuration, bornes et relevés de compteur récents en un seul fichier. Nouvel endpoint `GET /api/diagnostics/dump`.
- **Nouveau** : indicateur État de santé « Connecteur bloqué en Preparing après un échec de démarrage », qui détecte précisément le blocage interne observé sur une borne réelle (plus parlant qu'un simple comptage de démarrages refusés). La carte propose directement **Redémarrer la borne** en un clic pour chaque connecteur concerné.
- **Nouveau** : bouton permanent **Redémarrer la borne** (Reset OCPP logiciel) dans la modale de configuration d'une borne, nouvelle section « Maintenance » (admin, mode local). Jusqu'ici il n'apparaissait que lorsqu'une clé de configuration attendait un redémarrage. Grisé si la borne est hors ligne.
- **Corrigé** : la confirmation « charge en cours » avant un redémarrage de borne vérifie désormais l'état réel des connecteurs, quel que soit l'endroit d'où le redémarrage est lancé (depuis la carte État de santé, elle était toujours considérée comme absente).
- **Amélioré** : onglet **Véhicules** aligné sur les Bornes. Le tableau affiche désormais Total kWh, Total €, €/km et km/kWh pour chaque véhicule ; les actions passent en icônes (fiche « i » + crayon), et Désactiver / Réactiver / Supprimer définitivement sont déplacés dans la modale d'édition, en zone de danger.
- **Amélioré** : le fuseau horaire d'affichage/export se choisit maintenant dans une **liste déroulante** (toutes les zones IANA valides, nouvel endpoint `GET /api/settings/timezones`) plutôt qu'en texte libre, pour éliminer tout risque de faute de frappe.
- **Amélioré** : sur une borne désactivée, le crayon ouvre désormais sa modale **Réglages** habituelle (réduite à son nom et à la suppression définitive, les autres réglages n'ayant pas de sens tant qu'elle n'est pas réactivée), au lieu d'une mini-modale « Renommer » à part.
- **Amélioré** : suppression définitive d'un véhicule plus sélective. Les sessions faites sur une borne locale encore présente dans l'app (active ou désactivée) sont désormais **conservées** dans l'historique de cette borne (véhicule détaché, nom gardé en snapshot, marqué « véhicule supprimé ») au lieu d'être effacées avec le véhicule ; seules les charges externes ou liées à une borne déjà supprimée définitivement le sont encore réellement. Évite de perdre un pan de l'historique d'une borne à chaque suppression de véhicule. Tests dédiés (`test_vehicle_hard_delete_cascade.py`, `test_settings_timezones.py`).

## 0.19.32

- **Amélioré** : l'onglet "État de santé" devient un sous-onglet Débug à part entière (point d'entrée par défaut de Débug), avec une vraie mise en page : les anomalies ressortent en cartes cliquables (détail au clic), les indicateurs sans souci se replient en simples puces plutôt que d'encombrer l'écran. Plus de bandeau dupliqué en haut des 3 autres sous-onglets.
- **Corrigé** : les règles CSS `.tab-btn` étaient mal placées à l'intérieur des accolades de `.linkbtn` (bug préexistant, sans impact visible constaté).

## 0.19.31

- **Nouveau** : bandeau "État de santé" en haut de l'onglet Débug, avec 12 indicateurs (connecteurs bloqués/en défaut, sessions fantômes, sessions à 0 kWh malgré un coût réel, sessions de durée quasi nulle, bourrasques de reconnexion réseau, coupures MQTT, erreurs serveur, anti-tripping suivi d'un défaut, démarrages refusés à répétition, clés de config en attente de redémarrage, consommation kWh/100km hors norme, bornes hors ligne). Nouvel endpoint `GET /api/diagnostics/health`.
- Le résultat Accepted/Rejected/Blocked d'un démarrage de charge est désormais journalisé dans le journal OCPP structuré (jusque-là visible seulement dans les logs bruts), nécessaire à l'indicateur "démarrages refusés".

## 0.19.30

- **Corrigé** : une session fermée via le filet de sécurité (StopTransaction perdu, `meter_stop` replié sur `meter_start`) affichait 0.00 kWh alors que le coût et P. Max restaient corrects. Le calcul d'énergie totale utilise désormais la même somme de paliers croissants que le calcul de coût, au lieu d'un dernier-moins-premier sensible à ce cas.
- **Corrigé** : le graphique d'occupation d'une session pouvait afficher un axe des temps aberrant (relevé d'une autre session ayant hérité du même `transaction_id` après réutilisation d'id SQLite). Même filtrage défensif (borne + connecteur + fenêtre temporelle) que le calcul de coût désormais appliqué à ce graphique.
- **Nouveau** : le graphique d'occupation de l'abonnement est désormais aussi affiché directement sur **Accueil**, dans la carte "Charge en cours", en plus du détail connecteur.
- **Nouveau** : les onglets "Logs OCPP", "Logs serveur" et "Base de données" sont regroupés dans un onglet unique **Débug** (toujours conditionné au mode débug), avec une barre de sous-onglets pour naviguer entre les trois.
- **Corrigé** : le numéro de version n'était pas visible en affichage mobile (menu en bas d'écran). Il apparaît maintenant sous le titre de la vue, dans la barre du haut.

## 0.19.29

- **Corrigé** : le workflow CI publiait l'image sur `main` alors que c'est `dev` la branche réellement installée (app en bêta, peu de commits sur `main` pour l'instant). La 0.19.28 avait été buildée sans jamais être poussée sur GHCR, d'où l'échec de mise à jour ("manifest unknown"). Un push sur `dev` publie désormais réellement l'image ; `main` reste en build de validation seulement.

## 0.19.28

- **Nouveau** : l'add-on est désormais publié en image préconstruite multi-arch (amd64/aarch64) sur GHCR (`ghcr.io/mrth0m/ocppserver`) au lieu d'être reconstruit localement à chaque mise à jour. Les mises à jour deviennent un simple téléchargement, avec une vraie barre de progression côté Home Assistant, au lieu d'un rebuild silencieux sur le Raspberry Pi.

## 0.19.27

- **Corrigé** : la durée de vie du token de connexion passe de 24h à 30 jours. Usage familial sur réseau privé, aucune raison de forcer une reconnexion quotidienne.
- **Nouveau** : suivi du temps de charge EFFECTIF (statut `Charging` uniquement), distinct du temps total depuis le branchement. Affiché en "Charge effective" sur la carte "Charge en cours" dès qu'il y a un vrai écart avec la durée totale (ex. charge suspendue par le délestage TIC).
- **Corrigé** : une course entre deux connexions WebSocket pour la même borne (reconnexion rapide suite à une coupure réseau brève) pouvait faire planter le serveur (`websocket.send` après `websocket.close`) et, dans certains cas, faire perdre le suivi du statut "connectée" de la borne. L'ancienne connexion est maintenant explicitement fermée avant que la nouvelle prenne le relais.
- **Corrigé** : une transaction encore marquée active en base pouvait rester ouverte pendant des heures si le `StopTransaction` correspondant s'était perdu (ex. pendant l'incident réseau ci-dessus), faussant l'affichage (session de plusieurs dizaines d'heures, session fantôme à 0 kWh juste après) et bloquant à tort le démarrage automatique d'une vraie nouvelle charge. Une transaction active est désormais aussi clôturée automatiquement quand le connecteur repasse à `Preparing` (pas seulement `Available`).

## 0.19.26

- **Nouveau** : graphique de progression de l'occupation de l'abonnement électrique (puissance délivrée / puissance souscrite dans le temps) affiché dans le détail d'un connecteur, pour la charge en cours ou la dernière charge terminée. S'appuie sur les relevés `Power.Active.Import` déjà stockés, pas de nouvelle collecte. Ligne pointillée à 100 % pour repérer visuellement une session qui a talonné ou dépassé la puissance souscrite (nouvel endpoint `/api/chargers/{id}/sessions/{transaction_id}/power-history`).

## 0.19.25

- **Nouveau** : bouton d'export CSV des clés de configuration OCPP dans l'onglet **Configuration OCPP**, à côté du bouton de rechargement. Même mécanisme que les exports existants (historique, logs, tables DB). Utile pour garder une trace ou comparer avant/après la modification d'une clé (ex. `TICMode`, seuils de courant).

## 0.19.24

- **Corrigé (critique)** : une borne pouvait rejouer un backlog de relevés `MeterValues` bufferisés (datés de plusieurs jours dans le passé, `transactionId` différent) EN PLEIN MILIEU d'une vraie session, ce qui écrasait régulièrement la progression réelle de l'énergie (kWh figs à 0 alors que la charge avançait vraiment). Observé en prod sur une Schneider après un redémarrage : elle a rejoué 5 jours de relevés bufferisés (`transactionId=0`) intercalés avec les vrais relevés de la session en cours. Un relevé `MeterValues` n'est désormais rattaché à la session active que si le `transactionId` annoncé par la borne correspond réellement (reste stocké sinon, juste détaché, rien n'est perdu). Compatible avec les bornes qui n'envoient pas ce champ du tout. Tests dédiés (`test_meter_values_transaction_id.py`), dont une reproduction directe de l'incident.

## 0.19.23

- **Nouveau** : onglet **Logs serveur**, à côté de **Logs OCPP** (renommé pour clarifier). Capture les logs applicatifs (serveur, pont MQTT, exceptions non gérées), en complément du journal OCPP existant qui ne couvre que les échanges protocolaires — exactement ce qui manquait pour diagnostiquer l'incident MQTT de la 0.19.22 sans sortir de l'appli. Filtres logger/niveau, bascule « en direct », export CSV, même accès réservé (admin + mode debug) que Logs OCPP.

## 0.19.22

- **Corrigé (critique)** : une panne MQTT temporaire pouvait faire déconnecter une borne en boucle (exception non rattrapée dans les gestionnaires OCPP). Toutes les publications MQTT passent maintenant par une fonction unique qui absorbe systématiquement les pannes du broker. Tests dédiés (`test_mqtt_resilience.py`).

## 0.19.21

- MQTT : nouvelles entités par connecteur — courant, tension, énergie session, coût session, début de session, dernière charge (énergie/coût). `énergie` renommée `énergie totale` (registre à vie, à utiliser pour le tableau de bord Energy ; ne pas y ajouter `énergie session` en plus, double comptage).
- MQTT : chaque véhicule est maintenant son propre appareil HA (état de charge, session en cours, dernière charge, odomètre, km depuis la charge précédente, capacité batterie), plutôt que des capteurs accrochés à la borne.
- MQTT : le nom de l'appareil d'une borne suit son nom d'affichage au lieu de l'id technique brut. ⚠️ Renommer une borne déjà en prod change ses `entity_id` HA.
- Luminosité : la réduction nocturne s'applique aussi en mode Fixe (ne fonctionnait qu'en Auto).
- Luminosité : section Réglages redessinée (carte pleine largeur, réduction nocturne partagée Fixe/Auto, panneau nuit en grille).
- Réglages borne : champs regroupés dans une seule carte, espacements resserrés.
- Véhicule : capteurs de session affichent des valeurs par défaut (pas en charge, 0) au lieu de « Inconnu » avant la première charge.
- Véhicule : « Kilométrage » renommé « Odomètre (dernière charge) », nouveau capteur « Km depuis la charge précédente ».

## 0.19.20

- **Nouveau** : pilotage automatique de la luminosité (`LightIntensity`), en plus du curseur manuel existant. Choix exclusif par borne entre deux modes :
  - **Fixe** (comportement historique) : le curseur unique manuel, rien d'automatique.
  - **Auto** : deux valeurs distinctes, "en charge" (véhicule branché, quel que soit le connecteur sur une borne à plusieurs) et "libre" (aucun véhicule), poussées automatiquement à chaque changement d'occupation. Réduction nocturne optionnelle en points de pourcentage (pas un facteur) entre deux horaires, appliquée par-dessus la valeur active. Les valeurs des deux modes sont mémorisées indépendamment : basculer entre fixe et auto ne fait rien perdre.
  - Apprentissage automatique et passif de la prise en charge de l'extinction totale (0%) par la borne (observé lors de tout essai réel, manuel ou automatique) : sert de plancher à la réduction nocturne, 1% tant que non confirmé, 0% si confirmé accepté.
  - N'a d'effet que sur une borne possédant réellement la clé `LightIntensity`.
  - ⚠️ Les horaires de réduction nocturne sont évalués en UTC (comme les heures creuses existantes) : à vérifier que le fuseau du conteneur correspond à l'heure locale souhaitée.

## 0.19.19

- **Corrigé** : quand une borne refuse une valeur de configuration OCPP (`Rejected`/`NotSupported`) ou que la requête échoue, le champ concerné (curseur de luminosité y compris) revient automatiquement à la dernière valeur réellement confirmée par la borne, au lieu de rester affiché sur la valeur refusée comme si elle avait été appliquée. S'applique à tous les champs de l'onglet Configuration OCPP, pas seulement à la luminosité.

## 0.19.18

- **Amélioré** : le champ Luminosité (LED) devient un curseur (slider) par pas de 5 %, avec la valeur affichée en direct, au lieu d'un champ numérique à taper. L'enregistrement se déclenche au relâchement du curseur, sans bouton séparé.

## 0.19.17

- **Corrigé** : le champ Luminosité (LED) ajouté en 0.19.16 précise désormais l'échelle, 0 à 100 (pourcentage de l'intensité maximale), plutôt qu'une plage non confirmée. Basé sur la documentation OCPP 1.6 d'un autre constructeur (ABB) qui documente la même clé `LightIntensity` avec cette sémantique de pourcentage.

## 0.19.16

- **Nouveau** : la clé OCPP `LightIntensity` (luminosité du bandeau LED, observée sur les bornes Schneider) est désormais remontée dans l'onglet **Réglages** sous forme d'un simple champ numérique avec bouton Enregistrer, visible même hors mode debug, plutôt que de nécessiter un passage par la configuration OCPP brute. Elle n'apparaît que si la borne possède réellement cette clé (absente sur les simulateurs MicroOcpp). Après revue de l'ensemble des clés d'une borne réelle, c'est la seule identifiée comme pertinente pour ce traitement à ce stade : les autres clés modifiables touchent au réseau, à la sécurité (ex. `SecurityProfile`, risqué à exposer sans garde-fou) ou à des comportements protocolaires trop techniques pour un réglage grand public.

## 0.19.15

- **Corrigé** : incohérence d'affichage quand une borne est hors ligne. Les puces de connecteur ("Conn. 1 · Disponible", etc.) continuaient d'afficher le dernier statut connu en base, même quand la borne elle-même était marquée hors ligne, ce qui pouvait laisser croire à tort qu'on pouvait démarrer une charge. Désormais, dès qu'une borne est hors ligne, tous ses connecteurs s'affichent "Indisponible" (Accueil, liste Bornes, fiche borne), via une fonction centralisée (`effectiveConnectorStatus`) réutilisée partout pour rester cohérent.
- **Amélioré** : refonte de l'onglet **Configuration OCPP** :
  - Le tableau ne déborde plus de la modale (PC comme mobile) : colonnes à largeur fixe et coupure de mot sur les valeurs longues sans espace.
  - Ajout d'un bouton "i" par clé affichant une description (rôle, type attendu, valeurs possibles) pour les clés standard du protocole OCPP 1.6. Les clés propres au constructeur (ex. préfixe `Cst_` chez Schneider) affichent un message générique faute de documentation officielle.
  - Les clés booléennes reconnues (ex. `AuthorizeRemoteTxRequests`) sont désormais éditées via une liste déroulante true/false plutôt qu'un champ texte libre, pour éliminer tout risque de faute de frappe.
  - Cet onglet est désormais réservé au **mode debug** (même réglage que Logs et Base de données) : c'est un outil avancé, pas un réglage grand public.

## 0.19.14

- **Nouveau** : gestion du statut `RebootRequired` renvoyé par une borne à un `ChangeConfiguration`. Jusqu'ici, toute réponse OCPP différente d'une erreur HTTP affichait le même message de succès générique, même quand la borne signalait qu'un redémarrage était nécessaire pour appliquer la valeur (ex. `Cst_BackendUrl` sur le simulateur MicroOcpp). Désormais :
  - L'onglet **Configuration OCPP** affiche un bandeau et un badge ⏳ sur les clés dont la borne a accepté la nouvelle valeur mais attend un redémarrage pour l'appliquer (suivi côté serveur, remis à zéro automatiquement au `BootNotification` suivant).
  - Nouveau bouton **Redémarrer la borne** (Reset OCPP, redémarrage logiciel), avec confirmation renforcée si une charge est en cours sur un connecteur.
  - Le toast de confirmation distingue maintenant `Accepted` (succès), `RebootRequired` (avertissement), `Rejected`/`NotSupported` (échec), au lieu d'un message identique dans tous les cas.
  - Améliorations diverses de la modale : compteur de clés, bouton de rafraîchissement, bouton d'enregistrement désactivé pendant l'appel.

## 0.19.13

- **Fix critique** : la charge externe (ajouter une charge sur borne tierce) échouait systématiquement avec une erreur 500 (`NOT NULL constraint failed: transactions.charger_id`), depuis l'introduction de cette fonctionnalité. La table `transactions` avait été créée avant que `charger_id` devienne nullable côté modèle ; l'ancienne contrainte NOT NULL restait gravée dans le schéma SQLite existant et bloquait toute insertion sans borne associée. Migration automatique au démarrage (recréation de la table selon le schéma à jour, données et MeterValues préservés).
- L'énergie (kWh) d'une charge externe est désormais optionnelle à la saisie : utile pour tracer une charge dont la valeur réelle est inconnue ou perdue, à compléter plus tard via Modifier. Une valeur non renseignée s'affiche distinctement d'une charge ayant réellement délivré zéro kWh.

## 0.19.12

- **Fix critique** : une session pouvait hériter des MeterValues (donc de l'énergie et du coût) d'une toute autre charge, sur une autre borne et à une autre date. Cause : "Supprimer tout l'historique" effaçait les transactions sans toucher à leurs MeterValues, qui restaient orphelins ; SQLite réutilisant les id auto-increment libérés, une nouvelle session pouvait retomber sur un id d'une ancienne transaction supprimée et hériter de ses relevés.
  - La suppression totale de l'historique efface désormais aussi les MeterValues.
  - Le calcul d'énergie filtre les MeterValues par borne et connecteur, pas seulement par id de session.
  - Garde supplémentaire : tout relevé dont l'horodatage tombe hors de la fenêtre de la session (marge de 10 min) est ignoré.
  - Les sessions déjà affectées se corrigent avec le bouton **Recalculer depuis compteur** (Historique → Modifier).

## 0.19.10

- **Fix critique** : le décorateur `@on(Action.meter_values)` avait disparu sur le handler `MeterValues` en mode local (régression post-0.19.5). Les trames MeterValues envoyées par une borne locale (dont la Schneider) étaient rejetées sans routage, donc jamais enregistrées : le kWh et le coût d'une charge en cours restaient figés à vide pendant toute la session. Restauré.
- Fix : en mode relais, l'énergie annoncée en kWh par la borne n'était pas normalisée en Wh avant publication MQTT (incohérence de facteur 1000 sur le capteur énergie), contrairement au mode local. Harmonisé.
- Fix : la modale de détail d'un connecteur affichait l'UUID technique de la borne au lieu de son nom d'affichage.
- Fix : id HTML dupliqué (`ocpp-tab-body`) entre le placeholder et le contenu chargé de l'onglet Configuration OCPP.
- Fix : un token de session expiré laissait certaines pages vides sans jamais rediriger vers l'écran de connexion (la plupart des appels ne passaient pas par la fonction qui gérait déjà le 401). Un intercepteur global détecte maintenant n'importe quel 401 et redéclenche la connexion.
- Fix : le compte `admin` était modifiable comme un utilisateur normal (permissions, associations de véhicules/bornes, mot de passe) alors qu'il voit tout par définition et que son mot de passe est géré par la configuration de l'add-on. Bloqué côté serveur (pas seulement masqué côté interface).
- Sécurité : les routes du journal OCPP (`/api/logs*`) n'étaient protégées que côté interface, la permission « Voir les logs OCPP » n'était jamais vérifiée côté serveur. Désormais réservées admin, comme la Base de données.
- Nettoyage : suppression d'un dictionnaire mort (`_TABLE_BY_NAME`) dans l'export/import, jamais référencé (puis réintroduit à bon escient pour alimenter le nouveau navigateur de tables ci-dessous).
- Amélioration : versions des dépendances figées dans `requirements.txt` (étaient jusque-là sans version, donc sujettes à changer silencieusement à chaque rebuild d'image).

### Nouveau : diagnostic « Base de données » et évolution du Mode débug

- Nouvel onglet en lecture seule pour parcourir le contenu brut des tables (bornes, sessions, MeterValues, tarifs, véhicules, conditions de charge, clés de configuration, statuts de connecteur), paginé, trié du plus récent au plus ancien. Ne couvre pas la table des utilisateurs.
- Le réglage « Mode débug » (Réglages → Avancé, réservé admin, persisté en base) contrôle maintenant à la fois l'onglet Base de données et l'onglet Logs (auparavant lié à une permission par utilisateur, retirée du formulaire de droits).
- Export CSV disponible sur Historique, Logs et Base de données (bouton « Exporter (CSV) » sur chaque vue, respecte les filtres actifs).
- Utilisateur connecté (rôle + nom) affiché dans Réglages → Mon compte.

### Nouveau : désactivation / suppression définitive des véhicules

- Un véhicule « supprimé » (ex bouton Supprimer) est en réalité désactivé depuis toujours (suppression logique, `deleted_at`), mais restait jusqu'ici totalement invisible dans l'UI classique, y compris quand il n'était lié à aucune transaction (aucun intérêt à le garder caché dans ce cas). Il apparaît maintenant grisé dans la liste des véhicules plutôt que d'être masqué, avec la mention « (désactivé) ». Son historique reste consultable, mais il ne peut plus recevoir de nouvelle charge (démarrage à distance ou charge externe) tant qu'il n'est pas réactivé.
- Nouveau bouton **Réactiver** sur un véhicule désactivé (annule la désactivation).
- Nouveau bouton **Supprimer définitivement**, réservé aux véhicules déjà désactivés : efface réellement le véhicule ET tout son historique de charge (sessions + MeterValues associées), avec double confirmation explicite avant exécution. Irréversible.
- Fix : deux véhicules pouvaient porter exactement le même nom (actif ou non), sans aucun avertissement, source de confusion pour associer une charge au bon véhicule. Le nom est maintenant vérifié (insensible à la casse, sur les véhicules actifs et désactivés) à la création et à la modification.

### Nouveau : désactivation des bornes, réactivation automatique

- Une borne « supprimée » (désactivation logique existante, `deleted_at`) était jusqu'ici totalement invisible dans l'UI. Elle apparaît maintenant grisée dans la liste des bornes, avec la mention « (désactivée) ». Contrairement aux véhicules, pas de suppression définitive pour les bornes : l'identifiant (chargePointId) est imposé par la borne elle-même, pas de risque de doublon de nom à gérer.
- **Réactivation automatique** : si une borne désactivée se reconnecte physiquement (BootNotification en mode local, premier signal reçu en mode relais), elle redevient active toute seule, avec le même id. Pas de bouton « Réactiver » manuel : la connexion physique fait foi. Corrige une incohérence de la version précédente, où la borne était bien retrouvée à la reconnexion (même ligne en base, pas de doublon) mais restait invisible malgré tout, contrairement à ce que documentait le code.
- Tant qu'elle est désactivée, seule la modification du nom d'affichage reste possible (nouvelle modale dédiée). Changer son mode, son authentification, son tarif, pousser une configuration OCPP, ou démarrer/arrêter une charge sont bloqués côté serveur.

## 0.19.9

- Fix : bouton Recalculer (showToast non défini).

## 0.19.8

- Fix : bouton Modifier dans l'historique (variable myRole non définie causait un crash silencieux de la modale).

## 0.19.7

- Fix : bouton Modifier dans l'historique (comparaison id en entier).
- Fix : UUID dans le filtre de bornes des logs remplacé par le nom d'affichage.

## 0.19.6

- Fix : bouton Modifier dans l'historique cassé quand la session n'était pas encore en cache (appel depuis l'Accueil).
- Fix : UUID des bornes remplacé par le nom d'affichage dans les logs OCPP et dans la gestion des utilisateurs (checkboxes d'association).

## 0.19.5

- Fix : MeterValues correctement associés à la session active (résolution par connector_id plutôt que transaction_id OCPP, qui diffère de notre id interne). Les données temps réel (puissance, énergie) s'affichent maintenant pendant la charge.
- Fix : bouton Arrêter masqué en statut Finishing (charge déjà terminée côté borne).
- Config OCPP : filtre texte, scroll interne, bouton OK compact toujours visible.

## 0.19.4

### Nouveau : onglet Configuration OCPP dans la modale de borne

- La modale de configuration de chaque borne (bouton engrenage) dispose désormais d'un onglet **Configuration OCPP** qui lit directement les clés de la borne via GetConfiguration.
- Toutes les clés sont listées, triées par pertinence. Les clés importantes pour le suivi temps réel (MeterValueSampleInterval, MeterValuesSampledData...) apparaissent en premier, mises en valeur.
- Les clés accessibles en écriture sont modifiables depuis l'UI ; les clés en lecture seule sont affichées mais grisées.
- Pour activer les données temps réel sur la Schneider : régler MeterValueSampleInterval=60 et MeterValuesSampledData=Energy.Active.Import.Register,Power.Active.Import.

## 0.19.3

### Correction : énergie et coût fantômes sur session active

- **Session active** : le calcul d'énergie ignore désormais meter_stop (qui peut être parasite après un redémarrage ou un reconcile) et ne se base que sur les MeterValues reçus pendant la session.
- Résultat : une session active sans MeterValues affiche correctement 0.00 kWh au lieu de recycler les données de la session précédente.
- **Note Schneider** : la borne Schneider EVH5A n'envoie pas de MeterValues par défaut. Configurer MeterValueSampleInterval=60 et MeterValuesSampledData=Energy.Active.Import.Register,Power.Active.Import via l'onglet Config de la borne pour avoir les données en temps réel.

## 0.19.2

### Correction : calcul d'énergie avec les bornes à index absolu élevé

- **Normalisation des unités MeterValues** : certaines bornes (dont Schneider) envoient l'énergie en kWh au lieu de Wh dans les SampledValues. La valeur est désormais convertie en Wh avant stockage et avant calcul, quelle que soit l'unité déclarée.
- **Calcul correct sur index absolu** : `meterStart` est l'index cumulé depuis la mise en service de la borne (ex. 96 543 Wh). L'énergie de session est bien calculée comme `index_fin - index_début`, pas comme l'index brut.
- **Occupation de l'alimentation** : la puissance affichée est désormais cohérente avec l'énergie délivrée réelle.

## 0.19.1

### Amélioration

- **Nom d'affichage des bornes** : champ optionnel dans la configuration de chaque borne. Si renseigné, il remplace l'UUID technique (ex. « 1a2b3c4d-5e6f-... ») dans toute l'interface (Accueil, Bornes, charge en cours, modales). L'UUID reste visible en dessous pour référence. Migration automatique en base au démarrage.

## 0.19.0

Gestion multi-utilisateurs, push temps-réel (SSE), et affichage des charges différées.

### Nouveau : Gestion des utilisateurs

- **Comptes utilisateurs** : l'admin peut créer des users avec login/mot de passe depuis Réglages → Utilisateurs.
- **Associations** : chaque user est lié à 0..N voitures et 0..N bornes ; une voiture ou une borne peut être associée à plusieurs users.
- **Droits granulaires** configurables par l'admin : réglages borne, abonnements électriques, gestion des voitures, consultation des logs, export/import.
- **Filtrage automatique** : un user ne voit que les voitures et bornes qui lui sont associées (Accueil, Bornes, Véhicules, Historique).
- **Démarrer/arrêter une charge** : autorisé à un user uniquement si la borne ET la voiture en cours sont toutes deux associées à son compte.
- **Créer une voiture** : la voiture est automatiquement associée au créateur.
- **Modifier l'historique** : un user peut modifier les sessions de ses voitures associées.
- **Changer son mot de passe** : accessible depuis Réglages → Mon compte, pour tout user.
- **Réinitialiser un mot de passe** : l'admin peut réinitialiser le mot de passe de n'importe quel user depuis sa fiche.
- **Suppression douce** : un user supprimé n'apparaît plus dans la liste ; ses données restent en base.

### Nouveau : Push temps-réel (SSE)

- **Server-Sent Events** : l'interface se met à jour automatiquement à chaque changement d'état OCPP (connexion/déconnexion borne, changement de statut connecteur, début/fin de transaction) sans attendre le prochain cycle de polling.
- **Aucun impact sur les formulaires** : le rafraîchissement est ignoré si un champ ou une modale est en cours d'édition (protection isFocusWithin déjà en place).
- **Reconnexion automatique** en cas d'erreur réseau (délai 10 s).
- Le polling de secours passe de 5 s à 8 s.

### Correction : Affichage des charges différées

- **Carte « En attente »** distincte dans « Charge en cours » quand une charge est intentionnellement suspendue par une programmation (départ différé, heures creuses) : pas de timer trompeur, message explicite (ex. « Démarrage après 19:00 · Câble verrouillé, charge non démarrée »), liseré orangé.
- **** exposé dans l'API REST et rempli au  quand une condition de programmation bloque la charge immédiate.

### Zone de danger (Réglages, admin uniquement)

- Nouveau bouton **Supprimer tout l'historique** : efface définitivement toutes les sessions (OCPP et externes). Double confirmation requise. Les bornes, véhicules et abonnements sont conservés.

### Autres

-  : retourne le profil complet du user connecté (rôle, permissions, associations).
-  : changement de mot de passe en self-service.
-  : suppression totale de l'historique (admin).
- Les onglets Logs et Abo. électrique sont masqués pour les users sans droit correspondant.
- Le formulaire d'ajout de voiture est masqué pour les users sans .
- Les boutons Configuration et Supprimer sur les cartes de borne sont masqués selon .

## 0.18.0

Raffinages de l'interface et regroupement des réglages dans le bandeau.

### Corrections

- **Accueil, « Bornes disponibles »** : le statut « Disponible » apparaissait en double sur un connecteur libre. Chaque connecteur tient désormais sur une seule ligne : identité et statut à gauche, action (bouton « Démarrer » ou puce « Démarrage auto ») à droite.
- **Historique** : le tableau, très large, écrasait ses dernières colonnes (dont « kWh/100 »). Il défile maintenant horizontalement en gardant chaque colonne lisible. (Rappel : « km parcourus » et « kWh/100km » ne se calculent qu'à partir de deux charges du même véhicule dont l'odomètre est renseigné.)

### Améliorations

- **Bornes** : chaque carte affiche désormais le statut de chacun de ses connecteurs, et un badge « Programmée » quand une ou plusieurs conditions de charge sont actives sur la borne.
- **Réglages** : nouveau bouton engrenage dans le bandeau du haut ouvrant une fenêtre « Réglages ». La sauvegarde/restauration des données (export/import JSON), auparavant en bas de l'Historique, y est déplacée. La fenêtre annonce la future gestion des profils utilisateurs (affectation de véhicules et permissions par action).
- **Bandeau** : le bouton « Déconnexion » est aligné tout à droite.

## 0.17.0

Respect effectif de la programmation de charge, édition des charges revue, et sauvegarde/restauration des données.

### Corrections

- **Départ différé désormais respecté** même quand la charge est lancée depuis la borne : dès le démarrage de la transaction (et dès le branchement), le serveur impose une limite 0 W (SuspendedEVSE) si une condition de programmation l'exige, sans attendre le prochain cycle du planificateur. Le câble reste branché et verrouillé ; la charge démarre à l'heure prévue.
- **Édition des anciennes charges** : la modification (affecter un véhicule, corriger le kilométrage, les niveaux de batterie) se fait maintenant dans une fenêtre dédiée, lisible et utilisable sur mobile, au lieu de l'édition en ligne d'un tableau à 17 colonnes.
- **« Dernière charge »** : le formulaire de modification s'affiche désormais immédiatement au clic (il fallait auparavant changer de focus pour le voir apparaître).
- **« km parcourus »** : le calcul de la distance depuis la charge précédente fonctionne même lorsque cette charge précédente est en dehors de la fenêtre d'historique affichée (recherche en base de l'odomètre antérieur).

### Améliorations

- **Détection du support SmartCharging** dès la connexion de la borne (lecture de `SupportedFeatureProfiles`). Si la borne ne le supporte pas, la programmation de charge est désactivée et clairement signalée (elle repose sur la limitation de puissance).
- **Configuration d'une borne** : un seul bouton « Enregistrer les modifications » applique désormais le mode, l'autorisation et le tarif en une fois.
- **Programmation** : le connecteur se choisit dans une liste déroulante (« Tous » ou un connecteur détecté) au lieu d'une saisie numérique.
- **Sauvegarde et restauration** : export de l'intégralité des données et de la configuration au format JSON, et réimportation au choix en mode « Fusionner » (complète sans supprimer) ou « Remplacer » (restauration fidèle). Le mot de passe administrateur n'est pas inclus dans l'export.
- **Vue « Logs »** : nouveau journal de diagnostic en direct des messages OCPP échangés avec les bornes, tous modes confondus (local et relais, les deux sens borne↔serveur). Filtrable par borne, type de message et sens ; chaque ligne dévoile la trame brute au clic. Les MeterValues, très fréquents, sont masqués par défaut et activables par un interrupteur. Journal en mémoire (non conservé au redémarrage), sans impact sur la base de données.
- **Mode relais** : propagation des en-têtes d'authentification du handshake (par ex. HTTP Basic / clé OCPP `AuthorizationKey`) vers le serveur officiel, nécessaire pour les CSMS qui l'exigent (dont EcoStruxure). Journalisation des `DataTransfer` et des mesurandes propriétaires observés, pour diagnostiquer ce que la borne expose réellement.
- **Identifiant de borne (chargePointId)** affiché explicitement sur les cartes de l'onglet Bornes et dans la fiche, avec en mode relais l'URL complète relayée vers le serveur officiel.

## 0.16.1

Affinages de l'interface d'administration (aucun changement backend, l'API REST est inchangée).

### Améliorations

- **Accueil** : un badge de programmation apparaît désormais sur chaque connecteur concerné (dans « Charge en cours » comme dans « Bornes disponibles ») quand une condition est active : « Heures creuses », « Départ différé après HH:MM » ou « Prête pour HH:MM ».
- **Charge en cours** : le sélecteur de véhicule est remonté dans l'en-tête de la carte et enregistre automatiquement au changement (plus de bouton « Assigner »).
- **Fiche borne** (icône « i ») repensée : identité, statut/mode/connexion, statistiques de la borne, liste des connecteurs avec accès au détail, puis un historique propre à la borne (sans les notions de véhicule que sont les km et les kWh/100 km). Un bouton « Configurer » y renvoie vers la configuration.
- **Configuration d'une borne** déplacée dans une modale dédiée (icône engrenage) : plus de déroulé sous la carte. Chaque borne expose trois actions : fiche/statistiques, configuration, suppression.
- **Charge externe** : le bouton d'ajout est aussi accessible depuis l'Accueil (en plus de l'Historique).

## 0.16.0

Grosse mise à jour fonctionnelle : programmation de la charge, suivi enrichi, fiches statistiques et correctif du mot de passe.

### Corrections

- **Fix : le changement de mot de passe depuis la configuration de l'add-on ne prenait pas effet.** Le hash de l'admin n'était écrit qu'à la toute première création du compte ; modifier `admin_password` dans les options HA ensuite n'avait aucun effet. Désormais, à chaque démarrage, le mot de passe de l'admin est resynchronisé avec la valeur des options (sentinelle `__keep__` pour ne pas toucher un mot de passe déjà changé en base si on laisse le champ à sa valeur par défaut).

### Programmation de la charge (nouveau)

- **Conditions de charge par borne** : heures creuses uniquement, départ différé après une heure, ou charge terminée pour une heure. Plusieurs conditions se cumulent (ET logique) et ne s'appliquent qu'à un connecteur branché. Un planificateur tourne en tâche de fond (tick 60 s).
- **Pilotage « les deux »** : le serveur utilise **SmartCharging** (`SetChargingProfile` / `ClearChargingProfile`) quand la borne le supporte, et bascule automatiquement sur démarrage/arrêt (`RemoteStart`/`RemoteStop`) sinon. Le support SmartCharging est détecté et mémorisé par borne.
- Nouveaux endpoints : `GET/POST /api/chargers/{id}/conditions`, `PUT/DELETE /api/chargers/{id}/conditions/{cid}`.
- À propos du délestage OCPP 1.6 côté CSMS : une borne délestée passe le connecteur en `SuspendedEVSE` (ou `SuspendedEV` si c'est le véhicule qui limite) **sans clore la transaction**. L'appli reconnaît ces états et les affiche comme « suspendu / délestage » (puce orangée) plutôt que comme une fin de charge ; la logique de clôture auto (qui ne se déclenche que sur `Available`) n'est donc pas triggerée à tort.

### Suivi et historique enrichis

- **Nouvelles colonnes dans l'historique** : puissance max de la charge, km parcourus depuis la charge précédente du même véhicule, et kWh/100km.
- **Taux de recharge de la batterie** : calculé à partir de la capacité du véhicule et de l'énergie délivrée, avec une **estimation du % final** à partir du « % init. ». Affiché dans l'historique et dans « Charge en cours ».
- **Renommage** : « % min » / « % max » deviennent « % init. » / « % fin » (plus clair : état au branchement / à la fin).
- **Charges externes** : possibilité d'enregistrer une charge faite sur une borne tierce (énergie, coût, lieu, date, km, %), pour garder une continuité de suivi par véhicule. Éditable et supprimable dans l'historique. Nouvel endpoint `POST /api/external-charges` ; `DELETE /api/sessions/{id}`.

### Fiches et indicateurs

- **Fiche statistiques par véhicule** : nombre de charges (dont externes), kWh et coût cumulés, distance, kWh/100km moyen, odomètre, et historique détaillé des charges.
- **Fiche statistiques par borne** : nombre de charges, kWh et coût cumulés, puissance max, et historique.
- **Occupation de l'alimentation** (Accueil) : par abonnement électrique, jauge de la puissance délivrée à l'instant T rapportée à la puissance souscrite (kVA), avec code couleur (orange ≥ 70 %, rouge ≥ 90 %). Nouvel endpoint `GET /api/occupancy`.

### Gestion et suppressions

- **Suppression d'une borne du CSMS** (suppression douce) : la borne disparaît de la liste mais **son historique de charges est conservé** ; si elle se reconnecte, elle réapparaît automatiquement.
- **Suppression d'un véhicule** (suppression douce) : ses charges passées restent dans l'historique, et son idTag est libéré.
- **Renommage de la page « Abonnements » en « Abo. électrique »** (« Abo. » sur mobile), et le champ « Batterie » du véhicule devient « Capacité de la batterie ».

### Interface

- **Bornes disponibles (Accueil)** : le bouton « Démarrer » n'apparaît que lorsqu'un véhicule est effectivement branché (état *Preparing*) ; un connecteur *Available* n'affiche plus qu'une puce de statut.
- **Détail d'un connecteur (onglet Bornes)** : la section démarrer/arrêter a été retirée (le détail devient lecture seule et renvoie vers l'Accueil pour agir), avec ajout d'une colonne « P. max » sur les sessions.
- Éléments regroupés sur une même ligne et boutons d'action (fiche / suppression) placés directement sur chaque carte de borne.

## 0.15.1

- **Démarrage automatique effectif au branchement (mode « sans autorisation »)** : en 0.15.0, une borne en mode `free` passait bien en *Preparing* quand on branchait un véhicule, mais rien ne lançait la charge (le simulateur — comme une borne sans free-vend configuré — n'émet pas de `StartTransaction` de lui-même). Le serveur envoie désormais un `RemoteStartTransaction` dès qu'un connecteur passe en *Preparing* en mode `free`, une seule fois par branchement (nouveau garde-fou `AUTO_START_ATTEMPTED`, réarmé au débranchement). Un arrêt manuel « véhicule encore branché » ne relance donc pas la charge.
- **Interface plus dense et plus lisible** : cartes, marges de sections et interlignes resserrés ; champs de saisie plus contrastés (nouveau token `--field-border` + légère ombre) ; les formulaires d'ajout (Véhicules, Abonnements) apparaissent comme une zone de saisie distincte (fond teinté + liseré). Sur mobile, séparateurs entre champs dans les cartes issues des tableaux.
- **Version + lien GitHub visibles** : ajout d'un pied de page (`v… · GitHub`) affiché sur toutes les tailles d'écran — le numéro de version n'apparaissait auparavant qu'en barre latérale, masquée sur mobile.

## 0.15.0

- **Refonte complète de l'interface** : nouvelle charte graphique (palette énergie/verte, typographie, cartes, puces de statut cohérentes), navigation latérale sur ordinateur et barre inférieure sur mobile, tableaux qui se replient en cartes sur petit écran. Fini l'aspect « maquette » : l'appli se veut réellement responsive et utilisable au quotidien depuis le téléphone. Les `alert()` sont remplacés par des notifications discrètes (toasts).
- **Application installable (PWA)** : manifeste web, icône vectorielle, et service worker (coquille hors-ligne). L'appli peut être « ajoutée à l'écran d'accueil » et lancée en plein écran. Le mode installable/hors-ligne complet fonctionne surtout via un accès HTTPS (Nabu Casa, reverse-proxy) ou en localhost ; sous l'ingress HA il s'enregistre dans le sous-chemin de l'ingress, et une éventuelle indisponibilité est sans effet sur le fonctionnement.
- **Mode d'autorisation par borne** (nouveau champ `auth_mode`, mode local) :
  - **Sans autorisation** (`free`, comportement historique) : tout idTag est accepté, la charge peut démarrer automatiquement au branchement, sans badge ni bouton.
  - **Avec autorisation** (`authorized`) : seuls un idTag associé à un véhicule connu, ou un démarrage explicite depuis l'appli / MQTT, sont acceptés ; un badge inconnu est refusé (`Authorize`/`StartTransaction` renvoient `Blocked`). Réglable dans le détail de chaque borne. Nouvel endpoint `PUT /api/chargers/{id}/auth-mode`.
  - Note : pour un vrai démarrage automatique au branchement, la borne elle-même doit être configurée en « charge libre » ; ce réglage pilote la décision d'autorisation côté serveur, indépendante du fabricant.
- **Démarrage par véhicule (et non plus par idTag)** : partout où l'on lance une charge, on choisit désormais un **véhicule** plutôt qu'un idTag brut. `POST /connectors/{id}/start` accepte `vehicle_id`. Une charge lancée pour un véhicule **sans** idTag est tout de même rattachée au bon véhicule (mémorisation du démarrage distant en attente). Un champ « avancé » permet encore de forcer un idTag précis dans la fenêtre d'un connecteur.
- **Accueil** : les bornes en état *Preparing* (véhicule branché, en attente) sont mises en avant ; en mode sans autorisation, une puce « Démarrage auto » remplace le bouton.
- **Dernière charge** : passe en lecture seule avec un bouton **Modifier** (au lieu de champs éditables en permanence), pour un comportement cohérent avec les autres vues.
- Icônes optionnelles haute résolution : si tu déposes `icon-192.png`, `icon-512.png`, `icon-512-maskable.png` dans `app/static/`, elles seront servies automatiquement (sinon l'icône SVG et `icon.png` suffisent).

## 0.14.0

- **Fix : des sessions restaient "actives" indéfiniment même après le correctif de la 0.13.0.** Ce correctif ne se déclenchait que sur un *nouveau* `StatusNotification` ; les sessions déjà figées en base (d'avant le correctif, ou après une coupure survenue pendant que le serveur était à l'arrêt) n'étaient jamais rattrapées puisqu'aucune notification ne les déclenchait plus. Deux ajouts :
  - **Rattrapage au démarrage du serveur** : toute transaction "active" dont le connecteur est déjà "Available" en base est clôturée immédiatement.
  - **Redemande explicite du statut à chaque (re)connexion d'une borne** : plutôt que d'attendre qu'elle daigne renvoyer spontanément son statut, le serveur lui envoie un `TriggerMessage(StatusNotification)` pour chaque connecteur connu dès la reconnexion. C'est le seul moyen fiable, au sens du protocole OCPP, de connaître l'état réel après une coupure (la perte de connexion à elle seule ne signifie pas qu'une charge est terminée : la borne peut se reconnecter alors que la voiture charge toujours). Si la borne ne supporte pas `TriggerMessage`, ignoré silencieusement.
  - Reproduit de bout en bout : charge démarrée, coupure brutale sans `StopTransaction`, connecteur figé sur "Charging" avant reconnexion, puis correctement clôturée dès la reconnexion suivante.

## 0.13.0

- **Fix majeur : une session pouvait rester "active" indéfiniment** si la borne redevenait "Available" sans jamais envoyer de `StopTransaction` (coupure réseau, redémarrage du simulateur, etc.). Désormais, quand une borne annonce elle-même qu'un connecteur est "Available" alors qu'une transaction y était encore active, le serveur la clôture lui-même (avec calcul de coût) plutôt que de la laisser trainer pour toujours dans "Charge en cours". Reproduit et vérifié (mode local et relais).
- **Fix majeur : le rafraîchissement automatique effaçait les saisies en cours** (le champ "Mode de la borne" ou le formulaire de la dernière charge disparaissaient avant d'avoir pu être validés). Le rafraîchissement périodique (Accueil, détail d'une borne, fenêtre d'un connecteur) ignore maintenant les zones où le focus est actuellement dans un champ.
- **Fix : assigner un véhicule pendant une charge en cours pouvait silencieusement effacer un km/% déjà renseigné** sur cette même session par ailleurs. `PUT /api/sessions/{id}` ne modifie plus que les champs effectivement envoyés.
- **Accueil** : "Charge en cours" affiche maintenant le coût en direct et permet d'assigner un véhicule sans attendre la fin de la charge.
- **Bornes** : dans la fenêtre d'un connecteur, le champ "ID transaction" est devenu une liste déroulante des sessions réellement actives sur ce connecteur, plutôt qu'une saisie libre.

## 0.12.0

- **Nouvel onglet Accueil**, placé en premier : vue synthétique avec la ou les charges en cours (avec animation), les bornes disponibles avec démarrage rapide (sélection d'un véhicule ou idTag manuel), et la dernière charge terminée avec ses champs éditables directement sur place. Les graphiques (nombre de charges / km / coût par période, par véhicule) ne sont volontairement pas encore inclus, ce sera un prochain chantier.
- **Historique enrichi** : nouvelles colonnes Durée (calculée), km (kilométrage renseignable), % min et % max (niveaux de batterie renseignables, "% max" pré-rempli à 100 par défaut dans le formulaire). Toutes ces colonnes, ainsi que le véhicule associé, sont modifiables directement dans le tableau, y compris a posteriori.
- **Réattribution rétroactive d'un véhicule à une charge** : nouvel endpoint `PUT /api/sessions/{id}`, utilisable même longtemps après la fin de la charge (utile si le badge n'a pas été présenté, ou pour une charge démarrée depuis Home Assistant).
- **Dates reformatées** en `JJ/MM/AAAA HH:MM` partout dans la page admin (au lieu du format ISO brut).
- **Fix : la fenêtre modale d'un connecteur ne se rafraîchissait jamais automatiquement** une fois ouverte (contrairement au reste de la page). Corrigé par sécurité, en plus de l'investigation sur un signalement de statut "Charging" figé (pipeline de statut vérifié sain de bout en bout de notre côté : le souci vient soit de MicroOcppSimulator qui n'envoie pas toujours un nouveau `StatusNotification`, soit de cette fenêtre modale restée ouverte).

## 0.11.0

- **Fix majeur : bornes et historique disparaissaient (et suppression d'un véhicule/tarif échouait) après la mise à jour 0.10.0.** `Base.metadata.create_all()` de SQLAlchemy ne modifie jamais les tables déjà existantes : les colonnes ajoutées en 0.10.0 (`tariff_plan_id`, `vehicle_id`, ...) n'étaient donc jamais créées sur une base existante, provoquant des erreurs "no such column" sur toute requête touchant ces tables (y compris les suppressions, qui doivent d'abord détacher les références). Une migration légère ajoute maintenant automatiquement les colonnes manquantes au démarrage. Reproduit sur une base à l'ancien schéma et vérifié : les données existantes sont conservées, plus aucune erreur.
- **Coût figé à la clôture d'une charge.** Le coût n'est plus recalculé à chaque consultation à partir des tarifs actuels : il est calculé une fois à la fin de la charge (montant, kWh, nom de l'abonnement utilisé) et stocké définitivement. Modifier ou supprimer un abonnement/une période plus tard n'affecte donc plus jamais le coût d'une charge déjà terminée.
- **Abonnements (anciennement "Tarifs")** : refonte de l'onglet.
  - Renommage "plan" → "abonnement", plus cohérent avec un contrat électrique.
  - Le prix par défaut apparaît comme une ligne du tableau des périodes ("7j/7, 24h/24"), plus seulement une mention à part.
  - Modification possible du nom, du prix par défaut et de la puissance souscrite d'un abonnement, et de chaque période (nom, prix, jours, horaires), sans avoir à les supprimer/recréer.
  - Nouveau bouton "définir comme actif" dédié, distinct de la création.
  - Nouveau champ puissance souscrite (kVA), informatif.
  - Histogramme hebdomadaire (SVG) par abonnement, montrant les plages colorées sur 7 jours.
- **Véhicules** : modification possible après création (nom, idTag, capacité batterie). Colonne "Batterie (kWh)".
- **Démarrage d'une charge depuis la page admin** : sélection d'un véhicule (plutôt que de taper un idTag à la main) quand plusieurs véhicules sont enregistrés.
- Nouveau logo, plus visible que la version précédente (probablement trop petit/transparent).

## 0.10.0

- **Véhicules** : nouvel onglet, association d'un idTag (badge) à un véhicule. Les sessions démarrées avec ce badge lui sont automatiquement rattachées (mode local et relais), pour le suivi des coûts et l'historique.
- **Tarifs** : nouvel onglet, plans tarifaires avec prix fixe de secours et plages horaires nommées (heures pleines/creuses, week-end, ou tout autre découpage). Assignables par borne. Le coût d'une session est calculé en découpant son énergie par tranche de temps entre relevés successifs et en appliquant le tarif actif à chaque tranche.
- **Historique** : nouvel onglet listant toutes les sessions, tous chargeurs confondus, avec véhicule, coût et tarif appliqué, filtrable par véhicule.
- Nouveau module `pricing.py` (calcul de coût).
- Nouveaux endpoints : `GET/POST/PUT/DELETE /api/vehicles`, `GET/POST/PUT/DELETE /api/tariffs`, `POST/DELETE /api/tariffs/{id}/periods/...`, `PUT /api/chargers/{id}/tariff`, `GET /api/history`.
- Page admin réorganisée en onglets (Bornes, Véhicules, Tarifs, Historique).

## 0.9.0

- **Fix : l'ingress affichait "404: Not Found".** La racine `/` faisait une redirection HTTP vers le chemin absolu `/admin`. Servie directement maintenant, sans redirection.
- **Fix : tous les appels de l'API depuis la page admin utilisaient des chemins absolus (`/api/...`)**. Passés en chemins relatifs (`api/...`).
- **Fix : entité fantôme "Autoriser la charge" au niveau de la borne**, supprimée automatiquement à la prochaine (re)connexion.
- **Fix : le panneau d'un connecteur ouvert dans la page admin ne se rafraîchissait pas automatiquement.**

## 0.8.0

- **Fix majeur : statut et pilotage étaient au niveau de la borne, pas du connecteur.** Chaque connecteur a maintenant ses propres entités MQTT (statut, puissance, énergie, durée, switch).
- Page admin réécrite : "détails" s'ouvre sur chaque connecteur individuellement (fenêtre modale dédiée).
- Nouveaux filtres `connector_id` sur `GET /chargers/{id}/sessions` et `GET /chargers/{id}/metervalues`.

## 0.7.0

- **Fix : aucune entité n'apparaissait côté Home Assistant malgré une connexion MQTT réussie.** Republiée désormais à chaque (re)connexion au broker.

## 0.6.0

- **Fix (auth MQTT) : "Not authorised" à la connexion.** Utilisation du mécanisme officiel de service Supervisor (`services: ["mqtt:want"]`).
- Nouveau fichier `resolve_config.py`.

## 0.5.0

- `mqtt_base_topic` configurable.
- Page `/admin` : bandeau titre, bascule thème clair/sombre, pied de page.
- Nouvel endpoint `GET /api/version`.

## 0.4.0

- **Pont MQTT vers Home Assistant** : capteurs et switch "Autoriser la charge", pilotage réel de la borne, reconnexion automatique.

## 0.3.0

- Fix (conformité OCPP) : timestamps sans indicateur de fuseau UTC (`Z`). Corrigé.
- Fix (conformité OCPP) : statut par connecteur stocké séparément.
- Nouvel endpoint `GET /api/chargers/{id}/connectors`.
- Fix : `run.sh` en `#!/bin/sh`.

## 0.2.0

- Ajout d'une page d'administration basique (`/admin`).

## 0.1.0

- Première version : cœur CSMS OCPP 1.6, pilotage à distance, lecture/écriture de configuration.
- Mode relais par borne : proxy transparent vers un serveur OCPP officiel, avec capture passive des métriques.
- API REST authentifiée (JWT), un compte admin créé au premier démarrage.
- Stockage SQLite dans `/data` (persistant).
- Support de 5 architectures (aarch64, amd64, armhf, armv7, i386).

### Limitations connues
- OCPP 2.0.1 non implémenté.
- Un seul compte administrateur, pas de gestion multi-utilisateurs.
- Pas encore de graphes (nombre de charges / km / coût par période et par véhicule).
- Rattachement de transaction incomplet sur StopTransaction en mode relais.
- Une session sans véhicule ni tarif assigné à sa borne utilise l'abonnement marqué "actif" s'il existe, sinon aucun coût n'est calculé.
