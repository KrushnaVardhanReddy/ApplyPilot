VENV := venv
PYTHON := $(VENV)/bin/python
APPLYPILOT := $(VENV)/bin/applypilot
KEYWORDS ?= Senior Go Developer
LOCATION ?= Remote
USER ?=
JD_FILE ?=
URL ?=
APPLY ?=

.PHONY: help install searxng-start searxng-stop setup-profile graph batch ui run apply doctor

help:
	@echo "ApplyPilot Makefile"
	@echo "  make install         - Install resume-mcp and applypilot into $(VENV)/"
	@echo "  make searxng-start   - Start local SearXNG in Podman with JSON API enabled"
	@echo "  make searxng-stop    - Stop local SearXNG container"
	@echo "  make setup-profile   - Create profile.json (use USER=krushna or USER=wife)"
	@echo "  make graph           - Run LangGraph HITL pipeline:"
	@echo "                         make graph USER=krushna KEYWORDS='Senior Go Developer' LOCATION='Remote'"
	@echo "                         make graph USER=krushna JD_FILE=jd.txt"
	@echo "                         make graph USER=krushna URL='https://...' APPLY=1"
	@echo "  make run             - Run standard ApplyPilot pipeline"
	@echo "  make apply           - Run autonomous browser apply"
	@echo "  make doctor          - Check ApplyPilot environment"

install:
	uv pip install --python $(PYTHON) git+https://github.com/aarangop/resume-mcp
	uv pip install --python $(PYTHON) -e .

searxng-start:
	@if podman container exists searxng; then \
		podman start searxng; \
	else \
		podman run -d --name searxng -p 8080:8080 docker.io/searxng/searxng:latest; \
		sleep 3; \
		podman cp searxng:/etc/searxng/settings.yml /tmp/searxng_settings.yml; \
		$(PYTHON) -c "import yaml; p='/tmp/searxng_settings.yml'; d=yaml.safe_load(open(p)); d.setdefault('search',{})['formats']=['html','json']; d.setdefault('server',{})['limiter']=False; yaml.safe_dump(d,open(p,'w'))"; \
		podman cp /tmp/searxng_settings.yml searxng:/etc/searxng/settings.yml; \
		podman restart searxng; \
	fi

searxng-stop:
	podman stop searxng

setup-profile:
	@if [ -n "$(USER)" ]; then \
		mkdir -p profiles/$(USER); \
		if [ ! -f profiles/$(USER)/profile.json ]; then cp profile.example.json profiles/$(USER)/profile.json && echo "Created profiles/$(USER)/profile.json — please edit it with your details."; else echo "profiles/$(USER)/profile.json already exists."; fi; \
	else \
		if [ ! -f profile.json ]; then cp profile.example.json profile.json && echo "Created profile.json — please edit it with your details."; else echo "profile.json already exists."; fi; \
	fi
	@grep -q "^SEARXNG_URL=" .env 2>/dev/null || echo "SEARXNG_URL=http://localhost:8080" >> .env
	@echo "Ensure GEMINI_API_KEY (or your LLM key) is set in .env"

graph:
	$(APPLYPILOT) graph --keywords "$(KEYWORDS)" --location "$(LOCATION)" $(if $(USER),--user $(USER),) $(if $(JD_FILE),--jd-file $(JD_FILE),) $(if $(URL),--url "$(URL)",) $(if $(APPLY),--apply,)

batch:
	$(APPLYPILOT) batch --keywords "$(KEYWORDS)" --location "$(LOCATION)" $(if $(USER),--user $(USER),)

ui:
	$(APPLYPILOT) ui $(if $(USER),--user $(USER),)

run:
	$(APPLYPILOT) run

apply:
	$(APPLYPILOT) apply

doctor:
	$(APPLYPILOT) doctor

clean-db:
	@if [ -n "$(USER)" ]; then rm -f profiles/$(USER)/jobs.db && echo "Cleared profiles/$(USER)/jobs.db"; else rm -f applypilot.db && echo "Cleared applypilot.db"; fi
