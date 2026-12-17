---
route: /docs/cli/evaluation
title: CLI reference
order: 120
description: Every plural command and option, exactly as the CLI prints its help.
audience: all
nav: true
nav_group: Reference
---
# CLI reference

The `plural` tool works on a project folder, with commands grouped by resource. Each of `plural env`, `task`, `verifier`, `harness`, `agent`, and `benchmark`
has `init`, `validate`, `show`, `push`, and `pull`. `plural run` starts a Job, and
`plural job` and `plural trial` inspect, rerun, and export it. A resource command with
no name acts on the resource folder you are in. Commands that print data accept
`--json`.

`plural --help` lists the core groups. `plural --help-all` lists every group, including
`project`, `secret`, and `runtime`. For a walkthrough, read
[Run an evaluation](../running/jobs.md).

## Hosted projects

Local runs need no hosted project. To record a Job in one:

1. Run `plural auth login` to sign in.
2. Run `plural init NAME --push` to create a private hosted project and bind this
   folder to it.
3. Run `plural run`. It records the Job by default, and `--no-record` keeps it local.

Read [Record a Job in the hosted project](../running/jobs.md#record-a-job-in-the-hosted-project)
and [Push and pull](../guides/hosted-sync.md).

## Command reference

The full help text of every command and option, as the CLI prints it. A renamed command
or option keeps its old name for one release, and prints the new form. This reference
leaves out old names.

<!-- generated-cli-reference -->
This section is generated from the Typer application. Run `uv run python scripts/generate_cli_reference.py` after changing the CLI.

### `plural`

```text

 Usage: plural [OPTIONS] COMMAND [ARGS]...

 Build, run, and inspect evaluations of Agents.

 Start with `plural init <name>`, add resources with `plural
 <env|task|verifier|harness|agent|benchmark> init <name>`, and run them with `plural run --task
 <name> --model <model>`.

 Objects:

   Environment  `plural env init`: Apps, where they run, and limits.
   App          `plural env app add ENV`: one system the Agent works with.
   Task         `plural task init`: instructions, an Environment, Verifiers.
   Verifier     `plural verifier init`: decides what counts as good work.
   Harness      `plural harness init`: the loop that drives the model.
   Agent        `plural agent init --model`: model, instructions, Harness.
   Benchmark    `plural benchmark init`: Tasks to rank Agents on.

 `plural --help-all` also lists `project`, `secret`, and `runtime`.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --version                     Show the installed Plural version and exit.                        │
│ --help-all                    Show every command group, not only the core ones, and exit.        │
│ --install-completion          Install completion for the current shell.                          │
│ --show-completion             Show completion for the current shell, to copy it or customize the │
│                               installation.                                                      │
│ --help                        Show this message and exit.                                        │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ init       Create a project in ./<name>, or register the project you are in.                     │
│ run        Run one Task or Benchmark with a model or a saved Agent. Every run is a new Job.      │
│ validate   Check every Environment, Verifier, Harness, Task, Agent and Benchmark in the project. │
│ push       Push every local resource to the bound hosted project.                                │
│ job        List, inspect, rerun, and export Jobs.                                                │
│ trial      Inspect, rerun, checkpoint, fork, review, and export Trials.                          │
│ agent      Create, validate, push, pull, and inspect Agents.                                     │
│ env        Create, validate, push, pull, and inspect Environments.                               │
│ task       Create, validate, push, pull, and inspect Tasks.                                      │
│ verifier   Create, validate, push, pull, and inspect Verifiers.                                  │
│ harness    Create, validate, push, pull, and inspect Harnesses.                                  │
│ benchmark  Create, validate, push, pull, and inspect Benchmarks.                                 │
│ model      List the models you may run.                                                          │
│ auth       Sign in, sign out, and choose the hosted account or project commands use.             │
│ project    Register and inspect projects. `plural init` creates one.                             │
│ secret     Set the values Apps and Verifiers need, stored encrypted.                             │
│ runtime    Choose where Environments run.                                                        │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural agent`

```text

 Usage: plural agent [OPTIONS] COMMAND [ARGS]...

 Create, validate, push, pull, and inspect Agents.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ init      Create a saved Agent: a model, instructions, and an optional Harness.                  │
│ validate  Check a resource and everything it depends on, without uploading.                      │
│ push      Validate and push an immutable, private revision to the bound project.                 │
│ release   Label the revision matching your files with a release version, pushing it first.       │
│ pull      Restore a hosted revision's editable files into this project.                          │
│ show      Show a resource: the local copy if there is one, otherwise the hosted one.             │
│ list      List resources of this kind, labeled local or hosted.                                  │
│ delete    Delete a resource's local folder, refusing while other local resources use it.         │
│ key       Print a new signing key for an external Agent.                                         │
│ test      Send an external Agent a signed ping, and report how it answered.                      │
│ check     Check plural-agent.yaml, the API key, the Agent's registration, and a signed ping.     │
│ register  Add the Agent in plural-agent.yaml to Plural, or a new revision when it changed.       │
│ revise    Apply a confirmed Finding's change, or a winning fork's, to an Agent as a new version. │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural agent check`

```text

 Usage: plural agent check [OPTIONS]

 Check plural-agent.yaml, the API key, the Agent's registration, and a signed ping.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --config  -c      <path>  The config file. Defaults to ./plural-agent.yaml.                      │
│ --json                    Print machine-readable JSON.                                           │
│ --help                    Show this message and exit.                                            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural agent delete`

```text

 Usage: plural agent delete [OPTIONS] {name}

 Delete a resource's local folder, refusing while other local resources use it.

 Without --hosted this is a local edit: the hosted project keeps the
 resource until you add --hosted.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  The Agent to delete. [required]                                            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --hosted            Also delete it from the hosted project. Jobs and Trials that pinned its      │
│                     revisions can still read them.                                               │
│ --yes     -y        Delete without asking.                                                       │
│ --json              Print machine-readable JSON.                                                 │
│ --help              Show this message and exit.                                                  │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural agent init`

```text

 Usage: plural agent init [OPTIONS] {name}

 Create a saved Agent: a model, instructions, and an optional Harness.

 With --external, the Agent is a service you run elsewhere; --model is
 then the label it reports, such as acme/takeoff-v3. With --config, write
 that service's plural-agent.yaml instead, then `plural agent register`.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  Agent name. [required]                                                     │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --model     -m      <str>  Catalog model id, from `plural model list`. Asked for when omitted in │
│                            a terminal.                                                           │
│ --harness           <str>  Harness name.                                                         │
│ --external          <str>  The https URL of an agent service of your own, which the Job calls    │
│                            for each episode instead of running a Harness.                        │
│ --config                   Write ./plural-agent.yaml for an agent that runs as its own service,  │
│                            in that agent's repository, instead of creating a saved Agent here.   │
│ --version           <str>  With --config: your release label. Default 0.1.0.                     │
│ --force                    With --config: replace an existing plural-agent.yaml.                 │
│ --help                     Show this message and exit.                                           │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural agent key`

```text

 Usage: plural agent key [OPTIONS]

 Print a new signing key for an external Agent.

 Store it as the Agent's signing_key secret here, and as
 PLURAL_SIGNING_KEY in the agent's service. Plural never keeps it.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural agent list`

```text

 Usage: plural agent list [OPTIONS]

 List resources of this kind, labeled local or hosted.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --local           Only list local resources.                                                     │
│ --hosted          Only list hosted resources.                                                    │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural agent pull`

```text

 Usage: plural agent pull [OPTIONS] [name]

 Restore a hosted revision's editable files into this project.

 Name a retained revision as NAME@REF.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  The resource: NAME[@REF], where REF is a revision number (@3), a release      │
│                    version (@1.0.0), or a content hash. Defaults to the resource directory you   │
│                    are in.                                                                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --with-deps          Also replace dependencies you already have with the exact revisions it      │
│                      pins. Missing dependencies are always restored.                             │
│ --force              Replace local files that differ. The old copy is kept under                 │
│                      .plural/backups.                                                            │
│ --json               Print machine-readable JSON.                                                │
│ --help               Show this message and exit.                                                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural agent push`

```text

 Usage: plural agent push [OPTIONS] [name]

 Validate and push an immutable, private revision to the bound project.

 The hosted project numbers revisions. Pushing content it already holds
 reuses that revision. Without --with-deps, every dependency must
 already be pushed with identical content. Nothing is uploaded unless
 the whole push can succeed.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  Resource name. Defaults to the resource directory you are in.                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --with-deps               Also push local dependencies that are not hosted yet.                  │
│ --force                   Add a revision even though the hosted resource moved since you last    │
│                           synced.                                                                │
│ --bump             <str>  patch: when a manifest's version already names a revision, label the   │
│                           new revision with the next free patch version instead of none.         │
│ --json                    Print machine-readable JSON.                                           │
│ --help                    Show this message and exit.                                            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural agent register`

```text

 Usage: plural agent register [OPTIONS]

 Add the Agent in plural-agent.yaml to Plural, or a new revision when it changed.

 Run it in the agent's own repository, after `plural agent init NAME --config`.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --config  -c      <path>  The config file. Defaults to ./plural-agent.yaml.                      │
│ --json                    Print machine-readable JSON.                                           │
│ --help                    Show this message and exit.                                            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural agent release`

```text

 Usage: plural agent release [OPTIONS] {name} {version}

 Label the revision matching your files with a release version, pushing it first.

 A version names one revision forever, so collaborators and Jobs can
 refer to it as name@VERSION.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name         <str>  Resource to release. [required]                                         │
│ *    version      <str>  Release version, MAJOR.MINOR.PATCH. [required]                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural agent revise`

```text

 Usage: plural agent revise [OPTIONS] {name}

 Apply a confirmed Finding's change, or a winning fork's, to an Agent as a new version.

 The minor version goes up and CHANGELOG.md beside agent.yaml records the
 Finding and the forks that confirmed it. --from-fork ships the exact change
 that fork tested, whether or not a Finding cites it. For an External Agent,
 whose code Plural can't change, fixes/F1.md is written for its team
 instead. Prove it with a Job on the dev Tasks, then the held-out Tasks, and
 plural job report NEW --compare OLD.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  The Agent, by name. [required]                                             │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --from-finding        <str>  A confirmed Finding, such as F1.                                    │
│ --from-fork           <str>  A fork that beat its controls: its Job id, or its test id (X1) with │
│                              --job.                                                              │
│ --job                 <str>  The inspected Job; the latest one with the Finding by default.      │
│ --json                       Print machine-readable JSON.                                        │
│ --help                       Show this message and exit.                                         │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural agent show`

```text

 Usage: plural agent show [OPTIONS] [name]

 Show a resource: the local copy if there is one, otherwise the hosted one.

 An invalid local copy is shown with its problems, never swapped for the
 hosted one.
 NAME@REF shows that revision: the working copy when it holds
 exactly that content, otherwise the retained hosted revision.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  The resource: NAME[@REF], where REF is a revision number (@3), a release      │
│                    version (@1.0.0), or a content hash. Defaults to the resource directory you   │
│                    are in.                                                                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --local           Only read local files.                                                         │
│ --hosted          Only read the hosted project.                                                  │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural agent test`

```text

 Usage: plural agent test [OPTIONS] [name]

 Send an external Agent a signed ping, and report how it answered.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  Resource name. Defaults to the resource directory you are in.                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural agent validate`

```text

 Usage: plural agent validate [OPTIONS] [name]

 Check a resource and everything it depends on, without uploading.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  Resource name. Defaults to the resource directory you are in.                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural auth`

```text

 Usage: plural auth [OPTIONS] COMMAND [ARGS]...

 Sign in, sign out, and choose the hosted account or project commands use.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ login   Sign in with your browser (or store an API key).                                         │
│ logout  Revoke and remove the stored credential for this profile.                                │
│ status  Check the credential with the service and show the current scope.                        │
│ scope   Show or change where hosted commands go by default.                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural auth login`

```text

 Usage: plural auth login [OPTIONS]

 Sign in with your browser (or store an API key).

 A browser login mints a 30-day API key for the account (personal or an
 organization) selected in the browser that approves it. Credentials are
 stored in your OS keyring or a private file in your user config
 directory, never in a project.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --no-browser                   Print the URL only.                                               │
│ --api-key-stdin                Store an API key read from standard input instead.                │
│ --from-env                     Store PLURAL_API_KEY from the environment. The value is not       │
│                                printed.                                                          │
│ --env-file             <path>  Read PLURAL_API_KEY from this file. Other variables in the file   │
│                                are ignored.                                                      │
│ --api-url              <str>   Hosted service URL.                                               │
│ --help                         Show this message and exit.                                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural auth logout`

```text

 Usage: plural auth logout [OPTIONS]

 Revoke and remove the stored credential for this profile.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural auth scope`

```text

 Usage: plural auth scope [OPTIONS] [target]

 Show or change where hosted commands go by default.

 With no options, show the current scope. Scope selects a destination; it
 never changes what your credential may do. The new scope is checked with
 the service before it is saved, and a failed check leaves the previous
 scope in place.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --account                 Select account scope.                                                  │
│ --project  -p      <str>  Select an existing hosted project by name.                             │
│ --org              <str>  Switch to an organization account (slug or id), or `personal`.         │
│ --json                    Print machine-readable JSON.                                           │
│ --help                    Show this message and exit.                                            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural auth status`

```text

 Usage: plural auth status [OPTIONS]

 Check the credential with the service and show the current scope.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural benchmark`

```text

 Usage: plural benchmark [OPTIONS] COMMAND [ARGS]...

 Create, validate, push, pull, and inspect Benchmarks.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ init      Create a new Benchmark from the standard template.                                     │
│ validate  Check a resource and everything it depends on, then prove its Tasks are fair.          │
│ push      Validate and push an immutable, private revision to the bound project.                 │
│ release   Label the revision matching your files with a release version, pushing it first.       │
│ pull      Restore a hosted revision's editable files into this project.                          │
│ show      Show a resource: the local copy if there is one, otherwise the hosted one.             │
│ list      List resources of this kind, labeled local or hosted.                                  │
│ delete    Delete a resource's local folder, refusing while other local resources use it.         │
│ add       Add Tasks to a Benchmark (a local edit until you push).                                │
│ remove    Remove Tasks from a Benchmark (a local edit until you push).                           │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural benchmark add`

```text

 Usage: plural benchmark add [OPTIONS] {tasks}...

 Add Tasks to a Benchmark (a local edit until you push).

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    tasks      <str>  Tasks to add, by name or a pattern such as 'refund-*'. [required]         │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --benchmark  -b      <str>  Benchmark to edit. Defaults to the one you are in.                   │
│ --push                      Push the Benchmark afterwards.                                       │
│ --help                      Show this message and exit.                                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural benchmark delete`

```text

 Usage: plural benchmark delete [OPTIONS] {name}

 Delete a resource's local folder, refusing while other local resources use it.

 Without --hosted this is a local edit: the hosted project keeps the
 resource until you add --hosted.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  The Benchmark to delete. [required]                                        │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --hosted            Also delete it from the hosted project. Jobs and Trials that pinned its      │
│                     revisions can still read them.                                               │
│ --yes     -y        Delete without asking.                                                       │
│ --json              Print machine-readable JSON.                                                 │
│ --help              Show this message and exit.                                                  │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural benchmark init`

```text

 Usage: plural benchmark init [OPTIONS] {name}

 Create a new Benchmark from the standard template.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  Benchmark name. [required]                                                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural benchmark list`

```text

 Usage: plural benchmark list [OPTIONS]

 List resources of this kind, labeled local or hosted.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --local           Only list local resources.                                                     │
│ --hosted          Only list hosted resources.                                                    │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural benchmark pull`

```text

 Usage: plural benchmark pull [OPTIONS] [name]

 Restore a hosted revision's editable files into this project.

 Name a retained revision as NAME@REF.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  The resource: NAME[@REF], where REF is a revision number (@3), a release      │
│                    version (@1.0.0), or a content hash. Defaults to the resource directory you   │
│                    are in.                                                                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --with-deps          Also replace dependencies you already have with the exact revisions it      │
│                      pins. Missing dependencies are always restored.                             │
│ --force              Replace local files that differ. The old copy is kept under                 │
│                      .plural/backups.                                                            │
│ --json               Print machine-readable JSON.                                                │
│ --help               Show this message and exit.                                                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural benchmark push`

```text

 Usage: plural benchmark push [OPTIONS] [name]

 Validate and push an immutable, private revision to the bound project.

 The hosted project numbers revisions. Pushing content it already holds
 reuses that revision. Without --with-deps, every dependency must
 already be pushed with identical content. Nothing is uploaded unless
 the whole push can succeed.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  Resource name. Defaults to the resource directory you are in.                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --with-deps               Also push local dependencies that are not hosted yet.                  │
│ --force                   Add a revision even though the hosted resource moved since you last    │
│                           synced.                                                                │
│ --bump             <str>  patch: when a manifest's version already names a revision, label the   │
│                           new revision with the next free patch version instead of none.         │
│ --json                    Print machine-readable JSON.                                           │
│ --help                    Show this message and exit.                                            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural benchmark release`

```text

 Usage: plural benchmark release [OPTIONS] {name} {version}

 Label the revision matching your files with a release version, pushing it first.

 A version names one revision forever, so collaborators and Jobs can
 refer to it as name@VERSION.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name         <str>  Resource to release. [required]                                         │
│ *    version      <str>  Release version, MAJOR.MINOR.PATCH. [required]                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural benchmark remove`

```text

 Usage: plural benchmark remove [OPTIONS] {tasks}...

 Remove Tasks from a Benchmark (a local edit until you push).

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    tasks      <str>  Tasks to remove, by name or a pattern such as 'refund-*'. [required]      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --benchmark  -b      <str>  Benchmark to edit. Defaults to the one you are in.                   │
│ --push                      Push the Benchmark afterwards.                                       │
│ --help                      Show this message and exit.                                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural benchmark show`

```text

 Usage: plural benchmark show [OPTIONS] [name]

 Show a resource: the local copy if there is one, otherwise the hosted one.

 An invalid local copy is shown with its problems, never swapped for the
 hosted one.
 NAME@REF shows that revision: the working copy when it holds
 exactly that content, otherwise the retained hosted revision.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  The resource: NAME[@REF], where REF is a revision number (@3), a release      │
│                    version (@1.0.0), or a content hash. Defaults to the resource directory you   │
│                    are in.                                                                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --local           Only read local files.                                                         │
│ --hosted          Only read the hosted project.                                                  │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural benchmark validate`

```text

 Usage: plural benchmark validate [OPTIONS] [name]

 Check a resource and everything it depends on, then prove its Tasks are fair.

 Each Task runs its reference policy, which must pass, and a do-nothing
 Agent and one that repeats the instructions, which must fail, in its
 own Runtime. Everything the Agent can read is scanned for the answer
 key, git history, solution files, Verifier code, and the Benchmark's
 canary, and each default Runtime is checked for how far its results
 can be trusted. A Task with a file a model reads (PDF, Office, CSV,
 text, image, audio, video) over the model gateway's size, page, sheet
 or slide cap is refused. A Task's probes are kept until the Task
 changes. Problems exit 1.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  Resource name. Defaults to the resource directory you are in.                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --probes    --no-probes                        Run the reference and the probe Agents.           │
│                                                --no-probes checks the files only.                │
│                                                [default: probes]                                 │
│ --rerun                                        Run the probes again, even for unchanged Tasks.   │
│ --random                   <int range> [x>=0]  Also run an Agent that takes this many random     │
│                                                actions. A pass is a warning.                     │
│                                                [default: 0]                                      │
│ --json                                         Print machine-readable JSON.                      │
│ --help                                         Show this message and exit.                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural env`

```text

 Usage: plural env [OPTIONS] COMMAND [ARGS]...

 Create, validate, push, pull, and inspect Environments.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ init      Create an Environment whose App is a FastMCP server you write.                         │
│ serve     Serve an App's FastMCP server over HTTP, to try its tools in any MCP client.           │
│ validate  Check a resource and everything it depends on, without uploading.                      │
│ push      Validate and push an immutable, private revision to the bound project.                 │
│ release   Label the revision matching your files with a release version, pushing it first.       │
│ pull      Restore a hosted revision's editable files into this project.                          │
│ show      Show a resource: the local copy if there is one, otherwise the hosted one.             │
│ list      List resources of this kind, labeled local or hosted.                                  │
│ delete    Delete a resource's local folder, refusing while other local resources use it.         │
│ app       Add, list, and remove the Apps in an Environment.                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural env app`

```text

 Usage: plural env app [OPTIONS] COMMAND [ARGS]...

 Add, list, and remove the Apps in an Environment.

 An App is one system the Agent works with: an MCP server, an HTTP API, recorded traces, Plural's
 files server, or a Python App class.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ add     Add a system to an Environment as an App, creating the Environment if it is new.         │
│ list    List the Apps an Environment's environment.yaml declares.                                │
│ remove  Remove an App from an Environment (a local edit until you push).                         │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural env app add`

```text

 Usage: plural env app add [OPTIONS] {name}

 Add a system to an Environment as an App, creating the Environment if it is new.

 Give one source per call: --mcp, --openapi, --traces, or --files-server.
 Run it again to add another system. With --traces it also drafts Tasks and
 a Benchmark, and running it again with newer traces adds their calls,
 tools, systems, and Tasks; existing Tasks are kept.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  Environment to add to; created if it does not exist. [required]            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --mcp                 <str>               An MCP server: its Streamable HTTP URL, or the command │
│                                           that starts it over stdio, such as 'npx -y             │
│                                           @modelcontextprotocol/server-memory'.                  │
│ --openapi             <str>               An HTTP API's OpenAPI document: a file or a URL.       │
│ --traces              <str>               Recorded conversations: JSON or JSONL of {"messages":  │
│                                           [...]}, or Plural Traces. Each system they call        │
│                                           becomes a replay App, and Tasks and a Benchmark are    │
│                                           drafted from them.                                     │
│ --files-server                            Plural's ready-made files server: the Environment's    │
│                                           and the Task's files, read-only, with search and       │
│                                           read-only SQL over CSV, JSON, JSONL, and SQLite.       │
│ --copy                                    With --files-server: copy the server into the          │
│                                           Environment as APP_server.py, to change what it        │
│                                           offers.                                                │
│ --app                 <str>               The App's name. It prefixes an action only when        │
│                                           another App offers the same name. Default: from the    │
│                                           source, such as linear for https://mcp.linear.app/mcp. │
│                                           With --traces, the App for tool calls whose names      │
│                                           carry no app__ prefix (default: tools).                │
│ --header              <str>               An HTTP header, KEY=VALUE. Repeatable. Use ${NAME}.    │
│ --server-env          <str>               An environment variable for the MCP server, KEY=VALUE. │
│                                           Repeatable. Use ${NAME}.                               │
│ --tool                <str>               Only offer this MCP tool. Repeatable. Default: every   │
│                                           tool.                                                  │
│ --base-url            <str>               Where to send API requests. Default: the document's    │
│                                           servers.                                               │
│ --operation           <str>               Only offer this API operationId. Repeatable.           │
│ --secret              <str>               A setup secret the project supplies, for reset and     │
│                                           snapshot hooks. Repeatable. Without it, ${NAME} in a   │
│                                           header or variable is a credential the Agent supplies. │
│ --credential          <str>               A credential the running Agent supplies, such as its   │
│                                           own API token. Repeatable. ${NAME} in a header or      │
│                                           variable is added for you.                             │
│ --judge-model         <str>               Model for the drafted judge Verifier.                  │
│                                           [default: openai/gpt-5.6-luna]                         │
│ --max-tasks           <int range> [x>=1]  With --traces: draft at most this many Tasks,          │
│                                           preferring traces that call different tools.           │
│                                           [default: 50]                                          │
│ --runtime             <str>               Where a new Environment runs: docker, local (a trusted │
│                                           subprocess), or daytona. Default: Docker, or this      │
│                                           machine with a warning when Docker isn't running.      │
│ --json                                    Print machine-readable JSON.                           │
│ --help                                    Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural env app list`

```text

 Usage: plural env app list [OPTIONS] {environment}

 List the Apps an Environment's environment.yaml declares.

 This reads the file only. `plural env validate ENV` loads each App and lists
 the actions the Agent is offered.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    environment      <str>  The Environment. [required]                                         │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural env app remove`

```text

 Usage: plural env app remove [OPTIONS] {environment} {app}

 Remove an App from an Environment (a local edit until you push).

 Only the App's entry under apps: in environment.yaml is removed. Files it
 used, such as a server, an OpenAPI document, or recordings, stay in place.
 A Python App class is yours to remove by hand.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    environment      <str>  The Environment. [required]                                         │
│ *    app              <str>  The App to remove, by its name in environment.yaml. [required]      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural env delete`

```text

 Usage: plural env delete [OPTIONS] {name}

 Delete a resource's local folder, refusing while other local resources use it.

 Without --hosted this is a local edit: the hosted project keeps the
 resource until you add --hosted.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  The Environment to delete. [required]                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --hosted            Also delete it from the hosted project. Jobs and Trials that pinned its      │
│                     revisions can still read them.                                               │
│ --yes     -y        Delete without asking.                                                       │
│ --json              Print machine-readable JSON.                                                 │
│ --help              Show this message and exit.                                                  │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural env init`

```text

 Usage: plural env init [OPTIONS] {name}

 Create an Environment whose App is a FastMCP server you write.

 A starter Task and Verifier come with it, so the example runs and
 scores at once: `plural run --task NAME-first --model MODEL`.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  Environment name. [required]                                               │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --python           Start from a Python App class instead of a FastMCP server.                    │
│ --bare             Create only the Environment, without the starter Task and Verifier.           │
│ --no-apps          Create an Environment with no Apps, for an Agent that only answers.           │
│ --help             Show this message and exit.                                                   │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural env list`

```text

 Usage: plural env list [OPTIONS]

 List resources of this kind, labeled local or hosted.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --local           Only list local resources.                                                     │
│ --hosted          Only list hosted resources.                                                    │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural env pull`

```text

 Usage: plural env pull [OPTIONS] [name]

 Restore a hosted revision's editable files into this project.

 Name a retained revision as NAME@REF.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  The resource: NAME[@REF], where REF is a revision number (@3), a release      │
│                    version (@1.0.0), or a content hash. Defaults to the resource directory you   │
│                    are in.                                                                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --with-deps          Also replace dependencies you already have with the exact revisions it      │
│                      pins. Missing dependencies are always restored.                             │
│ --force              Replace local files that differ. The old copy is kept under                 │
│                      .plural/backups.                                                            │
│ --json               Print machine-readable JSON.                                                │
│ --help               Show this message and exit.                                                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural env push`

```text

 Usage: plural env push [OPTIONS] [name]

 Validate and push an immutable, private revision to the bound project.

 The hosted project numbers revisions. Pushing content it already holds
 reuses that revision. Without --with-deps, every dependency must
 already be pushed with identical content. Nothing is uploaded unless
 the whole push can succeed.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  Resource name. Defaults to the resource directory you are in.                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --with-deps               Also push local dependencies that are not hosted yet.                  │
│ --force                   Add a revision even though the hosted resource moved since you last    │
│                           synced.                                                                │
│ --bump             <str>  patch: when a manifest's version already names a revision, label the   │
│                           new revision with the next free patch version instead of none.         │
│ --json                    Print machine-readable JSON.                                           │
│ --help                    Show this message and exit.                                            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural env release`

```text

 Usage: plural env release [OPTIONS] {name} {version}

 Label the revision matching your files with a release version, pushing it first.

 A version names one revision forever, so collaborators and Jobs can
 refer to it as name@VERSION.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name         <str>  Resource to release. [required]                                         │
│ *    version      <str>  Release version, MAJOR.MINOR.PATCH. [required]                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural env serve`

```text

 Usage: plural env serve [OPTIONS] {name}

 Serve an App's FastMCP server over HTTP, to try its tools in any MCP client.

 Trials don't use this: they talk to the server over stdin and stdout.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  Environment whose FastMCP server to serve. [required]                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --app         <str>  App to serve, when the Environment has several servers.                     │
│ --port        <int>  Port on 127.0.0.1. [default: 3825]                                          │
│ --help               Show this message and exit.                                                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural env show`

```text

 Usage: plural env show [OPTIONS] [name]

 Show a resource: the local copy if there is one, otherwise the hosted one.

 An invalid local copy is shown with its problems, never swapped for the
 hosted one.
 NAME@REF shows that revision: the working copy when it holds
 exactly that content, otherwise the retained hosted revision.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  The resource: NAME[@REF], where REF is a revision number (@3), a release      │
│                    version (@1.0.0), or a content hash. Defaults to the resource directory you   │
│                    are in.                                                                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --local           Only read local files.                                                         │
│ --hosted          Only read the hosted project.                                                  │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural env validate`

```text

 Usage: plural env validate [OPTIONS] [name]

 Check a resource and everything it depends on, without uploading.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  Resource name. Defaults to the resource directory you are in.                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural harness`

```text

 Usage: plural harness [OPTIONS] COMMAND [ARGS]...

 Create, validate, push, pull, and inspect Harnesses.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ init      Create a new Harness from the standard template.                                       │
│ validate  Check a resource and everything it depends on, without uploading.                      │
│ push      Validate and push an immutable, private revision to the bound project.                 │
│ release   Label the revision matching your files with a release version, pushing it first.       │
│ pull      Restore a hosted revision's editable files into this project.                          │
│ show      Show a resource: the local copy if there is one, otherwise the hosted one.             │
│ list      List resources of this kind, labeled local or hosted.                                  │
│ delete    Delete a resource's local folder, refusing while other local resources use it.         │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural harness delete`

```text

 Usage: plural harness delete [OPTIONS] {name}

 Delete a resource's local folder, refusing while other local resources use it.

 Without --hosted this is a local edit: the hosted project keeps the
 resource until you add --hosted.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  The Harness to delete. [required]                                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --hosted            Also delete it from the hosted project. Jobs and Trials that pinned its      │
│                     revisions can still read them.                                               │
│ --yes     -y        Delete without asking.                                                       │
│ --json              Print machine-readable JSON.                                                 │
│ --help              Show this message and exit.                                                  │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural harness init`

```text

 Usage: plural harness init [OPTIONS] {name}

 Create a new Harness from the standard template.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  Harness name. [required]                                                   │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural harness list`

```text

 Usage: plural harness list [OPTIONS]

 List resources of this kind, labeled local or hosted.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --local           Only list local resources.                                                     │
│ --hosted          Only list hosted resources.                                                    │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural harness pull`

```text

 Usage: plural harness pull [OPTIONS] [name]

 Restore a hosted revision's editable files into this project.

 Name a retained revision as NAME@REF.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  The resource: NAME[@REF], where REF is a revision number (@3), a release      │
│                    version (@1.0.0), or a content hash. Defaults to the resource directory you   │
│                    are in.                                                                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --with-deps          Also replace dependencies you already have with the exact revisions it      │
│                      pins. Missing dependencies are always restored.                             │
│ --force              Replace local files that differ. The old copy is kept under                 │
│                      .plural/backups.                                                            │
│ --json               Print machine-readable JSON.                                                │
│ --help               Show this message and exit.                                                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural harness push`

```text

 Usage: plural harness push [OPTIONS] [name]

 Validate and push an immutable, private revision to the bound project.

 The hosted project numbers revisions. Pushing content it already holds
 reuses that revision. Without --with-deps, every dependency must
 already be pushed with identical content. Nothing is uploaded unless
 the whole push can succeed.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  Resource name. Defaults to the resource directory you are in.                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --with-deps               Also push local dependencies that are not hosted yet.                  │
│ --force                   Add a revision even though the hosted resource moved since you last    │
│                           synced.                                                                │
│ --bump             <str>  patch: when a manifest's version already names a revision, label the   │
│                           new revision with the next free patch version instead of none.         │
│ --json                    Print machine-readable JSON.                                           │
│ --help                    Show this message and exit.                                            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural harness release`

```text

 Usage: plural harness release [OPTIONS] {name} {version}

 Label the revision matching your files with a release version, pushing it first.

 A version names one revision forever, so collaborators and Jobs can
 refer to it as name@VERSION.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name         <str>  Resource to release. [required]                                         │
│ *    version      <str>  Release version, MAJOR.MINOR.PATCH. [required]                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural harness show`

```text

 Usage: plural harness show [OPTIONS] [name]

 Show a resource: the local copy if there is one, otherwise the hosted one.

 An invalid local copy is shown with its problems, never swapped for the
 hosted one.
 NAME@REF shows that revision: the working copy when it holds
 exactly that content, otherwise the retained hosted revision.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  The resource: NAME[@REF], where REF is a revision number (@3), a release      │
│                    version (@1.0.0), or a content hash. Defaults to the resource directory you   │
│                    are in.                                                                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --local           Only read local files.                                                         │
│ --hosted          Only read the hosted project.                                                  │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural harness validate`

```text

 Usage: plural harness validate [OPTIONS] [name]

 Check a resource and everything it depends on, without uploading.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  Resource name. Defaults to the resource directory you are in.                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural init`

```text

 Usage: plural init [OPTIONS] {name}

 Create a project in ./<name>, or register the project you are in.

 Without --push this works offline. With --push, the project is registered
 and every resource in it is pushed, dependencies first, as `plural push`
 does; no local file is overwritten. A hosted project that already has this
 name is left alone unless --connect is set.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  Project name: lowercase letters, digits, and hyphens. [required]           │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --push                    Create a hosted project with this name and select it as your scope.    │
│ --connect                 Bind to the hosted project that already has this name. Requires        │
│                           --push.                                                                │
│ --name             <str>  Hosted project name, when it should differ from the local project.     │
│                           Requires --push.                                                       │
│ --yes      -y             With --push, push the resources without asking.                        │
│ --help                    Show this message and exit.                                            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural job`

```text

 Usage: plural job [OPTIONS] COMMAND [ARGS]...

 List, inspect, rerun, and export Jobs.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ list         List Jobs, newest first, labeled local or hosted.                                   │
│ show         Show a Job and its Trials (local first, then hosted).                               │
│ record       Record a finished local Job in the hosted project, with every Trial execution.      │
│ pause        Pause a live run, or one roster Agent, until you resume it. Measuring goes on.      │
│ resume       Resume a live run, or one roster Agent, you paused.                                 │
│ stop         Stop a live run for good: each Trial finishes with a last measurement.              │
│ credentials  Rebind a live run's credentials. Each applies at that Agent's next segment.         │
│ rerun        Run a Job again with the exact inputs it used. Creates a new, linked Job.           │
│ inspect      Find out why a Job's Trials failed: one Finding per failed dev Trial.               │
│ report       How an Agent performs, why it fails, what changed, and why to trust the numbers.    │
│ export       Write one training record per Trial of a training Job: model turns, TITO tokens,    │
│              rewards.                                                                            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural job credentials`

```text

 Usage: plural job credentials [OPTIONS] {job_id}

 Rebind a live run's credentials. Each applies at that Agent's next segment.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    job_id      <str>  Live Job id. [required]                                                  │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ *  --credential        <str>  AGENT:NAME=HOSTED_NAME, as for plural run. Repeat it; names only.  │
│                               [required]                                                         │
│    --json                     Print machine-readable JSON.                                       │
│    --help                     Show this message and exit.                                        │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural job export`

```text

 Usage: plural job export [OPTIONS] {job}

 Write one training record per Trial of a training Job: model turns, TITO tokens, rewards.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    job      <str>  A local training Job's id. [required]                                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --rewards                                                        Export its rewards as training  │
│                                                                  records. Required.              │
│ --trial                                                  <str>   Only this Trial of the Job.     │
│                                                                  Repeatable.                     │
│ --verifier                                               <str>   Use only this verifier, as name │
│                                                                  or name@version. Repeatable.    │
│ --aggregate                                              <str>   Combine rewards on one target:  │
│                                                                  sum, mean, last.                │
│                                                                  [default: sum]                  │
│ --include-off-recording    --no-include-off-recording            Keep rewards on steps a         │
│                                                                  replayed App answered off its   │
│                                                                  recording.                      │
│                                                                  [default:                       │
│                                                                  no-include-off-recording]       │
│ --out                                                    <path>  Where to write JSONL.           │
│                                                                  [default: training.jsonl]       │
│ --help                                                           Show this message and exit.     │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural job inspect`

```text

 Usage: plural job inspect [OPTIONS] {job_id}

 Find out why a Job's Trials failed: one Finding per failed dev Trial.

 The Inspector reads each failed Trial's evidence, names its critical step and
 a cause (model, context, tools, instructions, Harness, environment, grader,
 task, integrity), and tests an Agent cause by forking the Trial with the
 cause removed. Held-out Trials are never looked at. Findings are saved beside
 the Job, and on the hosted Job when it was recorded.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    job_id      <str>  A finished local Job. [required]                                         │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --depth              <str>                 quick: no forks. standard: a fork or two per Agent    │
│                                            cause. deep: fork every cause.                        │
│                                            [default: standard]                                   │
│ --budget-usd         <float range> [x>=0]  What forks may spend in all, in USD. [default: 2.0]   │
│ --model              <str>                 The Inspector's model.                                │
│ --fork-model         <str>                 A model forks may switch the Agent to. Repeatable;    │
│                                            any if unset.                                         │
│ --trial              <str>                 Inspect only this failed Trial. Repeatable.           │
│ --concurrency        <int range> [x>=1]    Trials inspected at once. [default: 4]                │
│ --json                                     Print machine-readable JSON.                          │
│ --help                                     Show this message and exit.                           │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural job list`

```text

 Usage: plural job list [OPTIONS]

 List Jobs, newest first, labeled local or hosted.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --local           Only local Jobs.                                                               │
│ --hosted          Only hosted Jobs.                                                              │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural job pause`

```text

 Usage: plural job pause [OPTIONS] {job_id}

 Pause a live run, or one roster Agent, until you resume it. Measuring goes on.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    job_id      <str>  Live Job id. [required]                                                  │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --agent  -a      <str>  One roster Agent; by default the whole live run.                         │
│ --json                  Print machine-readable JSON.                                             │
│ --help                  Show this message and exit.                                              │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural job record`

```text

 Usage: plural job record [OPTIONS] {job_id}

 Record a finished local Job in the hosted project, with every Trial execution.

 The hosted Job pins the pushed revisions the local Job ran, so push those
 first, or pass --push-pinned when your files changed since the run.
 Recording again, or recording a Job that ran with --record, uploads what
 the hosted Job does not hold yet and republishes each Trial it already
 holds, so its outcome, score, seats, and gates match the local Job now.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    job_id      <str>  Finished local Job to record in the hosted project. [required]           │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --push-pinned          First push the exact inputs the Job ran that are not hosted yet, from the │
│                        copies the run kept, as unversioned revisions that do not become current. │
│                        Your files are not touched.                                               │
│ --json                 Print machine-readable JSON.                                              │
│ --help                 Show this message and exit.                                               │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural job report`

```text

 Usage: plural job report [OPTIONS] {job_id}

 How an Agent performs, why it fails, what changed, and why to trust the numbers.

 Code computes every number, each with the Trials it came from. A summary,
 when asked for, may only cite those numbers; one that writes its own is
 rejected. Writes report.md and report.json beside the Job.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    job_id      <str>  A finished local Job. [required]                                         │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --compare         <str>  A Job to compare with: paired, on dev and held-out Tasks.               │
│ --findings               List each Finding, not only the breakdown by cause.                     │
│ --summary                Have a model write a summary that cites the computed numbers.           │
│ --model           <str>  The summary's model. [default: openai/gpt-5.6-terra]                    │
│ --json                   Print machine-readable JSON.                                            │
│ --help                   Show this message and exit.                                             │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural job rerun`

```text

 Usage: plural job rerun [OPTIONS] {job_id}

 Run a Job again with the exact inputs it used. Creates a new, linked Job.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    job_id      <str>  Job to run again with its original pinned inputs. [required]             │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --record          Record the rerun in the hosted project as it runs.                             │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural job resume`

```text

 Usage: plural job resume [OPTIONS] {job_id}

 Resume a live run, or one roster Agent, you paused.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    job_id      <str>  Live Job id. [required]                                                  │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --agent  -a      <str>  One roster Agent; by default the whole live run.                         │
│ --json                  Print machine-readable JSON.                                             │
│ --help                  Show this message and exit.                                              │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural job show`

```text

 Usage: plural job show [OPTIONS] {job_id}

 Show a Job and its Trials (local first, then hosted).

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    job_id      <str>  Job id. [required]                                                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --follow          Stream progress until it finishes.                                             │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural job stop`

```text

 Usage: plural job stop [OPTIONS] {job_id}

 Stop a live run for good: each Trial finishes with a last measurement.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    job_id      <str>  Live Job id. [required]                                                  │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural model`

```text

 Usage: plural model [OPTIONS] COMMAND [ARGS]...

 List the models you may run.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ list  List models your account may use.                                                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural model list`

```text

 Usage: plural model list [OPTIONS]

 List models your account may use.

 Signed in to an organization, this lists the models the organization offers:
 its own endpoints and private models, and any it explicitly allows. `--all`
 lists the whole catalog and marks models the organization does not permit.
 Outside an organization, or signed out, it lists the whole catalog.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --provider        <str>  Only this provider.                                                     │
│ --all                    Every catalog model, not only the ones your organization offers.        │
│ --json                   Print machine-readable JSON.                                            │
│ --help                   Show this message and exit.                                             │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural project`

```text

 Usage: plural project [OPTIONS] COMMAND [ARGS]...

 Register and inspect projects. `plural init` creates one.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ show  Show a project, local copy first, then hosted.                                             │
│ push  Push every local resource to the bound hosted project.                                     │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural project push`

```text

 Usage: plural project push [OPTIONS]

 Push every local resource to the bound hosted project.

 Each changed resource becomes a new numbered revision, dependencies first.
 Existing revisions are never overwritten or deleted, and versions never
 block a push. Label a revision with `plural <kind> release NAME VERSION`.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --yes      -y             Push without asking.                                                   │
│ --bump             <str>  patch: when a manifest's version already names a revision, label the   │
│                           new revision with the next free patch version instead of none.         │
│ --force                   Add revisions even if the hosted copy changed since this checkout last │
│                           synced.                                                                │
│ --connect                 Bind to the hosted project that already has this name.                 │
│ --name             <str>  Hosted project name, when this checkout is not bound yet.              │
│ --json                    Print machine-readable JSON.                                           │
│ --help                    Show this message and exit.                                            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural project show`

```text

 Usage: plural project show [OPTIONS] {name}

 Show a project, local copy first, then hosted.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  Project name. [required]                                                   │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --local           Only look at local files.                                                      │
│ --hosted          Only look at the hosted project.                                               │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural push`

```text

 Usage: plural push [OPTIONS]

 Push every local resource to the bound hosted project.

 Each changed resource becomes a new numbered revision, dependencies first.
 Existing revisions are never overwritten or deleted, and versions never
 block a push. Label a revision with `plural <kind> release NAME VERSION`.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --yes      -y             Push without asking.                                                   │
│ --bump             <str>  patch: when a manifest's version already names a revision, label the   │
│                           new revision with the next free patch version instead of none.         │
│ --force                   Add revisions even if the hosted copy changed since this checkout last │
│                           synced.                                                                │
│ --connect                 Bind to the hosted project that already has this name.                 │
│ --name             <str>  Hosted project name, when this checkout is not bound yet.              │
│ --json                    Print machine-readable JSON.                                           │
│ --help                    Show this message and exit.                                            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural run`

```text

 Usage: plural run [OPTIONS]

 Run one Task or Benchmark with a model or a saved Agent. Every run is a new Job.

 The Job runs from this machine. Its Trials execute in the Runtime each
 Environment declares: local, docker, or a cloud sandbox such as daytona.
 In a bound project you're signed in to, it is recorded there; --no-record keeps it
 local.

 NAME@REF runs that exact pushed revision even after your files have
 moved on. It is restored under .plural/versions without touching them.

 For an Agent with its own endpoint, the run first asks the server what
 model it is running and shows it with a fingerprint. Accept it once and
 later runs of the same model go ahead; if the fingerprint changes, you
 are asked again.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --task              -t                 <str>                 Task to run: NAME[@REF], where REF  │
│                                                              is a revision number (@3), a        │
│                                                              release version (@1.0.0), or a      │
│                                                              content hash.                       │
│ --benchmark         -b                 <str>                 Benchmark to run: NAME[@REF], where │
│                                                              REF is a revision number (@3), a    │
│                                                              release version (@1.0.0), or a      │
│                                                              content hash.                       │
│ --model             -m                 <str>                 Catalog model id. Repeat it, or     │
│                                                              --harness, to run one Agent per     │
│                                                              pair (a grid).                      │
│ --harness                              <str>                 Harness for --model. Default:       │
│                                                              native (Plural's built-in tool      │
│                                                              loop).                              │
│ --agent             -a                 <str>                 Saved Agent to run: NAME[@REF],     │
│                                                              where REF is a revision number      │
│                                                              (@3), a release version (@1.0.0),   │
│                                                              or a content hash.                  │
│ --record                --no-record                          Run here, and record the Job in the │
│                                                              hosted project as it runs, so       │
│                                                              Plural can verify its Trials.       │
│                                                              Inputs the hosted project lacks are │
│                                                              pushed first. On by default in a    │
│                                                              bound project you're signed in to;  │
│                                                              --no-record keeps the run on this   │
│                                                              machine.                            │
│ --evaluation-track                     <str>                 Run a Benchmark under one of its    │
│                                                              evaluation tracks, by id, so the    │
│                                                              results can be published. Implies   │
│                                                              --record, and uses the track's      │
│                                                              attempts.                           │
│ --attempts                             <int range> [x>=1]    Advanced: Trials per Task (default  │
│                                                              1).                                 │
│ --heldout                                                    Run only the Benchmark's held-out   │
│                                                              Tasks. Each such run is a peek, and │
│                                                              is counted.                         │
│ --concurrency       -n                 <str>                 Trials to run at once: a number, or │
│                                                              auto to size it from this machine,  │
│                                                              the runtime, and where the model    │
│                                                              runs.                               │
│                                                              [default: auto]                     │
│ --plural-version                       <str>                 Plural to install in Docker and     │
│                                                              remote sandboxes: a version, or     │
│                                                              latest. Default: this CLI's own     │
│                                                              code.                               │
│ --dry-run                                                    Advanced: validate and show the     │
│                                                              plan without running.               │
│ --listen                               <str>                 For an external Agent: HOST:PORT    │
│                                                              where this run serves its episodes. │
│                                                              [default: 127.0.0.1:0]              │
│ --public-url                           <str>                 For an external Agent: the https    │
│                                                              base URL it reaches this run at,    │
│                                                              when that differs from --listen,    │
│                                                              such as behind a proxy.             │
│ --tls-cert                             <path>                For an external Agent: the          │
│                                                              certificate to serve https with.    │
│ --tls-key                              <path>                For an external Agent: the key of   │
│                                                              --tls-cert.                         │
│ --yes               -y                                       Use an endpoint Agent's model       │
│                                                              without asking, even one you have   │
│                                                              not accepted.                       │
│ --budget-usd                           <float range> [x>=0]  At most what the Agents may spend   │
│                                                              on models. Each Trial gets an even  │
│                                                              share as its cost limit, and no     │
│                                                              Trial starts once it is spent.      │
│ --detach                                                     Run the Job in a Daytona sandbox    │
│                                                              the hosted project starts, instead  │
│                                                              of on this machine, and return.     │
│                                                              Only a Plural key is needed. Its    │
│                                                              Environments must use the local     │
│                                                              Runtime, which runs inside the      │
│                                                              sandbox. It records the Job in the  │
│                                                              hosted project as it runs. Follow   │
│                                                              it with plural job show.            │
│ --runtime                              <str>                 With --detach: the project's        │
│                                                              Daytona Runtime to start the        │
│                                                              sandbox for, on Plural's account or │
│                                                              its own stored credentials. Needed  │
│                                                              when it has several.                │
│ --credential                           <str>                 For a live Benchmark:               │
│                                                              AGENT:NAME=HOSTED_NAME binds a      │
│                                                              roster Agent's credential to one    │
│                                                              saved with `plural secret set       │
│                                                              HOSTED_NAME --for agent`. Repeat    │
│                                                              it; names only, never a value.      │
│ --json                                                       Print machine-readable JSON.        │
│ --help                                                       Show this message and exit.         │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime`

```text

 Usage: plural runtime [OPTIONS] COMMAND [ARGS]...

 Choose where Environments run.

 Start with `plural runtime providers` to see what each provider needs, then `plural runtime
 create` to add a Runtime to your project and `plural runtime use <runtime> <environment>` to run
 an Environment on it.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ providers  List the providers a Runtime can use and what each needs.                             │
│ provider   Explain one provider: its credentials and every setting.                              │
│ list       List the current project's Runtimes.                                                  │
│ show       Show one project Runtime and the settings Environments copy from it.                  │
│ create     Add a Runtime to the current project.                                                 │
│ edit       Change a project Runtime's settings or credentials.                                   │
│ delete     Delete a project Runtime and its saved credentials.                                   │
│ use        Run Environments on a project Runtime by copying its settings into environment.yaml.  │
│ doctor     Check each sandbox provider, and the isolation its Trials get.                        │
│ sweep      Delete your sandboxes that no running Job is using.                                   │
│ template   Runtime templates: an account's approved provider configurations. Admins only.        │
│ policy     Which Runtimes an organization's members may create and run on.                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime create`

```text

 Usage: plural runtime create [OPTIONS] [name]

 Add a Runtime to the current project.

 Run it with no options for a guided setup that explains each setting. In a
 script, pass --template or --provider with --set and --credentials-from-env.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  Runtime name, such as 'GPU sandbox'.                                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --template                                     <str>  Start from this Runtime template (slug or  │
│                                                       id).                                       │
│ --provider                                     <str>  Configure a provider directly instead of a │
│                                                       template.                                  │
│ --set                                          <str>  A setting as key=value, such as --set      │
│                                                       cpus=2. Repeat for more; repeat a list     │
│                                                       setting to add items, such as --set        │
│                                                       python_packages=duckdb --set               │
│                                                       python_packages=polars. See `plural        │
│                                                       runtime provider <id>` for every key.      │
│ --credential                                   <str>  A credential name, such as                 │
│                                                       DAYTONA_API_KEY, to be prompted for        │
│                                                       without echoing; KEY=VALUE also works but  │
│                                                       leaves the value in your shell history.    │
│ --credentials-from-env                                Read every credential the provider needs   │
│                                                       from environment variables of the same     │
│                                                       name.                                      │
│ --plural-credentials      --own-credentials           Start sandboxes on Plural's account,       │
│                                                       billed to your credits as compute usage,   │
│                                                       or with your own provider credentials.     │
│                                                       Defaults to Plural's account where the     │
│                                                       provider offers it, unless you pass        │
│                                                       credentials.                               │
│ --description                                  <str>  What this Runtime is for.                  │
│ --advanced                                            Also prompt for advanced settings.         │
│ --no-input                                            Never prompt; fail when something required │
│                                                       is missing.                                │
│ --json                                                Print machine-readable JSON.               │
│ --help                                                Show this message and exit.                │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime delete`

```text

 Usage: plural runtime delete [OPTIONS] {runtime}

 Delete a project Runtime and its saved credentials.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    runtime      <str>  Runtime slug or id. [required]                                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --yes   -y        Do not ask for confirmation.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime doctor`

```text

 Usage: plural runtime doctor [OPTIONS]

 Check each sandbox provider, and the isolation its Trials get.

 With --conformance, run the suite and cache the report; the engine reads it
 to label each Trial's isolation. With --runtime, check the project Runtime whose
 sandboxes Plural starts on its own Daytona account: its report is its own.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --provider            <str>  Check only this provider. Repeat for more.                          │
│ --conformance                Run the conformance suite: real probes in real sandboxes. Takes a   │
│                              minute or two per provider and creates a few short-lived sandboxes. │
│ --image               <str>  Image the conformance sandboxes start from.                         │
│ --allowed-host        <str>  A public host the allowlist check may reach. [default: pypi.org]    │
│ --runtime             <str>  Check this project's Daytona Runtime on Plural's account, through   │
│                              Plural.                                                             │
│ --json                       Print machine-readable JSON.                                        │
│ --help                       Show this message and exit.                                         │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime edit`

```text

 Usage: plural runtime edit [OPTIONS] {runtime}

 Change a project Runtime's settings or credentials.

 Environments keep the settings they copied. Run `plural runtime use` again
 to update them.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    runtime      <str>  Runtime slug or id. [required]                                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --set                                          <str>  A setting as key=value, such as --set      │
│                                                       cpus=2. Repeat for more; repeat a list     │
│                                                       setting to add items, such as --set        │
│                                                       python_packages=duckdb --set               │
│                                                       python_packages=polars. See `plural        │
│                                                       runtime provider <id>` for every key.      │
│ --unset                                        <str>  Return a setting to its default.           │
│ --credential                                   <str>  A credential name, such as                 │
│                                                       DAYTONA_API_KEY, to be prompted for        │
│                                                       without echoing; KEY=VALUE also works but  │
│                                                       leaves the value in your shell history.    │
│ --credentials-from-env                                Read every credential the provider needs   │
│                                                       from environment variables of the same     │
│                                                       name.                                      │
│ --plural-credentials      --own-credentials           Start sandboxes on Plural's account,       │
│                                                       billed to your credits as compute usage,   │
│                                                       or with your own provider credentials.     │
│                                                       Defaults to Plural's account where the     │
│                                                       provider offers it, unless you pass        │
│                                                       credentials.                               │
│ --name                                         <str>  A new name.                                │
│ --description                                  <str>  A new description.                         │
│ --advanced                                            Also prompt for advanced settings.         │
│ --no-input                                            Never prompt; fail when something required │
│                                                       is missing.                                │
│ --json                                                Print machine-readable JSON.               │
│ --help                                                Show this message and exit.                │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime list`

```text

 Usage: plural runtime list [OPTIONS]

 List the current project's Runtimes.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime policy`

```text

 Usage: plural runtime policy [OPTIONS] COMMAND [ARGS]...

 Which Runtimes an organization's members may create and run on.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ set  Set the organization's Runtime policy. Owners and admins only.                              │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime policy set`

```text

 Usage: plural runtime policy set [OPTIONS]

 Set the organization's Runtime policy. Owners and admins only.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ *  --mode         <str>  open lets members configure any allowed provider; templates-only limits │
│                          them to the account's templates.                                        │
│                          [required]                                                              │
│    --allow        <str>  A provider members may use. Repeat for more. Omit for all.              │
│    --json                Print machine-readable JSON.                                            │
│    --help                Show this message and exit.                                             │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime provider`

```text

 Usage: plural runtime provider [OPTIONS] {provider}

 Explain one provider: its credentials and every setting.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    provider      <str>  Provider id, such as daytona or docker. [required]                     │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime providers`

```text

 Usage: plural runtime providers [OPTIONS]

 List the providers a Runtime can use and what each needs.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime show`

```text

 Usage: plural runtime show [OPTIONS] {runtime}

 Show one project Runtime and the settings Environments copy from it.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    runtime      <str>  Runtime slug or id. [required]                                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime sweep`

```text

 Usage: plural runtime sweep [OPTIONS]

 Delete your sandboxes that no running Job is using.

 Every sandbox a Trial creates is labeled with your owner name. A sandbox
 whose Job is no longer running here is an orphan, left by a process that
 died before it could clean up.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --provider        <str>  Provider to sweep. [default: daytona]                                   │
│ --yes                    Delete without asking.                                                  │
│ --json                   Print machine-readable JSON.                                            │
│ --help                   Show this message and exit.                                             │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime template`

```text

 Usage: plural runtime template [OPTIONS] COMMAND [ARGS]...

 Runtime templates: an account's approved provider configurations. Admins only.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ list     List the account's Runtime templates.                                                   │
│ show     Show one Runtime template.                                                              │
│ create   Add a Runtime template to the account. Organization owners and admins only.             │
│ edit     Change a Runtime template. Project Runtimes made from it follow the change.             │
│ disable  Stop a template from being used, without deleting it.                                   │
│ enable   Allow a disabled template to be used again.                                             │
│ delete   Delete a template and its credentials. Refused while project Runtimes use it.           │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime template create`

```text

 Usage: plural runtime template create [OPTIONS] [name]

 Add a Runtime template to the account. Organization owners and admins only.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  Template name, such as 'Daytona US'.                                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --provider                                          <str>  Provider id.                          │
│ --set                                               <str>  A setting as key=value, such as --set │
│                                                            cpus=2. Repeat for more; repeat a     │
│                                                            list setting to add items, such as    │
│                                                            --set python_packages=duckdb --set    │
│                                                            python_packages=polars. See `plural   │
│                                                            runtime provider <id>` for every key. │
│ --credential                                        <str>  A credential name, such as            │
│                                                            DAYTONA_API_KEY, to be prompted for   │
│                                                            without echoing; KEY=VALUE also works │
│                                                            but leaves the value in your shell    │
│                                                            history.                              │
│ --credentials-from-env                                     Read every credential the provider    │
│                                                            needs from environment variables of   │
│                                                            the same name.                        │
│ --lock                                              <str>  A setting project Runtimes may not    │
│                                                            change. Repeat for more.              │
│ --share-credentials       --no-share-credentials           Let members' local runs use this      │
│                                                            template's credentials.               │
│                                                            [default: no-share-credentials]       │
│ --plural-credentials      --own-credentials                Start sandboxes on Plural's account,  │
│                                                            billed to your credits as compute     │
│                                                            usage, or with your own provider      │
│                                                            credentials. Defaults to Plural's     │
│                                                            account where the provider offers it, │
│                                                            unless you pass credentials.          │
│ --description                                       <str>  What this template is for.            │
│ --advanced                                                 Also prompt for advanced settings.    │
│ --no-input                                                 Never prompt; fail when something     │
│                                                            required is missing.                  │
│ --json                                                     Print machine-readable JSON.          │
│ --help                                                     Show this message and exit.           │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime template delete`

```text

 Usage: plural runtime template delete [OPTIONS] {template}

 Delete a template and its credentials. Refused while project Runtimes use it.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    template      <str>  Template slug or id. [required]                                        │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --yes   -y        Do not ask for confirmation.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime template disable`

```text

 Usage: plural runtime template disable [OPTIONS] {template}

 Stop a template from being used, without deleting it.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    template      <str>  Template slug or id. [required]                                        │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime template edit`

```text

 Usage: plural runtime template edit [OPTIONS] {template}

 Change a Runtime template. Project Runtimes made from it follow the change.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    template      <str>  Template slug or id. [required]                                        │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --set                                               <str>  A setting as key=value, such as --set │
│                                                            cpus=2. Repeat for more; repeat a     │
│                                                            list setting to add items, such as    │
│                                                            --set python_packages=duckdb --set    │
│                                                            python_packages=polars. See `plural   │
│                                                            runtime provider <id>` for every key. │
│ --unset                                             <str>  Return a setting to its default.      │
│ --credential                                        <str>  A credential name, such as            │
│                                                            DAYTONA_API_KEY, to be prompted for   │
│                                                            without echoing; KEY=VALUE also works │
│                                                            but leaves the value in your shell    │
│                                                            history.                              │
│ --credentials-from-env                                     Read every credential the provider    │
│                                                            needs from environment variables of   │
│                                                            the same name.                        │
│ --lock                                              <str>  Replace the locked settings.          │
│ --share-credentials       --no-share-credentials           Whether members' local runs may use   │
│                                                            this template's credentials.          │
│ --plural-credentials      --own-credentials                Start sandboxes on Plural's account,  │
│                                                            billed to your credits as compute     │
│                                                            usage, or with your own provider      │
│                                                            credentials. Defaults to Plural's     │
│                                                            account where the provider offers it, │
│                                                            unless you pass credentials.          │
│ --name                                              <str>  A new name.                           │
│ --description                                       <str>  A new description.                    │
│ --json                                                     Print machine-readable JSON.          │
│ --help                                                     Show this message and exit.           │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime template enable`

```text

 Usage: plural runtime template enable [OPTIONS] {template}

 Allow a disabled template to be used again.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    template      <str>  Template slug or id. [required]                                        │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime template list`

```text

 Usage: plural runtime template list [OPTIONS]

 List the account's Runtime templates.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime template show`

```text

 Usage: plural runtime template show [OPTIONS] {template}

 Show one Runtime template.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    template      <str>  Template slug or id. [required]                                        │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural runtime use`

```text

 Usage: plural runtime use [OPTIONS] {runtime} [environments]...

 Run Environments on a project Runtime by copying its settings into environment.yaml.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    runtime           <str>  Runtime slug or id. [required]                                     │
│      environments      <str>  Environments to run on it. Defaults to the only Environment, if    │
│                               there is one.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --all           Every Environment in the project.                                                │
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural secret`

```text

 Usage: plural secret [OPTIONS] COMMAND [ARGS]...

 Set the values Apps and Verifiers need, stored encrypted.

 `--for project` (the default) is a project setup value: Apps' reset and snapshot commands and
 Verifiers use it. `--for agent` is your own value of a credential an Agent carries, such as your
 CRM token; every Agent you run that carries the name acts with it, and your coworkers save their
 own. The model never sees either. `plural env validate` lists what each App needs.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ list    List the secrets set in the project, or your own, never their values.                    │
│ set     Set a secret's value. Prompts without echoing.                                           │
│ delete  Remove a secret's value.                                                                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural secret delete`

```text

 Usage: plural secret delete [OPTIONS] {name}

 Remove a secret's value.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  The secret to remove. [required]                                           │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --for         <str>  project: a project setup value. agent: your own value of a credential       │
│                      Agents carry.                                                               │
│                      [default: project]                                                          │
│ --json               Print machine-readable JSON.                                                │
│ --help               Show this message and exit.                                                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural secret list`

```text

 Usage: plural secret list [OPTIONS]

 List the secrets set in the project, or your own, never their values.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --for         <str>  project: a project setup value. agent: your own value of a credential       │
│                      Agents carry.                                                               │
│                      [default: project]                                                          │
│ --json               Print machine-readable JSON.                                                │
│ --help               Show this message and exit.                                                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural secret set`

```text

 Usage: plural secret set [OPTIONS] {name}

 Set a secret's value. Prompts without echoing.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  The secret's name, as the App declares it. [required]                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --for             <str>  project: a project setup value. agent: your own value of a credential   │
│                          Agents carry.                                                           │
│                          [default: project]                                                      │
│ --from-env               Read the value from the environment variable of that name.              │
│ --json                   Print machine-readable JSON.                                            │
│ --help                   Show this message and exit.                                             │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural task`

```text

 Usage: plural task [OPTIONS] COMMAND [ARGS]...

 Create, validate, push, pull, and inspect Tasks.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ init      Create a Task with instructions, one Environment, and its Verifiers.                   │
│ validate  Check a resource and everything it depends on, then prove its Tasks are fair.          │
│ push      Validate and push an immutable, private revision to the bound project.                 │
│ release   Label the revision matching your files with a release version, pushing it first.       │
│ pull      Restore a hosted revision's editable files into this project.                          │
│ show      Show a resource: the local copy if there is one, otherwise the hosted one.             │
│ list      List resources of this kind, labeled local or hosted.                                  │
│ delete    Delete a resource's local folder, refusing while other local resources use it.         │
│ cases     Write one Task per case, each a copy of TASK with the case's fields.                   │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural task cases`

```text

 Usage: plural task cases [OPTIONS] {task} {path}

 Write one Task per case, each a copy of TASK with the case's fields.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    task      <str>   Task to copy for each case. [required]                                    │
│ *    path      <path>  Cases, as a .jsonl file or a .json or .yaml list. Each names its Task and │
│                        may set instructions, initial_state, expected, info, metadata, and goals. │
│                        [required]                                                                │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --replace                   Write over Tasks that already exist, such as on a rerun.             │
│ --benchmark  -b      <str>  Also add the Tasks to this Benchmark.                                │
│ --help                      Show this message and exit.                                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural task delete`

```text

 Usage: plural task delete [OPTIONS] {name}

 Delete a resource's local folder, refusing while other local resources use it.

 Without --hosted this is a local edit: the hosted project keeps the
 resource until you add --hosted.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  The Task to delete. [required]                                             │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --hosted            Also delete it from the hosted project. Jobs and Trials that pinned its      │
│                     revisions can still read them.                                               │
│ --yes     -y        Delete without asking.                                                       │
│ --json              Print machine-readable JSON.                                                 │
│ --help              Show this message and exit.                                                  │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural task init`

```text

 Usage: plural task init [OPTIONS] {name}

 Create a Task with instructions, one Environment, and its Verifiers.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  Task name. [required]                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --environment  -e      <str>  Environment the Task runs in.                                      │
│ --verifier             <str>  Verifier that scores it. Repeat for more.                          │
│ --help                        Show this message and exit.                                        │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural task list`

```text

 Usage: plural task list [OPTIONS]

 List resources of this kind, labeled local or hosted.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --local           Only list local resources.                                                     │
│ --hosted          Only list hosted resources.                                                    │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural task pull`

```text

 Usage: plural task pull [OPTIONS] [name]

 Restore a hosted revision's editable files into this project.

 Name a retained revision as NAME@REF.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  The resource: NAME[@REF], where REF is a revision number (@3), a release      │
│                    version (@1.0.0), or a content hash. Defaults to the resource directory you   │
│                    are in.                                                                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --with-deps          Also replace dependencies you already have with the exact revisions it      │
│                      pins. Missing dependencies are always restored.                             │
│ --force              Replace local files that differ. The old copy is kept under                 │
│                      .plural/backups.                                                            │
│ --json               Print machine-readable JSON.                                                │
│ --help               Show this message and exit.                                                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural task push`

```text

 Usage: plural task push [OPTIONS] [name]

 Validate and push an immutable, private revision to the bound project.

 The hosted project numbers revisions. Pushing content it already holds
 reuses that revision. Without --with-deps, every dependency must
 already be pushed with identical content. Nothing is uploaded unless
 the whole push can succeed.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  Resource name. Defaults to the resource directory you are in.                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --with-deps               Also push local dependencies that are not hosted yet.                  │
│ --force                   Add a revision even though the hosted resource moved since you last    │
│                           synced.                                                                │
│ --bump             <str>  patch: when a manifest's version already names a revision, label the   │
│                           new revision with the next free patch version instead of none.         │
│ --json                    Print machine-readable JSON.                                           │
│ --help                    Show this message and exit.                                            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural task release`

```text

 Usage: plural task release [OPTIONS] {name} {version}

 Label the revision matching your files with a release version, pushing it first.

 A version names one revision forever, so collaborators and Jobs can
 refer to it as name@VERSION.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name         <str>  Resource to release. [required]                                         │
│ *    version      <str>  Release version, MAJOR.MINOR.PATCH. [required]                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural task show`

```text

 Usage: plural task show [OPTIONS] [name]

 Show a resource: the local copy if there is one, otherwise the hosted one.

 An invalid local copy is shown with its problems, never swapped for the
 hosted one.
 NAME@REF shows that revision: the working copy when it holds
 exactly that content, otherwise the retained hosted revision.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  The resource: NAME[@REF], where REF is a revision number (@3), a release      │
│                    version (@1.0.0), or a content hash. Defaults to the resource directory you   │
│                    are in.                                                                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --local           Only read local files.                                                         │
│ --hosted          Only read the hosted project.                                                  │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural task validate`

```text

 Usage: plural task validate [OPTIONS] [name]

 Check a resource and everything it depends on, then prove its Tasks are fair.

 Each Task runs its reference policy, which must pass, and a do-nothing
 Agent and one that repeats the instructions, which must fail, in its
 own Runtime. Everything the Agent can read is scanned for the answer
 key, git history, solution files, Verifier code, and the Benchmark's
 canary, and each default Runtime is checked for how far its results
 can be trusted. A Task with a file a model reads (PDF, Office, CSV,
 text, image, audio, video) over the model gateway's size, page, sheet
 or slide cap is refused. A Task's probes are kept until the Task
 changes. Problems exit 1.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  Resource name. Defaults to the resource directory you are in.                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --probes    --no-probes                        Run the reference and the probe Agents.           │
│                                                --no-probes checks the files only.                │
│                                                [default: probes]                                 │
│ --rerun                                        Run the probes again, even for unchanged Tasks.   │
│ --random                   <int range> [x>=0]  Also run an Agent that takes this many random     │
│                                                actions. A pass is a warning.                     │
│                                                [default: 0]                                      │
│ --json                                         Print machine-readable JSON.                      │
│ --help                                         Show this message and exit.                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural trial`

```text

 Usage: plural trial [OPTIONS] COMMAND [ARGS]...

 Inspect, rerun, checkpoint, fork, review, and export Trials.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ show        Show a Trial's result, Verifier evidence, and artifacts (local first, then hosted).  │
│ rerun       Run one Trial again with its pinned inputs, as a new one-Trial Job.                  │
│ resume      Continue a Trial whose runner died from its latest run checkpoint.                   │
│ checkpoint  Name the moment after one step of a Trial, to fork from it or start a Task there.    │
│ fork        Continue a Trial from step k with other Agents, beside controls that rerun the       │
│             original.                                                                            │
│ ask         Ask the Inspector one question about a Trial, answered from its evidence.            │
│ reward      List a training Job Trial's reward ledger.                                           │
│ export      Export a Trial's record as an ATIF trajectory or a chat transcript.                  │
│ review      List and submit human reviews.                                                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural trial ask`

```text

 Usage: plural trial ask [OPTIONS] {trial_id} {question}

 Ask the Inspector one question about a Trial, answered from its evidence.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    trial_id      <str>  A local Trial. [required]                                              │
│ *    question      <str>  What to ask about it. [required]                                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --model        <str>  The Inspector's model.                                                     │
│ --json                Print machine-readable JSON.                                               │
│ --help                Show this message and exit.                                                │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural trial checkpoint`

```text

 Usage: plural trial checkpoint [OPTIONS] {trial_id}

 Name the moment after one step of a Trial, to fork from it or start a Task there.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    trial_id      <str>  Trial to take the checkpoint from: a local Trial, or a hosted one by   │
│                           its id.                                                                │
│                           [required]                                                             │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ *  --step        <int>  The step the checkpoint is after. [required]                             │
│ *  --name        <str>  A lowercase name; a Task names it as TRIAL/NAME. [required]              │
│    --json               Print machine-readable JSON.                                             │
│    --help               Show this message and exit.                                              │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural trial export`

```text

 Usage: plural trial export [OPTIONS] {trial_id}

 Export a Trial's record as an ATIF trajectory or a chat transcript.

 Both are built from the Trial's episode record, the one the run kept.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    trial_id      <str>  A local Trial id. [required]                                           │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ *  --format        <str>   atif: an ATIF trajectory. chat: an OpenAI chat transcript. [required] │
│    --out           <path>  Where to write it. Default: stdout.                                   │
│    --help                  Show this message and exit.                                           │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural trial fork`

```text

 Usage: plural trial fork [OPTIONS] {trial_id}

 Continue a Trial from step k with other Agents, beside controls that rerun the original.

 The world (App State and workspace) is restored exactly. How the history
 reaches each Agent follows one rule: as its own conversation when it has
 every tool the history used, as a transcript when it lacks some, and not
 at all when it can't accept one. Each case but the first prints why.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    trial_id      <str>  Trial to continue: a local Trial, or a hosted one by its id.           │
│                           [required]                                                             │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --step              <int>               Continue after this step.                                │
│ --checkpoint        <str>               Continue from this Trial's checkpoint, by name.          │
│ --agent             <str>               A saved Agent to fork into. Repeat for several.          │
│ --model             <str>               A model to fork into, with --harness. Repeat for         │
│                                         several.                                                 │
│ --harness           <str>               Harness for --model.                                     │
│ --attempts          <int range> [x>=1]  Forks per Agent, and as many controls. [default: 3]      │
│ --seat              <str>               For a Trial several Agents share: the seat to replace.   │
│ --change            <str>               Change one thing at the fork point: a diagnostic fork.   │
│ --payload           <str>               The change's JSON payload.                               │
│ --gate              <str>               Judge forks and controls on this gate, not the whole     │
│                                         Trial. Repeat for several.                               │
│ --record                                Record the fork Job in the hosted project as it runs.    │
│ --json                                  Print machine-readable JSON.                             │
│ --help                                  Show this message and exit.                              │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural trial rerun`

```text

 Usage: plural trial rerun [OPTIONS] {trial_id}

 Run one Trial again with its pinned inputs, as a new one-Trial Job.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    trial_id      <str>  Trial to run again. [required]                                         │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --record          Record the rerun in the hosted project as it runs.                             │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural trial resume`

```text

 Usage: plural trial resume [OPTIONS] {trial_id}

 Continue a Trial whose runner died from its latest run checkpoint.

 An Environment with checkpoint_every marks run checkpoints as the episode
 runs. The world, the workspace, the clock, and the Agent's context are
 restored as they stood there, and the cost, turns, and time spent before carry over.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    trial_id      <str>  Interrupted local Trial to continue. [required]                        │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --budget-usd        <float range> [x>=0]  At most what the resumed execution may spend on        │
│                                           models, on top of what it had.                         │
│ --json                                    Print machine-readable JSON.                           │
│ --help                                    Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural trial review`

```text

 Usage: plural trial review [OPTIONS] COMMAND [ARGS]...

 List and submit human reviews.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ list    List Trials waiting for a human score.                                                   │
│ submit  Record a person's grades for a human Verifier's checks, or a judge's.                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural trial review list`

```text

 Usage: plural trial review list [OPTIONS]

 List Trials waiting for a human score.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --hosted          Hosted review assignments.                                                     │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural trial review submit`

```text

 Usage: plural trial review submit [OPTIONS] {target}

 Record a person's grades for a human Verifier's checks, or a judge's.

 With ``--verifier`` naming a judge, the grades calibrate it: they are kept
 beside the Trial and never change its score. Submissions are append-only.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    target      <str>  Trial id, or a review assignment id with --hosted. [required]            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --check           <str>  `check=value`: pass or fail for a pass_fail check, a number for a scale │
│                          or number, n/a when it does not apply. Repeatable.                      │
│ --verifier        <str>  Human Verifier (local).                                                 │
│ --feedback        <str>  Notes for the record.                                                   │
│ --hosted                 Submit a hosted assignment.                                             │
│ --help                   Show this message and exit.                                             │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural trial reward`

```text

 Usage: plural trial reward [OPTIONS] {trial_id}

 List a training Job Trial's reward ledger.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    trial_id      <str>  A local Trial id, from a training Job. [required]                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural trial show`

```text

 Usage: plural trial show [OPTIONS] {trial_id}

 Show a Trial's result, Verifier evidence, and artifacts (local first, then hosted).

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    trial_id      <str>  Trial id. [required]                                                   │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --follow          Stream progress until it finishes.                                             │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural validate`

```text

 Usage: plural validate [OPTIONS]

 Check every Environment, Verifier, Harness, Task, Agent and Benchmark in the project.

 Each resource is loaded with everything it depends on, as `plural <kind>
 validate` loads one, and every problem is listed rather than only the first.
 Then each valid Task runs its reference policy, which must pass, and the
 do-nothing and echo probes, which must fail. A Task's probes are kept until
 the Task changes. Problems exit 1.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --probes    --no-probes      Run every valid Task's reference and probe Agents. --no-probes      │
│                              checks the files only.                                              │
│                              [default: probes]                                                   │
│ --rerun                      Run the probes again, even for unchanged Tasks.                     │
│ --json                       Print machine-readable JSON.                                        │
│ --help                       Show this message and exit.                                         │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural verifier`

```text

 Usage: plural verifier [OPTIONS] COMMAND [ARGS]...

 Create, validate, push, pull, and inspect Verifiers.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ init      Create a Verifier: a program, a model, or a person grades each episode.                │
│ validate  Check a resource and everything it depends on, without uploading.                      │
│ push      Validate and push an immutable, private revision to the bound project.                 │
│ release   Label the revision matching your files with a release version, pushing it first.       │
│ pull      Restore a hosted revision's editable files into this project.                          │
│ show      Show a resource: the local copy if there is one, otherwise the hosted one.             │
│ list      List resources of this kind, labeled local or hosted.                                  │
│ delete    Delete a resource's local folder, refusing while other local resources use it.         │
│ check     Check a Verifier for the common mistakes, and prove the Tasks it grades are fair.      │
│ try       Run a Verifier on stored Trials and print what it gives, without saving anything.      │
│ apply     Run a Verifier on stored Trials, store its metric points, and add its rewards.         │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural verifier apply`

```text

 Usage: plural verifier apply [OPTIONS] {name}

 Run a Verifier on stored Trials, store its metric points, and add its rewards.

 Rewards are added only to a training Job's Trials. Records are kept under
 the Verifier's name and version. A Trial that already has rewards from
 this version is left as it is: bump the Verifier's version
 when its logic changes, so an export can choose which labels to use. Running
 metric points from ``measure`` replace the Verifier's earlier points in the
 Trial's metric series, unless this version's are already there. The Trial's
 score and metric values stay as the run recorded them. Pushed Jobs get the
 new records and points in the hosted project too.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  The Verifier, by name. [required]                                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --trial        <str>  A local Trial id. Repeatable.                                              │
│ --job          <str>  Every Trial of this local Job.                                             │
│ --json                Print machine-readable JSON.                                               │
│ --help                Show this message and exit.                                                │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural verifier check`

```text

 Usage: plural verifier check [OPTIONS] {name}

 Check a Verifier for the common mistakes, and prove the Tasks it grades are fair.

 It warns on a vague judge check or one that asks two things, a scale without
 levels, a check that reads only the answer when the Task changes the world,
 free text compared by exact match, a judge from the same model family as an
 Agent, no gate, and a last run where every Trial passed or every one failed.
 For a judge, it reports how often it agreed with the people who graded its
 Trials in `plural trial review`, per check, and lists each disagreement.
 Then each Task it grades runs its reference policy, which must pass, and the
 do-nothing and echo probes, which must fail. Problems exit 1.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  The Verifier, by name. [required]                                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --probes    --no-probes      Run the reference and probe Agents on the Tasks it grades.          │
│                              --no-probes only looks for mistakes.                                │
│                              [default: probes]                                                   │
│ --rerun                      Run the probes again, even for unchanged Tasks.                     │
│ --json                       Print machine-readable JSON.                                        │
│ --help                       Show this message and exit.                                         │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural verifier delete`

```text

 Usage: plural verifier delete [OPTIONS] {name}

 Delete a resource's local folder, refusing while other local resources use it.

 Without --hosted this is a local edit: the hosted project keeps the
 resource until you add --hosted.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  The Verifier to delete. [required]                                         │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --hosted            Also delete it from the hosted project. Jobs and Trials that pinned its      │
│                     revisions can still read them.                                               │
│ --yes     -y        Delete without asking.                                                       │
│ --json              Print machine-readable JSON.                                                 │
│ --help              Show this message and exit.                                                  │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural verifier init`

```text

 Usage: plural verifier init [OPTIONS] {name}

 Create a Verifier: a program, a model, or a person grades each episode.

 Without --type it asks one question: can a program check the result
 exactly? Yes makes a code Verifier; no makes a judge.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  Verifier name. [required]                                                  │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --type           <str>  code, judge, or human. Asked for when omitted in a terminal.             │
│ --model  -m      <str>  A judge's model. Default openai/gpt-5.6-luna.                            │
│ --help                  Show this message and exit.                                              │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural verifier list`

```text

 Usage: plural verifier list [OPTIONS]

 List resources of this kind, labeled local or hosted.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --local           Only list local resources.                                                     │
│ --hosted          Only list hosted resources.                                                    │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural verifier pull`

```text

 Usage: plural verifier pull [OPTIONS] [name]

 Restore a hosted revision's editable files into this project.

 Name a retained revision as NAME@REF.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  The resource: NAME[@REF], where REF is a revision number (@3), a release      │
│                    version (@1.0.0), or a content hash. Defaults to the resource directory you   │
│                    are in.                                                                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --with-deps          Also replace dependencies you already have with the exact revisions it      │
│                      pins. Missing dependencies are always restored.                             │
│ --force              Replace local files that differ. The old copy is kept under                 │
│                      .plural/backups.                                                            │
│ --json               Print machine-readable JSON.                                                │
│ --help               Show this message and exit.                                                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural verifier push`

```text

 Usage: plural verifier push [OPTIONS] [name]

 Validate and push an immutable, private revision to the bound project.

 The hosted project numbers revisions. Pushing content it already holds
 reuses that revision. Without --with-deps, every dependency must
 already be pushed with identical content. Nothing is uploaded unless
 the whole push can succeed.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  Resource name. Defaults to the resource directory you are in.                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --with-deps               Also push local dependencies that are not hosted yet.                  │
│ --force                   Add a revision even though the hosted resource moved since you last    │
│                           synced.                                                                │
│ --bump             <str>  patch: when a manifest's version already names a revision, label the   │
│                           new revision with the next free patch version instead of none.         │
│ --json                    Print machine-readable JSON.                                           │
│ --help                    Show this message and exit.                                            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural verifier release`

```text

 Usage: plural verifier release [OPTIONS] {name} {version}

 Label the revision matching your files with a release version, pushing it first.

 A version names one revision forever, so collaborators and Jobs can
 refer to it as name@VERSION.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name         <str>  Resource to release. [required]                                         │
│ *    version      <str>  Release version, MAJOR.MINOR.PATCH. [required]                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural verifier show`

```text

 Usage: plural verifier show [OPTIONS] [name]

 Show a resource: the local copy if there is one, otherwise the hosted one.

 An invalid local copy is shown with its problems, never swapped for the
 hosted one.
 NAME@REF shows that revision: the working copy when it holds
 exactly that content, otherwise the retained hosted revision.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  The resource: NAME[@REF], where REF is a revision number (@3), a release      │
│                    version (@1.0.0), or a content hash. Defaults to the resource directory you   │
│                    are in.                                                                       │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --local           Only read local files.                                                         │
│ --hosted          Only read the hosted project.                                                  │
│ --json            Print machine-readable JSON.                                                   │
│ --help            Show this message and exit.                                                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural verifier try`

```text

 Usage: plural verifier try [OPTIONS] {name}

 Run a Verifier on stored Trials and print what it gives, without saving anything.

 Its measure runs again on each recorded step and a Python check on the
 stored episode. On a training Job's Trials its reward runs on each step
 too, and its hindsight on the finished trajectory. Edit the Verifier and
 run this again to see the difference; the Agent is not run.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│ *    name      <str>  The Verifier, by name. [required]                                          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --trial        <str>  A local Trial id. Repeatable.                                              │
│ --job          <str>  Every Trial of this local Job.                                             │
│ --json                Print machine-readable JSON.                                               │
│ --help                Show this message and exit.                                                │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### `plural verifier validate`

```text

 Usage: plural verifier validate [OPTIONS] [name]

 Check a resource and everything it depends on, without uploading.

╭─ Arguments ──────────────────────────────────────────────────────────────────────────────────────╮
│   name      <str>  Resource name. Defaults to the resource directory you are in.                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --json          Print machine-readable JSON.                                                     │
│ --help          Show this message and exit.                                                      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```
<!-- /generated-cli-reference -->
