"""Processus séparé : lit une requête JSON sur l'entrée, écrit le résultat JSON sur la sortie."""

import json
import sys


def main() -> None:
    request = json.load(sys.stdin)
    try:
        from jobspy import scrape_jobs
        frame = scrape_jobs(**request)
        errors = frame.attrs.get("errors") or {}
        columns = [c for c in ("id", "job_url", "job_url_direct", "title", "company", "location", "job_type", "is_remote", "date_posted", "description")
                   if c in frame.columns]
        rows = json.loads(frame[columns].to_json(orient="records", date_format="iso")) if len(frame) else []
        result = {"rows": rows, "error": "; ".join(map(str, errors.values())) or None}
    except Exception as err:  # noqa: BLE001 : tout est rapporté au processus principal
        result = {"rows": [], "error": f"{type(err).__name__}: {err}"}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
