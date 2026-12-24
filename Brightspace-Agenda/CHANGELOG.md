# Changelog - addon Brightspace Agenda

## 1.3.0 - 2026-12-24

Mise à jour de l'application embarquée vers la **v46**. Aucun changement dans
l'addon lui-même : la version est incrémentée pour que Home Assistant propose
la mise à jour et récupère le code de l'app.

Nouveautés utiles dans l'addon :

- Un lien de partage complet (`https://…/index.html?share=TOKEN`) est reconnu
  quel que soit le champ où il est collé, avec ou sans `https://`.
- Connexion par mot de passe à un autre serveur : une adresse terminée par
  `/index.html` est acceptée.
- Correction du mode lecture seule, qui affichait « Invité » après un
  rechargement sans `?share=` dans l'adresse.

Les v44 et v45 ne concernent que la version en ligne. Aucune migration.

## 1.2.1 - 2026-11-11

Reconstruction pour embarquer l'`api.php` corrigé le même jour (après la
1.2.0) : `days_until` en jours calendaires, nouvelle statistique `devoirs`,
`urgents` hors devoirs rendus. Utilisé par l'intégration HACS 1.3.0.

## 1.2.0 - 2026-11-11

Mise à jour de l'application embarquée vers la **v43** (branche `main` du
dépôt app au 11/11/2026). Aucun changement dans l'addon lui-même : la version
est incrémentée pour que Home Assistant propose la mise à jour et que le
`git clone` du build soit rejoué (le code de l'app est récupéré au build, un
nouveau commit sur `main` seul ne déclenche donc aucune mise à jour).

Nouveautés de l'app depuis la 1.1.0 :

- v42 : proxy CORS perso et diagnostic des proxys (mode Local).
- v43 : type de devoir (individuel / collectif) modifiable d'un clic sur la
  pastille ; listes Devoirs, Live Sessions et Ateliers centrées sur
  aujourd'hui, avec bouton « Afficher 5 précédents ».
- API `upcoming` (intégration HACS) : `individuels` et `collectifs` comptent
  les devoirs restants de chaque type, types forcés inclus ; nouveau champ
  `devoir_type`.

Données : `state.json` gagne une map `devoir_types`, sans migration.

## 1.1.0 - 2026-07-25

Auto-connexion en mode connecté sous le panneau Ingress : les requêtes
venant de l'IP fixe du proxy Supervisor (172.30.32.2, non falsifiable
depuis le port direct) authentifient automatiquement la session, sans
saisie manuelle du mot de passe. L'accès direct (8099, APK, HACS) continue
d'exiger le mot de passe normalement. `rootfs-build/patch-ingress-autologin.sh`.

## 1.0.4 - 2026-07-25

`config.json` cree par le bootstrap (root, chmod 0640) etait illisible par
`www-data` sur un `/data` vierge, d'ou `configured:false` malgre un compte
correctement cree. Re-chown apres le bootstrap dans `run.sh`.

## 1.0.3 - 2026-07-25

### Hypothèse : déconnexions inattendues en mode connecté
Observé (capture HAR) : `fetch_ics` passe de 404 (connecté, ICS non
configurée) à 401 (non authentifié) en ~3m30, sans action explicite de
l'utilisateur. `$sessionLifetime` est à 30 jours dans le code, donc pas une
expiration naturelle. Hypothèse retenue (non confirmée à 100%, mais
corrigée indépendamment de sa validité ici) : PHP stocke ses sessions dans
`/tmp` par défaut, qui fait partie de la couche écriture du conteneur et ne
survit pas aux redémarrages. Sur un addon, redémarré bien plus souvent
qu'un service NAS classique (mises à jour, reboot de l'hôte HA), ceci
déconnecterait silencieusement tout le monde à chaque redémarrage.

**Correctif** : `session.save_path` pointe désormais sur `/data/sessions`
(le volume persistant), via un fichier ini dédié dans le `Dockerfile`. Le
dossier est créé/permissionné par `run.sh` au démarrage. Aucune modification
d'`api.php`/`setup.php` nécessaire, uniquement de la configuration PHP.

## 1.0.2 - 2026-07-25

### Correctif `BSA_DATA_DIR` confirmé fonctionnel
Log de production : `api.php?action=ping` répond 200 de façon fiable sous
Ingress, login en mode connecté, `get_config`, `get_state` et `fetch_ics`
fonctionnent tous. Diagnostic v4 confirmé avant retrait : `getenv('BSA_DATA_DIR')`
visible côté shell, PHP CLI root et PHP CLI `www-data` (`/data` dans les
trois cas), `is_dir`/`is_writable` = `true` en `www-data` sur ce chemin.
Bloc `DIAGNOSTIC TEMPORAIRE` retiré de `run.sh`.

### Connu, pas encore corrigé
- Publication Discovery toujours en échec (`AVERTISSEMENT : publication
  Discovery échouée (curl)`) malgré l'ajout du paquet `curl` en 1.0.1 : a
  investiguer séparément.

## 1.0.1 - 2026-07-19

