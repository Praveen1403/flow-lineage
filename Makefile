test:
	uv run python -m unittest discover -s tests -t . -v

score:
	uv run python -m tests.score

# Viewer on http://127.0.0.1:3050, API on http://127.0.0.1:5050
marquez:
	docker compose up -d
	curl -sf --retry 60 --retry-delay 2 --retry-all-errors -o /dev/null http://127.0.0.1:5050/api/v1/namespaces

# Send an exported file to the running viewer: make load EVENTS=openlineage.jsonl
EVENTS ?= openlineage.jsonl
load:
	while IFS= read -r event; do printf '%s' "$$event" | curl -sSf -H 'Content-Type: application/json' --data-binary @- http://127.0.0.1:5050/api/v1/lineage || exit 1; done < "$(EVENTS)"

marquez-down:
	docker compose down -v
