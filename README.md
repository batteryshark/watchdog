# Watchdog

<img src="assets/watchdog-mark.png" alt="Watchdog mascot, an orange dog wearing a stopwatch on its collar" width="160">

Walk away from your agents. Watchdog gives every run in OpenChamber a generous limit by itself, stops a
runaway with all its helpers, and sends you a message when it stops one, or one goes quiet or breaks off.

## Run it

Use Linux and Python 3.10+, on the machine or in the container where OpenChamber runs. Watchdog reaches the
agents through OpenChamber, so it works with the OpenCode inside it. Nothing else to install.

```sh
export WATCHDOG_SERVER=http://127.0.0.1:3000             # the default
export OPENCHAMBER_UI_PASSWORD_FILE=/path/to/password    # if OpenChamber asks for one
python3 watch.py serve --timeout 48h --tokens 125000000 --cached 5000000000 \
  --worker-tokens 25000000 --worker-cached 2500000000 --quiet 30m --space /tmp --data ~ --backup 26h
```

Give at least one limit. Choose them well above your longest good run: they are for catching runaways.

- `--timeout 24h` counts wall time. Use `s`, `m` or `h`.
- `--tokens` counts new input + visible output + reasoning. What goes into the cache is new input. `--cached` counts cache reads.
- `--worker-tokens` and `--worker-cached` stop only the helper that reaches them. The rest of the run carries on.
- `--quiet 30m` sends a message when a working run shows nothing for that long. It stops nothing.
- `--space /tmp` looks after the folder where agents put temporary files, because one agent can fill it for all. At 15% left
  it sends a message and asks the agents at work to clear up their own. It deletes what hasn't changed for a week.
- `--data ~` watches the disk that holds the work itself. It deletes nothing there. Like the message for `--space`, this one
  comes once, again at 5% left, and afresh once there has been more than 20%.
- `--backup 26h` sends a message when a backup failed, or the last one is older than that. Watchdog makes none itself: whatever
  does writes `ok`, or what went wrong, to the file `backup` beside Watchdog's own. A late one gets an hour to catch up,
  for a machine that was off. Before the first note there is nothing to miss.

```sh
python3 watch.py status        # when it last looked, and each run's title and use
python3 watch.py try ses_ID    # prove that stopping works, on a session you can spare
```

## What a run is

One unbroken stretch of work: a session with everything it started, until all of them have rested for 15 minutes.
Nobody signs up, and no run is exempt.

The limits count from the owner's last message, so a conversation he takes part in is never cut off. A stopped run
stays stopped until he writes to it, and then starts fresh. Messages from other agents and from schedules don't
count. Write to the lead: a message inside a helper's own conversation doesn't count either.

## Messages

They go to [Nod](https://github.com/batteryshark/nod) as cards, and wait on disk until Nod has taken them:

```sh
export NOD_SERVER=https://nod.example          # without it, messages go to the log
export NOD_TOKEN_FILE=/path/to/sender-token    # a sender made on Nod's admin page
export WATCHDOG_LINK=openchamber://session/    # optional: opens the run in the OpenChamber app; its ID goes on the end
```

**Goes on after a restart.** Whatever the options, work that a restart of OpenChamber cut off is set going again within
two looks, and its agent is told which helpers were cut off with it. What a limit or you stopped stays stopped. Work that
is cut off again after three such starts within an hour stays down, and you get a message.

**Broke off.** You also get a message when work ends on an error.

## What it can't do

- After a restart, it doesn't notice a command that ran in the background of a conversation that was resting. That command is
  gone, and its agent isn't told.
- It looks every 15 seconds, so a run can go somewhat over its limit, and a helper that lives shorter can be missed. Work that
  began since the last look before a restart isn't set going again.
- If it can't look, it stops nothing and tries again. When it isn't running, nothing is limited: watch the time in `status`.
- It stops agents, not the commands they left in the background, nor model calls made outside OpenChamber.
- Keep its files in `${XDG_STATE_HOME:-~/.local/state}/watchdog/` where agents can't write, or one could undo its own limit.

## Reading the code

Start with `serve()` in [watch.py](watch.py). [every_run.py](every_run.py) counts, decides and stops;
[space.py](space.py) watches the disks and clears temporary files; [backup.py](backup.py) reads how the last backup went;
[nod.py](nod.py) sends the messages. [opencode_api.py](opencode_api.py) signs in to OpenChamber, and [run_state.py](run_state.py) saves the file.

Offline tests: `python3 -B -m unittest -q`.
