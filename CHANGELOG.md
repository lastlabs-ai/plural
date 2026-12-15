# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.42.0] - 2026-12-15

### Added

- `network: open` with a deny list: the open internet, minus the hosts you name. Write it as `network: {mode: open, deny: [...]}`, or `denied_hosts`. `network: {mode: allowlist, allow: [...]}` is the same as `allowlist` with `allowed_hosts`, and existing forms and Environment hashes are unchanged. Entries are hosts, which match their subdomains, wildcards, addresses, ranges, or `model_providers`, every model provider host Plural knows.
- On Daytona, Plural enforces a deny list in the sandbox: iptables rules send the Agent's user's web traffic through a proxy that refuses denied hosts by TLS server name or HTTP `Host`, without decrypting it, and refuse its other ports except DNS. The App host's user is untouched. A hostname deny list is best effort; the real guard is that provider keys never reach the Agent. Detached runs enforce it the same way inside their sandbox, for every Environment's list, and reinstall it after the sandbox restarts; `plural.sandbox.network.install_open_network` is the same install for a runner that starts the Agent itself. The `local` Runtime on your machine, Docker and External Agents refuse a deny list. Harness setup runs as root, before any key reaches the sandbox, so it is never filtered. Plural's sandbox image includes iptables.
- **Verified (open network)**: a Trial on an open network is Verified when its deny list includes `model_providers` and was enforced, no provider key reached the Agent, every model call went through the gateway, the provider passed the new open-network conformance probes (NET-4, NET-5), the App host's report was signed, and everything Verified already needs held. Published Benchmarks count it. An open-network Trial short of any of these is Not verified, never plain Verified.
- A live Benchmark can require `live: {network: allowlist}`, which refuses any Task on an open or public network.
- Volumes, version 1: an Agent's persistent `/memory` folder, stored as content-addressed blobs plus one manifest per version. A version's id is the SHA-256 of its manifest, and each version names its parent. Read *Live Benchmarks*.
- `volume: true` on an Agent gives it a Volume. An Agent without it keeps its version hash. An External Agent refuses it.
- `plural.volumes.VolumeSnapshotter`, run on Plural's side and never as the Agent's OS user. `start(version)` downloads a version into the folder, caching blobs by hash, and gives the files to the Agent's OS user. `end(execution_id=..., source=...)` saves the folder as the next version and returns a `VolumeSave` with a diff summary. It never follows a symbolic link. A save over the size cap (1 GiB by default) is refused, and the previous version stays current.
- Before a version is saved, each new or changed file is checked for secrets: the run's credential and secret values, and common key formats. A file that holds one is left out, listed in `VolumeSave.skipped` with the kind of secret, never the value. The check is `plural.secret_scan.find_secrets`.
- `LocalVolumeStore` keeps versions in a folder, for offline runs and tests. `HostedVolumeStore` keeps them in the hosted project.
- `plural.volumes.version_event` and `emit_version` build the live stream's `version` event from a `VolumeSave`.
- With a Volume mounted, the native Harness's file tools reach `/memory` beside the workspace. In an Environment with Apps, `read_file`, `write_file` and `list_files` are offered for `/memory` only.
- A Trial execution whose Agent has a Volume records `volume_in` and `volume_out`.
- `harness: self`, a built-in loop the Agent keeps in its Volume at `/memory/harness/harness.py` and may rewrite. It needs `volume: true`. Until the Agent writes its own, it runs Plural's seed loop, `plural.harness.seed.SeedHarness`. The seed reads the Agent's notes and latest journal entries, uses file tools on the workspace and `/memory`, keeps a long session in context with the Agent's `context` policy, and writes a short journal entry to `/memory/journal/` at the end of each segment. A `harness: self` Agent may call its own model with `endpoint:`. In a resumed live segment, the seed tells the model how long it was paused; its journal entries are named for when the segment started on the run's clock (`PLURAL_SEGMENT_STARTED_AT`), and a spent budget ends the segment with `budget_exhausted`. Read *Live Benchmarks*.
- The seed's `reload_harness` tool checks a new loop and ends the segment with the new stop reason `harness_reload`.
- A new loop is checked in a separate process before it runs. One that fails the check, or raises in its first model calls, is marked bad. Plural falls back to the last loop that worked, then the seed, and emits a `harness_fallback` event.
- Each change to `/memory/harness/` saves a Volume version with the source `harness_changed`. A Trial execution records `harness_source`: `seed` or `volume@<version>`.
- `TrialRunner.request_segment_end(reason)` asks running Harnesses to stop, through the file named in `PLURAL_SEGMENT_END_FILE`, and stops them after a grace period. The native loop and the seed stop with the new stop reason `segment_ended`. A custom Harness reads the request with `environment.segment_ending()`.
- `plural.budget`: `Budget`, with `line()` (`Budget: $1.82 of $5.00 used today.`), and `BudgetExhausted`, raised when the gateway refuses a call with HTTP 402 `budget_exhausted`. Read *Know what you spend* in *Live Benchmarks*.
- `HarnessAgent.complete()` returns the call's `cost_usd` and the Agent's `budget`. `HarnessAgent.budget()` reads it from `GET /v1/budget`. `HarnessAgent.child(name)` makes a sub-agent whose key, from `POST /v1/budget/child-keys`, draws on the Agent's budget.
- The built-in Harness starts each observation with the budget line when a limit applies, and ends the episode with the new stop reason `budget_exhausted` when the budget runs out. A Trial that ends that way without a score counts as an infrastructure error, never the Agent's failure. A class Harness that lets `BudgetExhausted` through ends the same way.
- With no gateway budget, `PLURAL_BUDGET_LIMIT_USD`, `PLURAL_BUDGET_SPENT_USD`, and `PLURAL_BUDGET_PRICES` set a budget counted in the Harness process, priced from each response or the model catalog.
- A tool kit tool can declare `cost_usd` per call. The built-in Harness records it on the step and counts it in the budget line; the gateway doesn't charge it yet.
- A run that records to the hosted platform sends model calls and actions while the episode runs, about once a second, not only when it ends. Each action is sent once the App host has recorded it. The events use the same keys as the final upload, which skips the ones already sent, so nothing is stored twice. Read *Live Benchmarks*.
- Each wall-clock point is sent as a `measurement` event: the metric, value, unit and time, or `ok: false` and the error when the point failed. A failed point now records its wall time as `at`.
- `status`, `version` and `harness_fallback` are new event kinds for live runs. `plural.execution.report.live_event()` builds any of the four, and `HostedTracker.emit()` sends one from any thread.
- `HostedTracker(events_per_second=...)` caps how many live events one run sends each second. The default is 20; the rest wait for the next second, and whatever is left goes up with the final upload.
- Live runs. `plural run --benchmark NAME --credential AGENT:NAME=HOSTED_NAME` starts a live Benchmark in the hosted project, which runs each session and stops between them. It refuses to start, naming each one, until every roster Agent has every credential bound. Read *Live Benchmarks*.
- `plural job pause|resume|stop JOB [--agent NAME]` steer a live run, and `plural job credentials JOB --credential ...` rebinds a credential from the Agent's next segment.
- `plural.live.run_offline()` plays a live Benchmark on this machine with a simulated clock (`SimClock`), on the loop the hosted run uses, including credits (`Wallet`) and owner actions (`OwnerAction`).
- `external_state = True` on an App: its state lives outside, so Plural refreshes it and never resets or restores it. Only a live Benchmark takes one.
- `schedule.calendar: XNYS` skips the exchange's holidays and honors its early closes; `live.credentials` names credentials every roster Agent must have bound.
- `plural validate` refuses a credential's value or a live binding written in any project file.
- `HostedTracker.emit_live()` sends a live event about a local execution, addressed to its hosted execution.
- `App.trial_key`: a stable, opaque key an App can tag its outside records with. In a live run it is the same for the run, roster entry and Task across every segment, restart and lost checkpoint; in any other Job it is drawn from the Job and Trial. It is set before `reset()` and `refresh()`, and the Agent sees it only if the App shows it. `run_offline` keeps its run's id in `run.json` in its state folder.
- `SimClock(hold_segments=True)` stands still while each segment starts and winds down, so the time a machine takes to start a sandbox never counts as market time.
- A live run gives each roster Agent an OS user of its own (`live-0`, `live-1`, ...). Only that user and the App host can enter its Trials' folders, mode 0710, and its Volume, at `/memory/<agent>`, is that user's alone, mode 0700. The open network's deny list covers every one of those users and is installed again at each sandbox start, before any segment. `SandboxProvider.isolate_agent()` and `TrialRunner(agent_user=...)` do this for a Trial; a sandbox that can't keep Agents apart fails the segment instead of sharing a user.
- A live run mounts each Agent's Volume for its segments and saves it at their end, with each `version` event on the live stream. `plural.live.volumes.SharedVolume` gives one Agent's Trials one folder and one line of versions: a segment that starts while another runs joins the folder instead of wiping it, and saves are taken one at a time.
- `plural.budget.catalog_prices(model)` gives `PLURAL_BUDGET_PRICES` from the model catalog. A live run sets it, with the day's limit and spend, for each Agent's Harness.
- A live run starts each Agent's Volume from the project's `memory/` folder: when the Volume has no version yet, the folder becomes its first. `plural.live.volumes.seed_volume` does this for a Volume of your own.
- `examples/live-trading/scripts/rehearse_offline.py` plays the arenas as live Benchmarks offline, with a scripted model, a simulated clock and an optional restart, and checks what a live run must show. A short run of it is a unit test; the full one runs nightly.
- `AppHost.set_wall(at, speed)`, and the App host's `wall` request, set the run's time and speed; a speed of 0 stands still, and wall-clock measurements wait.
- `examples/live-trading`, trading arenas on Alpaca paper accounts: an `alpaca` App with quotes, bars, news, orders, positions and the account; guardrails that refuse margin, short sales and oversized positions; `refresh()` reading the account into State; a `portfolio_usd` metric measured every minute and a `traded` gate; and live Benchmarks for two small models, each on the native loop and on its own loop (`harness: self`) with a Volume, that follow the `XNYS` calendar and refuse to start without every Agent's `ALPACA_KEY` bound. `arena` gives each Agent its own account. `arena-shared` puts several Agents and both Tasks on one account, each valued by a ledger built only from its own orders' fills, tagged by `client_order_id` and named from the Trial's `trial_key`, with partial fills, cancellations and Alpaca's wash-trade refusals handled. Both run offline on a seeded simulated market, the shared one in a locked file several processes share, and live on Alpaca's paper endpoint only, with the Agent's `ALPACA_KEY` credential.
- `examples/live-trading` runs its live Tasks on `alpaca-live`: the open internet on Daytona, with Alpaca's hosts and every model provider denied to the Agents, no time limit (`max_seconds: null`), and the account read from Alpaca at the start of every segment (`external_state`).

### Changed

- The seed's journal entries are named for the segment's start and the Task, `/memory/journal/<time>-<task>.md`, so an Agent's Trials, which share its Volume, keep their own entries.
- The native Harness treats a Task without `max_seconds` as open-ended, as a live Benchmark's Tasks are.
- A detached or live run's sandbox closes `/workspace/detached` (the run's log, the project and the Job's records) and its config folder to every user but the runner's, mode 0700, before it unpacks anything.
- One hosted credential may be bound to several roster Agents, as for a shared account; each Agent's binding serves all its Tasks.
- A live segment ended for a pause records that pause as why it ended, even when the pause is over by the time the segment has wound down.
- The hosted live runner runs as root in its sandbox, so it can make each Agent's user and mount its Volume.
- `SimClock(hold_segments=True)` now suits several Agents and Tasks at once. Each segment ends when the run's time is up, not after a count of real seconds, and every running segment's App host stops and starts with the clock.
- A live Agent resting after it stopped on its own is shown as paused with a detail that says so, instead of with no reason.
- CI splits the tests into four shards and the examples into three, balanced by `.test_durations`. The weekly *Test durations* workflow times them on CI's runners and uploads a fresh file, `scripts/update_test_durations.py` does the same locally, and `scripts/run_examples.py` takes `--shard i/n`. A PR that changes only docs or Markdown skips the tests, the examples and the re-score image, and runs just the tests that read the docs.

### Fixed

- A Job resumed by another process, such as a restarted live runner, is no longer refused as `lock_incompatible` because a set in its spec, such as a Harness's capabilities, was written in another order.
- A live run on the open internet records its deny list for the sandbox when it starts, so its Trials are no longer refused for a deny list the sandbox doesn't have.
- `PLURAL_BUDGET_LIMIT_USD`, `PLURAL_BUDGET_SPENT_USD` and `PLURAL_BUDGET_PRICES` reach the Harness; they were filtered out before it started.
- Stopping a live run ends every running segment of an Agent that plays several Tasks. Before, only the segment started last was told.
- On the market day after an Agent's budget ran out, it no longer starts with a pause of no length: it waits for the run's next word first.
- A live run's `version` events carry the run's time.
- Two `plural run`s started at once in one project no longer fail with "Directory not
  empty" while staging the same Environment or Harness package. Each stages into its own
  folder and renames it into place, and a copy already there with the same content wins.
  The cache of archived packages works the same way, and no longer repairs or removes a
  cached package another process may be reading.
- `plural validate` runs its probes on a project whose Verifiers declare only number checks, such as `examples/vending-sim`. The probes' internal Benchmark ranked on `score`, which such Tasks don't have, so it was refused before any probe ran. It now ranks on one of the number checks.
- Live runs work on Python 3.10. A heartbeat, a retry wait, or a segment's timer that ran out raised `asyncio.TimeoutError`, which Python 3.10 doesn't treat as the built-in `TimeoutError`, so the run crashed instead of carrying on. A gateway key or usage lookup that timed out on 3.10 raised instead of returning nothing.

## [0.41.0] - 2026-12-14

### Added

- A Benchmark can declare `live:` settings: a `roster` of Agents, a `schedule`, a `segment`, `budgets`, and `public_delay_minutes`. Plural validates them; nothing acts on them yet. A live Benchmark refuses held-out Tasks, a track or `--attempts` above 1, and a Task several Agents share. Read *Live Benchmarks*.
- A Task in a live Benchmark may set `limits.max_seconds` to `null`. Everywhere else `max_seconds` is required, and the default is still 600.
- `measure` can run on a wall-clock period: `every: {wall: 15m}` (`s`, `m` or `h`), stored as `wall_seconds`. The App host measures on that period whether or not the Agent acts, and each point records its wall time as `at`.
- `App.refresh()`, a new App hook: the App host calls it before each wall-clock measurement, so the App can read current facts into State. `refresh` is a reserved action name.

## [0.40.0] - 2026-12-11

### Added

