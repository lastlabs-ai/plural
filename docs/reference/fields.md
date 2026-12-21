---
route: /docs/reference/fields
title: "Field catalog"
order: 205
description: "Post-resolution constructor schemas generated from the current Plural models."
audience: all
nav: true
nav_group: Reference
---
# Field catalog

Use this catalog after the conceptual guides. It is generated from the post-resolution Pydantic constructor models, including nested types. Required fields have no usable default. Custom cross-field validators also apply.

These schemas describe resolved object values, not Python references, source materialization, runtime capability checks, or side effects. The imperative public `Job` constructor is omitted because it is not a Pydantic model; use the [Run an evaluation guide](../running/jobs.md) for its source, Agent, mode, attempt, concurrency, retry, planning, and run arguments. Methods and Client request types belong in the API reference.

For Python-authored Environments, `runtime` is a required Environment parameter. The resolved schema below lists it as optional because it also describes stored definitions; use the [Environments guide](../project/environments.md) when creating an Environment.

[Download the complete schemas](../assets/project-schemas.json).

## Find a contract

- [Environment](#environment)
- [Harness](#harness)
- [Task](#task)
- [CodeVerifier](#codeverifier)
- [JudgeVerifier](#judgeverifier)
- [HumanVerifier](#humanverifier)
- [Agent](#agent)
- [Benchmark](#benchmark)
- [AgentContext](#agentcontext)
- [AgentCredential](#agentcredential)
- [AppAction](#appaction)
- [AppDefinition](#appdefinition)
- [BenchmarkCategory](#benchmarkcategory)
- [BenchmarkScoring](#benchmarkscoring)
- [CalibrationBar](#calibrationbar)
- [Check](#check)
- [Checkpoint](#checkpoint)
- [CheckpointWorkspace](#checkpointworkspace)
- [Clock](#clock)
- [DeclarativeImage](#declarativeimage)
- [Resource](#resource)
- [Runtime](#runtime)
- [EvaluationTrack](#evaluationtrack)
- [Every](#every)
- [ExecutionLimits](#executionlimits)
- [ExecutionTarget](#executiontarget)
- [ExternalAgent](#externalagent)
- [FileDeclaration](#filedeclaration)
- [Guardrail](#guardrail)
- [HarnessCapability](#harnesscapability)
- [HarnessDefinition](#harnessdefinition)
- [HarnessPolicy](#harnesspolicy)
- [HarnessTool](#harnesstool)
- [Horizon](#horizon)
- [LiveBudgets](#livebudgets)
- [LiveSchedule](#liveschedule)
- [LiveSegmentHours](#livesegmenthours)
- [LiveSettings](#livesettings)
- [NetworkMode](#networkmode)
- [Party](#party)
- [ResourceRequirements](#resourcerequirements)
- [RuntimePackages](#runtimepackages)
- [RuntimeVariable](#runtimevariable)
- [SandboxCapability](#sandboxcapability)
- [Secret](#secret)
- [ToolOverride](#tooloverride)
- [VerifierRuntime](#verifierruntime)
- [VolumeVersion](#volumeversion)
- [Wake](#wake)

## Environment

Schema-v2 Environment: Apps composed with one Runtime and one set of limits.

- **`name`** — `string`; required. Constraints: `{"minLength": 1}`.
- **`version`** — `string`; optional. Default: `"0.1.0"`.
- **`description`** — `string`; optional. Default: `""`.
- **`overview`** — `string`; optional. Default: `""`.
- **`readme`** — `string`; optional. Default: `""`.
- **`apps`** — `array of AppDefinition`; optional. Default: `[]`.
- **`python`** — `string | null`; optional. Default: `null`.
- **`guardrails`** — `array of Guardrail`; optional. Default: `[]`.
- **`resources`** — `array of Resource`; optional. Default: `[]`.
- **`runtime`** — `Runtime`; optional.
- **`harness_policy`** — `HarnessPolicy`; optional.
- **`limits`** — `ExecutionLimits`; optional.
- **`party`** — `Party | null`; optional. Default: `null`. How many Agents share each episode, for a game such as poker. Leave it unset for an Environment one Agent works in alone.
- **`clock`** — `Clock | null`; optional. Default: `null`. Simulated time. With a clock the Environment offers a wait action, its Apps' scheduled events happen as time passes, and each observation starts with the time.
- **`horizon`** — `Horizon | null`; optional. Default: `null`. When the episode ends on its own: after sim_time clock units or max_steps steps, with stop reason horizon_reached.
- **`autonomous`** — `boolean`; optional. Default: `false`. The Agent runs until the horizon: a reply with no tool call waits rather than ending the episode. Needs a clock.
- **`wake`** — `Wake | null`; optional. Default: `null`. Run in real time: the built-in wait sleeps on the wall clock until an App's event, these scheduled times, the Agent's own wake_me, or the session's end wakes it. Adds wait, wake_me, and need.
- **`allow_finish`** — `boolean | null`; optional. Default: `null`. Whether the Agent may end the episode itself. Unset, it may unless the Environment is autonomous.
- **`checkpoint_every`** — `Every | null`; optional. Default: `null`. How often the Job saves a run checkpoint, every sim_time clock units or steps steps, so a Trial whose runner dies can be resumed.
- **`metadata`** — `object`; optional.

## Harness

Base class for an Agent interaction loop.

- **`config`** — `object`; optional.

## Task

One versioned unit of work in a Python-authored Environment.

- **`name`** — `string`; required. Constraints: `{"minLength": 1}`.
- **`title`** — `string | null`; optional. Default: `null`. Display name in the hosted project. Defaults to name.
- **`version`** — `string`; optional. Default: `"0.1.0"`.
- **`instructions`** — `string`; required. Constraints: `{"minLength": 1}`.
- **`goals`** — `array of string`; optional. Default: `[]`.
- **`info`** — `JSON value`; optional. Default: `null`.
- **`metadata`** — `object`; optional.
- **`environment`** — `JSON value`; required.
- **`verifiers`** — `array of CodeVerifier | JudgeVerifier | HumanVerifier`; optional. Default: `[]`.
- **`resources`** — `array of Resource`; optional. Default: `[]`.
- **`initial_state`** — `object`; optional.
- **`seat_instructions`** — `object`; optional.
- **`party_size`** — `integer | null`; optional. Default: `null`.
- **`competitive`** — `boolean`; optional. Default: `false`.
- **`expected`** — `JSON value`; optional. Default: `null`.
- **`from_checkpoint`** — `string | null`; optional. Default: `null`.
- **`checkpoint`** — `Checkpoint | null`; optional. Default: `null`.
- **`checkpoint_bundle`** — `string | null`; optional. Default: `null`.

## CodeVerifier

A program that grades an episode: ``run`` returns a value for each check.

- **`name`** — `string`; required. Constraints: `{"minLength": 1}`.
- **`version`** — `string`; optional. Default: `"0.1.0"`.
- **`checks`** — `array of Check`; optional. Default: `[]`.
- **`metadata`** — `object`; optional.
- **`secrets`** — `array of Secret`; optional. Default: `[]`.
- **`type`** — `"code"`; optional. Default: `"code"`.
- **`run`** — `JSON value`; optional. Default: `null`.
- **`reward`** — `JSON value`; optional. Default: `null`.
- **`hindsight`** — `JSON value`; optional. Default: `null`.
- **`measure`** — `JSON value`; optional. Default: `null`.
- **`measure_every`** — `Every | null`; optional. Default: `null`.
- **`runtime`** — `VerifierRuntime`; optional.
- **`result_path`** — `string`; optional. Default: `"verifier-result.json"`.
- **`evidence_required`** — `boolean`; optional. Default: `false`.

## JudgeVerifier

A model that answers each check as one question about the episode.

- **`name`** — `string`; required. Constraints: `{"minLength": 1}`.
- **`version`** — `string`; optional. Default: `"0.1.0"`.
- **`checks`** — `array of Check`; optional. Default: `[]`.
- **`metadata`** — `object`; optional.
- **`secrets`** — `array of Secret`; optional. Default: `[]`.
- **`type`** — `"judge"`; optional. Default: `"judge"`.
- **`model`** — `string`; required. Constraints: `{"minLength": 1}`.
- **`instructions`** — `string`; optional. Default: `""`.
- **`looks_at`** — `array of string`; optional. Default: `[]`.
- **`calibration`** — `CalibrationBar | null`; optional. Default: `null`.
- **`runtime`** — `VerifierRuntime`; optional.

## HumanVerifier

A person grades the checks as a form, in ``plural trial review``.

- **`name`** — `string`; required. Constraints: `{"minLength": 1}`.
- **`version`** — `string`; optional. Default: `"0.1.0"`.
- **`checks`** — `array of Check`; optional. Default: `[]`.
- **`metadata`** — `object`; optional.
- **`secrets`** — `array of Secret`; optional. Default: `[]`.
- **`type`** — `"human"`; optional. Default: `"human"`.
- **`instructions`** — `string`; optional. Default: `""`.

## Agent

A catalog-backed model and its optional execution harness.

- **`model`** — `string`; required. Constraints: `{"minLength": 1}`.
- **`name`** — `string`; optional. Default: `""`.
- **`title`** — `string | null`; optional. Default: `null`. Display name in the hosted project. Defaults to name.
- **`version`** — `string`; optional. Default: `"0.1.0"`.
- **`provider`** — `string | null`; optional. Default: `null`.
- **`instructions`** — `string`; optional. Default: `""`.
- **`fallback_models`** — `array of string`; optional. Default: `[]`.
- **`temperature`** — `number | null`; optional. Default: `null`.
- **`max_tokens`** — `integer | null`; optional. Default: `null`.
- **`harness`** — `HarnessDefinition | Harness | string | null`; optional. Default: `null`.
- **`harness_config`** — `object`; optional. Options for the Agent's Harness. A built-in Harness validates them; a custom one reads them in self.config, over its own config. context chooses one of the Harness's context strategies: {strategy: window | summarize | none, max_tokens, keep_last_turns}.
- **`auth`** — `"environment" | "api_key" | "oauth" | "none"`; optional. Default: `"environment"`. How the Harness authenticates to the model; none when it calls no model.
- **`secrets`** — `array of string`; optional. Default: `[]`. Names of the Harness's declared secrets this Agent grants it.
- **`endpoint`** — `string | null`; optional. Default: `null`.
- **`endpoint_key`** — `string | null`; optional. Default: `null`.
- **`external`** — `ExternalAgent | null`; optional. Default: `null`.
- **`credentials`** — `object`; optional.
- **`tool_overrides`** — `object`; optional. How the Environment's tools are described to the model, by tool name: a new description, or hidden: true. The Environment itself is unchanged.
- **`volume`** — `boolean`; optional. Default: `false`. Give the Agent a Volume: a persistent /memory folder, saved as a new version at the end of each segment of a live run.
- **`metadata`** — `object`; optional.

## Benchmark

A semantic version that pins an ordered set of Tasks.

- **`seatings`** — `"rotate" | "fixed"`; optional. Default: `"rotate"`.
- **`opponents`** — `array of string`; optional. Default: `[]`.
- **`categories`** — `array of BenchmarkCategory`; optional. Default: `[]`.
- **`scoring`** — `BenchmarkScoring`; optional.
- **`tracks`** — `array of EvaluationTrack`; optional. Default: `[]`.
- **`default_view`** — `"models" | "agents"`; optional. Default: `"agents"`.
- **`purpose`** — `string`; optional. Default: `""`.
- **`success`** — `string`; optional. Default: `""`.
- **`limitations`** — `array of string`; optional. Default: `[]`.
- **`license`** — `string`; optional. Default: `""`.
- **`forked_from`** — `string | null`; optional. Default: `null`.
- **`canary`** — `string | null`; optional. Default: `null`.
- **`live`** — `LiveSettings | null`; optional. Default: `null`. Run the Benchmark live: a roster of Agents, a schedule, and budgets.
- **`name`** — `string`; required. Constraints: `{"minLength": 1}`.
- **`title`** — `string | null`; optional. Default: `null`. Display name in the hosted project. Defaults to name.
- **`version`** — `string`; required.
- **`tasks`** — `array of Task`; required. Constraints: `{"minItems": 1}`.
- **`verifiers`** — `array of CodeVerifier | JudgeVerifier | HumanVerifier`; optional. Default: `[]`.
- **`primary_metric`** — `string`; optional. Default: `"score"`.
- **`description`** — `string`; optional. Default: `""`.
- **`metadata`** — `object`; optional.
- **`heldout`** — `array of string`; optional. Default: `[]`.

## AgentContext

What one Agent had seen through observation *k*, in a Harness-neutral form.

- **`messages`** — `array of object`; optional.
- **`turn`** — `integer`; optional. Default: `0`.
- **`tools_used`** — `array of string`; optional.
- **`source`** — `"recorded" | "steps" | "reported"`; optional. Default: `"steps"`.
- **`summary`** — `string | null`; optional. Default: `null`.
- **`memory`** — `JSON value`; optional. Default: `null`.
- **`compaction`** — `array of JSON value | null`; optional. Default: `null`.

## AgentCredential

A credential this Agent supplies to the Apps it works with.

- **`scopes`** — `array of string`; optional. Default: `[]`.
- **`description`** — `string`; optional. Default: `""`.

## AppAction

One move an App offers the Agent.

- **`name`** — `string`; required. Constraints: `{"maxLength": 128, "minLength": 1}`.
- **`description`** — `string`; optional. Default: `""`.
- **`parameters`** — `object`; optional.
- **`mutates_state`** — `boolean`; optional. Default: `true`.
- **`timeout_seconds`** — `number`; optional. Default: `30`. Constraints: `{"exclusiveMinimum": 0}`.
- **`binding`** — `object`; optional.

## AppDefinition

One App inside an Environment.

- **`name`** — `string`; required.
- **`kind`** — `"python" | "mcp" | "openapi" | "replay"`; optional. Default: `"python"`.
- **`description`** — `string`; optional. Default: `""`.
- **`python`** — `string | null`; optional. Default: `null`.
- **`config`** — `object`; optional.
- **`actions`** — `array of AppAction`; optional. Default: `[]`.
- **`secrets`** — `array of Secret`; optional. Default: `[]`.
- **`credentials`** — `array of Secret`; optional. Default: `[]`.
- **`state_schema`** — `object`; optional.
- **`has_reset`** — `boolean`; optional. Default: `false`.
- **`has_snapshot`** — `boolean`; optional. Default: `false`.
- **`control`** — `"owned" | "sandboxed" | "live" | "replayed"`; optional. Default: `"owned"`.
- **`unrestorable`** — `string | null`; optional. Default: `null`.
- **`external_state`** — `boolean`; optional. Default: `false`.

## BenchmarkCategory

A named group of Tasks, scored together in results.

- **`id`** — `string`; required.
- **`name`** — `string`; required. Constraints: `{"minLength": 1}`.
- **`description`** — `string`; optional. Default: `""`.
- **`tasks`** — `array of string`; required. Constraints: `{"minItems": 1}`.
- **`taxonomy`** — `string | null`; optional. Default: `null`.

## BenchmarkScoring

How a release turns attempts into one score per configuration.

- **`metric`** — `string`; optional. Default: `"Score"`.
- **`description`** — `string`; optional. Default: `""`.
- **`aggregation`** — `"weighted_mean"`; optional. Default: `"weighted_mean"`.
- **`score_range`** — `array of JSON value`; optional. Default: `[0.0, 1.0]`. Constraints: `{"maxItems": 2, "minItems": 2}`.
- **`success_threshold`** — `number | null`; optional. Default: `1.0`.
- **`task_weights`** — `object`; optional.
- **`coverage_required`** — `number`; optional. Default: `1.0`. Constraints: `{"exclusiveMinimum": 0, "maximum": 1}`.
- **`agent_failure`** — `"zero" | "exclude"`; optional. Default: `"zero"`.
- **`infrastructure_error`** — `"exclude"`; optional. Default: `"exclude"`.
- **`harness_timeout`** — `"infrastructure_error" | "agent_failure"`; optional. Default: `"infrastructure_error"`.
- **`min_tasks_for_interval`** — `integer`; optional. Default: `5`. Constraints: `{"minimum": 2}`.
- **`integrity`** — `"report" | "exclude_critical" | "zero_critical"`; optional. Default: `"report"`.

## CalibrationBar

What a judge must reach to be calibrated, set per judge as ``calibration``.

- **`trials`** — `integer`; optional. Default: `20`. Constraints: `{"minimum": 1}`.
- **`agreement`** — `number`; optional. Default: `0.8`. Constraints: `{"exclusiveMinimum": 0, "maximum": 1}`.

## Check

One thing a Verifier grades: a pass/fail question, a scale, or a number.

- **`name`** — `string`; required. Constraints: `{"maxLength": 64, "minLength": 1}`.
- **`description`** — `string`; optional. Default: `""`.
- **`pass_fail`** — `boolean`; optional. Default: `false`.
- **`scale`** — `array of JSON value | null`; optional. Default: `null`.
- **`levels`** — `object`; optional.
- **`number`** — `string | boolean | null`; optional. Default: `null`.
- **`gate`** — `boolean`; optional. Default: `false`.
- **`target`** — `string | null`; optional. Default: `null`.
- **`direction`** — `"higher" | "lower"`; optional. Default: `"higher"`.
- **`over_time`** — `"final" | "mean" | "min" | "max" | "auc" | "time_to" | null`; optional. Default: `null`.
- **`threshold`** — `number | null`; optional. Default: `null`.
- **`seat_aggregate`** — `"mean" | "sum" | "min" | "max" | null`; optional. Default: `null`.
- **`uses_expected`** — `boolean`; optional. Default: `false`.

## Checkpoint

Everything needed to continue a Trial from after step ``step``.

- **`trial_id`** — `string`; required.
- **`job_id`** — `string`; optional. Default: `""`.
- **`step`** — `integer`; required. Constraints: `{"minimum": 0}`.
- **`name`** — `string | null`; optional. Default: `null`.
- **`task_digest`** — `string`; optional. Default: `""`.
- **`agent_digest`** — `string`; optional. Default: `""`.
- **`apps`** — `object`; optional.
- **`rng`** — `object`; optional.
- **`initial`** — `object`; optional.
- **`turns`** — `integer`; optional. Default: `0`.
- **`elapsed`** — `number`; optional. Default: `0.0`.
- **`observation`** — `JSON value`; optional. Default: `null`.
- **`rendered`** — `string`; optional. Default: `""`.
- **`workspace`** — `CheckpointWorkspace`; optional.
- **`volume`** — `VolumeVersion | null`; optional. Default: `null`.
- **`contexts`** — `object`; optional.
- **`warnings`** — `array of string`; optional.
- **`heldout`** — `boolean`; optional. Default: `false`.
- **`prefix_steps`** — `array of object`; optional.
- **`prefix_states`** — `array of object`; optional.
- **`prefix_metrics`** — `array of object`; optional.
- **`clock`** — `object | null`; optional. Default: `null`.
- **`personas`** — `array of object`; optional.

## CheckpointWorkspace

The workspace snapshot a checkpoint restores.

- **`available`** — `boolean`; optional. Default: `false`.
- **`commit`** — `string | null`; optional. Default: `null`.
- **`skipped`** — `array of string`; optional.
- **`problem`** — `string | null`; optional. Default: `null`.

## Clock

Simulated time, for a world that changes on its own.

- **`start`** — `number | string`; optional. Default: `0.0`.
- **`unit`** — `"second" | "minute" | "hour" | "day" | "week"`; optional. Default: `"day"`.
- **`pacing`** — `"agent_paced" | "event_driven"`; optional. Default: `"event_driven"`.

## DeclarativeImage

Portable subset of Daytona's declarative image builder.

- **`base`** — `string`; required. Constraints: `{"minLength": 1}`.
- **`pip_packages`** — `array of string`; optional. Default: `[]`.
- **`environment`** — `object`; optional.
- **`workdir`** — `string | null`; optional. Default: `null`.

## Resource

Data or application supplied by an Environment.

- **`kind`** — `"data" | "application" | "file"`; required.
- **`name`** — `string`; required. Constraints: `{"minLength": 1}`.
- **`path`** — `string | null`; optional. Default: `null`.
- **`uri`** — `string | null`; optional. Default: `null`.
- **`digest`** — `string | null`; optional. Default: `null`.
- **`content_type`** — `string`; optional. Default: `""`.
- **`config`** — `object`; optional.
- **`description`** — `string`; optional. Default: `""`.
- **`delivery`** — `"descriptor" | "source" | "inline" | "resolver" | "blob"`; optional. Default: `"descriptor"`.
- **`content`** — `string | null`; optional. Default: `null`.
- **`resolver`** — `string | null`; optional. Default: `null`.

## Runtime

Where an Environment runs: Docker, a trusted local process, or a remote sandbox.

- **`provider`** — `string`; optional. Default: `"docker"`. Constraints: `{"minLength": 1}`.
- **`ref`** — `string | null`; optional. Default: `null`. Slug of the project Runtime this configuration was copied from. The machine fields hold that Runtime's settings as of the copy; credentials come from the project Runtime when a Job starts.
- **`placement`** — `object`; optional.
- **`variables`** — `array of RuntimeVariable`; optional. Default: `[]`.
- **`image`** — `string | null`; optional. Default: `null`.
- **`snapshot`** — `string | null`; optional. Default: `null`.
- **`declarative_image`** — `DeclarativeImage | null`; optional. Default: `null`.
- **`build_context`** — `string | null`; optional. Default: `null`.
- **`dockerfile`** — `string | null`; optional. Default: `null`.
- **`network`** — `NetworkMode | null`; optional. Default: `null`. Egress during the episode. Unset, Plural chooses: a recorded run on a provider that enforces an allowlist gets one with the gateway's hosts, and any other run is public. Set public explicitly to keep the open internet.
- **`isolation`** — `"required" | "best_effort" | null`; optional. Default: `null`. Whether a Trial may run when the sandbox cannot keep the Agent away from the App host and Verifiers. Unset, it is required everywhere but the local Runtime. best_effort runs anyway and labels the Trial's isolation none.
- **`allowed_hosts`** — `array of string`; optional. Default: `[]`. Hosts the Runtime may reach when network is 'allowlist'.
- **`denied_hosts`** — `array of string`; optional. Default: `[]`. Hosts the Agent may not reach when network is 'open': host names (which cover their subdomains), wildcards such as *.example.com, IP addresses or CIDR ranges, and groups such as model_providers. Enforced inside the sandbox, on the Agent's OS user only; best effort on an open network. In environment.yaml, write network: {mode: open, deny: [...]}.
- **`compute`** — `ResourceRequirements`; optional. CPU, memory, storage, and process limits for the Runtime.
- **`packages`** — `RuntimePackages`; optional. Packages installed in the Runtime before an episode. In environment.yaml, list Python ones under python_packages. On the local Runtime they must already be installed.
- **`read_only_root`** — `boolean`; optional. Default: `false`.
- **`targets`** — `array of ExecutionTarget`; optional. Constraints: `{"uniqueItems": true}`.
- **`persistent`** — `boolean`; optional. Default: `false`.
- **`compose`** — `boolean`; optional. Default: `false`.
- **`extra_capabilities`** — `array of SandboxCapability`; optional. Default: `[]`. Constraints: `{"uniqueItems": true}`.
- **`timeout_seconds`** — `number`; optional. Default: `900`. Constraints: `{"exclusiveMinimum": 0}`.
- **`build_timeout_seconds`** — `number`; optional. Default: `600`. Constraints: `{"exclusiveMinimum": 0}`.
- **`allow_unsafe_local`** — `boolean`; optional. Default: `false`.

## EvaluationTrack

Versioned rules that make results on one track comparable.

- **`id`** — `string`; required.
- **`version`** — `string`; optional. Default: `"1.0.0"`.
- **`name`** — `string`; required. Constraints: `{"minLength": 1}`.
- **`kind`** — `"models" | "agents"`; required.
- **`description`** — `string`; optional. Default: `""`.
- **`attempts`** — `integer`; optional. Default: `1`. Constraints: `{"maximum": 32, "minimum": 1}`.
- **`max_retries`** — `integer`; optional. Default: `0`. Constraints: `{"maximum": 10, "minimum": 0}`.
- **`harnesses`** — `array of string`; optional. Default: `[]`.
- **`instructions`** — `"none" | "any"`; optional. Default: `"any"`.
- **`temperature`** — `number | null`; optional. Default: `null`.
- **`max_tokens`** — `integer | null`; optional. Default: `null`.
- **`tools`** — `string`; optional. Default: `"Environment actions only."`.
- **`max_turns`** — `integer | null`; optional. Default: `null`.
- **`max_seconds`** — `number | null`; optional. Default: `null`.
- **`max_cost_usd`** — `number | null`; optional. Default: `null`.

## Every

A period: every ``sim_time`` clock units, ``steps`` steps, or ``wall_seconds`` of real time.

- **`sim_time`** — `number | null`; optional. Default: `null`.
- **`steps`** — `integer | null`; optional. Default: `null`.
- **`wall_seconds`** — `number | null`; optional. Default: `null`.
- **`wall`** — `string`; optional. Constraints: `{"pattern": "^\\s*(\\d+(?:\\.\\d+)?)\\s*([smh])\\s*$"}`. A wall-clock period such as 30s, 15m, or 1h. Read as wall_seconds.

## ExecutionLimits

How long one episode may run.

- **`max_turns`** — `integer | null`; optional. Default: `null`. Turns the Agent may take. Null, the default, means no cap. Set any positive number to stop the run after that many actions.
- **`max_seconds`** — `number | null`; optional. Default: `600`. Seconds the episode may run. The default is 600, ten minutes. Null means no cap, which only a Task in a live Benchmark may have.
- **`max_cost_usd`** — `number | null`; optional. Default: `null`. Optional spending cap, in USD. Unset means no cost cap.
- **`workspace_snapshot_mib`** — `integer`; optional. Default: `512`. Constraints: `{"minimum": 0}`. MiB of the workspace the App host snapshots after each step, so a Trial can be forked from any step. Files past the cap are recorded as skipped. 0 turns snapshots off.

## ExecutionTarget

Execution isolation class.

Allowed values: `"local" | "docker" | "remote"`.


## ExternalAgent

An agent that already runs as a service of its own.

- **`url`** — `string`; required.
- **`signing_key`** — `string`; required.
- **`version`** — `string`; optional. Default: `""`.
- **`ca_bundle`** — `string | null`; optional. Default: `null`.
- **`supports_resume`** — `boolean`; optional. Default: `false`.

## FileDeclaration

A file emitted or consumed by a package.

- **`path`** — `string`; required. Constraints: `{"minLength": 1}`.
- **`required`** — `boolean`; optional. Default: `true`.
- **`media_type`** — `string`; optional. Default: `"application/octet-stream"`.

## Guardrail

A plain-language Environment rule.

- **`name`** — `string`; optional. Default: `""`.
- **`rule`** — `string`; required. Constraints: `{"minLength": 1}`.

## HarnessCapability

A capability requested by an agent harness.

Allowed values: `"shell" | "file_read" | "file_edit" | "code_execution" | "web_search" | "browser" | "network_fetch" | "mcp" | "subagents" | "persistence"`.


## HarnessDefinition

A declared executable Agent interaction strategy.

- **`name`** — `string`; required. Constraints: `{"minLength": 1}`.
- **`version`** — `string`; optional. Default: `"0.1.0"`.
- **`description`** — `string`; optional. Default: `""`.
- **`command`** — `array of string`; required. Constraints: `{"minItems": 1}`.
- **`source`** — `string`; optional. Default: `"."`.
- **`digest`** — `string | null`; optional. Default: `null`.
- **`requirements`** — `array of string`; optional. Default: `[]`.
- **`capabilities`** — `array of HarnessCapability`; optional. Default: `[]`. Constraints: `{"uniqueItems": true}`.
- **`models`** — `array of string`; optional. Default: `["*"]`.
- **`auth`** — `array of "environment" | "api_key" | "oauth" | "none"`; optional. Default: `["environment"]`.
- **`secrets`** — `array of string`; optional. Default: `[]`.
- **`env_vars`** — `array of string`; optional. Default: `[]`. Names of environment variables passed through to the Harness process.
- **`healthcheck`** — `array of string | null`; optional. Default: `null`.
- **`outputs`** — `array of FileDeclaration`; optional. Default: `[]`.
- **`artifacts`** — `array of FileDeclaration`; optional. Default: `[]`.
- **`trajectory`** — `string | null`; optional. Default: `null`.
- **`tito`** — `string | null`; optional. Default: `null`.
- **`readme`** — `string`; optional. Default: `""`. Markdown overview shown on the Harness page.
- **`tools`** — `array of HarnessTool`; optional. Default: `[]`. The tools the Harness brings itself, such as bash or edit, by name or {name, description}. A fork compares them with the tools a history used.
- **`supports_resume`** — `boolean`; optional. Default: `false`. Whether the Harness reads HarnessEnvironment.resume and continues a history as its own conversation.
- **`context_strategies`** — `array of "window" | "summarize" | "none"`; optional. Default: `[]`. The context policies the Harness's loop carries out: window, summarize, none. An Agent chooses one in harness_config.context; empty, it may set none.

## HarnessPolicy

Environment ceiling for a Trial's optional Agent harness.

- **`mode`** — `"allow_all" | "allowlist"`; optional. Default: `"allow_all"`.
- **`allowed_harnesses`** — `array of string`; optional. Default: `[]`.
- **`allowed_capabilities`** — `array of HarnessCapability | null`; optional. Default: `null`.
- **`denied_capabilities`** — `array of HarnessCapability`; optional. Default: `[]`. Constraints: `{"uniqueItems": true}`.

## HarnessTool

One tool a Harness brings itself, such as ``Bash`` or ``apply_patch``.

- **`name`** — `string`; required. Constraints: `{"minLength": 1}`.
- **`description`** — `string`; optional. Default: `""`.

## Horizon

When an autonomous episode ends: after ``sim_time`` clock units, or ``max_steps`` steps.

- **`sim_time`** — `number | null`; optional. Default: `null`.
- **`max_steps`** — `integer | null`; optional. Default: `null`.

## LiveBudgets

What a live Benchmark may spend on model calls.

- **`daily_usd_per_agent`** — `number`; required. Constraints: `{"exclusiveMinimum": 0}`. USD each roster Agent may spend on model calls per day.
- **`total_usd`** — `number`; required. Constraints: `{"exclusiveMinimum": 0}`. USD the whole live run may spend.

## LiveSchedule

The days and hours a live Benchmark's Agents run, in one time zone.

- **`timezone`** — `string`; required. Constraints: `{"minLength": 1}`. An IANA time zone, such as America/New_York.
- **`days`** — `array of "mon" | "tue" | "wed" | "thu" | "fri" | "sat" | "sun"`; optional. Default: `["mon", "tue", "wed", "thu", "fri", "sat", "sun"]`. Constraints: `{"minItems": 1}`. The days the Agents run, such as [mon, tue, wed, thu, fri].
- **`hours`** — `string`; optional. Default: `"00:00-24:00"`. The hours the Agents run on those days, as HH:MM-HH:MM, such as 09:30-16:00.
- **`calendar`** — `"XNYS" | null`; optional. Default: `null`. An exchange calendar whose holidays and early closes also apply: XNYS, the New York Stock Exchange.

## LiveSegmentHours

A segment of a fixed number of hours.

- **`hours`** — `number`; required. Constraints: `{"exclusiveMinimum": 0, "maximum": 24}`. Hours in each segment, up to 24.

## LiveSettings

How a Benchmark runs live: a fixed roster of Agents, measured on a schedule.

- **`roster`** — `array of string`; required. Constraints: `{"minItems": 1}`. The Agents that run, by name, such as [claude-native].
- **`schedule`** — `LiveSchedule | null`; optional. Default: `null`. When the Agents run. Left out, they run at all hours.
- **`segment`** — `"day" | LiveSegmentHours`; optional. Default: `"day"`. How the run is cut up for storage and recovery: day, or {hours: N}.
- **`budgets`** — `LiveBudgets`; required. The model-call budgets for the run.
- **`public_delay_minutes`** — `integer`; optional. Default: `15`. Constraints: `{"minimum": 0}`. Minutes the public view lags behind the run. The owner sees it live.
- **`credentials`** — `array of string`; optional. Default: `[]`. Credentials every roster Agent must have bound to start the run, by name, even ones an App declares optional, such as [ALPACA_KEY].
- **`network`** — `"allowlist" | null`; optional. Default: `null`. allowlist requires every Task's Environment to set network: allowlist (or no-network). Left out, an open network with a deny list is accepted too.

## NetworkMode

Requested sandbox network policy.

Allowed values: `"public" | "no-network" | "allowlist" | "open" | "public" | "no-network" | "allowlist"`.


## Party

How many Agents may share one episode of the Environment, such as 2 to 8 at poker.

- **`min`** — `integer`; optional. Default: `2`. Constraints: `{"maximum": 100, "minimum": 2}`.
- **`max`** — `integer`; optional. Default: `2`. Constraints: `{"maximum": 100, "minimum": 2}`.
- **`isolation`** — `"isolated" | "shared"`; optional. Default: `"isolated"`. ``isolated``: each seat's Harness runs as its own OS user, and the Apps are the only thing the seats share; needs Docker or Daytona. ``shared``: every seat runs as one user and can read and write the others' files and the Environment's, for a team that works on the same files, or to try a party on the local Runtime. A shared seat could also act for another seat.
- **`turn_seconds`** — `number | null`; optional. Default: `null`. Seconds a seat may hold its turn without acting before it forfeits. A forfeited seat leaves the turn order, its Apps' ``forfeit`` hook runs, and the Trial reports it. Unset, the default, waits until the episode's ``max_seconds``.

## ResourceRequirements

Optional compute limits.

- **`cpu`** — `number | null`; optional. Default: `null`.
- **`memory_mb`** — `integer | null`; optional. Default: `null`.
- **`pids`** — `integer | null`; optional. Default: `null`.
- **`disk_mb`** — `integer | null`; optional. Default: `null`.
- **`storage_mb`** — `integer | null`; optional. Default: `null`.

## RuntimePackages

Packages installed in the Runtime before an episode, by package manager.

- **`python`** — `array of string`; optional. Default: `[]`.

## RuntimeVariable

A launch-time variable declaration. Values are supplied to Job, never saved here.

- **`name`** — `string`; required. Constraints: `{"pattern": "^[A-Z_][A-Z0-9_]*$"}`.
- **`description`** — `string`; optional. Default: `""`.
- **`required`** — `boolean`; optional. Default: `true`.
- **`secret`** — `boolean`; optional. Default: `false`.
- **`format`** — `"text" | "url" | "integer" | "json"`; optional. Default: `"text"`.

## SandboxCapability

Individual controls a provider can enforce.

Allowed values: `"image" | "build" | "resources" | "network_none" | "network_allowlist" | "network_denylist" | "upload" | "download" | "timeout" | "cancel" | "persistence" | "compose" | "read_only_root" | "working_directory" | "environment" | "log_capture"`.


## Secret

A named value an App needs, which it never stores itself.

- **`name`** — `string`; required. Constraints: `{"pattern": "^[A-Z_][A-Z0-9_]*$"}`.
- **`required`** — `boolean`; optional. Default: `true`.
- **`description`** — `string`; optional. Default: `""`.
- **`scopes`** — `array of string`; optional. Default: `[]`.

## ToolOverride

How one tool is described to the model.

- **`description`** — `string | null`; optional. Default: `null`.
- **`hidden`** — `boolean`; optional. Default: `false`.

## VerifierRuntime

Machine for a verifier that needs its own sandbox.

- **`provider`** — `string`; optional. Default: `"docker"`. Constraints: `{"minLength": 1}`.
- **`image`** — `string | null`; optional. Default: `null`.
- **`network`** — `NetworkMode`; optional. Default: `"public"`.
- **`allowed_hosts`** — `array of string`; optional. Default: `[]`.
- **`compute`** — `ResourceRequirements`; optional.
- **`timeout_seconds`** — `number`; optional. Default: `60`. Constraints: `{"exclusiveMinimum": 0}`.

## VolumeVersion

One immutable version of one Volume, as a memory provider names it.

- **`provider`** — `string`; required. Constraints: `{"minLength": 1}`. The memory provider, such as plural.
- **`volume_id`** — `string`; required. Constraints: `{"minLength": 1}`. The Volume, as the provider names it.
- **`version`** — `string`; required. Constraints: `{"minLength": 1}`. The version, as the provider names it.

## Wake

When an Agent in a real-time Environment is woken, besides its own reasons.

- **`every`** — `string | null`; optional. Default: `null`. Wake the Agent this often, such as 30m or 1h.
- **`at`** — `array of string`; optional. Clock times to wake the Agent each day, such as 09:35, in timezone.
- **`timezone`** — `string`; optional. Default: `"UTC"`. The time zone of at, such as America/New_York.
