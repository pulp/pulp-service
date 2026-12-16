#!/bin/bash
# Checks ask and wait-for (RH copies of Personal's, no silent stops): the posts they compose, the explicit mention, and
# that a bad ref or a send that fails never counts as made.
set -u
ASK="$(dirname "$0")/../ask"; WF="$(dirname "$0")/../wait-for"
D=$(mktemp -d); trap 'rm -rf "$D"' EXIT
pass=0 fail=0
check() { if eval "$2"; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL: $1"; fi; }
COS=6a14bf7b3d7259f77e5b40a4817a084b11002f54e585eda431c4befa5d150c0d
DENNIS=643fc9b6baf936feaa6b8dc3951948de4fb3bc16eef0ec08b5f00b11db84d710
AGENT=$(printf 'b%.0s' $(seq 64))
CH=07c55687-9d14-4606-a4fe-b885b4e47069; ROOT=$(printf 'a%.0s' $(seq 64)); EV=$(printf 'e%.0s' $(seq 64))
SHA=$(printf 'c%.0s' $(seq 40))
mkdir "$D/bin"; cat > "$D/bin/buzz" <<'FAKE'
#!/bin/bash
printf '%s\n' "$@" > "$FAKE_DIR/args"; cat > "$FAKE_DIR/stdin"; printf '%s\n' "$FAKE_RESULT"; exit "${FAKE_RC:-0}"
FAKE
chmod 755 "$D/bin/buzz"; export PATH="$D/bin:$PATH" FAKE_DIR="$D"
ask() { out=$(printf '%b' "$1" | python3 "$ASK" "${@:2}" 2>"$D/err"); rc=$?; }
wf() { rm -f "$D/stdin"; out=$(python3 "$WF" "$@" </dev/null 2>"$D/err"); rc=$?; }
res() { printf '{"accepted":true,"event_id":"%s","mention_pubkeys":[%s]}' "$EV" "${1:+\"$1\"}"; }

export FAKE_RESULT="$(res $COS)"
ask 'Bench PulpBot again?\nIt has 12 items.\n' --to cos-rh --channel $CH --reply-to $ROOT
check "ask the CoS: exit 0, prints the event" '[ "$rc" = 0 ] && [[ "$out" == "ask: asked cos-rh in $EV"* ]]'
check "ask: first line" '[ "$(head -1 "$D/stdin")" = "@cos-rh Waiting on cos-rh: Bench PulpBot again?" ]'
check "ask: detail after a blank line, mention and thread" '[ "$(sed -n 3p "$D/stdin")" = "It has 12 items." ] && grep -qx "$COS" "$D/args" && grep -qx "$ROOT" "$D/args"'

export FAKE_RESULT="$(res)"
ask 'Ship it?\nThe bench is green.\n' --to brian --channel $CH --reply-to $ROOT
check "ask Brian: exit 0" '[ "$rc" = 0 ] && [[ "$out" == "ask: asked Brian in #staff, unmentioned"* ]]'
check "ask Brian: top level in RH #staff, linking the thread" '[ "$(head -2 "$D/stdin")" = "$(printf "Waiting on Brian: Ship it?\nfor: $CH/$ROOT")" ] && [ "$(sed -n 4p "$D/stdin")" = "The bench is green." ] && grep -qx ab32a1ee-7b21-4187-a556-de579d1c6a7a "$D/args" && ! grep -qx -- "--reply-to" "$D/args"'
check "ask Brian: never a mention" '! grep -qx -- "--mention" "$D/args" && ! grep -q "763c8708" "$D/args" && ! grep -q "@Brian" "$D/stdin"'
export FAKE_RESULT="$(res 763c87084f3b5afb6c422411601d135c57545bdc14a8d46499c1130c1b5735c1)"
ask 'Ship it?\n' --to brian --channel $CH --reply-to $ROOT
check "ask Brian: a recorded mention fails" '[ "$rc" = 1 ] && [[ "$out" == *"must not carry"* ]]'

export FAKE_RESULT="$(res $DENNIS)"
ask 'Which release?\n' --to dkliban --channel $CH --reply-to $ROOT
check "ask Dennis" '[ "$rc" = 0 ] && [ "$(cat "$D/stdin")" = "@Dennis Waiting on Dennis: Which release?" ] && grep -qx "$DENNIS" "$D/args"'

export FAKE_RESULT="$(res $AGENT)"
ask 'Is the list current?\n' --to-key $AGENT --to-name PulpBot --channel $CH --reply-to $ROOT
check "ask an agent by key and name" '[ "$rc" = 0 ] && [ "$(cat "$D/stdin")" = "@PulpBot Waiting on PulpBot: Is the list current?" ] && grep -qx "$AGENT" "$D/args"'

export FAKE_RESULT="$(res)"
ask 'Is it?\n' --to cos-rh --channel $CH --reply-to $ROOT
check "ask: posted without the mention fails" '[ "$rc" = 1 ] && [[ "$out" == *"does not mention cos-rh"* ]]'
export FAKE_RESULT="$(res $COS)" FAKE_RC=3
ask 'Is it?\n' --to cos-rh --channel $CH --reply-to $ROOT
check "ask: buzz fails, exit 1" '[ "$rc" = 1 ]'
unset FAKE_RC
rm -f "$D/stdin"
for bad in "--to bob" "--to cos" "--to cos-rh --to-key $AGENT --to-name X" "--to-key $COS --to-name CoS" "--to-key $AGENT --to-name Pulp:Bot" "--to brian --goal home/x"; do
  ask 'Is it?\n' $bad --channel $CH --reply-to $ROOT
  check "ask usage: $bad" '[ "$rc" = 2 ] && [ ! -e "$D/stdin" ]'
done
ask 'Waiting on cos-rh: x\n' --to cos-rh --channel $CH --reply-to $ROOT
check "ask: no Waiting on prefix of its own" '[ "$rc" = 2 ]'

export FAKE_RESULT="$(res)"
wf --channel $CH --for "pr pulp/hosted-agents#12" --then "ship pulpbot" --about "$CH/$ROOT"
check "wait-for: exit 0, top level, the watcher's shape" '[ "$rc" = 0 ] && [[ "$out" == "wait-for: registered $EV"* ]] && ! grep -qx -- "--reply-to" "$D/args" && [ "$(head -1 "$D/stdin")" = "wait: pr pulp/hosted-agents#12 | then: ship pulpbot" ] && [ "$(sed -n 2p "$D/stdin")" = "for: $CH/$ROOT" ]'
for ref in "ci pulp/hosted-agents $SHA" "until 2026-12-02T09:00Z" "ask $EV" "file pulp/hosted-agents .buzz/config/a.yaml contains x: 1" "promise abcdef12"; do
  wf --channel $CH --for "$ref" --then "go on"
  check "wait-for ref: $ref" '[ "$rc" = 0 ] && [ "$(head -1 "$D/stdin")" = "wait: $ref | then: go on" ]'
done
for bad in "--for when-ready --then x" "--for until-tomorrow --then x" "--then x" "--for pr a/b#1 --then a|b" \
           "--for pr a/b#1 --then  " "--for file a/b x contains y --then x" "--for decision a/b --then x" "--for file bmbouter/agents x contains y --then x" "--for pr a/b#1 --then x --about nope"; do
  wf --channel $CH $bad
  check "wait-for usage: $bad" '[ "$rc" = 2 ] && [ ! -e "$D/stdin" ]'
done
wf --channel nope --for "pr a/b#1" --then x
check "wait-for: bad channel" '[ "$rc" = 2 ]'
export FAKE_RESULT='{"accepted":false}'
wf --channel $CH --for "pr a/b#1" --then x
check "wait-for: refused send, exit 1" '[ "$rc" = 1 ] && [[ "$out" == *"send failed"* ]]'

echo "ask, wait-for: $pass passed, $fail failed"
[ "$fail" = 0 ]