- `network: open` with a deny list: the open internet, minus the hosts you name. Write it as `network: {mode: open, deny: [...]}`, or `denied_hosts`. `network: {mode: allowlist, allow: [...]}` is the same as `allowlist` with `allowed_hosts`, and existing forms and Environment hashes are unchanged. Entries are hosts, which match their subdomains, wildcards, addresses, ranges, or `model_providers`, every model provider host Plural knows.
- On Daytona, Plural enforces a deny list in the sandbox: iptables rules send the Agent's user's web traffic through a proxy that refuses denied hosts by TLS server name or HTTP `Host`, without decrypting it, and refuse its other ports except DNS. The App host's user is untouched. A hostname deny list is best effort; the real guard is that provider keys never reach the Agent. Detached runs enforce it the same way inside their sandbox, for every Environment's list, and reinstall it after the sandbox restarts; `plural.sandbox.network.install_open_network` is the same install for a runner that starts the Agent itself. The `local` Runtime on your machine, Docker and External Agents refuse a deny list. Harness setup runs as root, before any key reaches the sandbox, so it is never filtered. Plural's sandbox image includes iptables.
- **Verified (open network)**: a Trial on an open network is Verified when its deny list includes `model_providers` and was enforced, no provider key reached the Agent, every model call went through the gateway, the provider passed the new open-network conformance probes (NET-4, NET-5), the App host's report was signed, and everything Verified already needs held. Published Benchmarks count it. An open-network Trial short of any of these is Not verified, never plain Verified.
- A live Benchmark can require `live: {network: allowlist}`, which refuses any Task on an open or public network.
- Volumes, version 1: an Agent's persistent `/memory` folder, stored as content-addressed blobs plus one manifest per version. A version's id is the SHA-256 of its manifest, and each version names its parent. Read *Live Benchmarks*.
- `volume: true` on an Agent gives it a Volume. An Agent without it keeps its version hash. An External Agent refuses it.
- `plural.volumes.VolumeSnapshotter`, run on Plural's side and never as the Agent's OS user. `start(version)` downloads a version into the folder, caching blobs by hash, and gives the files to the Agent's OS user. `end(execution_id=..., source=...)` saves the folder as the next version and returns a `VolumeSave` with a diff summary. It never follows a symbolic link. A save over the size cap (1 GiB by default) is refused, and the previous version stays current.
- Before a version is saved, each new or changed file is checked for secrets: the run's credential and secret values, and common key formats. A file that holds one is left out, listed in `VolumeSave.skipped` with the kind of secret, never the value. The check is `plural.secret_scan.find_secrets`.
- `LocalVolumeStore` keeps versions in a folder, for offline runs and tests. `HostedVolumeStore` keeps them in the hosted project.
- `plural.volumes.version_event` and `emit_version` build the live stream's `version` event from a `VolumeSave`.
- With a Volume mounted, the native Harness's file tools reach `/memory` beside the workspace. In an Environment with Apps, `read_file`, `write_file` and `list_files` are offered for `/memory` only.
- A Trial execution whose Agent has a Volume records `volume_in` and `volume_out`.
- `harness: self`, a built-in loop the Agent keeps in its Volume at `/memory/harness/harness.py` and may rewrite. It needs `volume: true`. Until the Agent writes its own, it runs Plural's seed loop, `plural.harness.seed.SeedHarness`. The seed reads the Agent's notes and latest journal entries, uses file tools on the workspace and `/memory`, keeps a long session in context with the Agent's `context` policy, and writes a short journal entry to `/memory/journal/` at the end of each segment. A `harness: self` Agent may call its own model with `endpoint:`. In a resumed live segment, the seed tells the model how long it was paused; its journal entries are named for when the segment started on the run's clock (`PLURAL_SEGMENT_STARTED_AT`), and a spent budget ends the segment with `budget_exhausted`. Read *Live Benchmarks*.
- The seed's `reload_harness` tool checks a new loop and ends the segment with the new stop reason `harness_reload`.
- A new loop is checked in a separate process before it runs. One that fails the check, or raises in its first model calls, is marked bad. Plural falls back to the last loop that worked, then the seed, and emits a `harness_fallback` event.
- Each change to `/memory/harness/` saves a Volume version with the source `harness_changed`. A Trial execution records `harness_source`: `seed` or `volume@<version>`.
- `TrialRunner.request_segment_end(reason)` asks running Harnesses to stop, through the file named in `PLURAL_SEGMENT_END_FILE`, and stops them after a grace period. The native loop and the seed stop with the new stop reason `segment_ended`. A custom Harness reads the request with `environment.segment_ending()`.
- `plural.budget`: `Budget`, with `line()` (`Budget: $1.82 of $5.00 used today.`), and `BudgetExhausted`, raised when the gateway refuses a call with HTTP 402 `budget_exhausted`. Read *Know what you spend* in *Live Benchmarks*.
- `HarnessAgent.complete()` returns the call's `cost_usd` and the Agent's `budget`. `HarnessAgent.budget()` reads it from `GET /v1/budget`. `HarnessAgent.child(name)` makes a sub-agent whose key, from `POST /v1/budget/child-keys`, draws on the Agent's budget.
- The built-in Harness starts each observation with the budget line when a limit applies, and ends the episode with the new stop reason `budget_exhausted` when the budget runs out. A Trial that ends that way without a score counts as an infrastructure error, never the Agent's failure. A class Harness that lets `BudgetExhausted` through ends the same way.
- With no gateway budget, `PLURAL_BUDGET_LIMIT_USD`, `PLURAL_BUDGET_SPENT_USD`, and `PLURAL_BUDGET_PRICES` set a budget counted in the Harness process, priced from each response or the model catalog.
- A tool kit tool can declare `cost_usd` per call. The built-in Harness records it on the step and counts it in the budget line; the gateway doesn't charge it yet.
- A run that records to the hosted platform sends model calls and actions while the episode runs, about once a second, not only when it ends. Each action is sent once the App host has recorded it. The events use the same keys as the final upload, which skips the ones already sent, so nothing is stored twice. Read *Live Benchmarks*.
- Each wall-clock point is sent as a `measurement` event: the metric, value, unit and time, or `ok: false` and the error when the point failed. A failed point now records its wall time as `at`.
- `status`, `version` and `harness_fallback` are new event kinds for live runs. `plural.execution.report.live_event()` builds any of the four, and `HostedTracker.emit()` sends one from any thread.
- `HostedTracker(events_per_second=...)` caps how many live events one run sends each second. The default is 20; the rest wait for the next second, and whatever is left goes up with the final upload.
- Live runs. `plural run --benchmark NAME --credential AGENT:NAME=HOSTED_NAME` starts a live Benchmark in the hosted project, which runs each session and stops between them. It refuses to start, naming each one, until every roster Agent has every credential bound. Read *Live Benchmarks*.
- `plural job pause|resume|stop JOB [--agent NAME]` steer a live run, and `plural job credentials JOB --credential ...` rebinds a credential from the Agent's next segment.
- `plural.live.run_offline()` plays a live Benchmark on this machine with a simulated clock (`SimClock`), on the loop the hosted run uses, including credits (`Wallet`) and owner actions (`OwnerAction`).
- `external_state = True` on an App: its state lives outside, so Plural refreshes it and never resets or restores it. Only a live Benchmark takes one.
- `schedule.calendar: XNYS` skips the exchange's holidays and honors its early closes; `live.credentials` names credentials every roster Agent must have bound.
- `plural validate` refuses a credential's value or a live binding written in any project file.
- `HostedTracker.emit_live()` sends a live event about a local execution, addressed to its hosted execution.
- `App.trial_key`: a stable, opaque key an App can tag its outside records with. In a live run it is the same for the run, roster entry and Task across every segment, restart and lost checkpoint; in any other Job it is drawn from the Job and Trial. It is set before `reset()` and `refresh()`, and the Agent sees it only if the App shows it. `run_offline` keeps its run's id in `run.json` in its state folder.
- `SimClock(hold_segments=True)` stands still while each segment starts and winds down, so the time a machine takes to start a sandbox never counts as market time.
- A live run gives each roster Agent an OS user of its own (`live-0`, `live-1`, ...). Only that user and the App host can enter its Trials' folders, mode 0710, and its Volume, at `/memory/<agent>`, is that user's alone, mode 0700. The open network's deny list covers every one of those users and is installed again at each sandbox start, before any segment. `SandboxProvider.isolate_agent()` and `TrialRunner(agent_user=...)` do this for a Trial; a sandbox that can't keep Agents apart fails the segment instead of sharing a user.
- A live run mounts each Agent's Volume for its segments and saves it at their end, with each `version` event on the live stream. `plural.live.volumes.SharedVolume` gives one Agent's Trials one folder and one line of versions: a segment that starts while another runs joins the folder instead of wiping it, and saves are taken one at a time.
- `plural.budget.catalog_prices(model)` gives `PLURAL_BUDGET_PRICES` from the model catalog. A live run sets it, with the day's limit and spend, for each Agent's Harness.
- A live run starts each Agent's Volume from the project's `memory/` folder: when the Volume has no version yet, the folder becomes its first. `plural.live.volumes.seed_volume` does this for a Volume of your own.
- `examples/live-trading/scripts/rehearse_offline.py` plays the arenas as live Benchmarks offline, with a scripted model, a simulated clock and an optional restart, and checks what a live run must show. A short run of it is a unit test; the full one runs nightly.
- `AppHost.set_wall(at, speed)`, and the App host's `wall` request, set the run's time and speed; a speed of 0 stands still, and wall-clock measurements wait.
- `examples/live-trading`, trading arenas on Alpaca paper accounts: an `alpaca` App with quotes, bars, news, orders, positions and the account; guardrails that refuse margin, short sales and oversized positions; `refresh()` reading the account into State; a `portfolio_usd` metric measured every minute and a `traded` gate; and live Benchmarks for two small models, each on the native loop and on its own loop (`harness: self`) with a Volume, that follow the `XNYS` calendar and refuse to start without every Agent's `ALPACA_KEY` bound. `arena` gives each Agent its own account. `arena-shared` puts several Agents and both Tasks on one account, each valued by a ledger built only from its own orders' fills, tagged by `client_order_id` and named from the Trial's `trial_key`, with partial fills, cancellations and Alpaca's wash-trade refusals handled. Both run offline on a seeded simulated market, the shared one in a locked file several processes share, and live on Alpaca's paper endpoint only, with the Agent's `ALPACA_KEY` credential.
- `examples/live-trading` runs its live Tasks on `alpaca-live`: the open internet on Daytona, with Alpaca's hosts and every model provider denied to the Agents, no time limit (`max_seconds: null`), and the account read from Alpaca at the start of every segment (`external_state`).

### Changed

- The seed's journal entries are named for the segment's start and the Task, `/memory/journal/<time>-<task>.md`, so an Agent's Trials, which share its Volume, keep their own entries.
- The native Harness treats a Task without `max_seconds` as open-ended, as a live Benchmark's Tasks are.
- A detached or live run's sandbox closes `/workspace/detached` (the run's log, the project and the Job's records) and its config folder to every user but the runner's, mode 0700, before it unpacks anything.
- One hosted credential may be bound to several roster Agents, as for a shared account; each Agent's binding serves all its Tasks.
- A live segment ended for a pause records that pause as why it ended, even when the pause is over by the time the segment has wound down.
- The hosted live runner runs as root in its sandbox, so it can make each Agent's user and mount its Volume.
- `SimClock(hold_segments=True)` now suits several Agents and Tasks at once. Each segment ends when the run's time is up, not after a count of real seconds, and every running segment's App host stops and starts with the clock.
- A live Agent resting after it stopped on its own is shown as paused with a detail that says so, instead of with no reason.
- CI splits the tests into four shards and the examples into three, balanced by `.test_durations`. The weekly *Test durations* workflow times them on CI's runners and uploads a fresh file, `scripts/update_test_durations.py` does the same locally, and `scripts/run_examples.py` takes `--shard i/n`. A PR that changes only docs or Markdown skips the tests, the examples and the re-score image, and runs just the tests that read the docs.

### Fixed

- A Job resumed by another process, such as a restarted live runner, is no longer refused as `lock_incompatible` because a set in its spec, such as a Harness's capabilities, was written in another order.
- A live run on the open internet records its deny list for the sandbox when it starts, so its Trials are no longer refused for a deny list the sandbox doesn't have.
- `PLURAL_BUDGET_LIMIT_USD`, `PLURAL_BUDGET_SPENT_USD` and `PLURAL_BUDGET_PRICES` reach the Harness; they were filtered out before it started.
- Stopping a live run ends every running segment of an Agent that plays several Tasks. Before, only the segment started last was told.
- On the market day after an Agent's budget ran out, it no longer starts with a pause of no length: it waits for the run's next word first.
- A live run's `version` events carry the run's time.
- Two `plural run`s started at once in one project no longer fail with "Directory not
  empty" while staging the same Environment or Harness package. Each stages into its own
  folder and renames it into place, and a copy already there with the same content wins.
  The cache of archived packages works the same way, and no longer repairs or removes a
  cached package another process may be reading.
- `plural validate` runs its probes on a project whose Verifiers declare only number checks, such as `examples/vending-sim`. The probes' internal Benchmark ranked on `score`, which such Tasks don't have, so it was refused before any probe ran. It now ranks on one of the number checks.
- Live runs work on Python 3.10. A heartbeat, a retry wait, or a segment's timer that ran out raised `asyncio.TimeoutError`, which Python 3.10 doesn't treat as the built-in `TimeoutError`, so the run crashed instead of carrying on. A gateway key or usage lookup that timed out on 3.10 raised instead of returning nothing.

## [0.41.0] - 2026-12-14

### Added

- A Benchmark can declare `live:` settings: a `roster` of Agents, a `schedule`, a `segment`, `budgets`, and `public_delay_minutes`. Plural validates them; nothing acts on them yet. A live Benchmark refuses held-out Tasks, a track or `--attempts` above 1, and a Task several Agents share. Read *Live Benchmarks*.
- A Task in a live Benchmark may set `limits.max_seconds` to `null`. Everywhere else `max_seconds` is required, and the default is still 600.
- `measure` can run on a wall-clock period: `every: {wall: 15m}` (`s`, `m` or `h`), stored as `wall_seconds`. The App host measures on that period whether or not the Agent acts, and each point records its wall time as `at`.
- `App.refresh()`, a new App hook: the App host calls it before each wall-clock measurement, so the App can read current facts into State. `refresh` is a reserved action name.

## [0.40.0] - 2026-12-11

### Added

- *How Plural works*, a guide for anyone who must trust the numbers: each primitive, what happens in a run, what Verified means and the facts behind it, how the numbers are kept honest, Verifiers and judge calibration, diagnosis and fixes, and the Job report. A test checks that every command, field, and name it mentions exists.
- `docs/llms.txt` lists every docs page in the [llms.txt](https://llmstxt.org) format, and `docs/llms-full.txt` holds all of them as one plain-text file. `scripts/generate_llms.py` writes both, and CI checks they are current.
- `docs/STYLE.md`, the docs style guide, and `scripts/lint_docs.py`, which checks every nav page against it: sentence length, banned words, American spelling, and one word for one thing. CI fails on any error. The generated API and field references are reported but never fail it.
- `scripts/check_doc_examples.py` tests every example in the docs against the wheel that will be released: YAML is loaded and validated, Python runs, and every `plural` command is parsed, with validation and dry runs executed. Walkthrough pages, such as the Quickstart, run their shell blocks as written.
- `plural validate` checks the whole project in one command: every Environment, Verifier, Harness, Task, Agent and Benchmark, listing each one's problems, then runs each valid Task's reference and probe Agents. `--no-probes` checks the files only.
- A clock can count in weeks: `clock: {unit: week}`.
- `episode.usage.environment_cost_usd` gives a Verifier what the Environment's personas cost in model calls, apart from the Agent's `cost_usd`. It is `None` when no persona called a model.
- `episode.personas` gives a Verifier each persona's model, private instructions and calls. The Inspector reads them through its `personas` tool.
- `plural.apps.RESERVED_ACTION_NAMES` lists every name an `@action` can't take: the App hooks and methods, such as `observe`, `turn` and `step_info`.
- `plural job report` lists, under *Why it fails*, each seat whose Harness failed, with its Agent and the reason.

### Changed

- An `@action` named after an App hook or method, such as `observe`, `turn` or `step_info`, is refused when the App class is defined. It used to be accepted, replaced the seat's view, and showed the model the hook's docstring as the tool's description.
- The App host enforces `@action(timeout_seconds=...)` for every Harness, 30 seconds by default. An action that runs past it is stopped, the Agent gets an error saying so, and a Python App with `snapshot` and `restore` is put back as it was. **An action that needs longer than 30 seconds must now declare a longer `timeout_seconds`.** Only the native Harness used to stop waiting, and the action kept running.
- `environment.wait_for_turn()` gives up after 600 seconds and raises `TimeoutError`, naming the seats the episode waits for. Pass `timeout_seconds` to change it, or `None` to wait until the Harness's own limit.
- A seat whose Harness fails fails its Trial, with error code `HARNESS_FAILED` and a message naming each failed seat and why. The failed seat has no score, so it counts as its Agent's failure; the other seats keep theirs. A Trial with a timed-out seat used to read as succeeded. `plural run` prints each seat, and warns about each failed one.
- On the local Runtime, each seat's `HOME` and `TMPDIR` are mapped into the run's sandbox folder like the seat folders, so a party runs end to end on your machine.
- The local Runtime runs the App host and Plural's own commands with the Python that runs `plural`, so `plural run` and the do-nothing and echo probes of `plural benchmark validate` use the same interpreter even when another `python` comes first on `PATH`.
- A persona's instructions are recorded in `personas.jsonl`, which the hosted project files as State, never as the Agent's output. They never reach the Agent, its Harness, a published trace or a chat export.
- `plural benchmark validate`, `plural task validate` and `plural validate` no longer print a traceback when a Task's Verifier is a model judge. Signed out, those Tasks' probes are skipped with a warning that says to run `plural auth login`, and nothing is saved, so the next validate runs them. A key the gateway rejects stops the probes with the gateway's reason and the same advice. A probe Job folder that an earlier run left with another plan, such as one that crashed or ran while Docker was stopped, is cleared and the probe runs again, instead of failing with `lock_incompatible`.
- The Google adapter sends `seed` to Gemini. Anthropic and Bedrock have no seed, and the providers reference now says which hosts take `seed` and `response_format`.
- Every page in the docs nav is rewritten to the style guide: shorter sentences, one term for one thing, and examples that run. Integrity findings are now called integrity flags in the docs.
- `plural run --help` says that a run in a bound project you're signed in to is recorded by default. It said the run stayed local unless you passed `--record`.
- `plural verifier try` and `apply` print "totaling", in American spelling like the rest of the CLI.
- `plural task validate` and `plural benchmark validate` no longer crash when Docker isn't running. Their probes move an Environment that names no Runtime to this machine, by the same rule as `plural run`, and say so. The Trust line says the Trials would have isolation none. An Environment that names Docker still stops with "Start Docker".
- A local-Runtime Trial's Not verified reason now reads "ran on the local Runtime, under your own user account with no sandbox (use Docker to verify)". It said "ran with the local Runtime, as you".
- A code Verifier may return a plain mapping of check values, such as `{"price_correct": True}`, instead of a `VerifierOutput`. A command Verifier may write the same mapping as JSON to its result file.
- Evidence is optional for code Verifiers: `evidence_required` now defaults to `false`. Set `evidence_required: true` to keep failing a Trial whose result has no evidence. A judge Verifier still always needs evidence.
- Because `evidence_required` is part of a Verifier's content hash, a code Verifier that didn't set it gets a new hash, and a new revision on its next push. Revisions pushed before keep `evidence_required: true`.

## [0.39.0] - 2026-12-09

### Added

- `plural job report` reports pass^k for each Agent: the share of Tasks where every attempt reached the success threshold, with a failed attempt counting as a miss. When the Benchmark has `categories`, it also reports pass^k for each category, so you can see which kinds of Task an Agent handles reliably.
- `plural env init NAME --no-apps` creates an Environment with no Apps, for an Agent that only answers.
- A release check, `scripts/check_rescore_image.py`, fails when the re-score sandbox image lacks one of a release's runtime dependencies, and names it. CI runs it against the image the Dockerfile builds; publishing runs it against the published image before uploading to PyPI.

### Changed

- `plural run` records by default in a bound project when you're signed in; use `--no-record` to keep a run local.
- The guide *Connect an External Agent* is now the tutorial *Bring your own agent*: `plural init`, `plural agent init --external`, a run, and `plural job report`, then links to where to go next. `examples/bring-your-own-agent` proves the same path in CI, starting from `plural agent init --external`.
- `plural-agent.yaml` from `plural agent init --config` sets `tracing.production: false`, so a service traces Plural Jobs only and needs no Plural API key until you turn production tracing on.
- **External Agents can be Verified.** A new isolation value, `external`, counts as isolated: the agent runs as its own service, so the answer key, the State and the Verifiers never leave Plural's side. In a recorded run, each episode carries Plural's gateway and a key for that Trial alone, as `episode.gateway` (`episode.gateway.env()` gives `PLURAL_GATEWAY_URL` and `PLURAL_GATEWAY_KEY`). The key calls chat completions only, lasts at most 48 hours like a detached run's key, and is revoked when the Trial ends. An External Agent whose calls the gateway logged on that key has model calls `plural_gateway`, and can be attested and Verified. One that called its provider directly shows `Not verified: model calls went directly to your provider (route them through Plural's gateway to verify)`. The tutorial *Bring your own agent* adds this as an optional last step, and `examples/bring-your-own-agent` asks a model through the gateway in a recorded run. An External Agent's Trial with no Apps no longer says `the Apps never started` or `the App host didn't finish its report`.
- `plural agent init --external` no longer asks you to fill in `PLURAL-TODO` places it didn't write.

