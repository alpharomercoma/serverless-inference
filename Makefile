# Thin wrappers over scripts/ — see README.md for the full flow.
# Usage: make deploy [TAG=sha-1a2b3c4]
.PHONY: help signin deploy status infer logs destroy token build run

help:
	@echo "make signin   - install Nebius CLI + browser sign-in (one-time)"
	@echo "make token    - generate a bearer token for ENDPOINT_AUTH_TOKEN"
	@echo "make deploy   - create endpoint / roll to new image (TAG=sha-xxxxxxx to pin)"
	@echo "make status   - endpoint state + public URL"
	@echo "make infer    - health check + sample generation (PROMPT=\"...\")"
	@echo "make logs     - tail endpoint logs (ARGS=\"--follow --since 10m\")"
	@echo "make destroy  - delete the endpoint (asks for confirmation)"
	@echo "make build    - build the image locally (CI normally does this)"
	@echo "make run      - run the image locally on CPU for a smoke test"

signin:
	./scripts/00-signin.sh

token:
	@openssl rand -hex 32

deploy:
	./scripts/10-deploy.sh $(TAG)

status:
	./scripts/20-status.sh

infer:
	./scripts/30-infer.sh $(PROMPT)

logs:
	./scripts/40-logs.sh $(ARGS)

destroy:
	./scripts/90-destroy.sh

# Local checks — production images come from GitHub Actions, not your laptop.
build:
	docker build -t local/nebius-rtx6000-inference:dev .

run:
	docker run --rm -p 8080:8080 -e MODEL_ID local/nebius-rtx6000-inference:dev
