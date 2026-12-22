UV ?= uv
PYTHON := $(UV) run --locked python
REPO := $(CURDIR)

.PHONY: check py-compile test lint install doctor plan verify clean

check: py-compile test
	npm run typecheck
	$(UV) run --locked npm test

py-compile:
	$(PYTHON) -m compileall -q adapters packages tools tests

test:
	$(PYTHON) -m unittest discover -s tests -v

lint:
	$(PYTHON) -m ruff check adapters packages tools tests

plan:
	$(PYTHON) tools/connector.py plan

install:
	$(PYTHON) tools/connector.py install --all

doctor:
	$(PYTHON) tools/connector.py doctor

verify:
	@test -n "$(HARNESS)" -a -n "$(SESSION)" || (echo "usage: make verify HARNESS=pi SESSION=<id>" && exit 2)
	$(PYTHON) tools/connector.py verify --harness "$(HARNESS)" --session-id "$(SESSION)"

clean:
	find . -name '__pycache__' -type d -prune -exec rm -rf '{}' +
	find . -name '.DS_Store' -delete
