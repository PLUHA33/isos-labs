#!/bin/sh
# Lifecycle events of the containers of the compose project, one JSON object per line on
# stdout; Alloy ships them to Loki like any container log (service="docker-events").
# The Docker API is reached only through docker-events-proxy, which allows GET /events
# (plus /_ping and /version) and rejects everything else.
exec docker events \
  --filter type=container \
  --filter label=com.docker.compose.project=svitlyna \
  --filter event=start --filter event=die --filter event=oom \
  --filter event=kill --filter event=stop --filter event=restart \
  --format '{"event": "{{.Action}}", "target": "{{index .Actor.Attributes "com.docker.compose.service"}}", "container": "{{index .Actor.Attributes "name"}}", "exit_code": "{{index .Actor.Attributes "exitCode"}}", "signal": "{{index .Actor.Attributes "signal"}}", "time_unix_nano": {{.TimeNano}}}'