### Cause racine du 503 systématique sur `api.php` sous Ingress
`api.php` renvoyait 503 (`code: NO_WRITE`) sur tout appel. `DATA_DIR` pointait
sur `/var/www/html/data`, un lien symbolique vers `/data` créé par `run.sh`.
Diagnostic : `/data` directement est accessible en écriture pour `www-data`
(confirmé), mais le même test via le lien symbolique échoue systématiquement,
alors que les permissions Unix sont correctes à chaque niveau du chemin.
Signature typique du confinement AppArmor des addons, qui bloque la
traversée d'un lien symbolique entre la couche d'image du conteneur et un
volume monté séparément, indépendamment des permissions Unix classiques.

**Correctif** : le lien symbolique est entièrement retiré. `api.php` et
`setup.php` lisent désormais `DATA_DIR` depuis la variable d'environnement
`BSA_DATA_DIR` (définie sur `/data` via `ENV` dans le `Dockerfile`),
troisième correctif appliqué au build (`rootfs-build/patch-data-dir-env.sh`).
Comportement inchangé pour tout hébergement hors addon (fallback sur
`__DIR__.'/data'` si la variable est absente). Bénéfice supplémentaire :
`/data` n'est plus jamais exposé sous le docroot web, donc
`bsa-allowoverride.conf` (protection par `.htaccess`) n'a plus lieu d'être
et a été retiré du `Dockerfile` (fichier à supprimer du dépôt). `run.sh`
simplifié en conséquence : ne garde que le `chown -R www-data:www-data /data`.

### Corrections sur la publication Discovery
- **`curl` (binaire CLI) installé**, absent de l'image jusqu'ici : seuls
  `libcurl4-openssl-dev` (en-têtes de dev) et l'extension PHP curl étaient
  installés, aucun des deux ne fournit `/usr/bin/curl`.
  `bsa-publish-discovery.sh` échouait donc silencieusement à chaque
  démarrage (erreur "command not found" avalée par son propre
  `|| echo "{}"`).
- **`hassio_role` remonté à `manager`** (était `default`) : role requis par
  l'API Supervisor pour publier un service Discovery (`POST /discovery`),
  sous peine de 403.
- **Interpolation JSON→PHP fragile corrigée** dans
  `bsa-publish-discovery.sh` : les réponses de l'API Supervisor étaient
  collées directement dans une chaîne PHP via le shell (escaping incomplet,
  incohérent entre les deux usages). Remplacé par des fichiers temporaires
  lus via `file_get_contents()`.

### Historique de résolution
- Épingler `BSA_REF` sur un tag/commit précis plutôt que `main`.
- Supprimer `rootfs-build/bsa-allowoverride.conf` du dépôt (plus référencé).

## 1.0.0 - 2026-07-18

Première version de l'addon, avec correctifs suite au premier essai
d'installation.

### Corrections
- **Bug Ingress critique : import ICS et appels API cassés sous le panneau
  latéral.** `index.html` calcule `API_ORIGIN` comme une chaîne vide, ce qui
  produit des chemins absolus (`/api.php`, `/proxy.php`) au lieu de chemins
  relatifs à la page. Fonctionnait en accès direct, cassait tout appel
  réseau sous Ingress (préfixe de session ignoré). Corrigé au build via
  `rootfs-build/patch-ingress-baseurl.sh` : la base est calculée
  dynamiquement depuis `location.pathname`.
- **Cookie de session Ingress-aware** : le flag `Secure` suit désormais
  l'en-tête `X-Forwarded-Proto` au lieu d'être toujours `true`
  (`rootfs-build/patch-ingress-cookie.sh`).
- **Mot de passe rendu obligatoire** : `dashboard_password` n'a plus de
  valeur par défaut dans `config.yaml`, le Supervisor bloque le démarrage
  tant qu'il n'est pas renseigné.
- **Icône et logo** remplacés par des dérivés de la vraie icône de l'app.
- **Badges d'architecture** ajoutés dans `README.md` (style shields.io).
- **Branche source corrigée : `main` au lieu de `dev`** (branche de travail
  active, potentiellement instable). Vérifié via `origin/HEAD` du dépôt app.
- **Build Docker corrigé** : `docker-php-ext-install curl` échouait
  (en-têtes de dev `libcurl4-openssl-dev` manquantes dans l'image de base).
- **`arch: armv7` retiré** de `config.yaml` (deprecated côté Supervisor).
- **Accents français corrigés** dans tous les fichiers du dépôt.

### Ajouts
- Conteneur Docker `php:8.2-apache` construit directement depuis le dépôt
  public [MrTh0m/Brightspace_agenda](https://github.com/MrTh0m/Brightspace_agenda),
  sans copie locale à synchroniser dans ce dépôt d'addon.
- Panneau latéral Home Assistant via Ingress (port interne 8099) + accès
  direct conservé sur le même port pour PWA, liens de partage, export ICS
  et polling HACS.
- Persistance de `data/config.json` et `data/state.json` sur `/data`.
- Option `dashboard_password` (obligatoire) : provisionnement automatique
  du compte "mode connecté" au premier démarrage.
- Option `timezone` (défaut `Europe/Paris`).

### Notes techniques
- `config.yaml` suit la convention 2026 post-migration BuildKit (pas de
  `build.yaml`, base image et labels directement dans le `Dockerfile`).
