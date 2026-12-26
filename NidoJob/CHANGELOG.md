# Changelog

## 0.3.6

- Filtres : une annonce au texte non lu, où aucun mot-clé n'a été trouvé, n'est plus affichée par
  défaut. Le nombre d'annonces mises de côté est indiqué, avec un bouton pour les afficher.
- Bandeau de collecte visible sur tous les onglets et sur téléphone : source en cours, offres
  lues, avancement, puis bilan (offres lues, nouvelles, sources à vérifier).
- Les offres apparaissent dès qu'une source est terminée, sans attendre les suivantes.
- Retour visible quand la liste applique un filtre, un tri ou un mot-clé, avec le nombre d'offres
  affichées sur le total. Indicateurs de chargement et message si NidoJob ne répond plus.

## 0.3.5

- France Travail : l'employeur et un extrait de l'annonce sont lus dans la liste, pendant la
  collecte. Les fiches ne sont plus demandées : leur page ne contient pas le texte, chargé
  ensuite par un script du site. Relancez une collecte pour compléter les offres déjà en base.
- L'extrait compte dans la recherche par mots-clés, aussi pour les flux RSS et les autres sites
  qui en affichent un dans leur liste.
- Une offre suggérée seule en bas d'une fiche n'est plus prise pour l'annonce.

## 0.3.4

- Fiches : les boutons du site, le titre répété et les autres offres suggérées ne sont plus
  mêlés au texte de l'annonce. Ils pouvaient aussi fausser la recherche par mots-clés.
- France Travail : le nom du site n'est plus pris pour celui de l'employeur, lu dans la fiche.
  Les fiches déjà lues sur ce site le seront à nouveau à leur prochaine ouverture.
- Bouton « Relire l'annonce sur le site » dans une fiche.

## 0.3.3

- Mots-clés : on en ajoute plusieurs, aussi sur téléphone (Entrée, virgule ou bouton Ajouter).
  Le champ au-dessus de la liste fonctionne maintenant comme celui des filtres.
- Pages suivantes reconnues sur les sites qui affichent « Afficher les 20 offres suivantes ».
- Chaque entreprise indique combien de ses offres correspondent à vos filtres.
- « Toutes les annonces, même hors filtres » montre toute la base locale.
- Connecteur France Travail retiré : les règles de son API excluent la recherche personnelle.
  Une clé enregistrée est effacée. Une recherche précise de leur site peut être ajoutée dans
  « Entreprises ».
- Si une page de la suite ne répond pas, les offres déjà lues sont gardées.

## 0.3.2

- Onglet Suivi : chaque offre affiche sa date de publication, la date de l'étape en cours, la
  prochaine échéance, la dernière note et le contrat. Une candidature sans rien de noté depuis
  14 jours est signalée.
- Flux RSS et Atom d'offres d'emploi : collez l'adresse du flux dans « Ajouter une entreprise ».
  Les flux annoncés par un site sont aussi proposés.
- Le champ au-dessus de la liste suit les mêmes règles que les mots-clés d'un filtre et cherche
  dans tout le texte des annonces déjà lues. Il signale celles dont le texte manque.
- Tri dans les onglets Offres (date, titre, entreprise, lieu) et Suivi (échéance, dernière
  activité, etc.). Le choix est retenu par le navigateur.

## 0.3.1

- Fiche d'une offre revue, surtout sur téléphone : plein écran, croix de fermeture toujours
  visible, étapes de suivi en un geste, journal et échéance mieux séparés.
- Les informations de l'annonce (référence, pays, ville, contrat) s'affichent en deux colonnes.
- Onglet Suivi allégé, avec un bouton « J'ai postulé ». Icônes dans la barre du bas.

## 0.3.0

- Nouvel onglet **Suivi** : offres suivies et candidatures par étape (entretien, proposition,
  refus, sans suite), avec un journal daté et une prochaine échéance.
- Une offre suivie est conservée même si elle ne correspond plus à aucun filtre.
- La liste des statuts est remplacée par des cases : nouvelles, déjà vues, suivies, masquées,
  retirées du site.
- Bouton jour ou nuit. Sans choix, l'affichage suit le réglage de l'appareil.
- Le texte des annonces est moins espacé.
- La version est affichée à côté du nom.
- Le bouton « Collecter » devient « Collecter les annonces », avec une icône.

## 0.2.1

- La collecte ne lit plus les annonces une par une, seulement les listes. La
  description est lue quand on ouvre une annonce, puis gardée en base.
- Les étiquettes « à vérifier » disent maintenant ce qui manque : lieu imprécis, contrat
  non indiqué, mots-clés non lus, entreprise non indiquée.
- Les offres déjà ouvertes sont grisées et marquées « Déjà vue ».
- Des cases au-dessus de la liste choisissent d'afficher ou non les offres déjà vues, les
  offres masquées et celles aux informations manquantes. Le choix est retenu.
- « Écarter » devient « Masquer », aussi disponible dans l'annonce, avec un bouton Annuler.
- Une offre vue, suivie ou masquée le reste quand elle est ensuite trouvée sur un autre site.

## 0.2.0

- La collecte est manuelle : rien n'est lu sur les sites sans un clic sur
  « Collecter », où l'on choisit les sources. Les filtres travaillent
  ensuite sur la copie locale des annonces. La collecte automatique devient une
  option, désactivée par défaut (y compris après mise à jour).
- Les recherches s'appellent désormais « Filtres ». On choisit à la collecte
  ceux qui la ciblent. Une longue liste d'entreprise peut être lue en entier ou
  seulement selon ces filtres. Modifier un filtre ne relance jamais de collecte :
  il est signalé « À collecter » si ses critères de ciblage ont changé.
- Une collecte en cours peut être arrêtée.
- Chaque annonce indique tous les sites où elle est publiée, avec un lien et
  une date pour chacun. Les titres légèrement différents d'un site à l'autre
  sont rapprochés.
- Import par copier-coller d'une page ouverte dans le navigateur, pour les
  sites que NidoJob ne peut pas lire lui-même.
- Nouveau critère « Entreprise » dans les filtres. Il suffit, seul, pour
  suivre une entreprise par les connecteurs.
- Les listes sont lues en entier jusqu'à 200 pages (40 auparavant).
- Un site protégé contre la lecture automatique est annoncé comme tel.

## 0.1.0

Première version, expérimentale.

- Pages emploi d'entreprises : l'adresse est analysée et un aperçu des offres
  est montré avant l'ajout. Flux publics de Greenhouse, Lever, Ashby, Workable,
  Recruitee, Personio, Teamtailor et Workday, sinon lecture de la page, de ses
  données structurées ou du plan du site.
- Connecteurs Indeed, HelloWork, LinkedIn (par JobSpy) et France Travail (API
  officielle), désactivés au départ.
- Recherches enregistrées : titre, mots-clés, exclusions, lieu avec rayon,
  télétravail, contrat, date, sources.
- Doublons entre sources regroupés, suivi des candidatures, notifications par
  Home Assistant, ntfy ou webhook.
- Add-on Home Assistant (Ingress) ou Docker seul (mot de passe).
