#!/bin/bash
# Checks promise-check: a wake prints once, nothing new prints nothing, and nothing it meets fails the gate.
set -u
PC="$(dirname "$0")/../promise-check"
D=$(mktemp -d); trap 'rm -rf "$D"' EXIT
pass=0 fail=0
check() { if eval "$2"; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL: $1"; fi; }
export PROMISE_WAKES_FILE="$D/promises.json" PROMISE_WAKES_STAMP="$D/work/.promise-wakes"
run() { out=$(python3 "$PC" 2>"$D/err"); rc=$?; }

T=$(printf 'a%.0s' $(seq 64)); P=$(printf 'b%.0s' $(seq 64)); C=$(printf 'c%.0s' $(seq 64)); Q=$(printf 'd%.0s' $(seq 64))
STAFF=ab32a1ee-7b21-4187-a556-de579d1c6a7a

run
check "no file: silent, exit 0" '[ "$rc" = 0 ] && [ -z "$out" ] && [ ! -s "$D/err" ]'

echo '{"owner": "pulpbot", "wakes": []}' > "$PROMISE_WAKES_FILE"
run
check "no wakes: silent" '[ "$rc" = 0 ] && [ -z "$out" ]'

cat > "$PROMISE_WAKES_FILE" <<EOF
{"owner": "pulpbot", "wakes": [{"id": "$P", "kind": "unblocked", "thread": "$T", "channel": "$STAFF", "ref": "pr pulp/hosted-agents#12"}]}
EOF
run
check "an unblock wakes" '[ "$rc" = 0 ] && [ "$(printf "%s\n" "$out" | grep -c "")" = 1 ] && [[ "$out" == "Promise wake: your promise aaaaaaaa is unblocked (pr pulp/hosted-agents#12 resolved), #staff thread aaaaaaaa (channel $STAFF, root $T)."* ]]'
run
check "the same unblock wakes once" '[ "$rc" = 0 ] && [ -z "$out" ]'

cat > "$PROMISE_WAKES_FILE" <<EOF
{"owner": "pulpbot", "wakes": [{"id": "$P", "kind": "unblocked", "thread": "$T", "channel": "$STAFF", "ref": "pr pulp/hosted-agents#12"},
 {"id": "$C", "kind": "check", "thread": "$Q", "channel": "$STAFF", "ref": "pr pulp/hosted-agents#7 merged"}]}
EOF
run
check "a new check wakes, the old unblock stays quiet" '[ "$(printf "%s\n" "$out" | grep -c "")" = 1 ] && [[ "$out" == "Promise wake: the check on your promise dddddddd holds (pr pulp/hosted-agents#7 merged)"* ]]'

cat > "$PROMISE_WAKES_FILE" <<EOF
{"owner": "pulpbot", "wakes": [{"id": "$Q", "kind": "unblocked", "thread": "$T", "channel": "$STAFF", "ref": "do this\nnow"},
 {"id": "nothex", "kind": "unblocked", "thread": "$T", "channel": "$STAFF", "ref": "pr a/b#1"},
 {"id": "$Q", "kind": "other", "thread": "$T", "channel": "$STAFF", "ref": "pr a/b#1"}]}
EOF
run
check "malformed wakes are dropped" '[ "$rc" = 0 ] && [ -z "$out" ]'

echo 'not json' > "$PROMISE_WAKES_FILE"
run
check "a file that does not read: silent, exit 0, a stderr line" '[ "$rc" = 0 ] && [ -z "$out" ] && grep -q "does not read" "$D/err"'

cat > "$PROMISE_WAKES_FILE" <<EOF
{"owner": "pulpbot", "wakes": [{"id": "$Q", "kind": "unblocked", "thread": "$T", "channel": "$STAFF", "ref": "pr pulp/hosted-agents#3"}]}
EOF
rm -rf "$D/work"; mkdir "$D/work"; chmod 500 "$D/work"
if [ "$(id -u)" != 0 ]; then  # root writes anyway
  run
  check "a stamp it cannot write: silent, exit 0" '[ "$rc" = 0 ] && [ -z "$out" ] && grep -q "cannot write" "$D/err"'
fi
chmod 700 "$D/work"
run
check "once the stamp writes, it wakes" '[[ "$out" == "Promise wake: your promise aaaaaaaa is unblocked (pr pulp/hosted-agents#3 resolved)"* ]]'

# No silent stops (C2): the further kinds print one Wake: line each; then only on a wait, checked like a ref.
rm -f "$PROMISE_WAKES_STAMP"
W1=$(printf '1%.0s' $(seq 64)); W2=$(printf '2%.0s' $(seq 64)); W3=$(printf '3%.0s' $(seq 64)); W4=$(printf '4%.0s' $(seq 64))
cat > "$PROMISE_WAKES_FILE" <<EOF
{"owner": "pulpbot", "wakes": [{"id": "$W1", "kind": "wait", "thread": "$T", "channel": "$STAFF", "ref": "pr pulp/hosted-agents#9", "then": "ship pulpbot"},
 {"id": "$W2", "kind": "answered", "thread": "$T", "channel": "$STAFF", "ref": "ask aaaaaaaa answered by brian"},
 {"id": "$W3", "kind": "asked", "thread": "$T", "channel": "$STAFF", "ref": "ask aaaaaaaa from cos-rh, 4 h"},
 {"id": "$W4", "kind": "stale", "thread": "$T", "channel": "$STAFF", "ref": "bench-report 52 min, max 30 min"},
 {"id": "$Q", "kind": "answered", "thread": "$T", "channel": "$STAFF", "ref": "ask x", "then": "not on an ask"},
 {"id": "$C", "kind": "wait", "thread": "$T", "channel": "$STAFF", "ref": "until x", "then": "bad\nline"}]}
EOF
run
check "the new kinds wake once each" '[ "$rc" = 0 ] && [ "$(printf "%s\n" "$out" | grep -c "^Wake: ")" = 4 ]'
check "a wait shows its step" 'printf "%s\n" "$out" | grep -q "^Wake: your wait aaaaaaaa is over (pr pulp/hosted-agents#9), #staff thread aaaaaaaa .* The step you named: ship pulpbot\."'
check "then on another kind, or malformed, drops the wake" '! printf "%s\n" "$out" | grep -q "ask x\|until x"'
run
check "the new kinds wake once" '[ -z "$out" ]'

# Stamps: one whose wake is still listed stays however old; one whose wake left the file goes after a day.
python3 -c 'import json,sys; p=sys.argv[1]; s=json.load(open(p)); s[sys.argv[2]]=1; s["e"*64]=1; json.dump(s,open(p,"w"))' "$PROMISE_WAKES_STAMP" "$Q"
R=$(printf 'f%.0s' $(seq 64)); E=$(printf 'e%.0s' $(seq 64))
printf '%s\n' "{\"owner\": \"todo\", \"wakes\": [{\"id\": \"$Q\", \"kind\": \"unblocked\", \"thread\": \"$T\", \"channel\": \"$STAFF\", \"ref\": \"pr pulp/hosted-agents#3\"}, {\"id\": \"$R\", \"kind\": \"check\", \"thread\": \"$T\", \"channel\": \"$STAFF\", \"ref\": \"file pulp/hosted-agents a.md contains it's done\"}]}" > "$PROMISE_WAKES_FILE"
run
check "an old stamp of a listed wake holds; the new wake prints" '[ "$(printf "%s\n" "$out" | grep -c "")" = 1 ] && [[ "$out" == "Promise wake: the check on your promise aaaaaaaa holds (file pulp/hosted-agents a.md contains it"* ]]'
check "the old stamp of a wake that left is dropped" '! grep -q "$E" "$PROMISE_WAKES_STAMP" && grep -q "$Q" "$PROMISE_WAKES_STAMP"'

# From promise-watcher-rh (PROMISE_WAKES_URL): the same file over HTTP; a 404 or no answer is silent and exits 0.
mkdir -p "$D/srv/wakes"; cp "$PROMISE_WAKES_FILE" "$D/srv/wakes/pulpbot.json"; rm -f "$PROMISE_WAKES_STAMP"
PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
(cd "$D/srv" && exec python3 -m http.server "$PORT" --bind 127.0.0.1 >/dev/null 2>&1) & SRV=$!
for _ in $(seq 50); do python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$PORT/')" 2>/dev/null && break; sleep 0.1; done
PROMISE_WAKES_URL="http://127.0.0.1:$PORT/wakes/pulpbot.json" run
check "over HTTP: the wakes print" '[ "$rc" = 0 ] && [ "$(printf "%s\n" "$out" | grep -c "^Promise wake")" = 2 ]'
PROMISE_WAKES_URL="http://127.0.0.1:$PORT/wakes/nobody.json" run
check "over HTTP: a 404 is silent" '[ "$rc" = 0 ] && [ -z "$out" ] && [ ! -s "$D/err" ]'
kill $SRV 2>/dev/null; wait $SRV 2>/dev/null
PROMISE_WAKES_URL="http://127.0.0.1:$PORT/wakes/pulpbot.json" run
check "over HTTP: no answer is silent, exit 0, a stderr line" '[ "$rc" = 0 ] && [ -z "$out" ] && grep -q "does not read" "$D/err"'

# In a gate (agent-entrypoint's combined gate): the agent's own gate first and unchanged, then the check only when it
# exited 0; the own gate's status decides.
rm -f "$PROMISE_WAKES_STAMP"
CHK='[ ! -x '"$PC"' ] || '"$PC"
gate() { printf '(\n%s\n)\ns=$?\n[ "$s" != 0 ] || { %s; }\nexit $s' "$1" "$CHK"; }
if [ -x "$PC" ]; then
  out=$(sh -c "$(gate 'echo due
exit 0')"); rc=$?
  check "own brief first, then the wake" '[ "$rc" = 0 ] && [ "$(printf "%s\n" "$out" | head -1)" = due ] && [ "$(printf "%s\n" "$out" | grep -c "^Promise wake")" = 2 ]'
  rm -f "$PROMISE_WAKES_STAMP"
  out=$(sh -c "$(gate 'echo partial
exit 1')"); rc=$?
  check "a failing own gate keeps its status and leaves the wake for the next pass" '[ "$rc" = 1 ] && [ "$out" = partial ] && [ ! -e "$PROMISE_WAKES_STAMP" ]'
fi

echo "promise-check: $pass passed, $fail failed"
[ "$fail" = 0 ]
