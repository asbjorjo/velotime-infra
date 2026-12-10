#!/bin/sh
# Replay node sizer: sets the UpCloud `replay` node group to 0..MAX_NODES nodes from the replay pods that KEDA runs.
# UpCloud's cluster-autoscaler fork cannot scale a node group to or from zero, so this replaces it for one group.
#
#   no replay node, replay pods exist                 -> 1 node
#   pods Unschedulable while every replay node Ready  -> one more node, up to MAX_NODES
#   no replay pods for IDLE_SECONDS                   -> 0 nodes
#
# It never removes a single node while replay pods run (UKS picks which node goes), so a busy group stays at its
# size until the replays end. Runs once a minute from a CronJob; it does nothing while the node group is changing.
set -eu

: "${UPCLOUD_CLUSTER_ID:?}" "${UPCLOUD_TOKEN:?}"
NODE_GROUP="${NODE_GROUP:-replay}"
MAX_NODES="${MAX_NODES:-2}"
IDLE_SECONDS="${IDLE_SECONDS:-300}"
POD_NAMESPACE="${POD_NAMESPACE:-velotime}"
SELECTOR="${SELECTOR:-velotime.app/node-pool=replay}"
STATE_NAMESPACE="${STATE_NAMESPACE:-kube-system}"
STATE_CONFIGMAP="${STATE_CONFIGMAP:-replay-node-sizer-state}"
API="https://api.upcloud.com/1.3/kubernetes/${UPCLOUD_CLUSTER_ID}/node-groups/${NODE_GROUP}"

upcloud() {
  curl -fsS --retry 3 --max-time 30 -H "Authorization: Bearer ${UPCLOUD_TOKEN}" -H "Content-Type: application/json" "$@"
}

resize() {
  echo "scaling node group ${NODE_GROUP} from ${count} to $1: $2"
  upcloud -X PATCH -d "{\"count\": $1}" "$API" > /dev/null
}

set_idle_since() {
  kubectl -n "$STATE_NAMESPACE" patch configmap "$STATE_CONFIGMAP" --type merge -p "{\"data\":{\"idle-since\":\"$1\"}}" > /dev/null
}

group=$(upcloud "$API")
state=$(printf '%s' "$group" | jq -r '.state // "unknown"')
# The API leaves count out when it is 0.
count=$(printf '%s' "$group" | jq -r '.count // 0')
if [ "$state" != "running" ]; then
  echo "node group ${NODE_GROUP} is ${state} at ${count} nodes; waiting"
  exit 0
fi

pods=$(kubectl -n "$POD_NAMESPACE" get pods -l "$SELECTOR" -o json)
active=$(printf '%s' "$pods" | jq '[.items[] | select(.status.phase == "Pending" or .status.phase == "Running")] | length')
unschedulable=$(printf '%s' "$pods" | jq '[.items[] | select(.status.phase == "Pending")
  | select(any(.status.conditions[]?; .type == "PodScheduled" and .status == "False" and .reason == "Unschedulable"))] | length')
ready=$(kubectl get nodes -l "$SELECTOR" -o json | jq '[.items[]
  | select(any(.status.conditions[]; .type == "Ready" and .status == "True"))
  | select((.spec.unschedulable // false) | not)] | length')
echo "node group ${NODE_GROUP}: ${count} nodes (${ready} ready), replay pods: ${active} (${unschedulable} unschedulable)"

if ! kubectl -n "$STATE_NAMESPACE" get configmap "$STATE_CONFIGMAP" > /dev/null 2>&1; then
  kubectl -n "$STATE_NAMESPACE" create configmap "$STATE_CONFIGMAP" > /dev/null
fi
now=$(date +%s)

if [ "$active" -gt 0 ]; then
  set_idle_since ""
  if [ "$count" -eq 0 ]; then
    resize 1 "${active} replay pods waiting"
  elif [ "$unschedulable" -gt 0 ] && [ "$ready" -ge "$count" ] && [ "$count" -lt "$MAX_NODES" ]; then
    resize $((count + 1)) "${unschedulable} replay pods do not fit on ${count} nodes"
  fi
  exit 0
fi

[ "$count" -eq 0 ] && exit 0
idle_since=$(kubectl -n "$STATE_NAMESPACE" get configmap "$STATE_CONFIGMAP" -o jsonpath='{.data.idle-since}')
if [ -z "$idle_since" ]; then
  set_idle_since "$now"
  echo "no replay pods; removing the replay nodes after ${IDLE_SECONDS}s"
elif [ $((now - idle_since)) -ge "$IDLE_SECONDS" ]; then
  resize 0 "no replay pods for $((now - idle_since))s"
  set_idle_since ""
fi