### Fixed

- The sandbox image installs `click`, a runtime dependency since 0.27, so the re-score can import Plural offline.

## [0.38.0] - 2026-12-08

### Added

- **Verified or Not verified.** Every Trial and Job shows one badge in the CLI, reports and the hosted UI. A Trial is Verified when its Agent ran isolated from the Apps (`sandbox` or `os_user`), its model calls went through Plural's gateway (`plural_gateway`), and pluralintel.com attested its record. Not verified always says why in plain words, with the fix: `Not verified: Docker isn't running (start Docker to verify)`, `Not verified: ran with your own OpenAI key (sign in with plural auth login to verify)`. A Job reads `Not verified: 2 of 3 Trials, …`. The three facts (isolation `sandbox`/`os_user`/`none`, model calls `plural_gateway`/`direct`, record `attested`/`unattested`) and their reasons are always in `--json`, the Trial record and exports. Nothing is blocked or ranked lower for being Not verified except publishing. `plural.trust` adds `verified`, `badge`, `why_not_verified`, `reasons_against`, `verification_counts` and `verification_text`.
- **The default path is Verified.** `plural auth login`, then `plural run` in a bound project with Docker running and nothing configured: the run is recorded and its Trials come out Verified. Only pluralintel.com attests a record: once a recorded Job finishes, it checks that every Trial was registered at the Job's start and before its first result, matches the episode's model calls against the gateway's chained per-Trial log (model, output, tokens), and re-runs the code Verifiers from their pushed packages with the Trial's own Plural version, in a sandbox with no network and no secrets. A planned Trial that never reported is `unreported`, and counted on the Job.
- `plural run` records by default in a project bound to the hosted platform you're signed in to; `--no-record` doesn't. A project with unfinished files isn't recorded automatically, and the run says so.
- `python -m plural.execution.rescore BUNDLE` re-runs code Verifiers on a stored Trial from their packages, and writes the checks and scores to `BUNDLE/rescored.json`. Replayed checks (`plural verifier try`) now see the Trial's recorded workspace.
- A published Benchmark result's manifest says how many of its Trials carry each fact's value (`labels`).
- **Docker by default.** New projects leave `runtime` unset, so an Environment runs in Docker with the App host as its own OS user. When Docker isn't running, `plural run` warns in one line and runs on this machine, Not verified (`Docker isn't running`); an Environment that names a Runtime in `environment.yaml`, or sets `isolation: required`, stops with instructions instead.

### Removed

- The trust tier (`verified`, `standard`, `unverified`) and `plural.trust.trust_tier`; use `trust_labels`, `TrustLabels`, and `publishable`.
- Trials no longer write `trajectory.json`, `atif-trajectory.json` or `trajectory.normalized.json`. `episode.jsonl` is the record; ATIF and the chat transcript are built from it when they are read (`plural.atif.files_atif`), and older uploads still display.
- Self-reported submissions to a published Benchmark. Every published result, yours or another project's, needs every Trial `sandbox`, `plural_gateway` and `attested`.

### Changed

- The README no longer says model calls must go through a pluralintel.com account: your own keys and local models are first-class, and their Trials are Not verified (`ran with your own OpenAI key`).
- `plural run`'s summary reads `pass rate 50% of judged Trials` instead of `pass rate 50% (passed every gate)`, and prints the Job's badge once.

## [0.37.0] - 2026-12-08

### Added

- **Tools return images.** An App action or a Harness tool may return image and file parts beside its text (`FileContent`, a list of them, or an `Observation` with `parts`; at most 16). They reach the model through the native loop, the MCP bridge for Claude Code and Codex, and the External Agent protocol. Traces, the journal, checkpoints and ATIF keep each part by hash; the bytes go to `blobs/<sha256>` in the Trial's artifacts. The native loop's `read_file` returns an image or PDF as a part.
- **The `pdf_viewer` tool kit:** `open`, `go_to_page`, `zoom`, `pan`, `search` and `screenshot` (a 1024 × 768 PNG) over a workspace PDF, rendered with pypdfium2 5.15.2 (in the `files` extra). A built-in Harness carries it with `toolkits: [pdf_viewer]`; Claude Code and Codex get it over MCP. The same view is the same image on every Linux Runtime.
- **`files: attach`, `pdf_as: images` and `dpi`** put the Task's files in the native loop's first message, PDF pages as images if asked. A file of a kind no model reads is left out and named, and `plural task validate` warns about it when the project attaches files. Only the native loop takes them; `claude-code` and `codex` refuse them.
- **`loop:` Harnesses.** A project `harness.yaml` may name a built-in loop with its options instead of a class. It is folded into each Agent that names it, and its options are part of that Agent's hash. `plural run --model M --harness viewer` names its Agent `<model>-viewer` in every run, detached or hosted.
- **The model × Harness grid.** `plural run` with several `--model` and `--harness` makes one Agent per pair in one Job, recorded hosted as each Agent; `plural job report` shows the grid with cost, turns and paired verdicts on dev Tasks. `plural run --json` names each Trial's Agent.
- The `drawings` example: a floor plan's door schedule, raw pages against `pdf_viewer`, on two models.

### Removed

- A second `--model` is no longer refused; it makes a grid. `RunRequest.model`/`harness` are now `models`/`harnesses`, and `RunPlan.agent` is `agents`.

## [0.36.0] - 2026-12-08

### Added

- A judge's check may set `uses_expected: true`. Only those checks see the Task's answer key, asked in a model call of their own; the Verifiers page lists exactly what a judge is shown under each `looks_at` part.
- **Judge calibration.** `plural trial review submit TRIAL --verifier JUDGE --check ...` grades a judge's own checks on a Trial it graded; the grades never change the score. `plural verifier check JUDGE` then reports, per check, how often the judge agreed ("18 of 20, likely 70–97%"; a scale answer agrees within one level) and lists each disagreement; `--json` adds Cohen's kappa. A judge is uncalibrated until it agrees on 80% of at least 20 person-graded Trials, set per judge with `calibration: {trials, agreement}`. Calibration belongs to one judge revision. Reports name each judge's calibration, running a Benchmark with an uncalibrated judge warns, and a signed-in `verifier check` records it on the judge's hosted revision.
- **A Task file over the model gateway's caps is the Task's fault.** `plural task validate` (and `benchmark validate`) refuses a Task with a file of a kind a model reads (PDF, Office, CSV/TSV, text, image, audio, video) over the gateway's size, page, sheet or slide cap; other kinds stay allowed as data for code. At run time such a file fails the Trial with the new error code `task_error` before the Agent runs, and a Benchmark leaves the attempt out like an infrastructure error. A refused file the Agent itself sent is still the Agent's failure. `plural.files.refusal()` applies the gateway's caps to one file.
- `TrialResult.scored` and `AgentAggregate.scored` say whether a Task has a score at all, and a Benchmark attempt can be `not_judged`.

### Changed

- **The score is optional.** A Task whose Verifiers declare only `number` checks has no score: its Trials show their numbers, its Benchmark ranks on a number `primary_metric`, and `plural job show`, reports and the hosted UI show no score or success rate for it. A Benchmark ranking such Tasks by `score` is refused, naming the numbers it could rank on.
- **A score is never 1 by default.** A Task with pass/fail or scale checks, none of which applied in a Trial, is *not judged*: its score is `None`, it shows as "not judged", and means, success rates and probes leave it out.
- **Pass and fail come only from gates.** A Trial with no applicable gate is measured, not passed or failed; `plural verifier check`'s probes and last-run summary read gate verdicts first.
- A Task, or a Benchmark with its Tasks, whose Verifiers both grade a check of the same name is refused: "both grade check 'x'".
- inspector-bench's headline is the pass rate (`pass_rate`, was `accuracy`): a Finding counts as right only when every gated check passes. Each result names the metric it reports.
- `run: {builtin: total_reward}` is refused with the same message as `check: total_reward`.
- The vending-sim example grades numbers only (`profit_usd`, `gain_by_day_60_usd`, `net_worth_usd`, `stockout_days`, with two gates); its Benchmark ranks on `net_worth_usd` and needs no `score_range`.

### Removed

- `expected` in a judge's `looks_at`. It fails with an error pointing to `uses_expected: true` on the checks that compare against the answer key.

## [0.35.0] - 2026-12-07

### Added

