# Lukas -- development shortcuts.
#
# VOICE_CONTAINER / CP_CONTAINER point the suites at a stack of your choosing. Both are
# passed through to the criteria script; CP_CONTAINER used to be declared here and
# silently ignored, so the control-plane checks always ran against whatever container
# was called `lukas-cp`.
#
# `criteria` WRITES: it creates and removes families, people, turns and events in the
# control plane you name. Name a container you are willing to lose, never the one
# serving real households.

VOICE_CONTAINER ?= lukas-voice
CP_CONTAINER    ?= lukas-cp
BENCH_WS        ?= ws://127.0.0.1:8001/ws

.PHONY: help up down logs ps build criteria bench alert-eval lang-eval connection-eval report clean

help:
	@echo "up               bring the stack up (build if needed)"
	@echo "down             stop the stack"
	@echo "logs             follow both services"
	@echo "criteria         81-check criteria suite -- the fast gate, run this constantly"
	@echo "bench            41-cycle live benchmark -- real audio, real model, costs money"
	@echo "alert-eval       family alert precision and recall against the labelled set"
	@echo "lang-eval        recognition and reply language across four languages"
	@echo "connection-eval  connection-encouragement scenarios"
	@echo "report           render the latest benchmark run as a readable exhibit"
	@echo ""
	@echo "Everything except 'criteria' calls a real model and costs API usage."

up:
	docker compose up -d --build

down:
	docker compose down

ps:
	docker compose ps

logs:
	docker compose logs -f --tail=100

build:
	docker compose build

# --- the fast gate -------------------------------------------------------

criteria:
	bash control-plane/run-criteria-tests.sh $(VOICE_CONTAINER) $(CP_CONTAINER)

# --- live evaluation (real model, real cost) -----------------------------

bench:
	cd voice/bench && python3 runner.py --ws $(BENCH_WS) && python3 score.py && python3 judge.py

report:
	cd voice/bench && python3 report.py

alert-eval:
	cd voice/bench && python3 alert_eval.py --container $(VOICE_CONTAINER)

lang-eval:
	cd voice/bench && python3 lang_eval.py

connection-eval:
	cd voice/bench && python3 connection_eval.py

clean:
	find . -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
	find . -name "*.pyc" -delete
