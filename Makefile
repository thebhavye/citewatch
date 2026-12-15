# Citewatch: every number in RESULTS.md comes from `make eval`.
#   make up       start HydraDB (Docker volume asof-hydradb-store)
#   make load     load the CGI's version history and figures into the graph (namespace cgi4, ~35 min)
#   make index    build the shared chunk index and the parameter index (local embedder, no API)
#   make eval     retrieval scores (free), then every condition through the LLM and the official scorer
#   make library  file the demo document library (dated sources + CITES facts; no LLM)
#   make app      the web app on http://127.0.0.1:8000
#   make samples  write the Review page's sample Word files again (asof/static/samples)
#   make test     check the Word output (no graph, no API)
#   make posthoc  the parameter-index condition, built after reading the misses (reported apart)
PY ?= python
NS ?= cgi4
CONDS ?= closed vec_static vec_all vec_date graph oracle

.PHONY: up down load index eval retrieval answers posthoc results library app samples test

up:
	docker volume create asof-hydradb-store
	cd asof && $(PY) graph.py
	docker compose up -d
	cd asof && $(PY) -c "from graph import wait_for_node; wait_for_node()"

down:
	docker compose down

load:
	cd asof && $(PY) load.py facts --namespace $(NS) --concurrency 4

index:
	cd asof && $(PY) vector.py build
	cd asof && $(PY) param_index.py build --namespace $(NS)

retrieval:
	cd asof && $(PY) retrieval_eval.py
	cd asof && $(PY) retrieval_eval.py --variants "full,refs:off,params:off,params:off+refs:off,params:first"

answers:
	cd asof && $(PY) eval.py $(CONDS) --workers 4 $(if $(FRESH),--fresh,)

results:
	cd asof && $(PY) results.py

posthoc:
	cd asof && $(PY) eval.py graph_params --workers 4 $(if $(FRESH),--fresh,)

eval: retrieval answers results

library:
	cd asof && $(PY) demo_library.py

app:
	cd asof && $(PY) app.py

samples:
	cd asof && $(PY) sample_docs.py

test:
	cd asof && $(PY) test_redline.py
