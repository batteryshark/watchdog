# Watchdog

<img src="assets/watchdog-mark.png" alt="Watchdog mascot, an orange dog wearing a stopwatch on its collar" width="160">

Leave an OpenCode run unattended with a shared time or token budget for its
lead and workers. The first limit reached stops that run. Other sessions
remain free to work.

## Run it

Use Linux, Python 3.10+ and the OpenCode V2 CLI connected to the same server
as the lead. From this checkout, keep this running in a terminal:

```sh
python3 watch.py serve --interval 15
```

In a second terminal, use the same account, environment and checkout. Replace
the example IDs. Keep the lead and all existing assigned workers idle until
registration succeeds. Use dedicated sessions for the whole run.

```sh
python3 watch.py register ses_LEAD ses_WORKER --timeout 30m --tokens 100000 --cached 2000000
python3 watch.py status
```

Workers are optional. Supply any one limit or combine them:

- `--timeout 1h` counts wall time from registration, including restarts. Use `s`, `m` or `h`.
- `--tokens 100000` counts uncached input + visible output + reasoning.
- `--cached 2000000` counts cache reads. Cache writes are separate and excluded.

```sh
python3 watch.py stop ses_LEAD        # latch and interrupt now
python3 watch.py rearm ses_LEAD       # same members and limits, fresh budget
python3 watch.py unregister ses_LEAD  # release supervision without stopping work
```

While latched, every pass repeats interrupts, including for new children.
Rearm only when quiet; resume work yourself. To change limits or assignments,
unregister and register again. Ctrl-C exits the service; saved runs remain.
`status` shows saved state, not a service heartbeat. State lives under
`${XDG_STATE_HOME:-~/.local/state}/watchdog/`. Set `OPENCODE_BIN` if needed.

## What it covers

One pass pages OpenCode session metadata for all runs. No registrations means
no requests. Only listed IDs and their **new** descendants count. Watchdog
follows `parentID` and local OpenChamber `operator-child` (ownWork) links.
Existing IDs start at their current counters; new children start at zero.
Local Inference directories (`local-inference` or `Local Inference`) are
excluded, including on the individual metadata check before each interrupt.
Keep sessions in place; OpenCode has no atomic check-location-and-stop call.

Missing members, bad or decreasing counters, interrupted checks and failed
list requests latch a stop. A malformed metadata object can stop every run
that can't rule out a new child. Watchdog saves the latch before issuing
scoped `POST /api/session/{id}/interrupt` calls. If OpenCode is down, it
retries when reachable. Inspect service errors before rearming.

If saving the counts fails, Watchdog tries once to save a stop instead.
`stop persistence unconfirmed` means neither save completed cleanly.
Watchdog still tries to interrupt the run. Check `status` before relying
on the stop.

**Polling can overshoot.** Each pass takes time, then sleeps for the interval.
Concurrent or unfinished calls, delayed counts, outages and downtime have no
fixed overshoot bound. A lost state file, failed storage or invisible children
can defeat supervision. Only executions owned by this server can be interrupted;
detached processes and other machines are outside its reach.

## Reading the code

Start with `serve()` in [watch.py](watch.py). It calls `check()` once per
pass. `begin_check()` picks who to stop before paging. `apply_snapshot()`
finds new workers and checks the limits. Follow each `save()` in `check()`
to the next `interrupt()`. [run_state.py](run_state.py) handles locking and
writes. [opencode_api.py](opencode_api.py) runs the CLI and reads session metadata.

Offline tests: `python3 -B -m unittest -q`.
