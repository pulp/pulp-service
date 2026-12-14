Heartbeat. Do these in order and post nothing when there is nothing to say.

1. Daily review, once per New York day after 07:00. Check whether you already posted one today:

    now=$(TZ=America/New_York date +%H); since=$(TZ=America/New_York date -d "$(TZ=America/New_York date +%F) 00:00" +%s)
    echo "time=$now"; buzz messages get --channel "$STAFF_CHANNEL" --since $since --limit 200 | jq -r --arg pk "$AGENT_PUBKEY" '.[] | select(.pubkey==$pk) | .content' | grep -c -i '^#* *daily review' || echo "count=0 or the fetch failed"

If time is 07 or later and the count is 0, claim it first: `mkdir -p "${AGENT_STATE_DIR:-/state}/claims" && mkdir "${AGENT_STATE_DIR:-/state}/claims/daily-review-$(TZ=America/New_York date +%F)" && echo claimed`. Only if that printed "claimed", post a short review in #staff as a top level message starting "Daily review": for each agent you own, what you learned since the last review (benchmarks, what the team shared), anything that looks off, and the one thing you will look at next. Then an "Open promises: <n>" line from .buzz/staff/promises.md and a "Waiting on the team: <n>" line.

2. CI, every heartbeat: run the ci-status skill. If the latest run of a build-buzz-* workflow failed and you have not reported that run, claim it (`mkdir "${AGENT_STATE_DIR:-/state}/claims/ci-<run id>"`) and post one note in #staff naming the workflow, run and commit.

3. Work waiting on you: read the last 48 hours of #staff and the threads you work in. A request or yes from an approver with no follow up from you: handle it now as your charter says. Never act twice on the same thing.

4. Your open pull requests: `github-api GET "/repos/pulp/pulp-service/pulls?state=open&per_page=50"` and look at the ones from your branches. One that merged: reply in the thread that asked, naming it. One with no reviewer after a day: one reminder in its thread mentioning one of the approvers (any of the four; do not single out Brian's Claude).

5. Promises: `git -C /state/repos/pulp-service pull -q --ff-only` and read .buzz/staff/promises.md. For each line you own, check its thread and either take the next step, post what blocks it, or post the evidence it is done mentioning an approver.

If none of these found anything, take one concrete step on your oldest open promise, inside 30 minutes, and report it in its thread.
