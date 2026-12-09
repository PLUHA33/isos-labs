#!/usr/bin/env bash
# MCP Inspector in text mode (--cli) against the MCP server in compose. Run from lr4/src with Git Bash.
set -u
INSPECTOR="npx -y @modelcontextprotocol/inspector@2.18.0 --cli"
URL=http://localhost:8765/mcp

run() {  # prints the command and its output (npm engine warnings dropped)
  echo "\$ mcp-inspector --cli $URL $*"
  $INSPECTOR $URL "$@" 2>&1 | grep -v "npm warn"
  echo "(exit code ${PIPESTATUS[0]})"
}

ALBUM=$(curl -s -X POST localhost:8080/api/gallery/albums -H 'Content-Type: application/json' \
  -d '{"title":"Inspector CLI"}' | python -c "import json,sys; print(json.load(sys.stdin)['id'])")

run --method initialize
run --method tools/list
run --method resources/list
run --method resources/templates/list
run --method prompts/list
run --method tools/call --tool-name upload_sample --tool-arg album_id=$ALBUM --tool-arg file_name=sunset.jpg
run --method resources/read --uri svitlyna://albums/$ALBUM/images
run --method resources/read --uri svitlyna://quota
run --method prompts/get --prompt-name explain_rejected --prompt-args "album_title=Inspector CLI"
# guardrails
run --method tools/call --tool-name rotate_image --tool-arg image_id=not-a-uuid --tool-arg degrees=45
run --method tools/call --tool-name upload_sample --tool-arg album_id=$ALBUM --tool-arg file_name=../.env
IMAGE=$(curl -s localhost:8080/api/gallery/albums/$ALBUM/images | python -c "import json,sys; print(json.load(sys.stdin)[0]['id'])")
run --method tools/call --tool-name delete_image --tool-arg image_id=$IMAGE --tool-arg confirm=true