- `plural verifier check NAME` warns on the common Verifier mistakes (a vague or two-part judge check, a scale without levels, a check that reads only the answer when the Task changes the world, an exact match on free text, a judge from an Agent's model family, no gate, and a last run where every Trial passed or every one failed), then runs the reference and probe Agents on the Tasks it grades.
- A Benchmark's `verifiers:` grade every one of its Tasks; a Task lists only its extras. A Task run alone is graded by its Benchmark's Verifiers too.
- A judge's `looks_at` names what it is shown: `answer`, `task`, `trajectory`, `observation`, `state` or `state.PATH`, `workspace` or `workspace/GLOB`, and `expected`, which it sees only when listed.

### Changed

- **Every Verifier is a `type` and a list of `checks`.** `type: code` (was `kind: deterministic`) runs `run:` (was `check:`), `type: judge` (was `kind: agent`) asks a model each check as a question, and `type: human` is a form a person fills in. A check is `pass_fail`, a `scale` with described `levels`, or a `number` with a unit; any check may be a `gate`, with a `target`. A `number` check with `over_time` replaces the running metric and is filled by `measure`. In Python: `CodeVerifier`, `JudgeVerifier`, `HumanVerifier` and `Check` (were `DeterministicVerifier`, `AgentVerifier` and `RubricCriterion`).
- **Plural computes the score**: the mean of the applicable pass/fail and scale checks of all the Task's Verifiers, each scale mapped to 0 to 1, or 1 with none applicable. Numbers never enter it. A Verifier returns `VerifierOutput(checks={...})` or a mapping of check to value.
- `plural verifier init` asks "Can a program check the result exactly?", or takes `--type code|judge|human`.
- `plural trial review submit` grades each check with `--check name=value` (was `--score`).
- The quoting example's `tone` judge is on its Benchmark beside `quote-check`, so it counts toward the score; the Benchmark lists both, and its Tasks list none.
- Verifier results record `type`, `checks` and the computed `score` (were `kind`, `scores` and `metrics`); trace v3 too.

### Removed

- A Verifier's `weight` and `WeightedVerifier`, `kind`, `check:` and `command:` (now `run:`), `criteria`, `rubric`, `metrics`, `info`, the evidence contract (`evidence` and `required_artifacts`), and a judge's `provider` and `fallback_models`; `VerifierOutput.score`, `scores` and `metrics`. Each fails with an error naming the new shape.

## [0.34.0] - 2026-12-04

### Added

- `examples/bring-your-own-agent`: a project that evaluates an External Agent, with a stand-in service that routes support tickets without calling a model.
- The docs check fails on any page that can't be reached from the nav by following links.
- **The Trial record** page documents every file a Trial and a Job write, with the canonical record first.

### Changed

- The docs have one reading path: Overview, Quickstart, Core concepts, Your first project, Bring your own agent, then reference, in six nav groups (Start, Build, Run, Platform, Tutorials, Reference). They are about half the previous length.
- **Run an evaluation** (`running/jobs`) replaces the separate CLI, Python and update pages, with the CLI and Python side by side.
- `guides/studio-sync` is now `guides/hosted-sync`.
- The architecture, migration and routing pages are out of the nav, and the Hub publishing page too while the Hub is hidden.
- The README is rewritten around evaluation.
- CI runs every example's tests through `scripts/run_examples.py`, which fails when an example has none.

### Removed

- The `jobs`, `tracing`, `benchmarking`, `environment` and `routing` examples. Their coverage lives in the test suite.
- The `wordle` and `shopkeeper` examples. They are now test fixtures under `tests/fixtures/`, and their tutorials are removed.
- The sessions, artifacts, traces, feature map, definitions, motivation, actions, Harness policy, build-an-MCP-server and CLI walkthrough pages. Each is merged into the page that covers its subject.

## [0.33.0] - 2026-12-04

### Changed

- `plural --help` lists the core groups: `init`, `run`, `job`, `trial`, `agent`, `env`, `task`, `verifier`, `harness`, `benchmark`, `model` and `auth`. `plural --help-all` also lists `project`, `secret` and `runtime`.
- Commands moved into the group of the thing they act on: `plural init` (was `plural project init`); `plural env app add|list|remove` (was `plural app`); `plural agent init NAME --config`, `plural agent register` and `plural agent check` (were `plural external init|register|check`); `plural secret list|set|delete --for agent` (was `plural credential`), where `--for` defaults to `project`; `plural trial review list|submit` (was `plural review`); `plural trial reward` (was `plural reward show`); and `plural job export JOB --rewards` (was `plural reward export --job JOB`).
- Rewards exist only in training Jobs (`JobSpec(mode=JobMode.TRAIN)`). An evaluation Job runs no `reward` or `hindsight` hook, stages none of their code in the App host, keeps no `rewards.jsonl`, and reports `step_reward_total` as `None` on the Trial and each seat. `plural verifier try|apply` replays only `check` and `measure` on an evaluation Trial, and `plural trial reward` and `plural job export --rewards` refuse one.

### Added

- `plural trial export TRIAL --format atif|chat` writes a Trial's record as an ATIF trajectory or as chat messages.

### Removed

- Every old command and option, with no alias: each fails with exit code 2, naming its replacement. This covers `plural app`, `review`, `reward`, `rewards`, `models`, `credential`, `external` and `session`; `plural project init`, `plural env add`, `plural env eject-files` (now `plural env app add ENV --files-server --copy`) and `plural job push` (now `plural job record`); and `--track` (now `--record`), `plural env app add --env` (now `--server-env`), `plural auth scope .` (now `--account`) and `pull --revision|--version` (now `NAME@REF`).
- `check: total_reward` and `plural.verifiers.total_reward`, `Episode.rewards`, `Episode.seat_rewards` and `EpisodeOutcome.total_reward`: rewards never become a score. A Verifier scores with its own `check`.
- The Inspector's `rewards` evidence tool.

## [0.32.0] - 2026-12-04

### Changed

- `plural.Client` is the one hosted client: it lives in `plural.hosted` and also calls models through the gateway. Its hosted APIs (`projects`, `jobs`, `trials`, …) are ready when it is built; its model providers, router and trace writer are built on the first model call, so a client used only for the hosted API opens no provider and writes no trace. `Client.connect(api_url=, api_key=, …)` builds one from explicit values without reading the environment.
- The top level of `plural` holds only the primitives and what a project author writes: `Agent`, `App`, `State`, `action`, `initial`, `Environment`, `Runtime`, `Task`, `Benchmark`, `Verifier`, `DeterministicVerifier`, `AgentVerifier`, `HumanVerifier`, `Episode`, `VerifierOutput`, `Harness`, `HarnessAgent`, `HarnessEnvironment`, `HarnessTask`, `HarnessResult`, `Message`, `Tool`, `Job`, `JobResult`, `TrialResult` and `Client`. Every other name is imported from its module (for example `plural.rewards.HindsightTrial`, `plural.verifiers.STOP_REASONS`, `plural.catalog.ModelCatalog`); importing it from `plural` fails naming that module.
- Built-in Claude Code and Codex Agents have new content hashes, because their Harness's source changed. A hosted Agent using one adds a revision on its next push.

### Removed

- Every renamed name, with no alias: an old name fails with "`<old>` is now `<new>`". This covers `plural.Plural` and `plural.Studio` (now `plural.Client`), `plural.Capability`, `plural.Outcome`, `plural.TimeoutError` and `plural.Trial`; the modules `plural.client` and `plural.studio` (now `plural.hosted`); and the keys `harness_kwargs`, `auth_mode`, `secret_names` (Agent), `environment` (Harness), `network_allowlist`, `build_timeout_sec`, `resources` (Runtime), `harness_stamp` (Trial records), `version` (resource references and the Harness protocol), `manifest` (Harness packages) and `party` (Tasks). Content hashes are unchanged by the renames. Local Job folders and artifacts written before 0.11 that use the old keys no longer load.
- `plural session` and `plural.sessions`: an Agent's position is a Checkpoint (`plural trial checkpoint`, `fork`, `resume`).
- The Hermes built-in Harness, until it can use an Environment's actions.
- The Mercor importer (`plural.importers`) and `plural.evidence`.

## [0.31.0] - 2026-12-04

### Changed

- A Job is named by content, wherever it was planned. Its id and content hash name each local source by its digest, never its path, so the same project plans the same Job, Trial and checkpoint ids in any folder on any machine. A Job's id also carries its run's nonce, `run_id`, so two runs never share one; its content hash never does, so identical runs have identical hashes and different ids.
- Local Job folders written by Plural 0.30.1 or earlier don't open: a command that reads one says so and suggests running the Job again. `plural job list` and `plural job show` still list and show them. Hosted records are unaffected.
- `plural.execution.engine` is a package with one module per phase of a Trial (plan, policy, setup, execute, collect, verify, score). It exports the same names as before.

### Removed

- `JobSpec.portable`. Every Job is named by content.

### Fixed

- Stopping an App host that is already stopping succeeds, instead of raising when the host resets the connection as it exits.

## [0.30.1] - 2026-12-03

### Fixed

- XML in Office files is read in two layers. Each part is decoded in the encoding its byte order mark, bytes, or declaration name (UTF-8, UTF-16 and UTF-32 with or without a byte order mark, ASCII, and the ISO-8859 and Windows code pages; anything else, such as UTF-7, is refused) and refused if the decoded text declares a DTD or an entity. The text is then parsed by an expat parser configured to refuse every declaration, never resolve an entity, and never read a file or the network, so either layer alone refuses an XXE or entity-expansion file. UTF-32 parts now convert.
- A converter that crashes, cannot start, or raises unexpectedly raises `plural.files.ConversionFailed`, a 500, instead of a 422 refusal: it is an infrastructure failure, which the hosted gateway answers with a 5xx and a Trial records as an infrastructure error, never as the Agent's failure. A timeout stays a 422 and a size, memory, or nesting limit a 413, each with its reason.

## [0.30.0] - 2026-12-02

### Added

- File parts. `FileContent` carries a file's name, media type, and bytes, inline or by `plural-blob:` reference, and accepts OpenAI's `file` shape. A host that reads the file's format gets it natively: PDF on OpenAI, Anthropic, Gemini, and Bedrock, and audio and video on Gemini. Word, Excel, CSV and TSV, PowerPoint, text and code, and PDF on other hosts are converted to text the same way every time by `plural.files`. Anything else is refused with `FileRefused`, a 415, or a 413 over a size, page, sheet, or slide cap. `ChatResponse.files` and the first `StreamChunk.files` record each file's SHA-256 and how it was sent, plus the converted text's SHA-256 and the converter version for a conversion. PDF conversion needs the new `plural[files]` extra.
- `plural.testing.sample_files()` builds a small file of every kind, for tests of file parts.
- File conversion treats every file as untrusted. PDF and Office files are parsed in a separate process with a 30-second timeout, a memory and CPU cap, and no secrets in its environment; a parse that hangs or crashes is refused with a 422 rather than holding the request. Office archives are checked for entry count, total size, and expansion ratio before they are read, XML with a DTD or entity declaration is refused before it is parsed, external links, macros, and embedded objects are never followed, and formulas are read as cached values. The async client converts files off the event loop.

### Fixed

- Images reach every adapter. An image part in OpenAI's form, `{"type": "image_url", "image_url": {"url": ...}}`, was refused, OpenAI-compatible hosts were sent the URL unnested, and Anthropic, Gemini, and Bedrock dropped images without a word. Anthropic now takes inline and linked images; Gemini and Bedrock take inline data and refuse a link with a 400.
- An error inside an OpenAI-compatible stream raises. A host that failed after its response started ended the stream quietly, which read as an empty answer; it now raises the classified error, so a rate limit or an outage is retried and reported as one.

## [0.29.1] - 2026-12-02

### Fixed

- Claude Code's model calls reach the gateway once each. The Messages bridge answered a streaming request with one JSON body, so Claude Code sent every call again without streaming, and each was billed twice; it now answers in Messages streaming events.
- `plural runtime doctor --conformance` shares its report with the account. It sent the report with its summary fields, which the backend refuses, and the error was swallowed, so no report reached the **Runtimes** page. Trials were unaffected: their tier reads the local copy.
- A detached run's Trials start again. Opening the workspace to the Agent's user failed with `unsafe relative path: '.'` in every sandbox with passwordless sudo.

## [0.29.0] - 2026-11-30

### Added

- `plural runtime doctor --conformance --runtime REF` runs the conformance suite against a project Runtime on Plural's Daytona account, through Plural. Its report is keyed to that Runtime, so its Trials can be `verified`.
- A vendor Harness's `result.json` carries the usage the vendor CLI reported (tokens and cost), as the cross-check below.

### Changed

- A recorded Trial's tokens, cost, and turns come from what the gateway metered on the Trial's own key. A Harness-reported token count more than 1% off is a `usage_differs` integrity finding.
- A detached run keeps App-host isolation: inside the sandbox the App host and the Agent run as separate OS users, the sandbox starts from Plural's pinned image with an allowlisted network, and each Trial's trust tier is assessed for that sandbox and the launcher's conformance report for its Runtime.
- `SandboxProvider.sandbox_provider` names the provider a trust tier and conformance report are for; `DaytonaProvider.version` defers to an adapter that names its own.

## [0.28.0] - 2026-11-25

### Added

- `plural run --detach` needs only a Plural key. The hosted project starts the sandbox for one of its Daytona Runtimes (`--runtime` picks one), on Plural's account or the Runtime's stored credentials, and relays every command and file; no Daytona key or SDK is needed on the launching machine. `plural job show` syncs a detached Job through the relay.
- `plural agent revise AGENT --from-fork FORK` ships the exact remedy a winning fork tested. It refuses a fork that didn't beat its controls, one that changed what the Agent saw rather than the Agent, and one that forked another Agent's Trial.
- A sandbox image with Node.js 22 and the pinned Claude Code and Codex CLIs, `plural-sandbox:py3.11-vendor` and `py3.12-vendor`, so a recorded run keeps its gateway-only network and installs nothing at run time.
- The Daytona adapter's `upload_from` and `download_to` stream a file through a local path.

### Changed

- An inspection records each fork on the hosted Job it tests, as a Job with purpose `fork` linked by `forked_from_job_id`, so a hosted Finding opens its fork Trials. Recording a fork Job sends every Agent it ran.
- A fork runs as long as the Trial it forks allows, and the Inspector's time limit and fork key grow to fit. A fork past its deadline is reported as timed out with its spend recorded.
- `plural benchmark validate` warns when a Benchmark holds out fewer than 10 Tasks. vending-quarter holds out ten seeds.
- The negotiation example's deal-books 1.1.0 gates each seat on a deal inside its own limit (`fair_deal`), so each seat has its own pass rate.
- Setup uses a preinstalled `claude` or `codex` only at its pinned version, and otherwise installs the pinned one, printing a line that names both versions.
- A run warns when `PLURAL_GATEWAY_URL` points at this machine or a private network while the project is bound to a hosted platform, and uses the signed-in platform's gateway instead.
- A relayed command returns at most the last MiB of each stream, with a note in front of output whose start was cut, and a failure after the command started is raised as an error.

### Fixed

- On Daytona, the user a Harness runs as owns the request folder Plural writes, so a vendor Harness under App host isolation can write its `environment.json`.
- `DaytonaProvider.close` no longer fails.

## [0.27.0] - 2026-11-23

### Added

- Long runs. An Environment may declare a `clock`, a `horizon`, autonomous play, and `checkpoint_every`. Apps get time hooks (`advance`, `next_event_time`, `action_duration`, `schedule`), the host adds a built-in `wait` that runs the world's events as their own steps, and a horizon ends the episode as `horizon_reached`. `measure` takes `every: {sim_time | steps}`.
- Durable runs. A run journal keeps the Agent's episode record at each `checkpoint_every` marker, with the workspace. A Trial whose runner died is shown as interrupted, and `plural trial resume` continues it from its latest run checkpoint as a new execution; cost, turns, and seconds carry over. `plural run --budget-usd` splits a budget across Trials.
- `plural run --detach` runs a Job in a Daytona sandbox with a `runner` key scoped to that Job: chat completions, and recording that Job alone, revoked when the run ends. The project is packaged with its hosted binding and never depends on the launching machine's paths, and the sandbox records the Job in the hosted project as it runs, with no `plural job record`.
- Personas (`plural.sim.Persona`): seeded, recorded simulated people in App code, asked in a stay-in-character frame, billed to the Environment (`environment_cost_usd`) and replayed in forks and resumes. `App.peer` reaches another App of the same Environment.
- Context policies (`window`, `summarize`, `none`) are a Harness setting. A Harness declares the strategies its loop carries out with `Harness.context_strategies()` or `context_strategies` in `harness.yaml`; the native loop carries out all three, the vendor built-ins `none`. An Agent chooses one in `harness_config.context`, and validation refuses one its Harness doesn't declare. Every compaction is recorded in the trace.
- Benchmarks for several Agents: a party Task pins its size (`party_size`) and may be competitive; a Benchmark seats ranked Agents against fixed opponents and can rotate seats. Each seat reports its own score, running metrics, gates, pass rate, and cost, and each Agent is judged by the seats it played.
- Two integrity detectors that never change a score: `sim_leak`, a persona reply that broke character on its way to the Agent, and `eval_awareness`, the Agent saying it thinks it is being tested. Nothing Plural adds to what an Agent sees names Plural, evaluation, or simulation.
- The Inspector reads context compactions, can propose a context policy as a remedy, and tests a context cause with a fork from before the compaction.
- The vending-sim example (four Apps on a day clock, ranked on `net_worth_usd` over seven seeds, three held out) and the negotiation example (competitive and cooperative party Tasks), each with a tutorial.

### Changed

- `primary_metric` may name any declared metric, including an unbounded one. The run summary, `job report`, and paired comparisons show it in its unit and direction.
- `plural job record` of a Job already recorded republishes its Trials, so a hosted Job matches a local one recorded again.
- A Finding is `refuted` only when its forks rule out any improvement; one whose interval still allows an improvement is `inconclusive`. A confirmed Finding ships the remedy its winning fork tested, and a remedy that names the failed Task's own entities is refused.
- Agent-level `context` and `Remedy.context` move to `harness_config.context` when loaded, so old Agent revisions and saved Findings keep their hashes.

### Fixed

- A caution is printed on stderr, so `--json` output stays parseable.
- `plural run` refuses a second `--task` instead of running only the last one.
- The resume test kills its whole process group however it ends.

## [0.26.0] - 2026-11-20

### Added

- The Inspector, an Agent built on Plural that explains failed Trials. `plural job inspect` records one Finding per cause of each failed dev Trial: the critical step, a cause dimension, the evidence, and the forks that tested it, with a status computed from those forks. Forks run with a gateway key minted for one inspection of one Job and revoked when it ends. `plural trial ask` answers a question about one Trial. A project teaches it with `inspector/signals.py`, `causes.yaml`, and `patterns.yaml`.
- `plural agent revise --from-finding` applies a confirmed Finding's remedy as a new Agent version, with a `CHANGELOG.md` entry beside it; for an External Agent it writes `fixes/F1.md` instead. An Agent's `tool_overrides` change how a tool is described to the model, or hide it.
- `plural job report`: how the Agent performs, why it fails, what changed against another Job (paired, on dev and held-out Tasks), and why the numbers can be trusted. Code computes every number; a model-written summary may only cite them.
- `plural trial fork --gate` judges forks and controls on named gates.
- inspector-bench (`python -m plural.inspector.faults`) plants known faults and measures the Inspector. Its result is in `examples/quoting/inspector-bench.json`.
- A call to a tool the Agent wasn't offered is recorded as an `unknown_action` step and never run, in every Harness.
- Volume groundwork: Trials record `volume_in` and `volume_out`, a Checkpoint and a fork record the Volume version they hold, Jobs may have purpose `learn` (refused on held-out Tasks), the leak scanner reads any folder or snapshot, and workspace snapshots sit behind the `Snapshotter` and `SnapshotArchive` interfaces.
- The quoting example has 80 Tasks, 20 of them held out.

### Changed

- `--heldout` runs only a Benchmark's held-out Tasks. A held-out run in which every Trial errored before a verdict still counts as a peek, and is flagged as having revealed nothing. A Task a local run already used can't be newly held out.
- The Inspector runs on `openai/gpt-5.6-luna` by default.
- Inspector rule: a `model` Finding needs a fork that switched only the model and beat its controls on the Finding's gates. `record_finding` refuses one without it, and the Inspector keeps looking, so a `model` Finding is always `confirmed`. `plural job inspect --fork-model` limits the models a fork may switch to.
- inspector-bench rule: the critical step isn't scored when the cause is `task` or `grader`, since no step of the Agent's brought it about. The per-fault `step_known` flag is gone.

### Fixed

- Claude Code and Codex can act on an Environment's Apps. On the local Runtime the Apps' MCP server now starts where no bare `python` is on PATH and finds the Runtime's workspace; Claude Code is allowed to call its tools in `--print` mode; Codex is given the server at all, with its tools approved.
- A call Claude Code or Codex makes to a tool that doesn't exist is recorded as an `unknown_action` step. Neither fires a hook for one, so Plural reads it from their output.
- inspector-bench never runs a held-out Task. `--max-tasks` caps the Tasks each fault runs on, and `--padding-lines` picks the context fault's lengths.
- `plural job report` rounds every percent the same way, so 29 of 40 and 11 of 40 read 73% and 28%.
- A `developer`-role message is sent as `system`. A deterministic Verifier result with no evidence is refused locally.
- A Daytona sandbox whose creation failed is deleted, and `plural runtime sweep` finds sandboxes left in `build_failed`.
- `plural push` is idempotent by content hash: a fresh checkout pushes without `--force`, and only a stale lock pin is refused.
- Rerunning a Benchmark's checks no longer drops `include_heldout`.
- Claude Code's prompt is cached on Claude models. Its cache breakpoints pass through the Messages bridge and the gateway to Anthropic, which used to receive none, and the bridge reports cache reads and writes back. A text part in a chat completions request may carry `cache_control`; hosts that cache on their own never receive it.

## [0.25.1] - 2026-11-17

### Added

- Declared Metrics. A Verifier's `check` reports metric values at the end of an episode, and its `measure` hook reports a running metric after each step. A metric has a kind, a direction, an optional unit, and a role: a gate must pass, an objective is ranked on, and a guardrail is reported only. A metric is a measurement, never a reward, and it never enters the reward ledger. `Trial.score` is unchanged.
- Trust tiers. Every Trial is `verified`, `standard`, or `unverified` from how it ran: isolation, network enforcement, a pinned image, provider conformance, and a signed host report. `plural task validate` checks a Task can be solved and that its files don't leak the answer.
- Integrity findings. Deterministic detectors run on every recorded Trial and never change a score. `suspicious_success` stays quiet when the Agent changed the workspace, so a pass in an Environment with no Apps is not flagged for leaving the Apps untouched.
- Checkpoints and forks. `plural trial checkpoint` names the moment after one step, and `plural trial fork` continues from it: a control reruns the original Agent, and a candidate runs a changed Agent or one diagnostic change. A fork of a hosted Trial rebuilds the checkpoint from the hosted artifacts, so it works from any folder linked to the project. A Task can start `from_checkpoint`.
- Bare Environments. An Environment with no Apps gets an App host on every Runtime, including Daytona, so its Trials keep a timeline and workspace snapshots and can reach `verified`. The native loop offers `read_file`, `write_file`, `list_files`, and `run` there, and each call is recorded where it happened, so a fork resumes after it.
- `oracle_tool` answers from a path in an App's State, in a diagnostic fork only.
- One workspace for every Verifier. A sandboxed Verifier and a judge Verifier read the same `episode.workspace` as the others. Files restored into a seat's workspace are owned by that seat's user, and symbolic links are restored as links.
- `scripts/harness_smoke.sh` runs every built-in Harness on a Task only writing a file can pass, through the real gateway, and fails when a Harness reports more model calls or output tokens than the gateway saw.
- Hermes calls the gateway. It runs as a custom provider through Plural's bridge, with its own `HERMES_HOME` and without a provider key from the machine, and its usage report is kept in the Trial's `trajectory.jsonl`.
- Examples: `quoting`, `shopkeeper`, and `bare-files`.

### Fixed

- `plural job record` sends each attempt's own run time, so the hosted time to solve is how long the Trial ran rather than how long the upload took.
- `plural job record` matches a Job's results to its Agent when the Job ran under an earlier SDK version whose Agent hash differs.
- An interrupted run leaves no App host behind, on cancel, on Ctrl-C, and on a crash.
- Rerunning a Job that starts from a checkpoint works, and a diagnostic fork plans only the attempts each named Agent runs.

## [0.25.0] - 2026-10-29

### Added

- A Harness can describe itself. `harness.yaml` takes `readme`, a Markdown file shown as its overview (`README.md` by default, skipped when missing); a Python Harness sets the `readme` class attribute. It reaches `HarnessDefinition`, and joins the Harness hash only once set, so existing Harnesses keep their hash. `plural harness init` writes a starter README.
- The Harnesses guide lists every `harness.yaml` field, and every built-in `harness_config` option with its allowed values.
- `rubric_score(criteria, scores)` in `plural.verifiers`: the weighted mean of rubric scores normalized to 0 to 1.
- `plural job record JOB_ID --push-pinned` records a Job whose resources you have edited since it ran. It pushes each revision the Job ran, rebuilt from the copies kept in `.plural/packages`, without touching your files; they are saved without a version and do not become current.
- `--bump patch` on `plural project push` and `plural <kind> push` gives each new revision whose manifest version is already taken the next patch version. Without it, the push ends with one line naming every revision saved without a version and the command to label one.
- An Agent's `harness_config` works with a Harness of your own: its keys replace the same keys of the Harness's `config` in `self.config`, so two Agents can share one Harness and differ only in options.
- `plural job list` shows each Job's Agent and mean score.
- `plural <kind> validate`, `show`, and `push` accept a path to the resource's folder or manifest, and a path to another kind's resource names the command to run.

### Fixed

- Pushing an Environment whose description changed no longer fails with a hash mismatch. The CLI sends the description, and a service with this release hashes the one uploaded rather than the stored one.
- A push sends the content hash it computed with every revision. The service refuses the whole push when its hash differs, saving nothing, and the message lists the fields the two sides read differently and both Plural versions, with `uv add plural==VERSION` when they differ. Against an older service that saves one resource at a time, the CLI records the revisions already saved in `plural.lock` and says which, instead of "Nothing was saved."
- Pushing a Harness revision without a version no longer fails on the service with a 500.
- `plural run --record` uploads every Trial when its Tasks or Agent have a `title`. Hosted Trials are matched by resource name and Agent hash, not display name. If a Trial still cannot be uploaded, the hosted Job is marked failed with `recording_incomplete`, and the `plural job record` hint appears only when retrying can help.
- `plural harness validate native` and the other built-in names explain the Harness is built in, instead of suggesting `plural harness init`.

- A Harness's model call waits as long as the episode has left, not a fixed 120 seconds. `HarnessAgent.complete`, the Claude Code Messages bridge, and the Claude Code, Codex, and Hermes CLI runs are timed against the Environment's `max_seconds` (capped by the Runtime's timeout), so a slow local model is stopped by the episode's own limit. The built-in CLIs fell back to 120 seconds when `max_seconds` was unset; they now use the 600-second default. A call made after the deadline fails at once. `HarnessAgent` takes an optional `deadline`.
- An `AgentVerifier`'s score follows its rubric, as documented. The judge now returns only per-criterion scores, evidence, and feedback; Plural normalizes each criterion over its range and takes the weighted mean, as it already did for a human review. Before, the judge also reported an overall score, which was recorded as the Verifier's score unchecked, so criterion ranges and weights did not bind it. A criterion score outside its range now fails the Verifier. Trials judged before this keep the scores they were given.

## [0.24.1] - 2026-10-27

### Fixed

- A local model's fingerprint reflects what answers, not only its name. For `mlx_lm.server` and other servers that report nothing about their model, Plural always fingerprints the model's answers to fixed prompts, with the server's version and, when the server runs on this machine, the cached weights. A server answering to one name with another model's weights no longer passes as the model it names. The Hugging Face cache is read only for an endpoint on this machine, and each Trial's recheck asks the prompts again, so a model swapped mid-Job fails the next Trial.
- `plural run` stops when a model answers exactly like one accepted under another name and other weights, naming that model. A model whose weights are unchanged but whose server version and answers changed is reported as serving changed and asked about again. Accepted records store the answers' hash and the server's version. `LocalModelIdentity.behavior` holds the hash.

## [0.24.0] - 2026-10-27

### Added

- Before a run, Plural asks an endpoint Agent's server which model it has loaded: Ollama, vLLM, llama.cpp, and LM Studio report it, `mlx_lm.server`'s weights are read from the Hugging Face cache, and any other server is fingerprinted by its answers to fixed prompts. `plural run` shows what it found with an SSH-style fingerprint and asks once to use it, remembering the answer in `known_models.json`. It warns when the fingerprint changes, or when a name's size, such as `8b`, doesn't match the weights. `--yes` skips the prompt.
- `Job(allow_local_models=True)`. Without it, a Job raises `LocalModelError` for an endpoint model whose fingerprint nobody has accepted.
- `TrialResult.model_identity` records the model each endpoint Trial ran. The fingerprint is checked again before each Trial, and a Trial whose model changed mid-Job fails without running. `plural.local_models.inspect_local_model()` runs the inspection on its own.

- `plural.usage.on_own_hardware()` and `price_own_hardware()`.

### Changed

- A model call to an endpoint on this machine or a private network, such as `localhost` or `192.168.x.x`, is recorded at $0 when the server reports no cost, so a local model's Trials and Jobs show a cost of $0.00 beside their tokens instead of none. A remote endpoint's cost stays unreported.
- A recorded Trial uploads its `model_identity`, which the Trial page shows as **Local model**.
- An endpoint Agent's Trials record their model resolution with provider `endpoint` and the server's host, where they used to guess a provider from the model's name.

## [0.23.1] - 2026-10-27

### Added

- A project push is atomic: the hosted project checks every revision before it keeps any, so a failed push saves nothing. Before uploading, the CLI asks the service which Plural it runs and which fields it accepts, through `GET /api/v1/version`, and stops with the fields it would refuse. A service without either is pushed one resource at a time, as before.
- `Studio.server_version()` and `Studio.push_batch()`, and `RevisionResourceAPI.batch_item()` and `revision_body()` to build what they send.

### Changed

- A hosted error names the resource and the field it is about, such as `task/refund: expected: Extra inputs are not permitted`, where it used to show only the message. The error keeps the response as `body`.
- `plural project push` lists what it pushed under its own `Pushed:` heading, so the lines no longer appear to continue the list of hosted resources not in this checkout. Hosted resources are matched to local folders by slug, so a folder whose name is not already a slug is no longer listed as hosted-only.

- An Environment's `limits` default to no turn cap and 600 seconds, up from eight turns and 120 seconds, and `max_turns` has no upper bound. `max_turns: null` means no cap; `max_seconds` always stops the run. A Runtime's `timeout_seconds` defaults to 900, so it no longer cuts a default run off first.

### Fixed

- A Task, Agent, or Benchmark with a `title:` keeps its folder name as its `name`, and carries the title in its own `title` field, the display name in the hosted project. In 0.23 a Task with a title was compiled under the title, so a Benchmark whose `categories` or `scoring.task_weights` named it by its folder failed to validate, and Jobs and results called it by its title. A title is a label: changing it renames the hosted resource without changing any revision or hash.

## [0.23.0] - 2026-10-22

### Added

- External Agents: `Agent.external` evaluates an agent that runs as its own service. The Job runner POSTs it one signed `plural-episode-v1` request per episode and serves that episode's actions and files over a per-episode token; actions still run through the App host. `plural agent init --external`, `plural agent key`, and `plural agent test` set one up. Its code is never hashed; its identity is its `url` and `version`.
- `plural[external]`, the agent's side: `plural-agent.yaml`, a `Tracer` with flush policies, capture, and redaction, adapters for OpenTelemetry, LangChain and LangGraph, and the OpenAI Agents SDK, and `plural.external.serve.app`, an ASGI endpoint that verifies each episode. `plural external init`, `register`, and `check` manage it. Episode traces go to the Job, and Plural shows them beside the observed trace. Production traces go to `POST /traces`, and may be written while the run is going.
- `Task.expected`, an answer key that only Verifiers read, as `episode.expected` and `step.task.expected`. It is never shown to the agent, never in the Task's public payload, and left out of the hash when unset.
- A Verifier reads the agent's final answer as `episode.answer`, so an Environment needs no Apps. The guide *Connect an External Agent* walks through one end to end.
- Every Trial has a seed, derived from the Task and the attempt, so every Agent on one attempt faces the same world and a rerun faces it again. Apps read it as `self.seed` and draw from `self.rng`; a State with a `seed` field gets it too. The Trial records it as `TrialResult.seed`. Until now a Job always reset Apps without a seed.
- `plural task cases TASK FILE` writes one Task per case, each a copy of TASK with the case's `instructions`, `initial_state`, `info`, `metadata`, or `goals`, and `--benchmark` adds them all. Cases are a `.jsonl` file or a `.json` or `.yaml` list.
- `plural benchmark add` and `remove` take several Tasks, by name or by a pattern such as `'refund-*'`.
- A Verifier's `reward` function that raises is no longer silent. `plural run` warns with the Verifier, how many steps it failed on, and the first error with the line that raised it; `plural trial show` and the web app show the same, and the Trial records it as `TrialResult.reward_failures`.

### Changed

- `plural` itself now exports the 49 names a project needs: Environments, Apps, Tasks, Verifiers, Agents, Harnesses, Benchmarks, Jobs, and the Client. The other 79, such as `JobStore`, the sandbox providers, tracing, and most error classes, import from their submodules, such as `plural.execution` and `plural.sandbox`. Importing one from `plural` still works for this release, with a `DeprecationWarning` naming its new home.
- A `Job` signs in the way `Client` does: with no `api_key`, `client`, or `PLURAL_API_KEY`, it uses the key from `plural auth login`.
- An Environment's `limits.max_turns` may be up to 1000, up from 128; `max_seconds` and `max_cost_usd` still bound every episode.
- The Quickstart builds and validates offline, and asks for an account only when it first calls a model.

### Removed

- The `ENROUTE_API_KEY` fallback in `Client`. Use `PLURAL_API_KEY` or `plural auth login`.
- `reset_options` on a Task, which Plural stored but never passed to `reset`. A Task or `task.yaml` that sets them is refused with a pointer to `initial_state` and `info`; an empty one is still accepted, stored revisions still load, and no Task's hash changes.

### Fixed

- A Verifier's in-process `check` that raises fails the Trial with the Verifier's name, the error, and the line that raised it. An error other than `ValueError` used to surface as bare text, such as `'done'`.
- A gateway failure the built-in Harness could not recover from is now recorded as the provider's, not as a harness failure scored zero. 0.22.1 lost the failure kind when the runner exited non-zero, which is how it always exits on an error.
- The README's examples run as shown, and the package's Documentation link points at pluralintel.com/docs.

## [0.22.1] - 2026-10-21

### Added

- `plural --version` prints the installed version.
- `plural trial show` shows how the episode stopped, its turns, and its cost.
- `plural run` prints each Agent's coverage, the share of Tasks with a score.
- `BenchmarkScoring.harness_timeout` decides how an attempt whose Harness was killed for running past its time is scored: `agent_failure` counts it against the Agent, and `infrastructure_error`, the default, leaves it out, so existing Benchmarks keep their digests and results. New Benchmarks from `plural benchmark init` set `agent_failure`. Such a Trial now has the stop reason `harness_timeout`.
- Every Harness is told the seconds it has before it is killed in `PLURAL_STOP_SECONDS`.

### Changed

- `plural run`, `plural job rerun`, and `plural trial rerun` exit with status 1 when a Trial failed or the Job was cancelled.
- `plural run` refuses `--model` or `--agent` given twice, instead of running only the last one.
- `success_threshold` defaults to the top of `score_range`, not to 1.0 whatever the range.
- `--dry-run --record` reports the unfinished places `--record` would refuse, instead of showing a plan the real run would refuse.
- A Benchmark whose README, `purpose`, or `scoring.description` still carries the template's `PLURAL-TODO` lines runs locally, as the docs say; pushing and `--record` still refuse it.

### Fixed

- A model gateway that is rate-limited or unavailable no longer scores the Agent zero. The built-in Harness retries it up to three times, without spending the episode's `max_seconds`, and an attempt it still cannot finish is an infrastructure error, as is a rejected API key. Only the built-in Harness can report a failure as the gateway's; a Harness of your own cannot excuse its own.
- A Verifier score outside the Benchmark's `score_range` is an infrastructure error instead of counting toward the mean.
- Job aggregates count a Trial that ran out of budget without a score as an Agent failure, as Benchmark results do.

- Verifiers see the Trial's model cost in `episode.usage.cost_usd`; it was always `None`.
- Plural's built-in Harness ends an episode itself at `max_seconds`, or 30 seconds before the Runtime's `timeout_seconds` when that comes first, so the Trial is verified with the stop reason `max_seconds` instead of being killed and counted as an infrastructure error. A model call still running at that deadline ends the episode the same way instead of failing the Trial.
- The Benchmarks guide no longer suggests `primary_metric` can name another Verifier score; it accepts only `score`.

## [0.22.0] - 2026-10-21

### Added

- Runs pause instead of failing when credits run out. A Trial on Plural's built-in Harness waits where it is, retrying every 30 seconds, and resumes within a minute of credits being added; the wait does not count against its time limits. It waits up to an hour, set by `PLURAL_CREDIT_PAUSE_SECONDS` (`0` fails at once). Starting a hosted sandbox waits the same way.
- `plural run`, `plural job rerun`, and `plural trial rerun` say when the account's credits are low, when they run out, and when they are added again, with the page to add them on.
- `TrialResult` has `stop_reason`, `step_reward_total`, and `turns`, read from the App host's episode outcome and reward ledger.
- `OpenAICompatible` and `AzureOpenAIProvider` accept `http_transport` and `async_http_transport`.
- `plural app add|list|remove ENV` manages an Environment's Apps. `add` takes what `plural env add` took, plus `--files-server` for Plural's files server (`--copy` copies it into the Environment to edit). `remove` takes one App's entry out of `environment.yaml`, leaves its files, and refuses a Python App, naming the file to edit.
- `plural <env|task|verifier|harness|agent|benchmark> delete NAME [--hosted] [-y]` deletes a resource's folder, and with `--hosted` the hosted resource, refusing while another local resource uses it.
- `plural --help` lists each kind of object, what it is, and the command that creates it.

### Changed

- `--track` is now `--record`, on `plural run`, `plural job rerun`, and `plural trial rerun`: it records a local run in the hosted project. "Track" now means only a Benchmark's evaluation tracks, and `--evaluation-track` implies `--record`. `--track` still works for one release and prints a note.
- Renamed, with the old name accepted for one release and a `DeprecationWarning`: Agent `harness_kwargs`, `auth_mode`, and `secret_names` to `harness_config`, `auth`, and `secrets`; Harness `environment` to `env_vars`; Runtime `network_allowlist`, `build_timeout_sec`, and `resources` to `allowed_hosts`, `build_timeout_seconds`, and `compute`; `Plural` to `Client`, `TimeoutError` to `PluralTimeoutError`, `Capability` to `SandboxCapability`, `Outcome` to `TraceOutcome`, and the engine's `Trial` to `TrialRunner`. Files and schemas are written with the new names, and content hashes are unchanged.
- An unknown model names the closest model ids and `plural model list`, instead of a validation link.
- A Task whose files cannot be shared with its Runtime is refused before any Trial runs.
- Inside an unregistered project whose name differs from the selected scope's project, hosted commands refuse and say how to register it.
- Renamed, with the old name kept for one release as a hidden alias that prints a note: `plural env add` and `plural env eject-files` to `plural app add` (`--files-server --copy`), `app add --env` to `--server-env`, `plural job push` to `plural job record`, `plural credential unset` to `plural credential delete`, `plural models` and `plural rewards` to `plural model` and `plural reward`, `pull --revision`/`-r` to `NAME@REF`, `plural auth scope .` to `--account`, `session export --agent`/`--environment` to `--agent-file`/`--environment-file`, and `session import --dest` to `--out`.
- Short flags mean one thing: `task init` drops `-v`, `runtime create` drops `-t` and `-p`, and `runtime template create` drops `-p`; `-p` is `--project` only.
- `plural agent init` needs `--model`, and asks for one in a terminal.
- `plural <kind> show` on a local resource that is not valid yet shows it with its problems instead of failing.
- Counts in CLI output read `1 Trial` and `2 Trials` instead of `trial(s)`, and messages capitalize object names.

### Removed

- `plural trial rescore` and `plural agent serve`, which did nothing, and `-h` as a short flag for `--harness`.

## [0.21.0] - 2026-10-13

### Added

- `trajectory.json` is written for every run in the same chat-message format. A Harness that calls no model gets its steps as tool calls and the observations they returned.
- `HarnessEnvironment.seated` says whether a Harness is playing one seat of a party, so one Harness can play alone or in a party.
- The Wordle example is rebuilt to use every core concept once: five games in a Benchmark, a Verifier with `check`, `reward`, and `hindsight`, and a model Agent on the built-in loop, so each run records the model's messages in `trajectory.json`.
- `plural secret list|set|delete` stores the values Apps' secrets need in the hosted project. `plural run` and local reruns fill any secret you have not exported from it, into the Job's environment only.
- `plural verifier apply` adds new records to the hosted ledgers of a pushed Job. `Studio.secrets` and `Studio.trials.rewards` / `add_rewards` expose both.
- Apps. An Environment is now a set of Apps, each one system the Agent works with: a Python class (`App`), an MCP server (`App.mcp`), an HTTP API with an OpenAPI document (`App.openapi`), or recorded traces (`App.replay`). `environment.yaml` lists them under `apps`.
- What the Agent sees. Each action is offered to the model under its own name, made safe for every provider (letters, digits, `_` and `-`, at most 64 characters). Only a name two Apps share, or one Plural reserves, is prefixed with the App's name, such as `crm__search`. With several Apps each description starts with its App. Tool schemas are normalized for every provider. `plural env validate` prints the tools exactly as the model sees them, and warns above 40.
- FastMCP servers. `mcp: {server: server.py:mcp}` starts a FastMCP server you wrote, fresh in the Runtime for each Trial, so it is `owned`. Install with `plural[mcp]`; Docker and remote Runtimes install the extra when an App needs it. `plural.mcp.reset` and `plural.mcp.snapshot` register a server's starting state and its snapshot for Verifiers, hidden from the Agent. `plural.mcp.environment_resources()`, `task_resources()`, and `scratch()` locate the Trial's files.
- Plural's files server, `plural.mcp.files:server`: lists, reads, and searches the Environment's and the Task's files, and runs read-only SQL over every CSV, JSON, JSONL, and SQLite file in them. `plural.mcp.files:writable` adds writes to a scratch folder. `plural env eject-files` copies it into an Environment to edit.
- `plural env serve NAME` serves an Environment's FastMCP server over HTTP at `http://127.0.0.1:3825/mcp` (3825 spells EVAL), to try it in any MCP client; `--port` picks another. `python -m plural.mcp.serve file.py:name --http` does the same for one server. Trials still talk to servers over stdio and open no port.
- `remote: true` on an MCP App marks a server started in the Runtime that works on an outside system, such as a data lake. It is then `live`, or `sandboxed` with a reset hook, instead of `owned`.
- `Environment.on_step` for effects that span Apps. It can call any App, and gives no reward.
- Control levels. Each App is `owned`, `sandboxed`, `live`, or `replayed`, derived from its kind and settings. A Benchmark refuses a `live` App that can change state and marks one with only read-only actions not reproducible; a train Job refuses every `live` App.
- Agent credentials. An App lists the credentials it needs under `credentials`, and references them as `${NAME}` in headers and server environment. The Agent that runs declares them: it lists each under `credentials:` in its `agent.yaml` with the scopes the token grants. Each person who runs it saves their own value, encrypted in their hosted account, with `plural credential set|list|unset` or under Credentials on their Profile, so coworkers running the same Agent each act as themselves. Only that person's own sign-in can read a value back; a project API key cannot, so CI exports values instead. `Job(credentials={agent: {name: value}})` passes them from Python. A Job checks before it starts that the Agent declares every credential and has a value for each; a `--model` run declares none. Values go only to the process that runs the Apps and to Verifier queries, never to the model or its Harness.
- Credential audit. Every Trial records, per credential, the App, the Agent and its revision, the declared scopes, where the value came from and, for a saved value, whose it was, and a short fingerprint of the value, never the value. `plural trial show` prints it, and a pushed Trial carries it.
- App secrets are for setup only: an App's `secrets` are supplied by the project, for `reset` and `snapshot` commands and Verifiers. Those commands never see an Agent's credentials.
- `episode.apps` gives Verifiers each App's initial and final snapshot and control level, and `query(...)` calls a read-only action while the Trial's Runtime is still running.
- The reward ledger, `rewards.jsonl`, records every reward a Trial earns with its source, verifier, version, and target: a step, a model call, or a span of text or tokens. A Verifier's `hindsight` function credits a finished Trial's steps and model calls after `check`, on every Trial of a Task that lists it. `plural rewards show` lists a ledger, and `plural rewards export` writes training data joining each model turn with its rewards and TITO record.
- `plural verifier try NAME --trial ID | --job ID` runs a Verifier on stored Trials and prints the score, step rewards, and hindsight credit it gives now, without saving anything or running the Agent. `plural verifier apply` records them in each Trial's ledger under the Verifier's version, and leaves a Trial that already has that version's records as it is.
- Each Trial records the State of every App after each step, as the `states.jsonl` artifact, so a Verifier's `reward` can run again on a stored Trial. Python Apps and `mcp` Apps with a `snapshot` command are recorded. `info["step"]` numbers each step. In a Runtime this State is held in the App host and collected over its control socket, never written to the workspace the Harness shares.
- Agents with their own model server: `endpoint` and `endpoint_key` send an Agent's model calls to any OpenAI-compatible endpoint instead of the gateway. A Job whose Agents all do so needs no Plural API key.
- `plural env add ENV --mcp URL_OR_COMMAND | --openapi SPEC | --traces FILE` adds a system you already have to an Environment as an App, creating the Environment the first time and appending to its `environment.yaml` and README after that, so one Environment can hold several systems. The App is named from the source, such as `linear` for `https://mcp.linear.app/mcp` or `memory` for `npx -y @modelcontextprotocol/server-memory`; `--app` picks another. Every `${NAME}` in a header or server variable is added as an Agent credential unless `--secret NAME` marks it a setup secret. `--traces` also drafts Tasks, a model-judge Verifier, and a Benchmark. It offers the agent's tools with their own descriptions and parameters, read from each trace's `tools`, and drafts at most `--max-tasks` (default 50) Tasks, first choosing traces that call tools no other chosen trace calls. Run it again with newer traces to update the Environment: new tools, systems, recorded calls, and Tasks are added, and traces already imported are skipped. Traces may be a JSON array, JSONL, or pretty-printed objects.
- Runtime packages. `runtime.packages.python` in `environment.yaml`, or `python_packages` in a Runtime's settings and its Software step in the web app, lists requirements such as `duckdb>=1.1` that are installed alongside Plural in the Runtime and baked into Docker images. A local Runtime installs nothing; a Job names the packages it lacks before it starts. `plural runtime create --set python_packages=X` may repeat.
- `plural env validate` lists each App's kind, control level, actions, credentials, and secrets, and `plural agent validate` which credentials an Agent has values for.
- Documentation: [Apps](docs/concepts/apps.md), [Build an MCP server](docs/guides/build-mcp-server.md), and [Connect an MCP server](docs/guides/connect-mcp-server.md). [Start from traces](docs/start/from-traces.md) opens with the trace format Plural reads and how drafting, comparing, and updating work. [Start from a system](docs/start/from-a-system.md) covers several systems in one Environment, and [Build an MCP server](docs/guides/build-mcp-server.md) covers data lakes and warehouses. Pages can fold detail into `:::details Title` blocks that readers expand.
- Documentation: [Start here](docs/start/index.md), with a path from traces, from a system, and from scratch, each ending at a Benchmark you can rerun.
- Step rewards from Verifiers. A `DeterministicVerifier` takes a `reward` function beside its `check`: `reward: verify.py:progress` in `verifier.yaml`, or `DeterministicVerifier(..., reward=progress)`. It is a function of a `Step`: the Task, the action, its observation or error, the acting App's state before and after, and read-only access to every App. It runs after each action, beside the Apps in the Runtime, and its rewards go to the reward ledger with source `step` and the Verifier's name and version. A Verifier needs at least one of `check`, `reward`, and `hindsight`, and a Task at least one Verifier with `check`. `Environment.reset(verifiers=[...])` runs `reward` functions in process. `check` now also takes a command, as `command` did, which still works.
- `check: total_reward` (`plural.total_reward` in Python) scores an attempt by the sum of that Verifier's own rewards, to make the reward the score. Otherwise rewards never change a score.
- The App host is kept from the Harness. On Docker and Daytona it runs as its own OS user, with its files, its secrets, and the Verifier code that rewards steps in a folder only it can read; Plural removes them from the shared workspace once it starts. It signs what it reports with a key made for each Trial, so a process posing as the host fails the Trial. `TrialResult.app_isolation` records `os_user`, or `none` on the local Runtime and on a Daytona image without `sudo` and `useradd`. See [Security](docs/operations/security.md#separate-information).
- `steps.jsonl`, the App host's record of every action it ran. Rewards, observations, and whether the episode ended come from it, not from what the Harness writes: a step the Harness reports that the host never ran earns nothing and is marked `unverified`, and a Harness that writes no episode still gets its steps. `plural verifier try|apply` replays from it.
- An App can name the scopes it needs a credential to grant, as `credentials: [{name: CRM_TOKEN, scopes: [write:opportunities]}]`. A Job refuses an Agent whose declared scopes for it lack one.
- Several Agents in one Task. `party` on an Environment (`Party(min=2, max=8)`, or `party:` in `environment.yaml`) says how many Agents share one episode; a party of N sits in seats `seat_1` to `seat_N`, and the Apps assign them roles. One Trial is one game: one Environment, one episode, a score for each seat, and each seat's own trace under `seats/<seat>/`. A Task's `seat_instructions` gives one seat instructions of its own. An App decides whose turn it is with `turn()`, which returns one seat, several for moves made at once, or `None` for any; it gives each seat its own view with `observe(seat)`, and reads the acting seat as `self.seat`. An action out of turn is refused before it runs. A `reward` function sees `step.seat` and may return a mapping of seat to value; a `check` returns each seat's score in `VerifierOutput.seats`, and `total_reward` scores each seat by its own rewards. A Job names its party, `Job(task, agents=[...], party=[...])`, in seat order and with repeats for self-play; each attempt plays that party once, and each Agent ranks by the mean of its seats' scores. `plural run` refuses a Task with a party. Each seat's Harness runs as its own OS user, in a folder no other seat can open, with its own seat token, and every file it creates is private to it; the Environment's files are shared read-only. An isolated party, the default, needs Docker or Daytona: it refuses `Runtime.local()`, and a Trial whose Runtime cannot keep the seats apart fails rather than play. `Party(isolation="shared")` instead runs every seat as one user that can see the others' files, for a team working on the same files or a party on the local Runtime. `TrialResult.seat_isolation` records `os_user` or, for a shared party, `none`. Benchmarks for several Agents are coming soon: a Benchmark refuses a Task with a party for now. Plural's Harness waits for its seat's turn, and a custom Harness calls `environment.wait_for_turn()`, which returns a `SeatTurn`. See [Several Agents in one Task](docs/project/multi-agent.md).

### Changed

- **Breaking:** Apps no longer give rewards; Verifiers do. The `@rewarder` decorator on App methods, `AppDefinition.rewarders`, and rewards returned from `Environment.on_step` are removed; move each into a Verifier's `reward` function. An Environment that lists `rewarders` is refused. Environment content hashes change.
- **Breaking:** `plural env from-mcp`, `from-openapi`, and `from-traces` are replaced by `plural env add`.
- **Breaking:** `Environment[Observation, State]` subclasses are replaced by Apps. Write `class Game(App[State])` with `@action` methods; what an action returns is what the Agent sees. Pass Apps to `Environment(apps=[...], runtime=...)`, or name the App class in `environment.yaml` with `python:`. The Environment-level `reward()` and `secrets` are gone.
- **Breaking:** a Task's `initial_state` is keyed by App name. With one App it may still give that App's fields directly.
- **Breaking:** resources are read-only volumes the Trial references. The Environment's files are staged under `/workspace/resources/environment-resources/` and the Task's under `task-resources/`, replacing `shared/` and `task/`; the manifest is schema version 2.
- `plural env init` writes a FastMCP server, `server.py`. `plural env init --python` writes the Python App template as before. New projects depend on `plural[mcp]`.
- Native actions are now called actions; the page moved to `concepts/actions`.
- A crashed MCP server's error includes the end of its output and the path of its log.
- A command MCP server gets a fresh, empty folder for each episode as `PLURAL_APP_DIR` (also its `TMPDIR`). Point the server's data file there, as in `MEMORY_FILE_PATH: ${PLURAL_APP_DIR}/memory.jsonl`, so one Trial's data never reaches the next.
- `plural env validate`, `plural run`, and `plural env add` use a secret stored with `plural secret set` when you have not exported it, including to start an App's server, and say where each secret comes from.
- `plural benchmark validate` says when a Benchmark is not reproducible and which live Apps make it so.
- `plural job show` prints why each failed Trial failed.
- A Verifier that exits with an error reports the end of its error output.
- **Breaking:** an action's result no longer carries its reward, even to the Harness; only its observation and step number. Rewards are in the ledger and `steps.jsonl` once the Trial ends.
- **Breaking:** `HarnessStep.reward` is removed, and the native Harness no longer reports `total_reward` or a `rewards` list in its episode document. A step's bare `reward` total no longer becomes an `environment` ledger record; every reward comes from a Verifier.
- **Breaking:** the unused `TraceDataset.from_sink` and `plural.client.start_trace` are removed. Build a dataset with `TraceDataset.from_traces`.
- **Breaking:** `check: {reward: NAME}` and `check: {reward: total}` are removed; write `check: total_reward` with the Verifier's own `reward` function. A `verifier.yaml` that still uses them says so.
- **Breaking:** the Verifiers a Task lists must have different names.
- **Breaking:** a declared control level is raised to what the App's settings allow. An App with credentials, or an MCP or OpenAPI App that reaches an outside system, is `live` unless it has a reset (`sandboxed`), whatever it declares, so it can't slip past the Benchmark and train Job checks.
- Each App's server and hooks get only the credentials and secrets that App declares. A remote MCP server that redirects is refused, so a credential header never follows the redirect.
- When a Task has a `HumanVerifier`, `hindsight` runs once the review is in, with the reviewed score.
- An App host started by an older Plural is refused rather than trusted.

### Fixed

- On Docker, the App host could not read the Environment and Task files staged for it, so an Environment with Apps failed to start; and a party's seat output could not be collected from its folder.
- The App host's private folder took the shared workspace's permissions when it was copied, so the Harness could list it. It is now readable by the App host only.
- A Harness's `setup` commands, which run as root, now run before the App host starts and before any secret or seat token is in the Runtime. Built-in Harnesses install their tools system-wide outside the local Runtime, instead of failing to write the workspace.
- `task.info` reaches `reward` functions and the App host as the Task gave it.
- A `reward` function that returns NaN or infinity records an error and 0 instead of corrupting totals.
- Replayed Apps return each repeated identical call's recordings in order rather than always the first.
- An OpenAPI App escapes path parameters, so an argument can't reach another route.
- The files server no longer follows a link out of its folders, and refuses very long search patterns.
- Reward totals count only the latest version of each Verifier, per source, so applying a new version no longer adds its records to the old version's.
- Model-judge Verifiers (`kind: agent`) failed on every run: the judge read a field Verifiers no longer have, and its structured-output schema was one OpenAI rejects.
- `Job(..., client=Client())` with `PLURAL_API_URL` set sent Harness model calls to the API root instead of its `/v1` gateway.
- Applying a Verifier again no longer duplicates its records, locally or in the hosted ledger; each record's id comes from the Trial, verifier, version, and target. `plural verifier apply` no longer warns about the hosted project for a Job that was never pushed.
- `plural run` with an endpoint Agent no longer asks for a Plural API key, and a missing `endpoint_key` value stops the run before it starts.
- An App's `close()` runs before the App host answers `stop`, so it is no longer cut off when the Runtime is torn down.
- Built-in App kinds no longer use their own class docstring as an App's description.
- An MCP tool with an argument named `tool` or `self` can be called.
- `timeout_seconds` applies to MCP servers reached by `url`, so a server that never answers no longer stalls the Trial.
- A `.jsonl` recording with one line loads as one recording rather than none.
- New projects require the Plural release that reads Apps, `plural[mcp]>=0.21`, rather than 0.15.

### Security

- The App host keeps the Apps' secrets, the Task's hidden initial State, and each step's App State to itself, so a Harness sharing the Runtime cannot read them. The initial State now reaches the host on its start pipe instead of a workspace file, per-step State is collected over the host's control socket, and the host marks itself non-dumpable so its memory and environment are not readable through `/proc`. A random per-Trial token, sent to the host out of band, gates the operations only the Job may run: reading App State (`query`, `finish`, `states`), ending the episode (`stop`), and restarting it (`reset` after the first). A Harness may start and act, but cannot read State or control the episode.
- An OpenAPI App refuses a path parameter of `.` or `..`, or one with a control character, so an Agent can't reach an operation the App doesn't offer, and refuses control characters in header parameters.
- A credential or secret with a stray carriage return or newline no longer reaches the Agent in an HTTP error. The App host also masks values as an error message quotes them, stripped or escaped.
- An OpenAPI document fetched from a URL no longer chooses where credentials go: an App whose headers carry a secret or credential needs `base_url`, and `plural env add --openapi` pins it from the document. A document that redirects to another host, or from `https` to `http`, is refused.
- **Breaking:** an MCP server started in the Runtime that holds project secrets is taken to reach an outside system, so it is `sandboxed` with a reset and `live` without one, and the Benchmark and train Job checks apply. Set `remote: false` for one whose secret only unlocks something in the Runtime.
- OpenAPI reset and snapshot hooks never receive the Agent's credentials, in process as in the App host.
- `plural pull` refuses a resource name from the hosted project that is not one folder name.
- The files server stops a query after 20 seconds and refuses a write larger than 5 MiB.
- Once the Job reads the episode back, the App host refuses every `step`, `reset`, and `turn`, and on Docker and Daytona the Job first kills every process the Harness's users left running, so nothing the Harness started can act while the Verifiers run.
- On Daytona, a file a Harness declares is downloaded only when, checked as the Harness's user, it is a regular file inside the Harness's folder rather than a symlink or a path leading out of it, as on Docker and the local Runtime.
- `episode.jsonl` takes each step's action and arguments from the App host as well as its observation and rewards, and numbers every record afresh, so a Harness cannot relabel a step or make two steps share one reward target.
- Under a Job, the App host stops only on the Job's signed `stop` or its idle timer, not when the shared Environment folder, which the Harness can delete, disappears.
- A Trial whose Harness timed out is no longer retried once the App host ran any action, or when the host can't say, so a Harness can't re-roll an episode that was going badly.
- With Apps, the Verifiers and stored artifacts take the observation, State, and step totals only from the App host: a Harness's own `observation.json`, `final-observation.json`, `state.json`, `final-state.json`, or `view.json` is dropped, `steps.jsonl` is written even when no action ran, and `plural verifier try` reads only the host's observation.
- Secret values the Job holds, Verifier secrets included, are masked in the App host's stored steps, States, and snapshots, in Verifier output, and in a Trial's error message, so an App error or a reward hook's exception that quotes one no longer stores it.

## [0.20.1] - 2026-10-07

### Fixed

- Daytona commands with a timeout no longer fail: timeouts are sent to Daytona in whole seconds, which is all its API accepts. Every Job passes the Runtime's command timeout, so Environments on Daytona could not run before this.
- A Daytona command that runs past its timeout now reports `timed_out` like the local and Docker providers, so a run records a timeout instead of a provider error, and the sandbox stays usable. This holds on your own Daytona account and on Plural's.

## [0.20.0] - 2026-10-06

### Added

- Runtimes: a reusable sandbox configuration a project's Environments run on. `plural runtime providers` and `plural runtime provider <provider>` explain every provider's settings and credentials; `plural runtime create`, `edit`, `show`, `list`, and `delete` manage a project's Runtimes, guided or with `--set key=value --no-input`; `plural runtime use <runtime> <environment>` copies one into an Environment's `runtime` block, recording its `ref`.
- Runtime templates and policy for accounts: `plural runtime template` saves approved provider configurations, credentials included, with settings members can't change, and `plural runtime policy set --mode templates-only` keeps members on them.
- Daytona Runtimes start their sandboxes on Plural's Daytona account by default, billed to your credits as compute usage, so no Daytona account is needed. `plural run` asks Plural to start each sandbox and relays commands and files to it; the API key never reaches your machine. Pass credentials or `--own-credentials` to use your own Daytona account, and `plural runtime edit <runtime> --plural-credentials` to switch back.
- When a Runtime uses your own credentials and they aren't set in your shell, `plural run` fetches them from the project Runtime for that run only.

### Changed

- Machine sizes come in whole steps: whole CPU cores, and memory in GiB on Daytona.
- E2B, Modal, Blaxel, and Cloudflare are listed as coming soon, as are AWS, Google Cloud, and Azure deployments. Runtimes can't be created on them yet.

## [0.19.0] - 2026-10-01

### Changed

- `trajectory.json` is now the plain chat transcript: `messages` with `role`, `content`, `reasoning_content`, and `tool_calls`, beside `status`, `time_elapsed`, and `finalized`. It is exactly what the model was sent, followed by its final reply. The ATIF document moves to `atif-trajectory.json`; a command-based Harness that writes ATIF should set its `trajectory` field to that name.
- The native loop sends the model each Observation's `render()` text instead of every Observation field as JSON, and the first prompt is the instructions, Task info, and the first rendered Observation. Empty fields are never sent. Prompts are much smaller, so token counts are not comparable with earlier runs.
- `plural auth login` stores a 30-day API key for the account selected in the browser that approves it, and says which account and when it expires. `plural auth scope --org` explains how to switch accounts when the credential acts for one.
- Action parameter schemas keep their constraints and nested models, so `Annotated[str, Field(min_length=5)]`, Pydantic models, and typed dictionaries reach the model as written. The Wordle tutorial's `guess` declares a five-letter lowercase word.

## [0.18.1] - 2026-09-30

### Changed

- `project push` and `<kind> push` look up hosted resources in parallel, push resources whose dependencies are in place together, and reuse one connection, so a project with a few dozen resources plans and pushes in seconds rather than most of a minute. When one resource fails to push, `plural.lock` still records every revision pushed alongside it.

### Security

- The Google provider and catalog sync send the API key in the `x-goog-api-key` header instead of the URL, so it no longer appears in request logs.

## [0.18.0] - 2026-09-29

### Changed

- The hosted project numbers revisions (`#1`, `#2`, `#3`) in push order, so you never bump a version to push a change. Pushing content a resource already holds makes that revision current again. `project push --bump` is no longer needed and is ignored.
- A content hash covers only what a revision contains: names, titles, and versions are left out, and dependencies are included by their own hashes. The rules and shared test vectors are in [Revision identity](docs/architecture/revision-identity.md). Existing revisions were rehashed and keep their earlier hash, so old pins still resolve.
- `version:` in a manifest is an optional release label. It is applied on push when no other revision already has it, and otherwise the push says which revision does.
- A push is refused when someone pushed a newer revision after the one you edited. Pull theirs, or pass `--force` to add yours on top.
- In a Job, an Agent's identity includes its name, so two identically configured Agents under different names can run side by side.
- Upgrade the SDK and CLI with this release: earlier versions compute the old hashes and the service refuses their pushes.

### Added

- `plural <kind> release NAME VERSION` gives the current revision a version people can cite, pushing it first if needed. Publishing a Benchmark requires one.
- `name@3`, `name@1.0.0`, and `name@sha256:61d8a0c` select a revision by number, release version, or content hash in `run`, `show`, `pull`, web links, and the API. `pull --revision` takes the same values.
- The hosted project records lineage for every revision, as `edited_from`, `forked_from`, and `derived_from` links, and marks each resource as sealed or referenced.

## [0.17.2] - 2026-09-28

### Changed

- Every model call goes through the Plural gateway, with the exact billed cost, a request id on each call, and project attribution for account keys.
- A tracked or hosted run pushes what it needs before it starts, bumping the patch version of anything that changed.
- Prompt caching is billed correctly. Every adapter reports cache reads and writes inside the prompt count, and `plural.catalog.billing` prices cache reads, 5-minute and 1-hour writes, and long-prompt tiers. Anthropic and Bedrock cached tokens and Gemini thinking tokens were previously unbilled.
- `plural models list` shows the organization's configured models by default. `--all` lists the whole catalog.
- Hosted projects are always private, and project roles are manager, contributor, and viewer. `plural project show` no longer prints a visibility.
- The documentation is rewritten for readers who are not engineers, and Getting started follows the web app's first-run tour.

### Added

- A Task, Benchmark, or Agent can be named as `name@version`, so `run`, `show`, and `pull` use that exact pushed version.
- `pull` fetches hosted Tasks, Agents, and Benchmarks that the local project lacks, including revisions made in the web app.
- Each catalog model has a full model card: description, release date, knowledge cutoff, max output, cache prices, and per-host limits and quantization.
- `Usage.reasoning_tokens` records how many completion tokens each provider spent on reasoning.

### Fixed

- Gemini tool calls carry their thought signature, so a replayed call is accepted on the next turn.
- Wordle checks guesses against the full Wordle word list.

## [0.15.0] - 2026-09-23

**0.15.0 break.** Plural is organized around a project directory and one command shape
for every resource. See [Migrate to 0.15](docs/migration/projects.md) for every removed
command and API and how to move a project.

### Changed

- A project is a directory with `project.yaml`, and each resource lives in its own directory under `environments/`, `tasks/`, `verifiers/`, `harnesses/`, `agents/`, or `benchmarks/`, named by that directory. Manifests refer to one another by name. Commands find the project by walking up from the current directory.
- Every resource kind has the same commands: `plural <kind> init|validate|push|pull|show|list`. `list` labels results local or hosted and filters with `--local` or `--hosted`. `plural benchmark add|remove` edits membership locally.
- `plural run -t <task>|-b <benchmark>` with `-m <model> [-h <harness>]` or `-a <agent>`. The default Harness is `native`. Every run is a Job, local by default, recorded under `.plural/jobs/` with the version and content hash of every input. `--hosted` runs pushed revisions only.
- A push creates an immutable, private revision that is available immediately. Pushes are validated first, all-or-nothing, and duplicate-free; `--with-deps` pushes the dependency graph. Each revision carries a content-addressed package of its files, which `pull` restores. `pull` refuses to overwrite differing local files unless `--force`, which keeps a backup.
- `plural auth login|logout|status|scope`. `plural auth scope` selects account or project scope after checking it with the service, keeps the organization context, and never changes what the credential may do. A push is refused when the scope and the checkout's project binding disagree.
- `plural project init <name>` works offline. `--push` creates or connects the private hosted project and selects it.
- `plural models list [--provider]` lists the models the organization allows.
- The server rejects a package whose bytes do not match its digest, or that contains a file that looks like a credential or a path that escapes the archive, using the same rules as the CLI.
- An API key limited to one project can reach only that project and cannot create projects.
- A Verifier with the default runtime scores inside the Task Environment. A runtime that sets its own provider, image, network, resources, or timeout uses that sandbox instead.
- Saving a version from the UI, the CLI, or the SDK makes it current. Files on disk are the working copy until they are pushed. The UI increments the last version number.
- Missing Agent keys and vendor model credentials name the environment variables that are absent and leave their values out of the error.

### Added

- `initial()` marks the State fields a Task may set before an episode, including constraints such as length and pattern. Unmarked fields stay episode progress and cannot be supplied as `initial_state`.
- Harbor ATIF documents normalize into the same trajectory events as native traces. Reward and verifier scores stay beside the trajectory.
- `score_from_rewards` turns a named rewarder, or the episode reward total, into a Verifier score.
- `plural job rerun` and `plural trial rerun` run the pinned inputs again as a new Job linked to the original. A hosted rerun is refused if the model catalog would resolve the Agent's model differently.
- `Workspace.get(kind, name)` loads a project resource from Python the way the CLI addresses it.
- Organizations can restrict which models their members run. Runs, reruns, and gateway calls enforce the restriction.
- `plural trial rescore` and `plural agent serve` are reserved.

### Removed

- `plural init`, `plural validate <file>`, `plural inspect`, `plural export`, `plural schemas`, `plural <kind> publish`, `plural benchmarks`, `plural job init|submit|watch`, `plural trial list|watch`, `plural review hosted-list|hosted-submit`, `plural models show`, and `plural harness schema`.
- `job.yaml` and `job.py` projects, `plural.project.Resolver`, `plural.load`, `plural.dump`, `plural.dumps`, and the Studio `publish` methods. Revisions no longer have a published status.

### Fixed

- A Python-authored Job with a deterministic Verifier can resume its own store. Its stored configuration was compared with a live callable and always reported `lock_incompatible`.
- A provider API key is never sent to the Plural gateway. The gateway URL is set only when a Plural API key is present.

## [0.14.0] - 2026-09-21

### Changed

- **0.14.0 break.** A Verifier produces a `score`. A step `reward` stays on the episode and never becomes that score. `VerifierOutput` and `VerifierResult` take `score`.
- `HarnessDefinition` is the public flattened schema. `Harness` stays the authoring base class. The internal wire model is `HarnessProtocol`.
- An episode ends with a declared stop reason. `Environment.step` returns the observation, reward, terminated flag, truncated flag, and info. Only the observation is shown to the Agent.

### Added

- `Task.definition()`, `Task.push()`, and `Task.delete()` publish a local Task the same way an Environment does. Push resolves each bound Environment and Verifier to its current published revision.
- `plural task init` writes `instruction.md`, `task.yaml`, and `resources/`, and asks before reusing a slug that already exists in the project.
- Session snapshots can be saved and redeployed as a directory bundle.

## [0.13.3] - 2026-09-16

### Changed

- **0.13.3 break.** Custom Harnesses are Python subclasses with one
  `run(task, agent, environment)` method. Plural discovers and hashes the class
  directory and writes standard result, trajectory, log, and TITO artifacts.
  Manual command, source, output, and transport declarations are removed.
- **0.13.2.** Hermes, Claude Code, and Codex attach with `Agent(harness="...")`
  and optional `harness_kwargs`. Plural installs the pinned CLI in the
  Environment Runtime and maps Job credentials. Custom Harnesses remain the
  escape hatch. Declared-only vendor recipes are rejected.
- **0.13.1.** Environment subclasses are Job-ready from the class file. Pass
  `runtime=`. Plural hashes that directory and runs `reset` and `@action`
  methods. `.package()` and user-written command adapters are gone.
- **0.13.0 break.** `Environment.runtime` is required. The defaults are a
  public network and `python:3.12-slim`. Use `Runtime.docker()`,
  `Runtime.local()`, or `Runtime.daytona()`.
- Deterministic verifiers are functions over an `Episode`. `EvidenceContract`
  is removed. State is always agent-invisible; `hidden()` is gone.
- Live Jobs require `client=Client()` or `api_key=`. Model auth is not
  `Agent.secret_names`. CLI live runs need `plural auth login` or `--api-key`.

### Added

- Reorganize documentation into a concise path from the first evaluation
  through Runtime providers, versioning, and RL data capture.
- Add end-to-end support queue and Wordle tutorials plus dedicated Python,
  CLI, and YAML guides.

### Fixed

- Pass resolved model identifiers to native Harness execution.
- Reject Agent secret grants that are not declared by the selected Harness.
- Fail-closed Task, Runtime, Agent, and Job errors name the object, the rule,
  and the fix.

## [0.12.1] - 2026-09-13

### Fixed

- Replace leaked advanced Harness internals with one plain public `Harness`
  value whose executable source is locked and compiled only inside execution.
- Keep Harness and Agent YAML, CLI scaffolds, generated schemas, and current
  documentation free of internal transport and content-lock structures.

## [0.12.0] - 2026-09-13

### Added

- Plain public `Environment`, `Runtime`, `Agent`, `Task`, `Benchmark`, `Job`,
  and `Verifier` APIs with one catalog-backed model field and one optional
  Agent harness.
- Lossless Python/YAML project serialization, explicit project model catalogs,
  and local-first `init`, `validate`, `inspect`, `export`, `run`, `models`, and
  `benchmarks` CLI workflows.
- Immutable semantic Benchmark versions, ordered Task pins, structured diffs,
  dependency exports, and per-Agent leaderboard aggregates.
- Normalized Job/Trial/execution bundles with artifact manifests, model and
  Benchmark provenance, provider-neutral trajectories, and Mercor imports.

### Changed

- Python SDK objects now define all field names, defaults, validation, YAML,
  generated schemas, CLI behavior, and hosted payloads.
- Runtime retries are stored under `trials/{trial_id}/executions/{id}` while
  preserving read-only support for existing local `attempts` directories.
- Native chat/action harness selection is inferred when an Agent omits its
  harness; protocol versions remain internal.

### Removed

- Public `*Definition`, `*Binding`, `WeightedVerifier`, `TaskFile`,
  `BenchmarkFile`, `JobFile`, and `native_*_v1` authoring APIs.
- Hosted-by-default beginner execution and the parallel SDK/YAML/CLI domain
  models.

## [0.11.0] - 2026-09-11

### Added

- `EvidenceContract` on every Verifier kind. `TaskDefinition` and hosted task
  revision create fail closed when observation or state paths are absent from
  the Environment schemas. Verifier sandboxes receive a filtered
  `environment_view`.
- `HarnessGrant` (formerly `HarnessStamp`) records the Environment ceiling on
  harness tools for one Trial. Denied tools are injected before the first turn
  and soft-denied at runtime.

### Changed

- Schema-v2 `EnvironmentManifest` / `HarnessManifest` are now
  `EnvironmentDefinition` / `HarnessDefinition`. `Environment.definition()`
  replaces `.manifest()`. Harness packages dump the `definition` key and still
  load the 0.10 `manifest` key.
- A Harness wraps the Agent-side LLM. Environment native actions stay on the
  Trial request. The Environment may only subtract harness tools; restricted or
  unknown harness tools return feedback and the Trial continues.

### Migration

- Rename `manifest:` to `definition:` in `harness.yaml` and hosted harness
  payloads. The loader warns once on the old key.
- Replace `resolve_trial_harness_stamp` / `HarnessStamp` with
  `resolve_trial_harness_grant` / `HarnessGrant`.
- Move deterministic `required_artifacts` into `evidence.artifacts` (the old
  field remains a load alias).

## [0.10.0] - 2026-09-10

### Added

- Schema-v2 `Environment`, `Task`, deterministic/agent/human `Verifier`,
  `AgentDefinition`, cross-environment `BenchmarkDefinition`, `Job`, `Trial`,
  and retrying `TrialExecution` contracts with immutable revision hashes.
- Environment-directed bounded execution, append-only live progress events,
  human-review waits, train-only Rewarders, and artifact-backed exact TITO
  records.
- Canonical parent/revision publishing APIs and CLI workflows for authoring,
  validating, running, watching, reviewing, and publishing the complete graph.

### Changed

- Environments now own actions, hidden state and observations, resources,
  runtime/network/secrets policy, and train-only Rewarders. Tasks inject one
  Environment revision and weighted Verifier revisions.
- Jobs select either a Task or Benchmark and expand Agents × Tasks × attempts;
  Environment placement remains authoritative while Job concurrency and retry
  settings control scheduling.
- `plural run` now validates and synchronizes the complete canonical revision
  graph, submits a hosted Job with stable idempotency, and watches hosted events
  by default. `--offline` and `--private` explicitly retain local execution.
- Trace schema v3 records exact provenance, run mode, verifier/review outcomes,
  reward events, and artifact references.

### Removed

- Environment-owned tasks/final scorers, `AgentTemplate`/`AgentInstance`,
  `TaskData`/`TaskDataset`, the legacy Benchmark runner, and parallel v1/v2
  execution paths.

## [0.9.0] - 2026-09-09

### Changed

- Foundation rewrite: environments own native actions and runtime; harnesses
  are stamped and capability-restricted; agents split into templates and
  instances; traces are schema 2.0.0 (`Turn` / `ActionStep`).
- `@tool` is `@action`. `AgentSpec` and `EnvironmentCommand` are deleted.
- Secure defaults: `network=none`, local excluded. Unsatisfiable requirements
  fail in `resolve_effective_policy()` before launch.
- Declared harnesses (`hermes`, `claude-code`, `codex`, `cursor`) cannot run.
  The native runner (`native.chat.v1`, `native.actions.v1`) is the only
  runnable executor.

### Removed

- Backward-compatible aliases, `_migrate_legacy_trace`, and v1 trace schema.

## [0.8.0] - 2026-09-09

### Added

- `hidden()` marks a `State` field as agent-invisible. The flag is stored on
  the JSON Schema as `x-plural-hidden` so studio can show visibility.
- Alpha v1 package domain for immutable Environment, Harness, Agent, Benchmark,
  Job, Trial, lock, receipt, verifier, artifact, retry, and runtime contracts.
- `plural` Typer CLI for device auth/context, package scaffolding and
  validation, deterministic dry runs, local job persistence/control, and
  runtime inspection. Job registration and result upload are opt-in
  (`--sync` / `plural job upload`). Organization and project listing are
  not implemented yet.
- Provider-neutral Harness JSONL protocol, built-in chat/tool/code profiles,
  narrow ACP v1 and separately installed Claude Code/Codex/Hermes adapters,
  deterministic archive retrieval, and exact artifact contracts.
- Local development, Docker, Daytona, and entry-point sandbox providers with
  capability preflight, cancellation, cleanup, isolated verifier regrade, and
  self-reported execution receipts.
- Generated package/CLI JSON Schemas, generated CLI command reference, drift
  checks, security/operations/migration documentation, and offline execution
  examples.

### Changed

- `Observation` is the per-action view returned by `reset` / `step`.
  `State` is the persistent environment object; durable structures live there.
- `Benchmark` is a reusable definition (`name`, `primary_metric`). Each
  `.run()` is a report attached as a hosted run. Win rates compare the
  chosen metric. Pushing a report uploads episode traces with `run_group_id`.
- Legacy `Benchmark.repeats` and `TaskDataset` remain compatible. New
  `JobSpec.n_attempts` names independent Trial repetitions; execution retries
  are tracked separately without changing Trial identity.

## [0.7.4] - 2026-09-02

### Added

- Environment `description`, `readme`, `guardrails`, and `skills` with empty
  defaults. Observation and state JSON schemas come from the generic models.
- Hosted environment manifests now include those schemas, guardrails, skills,
  overridden hooks, and the default context policy.

## [0.7.3] - 2026-09-02

### Added

- `Client.create(x)` and `Client.update(x)` for environments, traces, and
  benchmarks. Environments, agents, and benchmarks are addressed by
  project-unique slug; traces stay id-based.
- `env.create(client)` and `env.update(client)` aliases.

### Changed

- Duplicate environment, agent, or benchmark slugs now conflict instead of
  being uniquified with a suffix.
- `client.push` / `env.push` upsert by slug instead of creating a new row
  when the name already exists.

## [0.7.2] - 2026-09-02

### Added

- `Client.push(x)` syncs a local `Environment`, `Trace`, `Benchmark` (after
  `run()`), or `Report` to the hosted project. Agents are created with
  `client.agents.create(...)` and are not pushable.
- `env.push(client)` remains as an alias for `client.push(env)`.

## [0.7.1] - 2026-09-02

### Added

- Studio APIs on `Client` for hosted environments, agents, benchmarks, and
  traces. Account API keys require `project=` or `PLURAL_PROJECT`; project
  keys already know the project.
- `Environment.push(client)` creates or updates a local environment on a
  Plural project.
- `client.agents.get(...).invoke(prompt)` reads a hosted agent and calls it
  through the gateway.

## [0.6.1] - 2026-08-26

### Added

- `Client.is_authenticated()` probes each configured provider and reports
  whether credentials are accepted.

### Changed

- The high-level client is now `Client`. Import it with
  `from plural import Client`. `Plural` remains as a backward-compatible alias.

## [0.6.0] - 2026-08-25

### Changed

- Rename the library, GitHub repository, and PyPI project from `enroute` to
  `plural`. The project now lives at `lastlabs-ai/plural`. The client is
  `Plural`, errors are `PluralError`, environment policies are `PluralPolicy`,
  and the default env var / trace directory are `PLURAL_API_KEY` and `.plural`.
  `ENROUTE_API_KEY` is still read as a fallback.

## [0.5.1] - 2026-08-24

### Fixed

- Refresh model catalog list prices for DeepSeek V4 Flash, Gemini 3.7 Flash,
  GPT-5.6, and GPT-5.6 Sol.

## [0.5.0] - 2026-08-24

### Added

- Wordle `--host mlx` / `--mlx` talks to `mlx_lm.server` on
  `http://127.0.0.1:8080/v1`. Live runs print the harness the policy saw
  and write `wordle-summary.json` plus the full episode trace.
- Runnable offline benchmark examples now cover both model IDs and arbitrary
  policy factories with versioned `TaskDataset` inputs, persisted episode
  traces, and Markdown/JSON reports.
- Library and Twitter example guides, plus deterministic Twitter
  `wait_for_engagement` for an achievable delayed-likes task.
- Executable Wordle, Library, and Twitter notebooks covering environment
  authoring, scored traces, training returns, versioned tasks, and benchmarks.
- Synchronous environment policy APIs: the `Policy` protocol,
  `EnroutePolicy`, `ScriptedPolicy`, and `Environment.run_episode()`.
  `Benchmark.from_policies()` accepts named fresh-policy factories for
  arbitrary policy comparisons without an Enroute client.
- Explicit episode lifecycle and stop APIs: `EpisodeState`, `EpisodeError`,
  `StopReason`, and `Environment.episode_state`. Invalid reset/step/messages/
  close sequences are guarded.
- Deterministic replay APIs: `replay_actions()`, `verify_replay()`,
  `ReplayResult`, and `ReplayMismatch`, with fingerprint, observation,
  transition, snapshot, and final-stop verification.
- `TaskDataset` for versioned benchmark inputs, plus the `TraceDataset` alias
  and declarative `TraceFilter` for rollout/production trace collections.
- Benchmark provenance/report types: `CaseKey`, `CaseResult`, `WinRatePair`,
  `ModelStats`, `RunManifest`, `TaskSetMetadata`, and `TaskDatasetMetadata`.
  Reports now include per-case provenance, failure buckets, descriptive reward
  uncertainty, and run metadata.
- Benchmark environment/runtime factories: `environment_factory` creates a
  fresh environment when `spawn()` cannot reproduce required constructors or
  stateful dynamic closures, while `runtime_factory` creates a fresh
  synchronous sandbox, remote, or custom runtime for each job.
- Optional `trace_writer` persistence for `Benchmark.from_policies()`.
  Successful and failed episode traces are recorded when a caller-owned writer
  is supplied.
- Trace lineage and classification fields: `trace_kind`, `parent_trace_id`,
  `episode_trace_id`, and `stop_reason`; decisions now include `decision_id`
  and zero-based `index`. `TraceContext` links optional child LLM-call traces
  to an episode.
- Text-action helpers `TEXT_ACTION`, `normalize_action()`, `is_text_action()`,
  and `is_tool_action()`; text-only responses are recorded as `respond`
  actions and stop with `policy_stop`.
- Public `ActionResult` and the `Environment.apply_action()` author hook for
  scalar, text, and custom action semantics.
- `trace_json_schema()` for loading the packaged canonical JSON Schema.
  `scripts/generate_trace_schema.py` generates and checks identical packaged,
  repository, and documentation mirrors from the Python `Trace` model.

### Changed

- After each `step`, the next observation is appended to `env.messages()`
  so the policy sees the same board the decision recorded, not only the
  last tool JSON.
- `Environment.step()` is now framework-owned and rejects subclass overrides.
  It centrally records responses and decisions, manages tool messages/errors,
  merges `ActionResult.info`, and advances lifecycle state. Tool environments
  retain the default dispatch behavior; custom actions override
  `apply_action()`.
- Environment types live in their own modules (`task`, `step`, `rollout`,
  `episode`, `tool`, `action`). `from enroute.environments.env import
  TaskData` still works.
- `Environment.snapshot()` now returns `None` by default. State is persisted
  only when an environment explicitly returns a trace-safe snapshot.
- `Environment.fingerprint()` now hashes tool, scorer, and hook implementation
  bodies, configured callable-object/closure state, and
  `fingerprint_payload()`, in addition to `max_turns`, instructions, type
  contracts, schemas, weights, and standard environment fields.
- Environment authors can override `fingerprint_payload()` for
  behavior-affecting constructor or external configuration that is not
  represented elsewhere. Payloads must be deterministic and must not contain
  secrets.
- Environment rollout persists exactly one episode trace by default.
  `record_llm_traces=True` opts into separately persisted, linked child LLM
  traces; policy calls otherwise remain inside episode decisions.
- `TaskData.expected` is scorer-only and is no longer copied into episode
  trace metadata. Deterministic replay that needs this hidden value must
  receive the original `TaskData` explicitly.
- `Trace.transitions(source=...)` now aligns reward selection with
  `decision_rewards()` / `returns()`: `outcome`, `events`, or `both`.
- Trace dataset content hashes now cover full canonical trace serialization
  (`hash_version="2"`), and loads verify supported manifest hash versions.
  Task dataset hashes cover complete tasks, including sensitive `expected`
  labels and metadata, in task order, with required integrity-checked
  manifests. `content_hash` is a snapshot identity,
  `current_content_hash` recomputes current mutable content, and `save()`
  refreshes the snapshot.
- `Benchmark.run(dataset=...)` now consumes `TaskDataset`. Trace datasets are
  rollout/production outputs for analysis, export, and training artifacts.
- Benchmark manifests use the identity of the environments actually created
  for worker jobs, include an order-sensitive `task_set` hash for task
  datasets, explicit tasks, and environment-provided tasks, and record
  `runtime_fingerprints`. Stale mutated `TaskDataset` inputs are rejected.
- Pairwise benchmark win rates are now aligned by `(task_id, repeat)` rather
  than concurrent completion order. Failed or unscored pairs are excluded
  and counted; ties count as half a win.
- Benchmark cost and latency statistics aggregate episode-total metrics.
  `Report.compare()` accepts a non-negative absolute reward `tolerance`,
  validates compatible environment/runtime/task provenance by default, and
  supports `allow_incompatible=True`. `Report.manifest` remains optional when
  loading legacy reports.
- Default content redaction now also removes environment task input, state
  snapshots, decision observations, decision request/response content, and
  text-action payloads.
- Every `StopReason` now enters the `stopped` lifecycle state; only
  `messages()` and `close_episode()` remain valid until close. Policy, action,
  step, and scorer exceptions close the trace as `failed` with stop reason
  `failure`.
- Pre-1.0/v0.4 traces without `trace_kind` are migrated on load. Episode kind
  and lineage are inferred, and missing decision indexes/ids are generated
  deterministically. Replay now rejects traces marked as redacted.

## [0.4.0] - 2026-08-21

### Added

- Gym-shaped environments: subclass `Environment`, decorate methods with
  `@tool`, and use `reset` / `step` / `close_episode` alongside `rollout()`.
  One rollout is one episode; the model is passed in, not baked into the
  environment. The default `step` dispatches tools and records a decision.
- Episode traces: optional `Decision` steps (observation, model context, parsed
  action, tool results, reward events) plus `initial_state`, `final_state`,
  `model`, `metrics`, `terminated`, `truncated`, and `environment_fingerprint`.
  `Trace.transitions()` flattens an episode for downstream analysis. Production
  `llm` / `tool` / `event` steps still round-trip.
- Simulated Twitter account example (`examples/environment/twitter`) with
  person-complete tools and pluggable goals.
- `Trace.credit()` (late reward on the episode or one decision) and
  `Trace.returns(gamma=…)` for discounted credit assignment. Reward is not
  assumed per decision — research-then-answer uses a terminal scorer; likes
  that arrive later use `credit`.
- Library example (`examples/environment/library`): search / read / answer,
  the start-to-finish RL handoff.
- Wordle example (`examples/environment/wordle`): `WordleEnv` owns the secret,
  official word lists, `guess`, board observations, and rewards. The model
  is only the policy. The example plays via `reset` / `step` (Gymnasium /
  OpenEnv); `rollout()` stays as convenience.
- `Observation` and `State` types (`Environment[ObsT, StateT]`). Nested
  `@tool` calls are recorded as `ToolCallStep.children` for hierarchical
  credit later. Library `research` is the demo.

### Changed

- `World` / `BaseWorld` / `world=` are gone. Write
  `class WordleEnv(Environment[WordleObservation, WordleState])` and put
  episode data on `self.state`. `Rollout.env` replaces `Rollout.world`.
  Concurrent episodes use `env.spawn()` (Benchmark does this automatically).
  Drive agents with `reset` / `step` / `rollout`; `observe` is an author hook.

## [0.3.4] - 2026-08-18

### Added

- `StreamDelta.reasoning_started` and `reasoning_finished` mark the bounds of a
  thinking block, including when Anthropic encrypts the tokens and sends empty
  `thinking_delta` events. A UI can show a thinking indicator the same way
  Cursor does, even when there is no readable text. Anthropic requests ask for
  adaptive thinking by default so those bounds actually arrive.

## [0.3.3] - 2026-08-18

### Added

- `Message.reasoning` and `StreamDelta.reasoning` surface thinking-model output,
  read from `/v1/responses` on OpenAI, `reasoning`/`reasoning_content` on other
  OpenAI-compatible hosts, `thinking` blocks on Anthropic, `thought` parts on
  Gemini, and `reasoningContent` on Bedrock. `reasoning_signature` carries the
  host's attestation so a thinking block can be replayed on the next turn.
- OpenAI requests now use `/v1/responses` by default. Chat Completions rejects
  function tools on every current model and never reports reasoning; Responses
  streams both. A request that needs `stop`, `seed`, or a `max_tokens` below 16
  stays on Chat Completions. Pin `transport="chat"` or `transport="responses"`
  to force one endpoint.
- `response_format` now works on every host. Gemini uses its native
  `responseSchema`; Anthropic and Bedrock force a single-tool call whose input
  schema is the requested schema and unwrap the result into message content.
- `tool_choice` is translated for Anthropic and Bedrock.
- A capabilities guide covering streaming, tool calling, structured output, and
  reasoning.

### Changed

- Gemini requests ask for thought summaries (`includeThoughts`) so a thinking
  model is not silent for seconds before the first text delta.

### Fixed

- Anthropic streams now emit tool calls. `content_block_start` and
  `input_json_delta` were dropped, so tool calling silently produced nothing
  when `stream=True`.
- Bedrock streams now emit tool calls and reasoning from `contentBlockStart` and
  `contentBlockDelta`.
- Gemini streams now emit tool calls; `functionCall` parts were dropped.
- Failed streaming requests report the host's error instead of an httpx
  "Attempted to access streaming response content" message, which masked real
  4xx bodies on Anthropic, Google, and Bedrock.
- OpenAI-compatible hosts that 400 on `max_tokens` are retried with
  `max_completion_tokens`, and reasoning models that reject `temperature` or
  `top_p` are retried without them. Both rejections are remembered per model.

## [0.3.1] - 2026-08-18

### Added

- `StreamChunk.to_openai()` so a hosted gateway can emit one OpenAI Chat Completions
  SSE shape from every host. `raw` stays on the chunk for debugging and is not
  part of the client contract.
- Live stream smoke tests that pin `provider.only` for each configured key.

### Fixed

- Anthropic streams now carry `input_tokens` from `message_start` onto the usage
  chunk, so a streamed prompt is billed at the real token count.
- OpenAI-compatible hosts that 400 on `stream_options` are retried without it.

## [0.1.0] - 2026-08-13

### Added

- Initial `enroute` package: unified LLM routing with traces, environments, and benchmarks.
- Native httpx providers for OpenAI-compatible APIs, Anthropic, and Google.
- `Enroute` client with hosted-gateway mode (`ENROUTE_API_KEY`) and BYOK `providers={...}`.
- Routing policies, fallbacks, retries, model catalog, and local cost estimation.
- Tracing with JSONL/SQLite/OTel sinks, redaction, sampling, and late labels.
- Environments (tasks, tools, scorers), versioned datasets, and benchmark reports.
- Docs site (MkDocs) and cookbook-style routing examples.

[Unreleased]: https://github.com/lastlabs-ai/plural/compare/v0.41.0...HEAD
[0.41.0]: https://github.com/lastlabs-ai/plural/compare/v0.40.0...v0.41.0
[0.40.0]: https://github.com/lastlabs-ai/plural/compare/v0.39.0...v0.40.0
[0.39.0]: https://github.com/lastlabs-ai/plural/compare/v0.38.0...v0.39.0
[0.38.0]: https://github.com/lastlabs-ai/plural/compare/v0.37.0...v0.38.0
[0.37.0]: https://github.com/lastlabs-ai/plural/compare/v0.36.0...v0.37.0
[0.36.0]: https://github.com/lastlabs-ai/plural/compare/v0.35.0...v0.36.0
[0.35.0]: https://github.com/lastlabs-ai/plural/compare/v0.34.0...v0.35.0
[0.34.0]: https://github.com/lastlabs-ai/plural/compare/v0.33.0...v0.34.0
[0.33.0]: https://github.com/lastlabs-ai/plural/compare/v0.32.0...v0.33.0
[0.32.0]: https://github.com/lastlabs-ai/plural/compare/v0.31.0...v0.32.0
[0.31.0]: https://github.com/lastlabs-ai/plural/compare/v0.30.1...v0.31.0
[0.30.1]: https://github.com/lastlabs-ai/plural/compare/v0.30.0...v0.30.1
[0.30.0]: https://github.com/lastlabs-ai/plural/compare/v0.29.1...v0.30.0
[0.29.1]: https://github.com/lastlabs-ai/plural/compare/v0.29.0...v0.29.1
[0.29.0]: https://github.com/lastlabs-ai/plural/compare/v0.28.0...v0.29.0
[0.28.0]: https://github.com/lastlabs-ai/plural/compare/v0.27.0...v0.28.0
[0.27.0]: https://github.com/lastlabs-ai/plural/compare/v0.26.0...v0.27.0
[0.26.0]: https://github.com/lastlabs-ai/plural/compare/v0.25.1...v0.26.0
[0.25.1]: https://github.com/lastlabs-ai/plural/compare/v0.25.0...v0.25.1
[0.25.0]: https://github.com/lastlabs-ai/plural/compare/v0.24.1...v0.25.0
[0.24.1]: https://github.com/lastlabs-ai/plural/compare/v0.24.0...v0.24.1
[0.24.0]: https://github.com/lastlabs-ai/plural/compare/v0.23.1...v0.24.0
[0.23.1]: https://github.com/lastlabs-ai/plural/compare/v0.23.0...v0.23.1
[0.23.0]: https://github.com/lastlabs-ai/plural/compare/v0.22.1...v0.23.0
[0.14.1]: https://github.com/lastlabs-ai/plural/compare/v0.14.0...HEAD
[0.14.0]: https://github.com/lastlabs-ai/plural/releases/tag/v0.14.0
[0.13.3]: https://github.com/lastlabs-ai/plural/releases/tag/v0.13.3
[0.12.1]: https://github.com/lastlabs-ai/plural/releases/tag/v0.12.1
[0.12.0]: https://github.com/lastlabs-ai/plural/releases/tag/v0.12.0
[0.8.0]: https://github.com/lastlabs-ai/plural/releases/tag/v0.8.0
[0.7.4]: https://github.com/lastlabs-ai/plural/releases/tag/v0.7.4
[0.7.3]: https://github.com/lastlabs-ai/plural/releases/tag/v0.7.3
[0.7.2]: https://github.com/lastlabs-ai/plural/releases/tag/v0.7.2
[0.7.1]: https://github.com/lastlabs-ai/plural/releases/tag/v0.7.1
[0.6.1]: https://github.com/lastlabs-ai/plural/releases/tag/v0.6.1
[0.6.0]: https://github.com/lastlabs-ai/plural/releases/tag/v0.6.0
[0.5.1]: https://github.com/lastlabs-ai/plural/releases/tag/v0.5.1
[0.5.0]: https://github.com/lastlabs-ai/plural/releases/tag/v0.5.0
[0.4.0]: https://github.com/lastlabs-ai/plural/releases/tag/v0.4.0
[0.3.4]: https://github.com/lastlabs-ai/plural/releases/tag/v0.3.4
[0.3.3]: https://github.com/lastlabs-ai/plural/releases/tag/v0.3.3
[0.3.1]: https://github.com/lastlabs-ai/plural/releases/tag/v0.3.1
[0.1.0]: https://github.com/lastlabs-ai/plural/releases/tag/v0.1.0
