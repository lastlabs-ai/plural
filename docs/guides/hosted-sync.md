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

Your project lives on your computer. **Pushing** a resource, such as a Task or an
Agent, saves an unchangeable snapshot of it, a **revision**, in your private hosted
project on pluralintel.com, where your team can see it and run it. **Pulling** brings a
revision's editable files back into a checkout. How revisions are numbered, hashed, and
named in commands is in [Revisions](../running/jobs.md#revisions).

You never need to push anything to run. `plural run --record` pushes what a run needs
for you. Pushing never makes anything public; sharing a Benchmark on the public Hub is
a separate step, in [Publish to the Hub](../platform/publish.md).

## Bind a checkout to a hosted project

```bash
plural auth login
plural init support-eval --push
```

`--push` creates a private hosted project and registers the local project as it is; no
local file is overwritten. If a hosted project with that name already exists, the
command stops: pass `--connect` to bind to it, or `--name` to create a different one.
The binding is saved in `.plural/project.json`, which is not committed, and the project
becomes your [scope](../cli/evaluation.md#hosted-projects). Every push and pull from
this checkout goes to the bound project.

If your scope selects a different project or account, a push is refused before anything
is uploaded. Run `plural auth scope -p support-eval` and retry. Scope only selects a
destination; it never grants permissions your credential doesn't have.

## Push

```bash
plural project push
plural benchmark push support-triage --with-deps
plural agent push careful
```

`plural project push` pushes every local resource, dependencies first. It prints the
plan and asks before uploading; `--yes` skips the question. Changed content becomes the
next numbered revision, such as `#4`, and unchanged content reuses the revision that
already holds it. Old revisions stay, so earlier Jobs still point at what they ran.
Hosted resources that aren't in this checkout are left as they are.

- **You never bump anything.** The hosted project numbers revisions itself.
- **Someone else's newer work is protected.** When someone pushed a newer revision
  after the one you edited, the push is refused. Pull theirs and reapply your change, or
  pass `--force` to add yours on top.
- **Dependencies come first.** If a dependency isn't pushed yet or has changed locally,
  the push stops with nothing uploaded. `--with-deps` pushes those dependencies first.
- **A push saves everything or nothing.** Each problem names the resource and field,
  such as `task/refund: expected: Extra inputs are not permitted`.
- **The CLI and the service must agree.** Before uploading, the CLI checks which
  fields the service accepts, and the service refuses a revision whose content hash it
  computes differently. Either way nothing is saved, and the message names both Plural
  versions; install the service's with `uv add plural==VERSION`.

### Release a version

A number such as `#4` names a revision within one resource. When you want a name people
can cite, such as `1.2.0` in a paper or a changelog, release it:

```bash
plural benchmark release support-triage 1.2.0
```

`release` pushes the resource and its dependencies if they changed, then gives the
resulting revision that version, forever. Publishing a Benchmark requires one. A
`version:` line in a manifest asks for the same thing on its next push, when no other
revision has that version yet; otherwise the revision is saved without one, and the push
names the command to label it. `--bump patch` gives each such revision the next patch
version instead.

## What a push uploads

Each revision stores the resource's source files as a package, addressed by the SHA-256
of the archive. The service checks that digest on upload, and `pull` checks it again
before writing anything.

The CLI refuses to upload files that look like credentials, such as `.env`, private
keys (`id_rsa`, `*.pem`, `*.key`), `.netrc`, and `credentials.json`, a resource
directory that contains a symbolic link, and a package over 100 MiB compressed. Declare
secrets by name on the App that needs them, and keep their values out of resource
directories.

To leave a file out, list it in `.pluralignore` beside the resource's manifest: one path
per line relative to that directory, such as `data/raw.csv`, with `#` for comments.
Entries match exact file paths only, not patterns or directories. `.git`, `.plural`, and
`__pycache__` are always left out.

## The lock file

`plural.lock` records, for every pushed resource, its revision number, release version,
content hash, package digest, dependencies, and hosted IDs, with the hosted project they
belong to. Commit it. Plural writes it after each push and pull; don't edit it by hand.

## Pull

```bash
plural benchmark pull support-triage
plural benchmark pull support-triage@1.2.0 --with-deps
```

A pull restores the current revision, or the one `NAME@REF` names, with any dependency
this project doesn't have yet. `--with-deps` also replaces dependencies you already have
with the exact revisions it pins.

Your edits are never overwritten silently. If local files differ from the revision, the
pull stops and names the directory. Commit or move your edits, or pass `--force` to
replace the directory; the previous copy is kept under `.plural/backups/`.

`plural run` pulls the Task, Benchmark, or Agent it names when only the hosted project
has it, so `plural run -t ui-task -m openai/gpt-5.6-luna` works on a Task created in the
web app.

:::details Revisions without a source package
Revisions created in the web app, or pushed before Plural 0.15, have no source package.
A Task, Agent, or Benchmark is only data, so a pull writes its manifest and instructions
from the stored definition, in a directory named by the hosted slug, such as
`tasks/ui-task/`, with `title:` keeping the display name. An Environment, Verifier, or
Harness carries code and can't be pulled without a package; push it again from its
source directory. See [Migrate to 0.15](../migration/projects.md).
:::

## Record a finished Job

`plural job record JOB_ID` records a local Job that already finished. It uploads nothing
new by default: the revisions the Job ran must already be hosted. If you edited a
resource since, `job record` stops and names the fix:

```bash
plural job record JOB_ID --push-pinned
```

`--push-pinned` pushes each revision the Job ran from the copies Plural kept in
`.plural/packages`, without touching your files. They are saved without a version and
don't become current. See [Record runs and run in the cloud](../platform/runs.md).
