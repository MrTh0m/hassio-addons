# Changelog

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
