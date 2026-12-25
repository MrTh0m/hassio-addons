# Add-ons Home Assistant

Dépôt d'add-ons (apps) pour Home Assistant OS et Supervised : recharge de
véhicule électrique en OCPP, passerelle MCP pour les assistants IA, et
suivi scolaire Brightspace.

*Home Assistant add-on repository: OCPP 1.6 charging backend and simulator,
an MCP gateway for AI assistants (Claude, ChatGPT...), and a Brightspace
homework tracker.*

[![Ajouter le dépôt à Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fnidobyte-fr%2Fhassio-addons)

## Installation

1. Cliquez sur le bouton ci-dessus, ou dans Home Assistant : **Paramètres >
   Modules complémentaires (Apps) > Boutique > ⋮ > Dépôts**, puis ajoutez
   `https://github.com/nidobyte-fr/hassio-addons`.
2. Rafraîchissez la boutique (**⋮ > Rechercher des mises à jour**) : les
   add-ons ci-dessous apparaissent dans la section
   « OCPP, MCP Gateway et autres add-ons ».

## Add-ons

| Add-on | Description | Architectures |
|---|---|---|
| [**MCP Gateway**](MCP-Gateway/) | Un seul endpoint MCP authentifié pour Claude, ChatGPT ou tout client MCP, devant des serveurs MCP lancés dans l'add-on ou joints par le réseau. Page de gestion dans le panneau latéral, catalogue de serveurs prêts à l'emploi (Synology, Home Assistant, GitHub...). Basé sur [agentgateway](https://agentgateway.dev). | amd64, aarch64 |
| [**OCPP Backoffice Server**](OCPP-Server/) | Serveur OCPP 1.6 auto-hébergé (CSMS) : pilotage des bornes, suivi des coûts par véhicule et par tarif, programmation de charge, multi-utilisateurs, intégration Home Assistant via MQTT Discovery. | amd64, aarch64 |
| [**MicroOcpp Simulator**](MicroOcppSimulator/) | Simule une borne OCPP 1.6 pour tester une supervision sans borne physique. | amd64, aarch64, armhf, armv7, i386 |
| [**NidoJob**](NidoJob/) | Surveille les offres d'emploi des pages d'entreprises et des sites d'emploi (Indeed, HelloWork, LinkedIn, France Travail) selon vos recherches. Expérimental. | amd64, aarch64 |
| [**Brightspace Agenda**](Brightspace-Agenda/) | Suivi des devoirs, sessions live et ateliers pour les établissements sous Brightspace by D2L, avec panneau latéral. | amd64, aarch64 |

La documentation de chaque add-on est dans son onglet **Documentation** dans
Home Assistant, et dans le `DOCS.md` de son dossier.

## Branches et images

- `main` : versions publiées.
- `dev` : versions en cours de test, installables en ajoutant le dépôt avec
  l'URL `https://github.com/nidobyte-fr/hassio-addons#dev`.

MCP Gateway, OCPP Backoffice Server et NidoJob utilisent des images multi-arch
précompilées, publiées sur GHCR (`ghcr.io/nidobyte-fr/...`) par GitHub Actions :
Home Assistant télécharge l'image au lieu de la construire.

## Licence

[MIT](LICENSE)
