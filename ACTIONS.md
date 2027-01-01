# Watchdog Automatic Actions & Alerts

Every automatic intervention and Nod alert performed by Watchdog . Add a row here whenever Watchdog gains a new rule or action, and delete the row if the rule is retired.

| Trigger | Scope | Automatic Intervention | Nod Alert | Source |
| --- | --- | --- | --- | --- |
| **Runaway run** (time > `48h`, new tokens > `125M`, or cached > `5B` since the owner's last message) | Lead + all helpers | Interrupts every busy session in the run; keeps run stopped until the owner writes | `Stopped: “<title>”` | `every_run.py` (`judge`) |
| **Runaway helper** (new tokens > `25M` or cached > `2.5B`) | Single helper | Interrupts only that helper; lead & rest of run continue | `Stopped a helper of “<title>”` | `every_run.py` (`judge`) |
| **Quiet run** (busy with zero token progress for `30m`) | Run | None (does not stop) | `Quiet: “<title>”` | `every_run.py` (`judge`) |
| **Cut off by restart** (`busy > idle` on two consecutive looks) | Lead (+ notes cut-off helpers) | Sends synthetic `delivery=steer, resume=true` to continue (up to `3×/hr`) | None while ≤3×/hr; `Broke off: “<title>”` if loop hits 3×/hr | `every_run.py` (`broke_off`) |
| **Safety-filter refusal** (`outcome=failed` with `provider.content-filter` / refusal / safeguard block on any non-Mythos model) | Any lead or worker | Switches session to `--refusal-model` (`claude-agent/claude-mythos-5-2`) at the same effort via `POST /api/openchamber/sessions/:id/send`, resumes (deduped by refused message ID; never loops on Mythos) | `Switched to Mythos: “<title>”` on success; `Refusal handoff failed: “<title>”` on failure | `every_run.py` (`handoff_refusals`) |
| **Unhandled run failure** (`outcome=failed` on lead, not handled as a refusal) | Lead | None | `Broke off: “<title>”` with error snippet | `every_run.py` (`broke_off`) |
| **Low `/tmp` space** (`< 15%` free on `--space`) | Copy | Deletes files untouched for 7+ days; asks busy agents to clean up their own big folders | Low-space warning naming biggest folders | `space.py` (`look`) |
| **Low data disk space** (`< 15%` and `< 5%` free on `--data`) | Copy | None (deletes nothing) | Low data-disk warning at 15% and 5% | `space.py` (`look_at_data`) |
| **Missed or failed daily backup** (`backup` file ≠ `ok` or older than `26h`) | Copy | None | Backup failure / overdue alert | `backup.py` (`look`) |
