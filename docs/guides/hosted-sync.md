---
route: /docs/guides/hosted-sync
title: "Push and pull"
order: 107
description: "Share your project with your team by pushing it to a private hosted project as saved revisions, pull revisions back, and keep plural.lock in step."
audience: all
nav: true
nav_group: Platform
---
<!-- examples: first-project -->
# Push and pull

Use this page to share a project with your team through a private hosted project.

```bash
plural auth login
plural init support-eval --push
```

These commands sign you in and push the project to a new hosted project on
pluralintel.com. **Pushing** a resource saves a **revision**, a snapshot that never
changes, which your team can see and run. **Pulling** brings a revision's files back
into a checkout. [Revisions](../running/jobs.md#revisions) explains how they are hashed and named.

You never need to push to run: `plural run --record` pushes what a run needs. Pushing
never makes anything public ([Publish to the Hub](../platform/publish.md)).

## Bind a checkout to a hosted project

`plural init NAME --push` registers the local project and pushes every resource in it,
as `plural push` does. It overwrites no local file. If a hosted project with that name
exists, pass `--connect` to bind to it, or `--name` to create another.

The binding is in `.plural/project.json`, which you don't commit. The project
becomes your [scope](../cli/evaluation.md#hosted-projects). If your scope later selects
a different project or account, Plural refuses a push before it uploads. Run
`plural auth scope -p support-eval`, and push again. Scope never grants permissions
your credential doesn't have.

## Push

```bash
plural push
plural benchmark push support-triage --with-deps
plural agent push careful
```

`plural push` pushes every local resource, dependencies first. It prints the
plan and asks first, unless you pass `--yes`. Changed content becomes the next revision
number, such as `#4`, which the hosted project gives. Unchanged content uses the
revision that already holds it. Old revisions stay, and so do hosted resources not
in this checkout.

- **Newer work is protected.** If someone pushed after the revision you edited, Plural
  refuses the push. Pull theirs and apply your change again, or pass `--force` to add
  yours on top.
- **Dependencies come first.** A push stops if a dependency isn't pushed or has changed
  locally. `--with-deps` pushes it first.
- **A push saves everything or nothing.** It names the resource and field of each
  problem, such as `task/refund: expected: Extra inputs are not permitted`.
- **The CLI and the service must agree** on the fields they accept and on each content
  hash. If not, Plural saves nothing, and names both Plural versions. Install the
  service's version with `uv add plural==VERSION`.

### Release a version

For a citable name, such as `1.2.0` in a paper, release a revision:

```bash
plural benchmark release support-triage 1.2.0
```

`release` pushes the resource and its dependencies if they changed, then gives the
revision that version, forever. You must release a Benchmark before you publish it.

A `version:` line in a manifest asks for that version on the next push. If another
revision has it, the revision gets none, and the push names the command to label it. `plural push --bump
patch` gives each such revision the next patch version instead.

## What a push uploads

Each revision stores the resource's source files as a package, addressed by its
SHA-256. The service checks it on upload, and `pull` checks it before writing. The CLI refuses a package over 100 MiB compressed, and a resource directory
with a symbolic link. It also refuses files that look like credentials, such as `.env`,
`id_rsa`, `*.pem`, `*.key`, `.netrc`, and `credentials.json`. Declare secrets by name on
the App instead.

To leave a file out, list its path, relative to the resource's manifest, in a
`.pluralignore` beside it. Write one path per line, with `#` for comments. Entries
match exact file paths only, not patterns or directories. Plural always leaves out
`.git`, `.plural`, and `__pycache__`.

## The lock file

`plural.lock` records each pushed resource's revision number, release version, content
hash, package digest, dependencies, hosted IDs, and hosted project. Plural writes the file after each push and
pull. Commit it, and don't edit it by hand.

## Pull

```bash
plural benchmark pull support-triage
plural benchmark pull support-triage@1.2.0 --with-deps
```

A pull restores the current revision, or the one that `NAME@REF` names, with each
dependency this project doesn't have yet. `--with-deps` also replaces the dependencies
you have with the exact revisions that it pins.

If local files differ from the revision, the pull stops and names the directory.
Commit or move your edits, or pass `--force` to replace it, with a backup under
`.plural/backups/`.

`plural run` pulls the Task, Benchmark, or Agent it names when only the hosted project
has it. For example, `plural run -t ui-task -m openai/gpt-5.6-luna` works on a
Task created in the web app.

:::details Revisions without a source package
Revisions created in the web app, or pushed before Plural 0.15, have no source package.
A pull writes a Task, Agent, or Benchmark from its stored definition. Its directory is
the hosted slug, such as `tasks/ui-task/`, and `title:` keeps the display name. An Environment, Verifier, or Harness has code, so you can't pull it without a
package. Push it again from its source. Read [Migrate to 0.15](../migration/projects.md).
:::

## Upgrade Plural

Your project and the hosted platform each run a Plural release. They don't need to
match: the platform accepts pushes from older releases. Upgrade when you want a new
feature, or when a release fixes a bug you hit.

`plural init` asks for this release's patch series in `pyproject.toml`, such as
`plural[mcp]>=0.44.3,<0.45`. Take every bug fix in it with:

```bash
uv lock --upgrade-package plural
```

Before 1.0, a new minor release such as 0.45 may change behavior. Move to one on
purpose: edit the requirement, run `uv lock`, and run your Benchmarks again. To record
exactly which release produced a result you publish, pin one instead:
`plural==0.44.3`.

If a push fails because the two releases hash a resource differently, the message names
the side to upgrade and gives the command.

## Record a finished Job

`plural job record JOB_ID` needs the Job's revisions to be on the hosted project
already. `--push-pinned` pushes them from the copies in `.plural/packages`. Your
files don't change. These revisions get no version, and don't become current.
Read [Track runs and run in the cloud](../platform/runs.md).
