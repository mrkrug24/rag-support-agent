PYTHON ?= python3
CONFIG ?= baseline
CONCURRENCY ?= 4
COMPOSE = $(PYTHON) scripts/stack.py
.PHONY: up health seed test eval dev load down clean demo verify
.env:
	$(PYTHON) scripts/env.py
up: .env
	$(COMPOSE) up -d --build --wait
health:
	$(PYTHON) scripts/client.py health
seed:
	$(COMPOSE) exec -T agent python -m nimbus.seed
test: .env
	$(PYTHON) tools/validate_data.py
	$(PYTHON) scripts/test_stack.py
dev:
	$(PYTHON) scripts/experiment.py dev --config $(CONFIG) $(ARGS)
eval:
	$(PYTHON) scripts/experiment.py eval --config $(CONFIG) $(ARGS)
load:
	$(PYTHON) scripts/experiment.py load --config $(CONFIG) --concurrency $(CONCURRENCY) $(ARGS)
verify:
	$(PYTHON) scripts/verify_artifacts.py
demo:
	$(PYTHON) scripts/demo.py
down:
	$(COMPOSE) down
clean:
	$(COMPOSE) down --volumes
