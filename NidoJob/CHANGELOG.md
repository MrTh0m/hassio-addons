# Changelog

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
