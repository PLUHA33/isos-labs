#!/bin/sh
# Entrypoint of the n8n container: the workflow is imported from the repository and
# published on every start, so the running version is always the file in workflows/.
# GITEA_TOKEN comes from the volume shared with the gitea container.
set -eu

GITEA_TOKEN=$(cat /shared/gitea-token)
export GITEA_TOKEN

n8n import:workflow --input=/workflows/incident-response.json
n8n publish:workflow --id=svitlynaIncident

rm -f /home/node/.n8n/owner-ready
node /init/n8n-owner.mjs &
exec n8n start
