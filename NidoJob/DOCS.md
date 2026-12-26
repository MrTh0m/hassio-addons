# NidoJob

## Démarrer

1. Ouvrez **NidoJob** dans le panneau latéral.
2. **Filtres > Nouveau filtre** : donnez au moins un titre de poste, puis
   un lieu et un contrat si vous le souhaitez.
3. **Entreprises > Ajouter une entreprise** : collez l'adresse d'une page emploi,
   vérifiez l'aperçu, ajoutez. Ou activez un site dans **Connecteurs**.

4. Cliquez sur **Collecter les annonces** et choisissez les sources.

## Collecte et base locale

Rien n'est lu sur les sites sans votre accord : une collecte copie les annonces sur
votre installation, puis les filtres travaillent sur cette copie. Vous pouvez créer ou
modifier des filtres autant que vous voulez sans retourner sur les sites.

Au moment de collecter, vous choisissez les sources et les filtres qui ciblent la collecte :

- **connecteurs** : toujours ciblés par les filtres ;
- **entreprises** : toutes les offres, ou seulement selon les filtres quand la liste dépasse
  20 pages et que le site a une recherche utilisable.

- Une liste longue prend du temps : environ une seconde et demie par page. Le bouton
  **Arrêter** interrompt la collecte.
- La collecte ne lit que les listes d'offres, jamais les annonces une par une. La
  description est lue quand vous ouvrez une annonce, puis gardée dans la base locale.
  Un critère qui dépend de la description (mots-clés, parfois la ville) reste donc
  signalé comme inconnu jusque-là (voir [Filtres](#filtres)).
- Une collecte ciblée ne rapporte que ce que demandent les filtres choisis. Si vous changez
  ensuite un titre, une entreprise, un mot-clé ou un lieu, le filtre est signalé
  **À collecter** : rien ne se relance tout seul.
- Une collecte automatique (jour, 3 jours, semaine) peut être activée dans les réglages.

## Où une annonce est publiée

Une même annonce vue sur plusieurs sites n'apparaît qu'une fois, avec la liste des sites,
un lien et une date pour chacun. Le rapprochement se fait par le lien d'origine quand le
site d'emploi le donne, sinon par le titre, l'entreprise, le lieu et le contrat. Seuls les
sites collectés sont connus.

## Filtres

| Critère | Effet |
|---|---|
| Titre du poste | Un des titres doit être présent. `chef projet` trouve « Chef de projet ». `"chef de projet"` entre guillemets : expression exacte. `dévelop*` : début de mot. Accents, majuscules et pluriels sont ignorés. |
| Entreprise | Le nom de l'entreprise doit contenir un de ces noms. Suffit, seul, pour interroger les connecteurs. |
| Mots-clés | L'annonce doit en citer au moins un, dans le titre, l'extrait ou le texte. |
| Exclure | Écarte l'offre si le titre ou le nom de l'entreprise contient le mot. |
| Lieu | Commune avec rayon, département, région ou France entière. Plusieurs lieux possibles. |
| Contrat | CDI, CDD, intérim, alternance, stage, freelance. |

Quand il manque une information pour juger un critère (« Normandie » pour une
recherche autour de Caen, contrat absent), l'offre est gardée plutôt que perdue, avec une
étiquette : **Lieu imprécis**, **Contrat non indiqué** ou **Entreprise non indiquée**. La case
**Infos manquantes** permet de ne pas les afficher.

Les **mots-clés** sont plus stricts : si aucun n'apparaît dans le titre ou l'extrait et que le
texte de l'annonce n'est pas encore lu, l'offre est mise de côté. La liste indique combien le
sont, avec un bouton pour les afficher (case **Texte non lu**). Ouvrir une annonce lit son texte
et tranche.

Une offre pas encore ouverte a un point vert et un titre en gras. Une fois ouverte, elle est
grisée et marquée **Déjà vue**.

**Masquer** retire de la liste une offre qui ne vous intéresse pas, même si elle correspond à
un filtre. Elle reste masquée aux collectes suivantes, y compris si elle paraît sur un autre
site. Le bouton **Réafficher** la remet dans la liste.

Le champ **Mots-clés**, au-dessus de la liste, suit les mêmes règles que les mots-clés d'un
filtre : un seul suffit, `"expression exacte"`, `début*`. Il cherche aussi dans l'entreprise et
le lieu, sans rien demander aux sites.

La liste ne montre que les offres retenues par vos filtres. Pour voir toute la base locale,
choisissez **Toutes les annonces, même hors filtres** dans la liste des filtres.

Les cases au-dessus de la liste choisissent ce qui est affiché : nouvelles, déjà vues, suivies,
masquées, retirées du site. Ce choix est retenu par le navigateur.

## Suivi

**Suivre** range une offre dans l'onglet **Suivi**. Elle y reste même si vous changez vos
filtres ou si elle est retirée du site. Pour chaque offre :

- une **étape** : suivie, candidature envoyée, entretien, proposition reçue, refus, sans suite ;
- un **journal** daté : les changements d'étape s'y inscrivent, vous y ajoutez vos notes ;
- une **prochaine échéance** : l'onglet affiche le nombre d'échéances atteintes.

Supprimer une entreprise supprime aussi ses offres suivies et leur journal.

## Entreprises

L'adresse est essayée dans cet ordre :

1. **Outil de recrutement connu**, par son flux public : Greenhouse, Lever, Ashby,
   Workable, Recruitee, Personio, Teamtailor, Workday.
2. **Lecture de la page** : les liens d'offres sont reconnus à leur ressemblance, sans
   règle propre au site. Les données structurées (JSON-LD, Next.js) sont aussi lues.
3. **Liens vers la liste d'offres**, si l'adresse est une page d'accueil.
4. **Plan du site** (sitemap).

Vous pouvez aussi donner l'adresse d'un **flux RSS** ou Atom d'offres, ou celle d'une page qui
énumère des flux (par métier, par département). NidoJob propose les flux qu'il trouve sur un
site. Un flux se lit en une seule requête, mais ne contient souvent que les offres récentes :
une offre qui en sort reste dans votre base et n'est pas marquée « Retirée du site ». Quand le
flux ne donne qu'un extrait, l'annonce est lue à l'ouverture.

Une liste de plus de 200 pages n'est pas lue en entier : les titres de vos filtres
sont envoyés à la recherche du site, si elle fonctionne.

Si une page qui donnait des offres n'en donne plus aucune, elle passe **en erreur** et les
offres connues sont conservées. Une offre est marquée « Retirée du site » après deux
collectes complètes où elle est absente.

Limites :

- une page construite uniquement en JavaScript, sans données lisibles, est refusée avec
  un message. Il n'y a pas de navigateur intégré ;
- les pages interdites par le `robots.txt` du site ne sont pas lues, ce qui exclut
  SmartRecruiters ;
- un site protégé contre les robots (page de contrôle à la place du contenu) n'est pas lu :
  collez la page depuis votre navigateur (bouton proposé après l'analyse), ou suivez
  l'entreprise avec le critère « Entreprise » et un connecteur ;
- les adresses du réseau local sont refusées.

## Connecteurs

Tous sont désactivés au départ. Chaque collecte envoie au plus 4 titres et 3 lieux par
filtre. Un filtre sans titre, mot-clé ni entreprise n'est pas envoyé.

| Connecteur | Accès |
|---|---|
| Indeed, HelloWork | Lecture non officielle par [JobSpy](https://github.com/speedyapply/JobSpy). Peut s'interrompre si le site change. |
| LinkedIn | Comme ci-dessus, sans compte. LinkedIn interdit la lecture automatique dans ses conditions d'utilisation et peut bloquer votre adresse IP. |

**France Travail** n'a pas de connecteur : les règles de son API excluent la recherche d'emploi
personnelle. Vous pouvez faire une recherche précise sur candidat.francetravail.fr (lieu,
domaine, date de création, sans mot-clé) et ajouter son adresse dans **Entreprises**.
NidoJob y lit l'employeur et un extrait ; le texte complet s'ouvre avec **Voir l'annonce**.

Vous êtes responsable du respect des conditions d'utilisation des sites que vous
activez. L'outil est prévu pour un usage personnel, à faible volume.

## Notifications

Dans **Réglages** : Home Assistant (service `notify` au choix, ou notification dans
l'interface), ntfy, ou webhook (JSON `title`, `message`, `url`). Elles ne concernent que la
collecte automatique.

## Installer sans Home Assistant

```sh
echo "NIDOJOB_PASSWORD=un-mot-de-passe-long" > .env
docker compose up -d --build
```

La page est sur `http://<adresse>:8099`. Pour un accès depuis Internet, placez-la
derrière un reverse proxy en HTTPS.

## Données

Tout est dans `/data/nidojob.db` (SQLite), inclus dans les sauvegardes de l'add-on.
Les offres retirées des sites et non suivies sont oubliées après 60 jours.

Communes : INSEE / Etalab. Coordonnées : [GeoNames](https://www.geonames.org), CC BY 4.0.
