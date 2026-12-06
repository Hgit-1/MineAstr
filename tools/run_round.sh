#!/usr/bin/env bash
# One acceptance round: prepare world -> start isolated client -> drive -> clean up.
#
# Client ownership is the broker's job (tools/client_broker.py).  This script
# starts the client through `round_client.py --lease-held` inside
# `client_broker.py run`, so:
#   * exactly one owner holds /tmp/mineastr-client.lock for the whole round;
#   * a restart never kills another owner's client;
#   * there is no enumerate-and-SIGTERM retry loop any more.  Round 81 lost five
#     clients to that pattern, and a round that cannot keep its client must be
#     reported as such, not papered over with a retry.
set -u
cd /home/mdfz31/桌面/MineAstr/.worktrees/auto-survival-mod || exit 1
RSTATE=/home/mdfz31/桌面/MineAstr/.worktrees/auto-survival-plugin/runtime-state
ROUND=$1
WORLD=$2
MAXS=${3:-}
OWNER=${4:-main}
DISPLAY_ID=${5:-:78}
PORT=${6:-8775}
CAP_ARGS=()
if [[ -n "$MAXS" ]]; then CAP_ARGS=(--max-seconds "$MAXS"); fi

rm -rf "run/saves/$WORLD" "run-main/saves/$WORLD"
# The client runs in run-main, so the world must exist there; run/saves keeps
# the same copy so the terrain-map and build tools can read it.
python3 tools/prepare_world.py --template "New World (88)" --name "$WORLD" \
  --difficulty easy --time 1000 >/dev/null || exit 1
python3 tools/prepare_world.py --template "New World (88)" --name "$WORLD" \
  --difficulty easy --time 1000 --saves run-main/saves >/dev/null || exit 1

exec python3 tools/client_broker.py run "$OWNER" \
  --display "$DISPLAY_ID" --world "$WORLD" --game-dir run-main --port "$PORT" \
  --trace "$RSTATE/rounds/round-$(printf %03d "$ROUND")-route.jsonl" \
  --log "$RSTATE/logs/client-$ROUND.log" --wait 150 --lease-seconds 900 \
  -- python3 tools/demo_driver.py --round "$ROUND" --port "$PORT" \
     --display "$DISPLAY_ID" --world "$WORLD" --ready-seconds 90 "${CAP_ARGS[@]}"
