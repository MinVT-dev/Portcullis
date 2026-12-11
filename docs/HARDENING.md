# Hardening

How to run Portcullis so that a stolen password, a bug or a poisoned package can do as little as possible. Everything here is optional, and Portcullis works without it. `/admin security` (owners only) and `python -m portcullis --check` tell you which of these you haven't done yet.

The idea behind all of it: assume one of the bot's secrets will leak some day, and decide now how much that costs.

| If this leaks... | An attacker gets... | Limited by |
|---|---|---|
| The bot's **AMP password** | Whatever that AMP account may do | [A small AMP role](#1-give-the-bots-amp-account-a-small-role) |
| The **Discord token** | The bot's place in your Discord server | [A bot role without Administrator](#4-keep-the-discord-side-small), reset the token at once ([INCIDENT.md](INCIDENT.md)) |
| **Code running on the machine** (a bug, a bad package) | Whatever the user running the bot can do | [A low-rights user](#2-run-it-as-its-own-low-rights-user), [the lock file](#the-lock-file) |
| **A Manage Server member's account** | `/setup` and `/admin`, but not console commands | [Owner-only console settings](#4-keep-the-discord-side-small), [lockdown](#when-something-looks-wrong) |

## 1. Give the bot's AMP account a small role

The bot logs in to AMP with one account, so whatever that account may do, the bot may do, and so may anyone who gets its password. An account with the `>` grant (everything) can also create users and touch every instance.

Portcullis checks the account when it starts. With the default `PORTCULLIS_FULL_GRANTS=warn` it logs a warning, shows it in the start-up banner and in `--check`, and flags it in `/admin security`. Set `PORTCULLIS_FULL_GRANTS=refuse` to make the bot refuse to start on a full-admin account, once you have moved it to a smaller role. `allow` silences the warning.

What to give it, per game server (shard) you want Portcullis to manage:

| Feature | AMP permission it needs |
|---|---|
| See the server and its state | `view` |
| Start, stop, restart | `power.start`, `power.stop`, `power.restart` |
| Console relay | `console.read` |
| Console commands, whitelist and moderation commands, quick commands, chat | `console.send` |
| Player list | `analytics.users` |
| Backups: list, make, restore, delete | the backup permissions of the same shard |
| Schedules | the schedule permissions of the same shard |

Give it nothing on the AMP controller itself (no user management, no instance creation), and do not give it a role that spans every server unless you want it managing every server.

`/admin diagnostics` lists the account's grants and names the first one that is missing. **Caveat:** the exact grant strings are not yet checked on a real panel, so make the role, start the bot, run `/admin diagnostics`, and add what a feature is missing. A server line with a 403 names the permission.

Never turn on two-factor sign-in or a passkey for this account: a bot can't complete them.

## 2. Run it as its own low-rights user

Portcullis warns (or, with `PORTCULLIS_RUN_AS_ADMIN=refuse`, refuses to start) when it runs as root or as an elevated Administrator. A bug or a bad package then owns the whole machine instead of one folder.

### Linux (Debian and Ubuntu first; other distributions work the same way)

```sh
sudo apt install python3 python3-venv git      # Debian, Ubuntu. Fedora: sudo dnf install python3 git. Arch: sudo pacman -S python git
sudo useradd --system --create-home --home-dir /opt/portcullis --shell /usr/sbin/nologin portcullis
sudo -u portcullis git clone https://github.com/MinVT-dev/Portcullis.git /opt/portcullis/app
cd /opt/portcullis/app
sudo -u portcullis python3 -m venv .venv
sudo -u portcullis .venv/bin/python -m pip install --require-hashes --no-deps --only-binary=:all: -r requirements.lock
sudo -u portcullis .venv/bin/python -m pip install --no-deps --no-build-isolation -e .
```

Then put the settings in `/opt/portcullis/app/.env`, make the data folder, and run the check:

```sh
sudo -u portcullis mkdir -p data && sudo -u portcullis chmod 600 .env
sudo -u portcullis .venv/bin/python -m portcullis --check
```

On a server with no desktop there is no OS keyring to store the secrets in. Use files that only the service user can read, and point the bot at them:

```sh
sudo install -d -m 700 -o portcullis -g portcullis /etc/portcullis
sudo -u portcullis sh -c 'umask 077; cat > /etc/portcullis/amp_password'      # type the password, then Ctrl+D
sudo -u portcullis sh -c 'umask 077; cat > /etc/portcullis/discord_token'
```

and in `.env` (not the secrets themselves):

```
AMP_PASSWORD_FILE=/etc/portcullis/amp_password
DISCORD_TOKEN_FILE=/etc/portcullis/discord_token
PORTCULLIS_KEYRING=off
PORTCULLIS_PLAINTEXT_SECRETS=refuse
```

To run it as a service, copy [`deploy/portcullis.service`](../deploy/portcullis.service) to `/etc/systemd/system/`, adjust the paths, then `sudo systemctl enable --now portcullis`. It starts the bot as that user, with no new privileges, a read-only file system except `data/`, a private `/tmp`, no access to other users' home folders, and only the network families it needs. The `data/` folder must exist first (the unit only lets the service write there), and `.env` must be `chmod 600`, because the service can't change it itself. A few of its lines need systemd 247 or newer (Debian 11, Ubuntu 22.04 and later); older versions ignore a line they don't know and log a warning. Check how well it is sandboxed with `systemd-analyze security portcullis`.

### Windows (test editions and normal)

1. Make a standard (non-administrator) local account, for example `portcullis`, in **Settings, Accounts, Other users**.
2. Sign in as it, or use *Run as different user*, and install and run the bot there. Keep the folder inside that account's profile, for example `C:\Users\portcullis\Portcullis`, so other accounts can't read it.
3. Secrets go to the Windows Credential Manager by default (`python -m portcullis secrets migrate`), under that account, so another account can't read them.
4. To start it at sign-in, use **Task Scheduler** with *Run only when user is logged on* and the standard account. Don't tick *Run with highest privileges*.

If your own account is an Administrator and you start the bot from a normal PowerShell window, it is **not** elevated and the check is quiet. Only an "Run as administrator" window is flagged.

## 3. File permissions

On Linux and macOS Portcullis starts with `umask 077` and, at every start, makes the files it keeps owner-only: the database and its `-wal`/`-shm` files, the state file, the logs and `.env` become `0600`, and their folders `0700`. It logs which ones it changed. If it can't change one (somebody else owns it), `--check` and `/admin security` name the path. Windows has no equivalent, because a folder inside your user profile is already private to you.

## 4. Keep the Discord side small

- **The bot's role has no Administrator permission.** The invite link in [SETUP.md](SETUP.md) asks for View Channels and Send Messages only. `/admin security` flags a bot role with Administrator.
- **Console commands are owner-only.** The game command templates (whitelist, say, kick, ban, unban), quick commands, hidden console lines and the blocked-command list can only be changed by the bot's owners (`PORTCULLIS_OWNER_IDS`), in `/setup server` and through `/admin import`. Before this, anyone with Manage Server could plant a quick command that a moderator then runs with one button. Keep `PORTCULLIS_OWNER_IDS` to the one to three people who run the machine.
- **Operator roles** are full powers on every server. Give moderators a narrower role in `/setup bot`, **Who can do what (owners)**, or a role for one server only.
- **Review the quick commands** shown in `/admin security`: each is a console command one button sends.

## The lock file

`requirements.lock` lists every package the bot needs at one exact version with a SHA-256 for each file. Installing from it with `--require-hashes` makes pip refuse any file that differs, and `--only-binary=:all:` means no package runs a build script on your machine. This is the defence against poisoned releases of popular packages, which is how several bots lost their tokens.

- **Start-up** installs missing packages only from this file, never from `pyproject.toml` ranges (see the start-up check in [SETUP.md](SETUP.md)).
- **The lock only uses releases at least 7 days old**, because hijacked releases are usually pulled from PyPI within days.
- **Dependabot does not open pip pull requests** any more, because they would bypass the lock. To update packages, regenerate it (needs [uv](https://docs.astral.sh/uv/)):

  ```sh
  python tools/lock.py              # releases up to 7 days old
  python tools/lock.py --days 0     # only for a security fix you have read
  python tools/lock.py --check      # verify without network
  ```

  then commit `requirements.lock`. CI installs it on Linux and Windows, `pip-audit` audits exactly its pins every week, and `tools/lock.py --check` fails if it drifts from `pyproject.toml`.
- **`--check`** and the start-up banner list installed packages that differ from the lock.

What the lock does not do: it trusts the first download of each file, so a package that was already poisoned before the lock was made is locked in. The 7-day wait and `pip-audit` are what catch that.

## When something looks wrong

`/admin lockdown on` (owners only) stops every non-owner staff power at once: operators, Manage Server members, granted roles, server operators, and members starting servers. Reads still work. It survives a restart, is audited and is announced in the staff channel. `/admin lockdown off` ends it.

Then follow [INCIDENT.md](INCIDENT.md).

## Checking it

| Where | What it shows |
|---|---|
| `python -m portcullis --check` | Settings, logins, and the host checks (run user, file permissions, HTTPS, secrets, lock) without starting the bot |
| Start-up banner and log | The same warnings, once, at every start |
| `/admin security` | The same checks plus the AMP grants, Discord roles, quick commands and refused attempts in the last 24 hours |

None of them print a secret, a port or a local address.
