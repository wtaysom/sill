# Upgrading Sill

The [README](../README.md#upgrading) has the short version. This guide
covers every step in order, what to do when the upgrade stops, and three
things the upgrade decides for you: it keeps your database image, it closes
a database port that older versions left open, and it records which
embedding model your memories were indexed with.

## Before you start

Close the apps connected to Sill. The hook scripts change as soon as you
update the checkout. Each app keeps running the old memory server until
you restart it.
Leave [Sill's four Docker containers](../README.md#what-gets-installed)
running, including the database and `maintenance_worker`, which does
routine database cleanup.

The next two steps apply only if you set these up separately.

- **Scheduled sessions (beats).** Pause the [schedule](../scheduling/README.md)
  that runs `sill-worker --mode beat`, or stop it in its terminal.
- **ChatGPT tunnel.** If you [connected hosted ChatGPT to Sill](desktop-clients.md#hosted-chatgpt-chat-and-work-via-a-private-tunnel),
  stop the `tunnel-client` process for Sill.

In the checkout you installed from, run `git status`. If you see changes
of your own or a branch other than `main`, stop and look. For `On branch main`,
run `git pull`. If it says `HEAD detached at` v0.3.0, v0.3.1 or v0.3.2,
run `git fetch --tags` and then `git checkout v0.3.3`.

### Find your clients and projects

**Clients.** Look for a `sill` entry in each file below. In its `args`,
`--env-file` should be followed by the full path to this checkout's
`backend/.env`. Use one `--client` option for each match.

| Option | File | Where to look |
|---|---|---|
| `--client claude-code` | `~/.claude.json` | `sill` under `mcpServers` |
| `--client codex` | `~/.codex/config.toml` or `$CODEX_HOME/config.toml` if set | `[mcp_servers.sill]` |
| `--client claude-desktop` | `~/Library/Application Support/Claude/claude_desktop_config.json` | `sill` under `mcpServers` |

Without any `--client` options, Sill selects the Claude Code and Codex
commands it finds on your path, even if you haven't connected them yet.

**Project hooks.** Sill keeps no list of projects. To find its hook
files, replace `/path/to/projects` with the folder where you keep your
projects. This lists filenames only.

```bash
find /path/to/projects -type f \
  \( -path '*/.claude/settings.local.json' -o -path '*/.codex/hooks.json' \) \
  -exec grep -lF 'SILL_INSTANCE_ENV_FILE=' {} +
```

Check that `SILL_INSTANCE_ENV_FILE` in a hook command points to the same
`backend/.env`. Use the directory containing `.claude` or `.codex` as
`--hooks-for`. For example, `/projects/ferry/.claude/settings.local.json`
means `--hooks-for /projects/ferry`. Choose one project for the upgrade
and [check the others separately](#hooks).

**Home hooks.** Look for the same commands in `~/.claude/settings.json`
and `~/.codex/hooks.json`. Check the latter even if you set a custom
`CODEX_HOME` (see [Hooks](#hooks)). If you have only home hooks or no
hooks, omit `--hooks-for`. The upgrade takes no `--scope` option.

### Run the upgrade

This example is for both CLIs and one project. Use the options you found
above on both runs. To undo any settings changes later, keep private
copies of the relevant files now.

```bash
./upgrade.sh --dry-run --client claude-code --client codex --hooks-for /path/to/project
```

**From v0.3.0, v0.3.1 or v0.3.2**, expect `0 pending migrations.` There is no
database change. If the dry run fails or that line is missing or different,
[stop here](#if-it-stops). Otherwise, review any proposed [hook changes](#hooks)
and run the same command without `--dry-run`.

```bash
./upgrade.sh --client claude-code --client codex --hooks-for /path/to/project
```

## Flags

| Flag | What it does |
|---|---|
| `--dry-run` | Checks the installation and prints the plan without applying it. |
| `--client TARGET` | Refreshes the entry for `claude-code`, `codex` or `claude-desktop`. Repeat it for more than one. Without it, the upgrade refreshes the Claude Code and Codex CLIs it finds. |
| `--adopt-legacy` | Replaces a bare `sill-mcp` client entry left by v0.2. |
| `--archive-duplicates` | After the backup, archives the newer copy of each memory that repeats the same content from the same speaker. |
| `--hooks-for PATH` | Checks or refreshes one project's Claude Code and Codex hooks. |
| `--hooks-only` | With `--hooks-for`, refreshes hooks and skips the rest. |
| `--force-hooks` | With `--hooks-for`, applies changes to an existing Codex file or edited Sill hooks in Claude Code. Keeps settings in front of the command (`env NAME=value ...`). |
| `--no-verify` | Skips the extra smoke checks at the end. The upgrade still rebuilds, restarts and checks versions. |
| `--schema-only` | Applies migrations to a database and nothing else. For test fixtures. |

## What the dry run checks

The dry run is the same set of checks the upgrade begins with. None of
them changes anything.

- Python is 3.10 or later.
- The database container is running, belongs to this checkout's Compose
  project, and is on the data volume the settings name.
- The migration history in the database is one this checkout can continue
  from.
- If migration 010 is pending, as it is for v0.2, Sill checks for
  duplicate memories from the same speaker. It lists each pair and
  stops unless you pass `--archive-duplicates`.
- The running embedding service can be identified; see
  [the embedding model](#the-embedding-model-is-identified-not-changed).
- Whether the database container still publishes its port on every
  network interface; see
  [Closing the database port](#closing-the-database-port).
- Each selected client entry can be updated. A bare `sill-mcp` entry stops
  the check until you add `--adopt-legacy`.

With `--hooks-for`, it also reports proposed changes to the project's
hooks. It prints how many migrations are pending.

## What the upgrade does, in order

1. Runs the checks above.
2. Creates an empty private `backend/.env` if there is none. An empty file
   means the same defaults as no file.
3. Writes a backup to `backups/preupgrade-<timestamp>-<id>.sql.gz`, private
   to you, and checks that the archive is complete.
4. Records the embedding model, revision and dimension in `backend/.env`.
5. Closes the database port if it is open, as described below.
6. Builds the new worker image and reinstalls the package.
7. Stops the worker. If any migrations are pending, the database refuses
   new connections while they run. With `--archive-duplicates`, the
   reviewed copies are archived in this step.
8. Starts the embedding service and RabbitMQ with this version's settings,
   starts a new worker, and waits for each to be healthy.
9. Checks the running version and updates the selected client entries.
   With `--hooks-for`, it writes each [hook file](#hooks) marked
   `DRY: would refresh`. It then runs `./verify.sh --no-seed --no-hooks`
   and prints the `./verify.sh` command that checks the hooks.

The last line names the version, the number of migrations applied and the
backup file. Run the command after `To check the hooks as they are now wired`.
It keeps `--no-seed` and includes `--hooks-for` if you named a project.
The fourth check in `./verify.sh` reads the hook files and starts Sill's
own scripts on test events.
It also runs `sill conversations check`, using the project you named, if any.
Items under `TO DO` are steps for you. They do not fail the check.

Restart your clients and any tunnel you closed, repeat the
[memory check](../README.md#your-first-memory), then resume any schedule.

## If it stops

**Dry run from v0.3.0, v0.3.1 or v0.3.2.** Leave `--dry-run` on. Fix any error
it reports. If the count is missing or nonzero, check that you're in the
right checkout. Look for `Read-only preflight for` in the output and
check that it names your database container (`sill_db` by default).
Repeat the dry run. Proceed only when it succeeds and prints
`0 pending migrations.`

**During the upgrade.** Keep the error message and the backup path if
the script printed one.

- **Before the backup.** The script may have created an empty
  `backend/.env`. Fix what the message names and run the dry run again.
- **During migrations.** The upgrade stops if other clients are still
  connected. Read the last successful migration and the backup path in the
  output. If it reports that connections are still refused, run the
  recovery command it prints, from the same checkout. That command checks
  the selected database and allows connections again. Then address the
  reported failure and retry.
- **While closing the database port.** See that section below.

<a id="returning-to-v030-or-v031"></a>

### Returning to v0.3.0, v0.3.1 or v0.3.2

If the upgrade or the [memory check](../README.md#your-first-memory)
fails, close any clients and tunnel you reopened and keep scheduled
sessions paused. There is no automatic rollback.

**To go back to the old software**, keep a copy of these steps before
switching versions. All four releases use the same database schema. If
the database is healthy and the upgrade reported zero pending migrations,
you can keep it and any memories added since the backup.

1. In the same checkout, return to your previous version with
   `git checkout v0.3.2`, `git checkout v0.3.1` or `git checkout v0.3.0`.
   This switches the hook scripts back. It doesn't reinstall the package
   or replace the running worker.
2. Run that tag's `./upgrade.sh --dry-run` with the same `--client`
   options. Leave off `--hooks-for` so the old script leaves your hook
   settings alone. Stop if the dry run fails or doesn't say
   `0 pending migrations.` Otherwise, repeat without `--dry-run` to
   reinstall the package and rebuild the worker from that tag.
3. Check that `Upgrade complete: version` names your old version.
   Undo any unwanted settings edits from your copies, restart your clients
   and any tunnel, and repeat the memory check before resuming scheduled
   sessions.

**If you need to recover data**, `backups/preupgrade-*.sql.gz` contains
a compressed SQL copy of the database as it was before that run. It
doesn't include the software, `backend/.env` or client and hook settings.
Keep the original database and the archive from the first run. Follow
[Restoring a backup](RESTORE.md) to restore and check the copy in a
new, isolated database. Never load it over the live database.

## Coming from v0.2

The [README](../README.md#coming-from-v02) lists what the dry run will
raise. Two things about a v0.2 install are worth knowing as well:

- Its maintenance worker may have been stopped since the day it was
  installed. v0.2 started the worker before the database had finished
  loading its schema, the worker exited, and nothing restarted it. The
  upgrade starts a new one.
- v0.2.0 can no longer be installed from its tag, because the Debian 11
  package sources its database image used have been retired. Your existing
  image is unaffected, and the upgrade keeps it.

## Your database image is kept

New installs build PostgreSQL 16 on Debian Bookworm. An upgrade, or a
rerun of the installer, keeps the database image and data volume you
already have. It checks their identity and their Compose and volume
ownership before it changes anything, and again at the end. It refuses a
database that is missing, replaced or stopped; start a stopped database
with its existing configuration and retry.

The reason is collation. Moving an existing database to a newer operating
system image can change how text sorts underneath indexes that already
exist. That move needs a separate, backed-up migration, which this command
does not perform.

Two consequences:

- The existing image receives no PostgreSQL or operating system security
  updates through this upgrade. Debian Bullseye's PostgreSQL packages have
  reached end of life.
- Do not use `docker compose build` or `docker compose up` yourself to
  upgrade an existing database. Those commands bypass these checks and can
  recreate the database on a newer image while keeping the old data.

`reset.sh` deletes the database and starts a fresh one. It is neither an
upgrade nor a migration.

## Closing the database port

v0.2 published PostgreSQL on every network interface, with trust
authentication and no restart policy. On a shared network, another machine
could read and change the store without a password, and the database did
not come back after a reboot. This version publishes on `127.0.0.1` and
restarts unless stopped. A port binding cannot be changed on an existing
container, so the upgrade replaces the container and nothing else.

The dry run says it will. After the backup, and before the package, the
images or the schema change, the upgrade:

1. stops the worker and the database;
2. copies the database's data volume, using the database's own image, to a
   second volume named `<volume>_before_<backup timestamp>`;
3. starts a new container from the same image on the same volume, with
   this checkout's port and restart settings, and waits for it to be
   healthy.

It does this only when the image Compose would start is the one the
database already runs on, and it checks that again after the copy.

### If this step fails

No migration has run, and the package and worker image are still the old
ones. What the upgrade does next depends on how far it got:

- If the database could not be stopped or copied, or Compose did not
  replace the container, the upgrade starts the old container again,
  confirms it is running and stops.
- If a new container was created but did not come up healthy with the
  planned settings, the upgrade stops that container. It then tells you
  that the database is stopped, where the copy is, how to see what the
  container logged and the command that starts it.
- If you interrupt it while the database is stopped for the copy, it
  starts the old container again on the way out.

A copy that did not finish is removed. If it cannot be removed, the
message names it and says not to rely on it.

### The second volume

The second volume is the complete database as it was before the upgrade,
at the old schema. The upgrade never reads it again. Keep it until you
trust the upgraded store, then remove it:

```bash
docker volume ls --filter name=_before_
docker volume rm <that volume>
```

Going back to it is not automated.

### When the container is left as it is

In two cases the upgrade sets the restart policy in place and does not
replace the container:

- You want other machines to reach the database. Set
  `SILL_BIND_ADDR=0.0.0.0` in `backend/.env` before upgrading.
- The upgrade cannot prove that the image Compose would start is the one
  the database runs on, for example after a direct `docker compose build`.
  It warns and names the image tag. To close the port, point that tag back
  at the running image and upgrade again:

  ```bash
  docker tag "$(docker inspect --format '{{.Image}}' sill_db)" <tag from the warning>
  ./upgrade.sh
  ```

A rerun of the installer does not close the port. It says that the port is
open and that `upgrade.sh` closes it. A container published on one
specific address other than `127.0.0.1` is left as it is without a
warning.

## The embedding model is identified, not changed

Memories are indexed by an embedding model, and vectors from one model
cannot be compared with vectors from another. Before it restarts any
service, the upgrade works out which model, revision and dimension the
running service uses and checks them against the stored vectors and any
active profile. A rerun of the installer does the same.

- When `backend/.env` omits the model, revision or dimension, the upgrade
  adds them after the backup, so that later runs and direct Compose use
  agree. It adds only what is missing. Values you set and the rest of the
  file stay as they are, and a private `.env.embedding-identity.bak-*`
  keeps the previous file. A dry run only validates.
- An omitted revision is recorded as the snapshot the running service
  loaded. The service reports that hash only when it was started with one,
  and a v0.2 stack was not. In that case the upgrade reads the hash from
  the service's model cache, which records the one snapshot that `main`
  resolved to when the model was downloaded.
- If the cache holds several snapshots, the message lists them and asks
  you to set `EMBEDDING_REVISION` to the one your vectors came from.
- A symbolic revision that you set yourself, such as a branch name, is
  left untouched, but the restart refuses it: a matching label cannot
  prove that the same snapshot was loaded. To keep that embedding space,
  set `EMBEDDING_REVISION` to the hash the message reports and remove any
  conflicting shell override.
- If the identity cannot be proved, or a value you set conflicts with the
  running service, start the existing service with its previous
  configuration and resolve the mismatch the message names. The upgrade
  will not replace the service on a guess.

This records the identity of the service that is running now. It does not
vouch for vectors written under some earlier configuration, and it does
not activate a profile. Changing the embedding space is a migration of its
own; see [embedding profiles](EMBEDDING-PROFILES.md).

## Hooks

The hooks installed by v0.3.0, v0.3.1 or v0.3.2 run scripts in this checkout.
The commands in the hook files are the same as in v0.3.2, so the dry run
should report `already up to date` for an unedited v0.3.2 project hook file.
If the file hasn't changed, your approval of those commands in Codex
still applies.

- **Project hooks.** `--hooks-for` checks both clients' hook files, even
  if you selected just one MCP client. The dry run prints the file path.
  `already up to date` means no change. `DRY: would refresh` means the
  upgrade will write the file. `Leaving … untouched` means the upgrade
  will skip that file unless you add `--force-hooks`.

  This last case covers changes to an existing Codex file or to edited
  Claude Code hooks. The report names the scripts but hides the values.
  Check the command in the file before accepting a change. A refresh
  can replace the path to `backend/.env` (`SILL_INSTANCE_ENV_FILE`),
  change which Python runs the hook or remove arguments after the script
  name. To accept the changes, run
  `./upgrade.sh --hooks-for /path/to/project --hooks-only --force-hooks`.
  If the report says the file holds commands for Sill's hook scripts in
  another folder, left by a checkout that has since moved, remove those
  by hand first: `--force-hooks` would leave them and add this version's
  hooks beside them.
  For other projects, [refresh one at a time](../README.md#hooks-for-claude-code-and-codex).
- **Home hooks.** `--scope home` is an installer option. The upgrade
  leaves home hook files alone. It also leaves the old `sill notice`
  example in `~/.claude/CLAUDE.md`.
  [Update the Sill block by hand](../CHANGELOG.md#your-identity-card-and-home-instructions).
  If v0.3.0 put Sill hooks in
  `~/.codex/hooks.json` while you used a different `CODEX_HOME`, move the
  Sill entries into `$CODEX_HOME/hooks.json` by hand. Preserve other hooks
  in both files.

In Codex CLI, review and approve changed commands with `/hooks`.
