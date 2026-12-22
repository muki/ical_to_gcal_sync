# ical_sync operations. Assumes the repo is checked out at REPO_DIR on the
# Pi and the venv lives at VENV_DIR (see deploy/DEPLOY.md).
#
# Nothing here was executed against the Pi; dry-run the ssh commands before
# the first real deploy.

PI_HOST ?= pi@radicale.muki.fyi
REPO_DIR ?= /home/pi/code/ical_to_gcal_sync
VENV_DIR ?= /home/pi/.venvs/ical_to_gcal_sync
JOBS ?= i2g g2i g2i_full

.PHONY: deploy status test

deploy:
	ssh $(PI_HOST) "cd $(REPO_DIR) && git pull --ff-only"
	ssh $(PI_HOST) "$(VENV_DIR)/bin/pip install -q -r $(REPO_DIR)/requirements.txt"
	ssh $(PI_HOST) "sudo cp $(REPO_DIR)/deploy/systemd/* /etc/systemd/system/ && sudo systemctl daemon-reload"
	for job in $(JOBS); do \
		ssh $(PI_HOST) "sudo systemctl restart ical-sync-$$job.timer" || exit 1; \
	done
	@echo "deployed; check: make status"

status:
	ssh $(PI_HOST) "cat $(REPO_DIR)/status.json 2>/dev/null || echo 'no status.json yet'"

test:
	.venv/bin/python -m pytest tests/ -q