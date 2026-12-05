---
route: /docs/guides/hosted-sync
title: "Push and pull"
order: 107
description: "Share your project with your team by pushing it to a private hosted project as saved revisions, pull revisions back, and keep plural.lock in step."
audience: all
nav: true
nav_group: Platform
---
# Push and pull

**Pushing** a resource, such as a Task or an Agent, saves an unchangeable snapshot of
it, a **revision**, in your private hosted project on pluralintel.com, where your team
can see and run it. **Pulling** brings a revision's files back into a checkout. How
revisions are hashed and named is in [Revisions](../running/jobs.md#revisions).

You never need to push to run: `plural run --record` pushes what a run needs. Pushing
never makes anything public; see [Publish to the Hub](../platform/publish.md).

## Bind a checkout to a hosted project

```bash
plural auth login
plural init support-eval --push
```

`--push` creates a private hosted project and registers the local project as it is,
overwriting no local file. If a hosted project with that name exists, pass `--connect`
to bind to it, or `--name` to create a different one. The binding is saved in
`.plural/project.json`, which is not committed, and the project becomes your
[scope](../cli/evaluation.md#hosted-projects). If your scope later selects a different
project or account, a push is refused before uploading; run
`plural auth scope -p support-eval` and retry. Scope never grants permissions your
credential doesn't have.

## Push

```bash
plural project push
plural benchmark push support-triage --with-deps
plural agent push careful
```

`plural project push` pushes every local resource, dependencies first, after printing
the plan and asking (`--yes` skips the question). Changed content becomes the next
numbered revision, such as `#4`, which the hosted project numbers itself; unchanged
content reuses the revision that already holds it. Old revisions stay, and hosted
resources that aren't in this checkout are left as they are.

- **Someone else's newer work is protected.** When someone pushed a newer revision
  after the one you edited, the push is refused. Pull theirs and reapply your change, or
  pass `--force` to add yours on top.
- **Dependencies come first.** A push stops if a dependency isn't pushed or has
  changed locally; `--with-deps` pushes it first.
- **A push saves everything or nothing**, and names the resource and field of each
  problem, such as `task/refund: expected: Extra inputs are not permitted`.
- **The CLI and the service must agree** on the fields they accept and on each content
  hash. Otherwise nothing is saved, and the message names both Plural versions; install
  the service's with `uv add plural==VERSION`.

### Release a version

For a name people can cite, such as `1.2.0` in a paper, release a revision:

```bash
plural benchmark release support-triage 1.2.0
```

`release` pushes the resource and its dependencies if they changed, then gives the
resulting revision that version, forever. Publishing a Benchmark requires one. A
`version:` line in a manifest asks for the same on its next push, if no other revision
has that version yet; otherwise the revision is saved without one, and the push names
the command to label it. `plural project push --bump patch` gives each such revision
the next patch version instead.

## What a push uploads

Each revision stores the resource's source files as a package, addressed by the SHA-256
of the archive, which the service checks on upload and `pull` checks before writing.
The CLI refuses files that look like credentials (`.env`, `id_rsa`, `*.pem`, `*.key`,
`.netrc`, `credentials.json`), a resource directory that contains a symbolic link, and
a package over 100 MiB compressed. Declare secrets by name on the App instead.

To leave a file out, list its path relative to the resource's manifest in
`.pluralignore` beside it, one per line, with `#` for comments. Entries match exact
file paths only, not patterns or directories. `.git`, `.plural`, and `__pycache__` are
always left out.

## The lock file

`plural.lock` records, for every pushed resource, its revision number, release version,
content hash, package digest, dependencies, and hosted IDs, with the hosted project they
belong to. Plural writes it after each push and pull. Commit it, and don't edit it by
hand.

## Pull

```bash
plural benchmark pull support-triage
plural benchmark pull support-triage@1.2.0 --with-deps
```

A pull restores the current revision, or the one `NAME@REF` names, with any dependency
this project doesn't have yet; `--with-deps` also replaces the dependencies you have
with the exact revisions it pins. If local files differ from the revision, the pull
stops and names the directory. Commit or move your edits, or pass `--force` to replace
the directory; the previous copy is kept under `.plural/backups/`.

`plural run` pulls the Task, Benchmark, or Agent it names when only the hosted project
has it, so `plural run -t ui-task -m openai/gpt-5.6-luna` works on a Task created in the
web app.

:::details Revisions without a source package
Revisions created in the web app, or pushed before Plural 0.15, have no source package.
A pull writes a Task, Agent, or Benchmark from its stored definition, in a directory
named by the hosted slug, such as `tasks/ui-task/`, with `title:` keeping the display
name. An Environment, Verifier, or Harness carries code and can't be pulled without a
package; push it again from its source. See [Migrate to 0.15](../migration/projects.md).
:::

## Record a finished Job

`plural job record JOB_ID` needs the revisions the Job ran to be hosted already.
`--push-pinned` pushes them from the copies in `.plural/packages`, without touching
your files; they are saved without a version and don't become current. See
[Track runs and run in the cloud](../platform/runs.md).
