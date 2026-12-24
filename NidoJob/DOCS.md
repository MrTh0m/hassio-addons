# NidoJob

## Démarrer

1. Ouvrez **NidoJob** dans le panneau latéral.
2. **Recherches > Nouvelle recherche** : donnez au moins un titre de poste, puis
   un lieu et un contrat si vous le souhaitez.
3. **Entreprises > Ajouter une entreprise** : collez l'adresse d'une page emploi,
   vérifiez l'aperçu, ajoutez. Ou activez un site dans **Connecteurs**.

La première lecture démarre aussitôt. Elle ne déclenche pas de notification : seules
les offres apparues ensuite le font.

## Recherches

| Critère | Effet |
|---|---|
| Titre du poste | Un des titres doit être présent. `chef projet` trouve « Chef de projet ». `"chef de projet"` entre guillemets : expression exacte. `dévelop*` : début de mot. Accents, majuscules et pluriels sont ignorés. |
| Mots-clés | L'annonce doit en citer au moins un, dans le titre ou la description. |
| Exclure | Écarte l'offre si le titre ou le nom de l'entreprise contient le mot. |
| Lieu | Commune avec rayon, département, région ou France entière. Plusieurs lieux possibles. |
| Contrat | CDI, CDD, intérim, alternance, stage, freelance. |

Quand l'annonce ne permet pas de vérifier un critère (« Normandie » pour une
recherche autour de Caen, contrat non précisé), l'offre est gardée avec la mention
**à vérifier** plutôt que perdue. Une case de la liste permet de masquer ces offres.

## Entreprises

L'adresse est essayée dans cet ordre :

1. **Outil de recrutement connu**, par son flux public : Greenhouse, Lever, Ashby,
   Workable, Recruitee, Personio, Teamtailor, Workday.
2. **Lecture de la page** : les liens d'offres sont reconnus à leur ressemblance, sans
   règle propre au site. Les données structurées (JSON-LD, Next.js) sont aussi lues.
3. **Liens vers la liste d'offres**, si l'adresse est une page d'accueil.
4. **Plan du site** (sitemap).

Une liste de plus de 40 pages n'est pas lue en entier : les titres de vos recherches
sont envoyés à la recherche du site, si elle fonctionne.

Si une page qui donnait des offres n'en donne plus aucune, elle passe **en erreur** et les
offres connues sont conservées. Une offre est marquée « Retirée du site » après deux
lectures complètes où elle est absente.

Limites :

- une page construite uniquement en JavaScript, sans données lisibles, est refusée avec
  un message. Il n'y a pas de navigateur intégré ;
- les pages interdites par le `robots.txt` du site ne sont pas lues, ce qui exclut
  SmartRecruiters ;
- les adresses du réseau local sont refusées.

## Connecteurs

Tous sont désactivés au départ. Chaque passage envoie au plus 4 titres et 3 lieux par
recherche. Une recherche sans titre ni mot-clé n'est pas envoyée.

| Connecteur | Accès |
|---|---|
| Indeed, HelloWork | Lecture non officielle par [JobSpy](https://github.com/speedyapply/JobSpy). Peut s'interrompre si le site change. |
| LinkedIn | Comme ci-dessus, sans compte. LinkedIn interdit la lecture automatique dans ses conditions d'utilisation et peut bloquer votre adresse IP. |
| France Travail | API officielle. Identifiant et clé à demander sur [francetravail.io](https://francetravail.io), API « Offres d'emploi ». France Travail décide de l'accès. |

Vous êtes responsable du respect des conditions d'utilisation des sites que vous
activez. L'outil est prévu pour un usage personnel, à faible volume.

## Notifications

Dans **Réglages** : Home Assistant (service `notify` au choix, ou notification dans
l'interface), ntfy, ou webhook (JSON `title`, `message`, `url`).

## Installer sans Home Assistant

```sh
echo "NIDOJOB_PASSWORD=un-mot-de-passe-long" > .env
docker compose up -d --build
```

La page est sur `http://<adresse>:8099`. Pour un accès depuis Internet, placez-la
derrière un reverse proxy en HTTPS.

## Données

Tout est dans `/data/nidojob.db` (SQLite), inclus dans les sauvegardes de l'add-on, y compris
la clé France Travail. Les offres non suivies sont oubliées après 60 jours sans être
revues.

Communes : INSEE / Etalab. Coordonnées : [GeoNames](https://www.geonames.org), CC BY 4.0.
