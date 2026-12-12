PYTHON ?= python3

.PHONY: setup test
setup:
	$(PYTHON) triage_entry.py setup

test:
	$(PYTHON) -m unittest discover -s tests -v
