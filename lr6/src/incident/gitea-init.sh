#!/bin/sh
# Entrypoint of the gitea container: starts Gitea as the image does, then prepares it
# for the incident workflow (idempotent, runs on every start):
#   - administrator GITEA_ADMIN_USER (local test password from src/.env)
#   - repository <admin>/incidents with the labels used by the workflow
#   - a new API token for n8n, written to /shared/gitea-token (a volume shared with n8n
#     only; the token is not printed and never stored in the repository)
set -eu

/usr/bin/entrypoint /usr/bin/s6-svscan /etc/s6 &
server=$!
trap 'kill -TERM "$server"; wait "$server"' TERM INT

api="http://127.0.0.1:3000/api/v1"
until wget -q -O /dev/null http://127.0.0.1:3000/api/healthz 2>/dev/null; do sleep 1; done

as_git() { su-exec git gitea --config /data/gitea/conf/app.ini "$@"; }

if ! as_git admin user list --admin | grep -qw "$GITEA_ADMIN_USER"; then
  as_git admin user create --admin --username "$GITEA_ADMIN_USER" --password "$GITEA_ADMIN_PASSWORD" \
    --email "$GITEA_ADMIN_EMAIL" --must-change-password=false
fi

rm -f /shared/gitea-token
token=$(as_git admin user generate-access-token --username "$GITEA_ADMIN_USER" \
  --token-name "n8n-$(date +%s)" --scopes write:issue,write:repository --raw)

# the repository and labels are created by the admin itself (basic auth); the token
# gets only the scopes the workflow needs
basic="Authorization: Basic $(printf '%s:%s' "$GITEA_ADMIN_USER" "$GITEA_ADMIN_PASSWORD" | base64)"
post() {  # path json
  wget -q -O /dev/null --header="$basic" --header="Content-Type: application/json" --post-data="$2" "$api$1"
}

repo="/repos/$GITEA_ADMIN_USER/incidents"
if ! wget -q -O /dev/null --header="$basic" "$api$repo" 2>/dev/null; then
  post /user/repos '{"name": "incidents", "description": "Incidents opened by n8n from Alertmanager alerts", "auto_init": true}'
  post "$repo/labels" '{"name": "alertmanager", "color": "#1d76db", "description": "Opened from an Alertmanager alert"}'
  post "$repo/labels" '{"name": "critical", "color": "#b60205", "description": "severity=critical"}'
  post "$repo/labels" '{"name": "warning", "color": "#fbca04", "description": "severity=warning"}'
  post "$repo/labels" '{"name": "llm-analysis", "color": "#5319e7", "description": "Has a generated analysis section"}'
  post "$repo/labels" '{"name": "resolved", "color": "#0e8a16", "description": "Alert resolved, issue closed"}'
fi

umask 077
printf '%s' "$token" > /shared/gitea-token.tmp
chmod 644 /shared/gitea-token.tmp   # read by the node user of the n8n container
mv /shared/gitea-token.tmp /shared/gitea-token
echo "gitea-init: admin $GITEA_ADMIN_USER, repository $GITEA_ADMIN_USER/incidents and labels ready, token for n8n written"

wait "$server"
