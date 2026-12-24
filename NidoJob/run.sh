#!/bin/sh
set -e

# Options de l'add-on (absentes en Docker seul, où LOG_LEVEL est une variable).
if [ -f /data/options.json ]; then
    LOG_LEVEL=$(python3 -c "import json; print(json.load(open('/data/options.json')).get('log_level', 'info'))")
    export LOG_LEVEL
fi

cd /opt/nidojob
# --no-proxy-headers : l'adresse vue est celle de la connexion réelle, c'est elle
# qui prouve que la requête vient du proxy Ingress.
exec python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8099 --no-proxy-headers --no-server-header --log-level warning
