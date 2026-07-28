# Thin wrappers over scripts/ - see README.md for the full flow.
# Usage: make deploy [TAG=sha-1a2b3c4]
.PHONY: help verify deploy status infer benchmark destroy build run

help:
	@echo "make verify   - check the RunPod API key in .env works"
	@echo "make deploy   - create endpoint / roll to new image (TAG=sha-xxxxxxx to pin)"
	@echo "make status   - endpoint config + live worker/queue health"
	@echo "make infer    - run a generation (PROMPT=\"...\"); first call cold-starts"
	@echo "make benchmark - run the latency/throughput suite (see BENCHMARK.md)"
	@echo "make destroy  - delete endpoint + template (asks for confirmation)"
	@echo "make build    - build the image locally (CI normally does this)"
	@echo "make run      - run the worker locally against app/test_input.json"

verify:
	./scripts/00-verify.sh

deploy:
	./scripts/10-deploy.sh $(TAG)

status:
	./scripts/20-status.sh

infer:
	./scripts/30-infer.sh $(PROMPT)

benchmark:
	python3 scripts/benchmark.py

destroy:
	./scripts/90-destroy.sh

# Local checks - production images come from GitHub Actions, not your laptop.
build:
	docker build -t local/serverless-inference:dev .

run:
	docker run --rm -e MODEL_ID local/serverless-inference:dev \
	  python -u app/handler.py --test_input "$$(cat app/test_input.json)"
