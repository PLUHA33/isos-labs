#!/usr/bin/env bash
# Kills one storage-service instance (SIGKILL, so it cannot deregister itself)
# and shows that the chain keeps answering and how Consul reacts.
# Needs at least two storage-service instances.
set -u
victim=$(docker compose ps -q storage-service | tail -1)
victim_name=$(docker inspect -f '{{.Name}}' "$victim" | tr -d /)

consul_state() {
  echo "--- Consul, storage-service instances ($(date +%T))"
  curl -s localhost:8500/v1/health/service/storage-service | python -c "
import json, sys
for e in json.load(sys.stdin):
    check = [c for c in e['Checks'] if c['ServiceID']][0]
    print('  ', e['Service']['ID'], check['Status'])"
}

echo "\$ docker kill $victim_name"
docker kill "$victim_name"
echo "\$ 20 x GET /api/sharing/demo/chain"
for i in $(seq 20); do
  curl -s -o /dev/null -w "%{http_code} " "localhost:8080/api/sharing/demo/chain?text=x"
done
echo
consul_state
sleep 10
consul_state
echo "waiting for Consul to reap the critical instance..."
sleep 75
consul_state
